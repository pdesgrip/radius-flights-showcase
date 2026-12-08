"""Openrouteservice adapter (https://openrouteservice.org).

Free tier is generous for an MVP. Set ``ORS_API_KEY`` and the app uses
this instead of the haversine estimate — no other change needed.

Uses the matrix endpoint: one request for all airports at once.

Host: ``api.heigit.org``. Openrouteservice deprecated its old API host on
28 April 2026 in favour of HeiGIT's, as a URL change only — routing lives
under ``/openrouteservice/v2``, geocoding (Pelias) under ``/pelias/v1``;
the key, the request bodies and parameters, and the ``Authorization``
header are the same as before.

The API key travels in the ``Authorization`` header on EVERY call (ORS accepts
it there for geocoding too). Never as a query parameter: httpx quotes the full
URL in its error messages, so a key in the URL would land in the server log
the first time ORS returned a 401 or 429.
"""

from __future__ import annotations

import httpx

from ..schemas import Airport, GeocodeResult, ReachableAirport
from .base import GeoProvider

MATRIX_URL = "https://api.heigit.org/openrouteservice/v2/matrix/driving-car"
GEOCODE_URL = "https://api.heigit.org/pelias/v1/search"
REVERSE_URL = "https://api.heigit.org/pelias/v1/reverse"


class OpenRouteServiceProvider(GeoProvider):
    name = "openrouteservice"

    def __init__(self, api_key: str):
        self._key = api_key

    async def drive_times(
        self, lat: float, lon: float, airports: list[Airport]
    ) -> list[ReachableAirport]:
        locations = [[lon, lat]] + [[a.lon, a.lat] for a in airports]
        payload = {
            "locations": locations,
            "sources": [0],
            "destinations": list(range(1, len(locations))),
            "metrics": ["duration", "distance"],
        }
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                MATRIX_URL,
                json=payload,
                headers={"Authorization": self._key},
            )
            r.raise_for_status()
            data = r.json()

        durations = data["durations"][0]
        distances = data["distances"][0]
        out: list[ReachableAirport] = []
        for ap, dur_s, dist_m in zip(airports, durations, distances):
            if dur_s is None:
                continue  # unroutable — skip rather than guess
            out.append(
                ReachableAirport(
                    airport=ap,
                    drive_minutes=int(round(dur_s / 60)),
                    drive_km=int(round(dist_m / 1000)),
                )
            )
        return out

    async def geocode(self, query: str, limit: int = 5) -> list[GeocodeResult]:
        """ORS bundles the Pelias geocoder on the same key. Biased to Europe
        via boundary.rect so 'Paris' means France, not Texas."""
        params = {
            "text": query,
            "size": limit,
            "boundary.rect.min_lon": -11.0, "boundary.rect.min_lat": 35.0,
            "boundary.rect.max_lon": 32.0, "boundary.rect.max_lat": 71.0,
            "layers": "locality,borough,neighbourhood,address",
        }
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                GEOCODE_URL, params=params, headers={"Authorization": self._key}
            )
            r.raise_for_status()
            data = r.json()
        out: list[GeocodeResult] = []
        for feat in data.get("features") or []:
            props = feat.get("properties") or {}
            coords = (feat.get("geometry") or {}).get("coordinates") or []
            if len(coords) == 2 and props.get("label"):
                out.append(GeocodeResult(name=props["label"], lat=coords[1], lon=coords[0]))
        return out

    async def reverse_geocode(self, lat: float, lon: float) -> GeocodeResult | None:
        """Coordinates -> place name via Pelias reverse. The returned lat/lon
        are the USER'S coordinates, not the label's — the label is display
        only; the search must run from where they actually are."""
        params = {
            "point.lat": lat,
            "point.lon": lon,
            "size": 1,
            "layers": "locality,borough,neighbourhood",
        }
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(
                REVERSE_URL, params=params, headers={"Authorization": self._key}
            )
            r.raise_for_status()
            data = r.json()
        feats = data.get("features") or []
        if not feats:
            return None
        label = (feats[0].get("properties") or {}).get("label")
        if not label:
            return None
        return GeocodeResult(name=label, lat=lat, lon=lon)
