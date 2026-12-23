import json
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db import models
from walkie_api.db.models import RouteContextAnswer, User
from walkie_api.integrations.llm import LlmUnavailable, TextParser
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    AnswerInput,
    ChoiceAnswerInput,
    ContextFlow,
    Kind2,
    PhraseInput,
    PhraseTextInput,
    ProblemCode,
    QuestionnaireKind,
    RouteContextState,
    RouteStatus,
    StoredAnswer,
)
from walkie_api.services import profile
from walkie_api.services.events import server_event
from walkie_api.settings import get_protocol
from walkie_core.context.merge import ParsedPhrase
from walkie_core.experiment.assign import ContextBranch
from walkie_core.questionnaire.answers import Answer, AnswerInvalid, AnswerKind, Answers, validate_answer
from walkie_core.questionnaire.definitions import (
    Option,
    OptionTag,
    Question,
    Questionnaire,
    context_questionnaire,
    profile_questionnaire,
)
from walkie_core.questionnaire.k4 import k4_question

FLOWS = {
    ContextBranch.C0: ContextFlow.NONE,
    ContextBranch.C1: ContextFlow.QUESTIONS,
    ContextBranch.C2: ContextFlow.PHRASE,
}
K1 = "K1"
PHRASE_TEXT = "text"
PHRASE_SKIP = "skip"


async def get_state(db: AsyncSession, user: User, route: models.Route) -> RouteContextState:
    """GET контекста: первый запрос фиксирует варианты K4 в черновике."""
    result = await state(db, user, route)
    await db.commit()
    return result


async def state(db: AsyncSession, user: User, route: models.Route) -> RouteContextState:
    """UC-10: вопросы по ветке, сохраненные ответы и что дальше."""
    questionnaire = await _questionnaire(db, user, route)
    records = await _answers(db, route.id)
    flow = FLOWS[user.context_branch]
    return RouteContextState(
        flow=flow,
        definition=profile.questionnaire_definition(questionnaire, QuestionnaireKind.CONTEXT),
        answers=[_stored(records[q.id]) for q in questionnaire.questions if q.id in records],
        complete=_complete(user, route, questionnaire, records),
        next_question_id=next((q.id for q in questionnaire.questions if q.id not in records), None),
        phrase_submitted=route.phrase_kind is not None if flow is ContextFlow.PHRASE else None,
    )


async def put_answer(
    db: AsyncSession, user: User, route: models.Route, question_id: str, body: AnswerInput
) -> RouteContextState:
    """UC-10, шаги 2 и 4: K1 во всех ветках, K2–K5 только в C1. Повтор заменяет ответ."""
    template = context_questionnaire().question(question_id)
    if template is None:
        raise ApiProblem(ProblemCode.QUESTION_NOT_FOUND, 404)
    _check_editable(route)
    questionnaire = await _questionnaire(db, user, route)
    question = questionnaire.question(question_id)
    if question is None:
        raise ApiProblem(ProblemCode.QUESTION_NOT_IN_FLOW, 409)
    if isinstance(body.root, ChoiceAnswerInput):
        answer = Answer(question_id=question_id, kind=AnswerKind.CHOICE, option_ids=tuple(body.root.option_ids))
    else:
        answer = Answer(question_id=question_id, kind=AnswerKind.SKIP)
    try:
        validate_answer(question, answer)
    except AnswerInvalid as exc:
        raise ApiProblem(ProblemCode.ANSWER_INVALID, 422, detail=str(exc)) from exc
    record = await db.get(RouteContextAnswer, (route.id, question_id))
    if record is None:
        record = RouteContextAnswer(route_id=route.id, question_id=question_id)
        db.add(record)
    record.kind = answer.kind.value
    record.option_ids = list(answer.option_ids)
    record.saved_at = utcnow()
    route.updated_at = record.saved_at
    server_event(
        db,
        "context_answer" if answer.kind is AnswerKind.CHOICE else "context_skip",
        user,
        {
            "question_id": question_id,
            "option_ids": list(answer.option_ids),
            "source": "answer" if answer.option_ids else "auto",
        },
        route_id=route.id,
        k=route.k,
    )
    await db.flush()
    result = await state(db, user, route)
    await db.commit()
    return result


