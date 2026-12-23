import base64
import datetime as dt
import json
import uuid

from pydantic import JsonValue
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db import models
from walkie_api.db.models import RouteVersionRecord, User
from walkie_api.integrations import get_router
from walkie_api.integrations.router import NoPath, RoutingUnavailable, shortest_path
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    CurrentlyClosedStopOrder,
    Finish,
    FinishMode,
    ProblemCode,
    ProblemHint,
    Route,
    RouteCreate,
    RouteList,
    RouteListItem,
    RouteOrigin,
    RouteParamsPatch,
    RouteStatus,
    RouteVersion,
    StartPoint,
)
from walkie_api.services import context, profile, walks
from walkie_api.services.events import server_event
from walkie_api.settings import get_protocol
from walkie_core.base import LatLon
from walkie_core.catalog.model import Place
from walkie_core.experiment.assign import assign_k

# В "Мои маршруты" не входят черновики без версий и брошенные (UC-21, шаг 1).
LISTED = (RouteStatus.BUILT, RouteStatus.IN_PROGRESS, RouteStatus.COMPLETED, RouteStatus.NOT_COMPLETED)
FILTERS: dict[str, tuple[RouteStatus, ...]] = {
    "all": LISTED,
    "completed": (RouteStatus.COMPLETED,),
    "built": (RouteStatus.BUILT,),
}


async def create(db: AsyncSession, user: User, request: RouteCreate) -> tuple[Route, bool]:
    """UC-09, шаги 1–2; UC-41, шаг 6; UC-14, ход 3а. Возвращает маршрут и признак, что он создан сейчас."""
    existing = await db.get(models.Route, request.id)
    if existing is not None:
        if existing.user_id != user.id:
            raise ApiProblem(ProblemCode.ID_CONFLICT, 409)
        return await view(db, user, existing), False
    if not await profile.is_confirmed(db, user.id):
        raise ApiProblem(ProblemCode.PROFILE_INCOMPLETE, 409)
    previous = None
    if request.origin is not RouteOrigin.NEW_WALK:
        previous = await db.get(models.Route, request.previous_route_id) if request.previous_route_id else None
        if previous is None or previous.user_id != user.id:
            raise ApiProblem(
                ProblemCode.VALIDATION_ERROR, 422, detail=f"{request.origin.value} needs previous_route_id of own route"
            )
    protocol = get_protocol()
    now = utcnow()
    route = models.Route(
        id=request.id,
        user_id=user.id,
        origin=request.origin.value,
        previous_route_id=request.previous_route_id,
        share_token=request.share_token,
        k=assign_k(request.id, protocol.k_levels, protocol.k_salt),
        status=RouteStatus.DRAFT.value,
        joint=False,
        alternatives_used=0,
        created_at=now,
        updated_at=now,
    )
    db.add(route)
    if request.origin is RouteOrigin.PARAMS_CHANGE and previous is not None:
        await context.copy_answers(db, previous, route)
    server_event(
        db,
        "route_created",
        user,
        {
            "origin": route.origin,
            "previous_route_id": _str_or_none(route.previous_route_id),
            "share_token": route.share_token,
        },
        route_id=route.id,
        k=route.k,
    )
    server_event(db, "k_assigned", user, {"k": route.k}, route_id=route.id, k=route.k)
    await db.commit()
    return await view(db, user, route), True


async def get(db: AsyncSession, user: User, route_id: uuid.UUID) -> Route:
    return await view(db, user, await owned(db, user, route_id))


