import enum

from pydantic import StrictBool, StrictStr

from walkie_core.base import CoreModel
from walkie_core.catalog.interests import Interest


class VenueKind(enum.StrEnum):
    """Тип заведения в словаре OSM amenity."""

    CAFE = "cafe"
    RESTAURANT = "restaurant"
    BAR = "bar"


class Scenario(enum.StrEnum):
    UNWIND = "unwind"
    DISCOVER = "discover"
    DATE = "date"
    SHOW_GUEST = "show_guest"
    ACTIVE = "active"


class Energy(enum.StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class FoodStop(enum.StrEnum):
    YES = "yes"
    IF_ON_THE_WAY = "if_on_the_way"
    NO = "no"


class FeatureSource(enum.StrEnum):
    ANSWER = "answer"
    PHRASE = "phrase"
    AUTO = "auto"


class ContextFeatures(CoreModel):
    """Признаки K2–K5, подаются в отбор одинаково в любой ветке. None – признака нет."""

    scenario: Scenario | None = None
    energy: Energy = Energy.NORMAL
    wishes: tuple[Interest, ...] = ()
    food_stop: FoodStop = FoodStop.IF_ON_THE_WAY
    # Только из фразы C2: кухня (словарь OSM) и тип заведения поднимают вес подходящих заведений;
    # first и last – категория, с которой начать и которой закончить ("кофе, потом ...", "в конце ужин").
    cuisine: StrictStr | None = None
    venue_kind: VenueKind | None = None
    first: Interest | None = None
    last: Interest | None = None
    # Категория, мест которой нужно несколько ("тур по кондитерским", "по книжным") – предел категории выше.
    several: Interest | None = None
    # Названные типы мест – значения тегов OSM ("паб" – pub, "храмы" – place_of_worship, "винил" – music).
    categories: tuple[StrictStr, ...] = ()
    # Порядок названного ("роллы, потом паб, потом кино"): теги OSM, кухни или категории интересов.
    sequence: tuple[StrictStr, ...] = ()
    # "Без долгих переходов" и "хочу в тепло".
    short_legs: StrictBool = False
    indoor: StrictBool = False


class FeatureSources(CoreModel):
    """Источник каждого признака – в `routes.context_features` и телеметрию."""

    scenario: FeatureSource
    energy: FeatureSource
    wishes: FeatureSource
    food_stop: FeatureSource


ENERGY_FACTOR: dict[Energy, float] = {Energy.LOW: 0.7, Energy.NORMAL: 1.0, Energy.HIGH: 1.3}
WISH_FACTOR = 2.0
CATEGORY_FACTOR = 3.0
INDOOR_OUTDOOR_FACTOR = 0.4

# Поправки сценария K2 к весам категорий (черновик до заморозки протокола).
SCENARIO_FACTORS: dict[Scenario, dict[Interest, float]] = {
    Scenario.UNWIND: {
        Interest.PARKS_NATURE: 1.3,
        Interest.WATER: 1.3,
        Interest.QUIET_COURTYARDS: 1.3,
        Interest.FOOD_MARKETS: 0.8,
    },
    Scenario.DISCOVER: {
        Interest.CONTEMPORARY_ART: 1.2,
        Interest.LOCAL_SHOPS: 1.2,
        Interest.MUSEUMS_EXHIBITIONS: 1.2,
    },
    Scenario.DATE: {
        Interest.VIEWPOINTS: 1.3,
        Interest.COFFEE_DESSERTS: 1.3,
        Interest.PHOTOGENIC_PLACES: 1.2,
        Interest.WATER: 1.2,
    },
    Scenario.SHOW_GUEST: {
        Interest.ARCHITECTURE_HISTORY: 1.4,
        Interest.VIEWPOINTS: 1.3,
        Interest.MUSEUMS_EXHIBITIONS: 1.2,
    },
    Scenario.ACTIVE: {
        Interest.OUTDOOR_SPORTS: 1.5,
        Interest.PARKS_NATURE: 1.2,
        Interest.COFFEE_DESSERTS: 0.8,
        Interest.MUSEUMS_EXHIBITIONS: 0.6,
    },
}
