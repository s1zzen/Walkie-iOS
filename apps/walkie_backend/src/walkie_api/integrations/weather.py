import enum
import typing as t

import httpx
from pydantic import BaseModel, StrictFloat

from walkie_core.base import LatLon


class WeatherUnavailable(Exception):
    pass


class Condition(enum.StrEnum):
    CLEAR = "clear"
    CLOUDY = "cloudy"
    RAIN = "rain"
    SNOW = "snow"
    STORM = "storm"
    FOG = "fog"


class WeatherReport(BaseModel):
    temperature_c: StrictFloat
    precipitation_mm_h: StrictFloat
    condition: Condition


class WeatherProvider(t.Protocol):
    async def current(self, point: LatLon) -> WeatherReport: ...


class OpenMeteoWeather:
    """Open-Meteo без ключа (провайдер – открытый вопрос 13 юскейсов). Коды погоды – WMO."""

    URL = "https://api.open-meteo.com/v1/forecast"

    async def current(self, point: LatLon) -> WeatherReport:
        params: dict[str, str | float] = {
            "latitude": point.lat,
            "longitude": point.lon,
            "current": "temperature_2m,precipitation,weather_code",
        }
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.get(self.URL, params=params)
                response.raise_for_status()
                current = response.json()["current"]
            return WeatherReport(
                temperature_c=float(current["temperature_2m"]),
                precipitation_mm_h=float(current["precipitation"]),
                condition=_condition(int(current["weather_code"])),
            )
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise WeatherUnavailable(str(exc)) from exc


class FakeWeather:
    """Fake: сухо и тепло."""

    async def current(self, point: LatLon) -> WeatherReport:
        return WeatherReport(temperature_c=12.0, precipitation_mm_h=0.0, condition=Condition.CLOUDY)


def _condition(code: int) -> Condition:
    if code in (0, 1):
        return Condition.CLEAR
    if code in (45, 48):
        return Condition.FOG
    if code in (71, 73, 75, 77, 85, 86):
        return Condition.SNOW
    if code >= 95:
        return Condition.STORM
    if code >= 51:
        return Condition.RAIN
    return Condition.CLOUDY
