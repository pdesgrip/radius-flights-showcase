"""A first visit to the demo, in a real browser — the acceptance check for
the Docker image.

    docker build -t radius-flights-demo .
    docker run --rm -p 8000:8000 radius-flights-demo        # no environment at all
    python scripts/first_visit.py http://127.0.0.1:8000

What a visitor who has never seen the page does, and what must be true:

  1. a fresh browser context opens the page;
  2. the demo banner is visible BEFORE any search has been made;
  3. they click "Try Amsterdam";
  4. at least one (fictional) fare is on the page, and the page says the
     drive times are estimates.

Exit status 0 when all of it holds, 1 otherwise — each step is printed.
With --shots DIR the same visit is photographed at 960 px and at a phone
width (the README's screenshots are made this way). Needs Playwright with
Chromium: pip install -r requirements-dev.txt, playwright install chromium.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

BANNER = "Demo — fictional fares and estimated drive times. Nothing here is a real price."
DESKTOP = {"viewport": {"width": 960, "height": 1560}, "locale": "en-GB"}
PHONE = {"viewport": {"width": 390, "height": 844}, "locale": "en-GB",
         "device_scale_factor": 2, "is_mobile": True, "has_touch": True}


def first_visit(browser, url: str, context_options: dict, shot: Path | None = None,
                shot_from: str | None = None, say=print) -> None:
    """One visit in a context of its own. Raises (AssertionError from
    Playwright's expect, or a timeout) at the first step that does not hold."""
    context = browser.new_context(**context_options)        # fresh: no storage, nothing remembered
    try:
        page = context.new_page()
        searches: list[str] = []
        page.on("request", lambda r: searches.append(r.url) if "/api/search" in r.url else None)

        page.goto(url)
        say(f"   opened {url}")
        expect(page.locator("#demoBanner")).to_be_visible()
        expect(page.locator("#demoBanner")).to_have_text(BANNER)
        expect(page.locator("#demoFooter")).to_be_visible()
        assert not searches, f"a search went out before the visitor did anything: {searches}"
        assert page.locator(".result").count() == 0
        say("   the demo banner is visible, and nothing has been searched yet")

        with page.expect_response("**/api/search") as got:
            page.get_by_role("button", name="Try Amsterdam").click()
        data = got.value.json()
        say('   clicked "Try Amsterdam"')

        expect(page.locator("#location")).to_have_value("Amsterdam, NL")
        expect(page.locator(".result").first).to_be_visible()
        expect(page.locator(".result").first.locator(".r-total-num")).to_contain_text("€")
        shown = page.locator(".result").count()
        assert shown >= 1 and shown == len(data["results"])
        assert data["demo"] is True and data["provider"] == "mock", (data["demo"], data["provider"])
        say(f"   {shown} fictional fare(s) on the page, data: {data['provider']} provider")

        assert data["drive_times_estimated"] is True
        expect(page.locator("#estNote")).to_be_visible()
        say(f"   drive times are marked as estimates: \"{page.locator('#estNote').inner_text().strip()}\"")
        expect(page.locator("#demoBanner")).to_be_visible()

        if shot is not None:
            shot.parent.mkdir(parents=True, exist_ok=True)
            page.mouse.move(0, 0)                               # no hover state in the picture
            # from the top of the page, or from the element named (the phone
            # shot starts at the results: the console alone fills its screen)
            page.evaluate("(sel) => sel ? document.querySelector(sel).scrollIntoView({block: 'start'}) "
                          ": window.scrollTo(0, 0)", shot_from)
            page.screenshot(path=str(shot))
            say(f"   screenshot: {shot}")
    finally:
        context.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A first visit to the Radius Flights demo, in a real browser.")
    parser.add_argument("url", nargs="?", default="http://127.0.0.1:8000", help="where the demo is served")
    parser.add_argument("--shots", type=Path, default=None, metavar="DIR",
                        help="also save demo-960.png and demo-phone.png there")
    args = parser.parse_args(argv)

    visits = [("desktop, 960 px", DESKTOP, "demo-960.png", None),
              ("phone, 390 px, touch", PHONE, "demo-phone.png", "#estNote")]
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            for label, options, filename, shot_from in visits:
                print(f"== first visit ({label})")
                try:
                    first_visit(browser, args.url, options, args.shots / filename if args.shots else None, shot_from)
                except Exception as exc:                      # an expectation that did not hold, or a timeout
                    print(f"!! FAILED: {exc}")
                    return 1
        finally:
            browser.close()
    print("== OK: banner before any search, Try Amsterdam, fictional fares with estimated drive times")
    return 0


if __name__ == "__main__":
    sys.exit(main())
