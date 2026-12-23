"""Снимок каталога района из OpenStreetMap (Overpass): теги OSM → место ядра и карточка S-19."""

import re
import typing as t

import httpx
from pydantic import BaseModel, StrictFloat, StrictInt, StrictStr

from walkie_api.integrations.catalog import Card
from walkie_api.integrations.kinds import KINDS, SYNONYMS, Kind
from walkie_core.base import LatLon, haversine_m
from walkie_core.catalog.hours import OpeningHours, WeeklyInterval
from walkie_core.catalog.interests import Interest
from walkie_core.catalog.model import Place

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
USER_AGENT = "walkie-catalog/0.1"

# Первое совпавшее правило определяет интерес: (ключ, значения или None = любое, интерес, под открытым небом).
RULES: tuple[tuple[str, frozenset[str] | None, Interest, bool], ...] = (
    ("amenity", frozenset({"bar", "pub"}), Interest.FOOD_MARKETS, False),
    ("tourism", frozenset({"museum"}), Interest.MUSEUMS_EXHIBITIONS, False),
    ("tourism", frozenset({"gallery"}), Interest.CONTEMPORARY_ART, False),
    ("amenity", frozenset({"arts_centre"}), Interest.CONTEMPORARY_ART, False),
    ("tourism", frozenset({"artwork"}), Interest.CONTEMPORARY_ART, True),
    ("tourism", frozenset({"viewpoint"}), Interest.VIEWPOINTS, True),
    ("leisure", frozenset({"park", "garden"}), Interest.PARKS_NATURE, True),
    ("natural", frozenset({"water"}), Interest.WATER, True),
    ("leisure", frozenset({"pitch", "fitness_station", "track"}), Interest.OUTDOOR_SPORTS, True),
    ("amenity", frozenset({"cafe", "ice_cream"}), Interest.COFFEE_DESSERTS, False),
    ("shop", frozenset({"pastry", "confectionery", "coffee", "tea"}), Interest.COFFEE_DESSERTS, False),
    ("amenity", frozenset({"restaurant", "marketplace", "food_court"}), Interest.FOOD_MARKETS, False),
    (
        "shop",
        frozenset({"books", "gift", "art", "craft", "antiques", "music", "second_hand"}),
        Interest.LOCAL_SHOPS,
        False,
    ),
    ("historic", None, Interest.ARCHITECTURE_HISTORY, True),
    ("amenity", frozenset({"place_of_worship"}), Interest.ARCHITECTURE_HISTORY, True),
    ("heritage", None, Interest.ARCHITECTURE_HISTORY, True),
    ("tourism", frozenset({"attraction"}), Interest.PHOTOGENIC_PLACES, True),
    ("place", frozenset({"square"}), Interest.PHOTOGENIC_PLACES, True),
)

# Сверх RULES: заметные здания (есть Wikidata) – архитектура; набережные (улица с "набережная" в названии) – вода.
EXTRA_SELECTORS = ('["building"]["wikidata"]', '["highway"]["name"~"набережная",i]')
EMBANKMENT = re.compile("набережная", re.IGNORECASE)
# Смотровые площадки и муралы в OSM обычно без названия – берем и такие, с названием по типу.
UNNAMED_SELECTORS = ('["tourism"="viewpoint"]', '["artwork_type"~"^(mural|graffiti)$"]')
UNNAMED_TITLES = {"viewpoint": "Смотровая площадка", "mural": "Мурал", "graffiti": "Граффити"}
# Сквер и двор с названием – тихое место, а не парк.
QUIET_GREEN = re.compile(r"сквер|двор", re.IGNORECASE)
# Шумные заведения, которые в OSM размечены как бар или кафе.
NOISY_NAME = re.compile(r"клуб|club|караоке|karaoke|кальян|hookah|lounge|стендап|stand ?up", re.IGNORECASE)
# Концертный зал по названию: в OSM он обычно размечен театром.
CONCERT_NAME = re.compile(r"филармони|концертн|consert|concert hall|зал чайковского|зарядье.*зал", re.IGNORECASE)
# Винный бар в OSM почти никогда не размечен кухней wine – узнаем по названию.
WINE = re.compile(r"\bwine|\bvino|\bвин(о|н|от)", re.IGNORECASE)
WALKABLE_HIGHWAYS = frozenset(
    {"primary", "secondary", "tertiary", "residential", "unclassified", "pedestrian", "footway", "living_street"}
)

