"""Demo mode in the browser (APP_ENV=demo — the public showcase).

The page shows its demo banner, the footer line and the "Try Amsterdam"
button only when the SERVER says this is the demo: by serving the page with
data-demo="true" on its <html> element — known before any request — and by
the `demo` flag on every search response. These tests run UNSEEDED — a first
visit, which is what a visitor to the showcase is.

``demo_server`` is the real app started with APP_ENV=demo; ``app_server``
is the same app in development mode, where none of this may appear.
"""

import json

from playwright.sync_api import expect

BANNER = "Demo — fictional fares and estimated drive times. Nothing here is a real price."
DEMO_PARTS = ("#demoBanner", "#demoFooter", "#demoTry")
DEMO_EST_NOTE = "Demo: drive times are straight-line estimates, so door-to-door times and fuel costs are approximate."
ROUTING_EST_NOTE = "Live road routing was unavailable — drive times are straight-line estimates, so door-to-door times and fuel costs are approximate."


def _open(page, url):
    """Load the page; returns whether the server marked it as the demo."""
    page.goto(url)
    return page.evaluate("document.documentElement.dataset.demo") == "true"


def test_demo_banner_footer_and_button_show_before_any_search(page, demo_server):
    api_calls = []
    page.on("request", lambda r: api_calls.append(r.url) if "/api/" in r.url else None)
    assert _open(page, demo_server) is True
    expect(page.locator("#demoBanner")).to_be_visible()
    expect(page.locator("#demoBanner")).to_have_text(BANNER)
    expect(page.locator("#demoFooter")).to_be_visible()
    expect(page.locator("#demoFooter")).to_have_text(BANNER)
    expect(page.get_by_role("button", name="Try Amsterdam")).to_be_visible()
    # a first visit: nothing searched, the page waits for a location
    expect(page.locator("#startPrompt")).to_be_visible()
    assert page.locator(".result").count() == 0
    page.wait_for_timeout(500)
    assert api_calls == []                              # the banner cost no request: the page came marked
    # the banner is the first thing under the masthead, above the search console
    banner, console = page.locator("#demoBanner").bounding_box(), page.locator(".console").bounding_box()
    assert banner["y"] + banner["height"] <= console["y"]


def test_nothing_of_the_demo_shows_outside_demo_mode(page, app_server):
    assert _open(page, app_server) is False
    expect(page.locator("#startPrompt")).to_be_visible()
    for part in DEMO_PARTS:
        expect(page.locator(part)).to_be_hidden()
    assert page.get_by_role("button", name="Try Amsterdam").count() == 0      # hidden: not in the accessibility tree


def test_nothing_of_the_demo_shows_after_a_search_outside_demo_mode(app_page):
    """A returning visitor in development mode, results on screen: the
    response says demo: false, and the page shows no demo furniture."""
    expect(app_page.locator(".result").first).to_be_visible()
    for part in DEMO_PARTS:
        expect(app_page.locator(part)).to_be_hidden()
    expect(app_page.locator("#providerNote")).to_contain_text("mock provider")
    # The same estimated drive times, outside the demo: the note keeps naming the routing failure.
    expect(app_page.locator("#estNote")).to_be_visible()
    expect(app_page.locator("#estNote")).to_have_text(ROUTING_EST_NOTE)


