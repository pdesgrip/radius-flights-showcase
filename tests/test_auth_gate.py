"""The private-beta gate: BETA_PASSWORD flips the whole app between fully
open and Basic-Auth-locked (see app/auth.py).

House convention: fixtures set env vars to "" (empty), never delete them —
a deleted var can be resurrected from the .env file by load_dotenv() in a
subprocess, and an empty value is falsy either way.
"""

import base64

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def open_gate_baseline(monkeypatch):
    """Every test starts from a known-open gate; tests lock it explicitly."""
    monkeypatch.setenv("BETA_PASSWORD", "")
    monkeypatch.setenv("BETA_USER", "")


def _basic(user: str, pw: str) -> dict:
    token = base64.b64encode(f"{user}:{pw}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


# /api/airports serves from the bundled destinations table — no flight or
# geo provider in the path, so these tests stay offline by construction.
PROBE = "/api/airports?q=stock"


def test_gate_off_when_var_empty():
    r = client.get(PROBE)
    assert r.status_code == 200
    assert "X-Robots-Tag" not in r.headers   # open app is indexable


def test_gate_on_requires_credentials(monkeypatch):
    monkeypatch.setenv("BETA_PASSWORD", "sesame")
    r = client.get(PROBE)
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"].startswith("Basic")
    # Even the refusal is unindexable.
    assert r.headers["X-Robots-Tag"] == "noindex, nofollow"


def test_gate_on_wrong_password_rejected(monkeypatch):
    monkeypatch.setenv("BETA_PASSWORD", "sesame")
    assert client.get(PROBE, headers=_basic("beta", "wrong")).status_code == 401


def test_gate_on_garbage_auth_header_rejected(monkeypatch):
    monkeypatch.setenv("BETA_PASSWORD", "sesame")
    r = client.get(PROBE, headers={"Authorization": "Basic not-base64!!"})
    assert r.status_code == 401


def test_gate_on_correct_credentials_pass(monkeypatch):
    monkeypatch.setenv("BETA_PASSWORD", "sesame")
    r = client.get(PROBE, headers=_basic("beta", "sesame"))   # default user
    assert r.status_code == 200
    assert r.headers["X-Robots-Tag"] == "noindex, nofollow"   # gated = unindexed


def test_custom_beta_user(monkeypatch):
    monkeypatch.setenv("BETA_PASSWORD", "sesame")
    monkeypatch.setenv("BETA_USER", "paul")
    assert client.get(PROBE, headers=_basic("beta", "sesame")).status_code == 401
    assert client.get(PROBE, headers=_basic("paul", "sesame")).status_code == 200


def test_static_page_gated_too(monkeypatch):
    """The gate covers the mounted frontend, not just /api/*."""
    monkeypatch.setenv("BETA_PASSWORD", "sesame")
    assert client.get("/").status_code == 401
    assert client.get("/", headers=_basic("beta", "sesame")).status_code == 200


def test_non_ascii_credentials_compare_instead_of_crashing(monkeypatch):
    """secrets.compare_digest on str raises TypeError for any non-ASCII
    character — so an accented password, typed OR configured, used to turn
    into a 500. Bytes compare; the answer is a real 200/401 either way."""
    monkeypatch.setenv("BETA_PASSWORD", "sésame")
    assert client.get(PROBE, headers=_basic("beta", "sésame")).status_code == 200
    assert client.get(PROBE, headers=_basic("beta", "sesame")).status_code == 401
    # ASCII password, non-ASCII guess: a plain refusal, never a crash.
    monkeypatch.setenv("BETA_PASSWORD", "sesame")
    assert client.get(PROBE, headers=_basic("beta", "sésame")).status_code == 401
