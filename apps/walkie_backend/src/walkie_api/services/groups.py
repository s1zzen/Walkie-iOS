"""Совместный маршрут (UC-28–UC-35): группа, анкеты K2–K5, готовность, голосование, итог."""

import collections
import datetime as dt
import json
import uuid

from pydantic import JsonValue
from sqlalchemy import ColumnElement, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.db.models import (
    Friendship,
    GroupMemberRecord,
    GroupRecord,
    GroupVariantRecord,
    NotificationRecord,
    RouteVersionRecord,
    User,
    WalkRecord,
)
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    ChoiceAnswerInput,
    Finish,
    FinishMode,
    Group,
    GroupCreate,
    GroupMember,
    GroupParticipation,
    GroupResult,
    GroupStatus,
    GroupVariant,
    GroupVariants,
    MemberStatus,
    NotificationType,
    ProblemCode,
    QuestionnaireDefinition,
    QuestionnaireKind,
    RouteVersion,
    Screen,
    StartPoint,
    VoteCount,
    VoteInput,
    WalkStatus,
)
from walkie_api.services import group_planning, notifications, profile
from walkie_api.services.events import server_event
from walkie_api.services.providers import Providers
from walkie_api.settings import get_protocol
from walkie_core.questionnaire.answers import Answer, AnswerInvalid, AnswerKind, validate_answer
from walkie_core.questionnaire.definitions import Questionnaire, context_questionnaire
from walkie_core.questionnaire.k4 import k4_question

GROUP_QUESTIONS = ("K2", "K3", "K4", "K5")
OPEN = (GroupStatus.COLLECTING, GroupStatus.GENERATING, GroupStatus.VOTING, GroupStatus.DECIDED)
# Участники, которым видны события группы: приглашенные и заполнившие.
ACTIVE_MEMBERS = (MemberStatus.INVITED.value, MemberStatus.JOINED.value, MemberStatus.READY.value)


async def questionnaire_definition(db: AsyncSession, user: User, group_id: uuid.UUID | None) -> QuestionnaireDefinition:
    """K2–K5 с персональным K4; для приглашенного – по его участию в группе."""
    initiator = True
    if group_id is not None:
        member = await _member(db, group_id, user.id)
        initiator = member.is_initiator
    return profile.questionnaire_definition(
        await _questionnaire(db, user, group_id, initiator), QuestionnaireKind.CONTEXT
    )


async def create(db: AsyncSession, user: User, request: GroupCreate, now: dt.datetime) -> tuple[Group, bool]:
    """UC-28: группа, участие инициатора, приглашения друзьям."""
    existing = await db.get(GroupRecord, request.id)
    if existing is not None:
        if existing.initiator_id != user.id:
            raise ApiProblem(ProblemCode.ID_CONFLICT, 409)
        return await view(db, user, existing), False
    if not await profile.is_confirmed(db, user.id):
        raise ApiProblem(ProblemCode.PROFILE_INCOMPLETE, 409)
    protocol = get_protocol()
    invited = list(dict.fromkeys(request.member_ids))
    if user.id in invited:
        raise ApiProblem(ProblemCode.VALIDATION_ERROR, 422, detail="member_ids must not include the initiator")
    if len(invited) + 1 > protocol.group_max_members:
        raise ApiProblem(ProblemCode.GROUP_TOO_LARGE, 422, detail=f"limit is {protocol.group_max_members}")
    for member_id in invited:
        if await db.get(Friendship, (user.id, member_id)) is None:
            raise ApiProblem(ProblemCode.NOT_A_FRIEND, 422, detail=str(member_id))
    if not protocol.budget_min_s <= request.budget_s <= protocol.budget_max_s:
        raise ApiProblem(ProblemCode.BUDGET_OUT_OF_RANGE, 422)
    answers = await _checked_participation(db, user, None, True, request.participation)
    group = GroupRecord(
        id=request.id,
        initiator_id=user.id,
        status=GroupStatus.COLLECTING.value,
        start=request.start.model_dump(mode="json", exclude_none=True),
        budget_s=request.budget_s,
        collect_until=now + dt.timedelta(seconds=protocol.group_collect_s),
        created_at=now,
    )
    db.add(group)
    await db.flush()
    db.add(_participant(group, user.id, True, MemberStatus.READY, answers, request.participation.finish, now))
    for member_id in invited:
        db.add(
            GroupMemberRecord(group_id=group.id, user_id=member_id, status=MemberStatus.INVITED.value, updated_at=now)
        )
        await _notify(db, group, member_id, NotificationType.GROUP_INVITE, _invite_title(user), now, actor=user.id)
    server_event(db, "group_created", user, {"group_id": str(group.id), "joint": True, "invited": len(invited)})
    await db.flush()
    result = await view(db, user, group)
    await db.commit()
    return result, True


