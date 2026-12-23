import datetime as dt
import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.db.models import (
    DailyStepsRecord,
    Friendship,
    LeaderboardResult,
    LeaderboardWeek,
    User,
    UserSettings,
    WalkRecord,
)
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    DailyStepsBatch,
    Leaderboard,
    LeaderboardEntry,
    Metric,
    NotificationType,
    ProblemCode,
    Screen,
    WalkStatus,
)
from walkie_api.services import notifications
from walkie_api.services.events import server_event
from walkie_api.services.friends import MSK, week_start
from walkie_api.settings import get_protocol

# Досинхронизация закрытой недели – до понедельника 12:00 по Москве (UC-27, шаг 4).
SYNC_GRACE = dt.timedelta(hours=12)
WEEK = dt.timedelta(days=7)


async def put_steps(db: AsyncSession, user: User, batch: DailyStepsBatch, now: dt.datetime) -> None:
    """UC-27, шаг 1: дни текущей недели, прошлой – до конца досинхронизации; повтор дня заменяет значение."""
    await _require_joined(db, user)
    today = now.astimezone(MSK).date()
    monday = today - dt.timedelta(days=today.weekday())
    previous_open = (
        now < week_start(now) + SYNC_GRACE and await db.get(LeaderboardWeek, iso_week(monday - WEEK)) is None
    )
    earliest = monday - WEEK if previous_open else monday
    days = {item.date: item.steps for item in batch.days}
    for day in days:
        if day > today:
            raise ApiProblem(ProblemCode.VALIDATION_ERROR, 422, detail=f"{day} is in the future")
        if day < earliest:
            raise ApiProblem(ProblemCode.WEEK_CLOSED, 422, detail=f"{day} is outside the open weeks")
    limit = get_protocol().steps_daily_max
    rows = [
        {"user_id": user.id, "day": day, "steps": steps, "flagged": steps > limit, "updated_at": now}
        for day, steps in days.items()
    ]
    statement = insert(DailyStepsRecord).values(rows)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[DailyStepsRecord.user_id, DailyStepsRecord.day],
            set_={"steps": statement.excluded.steps, "flagged": statement.excluded.flagged, "updated_at": now},
        )
    )
    for day, steps in days.items():
        if steps > limit:
            server_event(db, "steps_flagged", user, {"day": str(day), "steps": steps})
    await db.commit()


async def get(db: AsyncSession, user: User, metric: Metric, week: str | None, now: dt.datetime) -> Leaderboard:
    """S-31: участвующие друзья и сам пользователь; закрытая неделя – из архива."""
    await _require_joined(db, user)
    week = week or iso_week(now.astimezone(MSK).date())
    monday = week_monday(week)
    participants = [user.id, *await _participating_friends(db, user.id)]
    archive = await db.get(LeaderboardWeek, week)
    if archive is not None:
        results = await db.scalars(
            select(LeaderboardResult).where(LeaderboardResult.week == week, LeaderboardResult.user_id.in_(participants))
        )
        values = {row.user_id: (row.steps, row.walks) for row in results}
        values.setdefault(user.id, (0, 0))
    else:
        values = await _values(db, participants, monday)
    cards = {card.id: card for card in await notifications.user_cards(db, set(values))}
    picked = {user_id: steps if metric is Metric.STEPS else walks for user_id, (steps, walks) in values.items()}
    return Leaderboard(
        week=week,
        period_start=monday,
        period_end=monday + dt.timedelta(days=6),
        metric=metric,
        closed=archive is not None,
        updated_at=archive.closed_at if archive is not None else now,
        entries=[
            LeaderboardEntry(rank=rank, user=cards[user_id], value=value, is_me=user_id == user.id)
            for rank, user_id, value in _ranked(picked, {key: card.display_name for key, card in cards.items()})
        ],
    )


async def steps_week(db: AsyncSession, user_id: uuid.UUID, now: dt.datetime) -> int:
    today = now.astimezone(MSK).date()
    values = await _values(db, [user_id], today - dt.timedelta(days=today.weekday()))
    return values[user_id][0]


