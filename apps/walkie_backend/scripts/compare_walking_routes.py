"""Парное сравнение на синтетических запросах с одним снимком каталога и графа.

Из каталога бэкенда: python scripts/compare_walking_routes.py places.ndjson http://osrm:5000
Входная строка — JSON объекта Place из поля places.core. База и записи прогулок не нужны.
"""

import argparse
import datetime as dt
import itertools
from pathlib import Path
from statistics import fmean
from time import perf_counter
from typing import NamedTuple

from walkie_api.integrations.router import OsrmRouter, RoutingUnavailable
from walkie_api.settings import get_protocol
from walkie_core.base import LatLon
from walkie_core.catalog.model import Place
from walkie_core.context.features import ContextFeatures, Scenario
from walkie_core.planning.builder import GreedyRouteBuilder
from walkie_core.planning.pipeline import PlanRequest, PlanSuccess, plan_route
from walkie_core.planning.retracing import retraced_meters
from walkie_core.planning.travel import StraightLineEstimator
from walkie_core.planning.validator import validate
from walkie_core.questionnaire.preferences import build_preferences

POLYANKA = LatLon(lat=55.736582, lon=37.620898)
TEATR = LatLon(lat=55.758676, lon=37.6176484)
CHISTYE = LatLon(lat=55.7620145, lon=37.637414)
SAD = LatLon(lat=55.7516318, lon=37.6137972)
ARBAT = LatLon(lat=55.7529318, lon=37.5889565)
TEMPLE = LatLon(lat=55.7445247, lon=37.6052823)
PARK = LatLon(lat=55.730059, lon=37.6021943)
CASES = (
    ("Полянка", POLYANKA, None, 3, 90, ContextFeatures(categories=("place_of_worship", "park", "cafe"))),
    ("Театральная", TEATR, None, 3, 60, ContextFeatures(scenario=Scenario.SHOW_GUEST)),
    ("Чистые пруды", CHISTYE, TEATR, 5, 120, ContextFeatures(scenario=Scenario.DISCOVER)),
    ("Александровский сад", SAD, None, 8, 180, ContextFeatures()),
    ("Арбат", ARBAT, TEMPLE, 3, 90, ContextFeatures(scenario=Scenario.DATE)),
    ("Храм", TEMPLE, POLYANKA, 5, 120, ContextFeatures(scenario=Scenario.UNWIND)),
    ("Парк Горького", PARK, None, 5, 90, ContextFeatures(scenario=Scenario.ACTIVE)),
    ("Полянка до сада", POLYANKA, SAD, 8, 180, ContextFeatures(scenario=Scenario.SHOW_GUEST)),
)


class Metrics(NamedTuple):
    stops: int
    predicted_m: int
    network_m: float
    absolute_error_m: float
    retraced_m: float
    walking_min: float
    total_min: float
    generation_ms: float
    calls: int


def measure(request: PlanRequest, places: list[Place], router: OsrmRouter, network: bool) -> Metrics | None:
    protocol = get_protocol()
    start = perf_counter()
    with router.planner() as builder:
        planner = builder if network else GreedyRouteBuilder(StraightLineEstimator(protocol.tortuosity))
        result = plan_route(request, places, protocol, planner)
        if not isinstance(result, PlanSuccess):
            return None
        route = result.route
        points = [request.start, *(stop.place.location for stop in route.stops)]
        if request.finish is not None:
            points.append(request.finish)
        # Обеим версиям нужна линия для карты. Время включает её построение, без БД и HTTP клиента iOS.
        paths = [builder.path(a, b) for a, b in itertools.pairwise(points)]
        ms = 1000 * (perf_counter() - start)
        errors = validate(route, result.problem, result.n_actual)
        if errors:
            raise ValueError(f"Недопустимый маршрут {errors}")
        if network:
            for leg, path in zip(route.legs, paths, strict=True):
                if leg.distance_m != round(path.distance_m):
                    raise ValueError(f"Расхождение на переходе {leg.distance_m} м против {path.distance_m} м")
                if leg.duration_s != round(path.distance_m / result.problem.speed_mps):
                    raise ValueError("Время перехода расходится с длиной и темпом")
        actual = sum(p.distance_m for p in paths)
        return Metrics(
            len(route.stops), route.distance_m, actual, abs(route.distance_m - actual),
            retraced_meters([p.points for p in paths]), route.walking_s / 60, route.duration_s / 60, ms, builder.calls,
        )


def reference(router: OsrmRouter) -> None:
    # Приблизительный старт по скриншоту, три центра POI из каталога, без дополнительного финиша.
    points = (
        POLYANKA, LatLon(lat=55.7375435, lon=37.6193479),
        LatLon(lat=55.7345634, lon=37.6199271), LatLon(lat=55.7328403, lon=37.6185768),
    )
    estimate = StraightLineEstimator(get_protocol().tortuosity)
    with router.planner() as builder:
        paths = [builder.path(a, b) for a, b in itertools.pairwise(points)]
        old = [round(estimate.meters(a, b)) for a, b in itertools.pairwise(points)]
        print("Отдельная проверка Полянки со скриншота, вне средних. Старая оценка по переходам, м", old)
        print("Пешеходный граф, м", [p.distance_m for p in paths],
              "Обратно, м", round(retraced_meters([p.points for p in paths]), 1))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("osrm")
    args = parser.parse_args()
    with args.catalog.open(encoding="utf-8") as file:
        places = [Place.model_validate_json(line) for line in file if line.strip()]
    router = OsrmRouter(args.osrm)
    protocol = get_protocol()
    prefs = build_preferences({}, protocol.default_speed_kmh, protocol.default_distance_limit_m)
    start_at = dt.datetime.fromisoformat("2026-12-19T12:00:00+03:00")
    print("Каталог", len(places), "мест. Протокол", protocol.version, "Старт", start_at.isoformat())
    print("Сценарий\tk\tВерсия\t" + "\t".join(Metrics._fields))
    pairs: list[tuple[Metrics, Metrics]] = []
    for name, start, finish, k, minutes, features in CASES:
        request = PlanRequest(
            start=start, finish=finish, k=k, budget_s=minutes * 60, start_at=start_at,
            preferences=prefs, features=features,
        )
        pair = []
        for network, label in ((False, "до"), (True, "после")):
            try:
                row = measure(request, places, router, network)
            except RoutingUnavailable:
                print(name, k, label, "OSRM недоступен", sep="\t")
                continue
            if row is None:
                print(name, k, label, "нет плана", sep="\t")
                continue
            print(name, k, label, *(round(x, 1) for x in row), sep="\t", flush=True)
            pair.append(row)
        if len(pair) == 2:
            pairs.append((pair[0], pair[1]))
    print("Полных пар", len(pairs), "из", len(CASES))
    if pairs:
        for label, rows in zip(("до", "после"), zip(*pairs, strict=True), strict=True):
            means = [round(fmean(values), 2) for values in zip(*rows, strict=True)]
            print("Среднее", "-", label, *means, sep="\t")
    reference(router)
    if len(pairs) != len(CASES):
        raise SystemExit("Часть сценариев не построена. В средние вошли только полные пары.")


if __name__ == "__main__":
    main()
