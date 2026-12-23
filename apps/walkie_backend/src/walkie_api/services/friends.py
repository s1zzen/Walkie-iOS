import datetime as dt
import json
import secrets
import uuid

from pydantic import AnyUrl
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db.models import Friendship, RouteVersionRecord, ShareLink, User, UserSettings, WalkRecord
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    AcquisitionSource,
    FriendInvite,
    FriendInviteStatus,
    FriendList,
    FriendListItem,
    FriendProfile,
    FriendRoute,
    InviteLink,
    NotificationType,
    ProblemCode,
    PublicPlace,
    RoutesVisibility,
    RouteVersion,
    Screen,
    WalkStatus,
)
from walkie_api.services import groups, notifications, sharing
from walkie_api.services.events import server_event
from walkie_api.services.pagination import decode_cursor, encode_cursor
from walkie_api.settings import get_protocol

# Неделя рейтинга и "пройдено за неделю": пн 00:00 по Москве.
MSK = dt.timezone(dt.timedelta(hours=3))


async def invite_link(db: AsyncSession, user: User, now: dt.datetime) -> InviteLink:
    """UC-22, шаг 2: действующая ссылка или новая."""
    link = await db.scalar(
        select(ShareLink)
        .where(
            ShareLink.user_id == user.id,
            ShareLink.kind == AcquisitionSource.FRIEND_INVITE.value,
            ShareLink.revoked_at.is_(None),
            ShareLink.expires_at > now,
        )
        .order_by(ShareLink.created_at.desc())
        .limit(1)
    )
    if link is None:
        link = _new_link(db, user, now)
        await db.commit()
    return _link_view(link)


async def reset_invite_link(db: AsyncSession, user: User, now: dt.datetime) -> InviteLink:
    """UC-22, ход 2а: старые ссылки перестают работать."""
    links = await db.scalars(
        select(ShareLink).where(
            ShareLink.user_id == user.id,
            ShareLink.kind == AcquisitionSource.FRIEND_INVITE.value,
            ShareLink.revoked_at.is_(None),
        )
    )
    for old in links:
        old.revoked_at = now
    link = _new_link(db, user, now)
    server_event(db, "invite_link_reset", user, {"token": link.token})
    await db.commit()
    return _link_view(link)


async def invite(db: AsyncSession, user: User, token: str, now: dt.datetime) -> FriendInvite:
    """UC-23, шаги 3–4: состояние заявки по токену."""
    link, inviter = await _invite_link(db, token)
    sharing.opened(db, user, link, "app")
    status = await _invite_status(db, user, link, now)
    await db.commit()
    return FriendInvite(
        status=status,
        inviter=notifications.user_card(inviter),
        inviter_walks_completed=await _walks_completed(db, inviter.id),
    )


async def accept(db: AsyncSession, user: User, token: str, now: dt.datetime) -> FriendListItem:
    """UC-23, шаги 5–6: взаимная связь; пригласившему – запись в ленте и push. Повтор возвращает ту же связь."""
    link, inviter = await _invite_link(db, token)
    status = await _invite_status(db, user, link, now)
    if status is FriendInviteStatus.OWN:
        raise ApiProblem(ProblemCode.INVITE_OWN, 409)
    if status is FriendInviteStatus.EXPIRED:
        raise ApiProblem(ProblemCode.INVITE_EXPIRED, 410)
    if status is FriendInviteStatus.VALID:
        rows = [
            {"user_id": user.id, "friend_id": inviter.id, "created_at": now},
            {"user_id": inviter.id, "friend_id": user.id, "created_at": now},
        ]
        await db.execute(insert(Friendship).values(rows).on_conflict_do_nothing())
        await notifications.create(
            db,
            inviter.id,
            NotificationType.FRIEND_ACCEPTED,
            f"{notifications.user_card(user).display_name} принял(а) заявку в друзья",
            None,
            Screen.FRIEND_PROFILE,
            user.id,
            now,
            actor_id=user.id,
        )
        server_event(db, "friend_added", user, {"friend_id": str(inviter.id), "token": link.token})
        await db.commit()
    return (await _items(db, [inviter]))[0]


