import typing as t

from fastapi import APIRouter, Depends, Query

from walkie_api.integrations import get_geo, get_weather
from walkie_api.integrations.geo import GeoProvider
from walkie_api.integrations.weather import WeatherProvider
from walkie_api.routing import ContractRoute
from walkie_api.schemas.generated import GeoResolved, GeoSuggestions, Weather
from walkie_api.security import CurrentUser
from walkie_api.services import geo
from walkie_core.base import LatLon

router = APIRouter(tags=["geo"], route_class=ContractRoute)

Geo = t.Annotated[GeoProvider, Depends(get_geo)]
WeatherSource = t.Annotated[WeatherProvider, Depends(get_weather)]
Lat = t.Annotated[float, Query(ge=-90, le=90)]
Lon = t.Annotated[float, Query(ge=-180, le=180)]


@router.get("/v1/geo/suggest", response_model=GeoSuggestions, response_model_exclude_none=True)
async def geo_suggest(
    user: CurrentUser,
    provider: Geo,
    text: t.Annotated[str, Query(min_length=3, max_length=200)],
    lat: Lat | None = None,
    lon: Lon | None = None,
) -> GeoSuggestions:
    # Точка ранжирования нужна целиком: одна координата без второй игнорируется.
    near = LatLon(lat=lat, lon=lon) if lat is not None and lon is not None else None
    return await geo.suggest(provider, text, near)


@router.get("/v1/geo/resolve", response_model=GeoResolved, response_model_exclude_none=True)
async def geo_resolve(user: CurrentUser, provider: Geo, uri: t.Annotated[str, Query(min_length=1)]) -> GeoResolved:
    return await geo.resolve(provider, uri)


@router.get("/v1/geo/reverse", response_model=GeoResolved, response_model_exclude_none=True)
async def geo_reverse(user: CurrentUser, provider: Geo, lat: Lat, lon: Lon) -> GeoResolved:
    return await geo.reverse(provider, LatLon(lat=lat, lon=lon))


@router.get("/v1/weather", response_model=Weather, response_model_exclude_none=True)
async def get_weather_now(user: CurrentUser, provider: WeatherSource, lat: Lat, lon: Lon) -> Weather:
    return await geo.weather(provider, LatLon(lat=lat, lon=lon))
