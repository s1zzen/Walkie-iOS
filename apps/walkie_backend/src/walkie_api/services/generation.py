import datetime as dt
import json
import time
import typing as t
import uuid
import zoneinfo

from pydantic import AnyUrl, JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.clock import utcnow
from walkie_api.db import models
from walkie_api.db.models import CorrectionRecord, GenerationRecord, RouteVersionRecord, User
from walkie_api.integrations.catalog import Card, CatalogUnavailable
from walkie_api.integrations.llm import ConstraintKind, ParsedConstraint
from walkie_api.integrations.router import OsrmPlanner, OsrmRouter, RoutingUnavailable, plan_with_router, route_lines
from walkie_api.integrations.weather import WeatherProvider, WeatherUnavailable
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    Generation,
    GenerationKind,
    GenerationRequest,
    GenerationStage,
    GenerationStatus,
    InterestId,
    LatLon,
    Leg,
    Place,
    Problem,
    ProblemCode,
    ProblemHint,
    ReasonChip,
    RouteStatus,
    RouteSummary,
    RouteVersion,
    Stop,
    VersionKind,
)
from walkie_api.services import context, profile, routes
from walkie_api.services.events import server_event
from walkie_api.services.providers import Providers
from walkie_api.settings import get_protocol
from walkie_core import base as core
from walkie_core.catalog.model import Place as CorePlace
from walkie_core.context.auto import WeatherNow, infer_features
from walkie_core.context.merge import resolve_features
from walkie_core.planning.builder import GreedyRouteBuilder
from walkie_core.planning.pipeline import PlanFailure, PlanRequest, PlanSuccess, plan_route
from walkie_core.planning.reasons import REASON_FALLBACK, place_reasons, route_title
from walkie_core.planning.retracing import retraced_meters
from walkie_core.planning.scoring import Adjustments

ACTIVE = (GenerationStatus.QUEUED.value, GenerationStatus.RUNNING.value)
VERSION_KINDS = {
    GenerationKind.INITIAL: VersionKind.INITIAL,
    GenerationKind.ALTERNATIVE: VersionKind.ALTERNATIVE,
    GenerationKind.CORRECTION: VersionKind.CORRECTION,
}
# Маршрут с прогулкой менять нельзя (UC-14, UC-15): статусы после старта.
WALKED = (RouteStatus.IN_PROGRESS.value, RouteStatus.COMPLETED.value, RouteStatus.NOT_COMPLETED.value)


class GenerationFailed(Exception):
    def __init__(
        self, code: ProblemCode, hints: list[ProblemHint] | None = None, candidates_found: int | None = None
    ) -> None:
        super().__init__(code.value)
        self.code = code
        self.hints = hints
        self.candidates_found = candidates_found


async def start(
    db: AsyncSession, user: User, route_id: uuid.UUID, request: GenerationRequest, providers: Providers
) -> tuple[Generation, bool]:
    """UC-11, UC-14, UC-15. Построение быстрое (greedy), поэтому выполняется в запросе: 202 приходит готовым."""
    route = await routes.owned(db, user, route_id, for_update=True)
    existing = await db.get(GenerationRecord, request.request_id)
    if existing is not None:
        if existing.route_id != route.id:
            raise ApiProblem(ProblemCode.ID_CONFLICT, 409)
        return _view(existing), False
    correction = await _check_can_start(db, user, route, request)
    record = GenerationRecord(
        request_id=request.request_id,
        route_id=route.id,
        kind=request.kind.value,
        status=GenerationStatus.RUNNING.value,
        stage=GenerationStage.COLLECTING_PLACES.value,
        correction_id=request.correction_id,
        started_at=utcnow(),
    )
    db.add(record)
    await db.flush()
    await _run(db, user, route, record, correction, providers)
    generation = _view(record)
    await db.commit()
    return generation, True


async def get(db: AsyncSession, user: User, route_id: uuid.UUID, request_id: uuid.UUID) -> Generation:
    return _view(await _owned(db, user, route_id, request_id))


