"""Пешеходная сеть. Один клиент и один кэш на запрос планирования."""

import asyncio
import itertools
import math
import typing as t
from contextlib import contextmanager
from dataclasses import dataclass

import httpx

from walkie_core.base import LatLon, haversine_m
from walkie_core.catalog.model import Place
from walkie_core.planning.builder import GreedyRouteBuilder
from walkie_core.planning.problem import PlannedRoute, PlanningProblem
from walkie_core.planning.refine import refine
from walkie_core.planning.retracing import retraced_meters
from walkie_core.planning.travel import StraightLineEstimator

# Координаты крупных объектов могут указывать на центр территории. Для остановок действует
# более строгий предел visit_radius_m, чтобы посещение можно было засчитать с дорожки.
MAX_ENDPOINT_SNAP_M = 100.0
TABLE_SIZE = 100
Pair = tuple[LatLon, LatLon]


class RoutingUnavailable(Exception):
    pass


class NoPath(RoutingUnavailable):
    """Сервис доступен, но эти точки нельзя соединить пешком."""


@dataclass(frozen=True)
class WalkingPath:
    distance_m: float
    points: list[LatLon]


class PedestrianRouter(t.Protocol):
    async def line(self, a: LatLon, b: LatLon) -> list[LatLon]: ...


def _meters(value: object) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
        raise RoutingUnavailable("Некорректная длина пути")
    return float(value)


def _coordinate(point: t.Sequence[float]) -> LatLon:
    lon, lat = point[:2]
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise RoutingUnavailable("Некорректная геометрия")
    return LatLon(lat=float(lat), lon=float(lon))


def _pairs(route: PlannedRoute) -> list[Pair]:
    points = [route.start, *(stop.place.location for stop in route.stops)]
    if route.finish is not None:
        points.append(route.finish)
    return list(itertools.pairwise(points))


