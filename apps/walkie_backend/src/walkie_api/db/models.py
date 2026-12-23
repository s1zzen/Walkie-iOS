import datetime as dt
import uuid

from pydantic import JsonValue
from sqlalchemy import JSON, Boolean, Date, DateTime, Enum, Float, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from walkie_api.db.base import Base
from walkie_core.experiment.assign import ContextBranch

JsonColumn = JSON().with_variant(JSONB(), "postgresql")
Timestamp = DateTime(timezone=True)


def _user_fk() -> ForeignKey:
    # Данные пользователя удаляются вместе с ним (UC-38), журнал событий обезличивается отдельно.
    return ForeignKey("users.id", ondelete="CASCADE")


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String(30))
    context_branch: Mapped[ContextBranch] = mapped_column(Enum(ContextBranch, name="context_branch"))
    consent_version: Mapped[str | None] = mapped_column(String(32))
    consent_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    acquisition_source: Mapped[str | None] = mapped_column(String(16))
    acquisition_link_token: Mapped[str | None] = mapped_column(String(64))
    acquisition_channel: Mapped[str | None] = mapped_column(String(64))
    is_internal: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    pro_intent_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    pro_auto_shown_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    second_method_prompt_shown_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp, server_default=func.now())
    deleted_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)


class AuthIdentity(Base):
    """Способ входа: apple (subject = sub из токена) или email (subject = адрес в нижнем регистре)."""

    __tablename__ = "auth_identities"
    __table_args__ = (UniqueConstraint("kind", "subject"), UniqueConstraint("user_id", "kind"))

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), index=True)
    kind: Mapped[str] = mapped_column(String(8))
    subject: Mapped[str] = mapped_column(String(254))
    email: Mapped[str | None] = mapped_column(String(254))
    private_relay: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class EmailCode(Base):
    """Код из письма: purpose login – вход, link – добавление или смена почты у user_id."""

    __tablename__ = "email_codes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    request_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    purpose: Mapped[str] = mapped_column(String(8))
    user_id: Mapped[uuid.UUID | None] = mapped_column(_user_fk())
    email: Mapped[str] = mapped_column(String(254), index=True)
    device_id: Mapped[uuid.UUID] = mapped_column(index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    expires_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    resend_available_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    consumed_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)


class Registration(Base):
    """Сессия регистрации до согласия (UC-04). user_id ставится после создания записи – для повторов."""

    __tablename__ = "registrations"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    subject: Mapped[str] = mapped_column(String(254))
    email: Mapped[str | None] = mapped_column(String(254))
    private_relay: Mapped[bool] = mapped_column(Boolean, default=False)
    suggested_name: Mapped[str | None] = mapped_column(String(64))
    device_id: Mapped[uuid.UUID]
    expires_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    user_id: Mapped[uuid.UUID | None] = mapped_column(_user_fk())


class AuthSession(Base):
    __tablename__ = "sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), index=True)
    refresh_hash: Mapped[str] = mapped_column(String(64), unique=True)
    device_id: Mapped[uuid.UUID | None]
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    expires_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)


class UserSettings(Base):
    __tablename__ = "settings"

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    routes_visibility: Mapped[str] = mapped_column(String(8), default="friends")
    leaderboard_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    leaderboard_joined_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    notify_invites: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_joint_routes: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_rating_reminder: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_weekly_results: Mapped[bool] = mapped_column(Boolean, default=True)


class Event(Base):
    """Журнал событий для метрик (UC-39), только добавление."""

    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(8))
    user_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    install_id: Mapped[uuid.UUID | None]
    context_branch: Mapped[ContextBranch | None] = mapped_column(Enum(ContextBranch, name="context_branch"))
    k: Mapped[int | None] = mapped_column(Integer)
    route_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    route_version_id: Mapped[uuid.UUID | None]
    walk_id: Mapped[uuid.UUID | None]
    group_id: Mapped[uuid.UUID | None]
    screen: Mapped[str | None] = mapped_column(String(8))
    is_internal: Mapped[bool] = mapped_column(Boolean, default=False)
    device_ts: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    server_ts: Mapped[dt.datetime] = mapped_column(Timestamp, server_default=func.now())
    payload: Mapped[dict[str, JsonValue]] = mapped_column(JsonColumn, default=dict)


