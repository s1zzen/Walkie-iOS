import datetime as dt
import json
import uuid

from pydantic import JsonValue
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db import models
from walkie_api.db.models import (
    GroupMemberRecord,
    GroupRecord,
    RouteVersionRecord,
    User,
    WalkCheckpoint,
    WalkRecord,
    WalkReroute,
    WalkTrackPoint,
)
from walkie_api.integrations.router import RoutingUnavailable, shortest_path
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    CheckpointBatch,
    CheckpointKind,
    FinishMethod,
    GroupStatus,
    LastWalk,
    LatLon,
    Leg,
    NotificationType,
    ProblemCode,
    RatingInput,
    RerouteRequest,
    ReturnPath,
    RouteStatus,
    RouteVersion,
    Screen,
    SkippedOrder,
    StarsRatingInput,
    TrackBatch,
    VersionKind,
    VisitedOrder,
    VisitedStopOrder,
    Walk,
    WalkFinish,
    WalkFinishResult,
    WalkKind,
    WalkPosition,
    WalkProgress,
    WalkStart,
    WalkStats,
    WalkStatus,
)
from walkie_api.services import generation, notifications, profile, routes
from walkie_api.services.events import server_event
from walkie_api.services.providers import Providers
from walkie_api.settings import get_protocol
from walkie_core import base as core
from walkie_core.planning.scoring import Adjustments

COMPLETED_BY = (FinishMethod.ALL_POINTS, FinishMethod.FINISH_LAST_POINT)


async def start(db: AsyncSession, user: User, request: WalkStart) -> tuple[Walk, bool]:
    """UC-16, шаг 3; UC-21, ход 4а. Повтор с тем же id ничего не создает; у пользователя одна активная прогулка."""
    existing = await db.get(WalkRecord, request.id)
    if existing is not None:
        if existing.user_id != user.id:
            raise ApiProblem(ProblemCode.ID_CONFLICT, 409)
        return await view(db, existing), False
    route = await routes.owned(db, user, request.route_id, for_update=True)
    if request.kind is WalkKind.JOINT or route.joint:
        if request.kind is not WalkKind.JOINT:
            raise ApiProblem(ProblemCode.VALIDATION_ERROR, 422, detail="joint route needs kind=joint and group_id")
        await _check_joint(db, user, request.group_id, route.id)
    version = await db.get(RouteVersionRecord, request.version_id)
    if version is None or version.route_id != route.id:
        if await routes.latest_version(db, route.id) is None:
            raise ApiProblem(ProblemCode.ROUTE_NOT_BUILT, 409)
        raise ApiProblem(ProblemCode.VERSION_NOT_FOUND, 404)
    active = await db.scalar(
        select(WalkRecord.id).where(WalkRecord.user_id == user.id, WalkRecord.status == WalkStatus.IN_PROGRESS.value)
    )
    if active is not None:
        raise ApiProblem(ProblemCode.WALK_ALREADY_ACTIVE, 409)
    first_issue = await db.scalar(
        select(func.min(RouteVersionRecord.created_at)).where(RouteVersionRecord.route_id == route.id)
    )
    in_window = (
        request.kind is WalkKind.REGULAR
        and first_issue is not None
        and request.started_at - first_issue <= dt.timedelta(seconds=get_protocol().start_window_s)
    )
    now = utcnow()
    walk = WalkRecord(
        id=request.id,
        user_id=user.id,
        route_id=route.id,
        version_id=version.id,
        kind=request.kind.value,
        group_id=request.group_id if request.kind is WalkKind.JOINT else None,
        status=WalkStatus.IN_PROGRESS.value,
        motion_permission=request.motion_permission,
        in_start_window=in_window,
        started_at=request.started_at,
        last_activity_at=now,
        created_at=now,
    )
    db.add(walk)
    route.status = RouteStatus.IN_PROGRESS.value
    route.updated_at = now
    server_event(
        db,
        "walk_start",
        user,
        {
            "walk_id": str(walk.id),
            "repeat": request.kind is WalkKind.REPEAT,
            "joint": request.kind is WalkKind.JOINT,
            "in_window_48h": in_window,
            "version_number": version.number,
            "motion_permission": request.motion_permission,
        },
        route_id=route.id,
        k=route.k,
    )
    await db.flush()
    result = await view(db, walk)
    await db.commit()
    return result, True


async def get(db: AsyncSession, user: User, walk_id: uuid.UUID) -> Walk:
    return await view(db, await owned(db, user, walk_id))