async def update_params(db: AsyncSession, user: User, route_id: uuid.UUID, patch: RouteParamsPatch) -> Route:
    """UC-09, шаги 3–7: старт, финиш, бюджет. Меняются, пока у маршрута нет версий."""
    route = await owned(db, user, route_id, for_update=True)
    if route.status != RouteStatus.DRAFT.value:
        raise ApiProblem(ProblemCode.ROUTE_NOT_EDITABLE, 409)
    protocol = get_protocol()
    if patch.budget_s is not None and not protocol.budget_min_s <= patch.budget_s <= protocol.budget_max_s:
        raise ApiProblem(
            ProblemCode.BUDGET_OUT_OF_RANGE,
            422,
            detail=f"budget must be within {protocol.budget_min_s}–{protocol.budget_max_s} s",
        )
    if patch.finish is not None and patch.finish.mode is FinishMode.POINT and patch.finish.location is None:
        raise ApiProblem(ProblemCode.VALIDATION_ERROR, 422, detail="finish.location is required for mode=point")
    if patch.start is not None:
        route.start = patch.start.model_dump(mode="json", exclude_none=True)
    if patch.finish is not None:
        finish = patch.finish if patch.finish.mode is FinishMode.POINT else Finish(mode=FinishMode.NONE)
        route.finish = finish.model_dump(mode="json", exclude_none=True)
    if patch.budget_s is not None:
        route.budget_s = patch.budget_s
        # Уровень k зависит от бюджета (k_min_budget_s): тот же хеш route_id по допустимым уровням.
        k = assign_k(route.id, protocol.k_levels_for(patch.budget_s), protocol.k_salt)
        if k != route.k:
            route.k = k
            server_event(db, "k_assigned", user, {"k": k, "budget_s": patch.budget_s}, route_id=route.id, k=k)
    await _check_finish_reachable(db, user, route)
    route.updated_at = utcnow()
    await db.commit()
    return await view(db, user, route)


async def abandon(db: AsyncSession, user: User, route_id: uuid.UUID) -> Route:
    """UC-37, шаг 4: черновик остается в данных как запрос без старта на своем k."""
    route = await owned(db, user, route_id, for_update=True)
    if route.status == RouteStatus.DRAFT.value:
        route.status = RouteStatus.ABANDONED.value
        route.updated_at = utcnow()
        server_event(db, "route_abandoned", user, route_id=route.id, k=route.k)
        await db.commit()
    elif route.status != RouteStatus.ABANDONED.value:
        raise ApiProblem(ProblemCode.ROUTE_NOT_EDITABLE, 409)
    return await view(db, user, route)


async def list_routes(db: AsyncSession, user: User, filter_: str, cursor: str | None, limit: int) -> RouteList:
    """UC-21, шаг 1: последние сверху, курсор – (created_at, id) последней карточки."""
    statuses = [status.value for status in FILTERS[filter_]]
    query = select(models.Route).where(models.Route.user_id == user.id, models.Route.status.in_(statuses))
    position = _decode_cursor(cursor)
    if position is not None:
        created_at, last_id = position
        query = query.where(
            or_(
                models.Route.created_at < created_at,
                and_(models.Route.created_at == created_at, models.Route.id < last_id),
            )
        )
    rows = list(
        await db.scalars(query.order_by(models.Route.created_at.desc(), models.Route.id.desc()).limit(limit + 1))
    )
    page = rows[:limit]
    items = []
    for route in page:
        version = await latest_version(db, route.id)
        if version is None:
            continue
        last = await walks.last_walk(db, route.id)
        items.append(
            RouteListItem(
                id=route.id,
                status=RouteStatus(route.status),
                joint=route.joint,
                created_at=route.created_at,
                title=version.title,
                summary=version.summary,
                preview=[stop.place.location for stop in version.stops],
                visited_share=last.stats.visited_share if last and last.stats else None,
                rating=last.rating if last else None,
            )
        )
    next_cursor = _encode_cursor(page[-1]) if len(rows) > limit else None
    return RouteList(items=items, next_cursor=next_cursor)


async def owned(db: AsyncSession, user: User, route_id: uuid.UUID, for_update: bool = False) -> models.Route:
    route = await db.get(models.Route, route_id, with_for_update=for_update)
    if route is None or route.user_id != user.id:
        raise ApiProblem(ProblemCode.ROUTE_NOT_FOUND, 404)
    return route


async def latest_version(db: AsyncSession, route_id: uuid.UUID) -> RouteVersion | None:
    record = await db.scalar(
        select(RouteVersionRecord)
        .where(RouteVersionRecord.route_id == route_id)
        .order_by(RouteVersionRecord.number.desc())
        .limit(1)
    )
    return RouteVersion.model_validate_json(_json(record.body)) if record else None


