"""A remembered start location for UI tests that assume a search on load.

Since Batch R a first visit does NOT search: with nothing remembered the page
waits for a location. Most UI tests are about what a search shows, so they
start as a RETURNING visitor: this init script stores a remembered location
before the page's own script runs — Oldenzaal, the coordinates the app used
to default to, so every expectation about airports and results still holds.

Only when nothing is stored yet (a test that changes or forgets what is
remembered keeps its own state across a reload), and inside try/catch (a
test that blocks storage must not die here). The tests about remembering
itself do NOT use this: an init script runs again on every reload and would
quietly undo a Forget.
"""
import json

PREFS_KEY = "radius.prefs.v1"
HOME = {"name": "Oldenzaal, NL", "lat": 52.3127, "lon": 6.9291}


def seed_home(target) -> None:
    """``target``: a Playwright page or browser context, before navigation."""
    stored = json.dumps({"v": 1, "location": HOME})
    target.add_init_script(
        "try { if (localStorage.getItem(%s) === null) localStorage.setItem(%s, %s); } catch (e) {}"
        % (json.dumps(PREFS_KEY), json.dumps(PREFS_KEY), json.dumps(stored))
    )
