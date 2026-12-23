import collections
import datetime as dt
import typing as t

from pydantic import StrictBool

from walkie_core.base import CoreModel, LatLon, haversine_m
from walkie_core.catalog.interests import VENUE_INTERESTS, Interest
from walkie_core.catalog.model import Place
from walkie_core.context.features import (
    CATEGORY_FACTOR,
    ENERGY_FACTOR,
    INDOOR_OUTDOOR_FACTOR,
    SCENARIO_FACTORS,
    WISH_FACTOR,
    ContextFeatures,
    FoodStop,
    Scenario,
    VenueKind,
)
from walkie_core.planning.problem import ScoredPlace
from walkie_core.questionnaire.preferences import Preferences

# Рейтинг 0–5 (в каталоге OSM – курация и оценка значимости места): множитель 0,45–1,0.
RATING_BASE = 0.45
RATING_STEP = 0.11
RATING_UNKNOWN = 0.82
OPEN_PROBE_STEP_S = 900
# K5 "Да, обязательно": столько лучших заведений всегда попадает в топ-K, иначе их вытесняют места с весом выше.
VENUE_RESERVE = 3
INTEREST_RESERVE = 3
# Названный тип ("боулинг, потом бургеры") – больше мест в резерве: три лучшие бургерные могут оказаться далеко от
# единственного боулинга.
NAMED_RESERVE = 8
NEIGHBOUR_RESERVE = 2
# Свидание и отдых: шумное заведение (клуб, караоке) – вдвое ниже.
QUIET_SCENARIOS = frozenset({Scenario.DATE, Scenario.UNWIND})
NOISY_FACTOR = 0.5


# Кухни, которые в OSM записывают по-разному: суши – и sushi, и japanese.
CUISINE_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"japanese", "sushi", "ramen", "asian"}),
    frozenset({"italian", "pizza", "pasta"}),
    frozenset({"georgian", "caucasian"}),
    frozenset({"wine", "wine_bar"}),
    frozenset({"burger", "american"}),
    frozenset({"coffee_shop", "coffee"}),
)


def cuisine_matches(wanted: str, cuisines: t.Iterable[str]) -> bool:
    group = next((g for g in CUISINE_GROUPS if wanted in g), frozenset({wanted}))
    return any(cuisine in group for cuisine in cuisines)


def step_index(sequence: t.Sequence[str], place: Place) -> int | None:
    """Номер шага порядка из фразы, которому соответствует место: сначала по тегу OSM или кухне, затем по
    категории ("поесть, потом паб": паб – второй шаг, хотя он тоже еда)."""
    exact = [i for i, step in enumerate(sequence) if step in place.categories or cuisine_matches(step, place.cuisine)]
    broad = [i for i, step in enumerate(sequence) if step == place.interest.value]
    found = exact or broad
    return found[0] if found else None


class Adjustments(CoreModel):
    """Ограничения запроса поверх анкеты: "Другой вариант" и корректировка (UC-14, UC-15)."""

    excluded_place_ids: frozenset[str] = frozenset()
    excluded_interests: frozenset[Interest] = frozenset()
    boosted_interests: frozenset[Interest] = frozenset()
    shorter_legs: StrictBool = False


def interest_weights(prefs: Preferences, features: ContextFeatures, adjustments: Adjustments) -> dict[Interest, float]:
    weights = dict(prefs.weights)
    if features.scenario is not None:
        for interest, factor in SCENARIO_FACTORS[features.scenario].items():
            weights[interest] *= factor
    for interest in (*features.wishes, *adjustments.boosted_interests):
        weights[interest] *= WISH_FACTOR
    return weights


def effective_speed_mps(prefs: Preferences, features: ContextFeatures) -> float:
    return prefs.speed_kmh * ENERGY_FACTOR[features.energy] / 3.6


def effective_distance_limit_m(prefs: Preferences, features: ContextFeatures) -> int:
    return round(prefs.distance_limit_m * ENERGY_FACTOR[features.energy])


