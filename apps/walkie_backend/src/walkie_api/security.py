import dataclasses
import datetime as dt
import hashlib
import secrets
import typing as t
import uuid

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db.base import session_dependency
from walkie_api.db.models import AuthSession, User
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import ProblemCode, Session
from walkie_api.settings import get_settings

ALGORITHM = "HS256"

_bearer = HTTPBearer(auto_error=False)


@dataclasses.dataclass(frozen=True)
class Principal:
    user: User
    session_id: uuid.UUID


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


async def open_session(db: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID | None) -> Session:
    """Новая сессия: refresh в БД (хеш), access – JWT с id сессии. Коммит – на вызывающей стороне."""
    now = utcnow()
    refresh = new_token()
    record = AuthSession(
        id=uuid.uuid4(),
        user_id=user_id,
        refresh_hash=token_hash(refresh),
        device_id=device_id,
        created_at=now,
        expires_at=now + dt.timedelta(seconds=get_settings().refresh_ttl_s),
    )
    db.add(record)
    return session_tokens(record, refresh, now)


def session_tokens(record: AuthSession, refresh: str, now: dt.datetime) -> Session:
    settings = get_settings()
    expires = now + dt.timedelta(seconds=settings.access_ttl_s)
    claims = {"sub": str(record.user_id), "sid": str(record.id), "iat": now, "exp": expires}
    access = jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=ALGORITHM)
    return Session(access_token=access, refresh_token=refresh, expires_at=expires, user_id=record.user_id)


async def optional_principal(
    credentials: t.Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: t.Annotated[AsyncSession, Depends(session_dependency)],
) -> Principal | None:
    if credentials is None:
        return None
    user_id, session_id = _decode(credentials.credentials)
    record = await db.get(AuthSession, session_id)
    if record is None or record.revoked_at is not None or record.user_id != user_id:
        raise unauthorized()
    user = await db.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise unauthorized()
    return Principal(user=user, session_id=session_id)


async def current_principal(principal: t.Annotated[Principal | None, Depends(optional_principal)]) -> Principal:
    if principal is None:
        raise unauthorized()
    return principal


async def current_user(principal: t.Annotated[Principal, Depends(current_principal)]) -> User:
    return principal.user


async def optional_user(principal: t.Annotated[Principal | None, Depends(optional_principal)]) -> User | None:
    return principal.user if principal else None


CurrentPrincipal = t.Annotated[Principal, Depends(current_principal)]
CurrentUser = t.Annotated[User, Depends(current_user)]
OptionalUser = t.Annotated[User | None, Depends(optional_user)]
DbSession = t.Annotated[AsyncSession, Depends(session_dependency)]


async def require_social() -> None:
    """Теги friends, leaderboard, groups, notifications за флагом: выключено – 404 feature_disabled."""
    if not get_settings().social_enabled:
        raise ApiProblem(ProblemCode.FEATURE_DISABLED, 404)


def unauthorized() -> ApiProblem:
    return ApiProblem(ProblemCode.UNAUTHORIZED, 401)


def _decode(token: str) -> tuple[uuid.UUID, uuid.UUID]:
    try:
        claims = jwt.decode(token, get_settings().jwt_secret.get_secret_value(), algorithms=[ALGORITHM])
        return uuid.UUID(claims["sub"]), uuid.UUID(claims["sid"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise unauthorized() from exc
