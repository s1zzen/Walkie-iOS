import json
import math
import random
import typing as t

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from walkie_api.db.models import CatalogPlace
from walkie_core.base import LatLon
from walkie_core.catalog.hours import OpeningHours, WeeklyInterval
from walkie_core.catalog.interests import Interest
from walkie_core.catalog.model import Place

METERS_PER_DEG_LAT = 111_320


class CatalogUnavailable(Exception):
    pass


class Card(t.NamedTuple):
    """Поля карточки S-19, которых нет в месте ядра."""

    address: str | None = None
    hours_text: str | None = None
    photo_url: str | None = None
    description: str | None = None


class CatalogSource(t.Protocol):
    async def near(self, db: AsyncSession, center: LatLon, radius_m: float) -> list[Place]: ...

    async def cards(self, db: AsyncSession, place_ids: t.Sequence[str]) -> dict[str, Card]: ...


class DbCatalog:
    """Каталог района из таблицы places (загрузка – CLI, шаг 9). Выборка – квадрат вокруг центра."""

    async def near(self, db: AsyncSession, center: LatLon, radius_m: float) -> list[Place]:
        dlat = radius_m / METERS_PER_DEG_LAT
        dlon = radius_m / (METERS_PER_DEG_LAT * max(math.cos(math.radians(center.lat)), 0.01))
        try:
            rows = await db.scalars(
                select(CatalogPlace).where(
                    CatalogPlace.lat.between(center.lat - dlat, center.lat + dlat),
                    CatalogPlace.lon.between(center.lon - dlon, center.lon + dlon),
                )
            )
            return [Place.model_validate_json(json.dumps(row.core)) for row in rows]
        except SQLAlchemyError as exc:
            raise CatalogUnavailable(str(exc)) from exc

    async def cards(self, db: AsyncSession, place_ids: t.Sequence[str]) -> dict[str, Card]:
        rows = await db.scalars(select(CatalogPlace).where(CatalogPlace.id.in_(place_ids)))
        return {
            row.id: Card(
                address=_str(row.card.get("address")),
                hours_text=_str(row.card.get("hours_text")),
                photo_url=_str(row.card.get("photo_url")),
                description=_str(row.card.get("description")),
            )
            for row in rows
        }


class FakeCatalog:
    """Fake: синтетический район вокруг точки (детерминированно по точке). Южное полушарие – пустой каталог."""

    SIZE = 400
    SPREAD_LAT = 0.04
    SPREAD_LON = 0.07
    OUTDOOR = frozenset(
        {
            Interest.PARKS_NATURE,
            Interest.WATER,
            Interest.VIEWPOINTS,
            Interest.QUIET_COURTYARDS,
            Interest.PHOTOGENIC_PLACES,
            Interest.ARCHITECTURE_HISTORY,
            Interest.OUTDOOR_SPORTS,
        }
    )
    # Ежедневно 08:00–23:00, чтобы e2e не зависели от времени запуска.
    DAILY = OpeningHours(
        intervals=tuple(WeeklyInterval(start_min=day * 1440 + 480, end_min=day * 1440 + 1380) for day in range(7))
    )

    async def near(self, db: AsyncSession, center: LatLon, radius_m: float) -> list[Place]:
        if center.lat < 0:
            return []
        anchor = LatLon(lat=round(center.lat, 2), lon=round(center.lon, 2))
        rng = random.Random(f"{anchor.lat}:{anchor.lon}")
        places = []
        for index in range(self.SIZE):
            interest = rng.choice(list(Interest))
            outdoor = interest in self.OUTDOOR
            places.append(
                Place(
                    id=f"fake:{anchor.lat}:{anchor.lon}:{index}",
                    name=f"Место {index}",
                    interest=interest,
                    categories=("Синтетическое место",),
                    location=LatLon(
                        lat=anchor.lat + rng.uniform(-self.SPREAD_LAT, self.SPREAD_LAT),
                        lon=anchor.lon + rng.uniform(-self.SPREAD_LON, self.SPREAD_LON),
                    ),
                    hours=None if outdoor else self.DAILY,
                    outdoor=outdoor,
                    rating=round(rng.uniform(3.5, 5.0), 1),
                    is_bar=interest is Interest.FOOD_MARKETS and rng.random() < 0.2,
                )
            )
        return places

    async def cards(self, db: AsyncSession, place_ids: t.Sequence[str]) -> dict[str, Card]:
        return {place_id: Card(address="Москва", hours_text="ежедневно, 08:00–23:00") for place_id in place_ids}


def _str(value: JsonValue) -> str | None:
    return value if isinstance(value, str) else None
