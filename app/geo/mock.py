"""Development geo provider: haversine drive estimates + a small town table
for offline geocoding. Good enough to build and demo against; swap for the
ORS provider (one env var) for real roads and Europe-wide geocoding."""

from __future__ import annotations

import math

from ..schemas import Airport, GeocodeResult, ReachableAirport
from .base import GeoProvider

EARTH_RADIUS_KM = 6371.0
ROAD_FACTOR = 1.25  # roads are not straight lines
AVG_SPEED_KMH = 78.0
FIXED_OVERHEAD_MIN = 8

# Enough towns to demo the free-text picker without an API key.
MOCK_PLACES = [
    GeocodeResult(name="Oldenzaal, NL", lat=52.3127, lon=6.9291),
    GeocodeResult(name="Enschede, NL", lat=52.2215, lon=6.8937),
    GeocodeResult(name="Hengelo, NL", lat=52.2653, lon=6.7931),
    GeocodeResult(name="Zwolle, NL", lat=52.5168, lon=6.0830),
    GeocodeResult(name="Arnhem, NL", lat=51.9851, lon=5.8987),
    GeocodeResult(name="Amsterdam, NL", lat=52.3676, lon=4.9041),
    GeocodeResult(name="Utrecht, NL", lat=52.0907, lon=5.1214),
    GeocodeResult(name="Groningen, NL", lat=53.2194, lon=6.5665),
    GeocodeResult(name="Osnabrück, DE", lat=52.2799, lon=8.0472),
    GeocodeResult(name="Münster, DE", lat=51.9607, lon=7.6261),
    GeocodeResult(name="Dortmund, DE", lat=51.5136, lon=7.4653),
    GeocodeResult(name="Antwerp, BE", lat=51.2194, lon=4.4025),
]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


class HaversineEstimator(GeoProvider):
    name = "haversine-estimate"

    async def drive_times(
        self, lat: float, lon: float, airports: list[Airport]
    ) -> list[ReachableAirport]:
        out: list[ReachableAirport] = []
        for ap in airports:
            road_km = haversine_km(lat, lon, ap.lat, ap.lon) * ROAD_FACTOR
            minutes = round(road_km / AVG_SPEED_KMH * 60) + FIXED_OVERHEAD_MIN
            out.append(ReachableAirport(airport=ap, drive_minutes=int(minutes), drive_km=int(round(road_km))))
        return out

    async def geocode(self, query: str, limit: int = 5) -> list[GeocodeResult]:
        q = query.strip().lower()
        if not q:
            return []
        return [p for p in MOCK_PLACES if q in p.name.lower()][:limit]

    async def reverse_geocode(self, lat: float, lon: float) -> GeocodeResult | None:
        """Nearest town from the mock table — good enough for offline dev."""
        best = min(MOCK_PLACES, key=lambda p: haversine_km(lat, lon, p.lat, p.lon))
        return GeocodeResult(name=best.name, lat=lat, lon=lon)