async def cancel(db: AsyncSession, user: User, route_id: uuid.UUID, request_id: uuid.UUID) -> Generation:
    """S-17 "Отменить": черновик и k остаются; готовую или упавшую генерацию отмена не меняет."""
    record = await _owned(db, user, route_id, request_id)
    if record.status in ACTIVE:
        record.status = GenerationStatus.CANCELLED.value
        record.finished_at = utcnow()
        server_event(db, "generation_cancelled", user, {"kind": record.kind}, route_id=route_id)
        await db.commit()
    return _view(record)


async def _check_can_start(
    db: AsyncSession, user: User, route: models.Route, request: GenerationRequest
) -> CorrectionRecord | None:
    if route.status == RouteStatus.ABANDONED.value:
        raise ApiProblem(ProblemCode.ROUTE_NOT_EDITABLE, 409)
    if route.status in WALKED:
        raise ApiProblem(ProblemCode.WALK_STARTED, 409)
    if not await profile.is_confirmed(db, user.id):
        raise ApiProblem(ProblemCode.PROFILE_INCOMPLETE, 409)
    latest = await routes.latest_version(db, route.id)
    correction = None
    if request.kind is GenerationKind.INITIAL:
        if latest is not None:
            raise ApiProblem(ProblemCode.ROUTE_ALREADY_BUILT, 409)
        if route.start is None or route.budget_s is None:
            raise ApiProblem(ProblemCode.ROUTE_PARAMS_INCOMPLETE, 409)
        if not await context.is_complete(db, user, route):
            raise ApiProblem(ProblemCode.CONTEXT_INCOMPLETE, 409)
    elif latest is None:
        raise ApiProblem(ProblemCode.ROUTE_NOT_BUILT, 409)
    elif request.kind is GenerationKind.ALTERNATIVE:
        if route.alternatives_used >= get_protocol().max_alternatives:
            raise ApiProblem(ProblemCode.ALTERNATIVE_LIMIT_REACHED, 409)
    else:
        if request.correction_id is None:
            raise ApiProblem(ProblemCode.VALIDATION_ERROR, 422, detail="correction_id is required for kind=correction")
        correction = await db.get(CorrectionRecord, request.correction_id)
        if (
            correction is None
            or correction.route_id != route.id
            or correction.status != "understood"
            or correction.version_id != latest.id
        ):
            raise ApiProblem(ProblemCode.CORRECTION_NOT_CONFIRMABLE, 409)
    active = await db.scalar(
        select(GenerationRecord.request_id).where(
            GenerationRecord.route_id == route.id, GenerationRecord.status.in_(ACTIVE)
        )
    )
    if active is not None:
        raise ApiProblem(ProblemCode.GENERATION_IN_PROGRESS, 409)
    return correction


async def _run(
    db: AsyncSession,
    user: User,
    route: models.Route,
    record: GenerationRecord,
    correction: CorrectionRecord | None,
    providers: Providers,
) -> None:
    started = time.perf_counter()
    kind = GenerationKind(record.kind)
    planner = OsrmPlanner if isinstance(providers.router, OsrmRouter) else GreedyRouteBuilder
    payload: dict[str, JsonValue] = {"kind": kind.value, "builder": planner.name}
    try:
        version = await _build(db, user, route, record, kind, correction, providers, payload)
    except GenerationFailed as failure:
        record.status = GenerationStatus.FAILED.value
        record.candidates_found = failure.candidates_found
        record.problem = Problem(
            type="about:blank",
            title=failure.code.value,
            status=422,
            code=failure.code,
            hints=failure.hints,
        ).model_dump(mode="json", exclude_none=True)
        payload["problem"] = failure.code.value
    else:
        record.status = GenerationStatus.SUCCEEDED.value
        record.version_id = version.id
        route.status = RouteStatus.BUILT.value
        if kind is GenerationKind.ALTERNATIVE:
            route.alternatives_used += 1
    record.finished_at = utcnow()
    route.updated_at = record.finished_at
    payload["status"] = record.status
    payload["duration_ms"] = round((time.perf_counter() - started) * 1000)
    payload["candidates_found"] = record.candidates_found
    server_event(db, "generation_finished", user, payload, route_id=route.id, k=route.k)


class Plan(t.NamedTuple):
    result: PlanSuccess
    lines: list[list[core.LatLon]]
    cards: dict[str, Card]
    confirmed: profile.ConfirmedProfile


