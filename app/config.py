"""Configuration and provider wiring.

The whole "swappable provider" promise lives here. Environment variables
decide whether the app runs on mock data or live APIs:

    DUFFEL_API_KEY -> live flight fares via Duffel
    KIWI_API_KEY   -> live flight data via Kiwi Tequila (if/when you qualify)
    ORS_API_KEY    -> real drive times via Openrouteservice

Flight providers are returned as a LIST. With no keys set, that list is just
the mock provider. As you add real sources, they stack — appending a second
flight source (e.g. a Ryanair feed later) is a one-line change here, and the
aggregator fans out across all of them automatically.

APP_ENV makes the mode explicit — "development" (the default: .env is read,
missing keys mean mocks, nothing behaves differently from before it existed),
"production" (the host: .env is NOT read — the host injects the environment
and a stray file must never be — and DUFFEL_API_KEY and ORS_API_KEY are
REQUIRED, checked once at import so a misconfigured deploy fails at startup
with one line naming the variable, never silently on mock data) or "demo"
(the public showcase: .env is NOT read, NO key is required and none is
used — the mock flight provider and the haversine estimator are the
providers whatever the environment holds, and the page says so in a
banner). The haversine FALLBACK on a live routing failure is runtime
degradation, not configuration, and stays in every mode.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values, find_dotenv, load_dotenv

from .flights.base import FlightProvider
from .flights.duffel import DuffelProvider
from .flights.kiwi import KiwiProvider
from .flights.mock import MockFlightProvider
from .geo.base import GeoProvider
from .geo.mock import HaversineEstimator
from .geo.openrouteservice import OpenRouteServiceProvider
from .schemas import Airport

class ConfigError(RuntimeError):
    """A deployment that cannot run as configured. Raised at import, so the
    process never starts half-configured; the message names variables,
    never their values."""


ENVIRONMENTS = ("development", "production", "demo")
LIVE_KEYS = ("DUFFEL_API_KEY", "ORS_API_KEY")   # required in production


def app_env() -> str:
    """APP_ENV, validated: exactly one of ENVIRONMENTS after strip/lower;
    unset or blank means development."""
    raw = os.environ.get("APP_ENV", "")
    value = raw.strip().lower() or "development"
    if value not in ENVIRONMENTS:
        raise ConfigError(
            f"APP_ENV={raw.strip()!r} is not a known environment; "
            f"use one of {', '.join(repr(e) for e in ENVIRONMENTS)}"
        )
    return value


def require_live_keys() -> None:
    """Production needs its live providers configured. Empty or whitespace-
    only counts as missing. The first missing variable is named — the
    variable, never a value."""
    for var in LIVE_KEYS:
        if not os.environ.get(var, "").strip():
            raise ConfigError(
                f"APP_ENV=production requires {var} to be set "
                f"(the mock flight provider and the haversine geo provider are not allowed in production)"
            )


def reject_app_env_in_dotenv(dotenv_path: str, effective: str) -> None:
    """APP_ENV is a host/process setting, never a .env setting: the mode is
    decided BEFORE the file is read, so a value in the file could only ever
    disagree silently. A .env that declares a different APP_ENV stops
    startup, naming the conflict."""
    declared = (dotenv_values(dotenv_path).get("APP_ENV") or "").strip().lower()
    if declared and declared != effective:
        raise ConfigError(
            f"APP_ENV in .env is ignored — set it in the process environment: "
            f".env declares {declared!r} while the process runs as {effective!r}"
        )


APP_ENV = app_env()
if APP_ENV == "production":
    require_live_keys()          # fail fast, at import — and never read a .env file
elif APP_ENV == "demo":
    pass                         # no .env, no keys: the demo cannot be switched to a live supplier
else:
    _dotenv_path = find_dotenv()   # the file load_dotenv() reads: walks up from this module's directory
    load_dotenv(_dotenv_path)      # development: keys from .env, if there is one
    if _dotenv_path:
        reject_app_env_in_dotenv(_dotenv_path, APP_ENV)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def is_demo() -> bool:
    """Whether this process is the demo: fictional fares, straight-line
    drive times, and a page that says so. Read at call time."""
    return APP_ENV == "demo"


@lru_cache
def load_airports() -> list[Airport]:
    with open(DATA_DIR / "airports.json", encoding="utf-8") as f:
        return [Airport(**a) for a in json.load(f)]


@lru_cache
def flight_providers() -> tuple[FlightProvider, ...]:
    """The active flight sources, in priority order. Tuple so it's hashable
    and cacheable. Append new providers here to add coverage."""
    if APP_ENV == "demo":
        # Forced, not a fallback: a supplier key in the environment changes
        # nothing — the demo never makes a supplier call.
        return (MockFlightProvider(),)
    providers: list[FlightProvider] = []
    if os.environ.get("DUFFEL_API_KEY", "").strip():
        providers.append(DuffelProvider(os.environ["DUFFEL_API_KEY"].strip()))
    if os.environ.get("KIWI_API_KEY", "").strip():
        providers.append(KiwiProvider(os.environ["KIWI_API_KEY"].strip()))
    # Future: if os.environ.get("RYANAIR_API_KEY"): providers.append(RyanairProvider(...))
    if not providers:
        if APP_ENV == "production":
            # Unreachable after the import-time check unless the environment
            # changed underneath the process; the rule holds regardless.
            raise ConfigError("APP_ENV=production requires DUFFEL_API_KEY to be set; the mock flight provider is not allowed in production")
        providers.append(MockFlightProvider())
    return tuple(providers)


@lru_cache
def geo_provider() -> GeoProvider:
    """The CONFIGURED geo provider. The haversine estimator is the mock in
    development and, in both modes, the runtime fallback main.py uses when
    live routing fails — but it is never the configured provider in
    production. In demo it is ALWAYS the provider, key or no key."""
    if APP_ENV == "demo":
        return HaversineEstimator()
    key = os.environ.get("ORS_API_KEY", "").strip()
    if key:
        return OpenRouteServiceProvider(key)
    if APP_ENV == "production":
        raise ConfigError("APP_ENV=production requires ORS_API_KEY to be set; the haversine geo provider is not allowed in production")
    return HaversineEstimator()