async def put_phrase(
    db: AsyncSession, user: User, route: models.Route, body: PhraseInput, parser: TextParser
) -> RouteContextState:
    """UC-10, шаги 4–6 (C2): фраза сохраняется всегда; разбор – только в телеметрию и генерацию."""
    if user.context_branch is not ContextBranch.C2:
        raise ApiProblem(ProblemCode.QUESTION_NOT_IN_FLOW, 409)
    _check_editable(route)
    if isinstance(body.root, PhraseTextInput):
        route.phrase_kind = PHRASE_TEXT
        route.phrase_text = body.root.text
        route.phrase_from_chip = bool(body.root.from_chip)
        parsed: ParsedPhrase | None
        error: str | None = None
        try:
            parsed = await parser.phrase(body.root.text)
        except LlmUnavailable as exc:
            parsed = None
            error = str(exc)[:200]
        route.phrase_parsed = parsed.model_dump(mode="json") if parsed else None
        server_event(
            db,
            "context_phrase_parsed",
            user,
            {
                "text": body.root.text,
                "from_chip": route.phrase_from_chip,
                "parsed": route.phrase_parsed,
                "error": error,
                "accepted": bool(parsed and parsed.confidence >= get_protocol().phrase_confidence_min),
            },
            route_id=route.id,
            k=route.k,
        )
    else:
        route.phrase_kind = PHRASE_SKIP
        route.phrase_text = None
        route.phrase_from_chip = None
        route.phrase_parsed = None
        server_event(
            db, "context_skip", user, {"question_id": "phrase", "source": "auto"}, route_id=route.id, k=route.k
        )
    route.updated_at = utcnow()
    result = await state(db, user, route)
    await db.commit()
    return result


async def is_complete(db: AsyncSession, user: User, route: models.Route) -> bool:
    questionnaire = await _questionnaire(db, user, route)
    return _complete(user, route, questionnaire, await _answers(db, route.id))


async def answers(db: AsyncSession, route_id: uuid.UUID) -> Answers:
    return {
        question_id: Answer(question_id=question_id, kind=AnswerKind(record.kind), option_ids=tuple(record.option_ids))
        for question_id, record in (await _answers(db, route_id)).items()
    }


def parsed_phrase(route: models.Route) -> ParsedPhrase | None:
    return ParsedPhrase.model_validate_json(json.dumps(route.phrase_parsed)) if route.phrase_parsed else None


async def copy_answers(db: AsyncSession, source: models.Route, target: models.Route) -> None:
    """UC-14, ход 3а: другие параметры – новый запрос с теми же ответами контекста."""
    for question_id, record in (await _answers(db, source.id)).items():
        db.add(
            RouteContextAnswer(
                route_id=target.id,
                question_id=question_id,
                kind=record.kind,
                option_ids=list(record.option_ids),
                saved_at=record.saved_at,
            )
        )
    target.k4_options = source.k4_options
    target.phrase_kind = source.phrase_kind
    target.phrase_text = source.phrase_text
    target.phrase_from_chip = source.phrase_from_chip
    target.phrase_parsed = source.phrase_parsed


def _complete(
    user: User, route: models.Route, questionnaire: Questionnaire, records: dict[str, RouteContextAnswer]
) -> bool:
    if K1 not in records:
        return False
    if user.context_branch is ContextBranch.C1:
        return all(question.id in records for question in questionnaire.questions)
    if user.context_branch is ContextBranch.C2:
        return route.phrase_kind is not None
    return True


async def _questionnaire(db: AsyncSession, user: User, route: models.Route) -> Questionnaire:
    """C0 и C2 – только K1; C1 – вступление и K1–K5 с персональным K4, зафиксированным в черновике."""
    full = context_questionnaire()
    if user.context_branch is not ContextBranch.C1:
        return full.model_copy(update={"intro": None, "questions": tuple(q for q in full.questions if q.id == K1)})
    questions = []
    for question in full.questions:
        if question.id == "K4":
            question = await _k4(db, user, route, question)
        questions.append(question)
    return full.model_copy(update={"questions": tuple(questions)})


async def _k4(db: AsyncSession, user: User, route: models.Route, template: Question) -> Question:
    if route.k4_options is None:
        confirmed = await profile.confirmed(db, user.id)
        question = k4_question(template, confirmed.answers if confirmed else {}, route.id)
        route.k4_options = [
            {"id": option.id, "tag": option.tag.value if option.tag else None} for option in question.options
        ]
        return question
    titles = {option.id: option.title for option in (profile_questionnaire().question("P2") or template).options}
    options = tuple(
        Option(
            id=str(option["id"]),
            title=titles.get(str(option["id"]), str(option["id"])),
            tag=OptionTag(str(option["tag"])) if option.get("tag") else None,
        )
        for option in route.k4_options
    )
    return template.model_copy(update={"options": options})


def _check_editable(route: models.Route) -> None:
    if route.status != RouteStatus.DRAFT.value:
        raise ApiProblem(ProblemCode.ROUTE_NOT_EDITABLE, 409)


async def _answers(db: AsyncSession, route_id: uuid.UUID) -> dict[str, RouteContextAnswer]:
    rows = await db.scalars(select(RouteContextAnswer).where(RouteContextAnswer.route_id == route_id))
    return {row.question_id: row for row in rows}


def _stored(record: RouteContextAnswer) -> StoredAnswer:
    kind = Kind2(record.kind)
    return StoredAnswer(
        question_id=record.question_id,
        kind=kind,
        option_ids=list(record.option_ids) if kind is Kind2.CHOICE else None,
        saved_at=record.saved_at,
    )
