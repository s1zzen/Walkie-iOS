"""Типы мест "по запросу": кино, театр, баня, боулинг... В маршрут попадают, только если названы во фразе."""

import typing as t

from walkie_core.catalog.interests import Interest


class Kind(t.NamedTuple):
    key: str
    tag: str
    interest: Interest
    # Как тип называют во фразе – для промпта разбора.
    words: str
    outdoor: bool = False
    # Часы, если в OSM их нет: кинотеатр без часов почти наверняка открыт днем и вечером.
    default_hours: str | None = "Mo-Su 10:00-23:00"


KINDS: tuple[Kind, ...] = (
    Kind(
        "amenity", "cinema", Interest.MUSEUMS_EXHIBITIONS, "кино, кинотеатр, фильм", default_hours="Mo-Su 10:00-02:00"
    ),
    Kind("amenity", "theatre", Interest.MUSEUMS_EXHIBITIONS, "театр, спектакль"),
    Kind("amenity", "concert_hall", Interest.MUSEUMS_EXHIBITIONS, "концерт, филармония, концертный зал"),
    Kind("amenity", "planetarium", Interest.MUSEUMS_EXHIBITIONS, "планетарий"),
    Kind("tourism", "aquarium", Interest.MUSEUMS_EXHIBITIONS, "океанариум, аквариум"),
    Kind("amenity", "library", Interest.MUSEUMS_EXHIBITIONS, "библиотека", default_hours="Mo-Su 10:00-21:00"),
    Kind("tourism", "zoo", Interest.PARKS_NATURE, "зоопарк", outdoor=True),
    Kind("tourism", "theme_park", Interest.OUTDOOR_SPORTS, "парк аттракционов, аттракционы", outdoor=True),
    Kind("leisure", "bowling_alley", Interest.OUTDOOR_SPORTS, "боулинг", default_hours="Mo-Su 12:00-02:00"),
    Kind("leisure", "escape_game", Interest.OUTDOOR_SPORTS, "квест, квест-комната, эскейп-рум"),
    Kind("leisure", "amusement_arcade", Interest.OUTDOOR_SPORTS, "игровые автоматы, аркады, vr"),
    Kind("leisure", "sauna", Interest.OUTDOOR_SPORTS, "сауна, баня, хаммам"),
    Kind("amenity", "public_bath", Interest.OUTDOOR_SPORTS, "баня, бани, общественная баня"),
    Kind("leisure", "ice_rink", Interest.OUTDOOR_SPORTS, "каток, покататься на коньках"),
    Kind("leisure", "swimming_pool", Interest.OUTDOOR_SPORTS, "бассейн, поплавать", default_hours=None),
    Kind("leisure", "water_park", Interest.OUTDOOR_SPORTS, "аквапарк"),
    Kind("amenity", "nightclub", Interest.FOOD_MARKETS, "клуб, ночной клуб, потанцевать", default_hours=None),
    Kind("amenity", "karaoke_box", Interest.FOOD_MARKETS, "караоке, попеть"),
    Kind("amenity", "hookah_lounge", Interest.FOOD_MARKETS, "кальян, кальянная", default_hours="Mo-Su 12:00-02:00"),
    Kind(
        "amenity",
        "fast_food",
        Interest.FOOD_MARKETS,
        "фастфуд, шаурма, бургерная, стритфуд, перекусить на бегу",
        default_hours=None,
    ),
    Kind(
        "amenity", "biergarten", Interest.FOOD_MARKETS, "пивной сад, пивная веранда", outdoor=True, default_hours=None
    ),
    Kind("shop", "bakery", Interest.COFFEE_DESSERTS, "пекарня, булочная, выпечка", default_hours=None),
    Kind("shop", "chocolate", Interest.COFFEE_DESSERTS, "шоколад, шоколадная лавка", default_hours=None),
    Kind("shop", "wine", Interest.LOCAL_SHOPS, "винотека, винный магазин", default_hours=None),
    Kind("shop", "cheese", Interest.LOCAL_SHOPS, "сыр, сырная лавка", default_hours=None),
    Kind("shop", "deli", Interest.LOCAL_SHOPS, "деликатесы, фермерская лавка", default_hours=None),
    Kind("shop", "farm", Interest.LOCAL_SHOPS, "фермерские продукты", default_hours=None),
    Kind("shop", "florist", Interest.LOCAL_SHOPS, "цветы, цветочный", default_hours=None),
    Kind("shop", "games", Interest.LOCAL_SHOPS, "настольные игры, настолки", default_hours=None),
    Kind("shop", "anime", Interest.LOCAL_SHOPS, "аниме, манга, комиксы", default_hours=None),
    Kind("shop", "perfumery", Interest.LOCAL_SHOPS, "парфюмерия, духи", default_hours=None),
    Kind("shop", "clothes", Interest.LOCAL_SHOPS, "одежда, шопинг, магазины одежды", default_hours=None),
    Kind("shop", "shoes", Interest.LOCAL_SHOPS, "обувь", default_hours=None),
    Kind("shop", "jewelry", Interest.LOCAL_SHOPS, "украшения, ювелирный", default_hours=None),
    Kind("shop", "mall", Interest.LOCAL_SHOPS, "торговый центр, тц", default_hours="Mo-Su 10:00-22:00"),
    Kind("shop", "department_store", Interest.LOCAL_SHOPS, "универмаг, цум, гум", default_hours="Mo-Su 10:00-22:00"),
    Kind("amenity", "fountain", Interest.PHOTOGENIC_PLACES, "фонтан, фонтаны", outdoor=True, default_hours=None),
    Kind("leisure", "playground", Interest.OUTDOOR_SPORTS, "детская площадка", outdoor=True, default_hours=None),
    Kind(
        "leisure",
        "dog_park",
        Interest.OUTDOOR_SPORTS,
        "собачья площадка, выгул собак, погулять с собакой",
        outdoor=True,
        default_hours=None,
    ),
)