async def sync_checkpoints(db: AsyncSession, user: User, walk_id: uuid.UUID, batch: CheckpointBatch) -> Walk:
    """UC-16, шаги 6–7; UC-20: отметки устройства как есть, повтор по id игнорируется."""
    walk = await owned(db, user, walk_id, for_update=True)
    route = await db.get(models.Route, walk.route_id)
    assert route is not None
    versions: dict[uuid.UUID, RouteVersion] = {}
    for item in batch.items:
        if item.version_id not in versions:
            record = await db.get(RouteVersionRecord, item.version_id)
            if record is None or record.route_id != walk.route_id:
                raise ApiProblem(
                    ProblemCode.STOP_NOT_IN_VERSION, 422, detail=f"version {item.version_id} is not of this route"
                )
            versions[item.version_id] = _body(record)
        if item.stop_order > len(versions[item.version_id].stops):
            raise ApiProblem(ProblemCode.STOP_NOT_IN_VERSION, 422, detail=f"stop {item.stop_order} is not in version")
    for item in batch.items:
        if walk.ended_at is not None and item.at >= walk.ended_at:
            continue
        if await db.get(WalkCheckpoint, item.id) is not None:
            continue
        db.add(
            WalkCheckpoint(
                id=item.id,
                walk_id=walk.id,
                version_id=item.version_id,
                stop_order=item.stop_order,
                kind=item.kind.value,
                at=item.at,
                dwell_s=item.dwell_s,
                accuracy_m=item.accuracy_m,
            )
        )
        server_event(
            db,
            "point_visited" if item.kind is CheckpointKind.VISITED else "point_skipped",
            user,
            {"walk_id": str(walk.id), "stop_order": item.stop_order, "dwell_s": item.dwell_s},
            route_id=walk.route_id,
            k=route.k,
        )
    walk.last_activity_at = utcnow()
    await db.flush()
    result = await view(db, walk)
    await db.commit()
    return result


async def upload_track(db: AsyncSession, user: User, walk_id: uuid.UUID, batch: TrackBatch) -> None:
    walk = await owned(db, user, walk_id)
    rows = [
        {
            "walk_id": walk.id,
            "seq": point.seq,
            "at": point.at,
            "lat": point.location.lat,
            "lon": point.location.lon,
            "accuracy_m": point.accuracy_m,
            "steps_total": point.steps_total,
        }
        for point in batch.points
    ]
    await db.execute(insert(WalkTrackPoint).values(rows).on_conflict_do_nothing())
    walk.last_activity_at = utcnow()
    await db.commit()


async def return_path(
    db: AsyncSession, user: User, walk_id: uuid.UUID, position: WalkPosition, providers: Providers
) -> ReturnPath:
    """UC-18, шаг 2: путь до ближайшей непосещенной точки, версия не меняется."""
    walk = await _active(db, user, walk_id)
    version = await _current_version(db, walk)
    progress = await _progress(db, walk, version)
    done = {order.root for order in progress.visited_orders} | {order.root for order in progress.skipped_orders}
    here = core.LatLon(lat=position.location.lat, lon=position.location.lon)
    left = [stop for stop in version.stops if stop.order not in done]
    if not left:
        raise ApiProblem(ProblemCode.NO_UNVISITED_STOPS, 409)
    try:
        index, path = await shortest_path(providers.router, [(here, _core(stop.place.location)) for stop in left])
    except RoutingUnavailable as exc:
        raise ApiProblem(ProblemCode.ROUTING_UNAVAILABLE, 503) from exc
    target = left[index]
    return ReturnPath(
        to_order=target.order,
        leg=Leg(
            from_order=0,
            to_order=target.order,
            distance_m=round(path.distance_m),
            duration_s=round(path.distance_m / await _speed_mps(db, user)),
            points=[generation.to_point(point) for point in path.points],
        ),
    )