class NoPlan(Exception):
    def __init__(self, failure: PlanFailure) -> None:
        super().__init__("no plan")
        self.failure = failure


async def plan(
    db: AsyncSession,
    user: User,
    route: models.Route,
    providers: Providers,
    start: core.LatLon,
    budget_s: int,
    ks: t.Sequence[int],
    adjustments: Adjustments,
    payload: dict[str, JsonValue],
    record: GenerationRecord | None = None,
) -> Plan:
    """Общая часть генерации и перестроения: каталог → признаки контекста → ядро (по очереди k из ks) → линия."""
    protocol = get_protocol()
    confirmed = await profile.confirmed(db, user.id)
    assert confirmed is not None
    finish = _finish(route)
    now = utcnow()

    reach = protocol.radius_max_m + (core.haversine_m(start, finish) if finish else 0)
    try:
        places = await providers.catalog.near(db, start, reach)
    except CatalogUnavailable as exc:
        raise GenerationFailed(ProblemCode.CATALOG_UNAVAILABLE) from exc

    _stage(record, GenerationStage.CHECKING_HOURS)
    weather = await weather_now(providers.weather, start)
    local_now = now.astimezone(zoneinfo.ZoneInfo(protocol.timezone))
    features, sources = resolve_features(
        user.context_branch,
        infer_features(confirmed.answers, local_now, weather),
        await context.answers(db, route.id),
        context.parsed_phrase(route),
        protocol.phrase_confidence_min,
    )
    payload.update(
        {
            "profile_version": confirmed.number,
            "features": features.model_dump(mode="json"),
            "sources": sources.model_dump(mode="json"),
            "weather_known": weather is not None,
        }
    )

    _stage(record, GenerationStage.ORDERING)

    def calculate(builder: GreedyRouteBuilder) -> PlanSuccess | PlanFailure | None:
        result: PlanSuccess | PlanFailure | None = None
        for k in ks:
            request = PlanRequest(
                start=start,
                finish=finish,
                start_at=now,
                budget_s=budget_s,
                k=k,
                preferences=confirmed.preferences,
                features=features,
                adjustments=adjustments,
            )
            result = plan_route(request, places, protocol, builder)
            if isinstance(result, PlanSuccess):
                break
        return result

    try:
        result, builder = await plan_with_router(providers.router, protocol.tortuosity, calculate)
    except RoutingUnavailable as exc:
        raise GenerationFailed(ProblemCode.ROUTING_UNAVAILABLE) from exc
    if not isinstance(result, PlanSuccess):
        assert result is not None
        raise NoPlan(result)
    payload.update({"n_actual": result.n_actual, "radius_m": result.radius_m, "attempts": result.attempts})

    _stage(record, GenerationStage.BUILDING_LINE)
    try:
        lines = await route_lines(providers.router, builder, result.route)
    except RoutingUnavailable as exc:
        raise GenerationFailed(ProblemCode.ROUTING_UNAVAILABLE) from exc
    payload["router_calls"] = builder.calls if isinstance(builder, OsrmPlanner) else len(lines)
    if isinstance(builder, OsrmPlanner):
        payload["planned_distance_m"] = result.route.distance_m
        payload["planned_retraced_m"] = round(retraced_meters(lines))
    cards = await providers.catalog.cards(db, [stop.place.id for stop in result.route.stops])
    return Plan(result=result, lines=lines, cards=cards, confirmed=confirmed)


async def add_version(
    db: AsyncSession, route: models.Route, kind: VersionKind, planned: Plan, body: RouteVersion | None = None
) -> RouteVersionRecord:
    """Новая версия маршрута: тело по схеме RouteVersion и места ядра для часов работы."""
    previous = await _latest_record(db, route.id)
    number = previous.number + 1 if previous else 1
    now = utcnow()
    version_id = uuid.uuid4()
    if body is None:
        body = version_body(version_id, route, number, kind, planned, now)
    else:
        body = body.model_copy(update={"id": version_id, "number": number, "created_at": now})
    places = [stop.place.model_dump(mode="json") for stop in planned.result.route.stops]
    record = RouteVersionRecord(
        id=version_id,
        route_id=route.id,
        number=number,
        kind=kind.value,
        n_actual=planned.result.n_actual,
        radius_m=planned.result.radius_m,
        profile_version=planned.confirmed.number,
        builder=planned.result.route.builder,
        protocol_version=get_protocol().version,
        body=body.model_dump(mode="json", exclude_none=True),
        places=places,
        created_at=now,
    )
    db.add(record)
    return record