async def get_version(db: AsyncSession, user: User, route_id: uuid.UUID, version_id: uuid.UUID) -> RouteVersion:
    await owned(db, user, route_id)
    record = await db.get(RouteVersionRecord, version_id)
    if record is None or record.route_id != route_id:
        raise ApiProblem(ProblemCode.VERSION_NOT_FOUND, 404)
    return RouteVersion.model_validate_json(_json(record.body))


async def view(db: AsyncSession, user: User, route: models.Route) -> Route:
    latest = await db.scalar(
        select(RouteVersionRecord)
        .where(RouteVersionRecord.route_id == route.id)
        .order_by(RouteVersionRecord.number.desc())
        .limit(1)
    )
    return Route(
        id=route.id,
        status=RouteStatus(route.status),
        origin=RouteOrigin(route.origin),
        joint=route.joint,
        group_id=route.group_id,
        created_at=route.created_at,
        updated_at=route.updated_at,
        start=StartPoint.model_validate_json(_json(route.start)) if route.start else None,
        finish=Finish.model_validate_json(_json(route.finish)) if route.finish else None,
        budget_s=route.budget_s,
        context_complete=await context.is_complete(db, user, route),
        alternatives_left=max(get_protocol().max_alternatives - route.alternatives_used, 0),
        latest_version=RouteVersion.model_validate_json(_json(latest.body)) if latest else None,
        currently_closed_stop_orders=_closed_now(latest) if latest else None,
        last_walk=await walks.last_walk(db, route.id),
    )


def _closed_now(version: RouteVersionRecord) -> list[CurrentlyClosedStopOrder] | None:
    """UC-21, ход 4а: точки, у которых известны часы и сейчас закрыто."""
    now = utcnow()
    closed = [
        CurrentlyClosedStopOrder(order)
        for order, place in enumerate((Place.model_validate_json(_json(item)) for item in version.places), start=1)
        if place.hours is not None and not place.is_open(now, now + dt.timedelta(minutes=1))
    ]
    return closed or None


async def _check_finish_reachable(db: AsyncSession, user: User, route: models.Route) -> None:
    """Шаг 7, ход 7а: пеший путь от старта до финиша без посещений должен уложиться в бюджет."""
    if route.start is None or route.finish is None or route.budget_s is None:
        return
    finish = Finish.model_validate_json(_json(route.finish))
    if finish.mode is not FinishMode.POINT or finish.location is None:
        return
    start = StartPoint.model_validate_json(_json(route.start)).location
    protocol = get_protocol()
    preferences = await profile.preferences(db, user.id)
    speed_m_s = (preferences.speed_kmh if preferences else protocol.default_speed_kmh) / 3.6
    origin = LatLon(lat=start.lat, lon=start.lon)
    destination = LatLon(lat=finish.location.lat, lon=finish.location.lon)
    try:
        _, path = await shortest_path(get_router(), [(origin, destination)])
    except NoPath as exc:
        raise ApiProblem(
            ProblemCode.FINISH_UNREACHABLE, 422, hints=[ProblemHint.MOVE_START, ProblemHint.REMOVE_FINISH]
        ) from exc
    except RoutingUnavailable as exc:
        raise ApiProblem(ProblemCode.ROUTING_UNAVAILABLE, 503) from exc
    if path.distance_m / speed_m_s > route.budget_s:
        raise ApiProblem(
            ProblemCode.FINISH_UNREACHABLE, 422, hints=[ProblemHint.INCREASE_BUDGET, ProblemHint.REMOVE_FINISH]
        )


def _encode_cursor(route: models.Route) -> str:
    return base64.urlsafe_b64encode(f"{route.created_at.isoformat()}|{route.id}".encode()).decode()


def _decode_cursor(cursor: str | None) -> tuple[dt.datetime, uuid.UUID] | None:
    if not cursor:
        return None
    try:
        created_at, _, route_id = base64.urlsafe_b64decode(cursor.encode()).decode().partition("|")
        return dt.datetime.fromisoformat(created_at), uuid.UUID(route_id)
    except ValueError as exc:
        raise ApiProblem(ProblemCode.VALIDATION_ERROR, 422, detail="cursor is invalid") from exc


def _json(value: dict[str, JsonValue]) -> str:
    return json.dumps(value, ensure_ascii=False)


def _str_or_none(value: uuid.UUID | None) -> str | None:
    return str(value) if value else None
