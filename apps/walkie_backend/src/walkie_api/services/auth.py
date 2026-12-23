import datetime as dt
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db.models import AuthIdentity, AuthSession, Registration, User, UserSettings
from walkie_api.integrations.apple import AppleIdentity, AppleTokenInvalid, AppleVerifier
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    AppleSignInRequest,
    AuthResult,
    EmailCodeVerifyRequest,
    ProblemCode,
    RegistrationRequest,
    Session,
    Status,
)
from walkie_api.security import new_token, open_session, session_tokens, token_hash
from walkie_api.services.email_codes import LOGIN, consume_code, normalize_email
from walkie_api.services.events import server_event
from walkie_api.settings import get_protocol, get_settings
from walkie_core.experiment.assign import assign_branch

APPLE = "apple"
EMAIL = "email"


async def verify_apple(verifier: AppleVerifier, identity_token: str) -> AppleIdentity:
    try:
        return await verifier.verify(identity_token)
    except AppleTokenInvalid as exc:
        raise ApiProblem(ProblemCode.APPLE_TOKEN_INVALID, 401) from exc


async def sign_in_with_apple(db: AsyncSession, verifier: AppleVerifier, request: AppleSignInRequest) -> AuthResult:
    """UC-02: запись ищется по Apple ID, затем по подтвержденному адресу; иначе – сессия регистрации."""
    apple = await verify_apple(verifier, request.identity_token)
    identity = await _identity(db, APPLE, apple.sub)
    if identity is None and apple.email and apple.email_verified and not apple.private_relay:
        by_email = await _identity(db, EMAIL, normalize_email(apple.email))
        if by_email is not None:
            # UC-02, ход 2б: Apple ID привязывается к найденной записи, если у нее еще нет Apple ID;
            # иначе вход по подтвержденному адресу без привязки (в записи один Apple ID).
            linked_apple = await db.scalar(
                select(AuthIdentity).where(AuthIdentity.user_id == by_email.user_id, AuthIdentity.kind == APPLE)
            )
            if linked_apple is None:
                db.add(
                    AuthIdentity(
                        user_id=by_email.user_id,
                        kind=APPLE,
                        subject=apple.sub,
                        email=apple.email,
                        private_relay=apple.private_relay,
                        verified_at=utcnow(),
                    )
                )
            identity = by_email
    if identity is not None:
        return await _signed_in(db, identity.user_id, request.device_id, APPLE)
    return await _registration_required(
        db,
        kind=APPLE,
        subject=apple.sub,
        email=apple.email,
        private_relay=apple.private_relay,
        suggested_name=request.full_name,
        device_id=request.device_id,
    )


async def sign_in_with_email(db: AsyncSession, request: EmailCodeVerifyRequest) -> AuthResult:
    """UC-03, шаги 6–7: код верный – вход в существующую запись или сессия регистрации."""
    address = await consume_code(db, LOGIN, str(request.email), request.code, request.device_id, None)
    identity = await _identity(db, EMAIL, address)
    if identity is not None:
        return await _signed_in(db, identity.user_id, request.device_id, EMAIL)
    return await _registration_required(
        db,
        kind=EMAIL,
        subject=address,
        email=address,
        private_relay=False,
        suggested_name=None,
        device_id=request.device_id,
    )


async def complete_registration(db: AsyncSession, request: RegistrationRequest) -> tuple[Session, bool]:
    """UC-04, шаги 2–4. Возвращает сессию и признак, что запись создана сейчас (а не повтор)."""
    registration = await db.get(Registration, token_hash(request.registration_token), with_for_update=True)
    now = utcnow()
    if registration is None:
        raise ApiProblem(ProblemCode.REGISTRATION_EXPIRED, 410)
    if registration.user_id is not None:
        session = await open_session(db, registration.user_id, registration.device_id)
        await db.commit()
        return session, False
    if registration.expires_at <= now:
        raise ApiProblem(ProblemCode.REGISTRATION_EXPIRED, 410)
    existing = await _identity(db, registration.kind, registration.subject)
    if existing is not None:
        # Способ входа успели подключить к другой записи между входом и согласием – входим в нее.
        registration.user_id = existing.user_id
        session = await open_session(db, existing.user_id, registration.device_id)
        await db.commit()
        return session, False
    user = _new_user(request, now)
    db.add(user)
    await db.flush()
    db.add(UserSettings(user_id=user.id))
    db.add(
        AuthIdentity(
            user_id=user.id,
            kind=registration.kind,
            subject=registration.subject,
            email=registration.email,
            private_relay=registration.private_relay,
            verified_at=now,
        )
    )
    registration.user_id = user.id
    _registration_events(db, user, request)
    session = await open_session(db, user.id, registration.device_id)
    await db.commit()
    return session, True


