import datetime as dt
import uuid

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.db.models import Device, NotificationRecord, User, UserSettings
from walkie_api.integrations.push import Pusher, PushResult
from walkie_api.schemas.generated import (
    DeviceRegistration,
    MarkReadRequest,
    Notification,
    NotificationList,
    NotificationTarget,
    NotificationType,
    Screen,
    UnreadCount,
    UserCard,
)
from walkie_api.services.events import server_event
from walkie_api.services.pagination import decode_cursor, encode_cursor

PENDING = "pending"
SKIPPED = "skipped"
SENT = "sent"
FAILED = "failed"
DISPLAY_FALLBACK = "Пользователь Walkie"


async def create(
    db: AsyncSession,
    user_id: uuid.UUID,
    type_: NotificationType,
    title: str,
    body: str | None,
    screen: Screen,
    target_id: uuid.UUID | None,
    now: dt.datetime,
    actor_id: uuid.UUID | None = None,
) -> NotificationRecord:
    """UC-36, шаги 1–2: запись в ленте всегда; push – если категория включена, его отправит воркер."""
    record = NotificationRecord(
        id=uuid.uuid4(),
        user_id=user_id,
        type=type_.value,
        title=title,
        body=body,
        target_screen=screen.value,
        target_id=target_id,
        actor_id=actor_id,
        is_actual=True,
        push_status=PENDING if await _category_enabled(db, user_id, type_) else SKIPPED,
        created_at=now,
    )
    db.add(record)
    return record


async def list_notifications(db: AsyncSession, user: User, cursor: str | None, limit: int) -> NotificationList:
    query = select(NotificationRecord).where(NotificationRecord.user_id == user.id)
    position = decode_cursor(cursor)
    if position is not None:
        at, id_ = position
        query = query.where(
            (NotificationRecord.created_at < at)
            | ((NotificationRecord.created_at == at) & (NotificationRecord.id < id_))
        )
    rows = list(
        await db.scalars(
            query.order_by(NotificationRecord.created_at.desc(), NotificationRecord.id.desc()).limit(limit + 1)
        )
    )
    page = rows[:limit]
    actors = {row.actor_id for row in page if row.actor_id is not None}
    cards = {card.id: card for card in await user_cards(db, actors)}
    return NotificationList(
        items=[_view(row, cards.get(row.actor_id) if row.actor_id else None) for row in page],
        unread_count=(await unread_count(db, user)).unread_count,
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None,
    )


async def unread_count(db: AsyncSession, user: User) -> UnreadCount:
    count = await db.scalar(
        select(func.count())
        .select_from(NotificationRecord)
        .where(NotificationRecord.user_id == user.id, NotificationRecord.read_at.is_(None))
    )
    return UnreadCount(unread_count=count or 0)


async def mark_read(db: AsyncSession, user: User, request: MarkReadRequest, now: dt.datetime) -> UnreadCount:
    """Переданные id или все; чужие id игнорируются."""
    query = update(NotificationRecord).where(
        NotificationRecord.user_id == user.id, NotificationRecord.read_at.is_(None)
    )
    if request.ids is not None:
        query = query.where(NotificationRecord.id.in_(request.ids))
    await db.execute(query.values(read_at=now))
    await db.commit()
    return await unread_count(db, user)


async def register_device(
    db: AsyncSession, user: User, device_id: uuid.UUID, registration: DeviceRegistration, now: dt.datetime
) -> None:
    """Повтор и смена токена перезаписывают; установка после смены учетной записи переходит к новой."""
    values = {
        "user_id": user.id,
        "apns_token": registration.apns_token,
        "environment": registration.environment.value,
        "updated_at": now,
    }
    await db.execute(
        insert(Device).values(id=device_id, **values).on_conflict_do_update(index_elements=[Device.id], set_=values)
    )
    await db.commit()


async def unregister_device(db: AsyncSession, user: User, device_id: uuid.UUID) -> None:
    await db.execute(delete(Device).where(Device.id == device_id, Device.user_id == user.id))
    await db.commit()


async def deliver_pending(db: AsyncSession, pusher: Pusher) -> int:
    """Воркер: push по записям pending на все устройства пользователя (UC-36, шаг 2)."""
    records = list(
        await db.scalars(
            select(NotificationRecord)
            .where(NotificationRecord.push_status == PENDING)
            .order_by(NotificationRecord.created_at)
            .with_for_update(skip_locked=True)
        )
    )
    sent = 0
    for record in records:
        devices = list(await db.scalars(select(Device).where(Device.user_id == record.user_id)))
        if not devices:
            record.push_status = SKIPPED
            continue
        data = {"notification_id": str(record.id), "screen": record.target_screen}
        if record.target_id is not None:
            data["id"] = str(record.target_id)
        results = [
            await pusher.send(device.apns_token, device.environment, record.title, record.body, data)
            for device in devices
        ]
        for device, result in zip(devices, results, strict=True):
            if result is PushResult.GONE:
                await db.delete(device)
        delivered = PushResult.SENT in results
        record.push_status = SENT if delivered else FAILED
        if delivered:
            sent += 1
            user = await db.get(User, record.user_id)
            server_event(db, "notification_delivered", user, {"notification_id": str(record.id), "type": record.type})
    await db.commit()
    return sent


async def user_cards(db: AsyncSession, user_ids: set[uuid.UUID]) -> list[UserCard]:
    if not user_ids:
        return []
    users = await db.scalars(select(User).where(User.id.in_(user_ids)))
    return [user_card(user) for user in users]


def user_card(user: User) -> UserCard:
    return UserCard(id=user.id, display_name=user.display_name or DISPLAY_FALLBACK)


async def _category_enabled(db: AsyncSession, user_id: uuid.UUID, type_: NotificationType) -> bool:
    settings = await db.get(UserSettings, user_id)
    if settings is None:
        return True
    match type_:
        case NotificationType.FRIEND_ACCEPTED | NotificationType.GROUP_INVITE:
            return settings.notify_invites
        case NotificationType.GROUP_STATUS | NotificationType.VOTING_STARTED | NotificationType.VOTING_RESULT:
            return settings.notify_joint_routes
        case NotificationType.RATING_REMINDER:
            return settings.notify_rating_reminder
        case NotificationType.WEEKLY_RESULTS:
            return settings.notify_weekly_results


def _view(record: NotificationRecord, actor: UserCard | None) -> Notification:
    return Notification(
        id=record.id,
        type=NotificationType(record.type),
        title=record.title,
        body=record.body,
        created_at=record.created_at,
        read=record.read_at is not None,
        is_actual=record.is_actual,
        target=NotificationTarget(screen=Screen(record.target_screen), id=record.target_id),
        actor=actor,
    )
