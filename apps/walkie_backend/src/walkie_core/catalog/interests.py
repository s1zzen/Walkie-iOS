import enum


class Interest(enum.StrEnum):
    """12 категорий интересов P2. Каждое место каталога относится ровно к одной."""

    ARCHITECTURE_HISTORY = "architecture_history"
    MUSEUMS_EXHIBITIONS = "museums_exhibitions"
    CONTEMPORARY_ART = "contemporary_art"
    PARKS_NATURE = "parks_nature"
    WATER = "water"
    VIEWPOINTS = "viewpoints"
    COFFEE_DESSERTS = "coffee_desserts"
    FOOD_MARKETS = "food_markets"
    LOCAL_SHOPS = "local_shops"
    QUIET_COURTYARDS = "quiet_courtyards"
    PHOTOGENIC_PLACES = "photogenic_places"
    OUTDOOR_SPORTS = "outdoor_sports"


VENUE_INTERESTS: frozenset[Interest] = frozenset({Interest.COFFEE_DESSERTS, Interest.FOOD_MARKETS})

# Короткие названия для заголовка маршрута и фраз сводки.
SHORT_TITLES: dict[Interest, str] = {
    Interest.ARCHITECTURE_HISTORY: "архитектура",
    Interest.MUSEUMS_EXHIBITIONS: "музеи",
    Interest.CONTEMPORARY_ART: "стрит-арт",
    Interest.PARKS_NATURE: "парки",
    Interest.WATER: "набережные",
    Interest.VIEWPOINTS: "виды",
    Interest.COFFEE_DESSERTS: "кофе",
    Interest.FOOD_MARKETS: "еда",
    Interest.LOCAL_SHOPS: "локальные магазины",
    Interest.QUIET_COURTYARDS: "тихие дворы",
    Interest.PHOTOGENIC_PLACES: "фотогеничные места",
    Interest.OUTDOOR_SPORTS: "спорт",
}