# Типы, которые уже есть в каталоге по общим правилам: слова для промпта.
COMMON_WORDS: tuple[tuple[str, str], ...] = (
    ("pub", "паб, пивной бар"),
    ("bar", "бар, коктейли"),
    ("restaurant", "ресторан, ужин"),
    ("cafe", "кафе, кофейня"),
    ("ice_cream", "мороженое"),
    ("confectionery", "конфеты, кондитерская"),
    ("pastry", "пирожные, кондитерская"),
    ("tea", "чай, чайная"),
    ("marketplace", "рынок"),
    ("food_court", "фудкорт, гастромаркет"),
    ("museum", "музей"),
    ("gallery", "галерея, выставка"),
    ("arts_centre", "арт-центр, арт-пространство"),
    ("viewpoint", "смотровая, вид на город"),
    ("park", "парк"),
    ("garden", "сад"),
    ("place_of_worship", "храм, церковь, собор, мечеть, синагога"),
    ("monastery", "монастырь"),
    ("memorial", "памятник"),
    ("manor", "усадьба"),
    ("mural", "мурал, стрит-арт"),
    ("graffiti", "граффити"),
    ("books", "книжный"),
    ("music", "винил, пластинки, музыкальный"),
    ("antiques", "антиквариат, блошиный рынок"),
    ("second_hand", "секонд-хенд, винтаж"),
    ("gift", "сувениры, подарки"),
    ("art", "картины, арт-лавка"),
    ("craft", "ремесла, хендмейд"),
    ("pitch", "спортплощадка, поиграть в футбол, баскетбол"),
    ("fitness_station", "воркаут, турники"),
)

# Один и тот же смысл разными тегами: баня – и sauna, и public_bath. Место получает все теги группы, и названный
# тип любым из них находит его.
SYNONYMS: tuple[frozenset[str], ...] = (
    frozenset({"sauna", "public_bath"}),
    frozenset({"mall", "department_store"}),
    frozenset({"pastry", "confectionery"}),
    frozenset({"mural", "graffiti"}),
    # Собачьих площадок в OSM по центру почти нет – с собакой гуляют в парке и сквере.
    frozenset({"dog_park", "park"}),
    frozenset({"gallery", "arts_centre"}),
)
