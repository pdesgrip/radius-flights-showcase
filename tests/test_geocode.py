"""Geocoding endpoint, the EU-scale haversine prefilter, and the radius-aware
drive-time cache key. All offline (mock geo provider)."""
import asyncio
import pytest
from fastapi.testclient import TestClient

from app import config
from app.main import app, prefilter_airports
from app.config import load_airports
from app.cached_lookups import cached_drive_times
from app.schemas import Airport

client = TestClient(app)


@pytest.fixture(autouse=True)
def force_mock_geo(monkeypatch):
    """Never call the live ORS geocoder from tests. Same disease, same cure
    as the flight-provider fixture: remove the key AND clear the lru_cache,
    before and after, so a cached live provider can't leak through."""
    monkeypatch.delenv("ORS_API_KEY", raising=False)
    config.geo_provider.cache_clear()
    yield
    config.geo_provider.cache_clear()


def test_geocode_endpoint_returns_candidates():
    r = client.get("/api/geocode", params={"q": "olden"})
    assert r.status_code == 200
    names = [x["name"] for x in r.json()]
    assert any("Oldenzaal" in n for n in names)
    assert all({"name", "lat", "lon"} <= set(x) for x in r.json())

def test_geocode_short_query_returns_empty():
    assert client.get("/api/geocode", params={"q": "a"}).json() == []

def test_prefilter_keeps_reachable_drops_unreachable():
    airports = load_airports()
    # From Oldenzaal with a 2h radius: nearby airports stay...
    kept = {a.iata for a in prefilter_airports(52.3127, 6.9291, 120, airports)}
    assert "FMO" in kept and "DUS" in kept
    # ...from Lisbon with a small radius: nothing in our region is reachable.
    assert prefilter_airports(38.7223, -9.1393, 60, airports) == []

def test_search_far_outside_coverage_returns_clean_empty():
    payload = {"lat": 38.7223, "lon": -9.1393, "radius_minutes": 60,
               "destination": "ARN", "departure_date": "2026-07-01"}
    r = client.post("/api/search", json=payload)
    assert r.status_code == 200
    data = r.json()
    assert data["airports_in_radius"] == [] and data["results"] == []
    assert data["failed_airports"] == []   # empty coverage is not a failure

def test_drive_cache_key_respects_candidate_set():
    """A cached small-candidate-set answer must not be reused for a larger
    set — that would silently drop airports when the radius grows."""
    from app import cache as cache_mod
    cache_mod._cache = None

    class CountingGeo:
        name = "counting-geo2"
        def __init__(self): self.calls = 0
        async def drive_times(self, lat, lon, airports):
            self.calls += 1
            from app.schemas import ReachableAirport
            return [ReachableAirport(airport=a, drive_minutes=30, drive_km=40) for a in airports]

    def ap(iata):
        return Airport(iata=iata, name=iata, city=iata, country="NL",
                       lat=52.0, lon=6.0, buffer_minutes=90, parking_eur_day=8.0)

    geo = CountingGeo()
    small = [ap("FMO")]
    large = [ap("FMO"), ap("AMS")]
    r1 = asyncio.run(cached_drive_times(geo, 52.3127, 6.9291, small))
    r2 = asyncio.run(cached_drive_times(geo, 52.3127, 6.9291, large))
    assert len(r1) == 1 and len(r2) == 2     # larger set NOT served from small-set cache
    assert geo.calls == 2
    r3 = asyncio.run(cached_drive_times(geo, 52.3127, 6.9291, large))
    assert len(r3) == 2 and geo.calls == 2   # same set -> cache hit


def test_reverse_endpoint_returns_place_name():
    # Coordinates near Oldenzaal -> nearest mock town, coords preserved
    r = client.get("/api/reverse", params={"lat": 52.3127, "lon": 6.9291})
    assert r.status_code == 200
    data = r.json()
    assert data["name"] == "Oldenzaal, NL"
    assert data["lat"] == 52.3127 and data["lon"] == 6.9291

def test_reverse_keeps_user_coordinates_not_towns():
    """The label is display-only; the search must run from where the user
    actually is, not from the matched town's centre."""
    r = client.get("/api/reverse", params={"lat": 52.30, "lon": 6.90})
    data = r.json()
    assert data["lat"] == 52.30 and data["lon"] == 6.90


