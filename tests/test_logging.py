"""Operational visibility (Batch L).

The "radius" logger family is configured once, idempotently, at import of
app.main — one stderr handler, a level from LOG_LEVEL, a compact format,
no propagation. One INFO summary line per search says what happened
without saying where the user lives. Geo failures are logged by class,
status and URL path — never the URL or the message, which carry the place
name or the coordinates. Every assertion here reads the handler's own
formatted output (a StringIO injected into configure_logging), not caplog.
"""

import importlib
import io
import logging
import re

import pytest
from fastapi.testclient import TestClient

import app.main as main_mod
from app import config
from app.logging_config import HANDLER_NAME, LOGGER_NAME, configure_logging

client = TestClient(main_mod.app)

PAYLOAD = {"lat": 52.3127, "lon": 6.9291, "radius_minutes": 120, "destination": "ARN",
           "departure_date": "2026-07-01"}
# What no line may ever contain: the home coordinates (raw and as the cache
# rounds them), the place name, and — for the geo failure paths — a query string.
HOME = ("52.3127", "6.9291", "52.313", "6.929", "Oldenzaal")


@pytest.fixture(autouse=True)
def mock_providers(monkeypatch):
    for key in ("DUFFEL_API_KEY", "KIWI_API_KEY", "ORS_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BETA_PASSWORD", "")
    monkeypatch.setenv("LOG_LEVEL", "")
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()
    yield
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()


@pytest.fixture
def log_stream():
    """The family's handler writing to a StringIO; production wiring after."""
    stream = io.StringIO()
    configure_logging(stream)
    yield stream
    configure_logging()


def _radius_handlers():
    return [h for h in logging.getLogger(LOGGER_NAME).handlers if h.name == HANDLER_NAME]


def _app_handlers():
    """Every handler on "radius" that is not pytest's own: pytest >= 9 attaches
    its capture handlers directly to non-propagating loggers for the session."""
    return [h for h in logging.getLogger(LOGGER_NAME).handlers
            if not type(h).__module__.startswith("_pytest")]


def _summary_lines(stream):
    return [l for l in stream.getvalue().splitlines() if "radius.search: search:" in l]


# ---------- 1 + E: configuration ----------

def test_configure_logging_is_idempotent_and_emits_each_record_once():
    """Called twice (--reload, a test, a reload of app.main): exactly one
    handler on "radius", one line per record in the compact format, no
    propagation — so a root handler could never double it."""
    first, second = io.StringIO(), io.StringIO()
    configure_logging(first)
    configure_logging(second)
    try:
        log = logging.getLogger(LOGGER_NAME)
        assert len(_radius_handlers()) == 1 and len(_app_handlers()) == 1
        assert log.propagate is False
        assert log.level == logging.INFO                                 # the default
        logging.getLogger("radius.flights").info("one record")
        assert second.getvalue() == "INFO radius.flights: one record\n"   # once; level, logger, message
        assert first.getvalue() == ""                                      # the replaced handler is closed
    finally:
        configure_logging()