async def decline(db: AsyncSession, user: User, token: str) -> None:
    """UC-23, ход 5а: пригласивший не уведомляется."""
    link = await db.get(ShareLink, token)
    if link is not None and link.kind == AcquisitionSource.FRIEND_INVITE.value:
        server_event(db, "friend_invite_declined", user, {"token": link.token})
        await db.commit()


async def list_friends(db: AsyncSession, user: User) -> FriendList:
    """S-27: по последней активности, без активности – в конце."""
    friends = list(
        await db.scalars(
            select(User).join(Friendship, Friendship.friend_id == User.id).where(Friendship.user_id == user.id)
        )
    )
    items = await _items(db, friends)
    epoch = dt.datetime.min.replace(tzinfo=dt.UTC)
    items.sort(key=lambda item: (item.last_active_at or epoch, item.user.id), reverse=True)
    return FriendList(items=items)


async def profile(
    db: AsyncSession, user: User, friend_id: uuid.UUID, cursor: str | None, limit: int, now: dt.datetime
) -> FriendProfile:
    """S-30: всего и за неделю; маршруты – только места. "Только я" – маршруты скрыты."""
    friend = await friend_of(db, user, friend_id)
    settings = await db.get(UserSettings, friend.id)
    hidden = settings is not None and settings.routes_visibility == RoutesVisibility.ONLY_ME.value
    routes, next_cursor = ([], None) if hidden else await _routes(db, friend.id, cursor, limit)
    return FriendProfile(
        user=notifications.user_card(friend),
        walks_total=await _walks_completed(db, friend.id),
        walks_week=await _walks_completed(db, friend.id, since=week_start(now)),
        routes_hidden=hidden,
        routes=routes,
        next_cursor=next_cursor,
    )


async def remove(db: AsyncSession, user: User, friend_id: uuid.UUID) -> None:
    """UC-25: связь удаляется с обеих сторон без уведомления, приглашения в группы между ними отменяются."""
    friend = await friend_of(db, user, friend_id)
    await db.execute(
        delete(Friendship).where(
            ((Friendship.user_id == user.id) & (Friendship.friend_id == friend.id))
            | ((Friendship.user_id == friend.id) & (Friendship.friend_id == user.id))
        )
    )
    await groups.drop_invites_between(db, user.id, friend.id, utcnow())
    server_event(db, "friend_removed", user, {"friend_id": str(friend.id)})
    await db.commit()


async def friend_of(db: AsyncSession, user: User, friend_id: uuid.UUID) -> User:
    if not await are_friends(db, user.id, friend_id):
        raise ApiProblem(ProblemCode.FRIEND_NOT_FOUND, 404)
    friend = await db.get(User, friend_id)
    assert friend is not None
    return friend


async def are_friends(db: AsyncSession, user_id: uuid.UUID, other_id: uuid.UUID) -> bool:
    return await db.get(Friendship, (user_id, other_id)) is not None