def test_try_amsterdam_picks_the_town_and_shows_fictional_fares(page, demo_server):
    """The showcase visitor's one tap: the location becomes Amsterdam (from
    the server's offline town table), ONE search goes out from there, and
    fictional fares appear with drive times marked as estimates."""
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json) if "/api/search" in r.url else None)
    _open(page, demo_server)
    page.fill("#date", "2026-09-01")                    # a fixed date: the mock's fares follow the date
    with page.expect_response("**/api/search") as got:
        page.get_by_role("button", name="Try Amsterdam").click()
    data = got.value.json()
    assert data["demo"] is True and data["provider"] == "mock" and data["drive_times_estimated"] is True

    expect(page.locator("#location")).to_have_value("Amsterdam, NL")
    expect(page.locator(".result").first).to_be_visible()
    assert page.locator(".result").count() == len(data["results"]) >= 1
    expect(page.locator(".result").first.locator(".r-total")).to_contain_text("€")
    expect(page.locator("#estNote")).to_be_visible()                           # estimated drive times, said on the page
    expect(page.locator("#estNote")).to_have_text(DEMO_EST_NOTE)                # ... as the demo's design, not as a fault
    expect(page.locator("#board")).to_contain_text("AMS")
    expect(page.locator("#providerNote")).to_contain_text("data: mock provider")
    expect(page.locator("#demoBanner")).to_be_visible()                        # still there with results on screen
    expect(page.locator("#rememberNote")).to_be_visible()                      # adopted like a town picked by hand

    assert len(sent) == 1
    assert (sent[0]["lat"], sent[0]["lon"], sent[0]["destination"]) == (52.3676, 4.9041, "ARN")


def test_the_demo_stays_marked_after_forget(page, demo_server):
    """Forget returns the page to a first visit — of the DEMO: the banner and
    the button are not something the visitor's device remembered."""
    _open(page, demo_server)
    with page.expect_response("**/api/search"):
        page.get_by_role("button", name="Try Amsterdam").click()
    expect(page.locator(".result").first).to_be_visible()
    page.click("#forgetBtn")
    expect(page.locator("#startPrompt")).to_be_visible()
    expect(page.locator("#location")).to_have_value("")
    for part in DEMO_PARTS:
        expect(page.locator(part)).to_be_visible()


def test_a_response_marked_demo_shows_the_banner_on_a_page_that_was_not_marked(page, app_server):
    """Told twice over: a page that was not served as the demo shows nothing
    — until a search response itself says demo: true."""
    def mark_demo(route):
        body = route.fetch().json()
        body["demo"] = True
        route.fulfill(json=body)
    page.route("**/api/search", mark_demo)

    page.goto(app_server)
    expect(page.locator("#startPrompt")).to_be_visible()
    for part in DEMO_PARTS:
        expect(page.locator(part)).to_be_hidden()

    page.fill("#location", "Amsterdam")
    page.locator("#locSuggest button").first.wait_for()
    with page.expect_response("**/api/search"):
        page.keyboard.press("Enter")
    expect(page.locator(".result").first).to_be_visible()
    expect(page.locator("#demoBanner")).to_be_visible()
    expect(page.locator("#demoFooter")).to_be_visible()


def test_try_amsterdam_says_so_when_the_town_cannot_be_fetched(page, demo_server):
    """Degrade honestly: no town, no silent nothing — a note under the field,
    and no search."""
    searches = []
    page.on("request", lambda r: searches.append(r.url) if "/api/search" in r.url else None)
    page.route("**/api/geocode**", lambda route: route.fulfill(status=503, body=json.dumps({"detail": "down"}),
                                                              content_type="application/json"))
    _open(page, demo_server)
    page.get_by_role("button", name="Try Amsterdam").click()
    expect(page.locator("#geoNote")).to_be_visible()
    expect(page.locator("#geoNote")).to_contain_text("sample search could not be started")
    assert searches == []
    expect(page.locator("#startPrompt")).to_be_visible()


def test_demo_furniture_fits_a_phone(browser, demo_server):
    """360 px, touch: the banner wraps inside the page, nothing scrolls
    sideways, and "Try Amsterdam" is a 44 px tap target."""
    ctx = browser.new_context(viewport={"width": 360, "height": 780}, is_mobile=True, has_touch=True)
    try:
        page = ctx.new_page()
        _open(page, demo_server)
        expect(page.locator("#demoBanner")).to_be_visible()
        box = page.locator("#demoBanner").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 360
        button = page.locator("#tryDemoBtn").bounding_box()
        assert button["height"] >= 44
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        with page.expect_response("**/api/search"):
            page.locator("#tryDemoBtn").tap()
        expect(page.locator(".result").first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        ctx.close()
