"""Drive-time and geocoding providers.

Two questions the app asks about geography:

1. "From this point, how long is the drive to each of these airports?"
2. "Where is the place the user just typed?"

Anything that can answer them can be a provider.

* ``HaversineEstimator`` + built-in town table — zero-dependency development.
* ``OpenRouteServiceProvider`` — real road network + Pelias geocoding, one
  free API key for both.

For production scale, prefer one **isochrone** call per search ("the polygon
reachable in N minutes") over a distance matrix. ORS supports this too.
"""

from __future__ import annotations

from typing import Protocol

import httpx

from ..schemas import Airport, GeocodeResult, ReachableAirport


def error_summary(exc: BaseException) -> str:
    """What a geo failure may say in the log: the exception class, the HTTP
    status when there is one, and the request's URL path WITHOUT its query
    string — never the URL, never the message verbatim. The geocode and
    reverse calls are GETs whose query string carries the user's place name
    or coordinates, and httpx quotes the full URL in its error messages, so
    ``logger.exception`` (or ``str(exc)``) at a geo site would put personal
    data in the host's log."""
    out = type(exc).__name__
    if isinstance(exc, httpx.HTTPStatusError):
        out += f" status={exc.response.status_code}"
    if isinstance(exc, httpx.HTTPError):
        try:
            out += f" path={exc.request.url.path}"
        except RuntimeError:          # httpx: no request attached to this error
            pass
    return out


class GeoProvider(Protocol):
    name: str

    async def drive_times(
        self, lat: float, lon: float, airports: list[Airport]
    ) -> list[ReachableAirport]:
        """Drive time/distance from (lat, lon) to every airport given."""
        ...

    async def geocode(self, query: str, limit: int = 5) -> list[GeocodeResult]:
        """Resolve a free-text place name to candidate locations."""
        ...

    async def reverse_geocode(self, lat: float, lon: float) -> GeocodeResult | None:
        """Resolve coordinates to a human-readable place name, or None."""
        ...
