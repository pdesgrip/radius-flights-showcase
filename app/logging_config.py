"""Logging for the "radius" logger family — the one place it is configured.

Nothing used to configure logging at all: the root logger sat at WARNING
with no handler, so every ``logger.info()`` from ``radius.*`` was dropped
and the host (Render) showed only uvicorn's access lines plus WARNING and
ERROR records. This module gives the family ONE stderr handler, a level
from ``LOG_LEVEL`` (default INFO) and a compact single-line format — no
timestamps, the host adds its own.

What it deliberately does not do: touch the root logger or uvicorn's
loggers' handlers and format (they keep their own configuration), or let
``radius`` records propagate — a root handler added later by anyone would
otherwise print every line twice. The handler is tagged, so calling
``configure_logging()`` again (``--reload``, a test, an ``importlib.reload``
of ``app.main``) replaces it instead of stacking a second one.

The one thing it does to uvicorn: a filter on ``uvicorn.access`` that
strips the query string from the request target in the access line.
``/api/reverse?lat=…&lon=…`` and ``/api/geocode?q=…`` carry the user's
position or place name there; the path, the method, the status and the
client address stay exactly as uvicorn prints them. (The client address is
the deferred GDPR logging decision — gate-off.)
"""

from __future__ import annotations

import logging
import os
import sys
from typing import TextIO

LOGGER_NAME = "radius"
HANDLER_NAME = "radius-stderr"          # the tag that makes reconfiguration idempotent
ACCESS_LOGGER_NAME = "uvicorn.access"
ACCESS_FILTER_TAG = "radius-access-privacy"
DEFAULT_LEVEL = "INFO"
LOG_FORMAT = "%(levelname)s %(name)s: %(message)s"

# Explicit, not getattr(logging, name): LOG_LEVEL is user input.
_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


class StripQueryString(logging.Filter):
    """uvicorn's access record is ``'%s - "%s %s HTTP/%s" %d'`` with args
    (client_addr, method, full_path, http_version, status_code) — its own
    AccessFormatter reads the same tuple. Rewrite the third arg to the path
    before "?"; anything else passes through untouched. Never drops a record."""
    tag = ACCESS_FILTER_TAG   # not ``name``: logging.Filter uses that for logger-name matching

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            record.args = args[:2] + (args[2].split("?", 1)[0],) + args[3:]
        return True


def _install_access_filter() -> None:
    access = logging.getLogger(ACCESS_LOGGER_NAME)
    for existing in list(access.filters):
        if getattr(existing, "tag", None) == ACCESS_FILTER_TAG:
            access.removeFilter(existing)
    access.addFilter(StripQueryString())


def configure_logging(stream: TextIO | None = None) -> logging.Logger:
    """Configure the ``radius`` logger family and return it, and put the
    query-string filter on ``uvicorn.access``. Idempotent: exactly one
    tagged handler and one tagged filter afterwards, however often it is
    called. ``stream`` defaults to the current ``sys.stderr``; tests inject
    a StringIO to read the formatted output back."""
    _install_access_filter()
    log = logging.getLogger(LOGGER_NAME)
    for existing in list(log.handlers):
        if existing.name == HANDLER_NAME:
            log.removeHandler(existing)
            existing.close()
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.name = HANDLER_NAME
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    log.addHandler(handler)
    log.propagate = False

    raw = os.environ.get("LOG_LEVEL", "").strip()
    level = _LEVELS.get(raw.upper()) if raw else _LEVELS[DEFAULT_LEVEL]
    log.setLevel(level if level is not None else _LEVELS[DEFAULT_LEVEL])
    if raw and level is None:
        # Said once, through the family's own handler, so it reaches the host.
        log.warning("LOG_LEVEL=%r is not a level name (DEBUG, INFO, WARNING, ERROR, CRITICAL) — using INFO", raw)
    return log