async def get(db: AsyncSession, user: User, group_id: uuid.UUID) -> Group:
    group, _ = await _membership(db, user, group_id)
    return await view(db, user, group)


async def participate(
    db: AsyncSession,
    user: User,
    group_id: uuid.UUID,
    participation: GroupParticipation,
    providers: Providers,
    now: dt.datetime,
) -> Group:
    """UC-29, шаги 3–5: присоединиться или изменить анкету; затем проверка готовности (UC-30, шаг 1)."""
    group, member = await _membership(db, user, group_id, for_update=True)
    if group.status != GroupStatus.COLLECTING.value or member.status == MemberStatus.LEFT.value:
        raise ApiProblem(ProblemCode.GROUP_CLOSED, 409)
    answers = await _checked_participation(db, user, group.id, member.is_initiator, participation)
    member.status = MemberStatus.READY.value
    member.context = answers
    member.finish = participation.finish.model_dump(mode="json", exclude_none=True)
    member.updated_at = now
    server_event(db, "group_joined", user, {"group_id": str(group.id), "joint": True})
    await _check_ready(db, group, providers, now)
    return await _commit_view(db, user, group)


async def decline(db: AsyncSession, user: User, group_id: uuid.UUID, providers: Providers, now: dt.datetime) -> Group:
    """UC-29, ход 3а: отказ, инициатору – уведомление."""
    group, member = await _membership(db, user, group_id, for_update=True)
    if group.status != GroupStatus.COLLECTING.value or member.is_initiator or member.status == MemberStatus.LEFT.value:
        raise ApiProblem(ProblemCode.GROUP_CLOSED, 409)
    member.status = MemberStatus.DECLINED.value
    member.updated_at = now
    name = notifications.user_card(user).display_name
    await _notify(db, group, group.initiator_id, NotificationType.GROUP_STATUS, f"{name} не пойдет", now, actor=user.id)
    server_event(db, "group_declined", user, {"group_id": str(group.id), "joint": True})
    await _check_ready(db, group, providers, now)
    return await _commit_view(db, user, group)


async def leave(db: AsyncSession, user: User, group_id: uuid.UUID, providers: Providers, now: dt.datetime) -> Group:
    """UC-35, ход 1а: участник исключается; заполнивших меньше минимума – группа отменяется."""
    group, member = await _membership(db, user, group_id, for_update=True)
    if GroupStatus(group.status) not in OPEN or member.status in (MemberStatus.LEFT.value, MemberStatus.DECLINED.value):
        raise ApiProblem(ProblemCode.GROUP_CLOSED, 409)
    if member.is_initiator:
        raise ApiProblem(ProblemCode.INITIATOR_CANNOT_LEAVE, 409)
    member.status = MemberStatus.LEFT.value
    member.vote = None
    member.updated_at = now
    name = notifications.user_card(user).display_name
    members = await _members(db, group.id)
    for other in members:
        if other.user_id != user.id and other.status in ACTIVE_MEMBERS:
            await _notify(db, group, other.user_id, NotificationType.GROUP_STATUS, f"{name} вышел(а) из группы", now)
    server_event(db, "group_left", user, {"group_id": str(group.id), "joint": True})
    ready = [other for other in members if other.status == MemberStatus.READY.value]
    if group.status != GroupStatus.DECIDED.value and len(ready) < get_protocol().group_min_ready:
        await _cancel(db, group, members, "Совместный маршрут отменен: осталось слишком мало участников", now)
    elif group.status == GroupStatus.COLLECTING.value:
        await _check_ready(db, group, providers, now)
    elif group.status == GroupStatus.VOTING.value and all(other.vote is not None for other in ready):
        await _decide(db, group, now)
    return await _commit_view(db, user, group)


