"""Fixtures for the UI smoke suite.

Boots the real app (uvicorn subprocess) in MOCK mode — all provider keys are
stripped from the child environment, honouring the house rule that no test
ever touches a live API. The browser tests then drive the served frontend
exactly as a user would.

Two servers, each started only if a test asks for it: ``app_server``
(APP_ENV=development, what almost every test uses) and ``demo_server``
(APP_ENV=demo, the public showcase's mode — tests_ui/test_demo.py).

Run with:  python -m pytest tests_ui/ -q
(The fast API suite stays `python -m pytest tests/ -q` — unchanged.)
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
import urllib.request

import pytest

from .seed import seed_home

PORT = 8765
BASE_URL = f"http://127.0.0.1:{PORT}"
DEMO_PORT = 8766
DEMO_URL = f"http://127.0.0.1:{DEMO_PORT}"


@contextlib.contextmanager
def _serve(port: int, app_env: str):
    """The real app on ``port`` in the given mode, for as long as the block runs."""
    base_url = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    # Set keys to EMPTY, don't delete them. The app's load_dotenv() reads the
    # .env FILE on boot and would re-add deleted keys — but dotenv never
    # overrides a variable that already exists, and an empty value is falsy,
    # so the providers fall back to mock. (Deleting the vars looked right and
    # passed here — where no .env file exists — then hit live APIs on any
    # machine that has one. Third environment-leak lesson: the file counts.)
    for key in ("DUFFEL_API_KEY", "KIWI_API_KEY", "ORS_API_KEY", "BETA_PASSWORD"):
        env[key] = ""
    # An explicit mode for the child server, whatever the parent shell
    # exports: production would refuse to start on the empty keys.
    env["APP_ENV"] = app_env

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(base_url, timeout=1) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.25)
        else:
            raise RuntimeError(f"app server ({app_env}) did not become ready on port {port}")
        yield base_url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="session")
def app_server():
    """The real app, on a test port, in mock mode, for the whole session."""
    with _serve(PORT, "development") as url:
        yield url


@pytest.fixture(scope="session")
def demo_server():
    """The real app in DEMO mode (APP_ENV=demo), on its own port."""
    with _serve(DEMO_PORT, "demo") as url:
        yield url


@pytest.fixture
def app_page(page, app_server):
    """A browser page with the app loaded, flights pinned to a FIXED date.

    The frontend defaults the date to today+30, and the mock provider seeds
    its flights from the date — so without pinning, results would change
    daily and assertions would rot. Determinism first.

    A RETURNING visitor (see seed.py): a first visit no longer searches.
    """
    seed_home(page)
    page.goto(app_server)
    page.fill("#date", "2026-09-01")
    page.wait_for_selector(".result", timeout=10000)
    return page
