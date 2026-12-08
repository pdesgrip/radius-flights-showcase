"""Browser security headers on every response, and the CORS wildcard gone.

The page is same-origin, so the API needs no CORS; what it needs is a
Content-Security-Policy that permits exactly what the frontend does (own
script, inline style attributes for the score bars, Google Fonts) and the
usual no-sniff / no-frame / referrer trio. The Playwright suite proves the
CSP breaks nothing; this file proves the headers are there at all.
"""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.security_headers import CONTENT_SECURITY_POLICY, SECURITY_HEADERS

client = TestClient(app)


@pytest.fixture(autouse=True)
def open_gate(monkeypatch):
    monkeypatch.setenv("BETA_PASSWORD", "")


def _directives(csp: str) -> dict[str, str]:
    out = {}
    for part in csp.split(";"):
        name, _, value = part.strip().partition(" ")
        out[name] = value
    return out


@pytest.mark.parametrize("path", ["/", "/api/airports?q=stock", "/styles.css"])
def test_every_response_carries_the_headers(path):
    r = client.get(path)
    assert r.status_code == 200
    for name, value in SECURITY_HEADERS.items():
        assert r.headers.get(name) == value, name


def test_gate_401_carries_the_headers_too(monkeypatch):
    """Headers wrap the gate (outermost), so even the refusal is covered."""
    monkeypatch.setenv("BETA_PASSWORD", "sesame")
    r = client.get("/")
    assert r.status_code == 401
    assert r.headers["Content-Security-Policy"] == CONTENT_SECURITY_POLICY
    assert r.headers["X-Robots-Tag"] == "noindex, nofollow"   # the gate's own header survives


def test_csp_shape():
    d = _directives(CONTENT_SECURITY_POLICY)
    assert d["script-src"] == "'self'"                      # never inline script
    assert "'unsafe-inline'" in d["style-src"]              # score-bar widths (deliberate)
    assert "https://fonts.googleapis.com" in d["style-src"]  # until fonts are self-hosted
    assert "https://fonts.gstatic.com" in d["font-src"]
    assert d["connect-src"] == "'self'"                     # /api/* only
    assert d["frame-ancestors"] == "'none'"
    assert d["object-src"] == "'none'"
    assert "upgrade-insecure-requests" not in d              # would break http LAN testing


def test_cors_wildcard_is_gone():
    """A cross-origin caller gets no CORS grant: no allow-origin on a plain
    request, and a preflight is simply an unsupported method."""
    r = client.get("/api/airports?q=stock", headers={"Origin": "https://evil.example"})
    assert r.status_code == 200
    assert "access-control-allow-origin" not in r.headers
    pre = client.options("/api/search", headers={
        "Origin": "https://evil.example",
        "Access-Control-Request-Method": "POST",
    })
    assert pre.status_code == 405
    assert "access-control-allow-origin" not in pre.headers
