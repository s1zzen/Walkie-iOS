import secrets
import uuid

from pydantic import AnyUrl
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db.models import Route, ShareLink, User
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    AcquisitionSource,
    ProblemCode,
    PublicInvite,
    PublicPlace,
    PublicSharedRoute,
    SharedRoute,
    Status2,
)
from walkie_api.schemas.generated import ShareLink as ShareLinkView
from walkie_api.services import routes
from walkie_api.services.events import server_event
from walkie_api.settings import get_settings

ROUTE_PATH = "r"
INVITE_PATH = "i"
TOKEN_BYTES = 8
SENDER_FALLBACK = "Пользователь Walkie"


async def create_route_link(db: AsyncSession, user: User, route_id: uuid.UUID) -> ShareLinkView:
    """UC-41, шаги 1–3: одна ссылка на маршрут у отправителя, повторный вызов возвращает ее же."""
    route = await routes.owned(db, user, route_id)
    version = await routes.latest_version(db, route.id)
    if version is None:
        raise ApiProblem(ProblemCode.ROUTE_NOT_BUILT, 409)
    await db.execute(
        insert(ShareLink)
        .values(
            token=secrets.token_urlsafe(TOKEN_BYTES),
            kind=AcquisitionSource.ROUTE_SHARE.value,
            user_id=user.id,
            route_id=route.id,
            created_at=utcnow(),
        )
        .on_conflict_do_nothing(index_elements=[ShareLink.user_id, ShareLink.route_id])
    )
    link = await db.scalar(select(ShareLink).where(ShareLink.user_id == user.id, ShareLink.route_id == route.id))
    assert link is not None
    server_event(db, "route_share_created", user, {"token": link.token}, route_id=route.id, k=route.k)
    await db.commit()
    url = link_url(ROUTE_PATH, link.token)
    minutes = round(version.summary.duration_s / 60)
    km = version.summary.distance_m / 1000
    return ShareLinkView(
        token=link.token,
        url=AnyUrl(url),
        share_text=f"{version.title}: {minutes} мин, {km:.1f} км. Прогулка в Walkie – {url}",
    )


async def open_route(db: AsyncSession, user: User, token: str) -> SharedRoute:
    """UC-41, шаг 4: карточка S-26; свою ссылку клиент открывает как свой маршрут (ход 4б)."""
    link, route, sender = await _route_link(db, token)
    public = await _public_route(db, route, sender)
    is_own = route.user_id == user.id
    opened(db, user, link, "app")
    await db.commit()
    return SharedRoute(**public.model_dump(), is_own=is_own, own_route_id=route.id if is_own else None)


async def public_route(db: AsyncSession, token: str) -> PublicSharedRoute:
    """S-44 "Маршрут" (UC-41, ход 4а): без старта, финиша, линии и трека."""
    link, route, sender = await _route_link(db, token)
    public = await _public_route(db, route, sender)
    opened(db, None, link, "web")
    await db.commit()
    return public


async def public_invite(db: AsyncSession, token: str) -> PublicInvite:
    """S-44 "Приглашение" (UC-23, ход 1а): имя пригласившего и действует ли ссылка."""
    link = await db.get(ShareLink, token)
    if link is None or link.kind != AcquisitionSource.FRIEND_INVITE.value:
        raise ApiProblem(ProblemCode.LINK_NOT_FOUND, 404)
    inviter = await db.get(User, link.user_id)
    assert inviter is not None
    now = utcnow()
    expired = link.revoked_at is not None or (link.expires_at is not None and link.expires_at <= now)
    opened(db, None, link, "web")
    await db.commit()
    return PublicInvite(
        inviter_name=inviter.display_name or SENDER_FALLBACK,
        status=Status2.EXPIRED if expired else Status2.ACTIVE,
        testflight_url=_testflight_url(),
    )


def link_url(path: str, token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/{path}/{token}"


def opened(db: AsyncSession, user: User | None, link: ShareLink, via: str) -> None:
    server_event(
        db, "share_link_opened", user, {"token": link.token, "source": link.kind, "via": via}, route_id=link.route_id
    )


async def _route_link(db: AsyncSession, token: str) -> tuple[ShareLink, Route, User]:
    link = await db.get(ShareLink, token)
    if link is None or link.kind != AcquisitionSource.ROUTE_SHARE.value or link.route_id is None:
        raise ApiProblem(ProblemCode.LINK_NOT_FOUND, 404)
    route = await db.get(Route, link.route_id)
    sender = await db.get(User, link.user_id)
    assert route is not None and sender is not None
    return link, route, sender


async def _public_route(db: AsyncSession, route: Route, sender: User) -> PublicSharedRoute:
    version = await routes.latest_version(db, route.id)
    assert version is not None
    return PublicSharedRoute(
        sender_name=sender.display_name or SENDER_FALLBACK,
        title=version.title,
        duration_s=version.summary.duration_s,
        distance_m=version.summary.distance_m,
        places=[
            PublicPlace(
                order=stop.order, name=stop.place.name, interest=stop.place.interest, location=stop.place.location
            )
            for stop in version.stops
        ],
        testflight_url=_testflight_url(),
    )


def _testflight_url() -> AnyUrl | None:
    url = get_settings().testflight_url
    return AnyUrl(url) if url else None
