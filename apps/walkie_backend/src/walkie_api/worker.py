"""Воркер: зависшие прогулки, напоминание об оценке, закрытие недели рейтинга, push. Время – аргумент тика."""

import asyncio
import datetime as dt
import logging

from walkie_api.clock import utcnow
from walkie_api.db.base import get_sessionmaker
from walkie_api.integrations import get_catalog, get_pusher, get_router, get_weather
from walkie_api.services import groups, leaderboard, notifications, walks
from walkie_api.services.providers import Providers

logger = logging.getLogger(__name__)

TICK_INTERVAL_S = 15


def providers() -> Providers:
    return Providers(get_catalog(), get_router(), get_weather())


async def tick(now: dt.datetime) -> dict[str, int]:
    async with get_sessionmaker()() as db:
        closed = await walks.close_stale(db, now)
        reminded = await walks.remind_ratings(db, now)
        week_participants = await leaderboard.close_week(db, now)
        group_counts = await groups.tick(db, providers(), now)
        pushed = await notifications.deliver_pending(db, get_pusher())
    return {
        "stale_closed": closed,
        "rating_reminders": reminded,
        "week_closed_participants": week_participants,
        **group_counts,
        "pushes_sent": pushed,
    }


async def run() -> None:
    while True:
        try:
            result = await tick(utcnow())
            if any(result.values()):
                logger.info("worker tick: %s", result)
        except Exception:
            # Сбой одного тика не останавливает воркер: следующий тик повторит ту же выборку.
            logger.exception("worker tick failed")
        await asyncio.sleep(TICK_INTERVAL_S)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())


if __name__ == "__main__":
    main()
