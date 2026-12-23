import typing as t

import httpx
from pydantic import BaseModel, JsonValue, StrictFloat, StrictInt, StrictStr

from walkie_core.base import LatLon, haversine_m


class GeoUnavailable(Exception):
    pass


class Suggestion(BaseModel):
    title: StrictStr
    subtitle: StrictStr | None = None
    uri: StrictStr
    distance_m: StrictInt | None = None


class Place(BaseModel):
    title: StrictStr
    lat: StrictFloat
    lon: StrictFloat


class GeoProvider(t.Protocol):
    async def suggest(self, text: str, near: LatLon | None) -> list[Suggestion]: ...

    async def resolve(self, uri: str) -> Place | None: ...

    async def reverse(self, point: LatLon) -> Place | None: ...


class YandexGeo:
    """Геосаджест (подсказки с uri) и Геокодер (uri → точка, точка → адрес). Ключи остаются на бэке."""

    SUGGEST_URL = "https://suggest-maps.yandex.ru/v1/suggest"
    GEOCODER_URL = "https://geocode-maps.yandex.ru/1.x/"
    LIMIT = 10

    def __init__(self, suggest_key: str, geocoder_key: str) -> None:
        self._suggest_key = suggest_key
        self._geocoder_key = geocoder_key

    async def suggest(self, text: str, near: LatLon | None) -> list[Suggestion]:
        params: dict[str, str | int] = {
            "apikey": self._suggest_key,
            "text": text,
            "lang": "ru_RU",
            "results": self.LIMIT,
            "attrs": "uri",
            "print_address": 1,
        }
        if near is not None:
            params["ll"] = f"{near.lon},{near.lat}"
        data = await self._get(self.SUGGEST_URL, params)
        items: list[Suggestion] = []
        for result in _list(data.get("results")):
            uri = _str(result.get("uri"))
            title = _str(_dict(result.get("title")).get("text"))
            if not uri or not title:
                continue
            distance = _dict(result.get("distance")).get("value")
            items.append(
                Suggestion(
                    title=title,
                    subtitle=_str(_dict(result.get("subtitle")).get("text")) or None,
                    uri=uri,
                    distance_m=int(distance) if isinstance(distance, int | float) else None,
                )
            )
        return items

    async def resolve(self, uri: str) -> Place | None:
        return await self._geocode({"uri": uri})

    async def reverse(self, point: LatLon) -> Place | None:
        return await self._geocode({"geocode": f"{point.lon},{point.lat}", "kind": "house", "results": 1})

    async def _geocode(self, query: dict[str, str | int]) -> Place | None:
        data = await self._get(
            self.GEOCODER_URL, {"apikey": self._geocoder_key, "format": "json", "lang": "ru_RU", **query}
        )
        members = _list(_dict(_dict(data.get("response")).get("GeoObjectCollection")).get("featureMember"))
        if not members:
            return None
        geo_object = _dict(members[0].get("GeoObject"))
        position = _str(_dict(geo_object.get("Point")).get("pos")).split()
        if len(position) != 2:
            return None
        title = _str(geo_object.get("name")) or _str(geo_object.get("description"))
        return Place(title=title, lon=float(position[0]), lat=float(position[1]))

    async def _get(self, url: str, params: dict[str, str | int]) -> dict[str, JsonValue]:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.get(url, params=params)
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise GeoUnavailable(str(exc)) from exc
        return data if isinstance(data, dict) else {}


class FakeGeo:
    """Fake: подсказки строятся из текста, uri "fake-geo:<lat>,<lon>:<title>"; текст с "nowhere" – адреса нет."""

    CENTER = LatLon(lat=55.7652, lon=37.5925)
    STEP_DEG = 0.003

    async def suggest(self, text: str, near: LatLon | None) -> list[Suggestion]:
        origin = near or self.CENTER
        items = []
        for index in range(3):
            point = LatLon(lat=origin.lat + self.STEP_DEG * (index + 1), lon=origin.lon)
            title = f"{text}, {index + 1}"
            items.append(
                Suggestion(
                    title=title,
                    subtitle="Москва",
                    uri=f"fake-geo:{point.lat:.6f},{point.lon:.6f}:{title}",
                    distance_m=round(haversine_m(origin, point)) if near else None,
                )
            )
        return items

    async def resolve(self, uri: str) -> Place | None:
        prefix, _, rest = uri.partition(":")
        coordinates, _, title = rest.partition(":")
        lat, _, lon = coordinates.partition(",")
        if prefix != "fake-geo" or "nowhere" in title:
            return None
        try:
            point = LatLon(lat=float(lat), lon=float(lon))
        except ValueError:
            return None
        if not (-90 <= point.lat <= 90 and -180 <= point.lon <= 180):
            return None
        return Place(title=title, lat=point.lat, lon=point.lon)

    async def reverse(self, point: LatLon) -> Place | None:
        return Place(title=f"Точка {point.lat:.4f}, {point.lon:.4f}", lat=point.lat, lon=point.lon)


def _dict(value: JsonValue) -> dict[str, JsonValue]:
    return value if isinstance(value, dict) else {}


def _list(value: JsonValue) -> list[dict[str, JsonValue]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _str(value: JsonValue) -> str:
    return value if isinstance(value, str) else ""
