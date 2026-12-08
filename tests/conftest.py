"""Shared fixtures for the API suite.

The "radius" logger family does not propagate (app/logging_config.py: its
own stderr handler, so a root handler could never double a line). pytest's
``caplog`` captures through a ROOT-logger handler; pytest >= 9 also attaches
it to non-propagating loggers, but pytest 8 — the floor in requirements.txt
— does not, and every log assertion in this suite would go blind there.
For the duration of each test, propagation is switched back on, which
works on both: records reach the root handler, and pytest 9's per-phase
handler, seeing a propagating logger, attaches to root only — nothing is
captured twice. The logging tests that assert on the production setting
call ``configure_logging()`` themselves, which turns propagation off again.

The suite runs in DEVELOPMENT mode whatever the parent shell exports: APP_ENV
is pinned below before anything imports app.* (pytest imports this conftest
first), so a shell with APP_ENV=production still collects and passes. The
production-mode tests (tests/test_config.py) use isolated subprocesses with
their own environment and are unaffected.
"""

import os

os.environ["APP_ENV"] = "development"   # before any app.* import; see the docstring

import logging

import pytest


@pytest.fixture(autouse=True)
def radius_logs_reach_caplog():
    log = logging.getLogger("radius")
    before = log.propagate
    log.propagate = True
    yield
    log.propagate = before
