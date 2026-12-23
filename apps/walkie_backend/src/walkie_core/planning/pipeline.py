import datetime as dt
import enum
import typing as t
import zoneinfo

from pydantic import Field, StrictInt

from walkie_core.base import CoreModel, LatLon
from walkie_core.catalog.interests import VENUE_INTERESTS, Interest
from walkie_core.catalog.model import Place
from walkie_core.context.features import ContextFeatures, FoodStop, VenueKind
from walkie_core.experiment.protocol import Protocol
from walkie_core.planning.builder import RouteBuilder
from walkie_core.planning.problem import PlannedRoute, PlanningProblem, ScoredPlace
from walkie_core.planning.scoring import (
    Adjustments,
    Zone,
    effective_distance_limit_m,
    effective_speed_mps,
    interest_weights,
    select_candidates,
)
from walkie_core.questionnaire.preferences import Preferences


class PlanRequest(CoreModel):
    start: LatLon
    finish: LatLon | None
    start_at: dt.datetime
    budget_s: StrictInt = Field(gt=0)
    k: StrictInt = Field(gt=0)
    preferences: Preferences
    features: ContextFeatures
    adjustments: Adjustments = Adjustments()


class PlanSuccess(CoreModel):
    route: PlannedRoute
    problem: PlanningProblem
    k: StrictInt
    n_actual: StrictInt
    radius_m: StrictInt
    attempts: StrictInt


class Hint(enum.StrEnum):
    INCREASE_BUDGET = "increase_budget"
    MOVE_START = "move_start"
    REMOVE_FINISH = "remove_finish"
    CHANGE_PARAMS = "change_params"


class PlanFailure(CoreModel):
    """not_enough_places: даже при пределе радиуса и n = min_places допустимого маршрута нет."""

    hints: tuple[Hint, ...]
    candidates_found: StrictInt
    attempts: StrictInt


PlanResult = PlanSuccess | PlanFailure