async def reroute(
    db: AsyncSession, user: User, walk_id: uuid.UUID, request: RerouteRequest, providers: Providers
) -> tuple[RouteVersion, bool]:
    """UC-18, шаги 3–4: остаток маршрута от текущей точки под остаток бюджета; посещенные точки остаются."""
    repeated = await db.get(WalkReroute, request.request_id)
    if repeated is not None:
        walk = await owned(db, user, repeated.walk_id)
        return await routes.get_version(db, user, walk.route_id, repeated.version_id), False
    walk = await _active(db, user, walk_id, for_update=True)
    route = await db.get(models.Route, walk.route_id, with_for_update=True)
    assert route is not None and route.budget_s is not None
    current = await _current_version(db, walk)
    progress = await _progress(db, walk, current)
    visited = [stop for stop in current.stops if VisitedOrder(stop.order) in progress.visited_orders]
    skipped_ids = {stop.place.id for stop in current.stops if SkippedOrder(stop.order) in progress.skipped_orders}
    elapsed = max(int((request.at - walk.started_at).total_seconds()), 0)
    remaining = route.budget_s - elapsed
    left = max(route.k - len(visited), 1)
    if remaining <= 0:
        raise ApiProblem(ProblemCode.BUDGET_EXHAUSTED, 422)
    payload: dict[str, JsonValue] = {"walk_id": str(walk.id), "elapsed_s": elapsed, "visited": len(visited)}
    try:
        planned = await generation.plan(
            db,
            user,
            route,
            providers,
            core.LatLon(lat=request.location.lat, lon=request.location.lon),
            remaining,
            list(range(left, 0, -1)),
            Adjustments(excluded_place_ids=frozenset({stop.place.id for stop in visited} | skipped_ids)),
            payload,
        )
    except generation.NoPlan as exc:
        raise ApiProblem(ProblemCode.BUDGET_EXHAUSTED, 422) from exc
    except generation.GenerationFailed as exc:
        raise ApiProblem(exc.code, 503) from exc
    tail = generation.version_body(uuid.uuid4(), route, 1, VersionKind.REROUTE, planned, utcnow())
    shift = len(visited)
    body = tail.model_copy(
        update={
            "start": current.start,
            "stops": [
                *(stop.model_copy(update={"order": order}) for order, stop in enumerate(visited, start=1)),
                *(
                    stop.model_copy(
                        update={"order": stop.order + shift, "arrival_offset_s": stop.arrival_offset_s + elapsed}
                    )
                    for stop in tail.stops
                ),
            ],
            "legs": [
                leg.model_copy(update={"from_order": leg.from_order + shift, "to_order": leg.to_order + shift})
                for leg in tail.legs
            ],
            "visited_stop_orders": [VisitedStopOrder(order) for order in range(1, shift + 1)] or None,
        }
    )
    body = body.model_copy(update={"summary": body.summary.model_copy(update={"places_count": len(body.stops)})})
    version = await generation.add_version(db, route, VersionKind.REROUTE, planned, body)
    # Места версии для "закрыто сейчас": посещенные из прежней версии и новые.
    previous_places = await db.get(RouteVersionRecord, walk.version_id)
    assert previous_places is not None
    version.places = [previous_places.places[stop.order - 1] for stop in visited] + version.places
    version.body = body.model_copy(update={"id": version.id, "number": version.number}).model_dump(
        mode="json", exclude_none=True
    )
    walk.version_id = version.id
    walk.last_activity_at = utcnow()
    db.add(WalkReroute(request_id=request.request_id, walk_id=walk.id, version_id=version.id, created_at=utcnow()))
    payload["version_number"] = version.number
    server_event(db, "walk_reroute", user, payload, route_id=route.id, k=route.k)
    result = RouteVersion.model_validate_json(json.dumps(version.body))
    await db.commit()
    return result, True


async def finish(db: AsyncSession, user: User, walk_id: uuid.UUID, request: WalkFinish) -> WalkFinishResult:
    """UC-19, шаги 1–3: признак завершения – только способ окончания. Повтор возвращает тот же итог."""
    walk = await owned(db, user, walk_id, for_update=True)
    if walk.finish_method is not None and not walk.closed_by_server:
        return WalkFinishResult(walk=await view(db, walk), show_pro_offer=walk.show_pro_offer)
    route = await db.get(models.Route, walk.route_id, with_for_update=True)
    assert route is not None
    completed = request.method in COMPLETED_BY
    walk.status = (WalkStatus.COMPLETED if completed else WalkStatus.NOT_COMPLETED).value
    walk.finish_method = request.method.value
    walk.ended_at = request.ended_at
    walk.stats = request.stats.model_dump(mode="json", exclude_none=True)
    walk.closed_by_server = False
    if not walk.show_pro_offer and user.pro_auto_shown_at is None and await _first_finished(db, user, walk):
        walk.show_pro_offer = True
        user.pro_auto_shown_at = utcnow()
    if await _latest_walk_id(db, route.id) == walk.id:
        route.status = (RouteStatus.COMPLETED if completed else RouteStatus.NOT_COMPLETED).value
        route.updated_at = utcnow()
    server_event(
        db,
        "walk_finished" if completed else "walk_interrupted",
        user,
        {"walk_id": str(walk.id), "method": walk.finish_method, "stats": walk.stats, "kind": walk.kind},
        route_id=route.id,
        k=route.k,
    )
    await db.flush()
    result = WalkFinishResult(walk=await view(db, walk), show_pro_offer=walk.show_pro_offer)
    await db.commit()
    return result


