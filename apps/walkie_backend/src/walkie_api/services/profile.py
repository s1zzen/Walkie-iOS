import json
import typing as t
import uuid

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db.models import ProfileAnswer, ProfileVersionRecord, User
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    AnswerInput,
    ChoiceAnswerInput,
    InterestId,
    Kind2,
    Option,
    ProblemCode,
    ProfileState,
    ProfileSummary,
    ProfileVersion,
    Question,
    QuestionnaireDefinition,
    QuestionnaireIntro,
    QuestionnaireKind,
    QuestionType,
    StoredAnswer,
    SummaryPhrase,
    Tag,
)
from walkie_api.services.events import server_event
from walkie_api.settings import get_protocol
from walkie_core.questionnaire.answers import Answer, AnswerInvalid, AnswerKind, Answers, validate_answer
from walkie_core.questionnaire.definitions import Questionnaire, profile_questionnaire
from walkie_core.questionnaire.preferences import Preferences, build_preferences
from walkie_core.questionnaire.summary import build_summary

Snapshot = dict[str, JsonValue]


def definition() -> QuestionnaireDefinition:
    return questionnaire_definition(profile_questionnaire(), QuestionnaireKind.PROFILE)


def questionnaire_definition(questionnaire: Questionnaire, kind: QuestionnaireKind) -> QuestionnaireDefinition:
    intro = questionnaire.intro
    return QuestionnaireDefinition(
        kind=kind,
        version=questionnaire.version,
        intro=(
            QuestionnaireIntro(title=intro.title, text=intro.text, estimated_seconds=intro.estimated_seconds)
            if intro
            else None
        ),
        questions=[
            Question(
                id=question.id,
                type=QuestionType(question.type.value),
                title=question.title,
                required=question.required,
                min_choices=question.min_choices,
                max_choices=question.max_choices,
                options=[
                    Option(
                        id=option.id,
                        title=option.title,
                        tag=Tag(option.tag.value) if option.tag else None,
                        exclusive=option.exclusive or None,
                    )
                    for option in question.options
                ],
            )
            for question in questionnaire.questions
        ],
    )


async def state(db: AsyncSession, user: User) -> ProfileState:
    """UC-05, ход 3в: ответы, первый вопрос без ответа, последняя подтвержденная версия."""
    questionnaire = profile_questionnaire()
    records = await _answers(db, user.id)
    latest = await _latest_version(db, user.id)
    return ProfileState(
        questionnaire_version=questionnaire.version,
        answers=[_stored(records[question.id]) for question in questionnaire.questions if question.id in records],
        next_question_id=next_question_id(questionnaire, records),
        confirmed_version=latest.number if latest else None,
        has_unconfirmed_changes=_snapshot(records) != (latest.answers if latest else {}),
    )


async def put_answer(db: AsyncSession, user: User, question_id: str, body: AnswerInput) -> StoredAnswer:
    """UC-05, шаг 4: ответ или пропуск сохраняется сразу, повтор заменяет."""
    questionnaire = profile_questionnaire()
    question = questionnaire.question(question_id)
    if question is None:
        raise ApiProblem(ProblemCode.QUESTION_NOT_FOUND, 404)
    answer = _answer(question_id, body)
    try:
        validate_answer(question, answer)
    except AnswerInvalid as exc:
        raise ApiProblem(ProblemCode.ANSWER_INVALID, 422, detail=str(exc)) from exc
    record = await db.get(ProfileAnswer, (user.id, question_id))
    if record is None:
        record = ProfileAnswer(user_id=user.id, question_id=question_id)
        db.add(record)
    record.kind = answer.kind.value
    record.option_ids = list(answer.option_ids)
    record.questionnaire_version = questionnaire.version
    record.saved_at = utcnow()
    server_event(
        db,
        "profile_answer",
        user,
        {
            "question_id": question_id,
            "kind": record.kind,
            "option_ids": list(record.option_ids),
            "questionnaire_version": questionnaire.version,
        },
    )
    stored = _stored(record)
    await db.commit()
    return stored


async def summary(db: AsyncSession, user: User) -> ProfileSummary:
    """UC-05, шаг 6: три фразы S-10, доступны после ответа или пропуска на каждый вопрос."""
    records = await _complete_answers(db, user.id)
    return ProfileSummary(
        phrases=[
            SummaryPhrase(
                id=phrase.id,
                text=phrase.text,
                interest=InterestId(phrase.interest.value) if phrase.interest else None,
                question_ids=list(phrase.question_ids),
            )
            for phrase in build_summary(_core_answers(records))
        ]
    )


