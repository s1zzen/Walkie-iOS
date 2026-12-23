import datetime as dt

from pydantic import StrictBool, StrictFloat, StrictStr

from walkie_core.base import CoreModel, LatLon
from walkie_core.catalog.hours import OpeningHours
from walkie_core.catalog.interests import VENUE_INTERESTS, Interest


class Place(CoreModel):
    id: StrictStr
    name: StrictStr
    interest: Interest
    categories: tuple[StrictStr, ...]
    location: LatLon
    hours: OpeningHours | None = None
    outdoor: StrictBool = False
    rating: StrictFloat | None = None
    is_bar: StrictBool = False
    is_noisy: StrictBool = False
    # Кухня заведения в словаре OSM (italian, georgian, ...).
    cuisine: tuple[StrictStr, ...] = ()
    # Тип "по запросу" (кино, баня, боулинг): в маршрут – только если назван во фразе.
    on_demand: StrictBool = False

    @property
    def is_venue(self) -> bool:
        return self.interest in VENUE_INTERESTS

    @property
    def has_known_hours(self) -> bool:
        """Без часов работы место допустимо только под открытым небом (дизайн, раздел 11)."""
        return self.hours is not None or self.outdoor

    def is_open(self, start: dt.datetime, end: dt.datetime) -> bool:
        if self.hours is None:
            return self.outdoor
        return self.hours.covers(start, end)