# Мелкие объекты, которые не тянут на точку маршрута: мемориальные доски, памятные камни, границы.
EXCLUDED: frozenset[tuple[str, str]] = frozenset(
    {
        ("memorial", "plaque"),
        ("memorial", "stone"),
        ("memorial", "stele"),
        ("memorial", "relief"),
        ("historic", "suburb"),
        ("historic", "milestone"),
        ("historic", "boundary_stone"),
    }
)

# Кафе в OSM – и кофейня, и хинкальная: кафе с кухней вне этого списка считается едой, а не кофе.
COFFEE_CUISINES = frozenset(
    {
        "coffee_shop",
        "coffee",
        "cake",
        "dessert",
        "desserts",
        "ice_cream",
        "bakery",
        "pastry",
        "tea",
        "bubble_tea",
        "crepe",
        "pancake",
        "breakfast",
        "donut",
        "chocolate",
        "waffle",
        "frozen_yogurt",
        "cookies",
        "french",
    }
)
# Один объект в OSM бывает и точкой, и контуром: одноименные места ближе этого – дубль.
DUPLICATE_RADIUS_M = 250

# Доля оценки курации в рейтинге: notability остается для порядка внутри одной оценки.
CURATED_SHARE = 0.75

DAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
TIME_RANGE = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")


class Center(BaseModel):
    lat: StrictFloat
    lon: StrictFloat


class Element(BaseModel):
    type: StrictStr
    id: StrictInt
    lat: StrictFloat | None = None
    lon: StrictFloat | None = None
    center: Center | None = None
    tags: dict[StrictStr, StrictStr] = {}


class Snapshot(BaseModel):
    elements: list[Element]


def query(south: float, west: float, north: float, east: float) -> str:
    bbox = f"({south},{west},{north},{east})"
    selectors = sorted(
        {
            f'["{key}"]' if values is None else f'["{key}"~"^({"|".join(sorted(values))})$"]'
            for key, values, _, _ in RULES
        }
    )
    by_key: dict[str, list[str]] = {}
    for kind in KINDS:
        by_key.setdefault(kind.key, []).append(kind.tag)
    on_demand = [f'["{key}"~"^({"|".join(sorted(tags))})$"]' for key, tags in sorted(by_key.items())]
    named = "".join(f"nwr{selector}[name]{bbox};" for selector in [*selectors, *on_demand, *EXTRA_SELECTORS])
    body = named + "".join(f"nwr{selector}{bbox};" for selector in UNNAMED_SELECTORS)
    return f"[out:json][timeout:180];({body});out center tags;"


def fetch(south: float, west: float, north: float, east: float) -> str:
    response = httpx.post(
        OVERPASS_URL,
        data={"data": query(south, west, north, east)},
        headers={"User-Agent": USER_AGENT},
        timeout=240,
    )
    response.raise_for_status()
    return response.text


