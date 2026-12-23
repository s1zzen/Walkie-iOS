"""Контракт пешеходного маршрутизатора без сети и без базы данных."""

import asyncio
import datetime as dt
import unittest
from contextlib import nullcontext
from unittest.mock import patch

import httpx

from walkie_api.integrations.router import NoPath, OsrmPlanner, OsrmRouter, Pair, RoutingUnavailable, shortest_path
from walkie_core.base import LatLon, haversine_m
from walkie_core.catalog.interests import Interest
from walkie_core.catalog.model import Place
from walkie_core.planning.problem import PlanningProblem, ScoredPlace
from walkie_core.planning.retracing import retraced_meters

START = LatLon(lat=55.73, lon=37.62)
PARK = LatLon(lat=55.732, lon=37.625)
OTHER = LatLon(lat=55.73, lon=37.626)
FINISH = LatLon(lat=55.73, lon=37.632)


def _problem(*places: LatLon, finish: LatLon | None = None, limit: int = 5000) -> PlanningProblem:
    candidates = []
    for i, point in enumerate(places):
        place = Place(
            id=str(i),
            name=f"Сквер {i}",
            interest=Interest.PARKS_NATURE,
            categories=("park",),
            location=point,
            outdoor=True,
        )
        candidates.append(ScoredPlace(place=place, score=1.0 - i * 0.05))
    return PlanningProblem(
        start=START,
        finish=finish,
        start_at=dt.datetime(2026, 12, 19, 12),
        budget_s=3600,
        candidates=tuple(candidates),
        speed_mps=1.25,
        distance_limit_m=limit,
        max_leg_m=None,
        require_venue=False,
        max_venues=2,
        max_per_interest={},
        visit_s={Interest.PARKS_NATURE: 300},
        visit_radius_m=40,
        tolerance_min=0.1,
        tolerance_max=1.1,
    )