async def close_week(db: AsyncSession, now: dt.datetime) -> int:
    """Воркер: после досинхронизации прошлая неделя уходит в архив, участникам – "Итоги недели"."""
    if now < week_start(now) + SYNC_GRACE:
        return 0
    monday = (week_start(now) - WEEK).astimezone(MSK).date()
    week = iso_week(monday)
    inserted = await db.execute(
        insert(LeaderboardWeek)
        .values(week=week, closed_at=now)
        .on_conflict_do_nothing()
        .returning(LeaderboardWeek.week)
    )
    if inserted.scalar() is None:
        return 0
    participants = list(await db.scalars(select(UserSettings.user_id).where(UserSettings.leaderboard_enabled)))
    values = await _values(db, participants, monday)
    if values:
        await db.execute(
            insert(LeaderboardResult).values(
                [
                    {"week": week, "user_id": user_id, "steps": steps, "walks": walks}
                    for user_id, (steps, walks) in values.items()
                ]
            )
        )
    for user_id in participants:
        circle = [user_id, *await _participating_friends(db, user_id)]
        steps = {member: values[member][0] for member in circle if member in values}
        rank = next(rank for rank, member, _ in _ranked(steps, {}) if member == user_id)
        await notifications.create(
            db,
            user_id,
            NotificationType.WEEKLY_RESULTS,
            "Итоги недели",
            f"По шагам ты на {rank} месте из {len(steps)}.",
            Screen.LEADERBOARD,
            None,
            now,
        )
    server_event(db, "leaderboard_week_closed", None, {"week": week, "participants": len(participants)})
    await db.commit()
    return len(participants)


def iso_week(day: dt.date) -> str:
    year, number, _ = day.isocalendar()
    return f"{year}-W{number:02d}"


def week_monday(week: str) -> dt.date:
    year, _, number = week.partition("-W")
    try:
        return dt.date.fromisocalendar(int(year), int(number), 1)
    except ValueError as exc:
        raise ApiProblem(ProblemCode.VALIDATION_ERROR, 422, detail=f"{week} is not an ISO week") from exc


async def _require_joined(db: AsyncSession, user: User) -> None:
    settings = await db.get(UserSettings, user.id)
    if settings is None or not settings.leaderboard_enabled:
        raise ApiProblem(ProblemCode.LEADERBOARD_NOT_JOINED, 409)


async def _participating_friends(db: AsyncSession, user_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        await db.scalars(
            select(Friendship.friend_id)
            .join(UserSettings, UserSettings.user_id == Friendship.friend_id)
            .where(Friendship.user_id == user_id, UserSettings.leaderboard_enabled)
        )
    )


async def _values(db: AsyncSession, user_ids: list[uuid.UUID], monday: dt.date) -> dict[uuid.UUID, tuple[int, int]]:
    """Шаги без помеченных значений и завершенные прогулки за неделю с понедельника monday."""
    start = dt.datetime.combine(monday, dt.time(), MSK)
    steps = {
        user_id: value
        for user_id, value in await db.execute(
            select(DailyStepsRecord.user_id, func.sum(DailyStepsRecord.steps))
            .where(
                DailyStepsRecord.user_id.in_(user_ids),
                DailyStepsRecord.day >= monday,
                DailyStepsRecord.day < monday + WEEK,
                DailyStepsRecord.flagged.is_(False),
            )
            .group_by(DailyStepsRecord.user_id)
        )
    }
    walks = {
        user_id: value
        for user_id, value in await db.execute(
            select(WalkRecord.user_id, func.count())
            .where(
                WalkRecord.user_id.in_(user_ids),
                WalkRecord.status == WalkStatus.COMPLETED.value,
                WalkRecord.ended_at >= start,
                WalkRecord.ended_at < start + WEEK,
            )
            .group_by(WalkRecord.user_id)
        )
    }
    return {user_id: (int(steps.get(user_id, 0)), int(walks.get(user_id, 0))) for user_id in user_ids}


def _ranked(values: dict[uuid.UUID, int], names: dict[uuid.UUID, str]) -> list[tuple[int, uuid.UUID, int]]:
    """Места "1, 1, 3": равные значения делят место; внутри – по имени."""
    order = sorted(values, key=lambda key: (-values[key], names.get(key, ""), str(key)))
    ranked: list[tuple[int, uuid.UUID, int]] = []
    for index, key in enumerate(order):
        rank = ranked[-1][0] if ranked and values[key] == ranked[-1][2] else index + 1
        ranked.append((rank, key, values[key]))
    return ranked