def places(snapshot: Snapshot, ratings: t.Mapping[str, float] | None = None) -> t.Iterator[tuple[Place, Card]]:
    """ratings – оценки курации (LLM, 0–5) по id места; с ними рейтинг – смесь курации и notability."""
    embankments: set[str] = set()
    seen: dict[str, list[LatLon]] = {}
    for element in snapshot.elements:
        # Набережная в OSM нарезана на отрезки с одним названием: точкой маршрута берется первый.
        if "highway" in element.tags:
            if element.tags.get("name") in embankments:
                continue
            embankments.add(element.tags.get("name", ""))
        point = element.center or (
            Center(lat=element.lat, lon=element.lon) if element.lat is not None and element.lon is not None else None
        )
        name = element.tags.get("name") or _title(element.tags)
        rule = _rule(element.tags)
        kind = _kind(element.tags) if rule is None else None
        rule = (kind.interest, kind.outdoor) if kind else rule
        if point is None or rule is None or name is None:
            continue
        interest, outdoor = rule
        tags = {**element.tags, "name": name}
        location = LatLon(lat=point.lat, lon=point.lon)
        same_name = seen.setdefault(tags["name"].casefold(), [])
        if any(haversine_m(location, other) < DUPLICATE_RADIUS_M for other in same_name):
            continue
        same_name.append(location)
        amenity = tags.get("amenity", "")
        place = Place(
            id=f"osm:{element.type}:{element.id}",
            name=tags["name"],
            interest=interest,
            categories=(
                *(
                    tags[key]
                    for key in ("amenity", "tourism", "leisure", "shop", "historic", "artwork_type")
                    if key in tags
                ),
                *(("concert_hall",) if _concert_hall(tags) else ()),
                *_synonyms(tags),
            ),
            location=location,
            hours=parse_hours(tags.get("opening_hours", "")) or _default_hours(kind),
            outdoor=outdoor,
            is_bar=amenity in {"bar", "pub"},
            rating=_rating(f"osm:{element.type}:{element.id}", element.tags, ratings or {}),
            is_noisy=_noisy(tags),
            cuisine=_cuisine(tags),
            on_demand=kind is not None,
        )
        address = " ".join(part for part in (tags.get("addr:street"), tags.get("addr:housenumber")) if part)
        yield (
            place,
            Card(address=address or None, hours_text=tags.get("opening_hours"), description=tags.get("description")),
        )


def parse_hours(text: str) -> OpeningHours | None:
    """Простые правила вида "Mo-Fr 09:00-21:00; Sa,Su 10:00-20:00" и "24/7". Остальное – часы неизвестны."""
    text = text.strip()
    if text == "24/7":
        return OpeningHours(intervals=(WeeklyInterval(start_min=0, end_min=7 * 1440),))
    intervals: list[WeeklyInterval] = []
    for rule in filter(None, (part.strip() for part in text.split(";"))):
        parts = rule.split(" ", 1)
        days, times = (parts[0], parts[1]) if len(parts) == 2 else ("Mo-Su", parts[0])
        day_indexes = _days(days)
        if day_indexes is None:
            return None
        for span in times.split(","):
            match = TIME_RANGE.match(span.strip())
            if match is None:
                return None
            start_h, start_m, end_h, end_m = (int(group) for group in match.groups())
            start, end = start_h * 60 + start_m, end_h * 60 + end_m
            if end <= start:
                end += 1440
            intervals.extend(
                WeeklyInterval(start_min=day * 1440 + start, end_min=day * 1440 + end) for day in day_indexes
            )
    return OpeningHours(intervals=tuple(intervals)) if intervals else None


def notability(tags: dict[str, str]) -> float:
    """Оценка 0–5 вместо рейтинга, которого в OSM нет: статья в Wikidata/Википедии и охранный статус поднимают,
    рядовые памятники-бюсты, безымянный арт и сетевые заведения опускают."""
    score = 3.0
    known = "wikidata" in tags
    score += 1.0 if known else 0.0
    score += 0.5 if "wikipedia" in tags else 0.0
    score += 0.5 if "heritage" in tags else 0.0
    # Памятник человеку – короткая остановка, даже известный: рядом с садом или усадьбой он проигрывает.
    if tags.get("historic") == "memorial" and tags.get("memorial") in {"statue", "bust", "sculpture"}:
        score -= 0.7 if known else 1.0
    if tags.get("tourism") == "artwork" and tags.get("artwork_type") not in {"mural", "graffiti"} and not known:
        score -= 0.5
    # Площадь в центре чаще транспортный узел, чем место для прогулки; знаковую выручает охранный статус.
    if tags.get("place") == "square" and "heritage" not in tags:
        score -= 1.0
    # Здание в каталоге только из-за статьи в Wikidata (министерство, офис) – не достопримечательность.
    if not _by_rules(tags) and "highway" not in tags and "heritage" not in tags:
        score -= 1.5
    # Без названия (смотровая, мурал) – непонятно, что там смотреть.
    if "name" not in tags:
        score -= 0.5
    if "brand" in tags:
        score -= 0.7
    if tags.get("amenity") in {"cafe", "restaurant", "bar", "pub"} and ("website" in tags or "contact:website" in tags):
        score += 0.3
    return max(0.0, min(5.0, score))