async def _build(
    db: AsyncSession,
    user: User,
    route: models.Route,
    record: GenerationRecord,
    kind: GenerationKind,
    correction: CorrectionRecord | None,
    providers: Providers,
    payload: dict[str, JsonValue],
) -> RouteVersionRecord:
    assert route.start is not None and route.budget_s is not None
    previous = await _latest_record(db, route.id)
    try:
        planned = await plan(
            db,
            user,
            route,
            providers,
            _core_point(route.start["location"]),
            route.budget_s,
            [route.k],
            _adjustments(kind, previous, correction),
            payload,
            record,
        )
    except NoPlan as exc:
        raise _failure(kind, route.k, exc.failure) from exc
    record.candidates_found = len(planned.result.problem.candidates)
    version = await add_version(db, route, VERSION_KINDS[kind], planned)
    if kind is GenerationKind.ALTERNATIVE:
        server_event(db, "route_rebuild", user, {"from_version": version.number - 1}, route_id=route.id, k=route.k)
    return version


def _stage(record: GenerationRecord | None, stage: GenerationStage) -> None:
    if record is not None:
        record.stage = stage.value


def version_body(
    version_id: uuid.UUID, route: models.Route, number: int, kind: VersionKind, plan: Plan, now: dt.datetime
) -> RouteVersion:
    protocol = get_protocol()
    planned = plan.result.route
    cards, lines, answers = plan.cards, plan.lines, plan.confirmed.answers
    stops = []
    for order, stop in enumerate(planned.stops, start=1):
        reasons = [
            ReasonChip(text=chip.text, question_id=chip.question_id) for chip in place_reasons(stop.place, answers)
        ]
        stops.append(
            Stop(
                order=order,
                place=_place(stop.place, cards.get(stop.place.id, Card()), now),
                arrival_offset_s=stop.arrival_offset_s,
                visit_s=stop.visit_s,
                walk_from_previous_s=stop.leg.duration_s,
                visit_radius_m=protocol.visit_radius_m,
                min_dwell_s=protocol.min_dwell_s,
                reasons=reasons,
                reason_fallback=None if reasons else REASON_FALLBACK,
            )
        )
    legs = [
        Leg(
            from_order=index,
            to_order=index + 1,
            distance_m=leg.distance_m,
            duration_s=leg.duration_s,
            points=[to_point(point) for point in lines[index]],
        )
        for index, leg in enumerate(planned.legs)
    ]
    end = planned.finish or planned.stops[-1].place.location
    waypoints = [
        planned.start,
        *(stop.place.location for stop in planned.stops),
        *([planned.finish] if planned.finish else []),
    ]
    return RouteVersion(
        id=version_id,
        route_id=route.id,
        number=number,
        kind=kind,
        created_at=now,
        title=route_title(planned),
        summary=RouteSummary(
            distance_m=planned.distance_m,
            duration_s=planned.duration_s,
            walking_s=planned.walking_s,
            places_count=len(planned.stops),
        ),
        start=to_point(planned.start),
        end=to_point(end),
        stops=stops,
        legs=legs,
        yandex_maps_url=AnyUrl(
            "https://yandex.ru/maps/?rtt=pd&rtext=" + "~".join(f"{p.lat:.6f},{p.lon:.6f}" for p in waypoints)
        ),
    )


def _place(place: CorePlace, card: Card, now: dt.datetime) -> Place:
    return Place(
        id=place.id,
        name=place.name,
        interest=InterestId(place.interest.value),
        categories=list(place.categories),
        location=to_point(place.location),
        address=card.address,
        hours_text=card.hours_text,
        open_now=place.is_open(now, now + dt.timedelta(minutes=1)) if place.hours else None,
        rating=place.rating,
        photo_url=AnyUrl(card.photo_url) if card.photo_url else None,
        description=card.description,
    )