async def rate(db: AsyncSession, user: User, walk_id: uuid.UUID, body: RatingInput) -> Walk:
    """UC-19, шаги 4–6: оценка или пропуск; повтор заменяет."""
    walk = await owned(db, user, walk_id, for_update=True)
    if walk.status == WalkStatus.IN_PROGRESS.value:
        raise ApiProblem(ProblemCode.WALK_NOT_FINISHED, 409)
    if isinstance(body.root, StarsRatingInput):
        walk.rating = body.root.stars
        walk.rating_comment = body.root.comment
        walk.rating_skipped = False
    else:
        walk.rating = None
        walk.rating_comment = None
        walk.rating_skipped = True
    route = await db.get(models.Route, walk.route_id)
    server_event(
        db,
        "rating",
        user,
        {
            "walk_id": str(walk.id),
            "stars": walk.rating,
            "skipped": walk.rating_skipped,
            "has_comment": bool(walk.rating_comment),
        },
        route_id=walk.route_id,
        k=route.k if route else None,
    )
    await db.flush()
    result = await view(db, walk)
    await db.commit()
    return result


async def close_stale(db: AsyncSession, now: dt.datetime) -> int:
    """Воркер: нет данных дольше walk_stale_after_s – прогулка закрывается inactivity; поздний finish заменит итог."""
    deadline = now - dt.timedelta(seconds=get_protocol().walk_stale_after_s)
    stale = await db.scalars(
        select(WalkRecord)
        .where(WalkRecord.status == WalkStatus.IN_PROGRESS.value, WalkRecord.last_activity_at < deadline)
        .with_for_update(skip_locked=True)
    )
    closed = 0
    for walk in stale:
        user = await db.get(User, walk.user_id)
        route = await db.get(models.Route, walk.route_id, with_for_update=True)
        assert user is not None and route is not None
        walk.status = WalkStatus.NOT_COMPLETED.value
        walk.finish_method = FinishMethod.INACTIVITY.value
        walk.ended_at = walk.last_activity_at
        walk.closed_by_server = True
        if await _latest_walk_id(db, route.id) == walk.id:
            route.status = RouteStatus.NOT_COMPLETED.value
            route.updated_at = now
        server_event(
            db,
            "walk_interrupted",
            user,
            {"walk_id": str(walk.id), "method": walk.finish_method, "kind": walk.kind, "closed_by_server": True},
            route_id=route.id,
            k=route.k,
        )
        closed += 1
    await db.commit()
    return closed


async def remind_ratings(db: AsyncSession, now: dt.datetime) -> int:
    """Воркер: одно напоминание об оценке (UC-19 ход 5а); после закрытия сервером – сразу (UC-16 ход 1а)."""
    due = now - dt.timedelta(seconds=get_protocol().rating_reminder_after_s)
    walks = await db.scalars(
        select(WalkRecord)
        .where(
            WalkRecord.status != WalkStatus.IN_PROGRESS.value,
            WalkRecord.rating.is_(None),
            WalkRecord.rating_skipped.is_(False),
            WalkRecord.rating_reminded_at.is_(None),
            WalkRecord.closed_by_server | (WalkRecord.ended_at <= due),
        )
        .with_for_update(skip_locked=True)
    )
    sent = 0
    for walk in walks:
        walk.rating_reminded_at = now
        record = await notifications.create(
            db,
            walk.user_id,
            NotificationType.RATING_REMINDER,
            "Как прошла прогулка?",
            "Оцени маршрут – это помогает подбирать следующие.",
            Screen.WALK_RATING,
            walk.id,
            now,
        )
        user = await db.get(User, walk.user_id)
        server_event(
            db, "rating_reminder", user, {"walk_id": str(walk.id), "push": record.push_status}, route_id=walk.route_id
        )
        sent += 1
    await db.commit()
    return sent


async def owned(db: AsyncSession, user: User, walk_id: uuid.UUID, for_update: bool = False) -> WalkRecord:
    walk = await db.get(WalkRecord, walk_id, with_for_update=for_update)
    if walk is None or walk.user_id != user.id:
        raise ApiProblem(ProblemCode.WALK_NOT_FOUND, 404)
    return walk


async def view(db: AsyncSession, walk: WalkRecord) -> Walk:
    version = await _current_version(db, walk)
    return Walk(
        id=walk.id,
        route_id=walk.route_id,
        version_id=walk.version_id,
        kind=WalkKind(walk.kind),
        group_id=walk.group_id,
        status=WalkStatus(walk.status),
        started_at=walk.started_at,
        ended_at=walk.ended_at,
        finish_method=FinishMethod(walk.finish_method) if walk.finish_method else None,
        progress=await _progress(db, walk, version),
        stats=_stats(walk),
        rating=walk.rating,
        rating_comment=walk.rating_comment,
        rating_skipped=walk.rating_skipped or None,
    )


