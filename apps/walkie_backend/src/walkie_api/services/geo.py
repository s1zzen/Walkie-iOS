from walkie_api.integrations.geo import GeoProvider, GeoUnavailable, Place
from walkie_api.integrations.weather import WeatherProvider, WeatherUnavailable
from walkie_api.problems import ApiProblem
from walkie_api.schemas.generated import (
    Condition,
    GeoResolved,
    GeoSuggestion,
    GeoSuggestions,
    LatLon,
    ProblemCode,
    Weather,
)
from walkie_core.base import LatLon as CoreLatLon


async def suggest(geo: GeoProvider, text: str, near: CoreLatLon | None) -> GeoSuggestions:
    try:
        items = await geo.suggest(text, near)
    except GeoUnavailable as exc:
        raise ApiProblem(ProblemCode.GEO_UNAVAILABLE, 503) from exc
    return GeoSuggestions(
        items=[
            GeoSuggestion(title=item.title, subtitle=item.subtitle, uri=item.uri, distance_m=item.distance_m)
            for item in items[:10]
        ]
    )


async def resolve(geo: GeoProvider, uri: str) -> GeoResolved:
    try:
        return _resolved(await geo.resolve(uri))
    except GeoUnavailable as exc:
        raise ApiProblem(ProblemCode.GEO_UNAVAILABLE, 503) from exc


async def reverse(geo: GeoProvider, point: CoreLatLon) -> GeoResolved:
    try:
        return _resolved(await geo.reverse(point))
    except GeoUnavailable as exc:
        raise ApiProblem(ProblemCode.GEO_UNAVAILABLE, 503) from exc


async def weather(provider: WeatherProvider, point: CoreLatLon) -> Weather:
    try:
        report = await provider.current(point)
    except WeatherUnavailable as exc:
        raise ApiProblem(ProblemCode.WEATHER_UNAVAILABLE, 503) from exc
    return Weather(temperature_c=round(report.temperature_c), condition=Condition(report.condition.value))


def _resolved(place: Place | None) -> GeoResolved:
    if place is None:
        raise ApiProblem(ProblemCode.ADDRESS_NOT_FOUND, 404)
    return GeoResolved(title=place.title, location=LatLon(lat=place.lat, lon=place.lon))