def test_log_level_env_sets_the_level(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setenv("LOG_LEVEL", "debug")                             # any case
    configure_logging(stream)
    try:
        logging.getLogger("radius.flights").debug("fine detail")
        assert "DEBUG radius.flights: fine detail" in stream.getvalue()
        monkeypatch.setenv("LOG_LEVEL", "WARNING")
        configure_logging(stream)
        logging.getLogger("radius.flights").info("dropped")
        logging.getLogger("radius.flights").warning("kept")
        out = stream.getvalue()
        assert "dropped" not in out and "WARNING radius.flights: kept" in out
    finally:
        configure_logging()


def test_invalid_log_level_falls_back_to_info_with_one_warning(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setenv("LOG_LEVEL", "loud")
    configure_logging(stream)
    try:
        assert logging.getLogger(LOGGER_NAME).level == logging.INFO
        lines = stream.getvalue().splitlines()
        assert len(lines) == 1, lines
        assert lines[0].startswith("WARNING radius: LOG_LEVEL='loud' is not a level name")
        assert "using INFO" in lines[0]
    finally:
        configure_logging()


def test_reloading_app_main_adds_no_second_handler():
    """`import app.main` a second time is a no-op in Python; a reload re-runs
    the module body — what --reload does in a fresh process — and must not
    stack a second handler on the family."""
    assert len(_radius_handlers()) == 1
    importlib.reload(main_mod)
    assert len(_radius_handlers()) == 1
    assert logging.getLogger(LOGGER_NAME).propagate is False


def test_root_and_uvicorn_loggers_are_untouched():
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        handlers = logging.getLogger(name).handlers
        assert not [h for h in handlers if getattr(h, "name", None) == HANDLER_NAME], name


# ---------- 2 + A + B: the summary line ----------

def test_search_summary_line_counts_a_mock_fan_out(log_stream):
    """One INFO line per search, in the agreed format, once the response is
    assembled: the counts match the response; a repeat search counts every
    airport as cached; a filter shows up in hidden; nothing about where
    the user lives is on any line."""
    from app import cache as cache_mod
    cache_mod._cache = None
    r = client.post("/api/search", json=PAYLOAD)
    assert r.status_code == 200
    data = r.json()
    n = len(data["airports_in_radius"])
    assert n > 1 and data["results"]
    lines = _summary_lines(log_stream)
    assert len(lines) == 1
    assert lines[0].startswith("INFO radius.search: search: dest=ARN radius=120 adults=1 airports=")
    k = len(data["results"])                       # mock fares all carry a supplier link: every card is "provider"
    assert (f"airports={n} served={n} skipped_destination=0 limited=0 busy=0 failed=0 "
            f"results={k} hidden=0 cached=0 handoff=provider:{k} search:0 site:0 none:0 took=") in lines[0]
    assert re.search(r" took=\d+\.\ds$", lines[0]), lines[0]

    client.post("/api/search", json=PAYLOAD)                            # the cache answers every airport
    assert (f"served={n} skipped_destination=0 limited=0 busy=0 failed=0 results={k} hidden=0 cached={n} "
            f"handoff=provider:{k} search:0 site:0 none:0 took=") in _summary_lines(log_stream)[1]

    data = client.post("/api/search", json={**PAYLOAD, "filters": {"direct_only": True}}).json()
    assert data["hidden_by_filters"] > 0
    assert f"results={len(data['results'])} hidden={data['hidden_by_filters']} cached={n}" in _summary_lines(log_stream)[2]

    out = log_stream.getvalue()
    for secret in HOME:
        assert secret not in out, secret


def test_search_summary_line_on_the_empty_radius_path(log_stream):
    """The early return (no candidate airport in range) logs the same line
    with zero counts — a search that found nothing is still a search."""
    far = {"lat": 38.7223, "lon": -9.1393, "radius_minutes": 60, "destination": "arn",
           "departure_date": "2026-07-01"}
    r = client.post("/api/search", json=far)
    assert r.status_code == 200 and r.json()["airports_in_radius"] == []
    lines = _summary_lines(log_stream)
    assert len(lines) == 1
    assert ("search: dest=ARN radius=60 adults=1 airports=0 served=0 skipped_destination=0 limited=0 busy=0 failed=0 "
            "results=0 hidden=0 cached=0 handoff=provider:0 search:0 site:0 none:0 took=") in lines[0]
    assert "handoff_missing" not in lines[0]       # nothing is missing when nothing was returned
    out = log_stream.getvalue()
    assert "38.7" not in out and "9.139" not in out


def test_search_summary_counts_failed_limited_and_busy_airports(log_stream, monkeypatch):
    from datetime import datetime
    from app import cache as cache_mod
    from app.flights.quota import SearchQuota
    from app.schemas import FlightOption, Leg

    def one_flight(origin, destination):
        return [FlightOption(id=f"{origin}-1", origin=origin, destination=destination,
            airline_code="KL", airline_name="KLM",
            legs=[Leg(origin=origin, destination=destination,
                      departure=datetime(2026, 7, 1, 7, 0), arrival=datetime(2026, 7, 1, 9, 0),
                      duration_minutes=120, stops=0)],
            price_eur=120.0, bag_included=True, bag_fee_eur=0.0, source="test")]

    # failed: a provider that always raises -> every airport failed, nothing served.
    class Exploding:
        name = "exploding"
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            raise RuntimeError("provider down")
    cache_mod._cache = None
    monkeypatch.setattr("app.main.flight_providers", lambda: (Exploding(),))
    data = client.post("/api/search", json=PAYLOAD).json()
    n = len(data["airports_in_radius"])
    assert len(data["failed_airports"]) == n
    assert f"airports={n} served=0 skipped_destination=0 limited=0 busy=0 failed={n} results=0 hidden=0 cached=0" in _summary_lines(log_stream)[-1]

    # limited: one token in the window -> the nearest airport served, the rest quota-limited.
    class FakeClock:
        t = 1000.0
        def now(self): return self.t
        async def sleep(self, s): self.t += s
    clock = FakeClock()
    class QuotaBound:
        name = "quota-bound"
        def __init__(self):
            self.search_quota = SearchQuota(limit=1, clock=clock.now, sleep=clock.sleep, name="fake")
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            return one_flight(origin, destination)
    cache_mod._cache = None
    monkeypatch.setattr("app.main.flight_providers", lambda: (QuotaBound(),))
    data = client.post("/api/search", json=PAYLOAD).json()
    assert len(data["rate_limited"]) == n - 1
    assert f"airports={n} served=1 skipped_destination=0 limited={n - 1} busy=0 failed=0 results=1 hidden=0 cached=0" in _summary_lines(log_stream)[-1]

    # busy: tokens to spare, one slot held past a short deadline -> the rest busy.
    import app.cached_lookups as cl
    import asyncio
    class Slow:
        name = "slow"
        def __init__(self):
            self.search_quota = SearchQuota(limit=10, burst=1, name="fake")
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            await asyncio.sleep(0.3)
            return one_flight(origin, destination)
    real = cl.cached_search_many
    monkeypatch.setattr(main_mod, "cached_search_many",
                        lambda *a, **kw: real(*a, **{**kw, "deadline_s": 0.1}))
    cache_mod._cache = None
    monkeypatch.setattr("app.main.flight_providers", lambda: (Slow(),))
    data = client.post("/api/search", json=PAYLOAD).json()
    assert len(data["busy_airports"]) == n - 1
    assert f"airports={n} served=1 skipped_destination=0 limited=0 busy={n - 1} failed=0 results=1 hidden=0 cached=0" in _summary_lines(log_stream)[-1]


# ---------- C: privacy on the failure paths ----------

def test_geo_failure_logs_never_carry_the_query_or_coordinates(log_stream, monkeypatch):
    """The real ORS adapter against a transport that answers 500. Its GETs
    carry the user's position (reverse) and place name (geocode) in the
    query string, and httpx quotes the full URL in the error message — so
    the log may hold the class, the status and the path, and nothing else:
    no coordinates, no place name, no query string, no traceback. Checked
    on the handler's formatted output, where a traceback would land."""
    import httpx
    from app import cache as cache_mod
    from app.geo.openrouteservice import OpenRouteServiceProvider

    seen_urls = []
    def answer_500(request):
        seen_urls.append(str(request.url))
        return httpx.Response(500)
    real_client = httpx.AsyncClient
    def client_with_mock_transport(*a, **kw):
        kw["transport"] = httpx.MockTransport(answer_500)
        return real_client(*a, **kw)
    monkeypatch.setattr(httpx, "AsyncClient", client_with_mock_transport)
    monkeypatch.setattr("app.main.geo_provider", lambda: OpenRouteServiceProvider("test-key"))
    cache_mod._cache = None

    assert client.get("/api/reverse", params={"lat": 52.3127, "lon": 6.9291}).json() is None
    assert client.get("/api/geocode", params={"q": "Oldenzaal"}).status_code == 503
    r = client.post("/api/search", json=PAYLOAD)
    assert r.status_code == 200 and r.json()["drive_times_estimated"] is True

    # The failed calls really did carry the personal data in their URLs...
    assert any("point.lat=52.3127" in u for u in seen_urls), seen_urls
    assert any("text=Oldenzaal" in u for u in seen_urls), seen_urls
    # ...and none of it reached the log.
    out = log_stream.getvalue()
    for secret in HOME:
        assert secret not in out, secret
    assert "?" not in out and "Traceback" not in out and "api.heigit.org" not in out
    assert ("WARNING radius.geo: reverse geocode failed: provider=openrouteservice "
            "error=HTTPStatusError status=500 path=/pelias/v1/reverse") in out
    assert ("ERROR radius.geo: geocode failed: provider=openrouteservice "
            "error=HTTPStatusError status=500 path=/pelias/v1/search") in out
    assert ("ERROR radius.geo: geo provider failed (HTTPStatusError status=500 "
            "path=/openrouteservice/v2/matrix/driving-car); falling back to haversine estimates") in out


# ---------- L2: the access log carries no query string ----------

ACCESS_FMT = '%s - "%s %s HTTP/%s" %d'   # uvicorn's own call, h11_impl / httptools_impl


def _access_record(target, status=200):
    """A record built the way uvicorn builds one — same format, same args."""
    return logging.LogRecord("uvicorn.access", logging.INFO, __file__, 0, ACCESS_FMT,
                             ("127.0.0.1:51234", "GET", target, "1.1", status), None)


def _access_line(record):
    """Through the logger's filters, then uvicorn's own AccessFormatter."""
    from uvicorn.logging import AccessFormatter
    assert logging.getLogger("uvicorn.access").filter(record)       # never dropped
    fmt = AccessFormatter(fmt='%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
                          use_colors=False)
    return fmt.format(record)


@pytest.mark.parametrize("target,path,secrets", [
    ("/api/reverse?lat=52.3127&lon=6.9291", "/api/reverse", ("52.3127", "6.9291", "lat=", "lon=", "52.3", "6.92")),
    ("/api/geocode?q=Oldenzaal", "/api/geocode", ("Oldenzaal", "q=")),
])
def test_access_log_keeps_the_path_and_drops_the_query_string(target, path, secrets):
    line = _access_line(_access_record(target))
    assert f'127.0.0.1:51234 - "GET {path} HTTP/1.1" 200' in line     # uvicorn's format, the client address, untouched
    assert "?" not in line
    for secret in secrets:
        assert secret not in line, secret


def test_access_filter_is_installed_once_and_leaves_other_records_alone():
    from app.logging_config import ACCESS_FILTER_TAG
    configure_logging()
    configure_logging()
    access = logging.getLogger("uvicorn.access")
    assert len([f for f in access.filters if getattr(f, "tag", None) == ACCESS_FILTER_TAG]) == 1
    plain = _access_record("/healthz")
    assert "/healthz HTTP/1.1" in _access_line(plain)                   # no "?" -> unchanged
    other = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 0, "started %s", ("x?y",), None)
    assert access.filter(other) and other.args == ("x?y",)             # not the access shape: untouched


def test_search_summary_line_names_the_party(log_stream):
    """Batch P: the number of adults is on the line (a count, not personal
    data), right after the radius."""
    from app import cache as cache_mod
    cache_mod._cache = None
    assert client.post("/api/search", json={**PAYLOAD, "adults": 2}).status_code == 200
    lines = _summary_lines(log_stream)
    assert len(lines) == 1
    assert lines[0].startswith("INFO radius.search: search: dest=ARN radius=120 adults=2 airports=")


# ---------- Batch H: the hand-off counts on the summary line ----------

HANDOFF = re.compile(r" handoff=provider:(\d+) search:(\d+) site:(\d+) none:(\d+)( handoff_missing=(\S+))? took=\d+\.\ds$")


def _fares_provider(name, airlines, only_first_airport=True):
    """A supplier without links (Duffel-shaped): one fare per airline code
    given, from the first airport asked only — so the card count is exact."""
    from datetime import datetime
    from app.schemas import FlightOption, Leg

    class Fares:
        def __init__(self):
            self.name = name
            self.first = None

        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            self.first = self.first or origin
            if only_first_airport and origin != self.first:
                return []
            return [FlightOption(
                id=f"{origin}-{i}", origin=origin, destination=destination,
                airline_code=code, airline_name=f"Airline {code}",
                legs=[Leg(origin=origin, destination=destination,
                          departure=datetime(2026, 7, 1, 6 + i, 0), arrival=datetime(2026, 7, 1, 8 + i, 0),
                          duration_minutes=120, stops=0)],
                price_eur=100.0 + i, bag_included=True, bag_fee_eur=0.0, source="test")
                for i, code in enumerate(airlines)]

    return Fares()


def _one_search(log_stream, monkeypatch, provider):
    from app import cache as cache_mod
    cache_mod._cache = None
    monkeypatch.setattr("app.main.flight_providers", lambda: (provider,))
    data = client.post("/api/search", json=PAYLOAD).json()
    return data, _summary_lines(log_stream)[-1]


def test_summary_line_counts_cards_without_a_link_and_names_their_airlines_once(log_stream, monkeypatch):
    """Three cards with no hand-off — Air France twice, easyJet once: the
    count is per CARD (3), the missing airlines are DISTINCT codes (two)."""
    data, line = _one_search(log_stream, monkeypatch, _fares_provider("no-links", ["AF", "AF", "U2"]))
    assert len(data["results"]) == 3 and all(r["handoff"] is None for r in data["results"])
    assert " results=3 hidden=0 cached=0 handoff=provider:0 search:0 site:0 none:3 handoff_missing=AF,U2 took=" in line
    assert HANDOFF.search(line)


def test_summary_line_counts_each_kind_and_the_four_sum_to_the_results(log_stream, monkeypatch):
    """SAS -> search, KLM and Lufthansa -> site, Air France -> none; the
    line ends with took= as before, and the four counts add up to results."""
    data, line = _one_search(log_stream, monkeypatch, _fares_provider("mixed-kinds", ["SK", "KL", "LH", "AF", "SK"]))
    kinds = [r["handoff"]["kind"] if r["handoff"] else "none" for r in data["results"]]
    assert sorted(kinds) == ["none", "search", "search", "site", "site"]
    assert " results=5 hidden=0 cached=0 handoff=provider:0 search:2 site:2 none:1 handoff_missing=AF took=" in line
    m = HANDOFF.search(line)
    assert sum(int(g) for g in m.groups()[:4]) == len(data["results"]) == 5

    # With a filter hiding cards the counts follow the RETURNED cards.
    data = client.post("/api/search", json={**PAYLOAD, "filters": {"min_comfort": 4.4}}).json()
    line = _summary_lines(log_stream)[-1]
    m = HANDOFF.search(line)
    assert sum(int(g) for g in m.groups()[:4]) == len(data["results"]) < 5
    assert f" results={len(data['results'])} hidden={data['hidden_by_filters']} " in line


def test_summary_line_has_no_missing_list_when_every_card_has_a_link(log_stream, monkeypatch):
    data, line = _one_search(log_stream, monkeypatch, _fares_provider("all-linked", ["SK", "KL"]))
    assert len(data["results"]) == 2
    assert " handoff=provider:0 search:1 site:1 none:0 took=" in line and "handoff_missing" not in line


def test_summary_line_never_repeats_a_strange_airline_code_from_the_supplier(log_stream, monkeypatch):
    """Airline codes come from supplier data. Anything that is not a plain
    2-3 character code is logged as "??" — the line stays codes and counts."""
    data, line = _one_search(log_stream, monkeypatch,
                             _fares_provider("odd-codes", ["home=52.3127", "X Y", "", "u2", "W6"]))
    assert len(data["results"]) == 5
    assert " none:5 handoff_missing=??,U2,W6 took=" in line
    assert "52.3127" not in line and "home" not in line


# ---------- the destination is never an origin: the summary line says so ----------

def test_search_summary_counts_a_skipped_destination(log_stream):
    """From Amsterdam to AMS: airports= stays the in-radius count (AMS
    included), served= counts the airports actually searched, and
    skipped_destination=1 says why they differ."""
    from app import cache as cache_mod
    cache_mod._cache = None
    r = client.post("/api/search", json={"lat": 52.3676, "lon": 4.9041, "radius_minutes": 120,
                                         "destination": "AMS", "departure_date": "2026-07-01"})
    assert r.status_code == 200
    n = len(r.json()["airports_in_radius"])
    assert n > 1
    assert f"dest=AMS radius=120 adults=1 airports={n} served={n - 1} skipped_destination=1 " in _summary_lines(log_stream)[-1]


def test_search_summary_line_on_the_destination_only_path(log_stream):
    """The one airport in reach is the destination: still one line, with
    nothing served and nothing searched."""
    from app import cache as cache_mod
    cache_mod._cache = None
    r = client.post("/api/search", json={"lat": 52.3676, "lon": 4.9041, "radius_minutes": 30,
                                         "destination": "AMS", "departure_date": "2026-07-01"})
    assert r.status_code == 200
    lines = _summary_lines(log_stream)
    assert len(lines) == 1
    assert ("search: dest=AMS radius=30 adults=1 airports=1 served=0 skipped_destination=1 limited=0 busy=0 failed=0 "
            "results=0 hidden=0 cached=0 handoff=provider:0 search:0 site:0 none:0 took=") in lines[0]


def test_search_summary_says_skipped_destination_zero_normally(log_stream):
    from app import cache as cache_mod
    cache_mod._cache = None
    client.post("/api/search", json=PAYLOAD)
    assert " skipped_destination=0 " in _summary_lines(log_stream)[-1]


def test_search_summary_says_skipped_destination_zero_when_nothing_is_in_range(log_stream):
    """Radius 15 from Amsterdam reaches no airport at all (AMS is 19 min):
    the origins are empty for THAT reason, so the line says
    skipped_destination=0 and the response field is None — not the
    destination-only case."""
    from app import cache as cache_mod
    cache_mod._cache = None
    r = client.post("/api/search", json={"lat": 52.3676, "lon": 4.9041, "radius_minutes": 15,
                                         "destination": "AMS", "departure_date": "2026-07-01"})
    assert r.status_code == 200
    assert r.json()["airports_in_radius"] == [] and r.json()["skipped_destination"] is None
    lines = _summary_lines(log_stream)
    assert len(lines) == 1
    assert "dest=AMS radius=15 adults=1 airports=0 served=0 skipped_destination=0 " in lines[0]