async def cancel(db: AsyncSession, user: User, group_id: uuid.UUID, now: dt.datetime) -> Group:
    """UC-35: только инициатор; приглашения становятся недействительными."""
    group, member = await _membership(db, user, group_id, for_update=True)
    if not member.is_initiator:
        raise ApiProblem(ProblemCode.NOT_INITIATOR, 403)
    if GroupStatus(group.status) not in OPEN:
        raise ApiProblem(ProblemCode.GROUP_CLOSED, 409)
    await _cancel(db, group, await _members(db, group.id), "Совместный маршрут отменен", now)
    return await _commit_view(db, user, group)


async def start_without_others(
    db: AsyncSession, user: User, group_id: uuid.UUID, providers: Providers, now: dt.datetime
) -> Group:
    """UC-30, шаг 3: набор закрывается при минимуме заполнивших, не успевшим – уведомление."""
    group, member = await _membership(db, user, group_id, for_update=True)
    if not member.is_initiator:
        raise ApiProblem(ProblemCode.NOT_INITIATOR, 403)
    if group.status != GroupStatus.COLLECTING.value:
        raise ApiProblem(ProblemCode.GROUP_CLOSED, 409)
    members = await _members(db, group.id)
    if sum(m.status == MemberStatus.READY.value for m in members) < get_protocol().group_min_ready:
        raise ApiProblem(ProblemCode.GROUP_NOT_READY, 409)
    await _close_collection(db, group, members, providers, now)
    return await _commit_view(db, user, group)


async def get_variants(db: AsyncSession, user: User, group_id: uuid.UUID) -> GroupVariants:
    """S-35: варианты, мой голос, сколько не проголосовало; распределение не отдается."""
    group, member = await _membership(db, user, group_id)
    if group.status != GroupStatus.VOTING.value or member.status != MemberStatus.READY.value:
        raise ApiProblem(ProblemCode.GROUP_NOT_VOTING, 409)
    return await _variants_view(db, group, member)


async def vote(db: AsyncSession, user: User, group_id: uuid.UUID, body: VoteInput, now: dt.datetime) -> GroupVariants:
    """UC-32, шаг 4: голос можно изменить; проголосовали все – итог (UC-33)."""
    group, member = await _membership(db, user, group_id, for_update=True)
    if group.status != GroupStatus.VOTING.value or member.status != MemberStatus.READY.value:
        raise ApiProblem(ProblemCode.GROUP_NOT_VOTING, 409)
    if await db.get(GroupVariantRecord, (group.id, body.variant_number)) is None:
        raise ApiProblem(ProblemCode.VARIANT_NOT_FOUND, 422)
    member.vote = body.variant_number
    member.updated_at = now
    server_event(db, "group_vote", user, {"group_id": str(group.id), "joint": True, "variant": body.variant_number})
    await db.flush()
    result = await _variants_view(db, group, member)
    ready = [m for m in await _members(db, group.id) if m.status == MemberStatus.READY.value]
    if all(m.vote is not None for m in ready):
        await _decide(db, group, now)
    await db.commit()
    return result


