"""What decides which parts of a supplier's response may reach a repository.

The project's capture scripts call a supplier's API a handful of times and
turn the answers into test fixtures. Those scripts, and the fixtures they
wrote, are not part of this repository: a supplier's response is the
supplier's data. What IS here is the part worth reading — the four small
functions every capture went through before a byte was written:

    sanitise          an ALLOWLIST: only the named fields survive, recursively
    dropped_paths     what the allowlist removed — paths only, never values
    assert_no_token   refuse to write a body in which the API key appears
    blank_opaque_ids  replace the API's opaque ids inside URLs

An allowlist, not a blocklist: a field the supplier adds tomorrow is dropped
by default instead of published by default. No network, no file access —
these are pure functions, pinned by tests/test_capture_lib.py on bodies
written for the tests.
"""

from __future__ import annotations

import re


def sanitise(value, allow):
    """Keep only allowlisted fields, recursively; drop everything else.

    `allow` mirrors the shape of the data: a dict names the keys to keep and,
    for each, either True (keep the value whole) or a nested allowlist. A
    list is sanitised item by item against the same allowlist.
    """
    if allow is True:
        return value
    if isinstance(value, list):
        return [sanitise(item, allow) for item in value]
    if isinstance(value, dict):
        return {k: sanitise(v, allow[k]) for k, v in value.items() if k in allow}
    return value          # a scalar where an object was expected: kept as is


def dropped_paths(value, allow, prefix: str = "") -> list[str]:
    """The paths (never the values) of every field `sanitise` drops — so a
    report can say what else the API returned. Lists are written `[]`."""
    found: set[str] = set()

    def walk(v, a, path):
        if a is True:
            return
        if isinstance(v, list):
            for item in v:
                walk(item, a, path + "[]")
        elif isinstance(v, dict):
            for k, x in v.items():
                here = f"{path}.{k}" if path else k
                if k in a:
                    walk(x, a[k], here)
                else:
                    found.add(here)

    walk(value, allow, prefix)
    return sorted(found)


def assert_no_token(text: str, token: str) -> None:
    """Stop before writing: a response that echoes the API key is never
    saved. An empty token checks nothing (there is nothing to find)."""
    if token and token in text:
        raise SystemExit("refusing to write: the API key appears in a response")


# An API's own search ids — the value of a query parameter in a link, the
# long id in a path — are opaque: what they encode is not known. One is
# needed to FOLLOW a link during a run and never afterwards, so a fixture
# gets every URL with those ids blanked. An id is any run of 40 or more
# base64url characters, with its `=` padding and a hex tail if one is
# appended; a UUID (36 characters) and everything shorter stay as returned.
_OPAQUE_ID = re.compile(r"[A-Za-z0-9_\-]{40,}(?:=+[0-9a-f]*)?")
BLANK = "BLANKED"


def blank_opaque_ids(value, counter: list | None = None):
    """A copy of `value` in which every URL string has its opaque ids
    replaced by BLANKED; the number replaced is appended to `counter`.
    Strings that are not URLs are never touched."""
    if isinstance(value, dict):
        return {k: blank_opaque_ids(v, counter) for k, v in value.items()}
    if isinstance(value, list):
        return [blank_opaque_ids(v, counter) for v in value]
    if isinstance(value, str) and "://" in value:
        blanked, n = _OPAQUE_ID.subn(BLANK, value)
        if counter is not None and n:
            counter.append(n)
        return blanked
    return value