class OsrmPlanner(GreedyRouteBuilder):
    name = "osrm-walk-v1"

    def __init__(self, client: httpx.Client) -> None:
        super().__init__(self)
        self.client = client
        self.calls = 0
        self._blocked_m = 0
        self._matrix: dict[Pair, float | None] = {}
        self._snap: dict[LatLon, float] = {}
        self._paths: dict[Pair, WalkingPath] = {}

    def _query(self, api: str, points: t.Sequence[LatLon], **params: str) -> dict[str, t.Any]:
        coords = ";".join(f"{p.lon:.7f},{p.lat:.7f}" for p in points)
        self.calls += 1
        try:
            response = self.client.get(f"{api}/v1/foot/{coords}", params=params)
            data = response.json()
            if isinstance(data, dict) and data.get("code") in ("NoRoute", "NoTable", "NoSegment"):
                raise NoPath("Нет пешеходной связи")
            response.raise_for_status()
            if not isinstance(data, dict) or data.get("code") != "Ok":
                raise RoutingUnavailable("Нет ответа маршрутизатора")
            return data
        except (httpx.HTTPError, ValueError) as exc:
            raise RoutingUnavailable("Ошибка ответа маршрутизатора") from exc

    def _table(self, points: list[LatLon]) -> None:
        if all((a, b) in self._matrix for a in points for b in points):
            return
        if len(points) > TABLE_SIZE:
            # При большом числе явно запрошенных категорий резерв кандидатов может превысить top-K.
            chunks = [points[i : i + TABLE_SIZE // 2] for i in range(0, len(points), TABLE_SIZE // 2)]
            for left, right in itertools.combinations(chunks, 2):
                self._table(left + right)
            return
        data = self._query("table", points, annotations="distance")
        try:
            for field in ("sources", "destinations"):
                for point, snap in zip(points, data[field], strict=True):
                    self._snap[point] = max(self._snap.get(point, 0), _meters(snap["distance"]) if snap else math.inf)
            for a, row in zip(points, data["distances"], strict=True):
                for b, value in zip(points, row, strict=True):
                    self._matrix[a, b] = None if value is None else _meters(value)
        except (KeyError, TypeError, IndexError, ValueError) as exc:
            raise RoutingUnavailable("Некорректная матрица расстояний") from exc

    def meters(self, a: LatLon, b: LatLon) -> float:
        if (a, b) in self._paths:
            return self._paths[a, b].distance_m
        distance = self._matrix[a, b]
        # Непроходимая пара всегда нарушает лимит валидатора даже при частичной вставке.
        if distance is None:
            if not self._blocked_m:
                raise NoPath("Нет пешеходной связи")
            return float(self._blocked_m)
        return distance

    def path(self, a: LatLon, b: LatLon) -> WalkingPath:
        if (a, b) in self._paths:
            return self._paths[a, b]
        data = self._query("route", [a, b], overview="full", geometries="geojson")
        try:
            route = data["routes"][0]
            distance = _meters(route["distance"])
            points = [_coordinate(p) for p in route["geometry"]["coordinates"]]
            if len(points) < 2:
                raise RoutingUnavailable("Неполная линия маршрута")
            for p, waypoint in zip((a, b), data["waypoints"], strict=True):
                self._snap[p] = max(self._snap.get(p, 0), _meters(waypoint["distance"]))
        except (KeyError, IndexError, ValueError, TypeError) as exc:
            raise RoutingUnavailable("Некорректный пешеходный переход") from exc
        # OSRM возвращает точки на пешеходной сети. Не рисуем срез до центра здания.
        self._paths[a, b] = WalkingPath(distance, points)
        return self._paths[a, b]

    def closest(self, pairs: t.Sequence[Pair], radius_m: float) -> tuple[int, WalkingPath]:
        if not pairs:
            raise NoPath("Нет точек для сравнения")
        if len(pairs) > 1:
            self._table(list(dict.fromkeys(itertools.chain.from_iterable(pairs))))
            indices = [i for i, pair in enumerate(pairs) if self._matrix[pair] is not None]
            indices.sort(key=lambda i: self.meters(*pairs[i]))
        else:
            indices = [0]
        for i in indices:
            a, b = pairs[i]
            if max(self._snap.get(a, 0), self._snap.get(b, 0)) > radius_m:
                continue
            try:
                path = self.path(a, b)
            except NoPath:
                continue
            if max(self._snap[a], self._snap[b]) <= radius_m:
                return i, path
        raise NoPath("Нет доступного перехода")

    def build(self, problem: PlanningProblem, n: int) -> PlannedRoute | None:
        self._blocked_m = problem.distance_limit_m + 1
        start, end = problem.start, problem.finish
        points = [start, *(c.place.location for c in problem.candidates)]
        if end is not None:
            points.append(end)
        try:
            self._table(list(dict.fromkeys(points)))
        except NoPath:
            return None
        if self._snap[start] > MAX_ENDPOINT_SNAP_M or (end and self._snap[end] > MAX_ENDPOINT_SNAP_M):
            return None

        def reachable(p: LatLon) -> bool:
            return (
                self._snap[p] <= problem.visit_radius_m
                and self._matrix[start, p] is not None
                and (end is None or self._matrix[p, end] is not None)
            )

        pool = tuple(c for c in problem.candidates if reachable(c.place.location))
        if len(pool) < n:
            return None
        problem = problem.model_copy(update={"candidates": pool})
        initial = super().build(problem, n)
        if initial is None:
            return None
        scores = {c.place.id: c.score for c in pool}

        def schedule(order: list[Place]) -> PlannedRoute | None:
            return self.schedule(problem, order, scores)

        def retrace(route: PlannedRoute) -> float:
            try:
                paths = [self.path(a, b).points for a, b in _pairs(route)]
            except NoPath:
                return math.inf
            if self._snap[start] > MAX_ENDPOINT_SNAP_M or (end and self._snap[end] > MAX_ENDPOINT_SNAP_M):
                return math.inf
            if any(not reachable(stop.place.location) for stop in route.stops):
                return math.inf
            return retraced_meters(paths)

        if not math.isfinite(retrace(initial)):
            return None
        # Пересчитываем по ответу route, даже если table отличается на округление.
        exact = schedule([s.place for s in initial.stops])
        if exact is None:
            return None
        chosen = refine(problem, exact, schedule, retrace)
        if chosen is exact:
            return exact
        result = schedule([s.place for s in chosen.stops])
        if result is None or result.distance_m > 1.1 * exact.distance_m:
            return exact
        return result

    def lines(self, route: PlannedRoute) -> list[list[LatLon]]:
        return [self._paths[pair].points for pair in _pairs(route)]


class OsrmRouter:
    def __init__(self, base_url: str) -> None:
        self._base_url = base_url.rstrip("/") + "/"

    @contextmanager
    def planner(self) -> t.Iterator[OsrmPlanner]:
        with httpx.Client(base_url=self._base_url, timeout=5, trust_env=False) as client:
            yield OsrmPlanner(client)

    async def line(self, a: LatLon, b: LatLon) -> list[LatLon]:
        return (await shortest_path(self, [(a, b)]))[1].points


class StraightRouter:
    """Только локальные фикстуры без пешеходного сервера."""

    async def line(self, a: LatLon, b: LatLon) -> list[LatLon]:
        return [a, b]


async def shortest_path(
    router: PedestrianRouter, pairs: t.Sequence[Pair], *, radius_m: float = MAX_ENDPOINT_SNAP_M
) -> tuple[int, WalkingPath]:
    if isinstance(router, OsrmRouter):
        def find() -> tuple[int, WalkingPath]:
            with router.planner() as planner:
                return planner.closest(pairs, radius_m)

        return await asyncio.to_thread(find)
    if not pairs:
        raise NoPath("Нет точек для сравнения")
    index = min(range(len(pairs)), key=lambda i: haversine_m(*pairs[i]))
    points = await router.line(*pairs[index])
    return index, WalkingPath(sum(haversine_m(a, b) for a, b in itertools.pairwise(points)), points)


T = t.TypeVar("T")


async def plan_with_router(
    router: PedestrianRouter, tortuosity: float, plan: t.Callable[[GreedyRouteBuilder], T]
) -> tuple[T, GreedyRouteBuilder]:
    if isinstance(router, OsrmRouter):
        def run() -> tuple[T, GreedyRouteBuilder]:
            with router.planner() as builder:
                return plan(builder), builder

        return await asyncio.to_thread(run)
    fake = GreedyRouteBuilder(StraightLineEstimator(tortuosity))
    return plan(fake), fake


async def route_lines(
    router: PedestrianRouter, builder: GreedyRouteBuilder, route: PlannedRoute
) -> list[list[LatLon]]:
    if isinstance(builder, OsrmPlanner):
        return builder.lines(route)
    return [await router.line(a, b) for a, b in _pairs(route)]