async def result(db: AsyncSession, user: User, group_id: uuid.UUID, providers: Providers) -> GroupResult:
    """S-36: победитель, голоса, мой маршрут и точка отделения."""
    group, member = await _membership(db, user, group_id)
    if group.status not in (GroupStatus.DECIDED.value, GroupStatus.FINISHED.value) or member.route_id is None:
        raise ApiProblem(ProblemCode.GROUP_NOT_DECIDED, 409)
    assert group.winner_number is not None
    record = await db.scalar(select(RouteVersionRecord).where(RouteVersionRecord.route_id == member.route_id))
    assert record is not None
    version = RouteVersion.model_validate_json(json.dumps(record.body))
    variants = await group_planning.variants(db, group.id)
    members = await _members(db, group.id)
    counts = collections.Counter(m.vote for m in members if m.vote is not None)
    votes = [VoteCount(variant_number=v.number, votes=counts[v.number]) for v in variants] if len(variants) > 1 else []
    return GroupResult(
        winner_number=group.winner_number,
        votes=votes,
        route_id=member.route_id,
        version=version,
        my_split=await group_planning.split(db, member, version, providers),
    )


async def drop_invites_between(db: AsyncSession, user_id: uuid.UUID, other_id: uuid.UUID, now: dt.datetime) -> None:
    """UC-25: незавершенные приглашения в группы между бывшими друзьями отменяются без уведомления."""
    for initiator, invitee in ((user_id, other_id), (other_id, user_id)):
        rows = await db.scalars(
            select(GroupMemberRecord)
            .join(GroupRecord, GroupRecord.id == GroupMemberRecord.group_id)
            .where(
                GroupRecord.initiator_id == initiator,
                GroupRecord.status == GroupStatus.COLLECTING.value,
                GroupMemberRecord.user_id == invitee,
                GroupMemberRecord.status == MemberStatus.INVITED.value,
            )
        )
        for row in rows:
            row.status = MemberStatus.DECLINED.value
            row.updated_at = now


async def tick(db: AsyncSession, providers: Providers, now: dt.datetime) -> dict[str, int]:
    """Воркер: сроки набора и голосования, напоминание не ответившим, сводка после прогулок."""
    protocol = get_protocol()
    counts = {"groups_collect_closed": 0, "groups_reminded": 0, "groups_vote_closed": 0, "groups_finished": 0}
    for group in await _groups(db, GroupStatus.COLLECTING, GroupRecord.collect_until <= now):
        members = await _members(db, group.id)
        if sum(m.status == MemberStatus.READY.value for m in members) >= protocol.group_min_ready:
            await _close_collection(db, group, members, providers, now)
        else:
            await _cancel(db, group, members, "Совместный маршрут отменен: не набралось участников", now)
        counts["groups_collect_closed"] += 1
    remind_before = now - dt.timedelta(seconds=protocol.group_reminder_after_s)
    for group in await _groups(db, GroupStatus.COLLECTING, GroupRecord.created_at <= remind_before):
        for member in await _members(db, group.id):
            if member.status == MemberStatus.INVITED.value and member.reminded_at is None:
                member.reminded_at = now
                await _notify(
                    db, group, member.user_id, NotificationType.GROUP_INVITE, "Тебя ждут в совместном маршруте", now
                )
                counts["groups_reminded"] += 1
    for group in await _groups(db, GroupStatus.VOTING, GroupRecord.voting_ends_at <= now):
        members = await _members(db, group.id)
        if sum(m.vote is not None for m in members) >= protocol.group_min_ready:
            await _decide(db, group, now)
        else:
            await _cancel(db, group, members, "Совместный маршрут отменен: мало голосов", now)
        counts["groups_vote_closed"] += 1
    finish_before = now - dt.timedelta(seconds=protocol.group_finish_after_s)
    for group in await _groups(db, GroupStatus.DECIDED):
        if await _all_walked(db, group) or (group.decided_at is not None and group.decided_at <= finish_before):
            await _finish(db, group, now)
            counts["groups_finished"] += 1
    await db.commit()
    return counts