class ProfileAnswer(Base):
    """Текущий ответ на вопрос анкеты профиля; правка заменяет запись (UC-05, шаг 4; UC-07)."""

    __tablename__ = "profile_answers"

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    question_id: Mapped[str] = mapped_column(String(8), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    option_ids: Mapped[list[str]] = mapped_column(JsonColumn, default=list)
    questionnaire_version: Mapped[str] = mapped_column(String(16))
    saved_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class ProfileVersionRecord(Base):
    """Подтвержденный снимок ответов и рассчитанный по нему вектор предпочтений."""

    __tablename__ = "profile_versions"
    __table_args__ = (UniqueConstraint("user_id", "number"), UniqueConstraint("user_id", "request_id"))

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), index=True)
    number: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[uuid.UUID]
    questionnaire_version: Mapped[str] = mapped_column(String(16))
    answers: Mapped[dict[str, JsonValue]] = mapped_column(JsonColumn)
    preferences: Mapped[dict[str, JsonValue]] = mapped_column(JsonColumn)
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class Route(Base):
    """Запрос построения: черновик с параметрами, k на маршрут (правило "Эксперимент" 1) и версии."""

    __tablename__ = "routes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), index=True)
    origin: Mapped[str] = mapped_column(String(16))
    previous_route_id: Mapped[uuid.UUID | None]
    share_token: Mapped[str | None] = mapped_column(String(64))
    k: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    joint: Mapped[bool] = mapped_column(Boolean, default=False)
    group_id: Mapped[uuid.UUID | None]
    start: Mapped[dict[str, JsonValue] | None] = mapped_column(JsonColumn)
    finish: Mapped[dict[str, JsonValue] | None] = mapped_column(JsonColumn)
    budget_s: Mapped[int | None] = mapped_column(Integer)
    alternatives_used: Mapped[int] = mapped_column(Integer, default=0)
    # Варианты K4 фиксируются при первом запросе контекста: [{"id": ..., "tag": "new" | null}].
    k4_options: Mapped[list[dict[str, JsonValue]] | None] = mapped_column(JsonColumn)
    # Фраза C2: kind text или skip; разбор – только для генерации и телеметрии.
    phrase_kind: Mapped[str | None] = mapped_column(String(8))
    phrase_text: Mapped[str | None] = mapped_column(String(200))
    phrase_from_chip: Mapped[bool | None] = mapped_column(Boolean)
    phrase_parsed: Mapped[dict[str, JsonValue] | None] = mapped_column(JsonColumn)
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp, index=True)
    updated_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class RouteVersionRecord(Base):
    """Версия маршрута: тело по схеме RouteVersion и поля для анализа отдельно."""

    __tablename__ = "route_versions"
    __table_args__ = (UniqueConstraint("route_id", "number"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    route_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("routes.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    n_actual: Mapped[int] = mapped_column(Integer)
    radius_m: Mapped[int] = mapped_column(Integer)
    profile_version: Mapped[int | None] = mapped_column(Integer)
    builder: Mapped[str] = mapped_column(String(16))
    protocol_version: Mapped[str] = mapped_column(String(16))
    body: Mapped[dict[str, JsonValue]] = mapped_column(JsonColumn)
    # Места ядра с часами работы: "закрыто сейчас" (UC-21, ход 4а) и исключения "Другого варианта".
    places: Mapped[list[dict[str, JsonValue]]] = mapped_column(JsonColumn)
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class RouteContextAnswer(Base):
    """Ответ K1–K5 черновика; правка заменяет запись, пока у маршрута нет версий (UC-10)."""

    __tablename__ = "route_context_answers"

    route_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("routes.id", ondelete="CASCADE"), primary_key=True)
    question_id: Mapped[str] = mapped_column(String(8), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    option_ids: Mapped[list[str]] = mapped_column(JsonColumn, default=list)
    saved_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class GenerationRecord(Base):
    __tablename__ = "generations"

    request_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    route_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("routes.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    stage: Mapped[str | None] = mapped_column(String(32))
    correction_id: Mapped[uuid.UUID | None]
    version_id: Mapped[uuid.UUID | None]
    candidates_found: Mapped[int | None] = mapped_column(Integer)
    problem: Mapped[dict[str, JsonValue] | None] = mapped_column(JsonColumn)
    started_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    finished_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)


class CorrectionRecord(Base):
    """Пожелание S-20 и распознанные ограничения (UC-15)."""

    __tablename__ = "corrections"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    route_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("routes.id", ondelete="CASCADE"), index=True)
    version_id: Mapped[uuid.UUID]
    text: Mapped[str] = mapped_column(String(200))
    from_chip: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16))
    constraints: Mapped[list[dict[str, JsonValue]]] = mapped_column(JsonColumn, default=list)
    places_count_request: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class CatalogPlace(Base):
    """Каталог района: места ядра (Place) и поля карточки S-19. Загружается CLI на шаге 9."""

    __tablename__ = "places"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    lat: Mapped[float] = mapped_column(Float, index=True)
    lon: Mapped[float] = mapped_column(Float, index=True)
    core: Mapped[dict[str, JsonValue]] = mapped_column(JsonColumn)
    card: Mapped[dict[str, JsonValue]] = mapped_column(JsonColumn, default=dict)
    updated_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class WalkRecord(Base):
    """Прогулка: журнал с устройства (UC-16–UC-20). Завершенность – только по способу окончания."""

    __tablename__ = "walks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), index=True)
    route_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("routes.id", ondelete="CASCADE"), index=True)
    version_id: Mapped[uuid.UUID]
    kind: Mapped[str] = mapped_column(String(8))
    group_id: Mapped[uuid.UUID | None]
    status: Mapped[str] = mapped_column(String(16), index=True)
    motion_permission: Mapped[bool | None] = mapped_column(Boolean)
    # Старт в окне 48 ч после первой выдачи (правило "Эксперимент" 5); клиенту не отдается.
    in_start_window: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    ended_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    finish_method: Mapped[str | None] = mapped_column(String(24))
    closed_by_server: Mapped[bool] = mapped_column(Boolean, default=False)
    stats: Mapped[dict[str, JsonValue] | None] = mapped_column(JsonColumn)
    show_pro_offer: Mapped[bool] = mapped_column(Boolean, default=False)
    rating: Mapped[int | None] = mapped_column(Integer)
    rating_comment: Mapped[str | None] = mapped_column(String(500))
    rating_skipped: Mapped[bool] = mapped_column(Boolean, default=False)
    rating_reminded_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    last_activity_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class WalkCheckpoint(Base):
    __tablename__ = "walk_checkpoints"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    walk_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("walks.id", ondelete="CASCADE"), index=True)
    version_id: Mapped[uuid.UUID]
    stop_order: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(8))
    at: Mapped[dt.datetime] = mapped_column(Timestamp)
    dwell_s: Mapped[int | None] = mapped_column(Integer)
    accuracy_m: Mapped[float | None] = mapped_column(Float)