def test_airport_search_by_city():
    r = client.get("/api/airports", params={"q": "stock"})
    assert r.status_code == 200
    iatas = [a["iata"] for a in r.json()]
    assert "ARN" in iatas

def test_airport_search_iata_prefix_ranks_first():
    r = client.get("/api/airports", params={"q": "bcn"})
    assert r.json()[0]["iata"] == "BCN"

def test_airport_search_by_airport_name():
    r = client.get("/api/airports", params={"q": "heathrow"})
    assert [a["iata"] for a in r.json()] == ["LHR"]

def test_airport_search_short_query_empty():
    assert client.get("/api/airports", params={"q": "a"}).json() == []


# ---------- ORS key hygiene + honest geocode failure ----------

def test_ors_key_travels_in_header_never_in_url(monkeypatch):
    """httpx quotes the full URL in its error text, so a key passed as a
    query parameter would land in the server log on the first ORS 401/429.
    Every ORS call must send it in the Authorization header instead.

    And every call goes to the HeiGIT host (Batch O1), by this method, to
    exactly this address — spelled out here as literal strings on purpose,
    NOT taken from the adapter's constants: a typo in a constant must fail
    this test, since no test may call the live API to find out."""
    import httpx
    from app.geo.openrouteservice import OpenRouteServiceProvider

    calls = []

    class FakeResp:
        def raise_for_status(self): pass
        def json(self): return {"features": [], "durations": [[]], "distances": [[]]}

    async def fake_get(self, url, params=None, headers=None, **kw):
        calls.append(("GET", url, dict(params or {}), dict(headers or {}))); return FakeResp()

    async def fake_post(self, url, json=None, headers=None, **kw):
        calls.append(("POST", url, dict(json or {}), dict(headers or {}))); return FakeResp()

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    p = OpenRouteServiceProvider("SECRET-KEY")
    asyncio.run(p.geocode("paris"))
    asyncio.run(p.reverse_geocode(52.0, 6.0))
    asyncio.run(p.drive_times(52.0, 6.0, []))

    assert len(calls) == 3
    for method, url, payload, headers in calls:
        assert "SECRET-KEY" not in url and "SECRET-KEY" not in str(payload)
        assert headers.get("Authorization") == "SECRET-KEY"
    assert [(method, url) for method, url, _, _ in calls] == [
        ("GET", "https://api.heigit.org/pelias/v1/search"),                          # forward geocoding
        ("GET", "https://api.heigit.org/pelias/v1/reverse"),                         # reverse geocoding
        ("POST", "https://api.heigit.org/openrouteservice/v2/matrix/driving-car"),   # drive times (Matrix V2)
    ]


def test_geocode_provider_failure_is_503_and_logged(monkeypatch, caplog):
    """A dead geocoder must not become an unhandled 500 (traceback in the
    log, nothing useful for the client). It's a 503 with a plain reason,
    and the cause is logged by its class — never the message verbatim,
    which for an ORS error quotes the URL with the user's query in it
    (Batch L, amendment C)."""
    class ExplodingGeo:
        name = "exploding-geo"
        async def geocode(self, query, limit=5): raise RuntimeError("boom: ORS down")
        async def reverse_geocode(self, lat, lon): raise RuntimeError("boom")
        async def drive_times(self, lat, lon, airports): raise RuntimeError("boom")

    monkeypatch.setattr("app.main.geo_provider", lambda: ExplodingGeo())
    with caplog.at_level("ERROR", logger="radius.geo"):
        r = client.get("/api/geocode", params={"q": "paris"})
    assert r.status_code == 503
    assert "unavailable" in r.json()["detail"]
    assert "geocode failed" in caplog.text and "RuntimeError" in caplog.text
    assert "boom: ORS down" not in caplog.text          # the message itself stays out of the log


@pytest.mark.parametrize("lat,lon", [(91, 6.9), (52.3, 181), ("nan", 6.9), (52.3, "inf")])
def test_reverse_rejects_out_of_range_coordinates(lat, lon):
    assert client.get("/api/reverse", params={"lat": lat, "lon": lon}).status_code == 422
