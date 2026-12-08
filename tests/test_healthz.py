"""The ungated health check (Batch L).

GET and HEAD /healthz answer 200 with no credentials, no provider, no cache
and no I/O — so the host's checker gets a true answer in milliseconds even
with the flight quota exhausted — while everything else, and every other
spelling of the path, stays behind the beta gate.
"""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.security_headers import SECURITY_HEADERS

client = TestClient(app)

SEARCH = {"lat": 52.3127, "lon": 6.9291, "radius_minutes": 120, "destination": "ARN",
          "departure_date": "2026-07-01"}


@pytest.fixture(autouse=True)
def gate_on(monkeypatch):
    """Every test runs behind the gate; the open case is tested explicitly."""
    monkeypatch.setenv("BETA_PASSWORD", "sesame")
    monkeypatch.setenv("BETA_USER", "")


def test_healthz_get_is_open_while_the_rest_stays_gated():
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"status": "ok", "version": app.version}
    assert client.get("/").status_code == 401                          # the page
    assert client.post("/api/search", json=SEARCH).status_code == 401  # the API


def test_healthz_head_is_open_and_empty():
    r = client.head("/healthz")
    assert r.status_code == 200
    assert r.content == b""


def test_healthz_exemption_is_exactly_that_path_and_those_methods():
    assert client.post("/healthz").status_code == 401     # POST is not exempt
    assert client.get("/healthz/").status_code == 401     # nor a trailing slash
    assert client.get("/healthzz").status_code == 401     # nor a longer path


def test_healthz_keeps_the_security_headers_and_stays_unindexed(monkeypatch):
    r = client.get("/healthz")
    for name, value in SECURITY_HEADERS.items():
        assert r.headers.get(name) == value, name
    assert r.headers["X-Robots-Tag"] == "noindex, nofollow"           # a gated deployment stays unindexed
    monkeypatch.setenv("BETA_PASSWORD", "")                            # gate off: open app, indexable
    r = client.get("/healthz")
    assert r.status_code == 200 and "X-Robots-Tag" not in r.headers


def test_healthz_touches_no_provider_and_no_cache(monkeypatch):
    """Monkeypatch every slow dependency to blow up: the check must not
    notice. A quota-exhausted or provider-down app is still a live app."""
    def boom(*a, **kw):
        raise AssertionError("/healthz must not touch this")
    monkeypatch.setattr("app.main.flight_providers", boom)
    monkeypatch.setattr("app.main.geo_provider", boom)
    monkeypatch.setattr("app.cache.get_cache", boom)
    monkeypatch.setattr("app.cached_lookups.get_cache", boom)
    assert client.get("/healthz").status_code == 200
    assert client.head("/healthz").status_code == 200
    monkeypatch.setenv("BETA_PASSWORD", "")
    assert client.get("/healthz").json()["status"] == "ok"