class WalkTrackPoint(Base):
    """Трек – только телеметрия, другим пользователям не отдается (правило "Техника и данные" 5)."""

    __tablename__ = "walk_track_points"

    walk_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("walks.id", ondelete="CASCADE"), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[dt.datetime] = mapped_column(Timestamp)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    accuracy_m: Mapped[float] = mapped_column(Float)
    steps_total: Mapped[int | None] = mapped_column(Integer)


class WalkReroute(Base):
    """Повтор "Перестроить отсюда" с тем же request_id возвращает ту же версию."""

    __tablename__ = "walk_reroutes"

    request_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    walk_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("walks.id", ondelete="CASCADE"), index=True)
    version_id: Mapped[uuid.UUID]
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class ShareLink(Base):
    """Универсальная ссылка: route_share – на маршрут (UC-41), friend_invite – приглашение в друзья (UC-23)."""

    __tablename__ = "share_links"
    __table_args__ = (UniqueConstraint("user_id", "route_id"),)

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), index=True)
    route_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("routes.id", ondelete="CASCADE"))
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)
    expires_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)


class NotificationRecord(Base):
    """Запись ленты S-37 (UC-36); лента и push – в шаге соц-функций, напоминание об оценке пишет воркер."""

    __tablename__ = "notifications"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), index=True)
    type: Mapped[str] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str | None] = mapped_column(String(500))
    target_screen: Mapped[str] = mapped_column(String(24))
    target_id: Mapped[uuid.UUID | None]
    actor_id: Mapped[uuid.UUID | None]
    is_actual: Mapped[bool] = mapped_column(Boolean, default=True)
    read_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    # pending – ждет воркера; skipped – категория выключена или нет устройств; sent / failed – итог APNs.
    push_status: Mapped[str] = mapped_column(String(8), index=True, server_default="skipped")
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class Friendship(Base):
    """Взаимная связь хранится двумя строками: (a, b) и (b, a)."""

    __tablename__ = "friendships"

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    friend_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class Device(Base):
    """Установка приложения с push-токеном APNs (UC-06); id генерирует клиент."""

    __tablename__ = "devices"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), index=True)
    apns_token: Mapped[str] = mapped_column(String(200))
    environment: Mapped[str] = mapped_column(String(10))
    updated_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class DailyStepsRecord(Base):
    """Суточные шаги из CoreMotion (UC-27); выше порога – flagged, в рейтинг не идут до проверки."""

    __tablename__ = "daily_steps"

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    day: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    steps: Mapped[int] = mapped_column(Integer)
    flagged: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class LeaderboardWeek(Base):
    """Закрытая неделя рейтинга: воркер пишет после досинхронизации (пн 12:00 мск)."""

    __tablename__ = "leaderboard_weeks"

    week: Mapped[str] = mapped_column(String(8), primary_key=True)
    closed_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class LeaderboardResult(Base):
    __tablename__ = "leaderboard_results"

    week: Mapped[str] = mapped_column(ForeignKey("leaderboard_weeks.week", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    steps: Mapped[int] = mapped_column(Integer)
    walks: Mapped[int] = mapped_column(Integer)


class GroupRecord(Base):
    """Совместный маршрут (UC-28–UC-35); вне выборки эксперимента."""

    __tablename__ = "groups"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    initiator_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), index=True)
    status: Mapped[str] = mapped_column(String(12), index=True)
    start: Mapped[dict[str, JsonValue]] = mapped_column(JsonColumn)
    budget_s: Mapped[int] = mapped_column(Integer)
    collect_until: Mapped[dt.datetime] = mapped_column(Timestamp)
    voting_ends_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    winner_number: Mapped[int | None] = mapped_column(Integer)
    decided_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    finished_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    created_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class GroupMemberRecord(Base):
    __tablename__ = "group_members"

    group_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True, index=True)
    status: Mapped[str] = mapped_column(String(10))
    is_initiator: Mapped[bool] = mapped_column(Boolean, default=False)
    # Ответы K2–K5: question_id → {"kind", "option_ids"}; финиш – как Finish контракта.
    context: Mapped[dict[str, JsonValue] | None] = mapped_column(JsonColumn)
    finish: Mapped[dict[str, JsonValue] | None] = mapped_column(JsonColumn)
    vote: Mapped[int | None] = mapped_column(Integer)
    route_id: Mapped[uuid.UUID | None]
    reminded_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    updated_at: Mapped[dt.datetime] = mapped_column(Timestamp)


class GroupVariantRecord(Base):
    """Вариант для голосования: тело RouteVersion (route_id = id группы) и места ядра для версий участников."""

    __tablename__ = "group_variants"

    group_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    body: Mapped[dict[str, JsonValue]] = mapped_column(JsonColumn)
    places: Mapped[list[JsonValue]] = mapped_column(JsonColumn)
    n_actual: Mapped[int] = mapped_column(Integer)
    radius_m: Mapped[int] = mapped_column(Integer)
    builder: Mapped[str] = mapped_column(String(32))
