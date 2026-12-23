"""Совместный маршрут (UC-31): общие предпочтения группы, до N различающихся вариантов, точка отделения."""

import collections
import datetime as dt
import typing as t

from walkie_core.base import CoreModel, LatLon, haversine_m
from walkie_core.catalog.interests import Interest
from walkie_core.catalog.model import Place
from walkie_core.context.features import ContextFeatures, Energy, FoodStop
from walkie_core.experiment.protocol import Protocol
from walkie_core.planning.builder import RouteBuilder
from walkie_core.planning.pipeline import PlanRequest, PlanSuccess, plan_route
from walkie_core.planning.scoring import Adjustments
from walkie_core.questionnaire.preferences import Preferences

ENERGY_ORDER = (Energy.LOW, Energy.NORMAL, Energy.HIGH)
# Доля общего вектора в смеси с вектором одного участника: варианты "с уклоном" в чьи-то интересы.
BLEND_SHARED = 0.5


class Member(CoreModel):
    preferences: Preferences
    features: ContextFeatures


def merge(members: t.Sequence[Member]) -> Member:
    """Общий участник: средние нормированные веса, самый медленный темп и короткий предел, запреты любого.

    Энергия – самая низкая; заведение обязательно, если обязательно кому-то, и исключено, если исключено всем;
    пожелания – объединение; сценарий – самый частый.
    """
    weights = _mean([_normalized(member.preferences.weights) for member in members])
    prefs = [member.preferences for member in members]
    features = [member.features for member in members]
    food = {feature.food_stop for feature in features}
    scenarios = collections.Counter(feature.scenario for feature in features if feature.scenario is not None)
    return Member(
        preferences=Preferences(
            weights=weights,
            speed_kmh=min(pref.speed_kmh for pref in prefs),
            distance_limit_m=min(pref.distance_limit_m for pref in prefs),
            avoid_bars=any(pref.avoid_bars for pref in prefs),
            avoid_noisy=any(pref.avoid_noisy for pref in prefs),
            avoid_long_legs=any(pref.avoid_long_legs for pref in prefs),
        ),
        features=ContextFeatures(
            scenario=scenarios.most_common(1)[0][0] if scenarios else None,
            energy=min((feature.energy for feature in features), key=ENERGY_ORDER.index),
            wishes=tuple(dict.fromkeys(wish for feature in features for wish in feature.wishes)),
            food_stop=FoodStop.YES
            if FoodStop.YES in food
            else FoodStop.NO
            if food == {FoodStop.NO}
            else FoodStop.IF_ON_THE_WAY,
        ),
    )


def plan_variants(
    members: t.Sequence[Member],
    start: LatLon,
    start_at: dt.datetime,
    budget_s: int,
    catalog: t.Sequence[Place],
    protocol: Protocol,
    builder: RouteBuilder,
    count: int,
    places: int,
) -> list[PlanSuccess]:
    """До count вариантов с разным составом мест, лучшие по минимальной удовлетворенности участника.

    Кандидаты: общий вектор и смеси общего с вектором каждого участника; после каждого найденного варианта
    его самое ценное место исключается из следующих попыток, чтобы составы различались.
    """
    shared = merge(members)
    tilts = [shared.preferences.weights] + [
        _blend(shared.preferences.weights, _normalized(member.preferences.weights)) for member in members
    ]
    found: dict[frozenset[str], PlanSuccess] = {}
    excluded: set[str] = set()
    for _ in range(count):
        for weights in tilts:
            request = PlanRequest(
                start=start,
                finish=None,
                start_at=start_at,
                budget_s=budget_s,
                k=places,
                preferences=shared.preferences.model_copy(update={"weights": weights}),
                features=shared.features,
                adjustments=Adjustments(excluded_place_ids=frozenset(excluded)),
            )
            result = plan_route(request, catalog, protocol, builder)
            if not isinstance(result, PlanSuccess):
                continue
            ids = frozenset(stop.place.id for stop in result.route.stops)
            if ids not in found:
                found[ids] = result
                excluded.add(max(result.route.stops, key=lambda stop: stop.score).place.id)
            if len(found) >= count * 2:
                break
    ranked = sorted(found.values(), key=lambda result: -min_satisfaction(result, members))
    return ranked[:count]


def min_satisfaction(result: PlanSuccess, members: t.Sequence[Member]) -> float:
    """Удовлетворенность участника – средний нормированный вес категорий мест маршрута."""
    interests = [stop.place.interest for stop in result.route.stops]
    return min(
        sum(_normalized(member.preferences.weights)[interest] for interest in interests) / len(interests)
        for member in members
    )


def split_point(stops: t.Sequence[LatLon], finish: LatLon) -> int:
    """Номер места, после которого участник со своим финишем отделяется: ближайшее к его финишу."""
    return min(range(len(stops)), key=lambda index: haversine_m(stops[index], finish)) + 1


def _normalized(weights: t.Mapping[Interest, float]) -> dict[Interest, float]:
    top = max(weights.values()) or 1.0
    return {interest: weight / top for interest, weight in weights.items()}


def _mean(vectors: t.Sequence[t.Mapping[Interest, float]]) -> dict[Interest, float]:
    return {interest: sum(vector[interest] for vector in vectors) / len(vectors) for interest in Interest}


def _blend(shared: t.Mapping[Interest, float], own: t.Mapping[Interest, float]) -> dict[Interest, float]:
    return {interest: BLEND_SHARED * shared[interest] + (1 - BLEND_SHARED) * own[interest] for interest in Interest}
