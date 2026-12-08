"""Demo mode as the page meets it: the mark on the page and the `demo` flag.

APP_ENV=demo is the public showcase — fictional fares from the mock flight
provider, straight-line drive times from the estimator, and a page that
says so. The page never decides that for itself: it shows its banner only
when the server tells it — by serving index.html with ``data-demo="true"``
on its <html> element (so the page knows before it has asked anything), and
by the ``demo`` flag on every search response. (What the mode does to the
provider wiring and to .env is in tests/test_config.py.) No network.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.main import app

INDEX = (Path(__file__).resolve().parent.parent / "app" / "static" / "index.html").read_bytes()
MARK = b'data-demo="true"'
AMSTERDAM = {"lat": 52.3676, "lon": 4.9041}          # "Amsterdam, NL" in the offline town table
SEARCH = {**AMSTERDAM, "radius_minutes": 120, "destination": "ARN",
          "departure_date": "2026-09-01", "return_date": None, "trip_days": 4}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("BETA_PASSWORD", "")           # the gate off, as in a demo container
    return TestClient(app)


@pytest.fixture
def demo(monkeypatch):
    """The process as APP_ENV=demo would make it. Provider selection is
    cached, so it is cleared on the way in and on the way out."""
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()
    monkeypatch.setattr(config, "APP_ENV", "demo")
    yield
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()


@pytest.mark.parametrize("path", ["/", "/index.html"])
def test_the_page_is_served_as_the_file_is_outside_demo_mode(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert r.content == INDEX                         # byte for byte: nothing is added
    assert MARK not in r.content


@pytest.mark.parametrize("path", ["/", "/index.html"])
def test_the_page_is_marked_in_demo_mode_and_is_otherwise_the_same_page(client, demo, path):
    r = client.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-cache"   # never kept for a server that is not the demo
    assert r.content.count(MARK) == 1
    assert b'<html lang="en" data-demo="true">' in r.content
    assert r.content.replace(b' data-demo="true"', b"", 1) == INDEX   # the one attribute is the whole difference
    assert "Content-Security-Policy" in r.headers     # still behind the security headers


def test_only_the_page_is_touched_in_demo_mode(client, demo):
    """The script and the stylesheet go out exactly as they are on disk, and
    a missing file is still a 404."""
    static = Path(__file__).resolve().parent.parent / "app" / "static"
    assert client.get("/app.js").content == (static / "app.js").read_bytes()
    assert client.get("/styles.css").content == (static / "styles.css").read_bytes()
    assert client.get("/no-such-file.html").status_code == 404


def test_the_page_carries_the_demo_furniture_hidden_until_told():
    """The banner, the footer line and the "Try Amsterdam" row are in the
    markup, each hidden: showing them is the script's job, on the server's
    word."""
    page = INDEX.decode("utf-8")
    banner = "Demo — fictional fares and estimated drive times. Nothing here is a real price."
    assert page.count(banner) == 2                    # the banner and the footer line
    for element in ('id="demoBanner" role="note" hidden', 'id="demoFooter" hidden', 'id="demoTry" hidden'):
        assert element in page, element


def test_a_search_outside_demo_mode_is_not_marked_demo(client):
    body = client.post("/api/search", json=SEARCH).json()
    assert body["demo"] is False


def test_a_demo_search_from_amsterdam_is_marked_and_is_all_mock(client, demo, monkeypatch):
    """A visitor's search: from Amsterdam, no keys anywhere — and, to prove
    the point, dummy supplier keys in the environment that must change
    nothing. Fictional fares, estimated drive times, and a flag saying so."""
    for var in ("DUFFEL_API_KEY", "KIWI_API_KEY", "ORS_API_KEY"):
        monkeypatch.setenv(var, "dummy-key")
    r = client.post("/api/search", json=SEARCH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["demo"] is True
    assert body["provider"] == "mock"
    assert body["drive_times_estimated"] is True
    assert body["results"], "the demo must show a comparison"
    assert "AMS" in [a["airport"]["iata"] for a in body["airports_in_radius"]]
    assert {x["flight"]["source"] for x in body["results"]} == {"mock"}
    # the mock's hand-off goes to the reserved example domain, never to a seller
    urls = [x["handoff"]["url"] for x in body["results"] if x["handoff"]]
    assert urls and all(u.startswith("https://example.com/") for u in urls)


def test_a_demo_search_with_no_airport_in_reach_is_marked_too(client, demo):
    """The empty-radius answer is built on its own path: it carries the flag
    as well, so the banner never depends on there being results."""
    body = client.post("/api/search", json={**SEARCH, "lat": 0.0, "lon": -30.0}).json()   # mid-Atlantic
    assert body["results"] == [] and body["airports_in_radius"] == []
    assert body["demo"] is True


def test_the_demo_town_is_in_the_offline_table(client, demo):
    """"Try Amsterdam" asks /api/geocode for the town and takes the first
    answer — it has to be there, with the coordinates this file searches from."""
    first = client.get("/api/geocode", params={"q": "Amsterdam"}).json()[0]
    assert first == {"name": "Amsterdam, NL", **AMSTERDAM}


def test_the_beta_gate_stays_optional_in_demo_mode(demo, monkeypatch):
    """BETA_PASSWORD unset = open (the cases above). Set, the demo is gated
    like any other deployment — the page included, /healthz never."""
    monkeypatch.setenv("BETA_PASSWORD", "let-me-in")
    gated = TestClient(app)
    assert gated.get("/").status_code == 401
    assert gated.get("/healthz").status_code == 200
    assert MARK in gated.get("/", auth=("beta", "let-me-in")).content
