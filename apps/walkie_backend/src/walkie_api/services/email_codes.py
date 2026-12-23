import datetime as dt
import hashlib
import secrets
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db.models import EmailCode, User
from walkie_api.integrations.mail import MailSender, MailUnavailable
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import EmailCodeSent, ProblemCode
from walkie_api.services.events import server_event
from walkie_api.settings import get_settings

LOGIN = "login"
LINK = "link"
DEVICE_WINDOW_S = 3600


def normalize_email(address: str) -> str:
    return address.strip().lower()


async def issue_code(
    db: AsyncSession,
    mail: MailSender,
    purpose: str,
    address: str,
    device_id: uuid.UUID,
    request_id: uuid.UUID,
    user: User | None,
) -> EmailCodeSent:
    """Код из шести цифр на 10 минут (UC-03, шаги 3–4). Повтор request_id не шлет второе письмо."""
    settings = get_settings()
    address = normalize_email(address)
    existing = await db.scalar(select(EmailCode).where(EmailCode.request_id == request_id))
    if existing is not None:
        return EmailCodeSent(expires_at=existing.expires_at, resend_available_at=existing.resend_available_at)
    now = utcnow()
    await _check_limits(db, address, device_id, now, user)
    code = settings.fake_email_code if settings.is_fake("mail") else f"{secrets.randbelow(10**6):06d}"
    record = EmailCode(
        request_id=request_id,
        purpose=purpose,
        user_id=user.id if user else None,
        email=address,
        device_id=device_id,
        code_hash=_hash(address, code),
        created_at=now,
        expires_at=now + dt.timedelta(seconds=settings.email_code_ttl_s),
        resend_available_at=now + dt.timedelta(seconds=settings.email_resend_after_s),
    )
    db.add(record)
    try:
        await mail.send(address, "Код для входа в Walkie", f"Твой код: {code}. Он действует 10 минут.")
    except MailUnavailable as exc:
        await db.rollback()
        raise ApiProblem(ProblemCode.EMAIL_UNAVAILABLE, 503) from exc
    await db.commit()
    return EmailCodeSent(expires_at=record.expires_at, resend_available_at=record.resend_available_at)


async def consume_code(
    db: AsyncSession, purpose: str, address: str, code: str, device_id: uuid.UUID, user: User | None
) -> str:
    """Проверка кода в той же сессии устройства (UC-03, шаги 6–7). Возвращает нормализованный адрес."""
    settings = get_settings()
    address = normalize_email(address)
    now = utcnow()
    query = (
        select(EmailCode)
        .where(
            EmailCode.email == address,
            EmailCode.device_id == device_id,
            EmailCode.purpose == purpose,
            EmailCode.consumed_at.is_(None),
        )
        .order_by(EmailCode.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if user is not None:
        query = query.where(EmailCode.user_id == user.id)
    record = await db.scalar(query)
    if record is None or record.expires_at <= now or record.attempts >= settings.email_code_attempts:
        raise ApiProblem(ProblemCode.CODE_EXPIRED, 410)
    if not secrets.compare_digest(record.code_hash, _hash(address, code)):
        record.attempts += 1
        left = settings.email_code_attempts - record.attempts
        if left <= 0:
            record.consumed_at = now
        await db.commit()
        raise ApiProblem(ProblemCode.CODE_INVALID, 422, attempts_left=max(left, 0))
    record.consumed_at = now
    return address


async def _check_limits(
    db: AsyncSession, address: str, device_id: uuid.UUID, now: dt.datetime, user: User | None
) -> None:
    settings = get_settings()
    window_start = now - dt.timedelta(seconds=settings.email_codes_window_s)
    recent = list(
        await db.scalars(
            select(EmailCode.created_at)
            .where(EmailCode.email == address, EmailCode.created_at > window_start)
            .order_by(EmailCode.created_at)
        )
    )
    retry_after: float | None = None
    if len(recent) >= settings.email_codes_per_address:
        retry_after = (recent[0] + dt.timedelta(seconds=settings.email_codes_window_s) - now).total_seconds()
    elif recent and recent[-1] + dt.timedelta(seconds=settings.email_resend_after_s) > now:
        retry_after = (recent[-1] + dt.timedelta(seconds=settings.email_resend_after_s) - now).total_seconds()
    else:
        device_count = await db.scalar(
            select(func.count())
            .select_from(EmailCode)
            .where(
                EmailCode.device_id == device_id,
                EmailCode.created_at > now - dt.timedelta(seconds=DEVICE_WINDOW_S),
            )
        )
        if (device_count or 0) >= settings.email_codes_per_device:
            retry_after = DEVICE_WINDOW_S
    if retry_after is None:
        return
    # Превышение лимита – возможный перебор, пишется в журнал (UC-03, шаг 3).
    server_event(db, "email_code_rate_limited", user, {"device_id": str(device_id)})
    await db.commit()
    raise ApiProblem(ProblemCode.CODE_RATE_LIMITED, 429, retry_after_s=max(int(retry_after) + 1, 1))


def _hash(address: str, code: str) -> str:
    return hashlib.sha256(f"{address}:{code}".encode()).hexdigest()
