"""Private-beta gate: env-switched HTTP Basic Auth.

Deployment (Render) gives the app a public URL before it is publicly
launched. Until launch, ``BETA_PASSWORD`` gates every route — pages and
/api/* alike — behind shared-credential Basic Auth:

    BETA_PASSWORD set + non-empty  ->  401 without valid credentials
    BETA_PASSWORD unset or ""      ->  fully open (development default)

Username comes from ``BETA_USER`` (default "beta"). Credentials compare via
``secrets.compare_digest`` on UTF-8 bytes so timing can't leak prefix matches
— bytes, because the str form raises TypeError on any non-ASCII character,
which turned an accented password (typed or configured) into a 500. While gated,
every response — including the 401 itself — carries
``X-Robots-Tag: noindex, nofollow`` so the beta URL never gets indexed.

One path is exempt: ``GET``/``HEAD /healthz`` — the host's health check
has no credentials and must answer while the gate is on. Exactly that
path and those methods; ``/healthz/``, ``/healthzz`` and a ``POST`` stay
gated. While gated, the exempt response still carries ``X-Robots-Tag``.

Env is read per-request, not at import: negligible cost, and tests can flip
the gate with monkeypatch. House convention applies to tests: set the var to
"" rather than deleting it, so ``load_dotenv()`` in a subprocess can't
resurrect a value from the .env file.
"""

from __future__ import annotations

import base64
import binascii
import os
import secrets

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

ROBOTS_HEADER = "noindex, nofollow"
HEALTH_PATH = "/healthz"


def _exempt(request: Request) -> bool:
    """The health check, and nothing else: exact path, GET or HEAD only."""
    return request.url.path == HEALTH_PATH and request.method in ("GET", "HEAD")


class BetaGateMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        password = os.environ.get("BETA_PASSWORD", "")
        if not password:
            return await call_next(request)  # gate off: current open behavior
        if _exempt(request):
            response = await call_next(request)
            response.headers["X-Robots-Tag"] = ROBOTS_HEADER   # gated deployment: still unindexed
            return response
        user = os.environ.get("BETA_USER") or "beta"
        if not _authorized(request, user, password):
            return Response(
                "Radius private beta — credentials required.",
                status_code=401,
                media_type="text/plain",
                headers={
                    "WWW-Authenticate": 'Basic realm="Radius private beta"',
                    "X-Robots-Tag": ROBOTS_HEADER,
                },
            )
        response = await call_next(request)
        response.headers["X-Robots-Tag"] = ROBOTS_HEADER
        return response


def _authorized(request: Request, user: str, password: str) -> bool:
    header = request.headers.get("Authorization", "")
    scheme, _, blob = header.partition(" ")
    if scheme.lower() != "basic" or not blob.strip():
        return False
    try:
        decoded = base64.b64decode(blob.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return False
    given_user, sep, given_pass = decoded.partition(":")
    if not sep:
        return False
    # compare both parts unconditionally — no early exit on username.
    user_ok = secrets.compare_digest(given_user.encode("utf-8"), user.encode("utf-8"))
    pass_ok = secrets.compare_digest(given_pass.encode("utf-8"), password.encode("utf-8"))
    return user_ok and pass_ok
