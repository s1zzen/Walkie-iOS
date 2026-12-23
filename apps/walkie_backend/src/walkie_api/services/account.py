import hashlib
import logging
import uuid

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db.models import AuthIdentity, Event, Route, User, UserSettings, WalkRecord
from walkie_api.integrations.apple import AppleVerifier
from walkie_api.integrations.mail import MailSender, MailUnavailable
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    AppleSignInRequest,
    AuthMethods,
    ContextBranch,
    Me,
    MeStats,
    NotificationSettings,
    Onboarding,
    ProblemCode,
    ProIntentRequest,
    ProStatus,
    ResumeKind,
    ResumeState,
    RouteStatus,
    RoutesVisibility,
    Settings,
    SettingsPatch,
    Step,
    WalkStatus,
)
from walkie_api.services import context, leaderboard, profile, walks
from walkie_api.services.auth import APPLE, EMAIL, verify_apple
from walkie_api.services.email_codes import LINK, consume_code
from walkie_api.services.events import server_event
from walkie_api.settings import get_settings

logger = logging.getLogger(__name__)

NAME_MAX = 30
SECOND_METHOD_AFTER_WALKS = 3


async def me(db: AsyncSession, user: User) -> Me:
    stats = await user_stats(db, user)
    identities = await _identities(db, user.id)
    return Me(
        id=user.id,
        display_name=user.display_name,
        context_branch=ContextBranch(user.context_branch.value),
        onboarding=Onboarding(
            name_set=user.display_name is not None, profile_confirmed=await profile.is_confirmed(db, user.id)
        ),
        stats=stats,
        pro=_pro_status(user),
        second_method_prompt_due=(
            len(identities) == 1
            and stats.walks_completed >= SECOND_METHOD_AFTER_WALKS
            and user.second_method_prompt_shown_at is None
        ),
        created_at=user.created_at,
    )


async def user_stats(db: AsyncSession, user: User) -> MeStats:
    """Плитки S-38: завершенные прогулки, дистанция, шаги текущей недели и средняя оценка закрытых."""
    closed = WalkRecord.user_id == user.id, WalkRecord.finish_method.is_not(None)
    completed = await db.scalar(
        select(func.count()).select_from(WalkRecord).where(*closed, WalkRecord.status == WalkStatus.COMPLETED.value)
    )
    distance = await db.scalar(
        select(func.coalesce(func.sum(WalkRecord.stats["distance_m"].as_integer()), 0)).where(*closed)
    )
    rating = await db.scalar(select(func.avg(WalkRecord.rating)).where(*closed, WalkRecord.rating.is_not(None)))
    return MeStats(
        walks_completed=completed or 0,
        distance_total_m=int(distance or 0),
        steps_week=await leaderboard.steps_week(db, user.id, utcnow()),
        rating_avg=round(float(rating), 2) if rating is not None else None,
    )


async def rename(db: AsyncSession, user: User, display_name: str) -> Me:
    name = display_name.strip()
    if not 1 <= len(name) <= NAME_MAX:
        raise ApiProblem(ProblemCode.NAME_INVALID, 422)
    user.display_name = name
    await db.commit()
    return await me(db, user)


async def delete_account(db: AsyncSession, user: User) -> None:
    """UC-38: строки пользователя удаляются каскадом, в журнале user_id заменяется необратимым псевдонимом."""
    pseudonym = _pseudonym(user.id)
    await db.execute(update(Event).where(Event.user_id == user.id).values(user_id=pseudonym))
    server_event(db, "account_deleted", None, {"pseudonym": str(pseudonym)})
    await db.execute(delete(User).where(User.id == user.id))
    await db.commit()


async def get_settings_view(db: AsyncSession, user: User) -> Settings:
    return _settings_view(await _settings(db, user))


async def patch_settings(db: AsyncSession, user: User, patch: SettingsPatch) -> Settings:
    record = await _settings(db, user)
    if patch.routes_visibility is not None:
        record.routes_visibility = patch.routes_visibility.value
    if patch.leaderboard_enabled is not None:
        if patch.leaderboard_enabled and not record.leaderboard_enabled:
            record.leaderboard_joined_at = utcnow()
            server_event(db, "leaderboard_joined", user)
        if not patch.leaderboard_enabled and record.leaderboard_enabled:
            server_event(db, "leaderboard_left", user)
        record.leaderboard_enabled = patch.leaderboard_enabled
    if patch.notifications is not None:
        record.notify_invites = patch.notifications.invites
        record.notify_joint_routes = patch.notifications.joint_routes
        record.notify_rating_reminder = patch.notifications.rating_reminder
        record.notify_weekly_results = patch.notifications.weekly_results
    await db.commit()
    return _settings_view(record)


async def auth_methods(db: AsyncSession, user: User) -> AuthMethods:
    identities = {identity.kind: identity for identity in await _identities(db, user.id)}
    apple = identities.get(APPLE)
    email = identities.get(EMAIL)
    return AuthMethods(
        apple_linked=apple is not None,
        apple_private_relay=apple.private_relay if apple else None,
        email=email.subject if email else None,
    )


async def link_apple(db: AsyncSession, verifier: AppleVerifier, user: User, request: AppleSignInRequest) -> AuthMethods:
    """UC-08, шаги 3–5: Apple ID не должен быть привязан к другой записи."""
    apple = await verify_apple(verifier, request.identity_token)
    taken = await db.scalar(select(AuthIdentity).where(AuthIdentity.kind == APPLE, AuthIdentity.subject == apple.sub))
    if taken is not None and taken.user_id != user.id:
        raise ApiProblem(ProblemCode.AUTH_METHOD_TAKEN, 409)
    current = await _identity_of(db, user.id, APPLE)
    if current is None:
        db.add(
            AuthIdentity(
                user_id=user.id,
                kind=APPLE,
                subject=apple.sub,
                email=apple.email,
                private_relay=apple.private_relay,
                verified_at=utcnow(),
            )
        )
        server_event(db, "auth_method_added", user, {"method": APPLE})
        await db.commit()
    return await auth_methods(db, user)


