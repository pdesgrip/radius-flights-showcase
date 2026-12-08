"""APP_ENV: the three explicit modes.

development (the default) is exactly what the app did before APP_ENV
existed: .env is read, missing keys mean the mock providers. production
reads no .env, REQUIRES DUFFEL_API_KEY and ORS_API_KEY at import (failing
fast with one line naming the variable, never a value), and never lets the
mock flight provider or the haversine geo provider be the CONFIGURED
providers — while the haversine FALLBACK on a live routing failure keeps
working, because that is runtime degradation, not configuration. demo (the
public showcase) is the opposite corner: no .env, no key required, and the
mock flight provider and the haversine estimator FORCED — a supplier key in
the environment changes nothing.

Import-time behaviour and .env handling are tested in SUBPROCESSES: an
in-process reload of app.config would hand app.main a second set of
provider functions and lie about caching. Each subprocess gets a copy of
the app package in a temporary directory, so load_dotenv() — which walks
up from the calling module's directory — finds the temporary .env there
and can never reach the repository's own .env. No test calls a live API.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.config import ConfigError
from app.flights.duffel import DuffelProvider
from app.flights.mock import MockFlightProvider
from app.geo.mock import HaversineEstimator
from app.geo.openrouteservice import OpenRouteServiceProvider

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def fresh_providers(monkeypatch):
    """Provider selection is lru_cached: clear before and after, and put
    the environment back the way the other tests expect it."""
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()
    yield
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()


# ---- validation (in-process, pure functions over os.environ) --------------

@pytest.mark.parametrize("raw,expected", [
    (None, "development"), ("", "development"), ("   ", "development"),
    ("development", "development"), ("Production", "production"),
    ("  PRODUCTION \n", "production"), ("demo", "demo"), (" Demo\t", "demo"),
])
def test_app_env_accepts_its_values_case_and_space_insensitively(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("APP_ENV", raising=False)
    else:
        monkeypatch.setenv("APP_ENV", raw)
    assert config.app_env() == expected


@pytest.mark.parametrize("bad", ["prod", "staging", "dev", "Production!", "0"])
def test_app_env_rejects_anything_else_naming_the_value_and_the_allowed_ones(monkeypatch, bad):
    monkeypatch.setenv("APP_ENV", bad)
    with pytest.raises(ConfigError) as info:
        config.app_env()
    message = str(info.value)
    assert repr(bad) in message and "'development'" in message and "'production'" in message
    assert "'demo'" in message


@pytest.mark.parametrize("duffel,ors,missing", [
    (None, "ors-key", "DUFFEL_API_KEY"),
    ("", "ors-key", "DUFFEL_API_KEY"),
    ("   ", "ors-key", "DUFFEL_API_KEY"),
    ("duffel-key", None, "ORS_API_KEY"),
    ("duffel-key", " \t", "ORS_API_KEY"),
])
def test_production_names_the_first_missing_or_blank_key_and_never_a_value(monkeypatch, duffel, ors, missing):
    for var, value in (("DUFFEL_API_KEY", duffel), ("ORS_API_KEY", ors)):
        if value is None:
            monkeypatch.delenv(var, raising=False)
        else:
            monkeypatch.setenv(var, value)
    with pytest.raises(ConfigError) as info:
        config.require_live_keys()
    message = str(info.value)
    assert missing in message and "APP_ENV=production" in message
    assert "duffel-key" not in message and "ors-key" not in message


def test_production_with_both_keys_passes_the_check(monkeypatch):
    monkeypatch.setenv("DUFFEL_API_KEY", "duffel-key")
    monkeypatch.setenv("ORS_API_KEY", "ors-key")
    config.require_live_keys()                                  # no raise


# ---- provider selection (in-process; the module-level APP_ENV patched) -----

def test_development_without_keys_serves_the_mock_providers(monkeypatch, fresh_providers):
    monkeypatch.setattr(config, "APP_ENV", "development")
    for var in ("DUFFEL_API_KEY", "KIWI_API_KEY", "ORS_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    (flights,) = config.flight_providers()
    assert isinstance(flights, MockFlightProvider)
    assert isinstance(config.geo_provider(), HaversineEstimator)


def test_production_with_keys_configures_the_live_providers(monkeypatch, fresh_providers):
    monkeypatch.setattr(config, "APP_ENV", "production")
    monkeypatch.setenv("DUFFEL_API_KEY", " duffel-key ")
    monkeypatch.setenv("ORS_API_KEY", "ors-key")
    monkeypatch.delenv("KIWI_API_KEY", raising=False)
    (flights,) = config.flight_providers()
    assert isinstance(flights, DuffelProvider)                 # constructed, no call made
    assert isinstance(config.geo_provider(), OpenRouteServiceProvider)


def test_production_never_configures_the_mock_or_haversine_provider(monkeypatch, fresh_providers):
    """The import-time check normally makes this unreachable; the rule holds
    even if the environment changes underneath a running process."""
    monkeypatch.setattr(config, "APP_ENV", "production")
    monkeypatch.setenv("DUFFEL_API_KEY", "")
    monkeypatch.setenv("ORS_API_KEY", "")
    with pytest.raises(ConfigError, match="DUFFEL_API_KEY"):
        config.flight_providers()
    with pytest.raises(ConfigError, match="ORS_API_KEY"):
        config.geo_provider()


def test_the_haversine_fallback_still_works_in_production(monkeypatch):
    """Live routing fails at runtime under APP_ENV=production: the search
    still answers, on straight-line estimates, and says so — degradation,
    not configuration. The mock flight provider is patched in only because
    no test may call a live API."""
    from app import main as main_mod

    class ExplodingGeo:
        async def drive_times(self, lat, lon, airports):
            raise RuntimeError("ORS down")

    monkeypatch.setattr(config, "APP_ENV", "production")
    monkeypatch.setattr("app.main.geo_provider", lambda: ExplodingGeo())
    monkeypatch.setattr("app.main.flight_providers", lambda: (MockFlightProvider(),))
    monkeypatch.setenv("BETA_PASSWORD", "")
    client = TestClient(main_mod.app)
    r = client.post("/api/search", json={
        "lat": 52.3127, "lon": 6.9291, "radius_minutes": 120, "destination": "ARN",
        "departure_date": "2026-09-01", "return_date": None, "trip_days": 4,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["drive_times_estimated"] is True
    assert body["results"], "the fallback must still produce a comparison"


def test_demo_forces_the_mock_and_haversine_providers_whatever_keys_are_set(monkeypatch, fresh_providers):
    """The demo never talks to a supplier: with all three keys in the
    environment the providers are still the mock and the estimator — and
    the mock ALONE, not stacked under a live one."""
    monkeypatch.setattr(config, "APP_ENV", "demo")
    monkeypatch.setenv("DUFFEL_API_KEY", "dummy-duffel")
    monkeypatch.setenv("KIWI_API_KEY", "dummy-kiwi")
    monkeypatch.setenv("ORS_API_KEY", "dummy-ors")
    providers = config.flight_providers()
    assert len(providers) == 1 and isinstance(providers[0], MockFlightProvider)
    assert isinstance(config.geo_provider(), HaversineEstimator)
    assert config.is_demo() is True


def test_demo_without_keys_serves_the_same_providers(monkeypatch, fresh_providers):
    monkeypatch.setattr(config, "APP_ENV", "demo")
    for var in ("DUFFEL_API_KEY", "KIWI_API_KEY", "ORS_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    (flights,) = config.flight_providers()
    assert isinstance(flights, MockFlightProvider)
    assert isinstance(config.geo_provider(), HaversineEstimator)


@pytest.mark.parametrize("mode", ["development", "production"])
def test_only_demo_is_the_demo(monkeypatch, mode):
    monkeypatch.setattr(config, "APP_ENV", mode)
    assert config.is_demo() is False


# ---- import time and .env, in subprocesses --------------------------------

def _boot(tmp_path: Path, env: dict[str, str], dotenv: str | None, code: str) -> subprocess.CompletedProcess:
    """Import app.config from a COPY of the app package in tmp_path, with
    exactly `env` on top of a scrubbed environment and, optionally, a .env
    next to the copy — the file load_dotenv() would find from there."""
    shutil.copytree(REPO / "app", tmp_path / "app", ignore=shutil.ignore_patterns("__pycache__", "static"))
    if dotenv is not None:
        (tmp_path / ".env").write_text(dotenv)
    clean = {k: v for k, v in os.environ.items()
             if k not in ("APP_ENV", "DUFFEL_API_KEY", "KIWI_API_KEY", "ORS_API_KEY")}
    clean.update(env)
    return subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=clean,
                          capture_output=True, text=True, timeout=60)


DUMMY_DOTENV = "DUFFEL_API_KEY=dotenv-duffel-value\nORS_API_KEY=dotenv-ors-value\n"


def test_production_fails_at_import_without_keys_and_ignores_a_dotenv(tmp_path):
    """3b (i): production, no keys injected, a .env with keys right there —
    startup fails naming the missing variable. The file is never read, and
    the message carries no value."""
    r = _boot(tmp_path, {"APP_ENV": "production"}, DUMMY_DOTENV, "import app.config")
    assert r.returncode != 0
    assert "ConfigError" in r.stderr and "DUFFEL_API_KEY" in r.stderr
    assert "dotenv-duffel-value" not in r.stderr and "dotenv-ors-value" not in r.stderr


def test_production_fails_at_import_when_only_one_key_is_set(tmp_path):
    r = _boot(tmp_path, {"APP_ENV": "production", "DUFFEL_API_KEY": "k"}, None, "import app.config")
    assert r.returncode != 0 and "ORS_API_KEY" in r.stderr


def test_production_with_both_keys_starts_and_reads_no_dotenv(tmp_path):
    r = _boot(tmp_path, {"APP_ENV": "production", "DUFFEL_API_KEY": "env-duffel", "ORS_API_KEY": "env-ors"},
              "DUFFEL_API_KEY=dotenv-duffel-value\nKIWI_API_KEY=dotenv-kiwi\n",
              "import os, app.config as c; print(c.APP_ENV, os.environ['DUFFEL_API_KEY'], os.environ.get('KIWI_API_KEY', '<unset>'))")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["production", "env-duffel", "<unset>"]   # the .env's values never arrived


def test_development_reads_the_dotenv_and_starts(tmp_path):
    """3b (ii): development, the same .env — startup succeeds and the keys
    come from the file, exactly as before APP_ENV existed."""
    r = _boot(tmp_path, {"APP_ENV": "development"}, DUMMY_DOTENV,
              "import os, app.config as c; print(c.APP_ENV, os.environ['DUFFEL_API_KEY'], os.environ['ORS_API_KEY'])")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["development", "dotenv-duffel-value", "dotenv-ors-value"]


def test_unset_app_env_is_development(tmp_path):
    r = _boot(tmp_path, {}, None, "import app.config as c; print(c.APP_ENV)")
    assert r.returncode == 0 and r.stdout.strip() == "development"


def test_an_unknown_app_env_fails_at_import_naming_it(tmp_path):
    r = _boot(tmp_path, {"APP_ENV": "staging", "DUFFEL_API_KEY": "k", "ORS_API_KEY": "k"}, None, "import app.config")
    assert r.returncode != 0
    assert "ConfigError" in r.stderr and "'staging'" in r.stderr and "'development'" in r.stderr and "'production'" in r.stderr


# ---- APP_ENV is a host/process setting, never a .env setting (G2) --------

def test_a_dotenv_declaring_a_different_app_env_stops_startup(tmp_path):
    """No process APP_ENV (so: development), a .env that says production —
    the file is read for keys, but the mode was decided before it, and a
    silent development run with a .env claiming production is exactly the
    lie to refuse. Startup fails naming the conflict."""
    r = _boot(tmp_path, {}, "APP_ENV=production\n" + DUMMY_DOTENV, "import app.config")
    assert r.returncode != 0
    assert "ConfigError" in r.stderr
    assert "APP_ENV in .env is ignored — set it in the process environment" in r.stderr
    assert "'production'" in r.stderr and "'development'" in r.stderr


def test_a_dotenv_without_app_env_behaves_as_before(tmp_path):
    r = _boot(tmp_path, {}, DUMMY_DOTENV,
              "import os, app.config as c; print(c.APP_ENV, os.environ['DUFFEL_API_KEY'])")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["development", "dotenv-duffel-value"]


def test_a_dotenv_agreeing_with_the_effective_mode_is_tolerated(tmp_path):
    """The rule is about disagreement: a .env that says development while
    the process runs as development changes nothing and is let through."""
    r = _boot(tmp_path, {}, "APP_ENV=development\n" + DUMMY_DOTENV,
              "import os, app.config as c; print(c.APP_ENV, os.environ['ORS_API_KEY'])")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["development", "dotenv-ors-value"]


# ---- demo: no .env, no keys, no live provider -----------------------------

PROVIDERS = ("import os, app.config as c; fp = c.flight_providers(); "
             "print(c.APP_ENV, len(fp), type(fp[0]).__name__, type(c.geo_provider()).__name__, "
             "os.environ.get('DUFFEL_API_KEY', '<unset>'), os.environ.get('ORS_API_KEY', '<unset>'))")


def test_demo_boots_without_keys_on_the_mock_providers(tmp_path):
    """A container started with nothing but APP_ENV=demo: it starts, and
    what it serves is the mock flight provider and the estimator."""
    r = _boot(tmp_path, {"APP_ENV": "demo"}, None, PROVIDERS)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["demo", "1", "MockFlightProvider", "HaversineEstimator", "<unset>", "<unset>"]


def test_demo_refuses_to_read_a_dotenv(tmp_path):
    """A .env with keys right next to the app — and one that even declares
    a DIFFERENT APP_ENV, which stops a development start: in demo the file
    is not opened, so its keys never arrive and its APP_ENV stops nothing."""
    r = _boot(tmp_path, {"APP_ENV": "demo"}, "APP_ENV=production\n" + DUMMY_DOTENV + "KIWI_API_KEY=dotenv-kiwi\n",
              PROVIDERS)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["demo", "1", "MockFlightProvider", "HaversineEstimator", "<unset>", "<unset>"]
    assert "dotenv-" not in r.stdout + r.stderr


def test_demo_forces_the_mock_providers_with_dummy_keys_in_the_environment(tmp_path):
    """All three supplier keys injected by the host: still the mock and the
    estimator. The keys stay where they are — unused."""
    r = _boot(tmp_path, {"APP_ENV": "demo", "DUFFEL_API_KEY": "dummy-duffel", "KIWI_API_KEY": "dummy-kiwi",
                         "ORS_API_KEY": "dummy-ors"}, None, PROVIDERS)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["demo", "1", "MockFlightProvider", "HaversineEstimator", "dummy-duffel", "dummy-ors"]
