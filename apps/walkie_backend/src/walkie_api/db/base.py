import functools
import typing as t

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from walkie_api.settings import get_settings


class Base(DeclarativeBase):
    pass


@functools.cache
def get_engine() -> AsyncEngine:
    return create_async_engine(get_settings().database_url, pool_pre_ping=True)


@functools.cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def session_dependency() -> t.AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session