def _adjustments(
    kind: GenerationKind, previous: RouteVersionRecord | None, correction: CorrectionRecord | None
) -> Adjustments:
    """ "Другой вариант" – без мест предыдущей версии; корректировка – ограничения из "Мы поняли так"."""
    previous_ids = [str(place["id"]) for place in previous.places] if previous else []
    if kind is GenerationKind.ALTERNATIVE:
        return Adjustments(excluded_place_ids=frozenset(previous_ids))
    if kind is not GenerationKind.CORRECTION or correction is None:
        return Adjustments()
    constraints = [ParsedConstraint.model_validate_json(json.dumps(item)) for item in correction.constraints]
    replaced = {
        previous_ids[c.stop_order - 1]
        for c in constraints
        if c.kind is ConstraintKind.REPLACE_PLACE and c.stop_order and c.stop_order <= len(previous_ids)
    }
    return Adjustments(
        excluded_place_ids=frozenset(replaced),
        excluded_interests=frozenset(
            c.interest for c in constraints if c.kind is ConstraintKind.EXCLUDE_INTEREST and c.interest
        ),
        boosted_interests=frozenset(
            c.interest for c in constraints if c.kind is ConstraintKind.ADD_INTEREST and c.interest
        ),
        shorter_legs=any(c.kind is ConstraintKind.SHORTER_LEGS for c in constraints),
    )


def _failure(kind: GenerationKind, k: int, result: PlanFailure) -> GenerationFailed:
    hints = [ProblemHint(hint.value) for hint in result.hints]
    if kind is GenerationKind.ALTERNATIVE:
        return GenerationFailed(ProblemCode.NO_ALTERNATIVE_PLACES, hints, result.candidates_found)
    if result.candidates_found < min(get_protocol().min_places, k):
        return GenerationFailed(ProblemCode.NOT_ENOUGH_PLACES, hints, result.candidates_found)
    return GenerationFailed(ProblemCode.ROUTE_NOT_FEASIBLE, hints, result.candidates_found)


async def weather_now(provider: WeatherProvider, point: core.LatLon) -> WeatherNow | None:
    try:
        report = await provider.current(point)
    except WeatherUnavailable:
        return None
    return WeatherNow(temperature_c=report.temperature_c, precipitation_mm_h=report.precipitation_mm_h)


async def _latest_record(db: AsyncSession, route_id: uuid.UUID) -> RouteVersionRecord | None:
    return await db.scalar(
        select(RouteVersionRecord)
        .where(RouteVersionRecord.route_id == route_id)
        .order_by(RouteVersionRecord.number.desc())
        .limit(1)
    )


async def _owned(db: AsyncSession, user: User, route_id: uuid.UUID, request_id: uuid.UUID) -> GenerationRecord:
    await routes.owned(db, user, route_id)
    record = await db.get(GenerationRecord, request_id)
    if record is None or record.route_id != route_id:
        raise ApiProblem(ProblemCode.GENERATION_NOT_FOUND, 404)
    return record


def _view(record: GenerationRecord) -> Generation:
    return Generation(
        request_id=record.request_id,
        route_id=record.route_id,
        kind=GenerationKind(record.kind),
        status=GenerationStatus(record.status),
        stage=GenerationStage(record.stage) if record.stage else None,
        started_at=record.started_at,
        finished_at=record.finished_at,
        version_id=record.version_id,
        candidates_found=record.candidates_found,
        problem=Problem.model_validate_json(json.dumps(record.problem)) if record.problem else None,
    )


def _finish(route: models.Route) -> core.LatLon | None:
    if not route.finish or route.finish.get("mode") != "point":
        return None
    return _core_point(route.finish["location"])


def _core_point(value: JsonValue) -> core.LatLon:
    assert isinstance(value, dict)
    lat, lon = value["lat"], value["lon"]
    assert isinstance(lat, int | float) and isinstance(lon, int | float)
    return core.LatLon(lat=float(lat), lon=float(lon))


def to_point(point: core.LatLon) -> LatLon:
    return LatLon(lat=point.lat, lon=point.lon)