async def view(db: AsyncSession, user: User, group: GroupRecord) -> Group:
    members = await _members(db, group.id)
    cards = {card.id: card for card in await notifications.user_cards(db, {m.user_id for m in members})}
    mine = next((m for m in members if m.user_id == user.id), None)
    return Group(
        id=group.id,
        status=GroupStatus(group.status),
        initiator_id=group.initiator_id,
        members=[
            GroupMember(
                user=cards[m.user_id],
                status=MemberStatus(m.status),
                is_initiator=m.is_initiator,
                own_finish=bool(m.finish and m.finish.get("mode") == FinishMode.POINT.value),
            )
            for m in sorted(members, key=lambda m: (not m.is_initiator, cards[m.user_id].display_name))
            if m.user_id in cards
        ],
        start=StartPoint.model_validate_json(json.dumps(group.start)),
        budget_s=group.budget_s,
        created_at=group.created_at,
        collect_until=group.collect_until if group.status == GroupStatus.COLLECTING.value else None,
        ready_count=sum(m.status == MemberStatus.READY.value for m in members),
        can_join=group.status == GroupStatus.COLLECTING.value
        and mine is not None
        and mine.status not in (MemberStatus.LEFT.value, MemberStatus.READY.value),
        route_id=mine.route_id if mine is not None else None,
    )


async def _commit_view(db: AsyncSession, user: User, group: GroupRecord) -> Group:
    await db.flush()
    result = await view(db, user, group)
    await db.commit()
    return result


async def _membership(
    db: AsyncSession, user: User, group_id: uuid.UUID, for_update: bool = False
) -> tuple[GroupRecord, GroupMemberRecord]:
    group = await db.get(GroupRecord, group_id, with_for_update=for_update)
    member = await db.get(GroupMemberRecord, (group_id, user.id)) if group else None
    if group is None or member is None:
        raise ApiProblem(ProblemCode.GROUP_NOT_FOUND, 404)
    return group, member


async def _member(db: AsyncSession, group_id: uuid.UUID, user_id: uuid.UUID) -> GroupMemberRecord:
    member = await db.get(GroupMemberRecord, (group_id, user_id))
    if member is None:
        raise ApiProblem(ProblemCode.GROUP_NOT_FOUND, 404)
    return member


async def _members(db: AsyncSession, group_id: uuid.UUID) -> list[GroupMemberRecord]:
    return list(await db.scalars(select(GroupMemberRecord).where(GroupMemberRecord.group_id == group_id)))


async def _groups(db: AsyncSession, status: GroupStatus, *where: ColumnElement[bool]) -> list[GroupRecord]:
    query = select(GroupRecord).where(GroupRecord.status == status.value, *where)
    return list(await db.scalars(query.with_for_update(skip_locked=True)))


async def _questionnaire(db: AsyncSession, user: User, group_id: uuid.UUID | None, initiator: bool) -> Questionnaire:
    """K4 инициатора – по его id (вопросы нужны до создания группы), приглашенного – по группе и id."""
    full = context_questionnaire()
    confirmed = await profile.confirmed(db, user.id)
    seed = user.id if initiator or group_id is None else uuid.uuid5(group_id, str(user.id))
    questions = []
    for question in full.questions:
        if question.id not in GROUP_QUESTIONS:
            continue
        if question.id == "K4":
            question = k4_question(question, confirmed.answers if confirmed else {}, seed)
        questions.append(question)
    return full.model_copy(update={"intro": None, "questions": tuple(questions)})


async def _checked_participation(
    db: AsyncSession, user: User, group_id: uuid.UUID | None, initiator: bool, participation: GroupParticipation
) -> dict[str, JsonValue]:
    if participation.finish.mode is FinishMode.POINT and participation.finish.location is None:
        raise ApiProblem(ProblemCode.VALIDATION_ERROR, 422, detail="finish.location is required for mode=point")
    questionnaire = await _questionnaire(db, user, group_id, initiator)
    stored: dict[str, JsonValue] = {}
    for question in questionnaire.questions:
        body = getattr(participation.context, question.id)
        if isinstance(body.root, ChoiceAnswerInput):
            answer = Answer(question_id=question.id, kind=AnswerKind.CHOICE, option_ids=tuple(body.root.option_ids))
        else:
            answer = Answer(question_id=question.id, kind=AnswerKind.SKIP)
        try:
            validate_answer(question, answer)
        except AnswerInvalid as exc:
            raise ApiProblem(ProblemCode.ANSWER_INVALID, 422, detail=str(exc)) from exc
        stored[question.id] = {"kind": answer.kind.value, "option_ids": list(answer.option_ids)}
    return stored


