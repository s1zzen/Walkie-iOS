import math

from pydantic import BaseModel, ConfigDict, StrictFloat

EARTH_RADIUS_M = 6_371_000.0


class CoreModel(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


class LatLon(CoreModel):
    lat: StrictFloat
    lon: StrictFloat


def haversine_m(a: LatLon, b: LatLon) -> float:
    phi1 = math.radians(a.lat)
    phi2 = math.radians(b.lat)
    dphi = phi2 - phi1
    dlambda = math.radians(b.lon - a.lon)
    h = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))
