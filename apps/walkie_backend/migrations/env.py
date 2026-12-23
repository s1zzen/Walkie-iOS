import asyncio

from alembic import context
from sqlalchemy.engine import Connection

from walkie_api.db import models  # noqa: F401  регистрирует таблицы в metadata
from walkie_api.db.base import Base, get_engine

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    from walkie_api.settings import get_settings

    context.configure(url=get_settings().database_url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    async with get_engine().connect() as connection:
        await connection.run_sync(do_run_migrations)
    await get_engine().dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