def _participant(
    group: GroupRecord,
    user_id: uuid.UUID,
    initiator: bool,
    status: MemberStatus,
    answers: dict[str, JsonValue],
    finish: Finish,
    now: dt.datetime,
) -> GroupMemberRecord:
    return GroupMemberRecord(
        group_id=group.id,
        user_id=user_id,
        status=status.value,
        is_initiator=initiator,
        context=answers,
        finish=finish.model_dump(mode="json", exclude_none=True),
        updated_at=now,
    )


async def _check_ready(db: AsyncSession, group: GroupRecord, providers: Providers, now: dt.datetime) -> None:
    """UC-30, шаг 1: каждый ответил или отказался и заполнивших не меньше минимума."""
    await db.flush()
    members = await _members(db, group.id)
    pending = any(m.status in (MemberStatus.INVITED.value, MemberStatus.JOINED.value) for m in members)
    ready = sum(m.status == MemberStatus.READY.value for m in members)
    if not pending and ready >= get_protocol().group_min_ready:
        await _close_collection(db, group, members, providers, now)
    elif not pending:
        await _cancel(db, group, members, "Совместный маршрут отменен: никто не присоединился", now)


async def _close_collection(
    db: AsyncSession,
    group: GroupRecord,
    members: list[GroupMemberRecord],
    providers: Providers,
    now: dt.datetime,
) -> None:
    """UC-30, шаг 4 → UC-31: не успевшим – уведомление, затем варианты и голосование."""
    group.status = GroupStatus.GENERATING.value
    for member in members:
        if member.status in (MemberStatus.INVITED.value, MemberStatus.JOINED.value):
            await _notify(db, group, member.user_id, NotificationType.GROUP_STATUS, "Набор в группу закрыт", now)
    await _deactivate(db, group, NotificationType.GROUP_INVITE)
    try:
        count = await group_planning.build_variants(db, group, members, providers, now)
    except group_planning.NoVariants:
        count = 0
    await db.flush()
    if count == 0:
        await _cancel(db, group, members, "Совместный маршрут отменен: не удалось построить маршрут", now)
    elif count == 1:
        await _decide(db, group, now)
    else:
        group.status = GroupStatus.VOTING.value
        group.voting_ends_at = now + dt.timedelta(seconds=get_protocol().group_vote_s)
        for member in members:
            if member.status == MemberStatus.READY.value:
                await _notify(db, group, member.user_id, NotificationType.VOTING_STARTED, "Голосование началось", now)


async def _decide(db: AsyncSession, group: GroupRecord, now: dt.datetime) -> None:
    """UC-33, шаг 1: больше голосов, затем голос инициатора, затем меньшее отклонение от бюджета."""
    members = await _members(db, group.id)
    variants = await group_planning.variants(db, group.id)
    counts = collections.Counter(m.vote for m in members if m.vote is not None and m.status == MemberStatus.READY.value)
    initiator_vote = next((m.vote for m in members if m.is_initiator), None)

    def rank(variant: GroupVariantRecord) -> tuple[int, int, int]:
        summary = variant.body["summary"]
        assert isinstance(summary, dict)
        duration = summary["duration_s"]
        assert isinstance(duration, int)
        return (-counts[variant.number], 0 if variant.number == initiator_vote else 1, abs(duration - group.budget_s))

    winner = min(variants, key=rank)
    group.status = GroupStatus.DECIDED.value
    group.winner_number = winner.number
    group.decided_at = now
    await group_planning.issue_routes(db, group, members, winner, now)
    await _deactivate(db, group, NotificationType.VOTING_STARTED)
    for member in members:
        if member.status == MemberStatus.READY.value:
            await _notify(db, group, member.user_id, NotificationType.VOTING_RESULT, "Маршрут выбран", now)
    server_event(
        db,
        "group_decided",
        None,
        {
            "group_id": str(group.id),
            "joint": True,
            "winner": winner.number,
            "votes": {str(k): v for k, v in counts.items()},
        },
    )