def _rule(tags: dict[str, str]) -> tuple[Interest, bool] | None:
    if any(pair in EXCLUDED for pair in tags.items()):
        return None
    if "highway" in tags:
        walkable = tags["highway"] in WALKABLE_HIGHWAYS
        return (Interest.WATER, True) if walkable and EMBANKMENT.search(tags.get("name", "")) else None
    if tags.get("leisure") in {"park", "garden"} and QUIET_GREEN.search(tags.get("name", "")):
        return Interest.QUIET_COURTYARDS, True
    for key, values, interest, outdoor in RULES:
        value = tags.get(key)
        if value is not None and (values is None or value in values):
            if interest is Interest.COFFEE_DESSERTS and value == "cafe" and not _coffee(tags):
                return Interest.FOOD_MARKETS, outdoor
            return interest, outdoor
    if "building" in tags and "wikidata" in tags:
        return Interest.ARCHITECTURE_HISTORY, True
    return None


def _rating(place_id: str, tags: dict[str, str], ratings: t.Mapping[str, float]) -> float:
    curated = ratings.get(place_id)
    own = notability(tags)
    return own if curated is None else CURATED_SHARE * curated + (1 - CURATED_SHARE) * own


def _title(tags: dict[str, str]) -> str | None:
    kind = tags.get("artwork_type") if tags.get("tourism") == "artwork" else tags.get("tourism")
    title = UNNAMED_TITLES.get(kind or "")
    detail = tags.get("artist_name") or tags.get("description") or tags.get("addr:street")
    return f"{title} – {detail}" if title and detail else title


def _noisy(tags: dict[str, str]) -> bool:
    """Бар и паб шумные, винный бар – нет; клуб, караоке, кальянная – шумные, как бы ни были размечены."""
    amenity = tags.get("amenity")
    named = _venue(tags) and bool(NOISY_NAME.search(tags["name"]))
    return amenity == "nightclub" or named or (amenity in {"bar", "pub"} and "wine" not in _cuisine(tags))


def _synonyms(tags: dict[str, str]) -> tuple[str, ...]:
    own = {tags[key] for key in ("amenity", "tourism", "leisure", "shop", "artwork_type") if key in tags}
    return tuple(sorted({tag for group in SYNONYMS if own & group for tag in group} - own))


def _concert_hall(tags: dict[str, str]) -> bool:
    """Концертный зал в OSM – театр с theatre:type=concert_hall, а чаще просто театр "Филармония"."""
    hall = tags.get("theatre:type") == "concert_hall" or bool(CONCERT_NAME.search(tags["name"]))
    return tags.get("amenity") != "concert_hall" and hall


def _venue(tags: dict[str, str]) -> bool:
    return tags.get("amenity") in {"bar", "pub", "restaurant", "cafe", "fast_food"}


def _by_rules(tags: dict[str, str]) -> bool:
    return (
        any(tags.get(key) is not None and (values is None or tags[key] in values) for key, values, _, _ in RULES)
        or _kind(tags) is not None
    )


def _kind(tags: dict[str, str]) -> Kind | None:
    return next((kind for kind in KINDS if tags.get(kind.key) == kind.tag), None)


def _default_hours(kind: Kind | None) -> OpeningHours | None:
    return parse_hours(kind.default_hours) if kind and kind.default_hours else None


def _coffee(tags: dict[str, str]) -> bool:
    cuisines = set(_cuisine(tags))
    return not cuisines or bool(cuisines & COFFEE_CUISINES)


def _cuisine(tags: dict[str, str]) -> tuple[str, ...]:
    cuisines = tuple(part.strip().lower() for part in tags.get("cuisine", "").split(";") if part.strip())
    venue = tags.get("amenity") in {"bar", "pub", "restaurant", "cafe"}
    return (*cuisines, "wine") if venue and "wine" not in cuisines and WINE.search(tags["name"]) else cuisines


def _days(text: str) -> list[int] | None:
    result: list[int] = []
    for chunk in text.split(","):
        bounds = chunk.split("-")
        if not all(bound in DAYS for bound in bounds) or len(bounds) > 2:
            return None
        first, last = DAYS.index(bounds[0]), DAYS.index(bounds[-1])
        result.extend(range(first, last + 1) if first <= last else [*range(first, 7), *range(0, last + 1)])
    return result