async def ensure_email_free(db: AsyncSession, user: User, address: str) -> None:
    taken = await db.scalar(select(AuthIdentity).where(AuthIdentity.kind == EMAIL, AuthIdentity.subject == address))
    if taken is not None and taken.user_id != user.id:
        raise ApiProblem(ProblemCode.AUTH_METHOD_TAKEN, 409)


async def link_email(
    db: AsyncSession, mail: MailSender, user: User, address: str, code: str, device_id: uuid.UUID
) -> AuthMethods:
    """UC-08, шаг 4 и ход 3а: добавление или смена почты; на старый адрес – уведомление о смене."""
    address = await consume_code(db, LINK, address, code, device_id, user)
    await ensure_email_free(db, user, address)
    current = await _identity_of(db, user.id, EMAIL)
    previous = current.subject if current else None
    if current is None:
        db.add(AuthIdentity(user_id=user.id, kind=EMAIL, subject=address, email=address, verified_at=utcnow()))
        server_event(db, "auth_method_added", user, {"method": EMAIL})
    elif current.subject != address:
        current.subject = address
        current.email = address
        current.verified_at = utcnow()
        server_event(db, "auth_email_changed", user)
    await db.commit()
    if previous and previous != address:
        try:
            await mail.send(previous, "Адрес для входа в Walkie изменен", f"Теперь для входа используется {address}.")
        except MailUnavailable:
            # Смена уже сохранена; уведомление на старый адрес не критично для входа.
            logger.warning("email change notice to the previous address failed", exc_info=True)
    return await auth_methods(db, user)


async def mark_second_method_prompt(db: AsyncSession, user: User) -> None:
    if user.second_method_prompt_shown_at is None:
        user.second_method_prompt_shown_at = utcnow()
        await db.commit()


async def register_pro_intent(db: AsyncSession, user: User, request: ProIntentRequest) -> ProStatus:
    """UC-40, шаг 4: только отметка намерения, платежей нет; повтор ничего не меняет (ход 3б)."""
    if user.pro_intent_at is None:
        user.pro_intent_at = utcnow()
        server_event(db, "pro_subscribe_tap", user, {"entry": request.entry.value})
        await db.commit()
    return _pro_status(user)


async def resume_state(db: AsyncSession, user: User) -> ResumeState:
    """UC-37: активная прогулка, затем незавершенный черновик, затем начатая анкета профиля."""
    walk = await walks.active(db, user.id)
    if walk is not None:
        return ResumeState(
            kind=ResumeKind.ACTIVE_WALK,
            walk_id=walk.id,
            route_id=walk.route_id,
            walk_progress=await walks.progress(db, walk),
        )
    draft = await db.scalar(
        select(Route)
        .where(Route.user_id == user.id, Route.status == RouteStatus.DRAFT.value)
        .order_by(Route.updated_at.desc())
        .limit(1)
    )
    if draft is not None:
        if draft.start is None or draft.budget_s is None:
            step = Step.PARAMS
        elif not await context.is_complete(db, user, draft):
            step = Step.CONTEXT
        else:
            step = Step.GENERATION
        return ResumeState(kind=ResumeKind.ROUTE_DRAFT, route_id=draft.id, step=step)
    started, question_id = await profile.resume_question(db, user.id)
    if started:
        return ResumeState(kind=ResumeKind.PROFILE_QUESTIONNAIRE, question_id=question_id)
    return ResumeState(kind=ResumeKind.NONE)


def _pro_status(user: User) -> ProStatus:
    return ProStatus(in_early_access=user.pro_intent_at is not None, intent_at=user.pro_intent_at)


async def _settings(db: AsyncSession, user: User) -> UserSettings:
    record = await db.get(UserSettings, user.id)
    if record is None:
        record = UserSettings(
            user_id=user.id,
            routes_visibility=RoutesVisibility.FRIENDS.value,
            leaderboard_enabled=False,
            notify_invites=True,
            notify_joint_routes=True,
            notify_rating_reminder=True,
            notify_weekly_results=True,
        )
        db.add(record)
        await db.flush()
    return record


def _settings_view(record: UserSettings) -> Settings:
    return Settings(
        routes_visibility=RoutesVisibility(record.routes_visibility),
        leaderboard_enabled=record.leaderboard_enabled,
        leaderboard_joined_at=record.leaderboard_joined_at if record.leaderboard_enabled else None,
        notifications=NotificationSettings(
            invites=record.notify_invites,
            joint_routes=record.notify_joint_routes,
            rating_reminder=record.notify_rating_reminder,
            weekly_results=record.notify_weekly_results,
        ),
    )


async def _identities(db: AsyncSession, user_id: uuid.UUID) -> list[AuthIdentity]:
    return list(await db.scalars(select(AuthIdentity).where(AuthIdentity.user_id == user_id)))


async def _identity_of(db: AsyncSession, user_id: uuid.UUID, kind: str) -> AuthIdentity | None:
    return await db.scalar(select(AuthIdentity).where(AuthIdentity.user_id == user_id, AuthIdentity.kind == kind))


def _pseudonym(user_id: uuid.UUID) -> uuid.UUID:
    salt = get_settings().pseudonym_salt.get_secret_value()
    return uuid.UUID(bytes=hashlib.sha256(f"{salt}:{user_id}".encode()).digest()[:16], version=4)