async def confirm(db: AsyncSession, user: User, request_id: uuid.UUID) -> tuple[ProfileVersion, bool]:
    """UC-05, шаг 8; UC-07, шаг 4. Возвращает версию и признак, что она создана сейчас."""
    # Блокировка пользователя: два подтверждения подряд не получат один номер.
    await db.execute(select(User.id).where(User.id == user.id).with_for_update())
    repeated = await db.scalar(
        select(ProfileVersionRecord).where(
            ProfileVersionRecord.user_id == user.id, ProfileVersionRecord.request_id == request_id
        )
    )
    if repeated is not None:
        return _version(repeated), False
    records = await _complete_answers(db, user.id)
    snapshot = _snapshot(records)
    latest = await _latest_version(db, user.id)
    if latest is not None and latest.answers == snapshot:
        return _version(latest), False
    protocol = get_protocol()
    preferences = build_preferences(
        _core_answers(records), protocol.default_speed_kmh, protocol.default_distance_limit_m
    )
    record = ProfileVersionRecord(
        user_id=user.id,
        number=(latest.number if latest else 0) + 1,
        request_id=request_id,
        questionnaire_version=profile_questionnaire().version,
        answers=snapshot,
        preferences=preferences.model_dump(mode="json"),
        created_at=utcnow(),
    )
    db.add(record)
    server_event(
        db,
        "profile_version_created",
        user,
        {"number": record.number, "questionnaire_version": record.questionnaire_version},
    )
    version = _version(record)
    await db.commit()
    return version, True


async def is_confirmed(db: AsyncSession, user_id: uuid.UUID) -> bool:
    return await _latest_version(db, user_id) is not None


class ConfirmedProfile(t.NamedTuple):
    number: int
    answers: Answers
    preferences: Preferences


async def confirmed(db: AsyncSession, user_id: uuid.UUID) -> ConfirmedProfile | None:
    """Последняя подтвержденная версия: ее берут генерация и "Почему в маршруте"."""
    latest = await _latest_version(db, user_id)
    if latest is None:
        return None
    answers: dict[str, Answer] = {}
    for question_id, value in latest.answers.items():
        assert isinstance(value, dict)
        option_ids = value.get("option_ids")
        answers[question_id] = Answer(
            question_id=question_id,
            kind=AnswerKind(str(value.get("kind"))),
            option_ids=tuple(str(option) for option in option_ids) if isinstance(option_ids, list) else (),
        )
    return ConfirmedProfile(
        number=latest.number,
        answers=answers,
        preferences=Preferences.model_validate_json(json.dumps(latest.preferences)),
    )


async def preferences(db: AsyncSession, user_id: uuid.UUID) -> Preferences | None:
    """Вектор предпочтений последней подтвержденной версии; генерация берет его же."""
    latest = await _latest_version(db, user_id)
    return Preferences.model_validate_json(json.dumps(latest.preferences)) if latest else None


async def resume_question(db: AsyncSession, user_id: uuid.UUID) -> tuple[bool, str | None]:
    """UC-37 для анкеты: (анкета начата и не подтверждена, вопрос для продолжения; None – все отвечены)."""
    if await is_confirmed(db, user_id):
        return False, None
    records = await _answers(db, user_id)
    if not records:
        return False, None
    return True, next_question_id(profile_questionnaire(), records)


def next_question_id(questionnaire: Questionnaire, records: dict[str, ProfileAnswer]) -> str | None:
    return next((question.id for question in questionnaire.questions if question.id not in records), None)


async def _answers(db: AsyncSession, user_id: uuid.UUID) -> dict[str, ProfileAnswer]:
    rows = await db.scalars(select(ProfileAnswer).where(ProfileAnswer.user_id == user_id))
    return {row.question_id: row for row in rows}


async def _complete_answers(db: AsyncSession, user_id: uuid.UUID) -> dict[str, ProfileAnswer]:
    records = await _answers(db, user_id)
    if next_question_id(profile_questionnaire(), records) is not None:
        raise ApiProblem(ProblemCode.PROFILE_INCOMPLETE, 409)
    return records


async def _latest_version(db: AsyncSession, user_id: uuid.UUID) -> ProfileVersionRecord | None:
    return await db.scalar(
        select(ProfileVersionRecord)
        .where(ProfileVersionRecord.user_id == user_id)
        .order_by(ProfileVersionRecord.number.desc())
        .limit(1)
    )


def _answer(question_id: str, body: AnswerInput) -> Answer:
    if isinstance(body.root, ChoiceAnswerInput):
        return Answer(question_id=question_id, kind=AnswerKind.CHOICE, option_ids=tuple(body.root.option_ids))
    return Answer(question_id=question_id, kind=AnswerKind.SKIP)


def _core_answers(records: dict[str, ProfileAnswer]) -> Answers:
    return {
        question_id: Answer(question_id=question_id, kind=AnswerKind(record.kind), option_ids=tuple(record.option_ids))
        for question_id, record in records.items()
    }


def _snapshot(records: dict[str, ProfileAnswer]) -> Snapshot:
    return {
        question_id: {"kind": record.kind, "option_ids": list(record.option_ids)}
        for question_id, record in sorted(records.items())
    }


def _stored(record: ProfileAnswer) -> StoredAnswer:
    kind = Kind2(record.kind)
    return StoredAnswer(
        question_id=record.question_id,
        kind=kind,
        option_ids=list(record.option_ids) if kind is Kind2.CHOICE else None,
        saved_at=record.saved_at,
    )


def _version(record: ProfileVersionRecord) -> ProfileVersion:
    return ProfileVersion(
        number=record.number, questionnaire_version=record.questionnaire_version, created_at=record.created_at
    )
