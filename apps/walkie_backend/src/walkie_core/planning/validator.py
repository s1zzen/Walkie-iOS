import collections
import datetime as dt
import enum
import itertools

from walkie_core.base import haversine_m
from walkie_core.catalog.model import Place
from walkie_core.planning.problem import PlannedRoute, PlanningProblem
from walkie_core.planning.scoring import step_index


class Violation(enum.StrEnum):
    COUNT = "count"
    DUPLICATE = "duplicate"
    NOT_CANDIDATE = "not_candidate"
    ENDPOINTS = "endpoints"
    TOO_SHORT = "too_short"
    TOO_LONG = "too_long"
    CLOSED = "closed"
    TOO_CLOSE = "too_close"
    DISTANCE_LIMIT = "distance_limit"
    LONG_LEG = "long_leg"
    NO_VENUE = "no_venue"
    SAME_INTEREST = "same_interest"
    ANCHOR = "anchor"
    VENUES = "venues"
    ADJACENT_VENUES = "adjacent_venues"
    SAME_INTEREST_CLOSE = "same_interest_close"
    ORDER = "order"


# Две достопримечательности ближе этого – одна остановка (Кремль и Царь-колокол); кафе рядом с парком можно.
SAME_SPOT_M = 150
# Два места одной категории ближе этого – по сути одно (два сквера через дорогу, две смотровые рядом).
SAME_INTEREST_SPACING_M = 300


# Нарушения, которые можно исправить, только достроив маршрут; при пошаговой вставке не проверяются.
COMPLETION_VIOLATIONS: frozenset[Violation] = frozenset({Violation.COUNT, Violation.TOO_SHORT, Violation.NO_VENUE})


def validate(route: PlannedRoute, problem: PlanningProblem, n: int) -> list[Violation]:
    """Один валидатор для продукта и стенда (дизайн, раздел 7). Пусто – маршрут допустим."""
    found: list[Violation] = []
    places = [stop.place for stop in route.stops]
    ids = [place.id for place in places]
    candidate_ids = {candidate.place.id for candidate in problem.candidates}
    if len(places) != n:
        found.append(Violation.COUNT)
    if len(set(ids)) != len(ids):
        found.append(Violation.DUPLICATE)
    if not set(ids) <= candidate_ids:
        found.append(Violation.NOT_CANDIDATE)
    if route.start != problem.start or route.finish != problem.finish:
        found.append(Violation.ENDPOINTS)
    if route.duration_s < problem.min_duration_s:
        found.append(Violation.TOO_SHORT)
    if route.duration_s > problem.max_duration_s:
        found.append(Violation.TOO_LONG)
    if any(not _open(problem.start_at, stop.arrival_offset_s, stop.visit_s, stop.place) for stop in route.stops):
        found.append(Violation.CLOSED)
    if any(
        haversine_m(a.location, b.location) < 2 * problem.visit_radius_m for a, b in itertools.combinations(places, 2)
    ):
        found.append(Violation.TOO_CLOSE)
    if route.distance_m > problem.distance_limit_m:
        found.append(Violation.DISTANCE_LIMIT)
    if problem.max_leg_m is not None and any(leg.distance_m > problem.max_leg_m for leg in route.legs):
        found.append(Violation.LONG_LEG)
    if problem.require_venue and not any(place.is_venue for place in places):
        found.append(Violation.NO_VENUE)
    counts = collections.Counter(place.interest for place in places)
    if any(count > problem.max_per_interest.get(interest, count) for interest, count in counts.items()):
        found.append(Violation.SAME_INTEREST)
    if places and (
        (problem.first_interest is not None and places[0].interest is not problem.first_interest)
        or (problem.last_interest is not None and places[-1].interest is not problem.last_interest)
    ):
        found.append(Violation.ANCHOR)
    if sum(place.is_venue for place in places) > problem.max_venues:
        found.append(Violation.VENUES)
    if any(
        haversine_m(a.location, b.location)
        < (
            SAME_INTEREST_SPACING_M
            if a.interest is b.interest
            else SAME_SPOT_M
            if not (a.is_venue or b.is_venue)
            else 0
        )
        for a, b in itertools.combinations(places, 2)
    ):
        found.append(Violation.SAME_INTEREST_CLOSE)
    steps = [step_index(problem.sequence, place) for place in places]
    # Два заведения подряд ("кофе, сразу перекус") – только если между ними есть место для прогулки или оба
    # названы во фразе разными шагами ("роллы, потом паб").
    if len(places) >= 3 and any(
        a.is_venue and b.is_venue and (sa is None or sb is None or sa == sb)
        for (a, sa), (b, sb) in itertools.pairwise(zip(places, steps, strict=True))
    ):
        found.append(Violation.ADJACENT_VENUES)
    ordered = [step for step in steps if step is not None]
    if any(a > b for a, b in itertools.pairwise(ordered)):
        found.append(Violation.ORDER)
    return found


def _open(start_at: dt.datetime, offset_s: int, visit_s: int, place: Place) -> bool:
    arrival = start_at + dt.timedelta(seconds=offset_s)
    return place.is_open(arrival, arrival + dt.timedelta(seconds=visit_s))