class OsrmTests(unittest.TestCase):
    def setUp(self) -> None:
        self.matrix: dict[Pair, float | None] = {}
        self.distances: dict[Pair, float] = {}
        self.snaps: dict[LatLon, float] = {}
        self.route_snaps: dict[LatLon, float] = {}
        self.geometry: dict[Pair, list[LatLon]] = {}
        self.no_route: set[Pair] = set()
        self.requests: list[Pair] = []
        self.tables: list[list[LatLon]] = []
        client = self.enterContext(httpx.Client(base_url="http://osrm", transport=httpx.MockTransport(self.osrm)))
        self.planner = OsrmPlanner(client)

    def osrm(self, request: httpx.Request) -> httpx.Response:
        _, api, version, profile, query = request.url.path.split("/")
        self.assertEqual((version, profile), ("v1", "foot"))
        points = []
        for pair in query.split(";"):
            lon, lat = map(float, pair.split(","))
            points.append(LatLon(lat=lat, lon=lon))
        if api == "table":
            self.assertEqual(request.url.params["annotations"], "distance")
            self.tables.append(points)
            snaps = [{"distance": self.snaps.get(p, 0)} for p in points]
            matrix = [[0 if a == b else self.matrix.get((a, b), 500) for b in points] for a in points]
            data = {"code": "Ok", "sources": snaps, "destinations": snaps, "distances": matrix}
            return httpx.Response(200, json=data)

        self.assertEqual(api, "route")
        self.assertEqual(request.url.params["overview"], "full")
        self.assertEqual(request.url.params["geometries"], "geojson")
        a, b = points
        self.requests.append((a, b))
        if (a, b) in self.no_route:
            return httpx.Response(400, json={"code": "NoRoute"})
        coords = [[p.lon, p.lat] for p in self.geometry.get((a, b), points)]
        distance = self.distances[a, b] if (a, b) in self.distances else self.matrix.get((a, b), 500)
        paths = [{"distance": distance, "geometry": {"type": "LineString", "coordinates": coords}}]
        waypoints = [{"distance": self.route_snaps.get(p, self.snaps.get(p, 0))} for p in points]
        return httpx.Response(200, json={"code": "Ok", "routes": paths, "waypoints": waypoints})

    def test_route_overrides_table_for_length_arrival_and_finish(self) -> None:
        self.distances = {(START, PARK): 560.4, (PARK, FINISH): 605.9}
        route = self.planner.build(_problem(PARK, finish=FINISH), 1)
        assert route is not None
        self.assertEqual(route.distance_m, 560 + 606)
        self.assertEqual(route.stops[0].arrival_offset_s, round(560.4 / 1.25))
        self.assertEqual(route.walking_s, round(560.4 / 1.25) + round(605.9 / 1.25))
        self.assertEqual(self.planner.meters(START, PARK), 560.4)

    def test_route_over_budget_after_table_is_rejected(self) -> None:
        self.distances[START, PARK] = 720
        self.assertIsNone(self.planner.build(_problem(PARK, limit=600), 1))
        self.assertEqual(self.requests, [(START, PARK)])

    def test_unreachable_pairs_are_never_used_as_straight_lines(self) -> None:
        self.matrix = {(START, PARK): None, (OTHER, START): None}
        route = self.planner.build(_problem(PARK, OTHER), 1)
        assert route is not None
        self.assertEqual(route.stops[0].place.location, OTHER)
        self.assertIsNone(self.planner.build(_problem(PARK, OTHER, finish=START), 1))
        self.assertEqual(self.requests, [(START, OTHER)])

    def test_inaccessible_intermediate_leg_blocks_both_orders(self) -> None:
        self.matrix = {(PARK, FINISH): None, (FINISH, PARK): None}
        self.assertIsNone(self.planner.build(_problem(PARK, FINISH), 2))
        self.assertFalse(self.requests)

    def test_visit_radius_is_stricter_than_endpoint_snap(self) -> None:
        self.snaps = {START: 90, FINISH: 100, PARK: 40.1, OTHER: 40}
        route = self.planner.build(_problem(PARK, OTHER, finish=FINISH), 1)
        assert route is not None
        self.assertEqual(route.stops[0].place.location, OTHER)
        self.assertEqual(self.requests, [(START, OTHER), (OTHER, FINISH)])

    def test_distant_endpoint_blocked_before_geometry(self) -> None:
        self.snaps[FINISH] = 100.1
        self.assertIsNone(self.planner.build(_problem(PARK, finish=FINISH), 1))
        self.assertFalse(self.requests)

    def test_recheck_snap_after_route(self) -> None:
        self.route_snaps[PARK] = 41
        self.assertIsNone(self.planner.build(_problem(PARK), 1))
        self.assertEqual(self.requests, [(START, PARK)])

    def test_no_synthetic_segments_to_building_centres(self) -> None:
        a = LatLon(lat=55.7301, lon=START.lon)
        b = LatLon(lat=55.7318, lon=PARK.lon)
        self.snaps = {START: 11.1, PARK: 22.2}
        self.geometry[START, PARK] = [a, b]
        route = self.planner.build(_problem(PARK), 1)
        assert route is not None
        self.assertEqual(route.stops[0].place.location, PARK)
        self.assertEqual(self.planner.lines(route), [[a, b]])

    def test_ring_counts_return_and_reuses_cached_geometry(self) -> None:
        route = self.planner.build(_problem(PARK, finish=START), 1)
        assert route is not None
        self.assertEqual(self.tables, [[START, PARK]])
        self.assertEqual(route.distance_m, 1000)
        self.assertAlmostEqual(retraced_meters(self.planner.lines(route)), haversine_m(START, PARK))
        self.assertEqual(self.planner.path(PARK, START).points, [PARK, START])
        self.assertEqual(self.planner.calls, 3)
        self.assertEqual(self.requests, [(START, PARK), (PARK, START)])

    def test_choose_alternative_when_real_geometry_retraces_a_branch(self) -> None:
        self.geometry[START, PARK] = [START, OTHER, PARK]
        self.geometry[PARK, FINISH] = [PARK, OTHER, FINISH]
        route = self.planner.build(_problem(PARK, OTHER, finish=FINISH), 1)
        assert route is not None
        self.assertEqual(route.stops[0].place.location, OTHER)
        self.assertEqual(retraced_meters(self.planner.lines(route)), 0.0)
        self.assertEqual(self.planner.calls, 5)

    def test_closest_is_directional_and_handles_no_route(self) -> None:
        self.matrix = {(START, PARK): 850, (START, OTHER): 550, (PARK, START): 600, (OTHER, START): 900}
        index, path = self.planner.closest([(START, PARK), (START, OTHER)], 40)
        self.assertEqual((index, path.distance_m), (1, 550))
        self.no_route.add((PARK, START))
        index, path = self.planner.closest([(PARK, START), (OTHER, START)], 40)
        self.assertEqual((index, path.distance_m), (1, 900))
        self.assertEqual(self.requests, [(START, OTHER), (PARK, START), (OTHER, START)])

    def test_shortest_path_applies_caller_radius(self) -> None:
        self.route_snaps[PARK] = 60
        router = OsrmRouter("http://osrm")
        with patch.object(router, "planner", return_value=nullcontext(self.planner)):
            with self.assertRaises(NoPath):
                asyncio.run(shortest_path(router, [(START, PARK)], radius_m=40))
            i, path = asyncio.run(shortest_path(router, [(START, PARK)]))
        self.assertEqual((i, path.distance_m), (0, 500))
        self.assertEqual(self.requests, [(START, PARK)])

    def test_missing_or_invalid_geometry_is_not_replaced_by_a_chord(self) -> None:
        for points in ([], [START], [START, LatLon(lat=91.0, lon=37.5)]):
            with self.subTest(points=points), self.assertRaises(RoutingUnavailable):
                self.geometry[START, PARK] = points
                self.planner.path(START, PARK)

    def test_service_failure_is_distinct_from_no_path(self) -> None:
        def unavailable(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timeout", request=request)

        with httpx.Client(base_url="http://osrm", transport=httpx.MockTransport(unavailable)) as client:
            with self.assertRaises(RoutingUnavailable) as caught:
                OsrmPlanner(client).build(_problem(PARK), 1)
            self.assertNotIsInstance(caught.exception, NoPath)