async def last_walk(db: AsyncSession, route_id: uuid.UUID) -> LastWalk | None:
    walk_id = await _latest_walk_id(db, route_id)
    walk = await db.get(WalkRecord, walk_id) if walk_id else None
    if walk is None:
        return None
    return LastWalk(
        walk_id=walk.id,
        status=WalkStatus(walk.status),
        started_at=walk.started_at,
        stats=_stats(walk),
        rating=walk.rating,
    )


async def active(db: AsyncSession, user_id: uuid.UUID) -> WalkRecord | None:
    return await db.scalar(
        select(WalkRecord).where(WalkRecord.user_id == user_id, WalkRecord.status == WalkStatus.IN_PROGRESS.value)
    )


async def progress(db: AsyncSession, walk: WalkRecord) -> WalkProgress:
    return await _progress(db, walk, await _current_version(db, walk))


async def _active(db: AsyncSession, user: User, walk_id: uuid.UUID, for_update: bool = False) -> WalkRecord:
    walk = await owned(db, user, walk_id, for_update=for_update)
    if walk.status != WalkStatus.IN_PROGRESS.value:
        raise ApiProblem(ProblemCode.WALK_NOT_ACTIVE, 409)
    return walk


async def _current_version(db: AsyncSession, walk: WalkRecord) -> RouteVersion:
    record = await db.get(RouteVersionRecord, walk.version_id)
    assert record is not None
    return _body(record)


async def _progress(db: AsyncSession, walk: WalkRecord, version: RouteVersion) -> WalkProgress:
    """Отметки текущей версии; после перестроения посещенные до него точки – в visited_stop_orders версии."""
    rows = await db.scalars(
        select(WalkCheckpoint)
        .where(WalkCheckpoint.walk_id == walk.id, WalkCheckpoint.version_id == walk.version_id)
        .order_by(WalkCheckpoint.at)
    )
    visited = {order.root for order in version.visited_stop_orders or []}
    skipped: set[int] = set()
    for row in rows:
        if row.kind == CheckpointKind.VISITED.value:
            visited.add(row.stop_order)
            skipped.discard(row.stop_order)
        elif row.stop_order not in visited:
            skipped.add(row.stop_order)
    return WalkProgress(
        visited_orders=[VisitedOrder(order) for order in sorted(visited)],
        skipped_orders=[SkippedOrder(order) for order in sorted(skipped)],
        total=len(version.stops),
    )


async def _check_joint(db: AsyncSession, user: User, group_id: uuid.UUID | None, route_id: uuid.UUID) -> None:
    """Совместная прогулка (UC-34): маршрут – итог группы, выданный этому участнику."""
    member = await db.get(GroupMemberRecord, (group_id, user.id)) if group_id else None
    group = await db.get(GroupRecord, group_id) if group_id else None
    if member is None or group is None or member.route_id != route_id:
        raise ApiProblem(ProblemCode.GROUP_NOT_FOUND, 404)
    if group.status not in (GroupStatus.DECIDED.value, GroupStatus.FINISHED.value):
        raise ApiProblem(ProblemCode.GROUP_NOT_DECIDED, 409)


async def _first_finished(db: AsyncSession, user: User, walk: WalkRecord) -> bool:
    others = await db.scalar(
        select(func.count())
        .select_from(WalkRecord)
        .where(WalkRecord.user_id == user.id, WalkRecord.id != walk.id, WalkRecord.finish_method.is_not(None))
    )
    return not others


async def _latest_walk_id(db: AsyncSession, route_id: uuid.UUID) -> uuid.UUID | None:
    return await db.scalar(
        select(WalkRecord.id)
        .where(WalkRecord.route_id == route_id)
        .order_by(WalkRecord.started_at.desc(), WalkRecord.created_at.desc())
        .limit(1)
    )


async def _speed_mps(db: AsyncSession, user: User) -> float:
    preferences = await profile.preferences(db, user.id)
    return (preferences.speed_kmh if preferences else get_protocol().default_speed_kmh) / 3.6


def _stats(walk: WalkRecord) -> WalkStats | None:
    return WalkStats.model_validate_json(json.dumps(walk.stats)) if walk.stats else None


def _body(record: RouteVersionRecord) -> RouteVersion:
    return RouteVersion.model_validate_json(json.dumps(record.body))


def _core(point: LatLon) -> core.LatLon:
    return core.LatLon(lat=point.lat, lon=point.lon)