async def decline_registration(db: AsyncSession, registration_token: str) -> None:
    """UC-04, ход 2а: сессия регистрации удаляется, повтор ничего не меняет."""
    registration = await db.get(Registration, token_hash(registration_token))
    if registration is not None and registration.user_id is None:
        await db.delete(registration)
        await db.commit()


async def refresh_session(db: AsyncSession, refresh_token: str) -> Session:
    """Ротация refresh: старый перестает работать, срок сессии продлевается."""
    now = utcnow()
    record = await db.scalar(
        select(AuthSession).where(AuthSession.refresh_hash == token_hash(refresh_token)).with_for_update()
    )
    if record is None or record.revoked_at is not None or record.expires_at <= now:
        raise ApiProblem(ProblemCode.SESSION_REVOKED, 401)
    user = await db.get(User, record.user_id)
    if user is None or user.deleted_at is not None:
        raise ApiProblem(ProblemCode.SESSION_REVOKED, 401)
    refresh = new_token()
    record.refresh_hash = token_hash(refresh)
    record.expires_at = now + dt.timedelta(seconds=get_settings().refresh_ttl_s)
    session = session_tokens(record, refresh, now)
    await db.commit()
    return session


async def logout(db: AsyncSession, session_id: uuid.UUID) -> None:
    record = await db.get(AuthSession, session_id)
    if record is not None and record.revoked_at is None:
        record.revoked_at = utcnow()
        await db.commit()


async def _identity(db: AsyncSession, kind: str, subject: str) -> AuthIdentity | None:
    return await db.scalar(select(AuthIdentity).where(AuthIdentity.kind == kind, AuthIdentity.subject == subject))


async def _signed_in(db: AsyncSession, user_id: uuid.UUID, device_id: uuid.UUID, method: str) -> AuthResult:
    user = await db.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise ApiProblem(ProblemCode.UNAUTHORIZED, 401)
    session = await open_session(db, user_id, device_id)
    server_event(db, "signed_in", user, {"method": method})
    await db.commit()
    return AuthResult(status=Status.SIGNED_IN, session=session)


async def _registration_required(
    db: AsyncSession,
    kind: str,
    subject: str,
    email: str | None,
    private_relay: bool,
    suggested_name: str | None,
    device_id: uuid.UUID,
) -> AuthResult:
    token = new_token()
    db.add(
        Registration(
            token_hash=token_hash(token),
            kind=kind,
            subject=subject,
            email=email,
            private_relay=private_relay,
            suggested_name=suggested_name,
            device_id=device_id,
            expires_at=utcnow() + dt.timedelta(seconds=get_settings().registration_ttl_s),
        )
    )
    await db.commit()
    name = suggested_name.strip()[:30] if suggested_name and suggested_name.strip() else None
    return AuthResult(status=Status.REGISTRATION_REQUIRED, registration_token=token, suggested_name=name)


def _new_user(request: RegistrationRequest, now: dt.datetime) -> User:
    user_id = uuid.uuid4()
    acquisition = request.acquisition
    return User(
        id=user_id,
        context_branch=assign_branch(user_id, get_protocol().branch_salt),
        consent_version=request.consent_version,
        consent_at=now,
        acquisition_source=acquisition.source.value,
        acquisition_link_token=acquisition.link_token,
        acquisition_channel=acquisition.channel,
    )


def _registration_events(db: AsyncSession, user: User, request: RegistrationRequest) -> None:
    acquisition = request.acquisition
    server_event(db, "consent", user, {"consent_version": request.consent_version})
    server_event(db, "branch_c_assigned", user, {"context_branch": user.context_branch.value})
    server_event(
        db,
        "acquisition_channel",
        user,
        {"source": acquisition.source.value, "link_token": acquisition.link_token, "channel": acquisition.channel},
    )
    if acquisition.link_token:
        server_event(
            db, "install_by_link", user, {"source": acquisition.source.value, "link_token": acquisition.link_token}
        )
