import datetime as dt

from pydantic import Field, StrictBool, StrictFloat, StrictInt, StrictStr

from walkie_core.base import CoreModel, LatLon
from walkie_core.catalog.interests import Interest
from walkie_core.catalog.model import Place


class ScoredPlace(CoreModel):
    place: Place
    score: StrictFloat


class PlanningProblem(CoreModel):
    """Постановка для RouteBuilder: старт, финиш, бюджет T, кандидаты топ-K и ограничения валидатора."""

    start: LatLon
    finish: LatLon | None
    start_at: dt.datetime
    budget_s: StrictInt = Field(gt=0)
    candidates: tuple[ScoredPlace, ...]
    speed_mps: StrictFloat = Field(gt=0)
    distance_limit_m: StrictInt = Field(gt=0)
    max_leg_m: StrictInt | None
    require_venue: StrictBool
    max_venues: StrictInt = Field(gt=0)
    # Предел мест каждой категории в маршруте; категории без записи не ограничены.
    max_per_interest: dict[Interest, StrictInt]
    # Категории первого и последнего места (из фразы); None – свободно.
    first_interest: Interest | None = None
    last_interest: Interest | None = None
    # Категории желаний, которые построитель старается включить хотя бы по одному месту.
    required_interests: tuple[Interest, ...] = ()
    # Названные во фразе типы мест (теги OSM: pub, cinema): по одному месту каждого, если есть в кандидатах.
    required_categories: tuple[StrictStr, ...] = ()
    # Порядок из фразы ("роллы, потом паб, потом кино"): шаги – тег OSM, кухня или категория интереса.
    sequence: tuple[StrictStr, ...] = ()
    visit_s: dict[Interest, StrictInt]
    # Названный тип с долгим посещением (кино – сеанс), если он среди required_categories.
    named_visit_s: dict[StrictStr, StrictInt] = Field(default_factory=dict)
    visit_radius_m: StrictInt
    tolerance_min: StrictFloat
    tolerance_max: StrictFloat

    def named_visit(self, place: Place) -> int | None:
        named = [
            self.named_visit_s[c] for c in place.categories if c in self.required_categories and c in self.named_visit_s
        ]
        return max(named) if named else None

    def visit_of(self, place: Place) -> int:
        return self.named_visit(place) or self.visit_s[place.interest]

    @property
    def min_duration_s(self) -> float:
        return self.tolerance_min * self.budget_s

    @property
    def max_duration_s(self) -> float:
        return self.tolerance_max * self.budget_s


class Leg(CoreModel):
    distance_m: StrictInt = Field(ge=0)
    duration_s: StrictInt = Field(ge=0)


class PlannedStop(CoreModel):
    place: Place
    score: StrictFloat
    leg: Leg
    arrival_offset_s: StrictInt
    visit_s: StrictInt


class PlannedRoute(CoreModel):
    start: LatLon
    finish: LatLon | None
    stops: tuple[PlannedStop, ...]
    final_leg: Leg | None
    builder: StrictStr

    @property
    def legs(self) -> list[Leg]:
        legs = [stop.leg for stop in self.stops]
        return [*legs, self.final_leg] if self.final_leg else legs

    @property
    def distance_m(self) -> int:
        return sum(leg.distance_m for leg in self.legs)

    @property
    def walking_s(self) -> int:
        return sum(leg.duration_s for leg in self.legs)

    @property
    def duration_s(self) -> int:
        return self.walking_s + sum(stop.visit_s for stop in self.stops)

    @property
    def score(self) -> float:
        return sum(stop.score for stop in self.stops)