def week_start(now: dt.datetime) -> dt.datetime:
    local = now.astimezone(MSK)
    monday = (local - dt.timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday.astimezone(dt.UTC)


def _new_link(db: AsyncSession, user: User, now: dt.datetime) -> ShareLink:
    link = ShareLink(
        token=secrets.token_urlsafe(sharing.TOKEN_BYTES),
        kind=AcquisitionSource.FRIEND_INVITE.value,
        user_id=user.id,
        created_at=now,
        expires_at=now + dt.timedelta(seconds=get_protocol().invite_link_ttl_s),
    )
    db.add(link)
    return link


def _link_view(link: ShareLink) -> InviteLink:
    assert link.expires_at is not None
    url = sharing.link_url(sharing.INVITE_PATH, link.token)
    return InviteLink(
        token=link.token,
        url=AnyUrl(url),
        expires_at=link.expires_at,
        share_text=f"Давай гулять вместе в Walkie: {url}",
    )


async def _invite_link(db: AsyncSession, token: str) -> tuple[ShareLink, User]:
    link = await db.get(ShareLink, token)
    if link is None or link.kind != AcquisitionSource.FRIEND_INVITE.value:
        raise ApiProblem(ProblemCode.LINK_NOT_FOUND, 404)
    inviter = await db.get(User, link.user_id)
    assert inviter is not None
    return link, inviter


async def _invite_status(db: AsyncSession, user: User, link: ShareLink, now: dt.datetime) -> FriendInviteStatus:
    if link.user_id == user.id:
        return FriendInviteStatus.OWN
    if await are_friends(db, user.id, link.user_id):
        return FriendInviteStatus.ALREADY_FRIENDS
    if link.revoked_at is not None or (link.expires_at is not None and link.expires_at <= now):
        return FriendInviteStatus.EXPIRED
    return FriendInviteStatus.VALID


async def _items(db: AsyncSession, friends: list[User]) -> list[FriendListItem]:
    if not friends:
        return []
    ids = [friend.id for friend in friends]
    completed = func.count().filter(WalkRecord.status == WalkStatus.COMPLETED.value)
    active = func.max(func.coalesce(WalkRecord.ended_at, WalkRecord.last_activity_at))
    stats = {
        user_id: (count, last)
        for user_id, count, last in await db.execute(
            select(WalkRecord.user_id, completed, active)
            .where(WalkRecord.user_id.in_(ids))
            .group_by(WalkRecord.user_id)
        )
    }
    return [
        FriendListItem(
            user=notifications.user_card(friend),
            walks_completed=stats.get(friend.id, (0, None))[0],
            last_active_at=stats.get(friend.id, (0, None))[1],
        )
        for friend in friends
    ]


async def _walks_completed(db: AsyncSession, user_id: uuid.UUID, since: dt.datetime | None = None) -> int:
    query = (
        select(func.count())
        .select_from(WalkRecord)
        .where(WalkRecord.user_id == user_id, WalkRecord.status == WalkStatus.COMPLETED.value)
    )
    if since is not None:
        query = query.where(WalkRecord.ended_at >= since)
    return await db.scalar(query) or 0


async def _routes(
    db: AsyncSession, friend_id: uuid.UUID, cursor: str | None, limit: int
) -> tuple[list[FriendRoute], str | None]:
    """Маршрут – по последней завершенной прогулке на нем, новые сверху."""
    latest = (
        select(WalkRecord)
        .where(WalkRecord.user_id == friend_id, WalkRecord.status == WalkStatus.COMPLETED.value)
        .order_by(WalkRecord.route_id, WalkRecord.ended_at.desc())
        .distinct(WalkRecord.route_id)
        .subquery()
    )
    query = select(latest.c.id, latest.c.route_id, latest.c.version_id, latest.c.ended_at)
    position = decode_cursor(cursor)
    if position is not None:
        at, id_ = position
        query = query.where((latest.c.ended_at < at) | ((latest.c.ended_at == at) & (latest.c.id < id_)))
    rows = list(await db.execute(query.order_by(latest.c.ended_at.desc(), latest.c.id.desc()).limit(limit + 1)))
    page = rows[:limit]
    routes = []
    for _, route_id, version_id, ended_at in page:
        record = await db.get(RouteVersionRecord, version_id)
        assert record is not None
        version = RouteVersion.model_validate_json(json.dumps(record.body))
        routes.append(
            FriendRoute(
                route_id=route_id,
                title=version.title,
                walked_at=ended_at,
                duration_s=version.summary.duration_s,
                distance_m=version.summary.distance_m,
                places=[
                    PublicPlace(
                        order=stop.order,
                        name=stop.place.name,
                        interest=stop.place.interest,
                        location=stop.place.location,
                    )
                    for stop in version.stops
                ],
            )
        )
    last = page[-1] if page else None
    next_cursor = encode_cursor(last.ended_at, last.id) if last is not None and len(rows) > limit else None
    return routes, next_cursor