def select_candidates(
    catalog: t.Iterable[Place],
    weights: t.Mapping[Interest, float],
    prefs: Preferences,
    features: ContextFeatures,
    adjustments: Adjustments,
    zone: "Zone",
    start_at: dt.datetime,
    budget_s: int,
    top: int,
    per_interest: int,
) -> list[ScoredPlace]:
    """Отбор: зона, часы работы на интервале, жесткие фильтры P13 и K5, ограничения; затем топ-K по скорингу,
    не больше per_interest мест одной категории – иначе топ-K целиком из одной категории и маршрут без разнообразия."""
    scored = [
        ScoredPlace(place=place, score=_score(place, weights, features))
        for place in catalog
        if zone.contains(place.location)
        and _allowed(place, prefs, features, adjustments)
        and _open_sometime(place, start_at, budget_s)
    ]
    scored.sort(key=lambda candidate: (-candidate.score, candidate.place.id))
    taken: collections.Counter[Interest] = collections.Counter()
    capped = []
    for candidate in scored:
        if taken[candidate.place.interest] < per_interest:
            taken[candidate.place.interest] += 1
            capped.append(candidate)
    everything, scored = scored, capped
    # Резерв: лучшие заведения при K5 "Да" и лучшие места категорий из фразы (якоря, желания) всегда в топ-K.
    reserved = (
        [candidate for candidate in scored if candidate.place.is_venue][:VENUE_RESERVE]
        if (features.food_stop is FoodStop.YES)
        else []
    )
    for interest in {features.first, features.last, features.several, *features.wishes} - {None}:
        reserved += [candidate for candidate in scored if candidate.place.interest is interest][:INTEREST_RESERVE]
    # Названные типы мест – из полного списка: предел категории их бы отсек ("роллы и паб": десять мест еды – суши).
    for category in features.categories:
        reserved += [candidate for candidate in everything if category in candidate.place.categories][:NAMED_RESERVE]
    reserved += _named_neighbours(everything, features.categories)
    reserved = list({candidate.place.id: candidate for candidate in reserved}.values())
    reserved_ids = {candidate.place.id for candidate in reserved}
    rest = [candidate for candidate in scored if candidate.place.id not in reserved_ids][: max(top - len(reserved), 0)]
    return sorted([*rest, *reserved], key=lambda candidate: (-candidate.score, candidate.place.id))


class Zone(CoreModel):
    """Круг от старта или эллипс по старту и финишу; radius_m – полуось сверх прямой старт–финиш."""

    start: LatLon
    finish: LatLon | None
    radius_m: float

    def contains(self, point: LatLon) -> bool:
        if self.finish is None:
            return haversine_m(self.start, point) <= self.radius_m
        direct = haversine_m(self.start, self.finish)
        around = haversine_m(self.start, point) + haversine_m(point, self.finish)
        return around <= direct + 2 * self.radius_m


def _score(place: Place, weights: t.Mapping[Interest, float], features: ContextFeatures) -> float:
    rating = RATING_UNKNOWN if place.rating is None else RATING_BASE + RATING_STEP * place.rating
    score = weights[place.interest] * rating
    if features.cuisine is not None and cuisine_matches(features.cuisine, place.cuisine):
        score *= WISH_FACTOR
    if features.venue_kind is not None and (
        features.venue_kind.value in place.categories
        or (
            features.venue_kind is VenueKind.BAR
            and ("pub" in place.categories or cuisine_matches("wine", place.cuisine))
        )
    ):
        score *= WISH_FACTOR
    named = not set(features.categories).isdisjoint(place.categories)
    if named:
        score *= CATEGORY_FACTOR
    if features.indoor and place.outdoor:
        score *= INDOOR_OUTDOOR_FACTOR
    # Шумное место, которое назвали во фразе ("закончить в пабе"), не штрафуется.
    if place.is_noisy and features.scenario in QUIET_SCENARIOS and not named:
        score *= NOISY_FACTOR
    return score


def _named_neighbours(everything: list[ScoredPlace], categories: t.Sequence[str]) -> list[ScoredPlace]:
    """Ближайшие места других названных типов к каждому из лучших мест названного типа: единственный боулинг и
    бургерная в 100 м от него, даже если у сетевой бургерной оценка ниже."""
    by_category = {c: [s for s in everything if c in s.place.categories] for c in categories}
    found: list[ScoredPlace] = []
    for category, own in by_category.items():
        for anchor in own[:NAMED_RESERVE]:
            for other, places in by_category.items():
                if other != category:
                    found += sorted(places, key=lambda s: haversine_m(anchor.place.location, s.place.location))[
                        :NEIGHBOUR_RESERVE
                    ]
    return found


def _allowed(place: Place, prefs: Preferences, features: ContextFeatures, adjustments: Adjustments) -> bool:
    if not place.has_known_hours or place.id in adjustments.excluded_place_ids:
        return False
    if place.interest in adjustments.excluded_interests:
        return False
    if features.food_stop is FoodStop.NO and place.interest in VENUE_INTERESTS:
        return False
    named = not set(features.categories).isdisjoint(place.categories)
    # Кино, баня, шаурма – только по запросу (тип или кухня во фразе), иначе подмешиваются к любой прогулке.
    wanted_cuisine = features.cuisine is not None and cuisine_matches(features.cuisine, place.cuisine)
    if place.on_demand and not (named or wanted_cuisine):
        return False
    # Тип места, названный во фразе на эту прогулку ("зайти в паб"), важнее общего "избегать" из профиля.
    if named:
        return True
    return not ((prefs.avoid_bars and place.is_bar) or (prefs.avoid_noisy and place.is_noisy))


def _open_sometime(place: Place, start_at: dt.datetime, budget_s: int) -> bool:
    visit = dt.timedelta(seconds=OPEN_PROBE_STEP_S)
    probes = range(0, max(budget_s - OPEN_PROBE_STEP_S, 0) + 1, OPEN_PROBE_STEP_S)
    return any(
        place.is_open(start_at + dt.timedelta(seconds=s), start_at + dt.timedelta(seconds=s) + visit) for s in probes
    )
