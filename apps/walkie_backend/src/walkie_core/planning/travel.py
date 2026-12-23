import typing as t

from walkie_core.base import LatLon, haversine_m
from walkie_core.catalog.model import Place
from walkie_core.planning.problem import Leg, PlannedRoute, PlannedStop, PlanningProblem


class TravelEstimator(t.Protocol):
    """Пешее расстояние между точками; время = расстояние / скорость постановки."""

    def meters(self, a: LatLon, b: LatLon) -> float: ...


class StraightLineEstimator:
    """Прямая × извилистость для сравнений и автономных тестовых данных."""

    def __init__(self, tortuosity: float) -> None:
        self._tortuosity = tortuosity

    def meters(self, a: LatLon, b: LatLon) -> float:
        return haversine_m(a, b) * self._tortuosity


def assemble(
    problem: PlanningProblem,
    order: t.Sequence[Place],
    scores: t.Mapping[str, float],
    estimator: TravelEstimator,
    builder: str,
    extra_visit_s: t.Mapping[str, int] | None = None,
) -> PlannedRoute:
    """Расписание обхода: отрезки по оценщику, приход и посещение по категориям (плюс добор по месту)."""
    stops: list[PlannedStop] = []
    position = problem.start
    offset = 0
    for place in order:
        leg = _leg(problem, estimator, position, place.location)
        offset += leg.duration_s
        visit = problem.visit_of(place) + (extra_visit_s or {}).get(place.id, 0)
        stops.append(PlannedStop(place=place, score=scores[place.id], leg=leg, arrival_offset_s=offset, visit_s=visit))
        offset += visit
        position = place.location
    final_leg = _leg(problem, estimator, position, problem.finish) if problem.finish else None
    return PlannedRoute(
        start=problem.start, finish=problem.finish, stops=tuple(stops), final_leg=final_leg, builder=builder
    )


def _leg(problem: PlanningProblem, estimator: TravelEstimator, a: LatLon, b: LatLon) -> Leg:
    meters = estimator.meters(a, b)
    return Leg(distance_m=round(meters), duration_s=round(meters / problem.speed_mps))