def plan_route(
    request: PlanRequest,
    catalog: t.Sequence[Place],
    protocol: Protocol,
    builder: RouteBuilder,
) -> PlanResult:
    """Генерация (дизайн, раздел 7): n = k по радиусам до предела, затем n − 1 и так далее, не ниже min_places.

    Каждое n проверяется по всем радиусам от меньшего: на большом радиусе топ-K занимают дальние места,
    и маршрут из n − 1 мест, который собирается рядом, на пределе не находится.
    """
    start_at = request.start_at.astimezone(zoneinfo.ZoneInfo(protocol.timezone))
    weights = interest_weights(request.preferences, request.features, request.adjustments)
    radii = protocol.radii_m()
    attempts = 0
    found = 0
    wanted = _reachable(request, catalog, weights, start_at, protocol)
    # Маршрут без названного типа ("и потом в кино"), который есть в пределе радиуса, – запасной: лучше меньше мест,
    # но с кино.
    partial: PlanSuccess | None = None
    for n in range(request.k, min(protocol.min_places, request.k) - 1, -1):
        # Последние попытки для n – с ослабленными пределами категорий, на половине начального радиуса (плотный
        # кластер под короткий предел дистанции P10) и на пределе: уменьшить n хуже, чем взять второе кафе
        # (n – переменная эксперимента).
        fallback = [(radii[0] // 2, True), (radii[-1], True)]
        for radius, relaxed in [*((radius, False) for radius in radii), *fallback]:
            zone = Zone(start=request.start, finish=request.finish, radius_m=float(radius))
            candidates = select_candidates(
                catalog,
                weights,
                request.preferences,
                request.features,
                request.adjustments,
                zone,
                start_at,
                request.budget_s,
                protocol.candidates_top,
                protocol.candidates_per_interest,
            )
            found = max(found, len(candidates))
            if len(candidates) < n:
                continue
            attempts += 1
            problem = _problem(request, start_at, candidates, protocol, relaxed)
            route = builder.build(problem, n)
            if route is not None and not _covers(route, wanted) and (problem.first_interest or problem.last_interest):
                # Якорь "начать с магазина" увел к дальнему магазину, и сырная лавка не влезла: названные типы
                # важнее якорей, порядок из фразы держит валидатор.
                free = problem.model_copy(update={"first_interest": None, "last_interest": None})
                free_route = builder.build(free, n)
                if free_route is not None and _covers(free_route, wanted):
                    problem, route = free, free_route
            if route is not None:
                success = PlanSuccess(
                    route=route, problem=problem, k=request.k, n_actual=n, radius_m=radius, attempts=attempts
                )
                if _covers(route, wanted):
                    return success
                # Запасной – где названного больше всего (баня без пива лучше, чем ни того ни другого).
                if partial is None or _covered(route, wanted) > _covered(partial.route, wanted):
                    partial = success
    if partial is not None:
        return partial
    return PlanFailure(hints=_hints(request, found), candidates_found=found, attempts=attempts)


def _covers(route: PlannedRoute, wanted: set[str]) -> bool:
    return _covered(route, wanted) == len(wanted)


def _covered(route: PlannedRoute, wanted: set[str]) -> int:
    return len(wanted & {c for stop in route.stops for c in stop.place.categories})


def _reachable(
    request: PlanRequest,
    catalog: t.Sequence[Place],
    weights: t.Mapping[Interest, float],
    start_at: dt.datetime,
    protocol: Protocol,
) -> set[str]:
    """Названные типы мест, которые есть среди кандидатов на пределе радиуса."""
    if not request.features.categories:
        return set()
    zone = Zone(start=request.start, finish=request.finish, radius_m=float(protocol.radius_max_m))
    candidates = select_candidates(
        catalog,
        weights,
        request.preferences,
        request.features,
        request.adjustments,
        zone,
        start_at,
        request.budget_s,
        protocol.candidates_top,
        protocol.candidates_per_interest,
    )
    return {c for c in request.features.categories if any(c in s.place.categories for s in candidates)}


def _problem(
    request: PlanRequest,
    start_at: dt.datetime,
    candidates: t.Sequence[ScoredPlace],
    protocol: Protocol,
    relaxed: bool,
) -> PlanningProblem:
    prefs = request.preferences
    long_legs = prefs.avoid_long_legs or request.adjustments.shorter_legs or request.features.short_legs
    demands = _demands(request, candidates)
    return PlanningProblem(
        start=request.start,
        finish=request.finish,
        start_at=start_at,
        budget_s=request.budget_s,
        candidates=tuple(candidates),
        speed_mps=effective_speed_mps(prefs, request.features),
        distance_limit_m=effective_distance_limit_m(prefs, request.features),
        max_leg_m=protocol.long_leg_limit_m if long_legs else None,
        require_venue=request.features.food_stop is FoodStop.YES,
        # Названы заведения ("пекарня, потом ТЦ") – других заведений сверх названных нет; "роллы, паб и кальян" – три.
        max_venues=sum(interest in VENUE_INTERESTS for interest in demands) or protocol.max_venues,
        max_per_interest=_caps(request.features, protocol, relaxed, demands),
        first_interest=_anchor(request.features.first, candidates),
        last_interest=_anchor(request.features.last, candidates),
        required_categories=_required_categories(request, candidates),
        required_interests=tuple(
            wish
            for wish in dict.fromkeys((*request.features.wishes, request.features.several, _named(request, candidates)))
            if wish is not None and _anchor(wish, candidates) is not None
        ),
        sequence=request.features.sequence,
        visit_s=protocol.visit_s,
        named_visit_s=protocol.named_visit_s,
        visit_radius_m=protocol.visit_radius_m,
        tolerance_min=protocol.tolerance_min,
        tolerance_max=protocol.tolerance_max,
    )


def _caps(
    features: ContextFeatures, protocol: Protocol, relaxed: bool, demands: t.Sequence[Interest]
) -> dict[Interest, int]:
    """Не больше max_same_interest мест одной категории, заведений каждого вида – одно. Категория, которой
    просили несколько, – на одно место больше; названные во фразе места ("роллы и паб" – два заведения с едой)
    поднимают предел своей категории до их числа."""
    caps = {interest: 1 if interest in VENUE_INTERESTS else protocol.max_same_interest for interest in Interest}
    if features.several is not None:
        caps[features.several] += 1
    for interest in set(demands):
        caps[interest] = max(caps[interest], demands.count(interest))
    return {interest: cap + relaxed for interest, cap in caps.items()}


def _demands(request: PlanRequest, candidates: t.Sequence[ScoredPlace]) -> list[Interest]:
    """Категории мест, названных во фразе: кухня – еда, каждый тип места – категория лучшего такого кандидата."""
    demands = [Interest.FOOD_MARKETS] if request.features.cuisine else []
    for category in request.features.categories:
        # "Ужин в грузинском ресторане", "бургеры" (fast_food): заведение и кухня – одно место, а не два.
        if request.features.cuisine and category in {VenueKind.RESTAURANT.value, "fast_food"}:
            continue
        best = next((c.place.interest for c in candidates if category in c.place.categories), None)
        if best is not None:
            demands.append(best)
    return demands


def _required_categories(request: PlanRequest, candidates: t.Sequence[ScoredPlace]) -> tuple[str, ...]:
    return tuple(c for c in request.features.categories if any(c in s.place.categories for s in candidates))


def _named(request: PlanRequest, candidates: t.Sequence[ScoredPlace]) -> Interest | None:
    """Категория лучшего места названного во фразе типа ("паб" – food_markets): одно такое место нужно."""
    named = set(request.features.categories)
    return next((c.place.interest for c in candidates if not named.isdisjoint(c.place.categories)), None)


def _anchor(interest: Interest | None, candidates: t.Sequence[ScoredPlace]) -> Interest | None:
    return interest if any(candidate.place.interest is interest for candidate in candidates) else None


def _hints(request: PlanRequest, found: int) -> tuple[Hint, ...]:
    hints = [Hint.MOVE_START] if found < request.k else [Hint.INCREASE_BUDGET]
    if request.finish is not None:
        hints.append(Hint.REMOVE_FINISH)
    hints.append(Hint.CHANGE_PARAMS)
    return tuple(hints)