async def _cancel(
    db: AsyncSession, group: GroupRecord, members: list[GroupMemberRecord], title: str, now: dt.datetime
) -> None:
    group.status = GroupStatus.CANCELLED.value
    await _deactivate(db, group, None)
    for member in members:
        if member.status in ACTIVE_MEMBERS:
            await _notify(db, group, member.user_id, NotificationType.GROUP_STATUS, title, now)
    server_event(db, "group_cancelled", None, {"group_id": str(group.id), "joint": True, "reason": title})


async def _finish(db: AsyncSession, group: GroupRecord, now: dt.datetime) -> None:
    """UC-34, шаг 4: сводка – участники, голоса, средняя оценка, доля посещенных точек."""
    members = await _members(db, group.id)
    walks = list(
        await db.scalars(
            select(WalkRecord).where(WalkRecord.group_id == group.id, WalkRecord.finish_method.is_not(None))
        )
    )
    ratings = [walk.rating for walk in walks if walk.rating is not None]
    shares = [
        float(share)
        for walk in walks
        if walk.stats and isinstance(share := walk.stats.get("visited_share"), int | float)
    ]
    group.status = GroupStatus.FINISHED.value
    group.finished_at = now
    server_event(
        db,
        "group_summary",
        None,
        {
            "group_id": str(group.id),
            "joint": True,
            "participants": sum(m.status == MemberStatus.READY.value for m in members),
            "votes": [m.vote for m in members if m.vote is not None],
            "rating_avg": sum(ratings) / len(ratings) if ratings else None,
            "visited_share_avg": sum(shares) / len(shares) if shares else None,
        },
    )


async def _all_walked(db: AsyncSession, group: GroupRecord) -> bool:
    members = [m for m in await _members(db, group.id) if m.status == MemberStatus.READY.value]
    walked = set(
        await db.scalars(
            select(WalkRecord.user_id).where(
                WalkRecord.group_id == group.id, WalkRecord.status != WalkStatus.IN_PROGRESS.value
            )
        )
    )
    return all(m.user_id in walked for m in members)


async def _variants_view(db: AsyncSession, group: GroupRecord, member: GroupMemberRecord) -> GroupVariants:
    assert group.voting_ends_at is not None
    variants = await group_planning.variants(db, group.id)
    ready = [m for m in await _members(db, group.id) if m.status == MemberStatus.READY.value]
    return GroupVariants(
        variants=[
            GroupVariant(number=v.number, version=RouteVersion.model_validate_json(json.dumps(v.body)))
            for v in variants
        ],
        my_vote=member.vote,
        not_voted_count=sum(m.vote is None for m in ready),
        members_count=len(ready),
        voting_ends_at=group.voting_ends_at,
    )


async def _notify(
    db: AsyncSession,
    group: GroupRecord,
    user_id: uuid.UUID,
    type_: NotificationType,
    title: str,
    now: dt.datetime,
    actor: uuid.UUID | None = None,
) -> None:
    screen = {
        NotificationType.VOTING_STARTED: Screen.VOTE,
        NotificationType.VOTING_RESULT: Screen.GROUP_RESULT,
    }.get(type_, Screen.GROUP)
    await notifications.create(db, user_id, type_, title, None, screen, group.id, now, actor_id=actor)


async def _deactivate(db: AsyncSession, group: GroupRecord, type_: NotificationType | None) -> None:
    """UC-36, ход 5а: записи об отмененной группе или закрытом голосовании становятся неактуальными."""
    query = update(NotificationRecord).where(NotificationRecord.target_id == group.id)
    if type_ is not None:
        query = query.where(NotificationRecord.type == type_.value)
    await db.execute(query.values(is_actual=False))


def _invite_title(initiator: User) -> str:
    return f"{notifications.user_card(initiator).display_name} зовет на совместную прогулку"
