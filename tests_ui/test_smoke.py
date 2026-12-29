"""UI smoke tests — the critical user paths, in a real browser.

Each test answers one question a user would ask; if any fails, something a
user would notice is broken. These are behaviour tests, not pixel tests.
"""

import copy
import json
import math
import re
import time

import pytest
from playwright.sync_api import expect

from .seed import HOME, PREFS_KEY, seed_home


def test_page_loads_and_search_renders(app_page):
    """The app boots, searches on load, and shows honestly-sourced results."""
    expect(app_page.locator(".wordmark")).to_contain_text("RADIUS")
    expect(app_page.locator(".result").first).to_be_visible()
    expect(app_page.locator("#providerNote")).to_contain_text("mock")
    # Every card carries the transparency line — the product's signature —
    # and, since Batch U, the all-in total as its headline, labelled.
    expect(app_page.locator(".r-total-label").first).to_have_text("true cost")
    expect(app_page.locator(".r-cost").first).to_contain_text("door-to-door")  # one-way keeps the literal label


def test_destination_autocomplete_suggests_and_selects(app_page):
    app_page.fill("#destination", "stock")
    suggestion = app_page.locator("#destSuggest button", has_text="Arlanda")
    expect(suggestion).to_be_visible()
    suggestion.click()
    expect(app_page.locator("#destination")).to_have_value(
        "Stockholm · Stockholm Arlanda (ARN)"
    )


def test_destination_raw_iata_still_works(app_page):
    """Power users typing a bare code lose nothing to the autocomplete."""
    app_page.fill("#destination", "CPH")
    app_page.press("#destination", "Enter")
    app_page.wait_for_selector(".result", timeout=10000)
    # The arrival code on the first card is the chosen destination.
    expect(app_page.locator(".result").first.locator(".code").last).to_have_text("CPH")


def test_location_picker_updates_airport_board(app_page):
    app_page.fill("#location", "ensch")
    suggestion = app_page.locator("#locSuggest button", has_text="Enschede")
    expect(suggestion).to_be_visible()
    suggestion.click()
    # From Enschede, Münster/Osnabrück is the nearest airport on the board.
    expect(app_page.locator(".board-iata").first).to_have_text("FMO")


def test_radius_slider_shrinks_the_board(app_page):
    app_page.eval_on_selector(
        "#radius",
        "el => { el.value = '30'; el.dispatchEvent(new Event('input', { bubbles: true })); }",
    )
    expect(app_page.locator("#radiusOut")).to_have_text("0H30")
    # At 30 minutes from Oldenzaal no airport is reachable: every visible
    # board row is an out-of-range (faded) one.
    expect(app_page.locator(".board-row:not(.out)")).to_have_count(0)


def test_direct_only_filter_reports_hidden_flights(app_page):
    before = app_page.locator(".result").count()
    app_page.click("#fDirect")
    expect(app_page.locator("#hiddenNote")).to_be_visible()
    expect(app_page.locator("#hiddenNote")).to_contain_text("hidden by your filters")
    after = app_page.locator(".result").count()
    assert after < before, "direct-only should remove the one-stop flights"
    # And every survivor is direct.
    for i in range(after):
        expect(app_page.locator(".result").nth(i)).to_contain_text("direct")


def test_ranking_preset_sets_weights(app_page):
    app_page.click("#weightsToggle")
    expect(app_page.locator("#weightsPanel")).to_be_visible()
    app_page.click(".preset-btn:has-text('Cheapest')")
    expect(app_page.locator("#wCostOut")).to_have_text("80")
    expect(app_page.locator("#wTimeOut")).to_have_text("10")
    # Dragging philosophy: the clicked preset is highlighted.
    expect(app_page.locator(".preset-btn:has-text('Cheapest')")).to_have_class(
        "preset-btn on"
    )


def test_console_layout_holds_two_rows(app_page):
    """Regression guard for the layout Paul caught by eye: the bag toggle and
    Ranking control live on their own row, Ranking anchored right of the bag."""
    bag = app_page.locator("#fBag").bounding_box()
    toggle = app_page.locator("#weightsToggle").bounding_box()
    filters_first = app_page.locator("#fDirect").bounding_box()
    assert bag and toggle and filters_first
    # Same row as each other, below the filter row, toggle to the right.
    assert abs(bag["y"] - toggle["y"]) < 8
    assert bag["y"] > filters_first["y"] + 10
    assert toggle["x"] > bag["x"] + bag["width"]


def test_comfort_rating_is_explained(app_page):
    """The transparency rule: no unexplained numbers. Clicking the info dot
    or a star badge opens the editorial explainer. (This replaced title=""
    tooltips, which only exist on hover — phones never saw them.)"""
    tip = app_page.locator("#tooltip")
    dot = app_page.locator(".info-dot").first
    badge = app_page.locator(".comfort-badge").first
    expect(tip).to_be_hidden()
    app_page.click(".info-dot")
    expect(tip).to_be_visible()
    expect(tip).to_contain_text("editorial")
    expect(dot).to_have_attribute("aria-describedby", "tooltip")   # announced with its trigger
    app_page.click(".info-dot")                       # second click toggles off
    expect(tip).to_be_hidden()
    assert dot.get_attribute("aria-describedby") is None
    assert_one_line(badge, "comfort badge, desktop")
    badge.click()                                     # badges explain too
    expect(tip).to_be_visible()
    expect(tip).to_contain_text("editorial")
    expect(badge).to_have_attribute("aria-describedby", "tooltip")
    app_page.locator(".comfort-badge").nth(1).click() # moving to another trigger moves the association
    expect(app_page.locator(".comfort-badge").nth(1)).to_have_attribute("aria-describedby", "tooltip")
    assert badge.get_attribute("aria-describedby") is None
    app_page.click(".tagline")                        # clicking elsewhere dismisses
    expect(tip).to_be_hidden()
    assert app_page.locator("[aria-describedby]").count() == 0


def test_comfort_explainer_works_on_touch(browser, app_server):
    """The mobile regression guard: on a touch device (no hover anywhere),
    tapping the badge must still open the explainer."""
    ctx = browser.new_context(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    page = ctx.new_page()
    try:
        seed_home(page)
        page.goto(app_server)
        page.fill("#date", "2026-09-01")
        page.wait_for_selector(".result", timeout=10000)
        page.tap(".info-dot")
        expect(page.locator("#tooltip")).to_be_visible()
        expect(page.locator("#tooltip")).to_contain_text("editorial")
    finally:
        ctx.close()


def test_round_trip_search_shows_two_legs(app_page):
    """Setting a return date turns cards into OUT/BACK trips, hides the
    parking estimate (real dates compute it), and reveals 'Home by'."""
    app_page.fill("#returnDate", "2026-09-05")
    app_page.wait_for_selector(".leg-label", timeout=10000)
    first = app_page.locator(".result").first
    expect(first.locator(".r-times")).to_have_count(2)
    expect(first.locator(".leg-label").first).to_contain_text("OUT")
    expect(first.locator(".leg-label").nth(1)).to_contain_text("BACK")
    expect(app_page.locator("#tripDaysField")).to_be_hidden()
    expect(app_page.locator("#homeByChip")).to_be_visible()
    # Honest labelling: summed trip time is "total travel", not door-to-door.
    expect(first.locator(".r-cost")).to_contain_text("total travel")


def test_home_by_filter_hides_late_returns(app_page):
    app_page.fill("#returnDate", "2026-09-05")
    app_page.wait_for_selector(".leg-label", timeout=10000)
    app_page.select_option("#fHomeBy", "18:00")
    expect(app_page.locator("#hiddenNote")).to_be_visible()
    expect(app_page.locator("#hiddenNote")).to_contain_text("hidden by your filters")


def test_geo_button_fails_honestly(page, app_server):
    """Use-my-location must explain itself when location is unavailable
    (insecure http page, unsupported browser) instead of doing nothing.
    Caught by Paul on his iPhone: plain-http LAN testing means Safari never
    grants geolocation, and the old handler returned in silence."""
    # Simulate a browser with no geolocation API. Must be injected before the
    # page loads, so this test builds its own page instead of using app_page.
    page.add_init_script(
        "Object.defineProperty(navigator, 'geolocation', {get: () => undefined});"
    )
    seed_home(page)
    page.goto(app_server)
    page.wait_for_selector(".result", timeout=10000)
    expect(page.locator("#geoNote")).to_be_hidden()   # quiet until asked
    page.click("#geoBtn")
    note = page.locator("#geoNote")
    expect(note).to_be_visible()
    expect(note).to_contain_text("type your town")


def test_best_card_explains_why_it_wins(app_page):
    """The delta view: the winning card says, in real units, why it beat #2
    — and only the winning card carries the line. House rule: the #1 badge
    is an unexplained number until the card says what it beat and by what."""
    assert app_page.locator(".result").count() > 1, "mock data must yield a comparison"
    why = app_page.locator(".why-line")
    expect(why).to_have_count(1)                       # best card only
    expect(app_page.locator(".result").first.locator(".why-line")).to_be_visible()
    text = why.inner_text()
    assert text.startswith(("Beats #2 (", "Tied with #2 (")), text
    # The claim must be concrete — a €, duration, star or stop delta — never
    # normalized points. Two honest unit-free outputs are also legal: the
    # no-driver tie ("nothing meaningful separates them") and the faint-margin
    # qualifiers ("a touch faster" / "slightly cleaner routing") used when a
    # real gap exists but every delta sits below its printable threshold.
    import re
    assert (
        re.search(r"€\d+|\d+m |\d+h |[\d.]+★|stop", text)
        or "nothing meaningful separates them" in text
        or re.search(r"a touch|slightly cleaner routing", text)
    ), f"no real unit in: {text}"


def test_parking_toggle_works_both_modes(app_page):
    """Airport parking is a cost toggle for every trip shape. Off: the days
    dropdown hides (one-way) and parking drops out of every true-cost line."""
    expect(app_page.locator("#fParking")).to_have_attribute("aria-pressed", "true")
    app_page.click("#fParking")
    expect(app_page.locator("#tripDaysField")).to_be_hidden()
    app_page.wait_for_selector(".result", timeout=10000)
    expect(app_page.locator(".r-cost").first).to_contain_text("parking €0")
    # Round trip, still dropped off:
    app_page.fill("#returnDate", "2026-09-05")
    app_page.wait_for_selector(".leg-label", timeout=10000)
    expect(app_page.locator(".r-cost").first).to_contain_text("parking €0")


def test_csp_permits_everything_the_page_does(page, app_server):
    """The Content-Security-Policy and the frontend must agree. Exercise every
    path that touches a CSP-governed feature — the results template's inline
    style widths, the destination picker's inline opacity, the tooltip's CSSOM
    positioning, the fetches — and assert the browser reported no violation.
    A blocked resource fails silently for users; this makes it fail loudly."""
    page.add_init_script(
        "window.__csp = [];"
        "document.addEventListener('securitypolicyviolation', e =>"
        "  window.__csp.push(e.violatedDirective + ' ' + (e.blockedURI || e.sourceFile)));"
    )
    seed_home(page)
    page.goto(app_server)
    page.fill("#date", "2026-09-01")
    page.wait_for_selector(".result", timeout=10000)
    import re
    expect(page.locator(".r-bar .fill").first).to_have_attribute("style", re.compile(r"^width:\d+%$"))
    page.click(".info-dot")                       # tooltip: style via CSSOM
    expect(page.locator("#tooltip")).to_be_visible()
    page.fill("#destination", "stock")            # suggestions: inline opacity span
    expect(page.locator("#destSuggest button").first).to_be_visible()
    assert page.evaluate("window.__csp") == []


def test_show_everything_also_clears_home_by(app_page):
    """clearFilters used to skip the return-leg filter, so 'show everything'
    left a Home-by constraint silently in place."""
    app_page.fill("#returnDate", "2026-09-05")
    app_page.wait_for_selector(".leg-label", timeout=10000)
    app_page.select_option("#fHomeBy", "10:00")           # hides every return
    expect(app_page.locator("#hiddenNote")).to_be_visible()
    app_page.click("#clearFilters")
    expect(app_page.locator("#fHomeBy")).to_have_value("")
    expect(app_page.locator("#hiddenNote")).to_be_hidden()
    app_page.wait_for_selector(".leg-label", timeout=10000)


def test_home_by_explains_that_the_drive_counts(app_page):
    """No unexplained filters either: the Home-by chip carries the same
    tap-to-toggle explainer as the comfort rating."""
    app_page.fill("#returnDate", "2026-09-05")
    app_page.wait_for_selector(".leg-label", timeout=10000)
    app_page.click("#homeByChip .info-dot")
    expect(app_page.locator("#tooltip")).to_be_visible()
    expect(app_page.locator("#tooltip")).to_contain_text("drive")


def test_unknown_bag_price_is_shown_and_explained(page, app_server):
    """An unpublished bag price renders as "+ bag ?" with a tap-to-open
    explainer (no unexplained numbers), and the best card's why-line never
    claims a cost advantage that rests on it. The mock provider prices
    every bag, so the API response is patched in flight to mark the top two
    results unknown."""
    def mark_unknown(route):
        resp = route.fetch()
        data = resp.json()
        for res in data.get("results", [])[:2]:
            res["cost"]["bag_eur"] = None
            res["cost"]["bag_unknown"] = True
        route.fulfill(response=resp, json=data)

    page.route("**/api/search", mark_unknown)
    seed_home(page)
    page.goto(app_server)
    page.fill("#date", "2026-09-01")
    page.wait_for_selector(".result", timeout=10000)
    first = page.locator(".result").first
    expect(first.locator(".r-cost")).to_contain_text("bag ?")
    assert_one_line(first.locator(".bag-unknown"), "bag ?, desktop")
    first.locator(".bag-unknown").click()
    expect(page.locator("#tooltip")).to_be_visible()
    expect(page.locator("#tooltip")).to_contain_text("No checked-bag price is available")
    expect(page.locator("#tooltip")).to_contain_text("may still sell one")
    why = first.locator(".why-line").inner_text()
    assert "cheaper" not in why and "pricier" not in why, why
    assert "bag price unknown" in why or "provisional" in why, why


def test_known_bag_price_still_renders(app_page):
    """The normal path: a priced bag shows as "+ bag €X" on the cost line."""
    expect(app_page.locator(".r-cost", has_text="bag €").first).to_be_visible()
    expect(app_page.locator(".bag-unknown")).to_have_count(0)


def test_date_is_spelled_out_in_the_field_label(app_page):
    """The native date field shows mm/dd/yyyy on some machines; its LABEL
    spells the chosen day out from the ISO value alone, independent of the
    browser's locale: "DEPARTURE · TUE 1 SEP". The year appears only when it
    isn't this year, as ’31. The return label reads "RETURN (OPTIONAL)"
    while empty and "RETURN · …" once set; a cleared field is just its name."""
    from datetime import date
    dep = app_page.locator("label.field:has(#date) > .field-label")
    ret = app_page.locator("label.field:has(#returnDate) > .field-label")
    this_year = "" if date.today().year == 2026 else " \u201926"
    expect(dep).to_have_text("DEPARTURE · TUE 1 SEP" + this_year, use_inner_text=True)
    expect(ret).to_have_text("RETURN (OPTIONAL)", use_inner_text=True)
    app_page.fill("#returnDate", "2031-01-02")
    expect(ret).to_have_text("RETURN · THU 2 JAN \u201931", use_inner_text=True)
    app_page.fill("#date", "")
    expect(dep).to_have_text("DEPARTURE", use_inner_text=True)
    # Whatever the label does, the two date inputs stay level with each other.
    a = app_page.locator("#date").bounding_box(); b = app_page.locator("#returnDate").bounding_box()
    assert abs(a["y"] - b["y"]) < 2, (a, b)


def test_leave_home_after_explains_that_the_drive_counts(app_page):
    """The chip says what it filters on: it is the time you'd have to leave the
    house, and its info-dot explains that the drive and the check-in buffer
    are counted — the same tap-to-toggle explainer as the comfort rating."""
    expect(app_page.locator("#leaveHomeChip")).to_contain_text("Leave home after")
    app_page.click("#leaveHomeChip .info-dot")
    expect(app_page.locator("#tooltip")).to_be_visible()
    expect(app_page.locator("#tooltip")).to_contain_text("leave the house")


def test_bag_state_is_always_visible_when_a_bag_is_wanted(app_page):
    """With 'One checked bag per traveller' on, every cost line carries exactly one
    bag term — "(bag included)", "+ bag €X" or "+ bag ?" — so an included bag
    no longer looks as if the toggle did nothing. Toggle off: no bag term."""
    import re
    expect(app_page.locator("#fBag")).to_have_attribute("aria-pressed", "true")
    lines = app_page.locator(".r-cost")
    n = lines.count()
    assert n > 1
    included = 0
    for i in range(n):
        text = lines.nth(i).inner_text()
        assert len(re.findall(r"\(bag included\)|bag €\d+|bag \?", text)) == 1, text
        included += "(bag included)" in text
    assert included >= 1, "mock data must yield an included-bag fare"
    expect(app_page.locator(".bag-incl").first).to_have_text("(bag included)")
    app_page.click("#fBag")
    expect(app_page.locator("#fBag")).to_have_attribute("aria-pressed", "false")
    expect(app_page.locator(".bag-incl")).to_have_count(0)
    expect(app_page.locator(".r-cost", has_text="bag")).to_have_count(0)
    expect(app_page.locator(".r-total-label").first).to_have_text("true cost")


def test_best_badge_is_provisional_when_the_winners_bag_is_unknown(app_page):
    """When the #1 card's bag price is unknown, its tag says so — "BEST
    OVERALL · PROVISIONAL", tap-to-explain — and its headline total is
    labelled "known cost", because the total leaves the bag out and "true"
    would be untrue. Other cards keep "true cost", and the why-line keeps
    cost out of the comparison and says so. Mock data prices every bag, so
    the API response is patched in flight to mark the winner unknown."""
    import re
    tag = app_page.locator(".best-tag")
    expect(tag).to_have_text("BEST OVERALL")
    expect(app_page.locator(".result").first.locator(".r-total-label")).to_have_text("true cost")

    def mark_winner_unknown(route):
        resp = route.fetch()
        data = resp.json()
        for res in data.get("results", [])[:1]:
            res["cost"]["bag_eur"] = None
            res["cost"]["bag_unknown"] = True
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", mark_winner_unknown)
    app_page.click("#fParking")                                   # any change re-searches
    expect(tag).to_have_text("BEST OVERALL · PROVISIONAL")
    expect(tag).to_have_class(re.compile(r"\bprovisional\b"))
    tag.click()
    expect(app_page.locator("#tooltip")).to_be_visible()
    expect(app_page.locator("#tooltip")).to_contain_text("prices we could confirm")
    first = app_page.locator(".result").first
    expect(first.locator(".r-total-label")).to_have_text("known cost")
    expect(first.locator(".r-total-label")).to_have_class(re.compile(r"\bprovisional\b"))
    expect(first.locator(".r-cost")).not_to_contain_text("cost")           # the breakdown no longer repeats the total
    expect(app_page.locator(".result").nth(1).locator(".r-total-label")).to_have_text("true cost")
    expect(first.locator(".why-line")).to_contain_text("bag price unknown, so cost isn't compared")


def test_coverage_note_never_accumulates(app_page):
    """Two searches with no airports in reach used to leave TWO coverage
    notes, and the next successful search removed only one. Now there is at
    most one, and a success clears it."""
    empty = {"airports_in_radius": [], "airports_out_of_radius": [], "results": [],
             "hidden_by_filters": 0, "failed_airports": [], "drive_times_estimated": False,
             "provider": "mock"}
    app_page.route("**/api/search", lambda route: route.fulfill(json=empty))
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")                               # empty search 1
    expect(app_page.locator(".coverage-note")).to_have_count(1)
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")                               # empty search 2
    expect(app_page.locator(".coverage-note")).to_have_count(1)   # used to be two
    app_page.unroute("**/api/search")
    with app_page.expect_response("**/api/search"):
        app_page.click("#fDirect")                                # a real search
    expect(app_page.locator(".result").first).to_be_visible()
    expect(app_page.locator(".coverage-note")).to_have_count(0)


def test_quota_note_names_the_airports_and_offers_a_retry(app_page):
    """Airports the flight-data quota would not let us ask about come back
    as rate_limited, not failed: the amber note names them with the reset,
    the red failure note stays hidden, the airports that were served still
    show, and the retry button runs a new search. Mock data has no quota,
    so the API response is patched in flight."""
    def limit_some(route):
        resp = route.fetch()
        data = resp.json()
        data["rate_limited"] = ["BRE", "CGN", "DUS"]
        data["rate_limit_reset_seconds"] = 40
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", limit_some)
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    note = app_page.locator("#quotaNote")
    expect(note).to_be_visible()
    expect(note).to_contain_text("Flight-data quota reached for BRE, CGN, DUS")
    expect(note).to_contain_text("try again in about 40 s")
    expect(app_page.locator("#retrySearch")).to_be_disabled()     # not before the window resets
    expect(app_page.locator("#failNote")).to_be_hidden()          # not a failure
    expect(app_page.locator(".result").first).to_be_visible()     # served airports still show
    app_page.unroute("**/api/search")

    def limit_now(route):
        resp = route.fetch()
        data = resp.json()
        data["rate_limited"] = ["BRE"]
        data["rate_limit_reset_seconds"] = 0
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", limit_now)
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    expect(note).to_contain_text("try again now")
    expect(app_page.locator("#retrySearch")).to_be_enabled()
    app_page.unroute("**/api/search")
    with app_page.expect_response("**/api/search"):
        app_page.click("#retrySearch")                            # the retry is a real search
    expect(note).to_be_hidden()


def test_results_say_when_prices_were_checked(app_page):
    """Each served airport carries when its fares were fetched; the results
    head turns that into one muted line — "just now" on a fresh search, the
    age in minutes when the cache answered, and the spread when airports
    were fetched at different times. Ages are patched into the response
    since the mock server always answers fresh."""
    note = app_page.locator("#freshNote")
    expect(note).to_be_visible()
    expect(note).to_have_text("prices checked just now")

    from datetime import datetime, timedelta, timezone
    def age(route, minutes):
        resp = route.fetch()
        data = resp.json()
        for i, a in enumerate(data["airports_in_radius"]):
            m = minutes[min(i, len(minutes) - 1)]
            a["fetched_at"] = (datetime.now(timezone.utc) - timedelta(minutes=m, seconds=5)).isoformat()
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", lambda route: age(route, [3]))
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    expect(note).to_have_text("prices checked 3 min ago")
    app_page.unroute("**/api/search")
    app_page.route("**/api/search", lambda route: age(route, [1, 7]))
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    expect(note).to_have_text("prices checked 1 to 7 min ago")


def test_quota_note_counts_down_and_enables_the_retry_at_zero(app_page):
    """The seconds figure arrives live and ticks down in the browser: a 2 s
    reset reads "in about 2 s" with the retry disabled, reaches "now" with
    the retry enabled, and the retry then runs a real search."""
    def limit_briefly(route):
        resp = route.fetch()
        data = resp.json()
        data["rate_limited"] = ["BRE", "CGN"]
        data["rate_limit_reset_seconds"] = 2
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", limit_briefly)
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    note = app_page.locator("#quotaNote")
    expect(note).to_contain_text("try again in about 2 s")
    expect(app_page.locator("#retrySearch")).to_be_disabled()
    expect(note).to_contain_text("try again in about 1 s")        # ticking
    expect(note).to_contain_text("try again now")                 # ...to zero
    expect(app_page.locator("#retrySearch")).to_be_enabled()
    app_page.unroute("**/api/search")
    with app_page.expect_response("**/api/search"):
        app_page.click("#retrySearch")
    expect(note).to_be_hidden()


def test_busy_note_names_the_airports_and_retries_without_a_countdown(app_page):
    """Airports a connection slot didn't free up for in time come back as
    busy_airports: a second amber line names them with an always-enabled
    retry and no countdown; the quota note stays hidden; the retry runs a
    real search and the line clears."""
    def busy_some(route):
        resp = route.fetch()
        data = resp.json()
        data["busy_airports"] = ["DUS", "NRN"]
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", busy_some)
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    note = app_page.locator("#busyNote")
    expect(note).to_be_visible()
    expect(note).to_contain_text("Search capacity is busy for DUS, NRN — please retry shortly")
    expect(app_page.locator("#retryBusy")).to_be_enabled()
    expect(app_page.locator("#quotaNote")).to_be_hidden()
    expect(app_page.locator("#failNote")).to_be_hidden()
    app_page.unroute("**/api/search")
    with app_page.expect_response("**/api/search"):
        app_page.click("#retryBusy")
    expect(note).to_be_hidden()


def test_new_search_clears_stale_quota_guidance_until_its_response_arrives(app_page):
    """A countdown is running; the user starts another search. Stopping the
    timer alone would leave stale guidance on screen: the note must be
    hidden and empty the moment the new search starts, and only the new
    response decides what shows."""
    def limit_long(route):
        resp = route.fetch()
        data = resp.json()
        data["rate_limited"] = ["BRE"]
        data["rate_limit_reset_seconds"] = 30
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", limit_long)
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    note = app_page.locator("#quotaNote")
    expect(note).to_contain_text("try again in about")
    app_page.unroute("**/api/search")

    held = []
    app_page.route("**/api/search", lambda route: held.append(route))   # the next response is held back
    app_page.click("#fDirect")                                           # a new search starts
    expect(note).to_be_hidden()                                          # nothing stale while it runs
    expect(note).to_be_empty()
    # ...and the page says a search is running: same query, so the cards
    # stay, dimmed, under an "updating" title (Batch S).
    results = app_page.locator("#results")
    expect(results).to_have_class(re.compile(r"\bupdating\b"))
    expect(app_page.locator("#resultsTitle")).to_have_text("Flights · updating…")
    expect(results).to_have_attribute("aria-busy", "true")
    while not held:
        app_page.wait_for_timeout(50)
    resp = held[0].fetch()
    data = resp.json()
    data["rate_limited"] = ["CGN"]
    data["rate_limit_reset_seconds"] = 3
    held[0].fulfill(response=resp, json=data)
    expect(note).to_be_visible()                                         # the new response's own guidance
    expect(note).to_contain_text("CGN")
    expect(results).to_have_attribute("aria-busy", "false")
    expect(results).not_to_have_class(re.compile(r"\bupdating\b"))


# ---- Batch S: a visible pending state for every search -----------------
#
# A search can wait in the quota queue, then run provider calls and bag
# enrichment, before anything comes back. These tests hold the /api/search
# route open (the `held` pattern above) so the pending state can be observed
# deterministically, then release it. Destinations are picked through the
# autocomplete: a bare code typed into the To field re-searches once more
# when the field blurs, which would add a request the sequence can't name.

PENDING_LINE = "Still searching — flight-data limits can delay results."
UPDATING = re.compile(r"\bupdating\b")
N_OPTIONS = re.compile(r"^Flights · \d+ options?$")


def hold_searches(page):
    """Hold every /api/search request; the test releases them by hand."""
    held = []
    page.route("**/api/search", lambda route: held.append(route))
    return held


def wait_for_held(page, held, n=1):
    deadline = time.time() + 5
    while len(held) < n:
        assert time.time() < deadline, f"only {len(held)} of {n} search requests reached the route"
        page.wait_for_timeout(50)


def release(route):
    """Fulfil a held route with the real server's answer."""
    route.fulfill(response=route.fetch())


def release_late(route):
    """Fulfil a held route whose request the browser has already abandoned
    (a newer search aborted it). Playwright may have nobody left to deliver
    to — that IS the late-arrival case; it must change nothing either way."""
    try:
        route.fulfill(response=route.fetch())
    except Exception:
        pass


def pick_destination(page, typed, suggestion):
    page.fill("#destination", typed)
    page.locator("#destSuggest button", has_text=suggestion).click()


def test_new_destination_shows_a_placeholder_until_its_results_arrive(app_page):
    """A NEW query (here: another destination) removes the old cards at once
    — they must never look like current results for a different query — and
    shows a loading placeholder naming the destination, under a "searching"
    title, with #results busy and the status region announcing it. The
    response then renders the cards, the title counts them, busy clears."""
    results = app_page.locator("#results")
    held = hold_searches(app_page)
    pick_destination(app_page, "copen", "Kastrup")
    expect(results.locator(".result")).to_have_count(0)               # old cards gone at once
    placeholder = app_page.locator("#pendingNote")
    expect(placeholder).to_be_visible()
    expect(placeholder).to_have_text("Searching flights to Copenhagen…")
    expect(app_page.locator("#resultsTitle")).to_have_text("Flights · searching…")
    expect(results).to_have_attribute("aria-busy", "true")
    expect(results).not_to_have_class(UPDATING)                       # nothing to dim
    expect(app_page.locator("#searchStatus")).to_have_text("Searching flights to Copenhagen")
    wait_for_held(app_page, held)
    release(held[-1])
    expect(results.locator(".result").first).to_be_visible()
    expect(results.locator(".result").first.locator(".code").last).to_have_text("CPH")
    expect(app_page.locator("#resultsTitle")).to_have_text(N_OPTIONS)
    expect(results).to_have_attribute("aria-busy", "false")
    expect(placeholder).to_have_count(0)
    expect(app_page.locator("#searchStatus")).to_have_text(re.compile(r"^\d+ options?$"))


def test_filter_change_dims_the_current_cards_until_the_update_arrives(app_page):
    """The SAME query re-ranked (a filter, a weight, the bag toggle) keeps the
    cards on screen but dims them — opacity down, not clickable — under an
    "updating" title: clearly pending, never ambiguous. The response
    restores them."""
    results = app_page.locator("#results")
    before = results.locator(".result").count()
    assert before > 1
    held = hold_searches(app_page)
    app_page.click("#fDirect")
    expect(results).to_have_class(UPDATING)
    expect(results.locator(".result")).to_have_count(before)         # the cards remain...
    first = results.locator(".result").first
    assert float(first.evaluate("el => getComputedStyle(el).opacity")) < 0.6   # ...dimmed...
    assert first.evaluate("el => getComputedStyle(el).pointerEvents") == "none"  # ...and inert
    expect(app_page.locator("#resultsTitle")).to_have_text("Flights · updating…")
    expect(results).to_have_attribute("aria-busy", "true")
    expect(app_page.locator("#pendingNote")).to_have_count(0)        # no placeholder in this mode
    expect(app_page.locator("#searchStatus")).to_have_text("Updating results")
    wait_for_held(app_page, held)
    release(held[-1])
    expect(app_page.locator("#hiddenNote")).to_be_visible()          # the filtered response rendered
    expect(results).not_to_have_class(UPDATING)
    expect(results).to_have_attribute("aria-busy", "false")
    expect(app_page.locator("#resultsTitle")).to_have_text(N_OPTIONS)
    assert float(first.evaluate("el => getComputedStyle(el).opacity")) == 1
    assert first.evaluate("el => getComputedStyle(el).pointerEvents") != "none"


def test_still_searching_line_appears_only_when_a_search_takes_long(app_page):
    """2.5 s into a pending search one line explains the wait — under the
    placeholder, or above the dimmed cards (itself undimmed) — without
    promising seconds or a reset the client cannot know. It disappears with
    the response, and a search answered within a second never shows it."""
    results = app_page.locator("#results")
    line = app_page.locator("#stillNote")
    held = hold_searches(app_page)
    pick_destination(app_page, "oslo", "Gardermoen")                 # a slow NEW query
    expect(line).to_have_count(0)                                     # not at once
    expect(line).to_have_text(PENDING_LINE, timeout=5000)             # ...after 2.5 s
    expect(app_page.locator("#pendingNote")).to_contain_text("Still searching")   # under the placeholder
    expect(app_page.locator("#searchStatus")).to_have_text(PENDING_LINE)
    app_page.wait_for_timeout(600)                                    # the route is now > 3 s late
    wait_for_held(app_page, held)
    release(held[-1])
    expect(results.locator(".result").first).to_be_visible()
    expect(line).to_have_count(0)                                     # gone with the response

    app_page.click("#fDirect")                                        # a slow re-ranking of the same query
    expect(results).to_have_class(UPDATING)
    expect(line).to_have_text(PENDING_LINE, timeout=5000)
    expect(app_page.locator("#results > :first-child")).to_have_id("stillNote")   # above the cards
    assert float(line.evaluate("el => getComputedStyle(el).opacity")) == 1        # and not dimmed
    wait_for_held(app_page, held, 2)
    release(held[-1])
    expect(app_page.locator("#hiddenNote")).to_be_visible()
    expect(line).to_have_count(0)

    app_page.unroute("**/api/search")                                 # answered in well under a second
    with app_page.expect_response("**/api/search"):
        app_page.click("#fDirect")
    app_page.wait_for_timeout(3000)
    expect(line).to_have_count(0)


def test_a_newer_search_keeps_the_screen_when_an_older_one_resolves_late(app_page):
    """Search A (slow) is pending; search B for another destination starts.
    B's placeholder replaces A's. B answers; A's request — aborted when B
    began — resolves afterwards and changes nothing: B's cards, title and
    settled state remain."""
    results = app_page.locator("#results")
    held = hold_searches(app_page)
    pick_destination(app_page, "copen", "Kastrup")                   # A
    placeholder = app_page.locator("#pendingNote")
    expect(placeholder).to_have_text("Searching flights to Copenhagen…")
    wait_for_held(app_page, held, 1)
    pick_destination(app_page, "oslo", "Gardermoen")                 # B
    expect(placeholder).to_have_text("Searching flights to Oslo…")   # B's placeholder replaces A's
    wait_for_held(app_page, held, 2)
    release(held[1])                                                  # B answers
    expect(results.locator(".result").first.locator(".code").last).to_have_text("OSL")
    title = app_page.locator("#resultsTitle").text_content()           # text_content: the CSS uppercases inner_text
    assert N_OPTIONS.match(title), title
    count = results.locator(".result").count()
    release_late(held[0])                                             # A resolves after B
    app_page.wait_for_timeout(400)
    expect(results.locator(".result")).to_have_count(count)           # nothing changed
    expect(results.locator(".result").first.locator(".code").last).to_have_text("OSL")
    expect(app_page.locator("#resultsTitle")).to_have_text(title)
    expect(results).to_have_attribute("aria-busy", "false")
    expect(placeholder).to_have_count(0)


def test_an_older_search_never_puts_its_cards_under_a_newer_pending_search(app_page):
    """The mirror: A resolves FIRST, while B (another destination) is still
    pending. A's cards must not appear under B's pending state — B's
    placeholder, "searching" title and busy flag stay until B's own answer."""
    results = app_page.locator("#results")
    held = hold_searches(app_page)
    pick_destination(app_page, "copen", "Kastrup")                   # A
    wait_for_held(app_page, held, 1)
    pick_destination(app_page, "oslo", "Gardermoen")                 # B
    placeholder = app_page.locator("#pendingNote")
    expect(placeholder).to_have_text("Searching flights to Oslo…")
    wait_for_held(app_page, held, 2)
    release_late(held[0])                                             # A resolves first
    app_page.wait_for_timeout(400)
    expect(placeholder).to_have_text("Searching flights to Oslo…")   # B still owns the screen
    expect(results.locator(".result")).to_have_count(0)
    expect(app_page.locator("#resultsTitle")).to_have_text("Flights · searching…")
    expect(results).to_have_attribute("aria-busy", "true")
    release(held[1])                                                  # B answers
    expect(results.locator(".result").first.locator(".code").last).to_have_text("OSL")
    expect(app_page.locator("#resultsTitle")).to_have_text(N_OPTIONS)
    expect(results).to_have_attribute("aria-busy", "false")


def test_failed_search_shows_an_error_block_with_a_working_retry(app_page):
    """A non-abort failure replaces the pending state — here the dimmed
    cards — with an error block naming a short reason and a retry that
    re-runs the search. Stale cards are never restored silently."""
    results = app_page.locator("#results")
    app_page.route("**/api/search", lambda route: route.fulfill(status=500, body="boom"))
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    error = app_page.locator("#searchError")
    expect(error).to_be_visible()
    expect(error).to_have_text("Search failed — server error 500. retry")
    expect(results.locator(".result")).to_have_count(0)               # no stale cards
    expect(results).not_to_have_class(UPDATING)
    expect(results).to_have_attribute("aria-busy", "false")
    expect(app_page.locator("#resultsTitle")).to_have_text("Flights")
    expect(app_page.locator("#searchStatus")).to_have_text("Search failed — server error 500")
    app_page.unroute("**/api/search")
    with app_page.expect_response("**/api/search"):
        app_page.click("#retryFailed")                                # the retry is a real search
    expect(results.locator(".result").first).to_be_visible()
    expect(error).to_have_count(0)
    expect(app_page.locator("#resultsTitle")).to_have_text(N_OPTIONS)

    app_page.route("**/api/search", lambda route: route.abort())      # no server at all
    app_page.click("#fParking")
    expect(error).to_have_text("Search failed — the server could not be reached. retry")
    expect(results.locator(".result")).to_have_count(0)


def test_filter_change_while_a_new_destination_is_pending_keeps_the_placeholder(app_page):
    """The query key is compared with the results last RENDERED, not last
    searched. A destination change is pending (placeholder, cards gone);
    toggling a filter now is a search for a query nothing on screen belongs
    to — so the placeholder stays, nothing is dimmed, the title still says
    searching — and the filter search's own response renders normally."""
    results = app_page.locator("#results")
    held = hold_searches(app_page)
    pick_destination(app_page, "copen", "Kastrup")                   # a new query, slow
    placeholder = app_page.locator("#pendingNote")
    expect(placeholder).to_have_text("Searching flights to Copenhagen…")
    wait_for_held(app_page, held, 1)
    app_page.click("#fDirect")                                        # a filter, while it is pending
    expect(placeholder).to_have_text("Searching flights to Copenhagen…")   # the placeholder stays
    expect(results).not_to_have_class(UPDATING)                       # nothing is dimmed
    expect(results.locator(".result")).to_have_count(0)
    expect(app_page.locator("#resultsTitle")).to_have_text("Flights · searching…")
    wait_for_held(app_page, held, 2)
    release(held[1])                                                  # the filter search's response
    expect(results.locator(".result").first).to_be_visible()
    expect(results.locator(".result").first.locator(".code").last).to_have_text("CPH")
    expect(app_page.locator("#hiddenNote")).to_be_visible()           # direct-only applied
    expect(app_page.locator("#resultsTitle")).to_have_text(N_OPTIONS)
    expect(results).to_have_attribute("aria-busy", "false")


# ---- Batch U: price prominence, trade-off wording, breathing room -------
#
# The all-in total is each card's headline number (the score sits beside
# it, smaller); a close race names the trade-off; the To field spans two
# columns from 700px; the airport board collapses and remembers it; the
# desktop column is 960px. Routed responses shape the comparisons: the
# mock provider never produces a tie on its own.


def js_round(x):
    """JavaScript's Math.round (half up) — Python's round() is half-even."""
    return int(math.floor(x + 0.5))


def settled(page):
    expect(page.locator("#results")).to_have_attribute("aria-busy", "false")


def assert_one_line(badge, where):
    """A badge is one line box, a single line tall (U4: an inline span broke
    at its space on narrow phones — "★" on one line, "4.0" on the next)."""
    rects = badge.evaluate("el => el.getClientRects().length")
    height = badge.bounding_box()["height"]
    assert rects == 1 and height < 24, (where, rects, height)


def test_total_price_is_the_headline_and_the_score_sits_beside_it(app_page):
    """Every card's big number is its all-in total — exactly the response's
    cost.total_eur, never a separately computed figure — labelled "true
    cost", with the score beside it at a clearly smaller size, on the right
    of the card. The breakdown line keeps ticket + bag + parking + fuel and
    the door-to-door time but no longer repeats the total."""
    with app_page.expect_response("**/api/search") as got:
        app_page.click("#fParking")                                  # any change re-searches
    data = got.value.json()
    settled(app_page)
    cards = app_page.locator(".result")
    assert cards.count() == len(data["results"]) > 1
    for i, r in enumerate(data["results"]):
        card = cards.nth(i)
        expect(card.locator(".r-headline .r-total-num")).to_have_text(f"€{js_round(r['cost']['total_eur'])}")
        expect(card.locator(".r-headline .r-total-label")).to_have_text("true cost")
        expect(card.locator(".r-headline .r-score .num")).to_have_text(str(js_round(r["score"])))
        line = card.locator(".r-cost").inner_text()
        assert "=" not in line and "cost" not in line, line
        assert re.search(r"ticket €\d+.* \+ parking €\d+ \+ fuel €\d+ · door-to-door \d+h \d\dm", line), line
    first = cards.first
    total_px = float(first.locator(".r-total-num").evaluate("el => parseFloat(getComputedStyle(el).fontSize)"))
    score_px = float(first.locator(".r-score .num").evaluate("el => parseFloat(getComputedStyle(el).fontSize)"))
    assert total_px == 24 and score_px <= 16, (total_px, score_px)
    head = first.locator(".r-headline").bounding_box()
    name = first.locator(".r-airline").bounding_box()
    card_box = first.bounding_box()
    assert head["x"] > name["x"] + name["width"]                       # beside the airline, to the right
    assert abs((head["x"] + head["width"]) - (card_box["x"] + card_box["width"] - 20)) < 4   # flush with the card's right padding
    score = first.locator(".r-score").bounding_box()
    total = first.locator(".r-total-num").bounding_box()
    assert score["x"] + score["width"] <= total["x"]                   # score to the left of the number
    assert abs((score["y"] + score["height"]) - (total["y"] + total["height"])) < 6   # on a common baseline


def test_known_cost_label_is_provisional_and_explained_by_keyboard(app_page):
    """An unpriced bag makes the headline "known cost": the same dashed,
    tap-to-explain treatment as the PROVISIONAL tag, reachable by keyboard
    (role=button, tabindex=0, Enter and Space toggle the explainer). The
    number is still exactly the response's total."""
    def mark_winner_unknown(route):
        resp = route.fetch()
        data = resp.json()
        for res in data.get("results", [])[:1]:
            res["cost"]["bag_eur"] = None
            res["cost"]["bag_unknown"] = True
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", mark_winner_unknown)
    with app_page.expect_response("**/api/search") as got:
        app_page.click("#fParking")
    data = got.value.json()
    settled(app_page)
    first = app_page.locator(".result").first
    label = first.locator(".r-total-label")
    expect(label).to_have_text("known cost")
    expect(label).to_have_class(re.compile(r"\bprovisional\b"))
    expect(label).to_have_attribute("role", "button")
    expect(label).to_have_attribute("tabindex", "0")
    assert label.evaluate("el => getComputedStyle(el).borderTopStyle") == "dashed"
    expect(first.locator(".r-total-num")).to_have_text(f"€{js_round(data['results'][0]['cost']['total_eur'])}")
    tip = app_page.locator("#tooltip")
    label.click()
    expect(tip).to_be_visible()
    expect(tip).to_have_text("Checked-bag price unavailable; total may increase.")
    app_page.click(".tagline")
    expect(tip).to_be_hidden()
    label.focus()
    app_page.keyboard.press("Enter")
    expect(tip).to_be_visible()
    expect(tip).to_contain_text("total may increase")
    expect(label).to_have_attribute("aria-describedby", "tooltip")   # a screen reader hears the explainer
    expect(tip).to_have_attribute("role", "tooltip")
    app_page.keyboard.press("Space")
    expect(tip).to_be_hidden()
    assert label.get_attribute("aria-describedby") is None
    app_page.keyboard.press("Space")
    expect(tip).to_be_visible()
    expect(label).to_have_attribute("aria-describedby", "tooltip")
    app_page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    assert label.get_attribute("aria-describedby") is None
    second = app_page.locator(".result").nth(1).locator(".r-total-label")
    expect(second).to_have_text("true cost")
    expect(second).not_to_have_class(re.compile(r"\bprovisional\b"))
    expect(second).not_to_have_attribute("role", "button")


# A close race, shaped by hand. Default weights are 50/30/10/20 (Σ 110), so
# a breakdown delta d on a component contributes d × w/110 × 100 points.
def shape_tie(data, shape):
    r0, r1 = data["results"][0], data["results"][1]
    r1.clear()
    r1.update(copy.deepcopy(r0))                       # start identical
    r1["flight"]["airline_name"], r1["from_airport"]["airport"]["iata"] = "SAS", "AMS"   # a nameable #2
    r0["score"], r1["score"] = 84.0, 83.0              # the tie: gap < 2
    if shape in ("trade-off", "uncertain"):
        # #1 €78 cheaper, with one stop and 56 minutes slower; #2 direct.
        r0["cost"]["total_eur"], r1["cost"]["total_eur"] = 200.0, 278.0
        r0["door_to_door_minutes"], r1["door_to_door_minutes"] = 400, 344
        r0["flight"]["legs"][0].update(stops=1, via=["CPH"])
        r1["flight"]["legs"][0].update(stops=0, via=[])
        r0["breakdown"] = {"cost": 0.9, "time": 0.5, "comfort": 0.8, "directness": 0.5}
        r1["breakdown"] = {"cost": 0.6, "time": 0.7, "comfort": 0.8, "directness": 1.0}
        if shape == "uncertain":
            r0["cost"]["bag_eur"], r0["cost"]["bag_unknown"] = None, True
    elif shape == "edges":
        # #1 €78 cheaper, nothing else differs.
        r0["cost"]["total_eur"], r1["cost"]["total_eur"] = 200.0, 278.0
        r0["breakdown"]["cost"], r1["breakdown"]["cost"] = 0.9, 0.6
    elif shape == "concedes":
        # #1 ranks first on a comfort edge too small to print (0.05★, below
        # the 0.1★ threshold) and is €30 pricier: a concession and no claim.
        r0["comfort"], r1["comfort"] = 4.05, 4.0
        r0["breakdown"]["comfort"], r1["breakdown"]["comfort"] = 0.85, 0.5
        r0["cost"]["total_eur"], r1["cost"]["total_eur"] = 230.0, 200.0
        r0["breakdown"]["cost"], r1["breakdown"]["cost"] = 0.5, 0.6
    elif shape == "identical":
        pass
    else:
        raise ValueError(shape)
    return data


def why_for(page, shape):
    """Re-search with the top two shaped into `shape`; the winner's why-line."""
    def patch(route):
        resp = route.fetch()
        route.fulfill(response=resp, json=shape_tie(resp.json(), shape))
    page.route("**/api/search", patch)
    with page.expect_response("**/api/search"):
        page.click("#fParking")
    settled(page)
    page.unroute("**/api/search")
    return page.locator(".result").first.locator(".why-line").inner_text()


def test_tie_names_the_trade_off(app_page):
    """Scores 84 and 83, #1 cheaper with one stop and a longer door-to-door,
    #2 direct: the line states what is traded — the win, then "but" the
    concessions, worst first, up to two of each."""
    assert why_for(app_page, "trade-off") == \
        "Tied with #2 (SAS from AMS): €78 cheaper all-in, but 1 more stop and 56m slower."


def test_tie_with_identical_flights_says_nothing_separates_them(app_page):
    """Two cards that differ in nothing but a point of score: no claim, no
    concession, said plainly."""
    assert why_for(app_page, "identical") == \
        "Tied with #2 (SAS from AMS) — nothing meaningful separates them."


def test_tie_with_only_a_win_edges_it(app_page):
    """A tie where #1 concedes nothing keeps "edges it"."""
    assert why_for(app_page, "edges") == \
        "Tied with #2 (SAS from AMS) — edges it: €78 cheaper all-in."


def test_tie_with_only_a_concession_says_so(app_page):
    """A tie where #1's only printable delta is a concession must say that
    #1 gives something up — never "nothing meaningful"."""
    assert why_for(app_page, "concedes") == \
        "Tied with #2 (SAS from AMS): ranks first on balance, though €30 pricier."


def test_tie_wording_leaves_cost_out_when_a_bag_is_unknown(app_page):
    """The cost-uncertain rule holds in the tie branch: with #1's bag
    unpriced, the €78 claim vanishes, the remaining concessions stay, the
    suffix says why — and the card keeps PROVISIONAL and "known cost"."""
    assert why_for(app_page, "uncertain") == (
        "Tied with #2 (SAS from AMS): ranks first on balance, though 1 more stop and 56m slower"
        " — bag price unknown, so cost isn't compared."
    )
    first = app_page.locator(".result").first
    expect(first.locator(".best-tag")).to_have_text("BEST OVERALL · PROVISIONAL")
    expect(first.locator(".r-total-label")).to_have_text("known cost")


def console_rows(page):
    """Each visible console field: the top of its label and of its control
    (the Travellers field's control is its stepper)."""
    return page.evaluate("""() => [...document.querySelectorAll('.console-grid > .field')]
      .filter(f => !f.hidden)
      .map(f => {
        const ctl = f.querySelector('input, select, .stepper');
        const label = f.querySelector(':scope > .field-label').getBoundingClientRect();
        const c = ctl.getBoundingClientRect();
        return { id: ctl.id || 'travellers', labelTop: Math.round(label.top), labelHeight: Math.round(label.height), ctlTop: Math.round(c.top) };
      })""")


@pytest.mark.parametrize("width", [390, 700, 820, 960, 1200])
def test_destination_field_spans_two_columns_from_700px(browser, app_server, width):
    """From 700px up the To field spans two grid columns: at least 300px
    wide, the default and a picked "Stockholm · Stockholm Arlanda (ARN)"
    both unclipped, and every field sharing a row stays level under the
    two-line labels. On a phone it is one column like the others."""
    ctx = browser.new_context(viewport={"width": width, "height": 900})
    page = ctx.new_page()
    try:
        seed_home(page)
        page.goto(app_server)
        page.fill("#date", "2026-09-01")
        page.wait_for_selector(".result", timeout=10000)
        dest = page.locator("#destination")
        unclipped = "el => el.scrollWidth <= el.clientWidth"
        if width < 700:
            assert dest.bounding_box()["width"] == page.locator("#returnDate").bounding_box()["width"]
        else:
            assert dest.bounding_box()["width"] >= 300, dest.bounding_box()
            assert dest.evaluate(unclipped)
            page.fill("#destination", "stock")
            page.locator("#destSuggest button", has_text="Arlanda").click()
            expect(dest).to_have_value("Stockholm · Stockholm Arlanda (ARN)")
            assert dest.evaluate(unclipped)
        fields = console_rows(page)
        rows = {}
        for f in fields:
            rows.setdefault(f["labelTop"], []).append(f)
        for top, group in rows.items():
            assert len({f["ctlTop"] for f in group}) == 1, (width, group)    # level controls per row
        assert len({f["labelHeight"] for f in fields}) == 1, (width, fields)   # every label reserves two lines
        by_id = {f["id"]: f for f in fields}
        assert by_id["location"]["labelTop"] == by_id["destination"]["labelTop"]
        if width >= 820:
            assert by_id["date"]["labelTop"] == by_id["destination"]["labelTop"]
        if width >= 960:
            assert by_id["returnDate"]["labelTop"] == by_id["destination"]["labelTop"]
    finally:
        ctx.close()


@pytest.mark.parametrize("width,expected", [(820, 788), (960, 928), (1200, 960)])
def test_desktop_column_is_960px_and_nothing_changes_below(browser, app_server, width, expected):
    """main, the masthead and the colophon share a 960px maximum (reached from
    992px up; inside the 16px body gutters a 960px viewport gives 928px).
    Below 960px the viewport bounds them exactly as before — at 820px, 788px."""
    ctx = browser.new_context(viewport={"width": width, "height": 900})
    page = ctx.new_page()
    try:
        seed_home(page)
        page.goto(app_server)
        page.wait_for_selector(".result", timeout=10000)
        for sel in ("main", ".masthead", ".colophon"):
            assert page.locator(sel).bounding_box()["width"] == expected, (width, sel)
        cols = page.locator(".console-grid").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length")
        assert cols == (5 if width >= 960 else 4), (width, cols)             # no column gained at 960
    finally:
        ctx.close()


def test_airport_board_collapses_and_remembers(app_page):
    """The board title is a disclosure: its count is the airports in range;
    a click (or Enter/Space on the focused button) hides the rows but never
    the range-limit strip; aria-expanded follows; the choice survives a
    reload."""
    toggle = app_page.locator("#boardToggle")
    rows = app_page.locator(".board-row")
    limit = app_page.locator(".board-limit")
    in_range = app_page.locator(".board-row:not(.out)").count()
    assert in_range > 0 and rows.count() > in_range                     # some rows beyond the limit too
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(toggle).to_have_attribute("aria-controls", "board")
    expect(toggle).to_contain_text(f"Airports on your board · {in_range}")
    expect(rows.first).to_be_visible()
    expect(limit).to_be_visible()

    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    for i in range(rows.count()):
        expect(rows.nth(i)).to_be_hidden()
    expect(limit).to_be_visible()                                       # the range-limit note stays
    assert app_page.evaluate("localStorage.getItem('radius.board.collapsed')") == "1"

    app_page.reload()
    app_page.fill("#date", "2026-09-01")
    app_page.wait_for_selector(".result", timeout=10000)
    expect(toggle).to_have_attribute("aria-expanded", "false")          # remembered
    expect(rows.first).to_be_hidden()
    expect(limit).to_be_visible()

    toggle.focus()
    app_page.keyboard.press("Enter")                                    # keyboard operable
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(rows.first).to_be_visible()
    app_page.keyboard.press("Space")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(rows.first).to_be_hidden()
    app_page.keyboard.press("Space")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    assert app_page.evaluate("localStorage.getItem('radius.board.collapsed')") == "0"
    app_page.reload()
    app_page.wait_for_selector(".result", timeout=10000)
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(rows.first).to_be_visible()


def test_collapsed_board_keeps_the_coverage_note(app_page):
    """Collapsed hides rows, not notes: a search that finds no airports still
    shows the coverage note above the collapsed board, and the next search
    with airports keeps the board collapsed."""
    toggle = app_page.locator("#boardToggle")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    empty = {"airports_in_radius": [], "airports_out_of_radius": [], "results": [],
             "hidden_by_filters": 0, "failed_airports": [], "drive_times_estimated": False,
             "provider": "mock"}
    app_page.route("**/api/search", lambda route: route.fulfill(json=empty))
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    note = app_page.locator(".coverage-note")
    expect(note).to_be_visible()
    expect(note).to_contain_text("No airports found near")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(toggle).to_contain_text("Airports on your board · 0")
    app_page.unroute("**/api/search")
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    settled(app_page)
    expect(note).to_have_count(0)
    expect(toggle).to_have_attribute("aria-expanded", "false")          # still collapsed
    expect(app_page.locator(".board-row").first).to_be_hidden()
    expect(app_page.locator(".board-limit")).to_be_visible()


def test_known_cost_badge_on_touch_keeps_clear_of_the_price_and_stays_tappable(browser, app_server):
    """On a touch device the coarse-pointer rules grow the tap targets. The
    known-cost badge is bordered, so the padding + negative-margin trick
    used elsewhere carried its dashed border across the price (7px, caught
    in review). Its hit area now grows on a pseudo-element: the border ends
    above the price, a tap 13px above or below the box still reaches the
    badge (a 44px target), and the tap opens the explainer."""
    def mark_winner_unknown(route):
        resp = route.fetch()
        data = resp.json()
        for res in data.get("results", [])[:1]:
            res["cost"]["bag_eur"] = None
            res["cost"]["bag_unknown"] = True
        route.fulfill(response=resp, json=data)

    ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    try:
        page.route("**/api/search", mark_winner_unknown)
        seed_home(page)
        page.goto(app_server)
        page.fill("#date", "2026-09-01")
        page.wait_for_selector(".result", timeout=10000)
        first = page.locator(".result").first
        label = first.locator(".r-total-label.provisional")
        num = first.locator(".r-total-num")
        label.scroll_into_view_if_needed()
        lb, nb = label.bounding_box(), num.bounding_box()
        assert lb["y"] + lb["height"] <= nb["y"], (lb, nb)                 # the border never crosses the price
        assert lb["height"] < 24, lb                                       # the box itself stayed small...
        cx = lb["x"] + lb["width"] / 2
        hits = lambda y: page.evaluate(                                    # ...while taps around it still land on it
            "([x, y]) => { const e = document.elementFromPoint(x, y); return !!(e && e.closest('.r-total-label.provisional')); }",
            [cx, y])
        assert hits(lb["y"] - 13) and hits(lb["y"] + lb["height"] + 13), lb
        page.tap(".r-total-label.provisional")
        tip = page.locator("#tooltip")
        expect(tip).to_be_visible()
        expect(tip).to_have_text("Checked-bag price unavailable; total may increase.")
        expect(label).to_have_attribute("aria-describedby", "tooltip")
    finally:
        ctx.close()


@pytest.mark.parametrize("width", [320, 360, 390, 430])
def test_underlined_badges_on_touch_keep_their_underline_under_the_text_and_stay_tappable(browser, app_server, width):
    """U2.1's sibling: the comfort badge and "bag ?" carry a dotted underline,
    and the padding + negative-margin trick carried it 10px below the text
    on touch devices (a 41px box). Their hit areas now grow on a
    pseudo-element too: each box hugs its text (under 24px, so the
    underline sits right under it), a tap 13px above or below the box
    still reaches the badge, and the tap opens the right explainer.
    U4: at every phone width each badge is ONE line box — never "★" on one
    line and "4.0" on the next — on the first card and on every card."""
    def mark_winner_unknown(route):
        resp = route.fetch()
        data = resp.json()
        for res in data.get("results", [])[:1]:
            res["cost"]["bag_eur"] = None
            res["cost"]["bag_unknown"] = True
        route.fulfill(response=resp, json=data)

    ctx = browser.new_context(viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    try:
        page.route("**/api/search", mark_winner_unknown)
        seed_home(page)
        page.goto(app_server)
        page.fill("#date", "2026-09-01")
        page.wait_for_selector(".result", timeout=10000)
        first = page.locator(".result").first
        tip = page.locator("#tooltip")
        split = page.evaluate("""() => [...document.querySelectorAll('.comfort-badge, .bag-unknown')]
            .map((el, i) => [i, el.className, el.getClientRects().length, Math.round(el.getBoundingClientRect().height)])
            .filter(([, , rects, h]) => rects !== 1 || h >= 24)""")
        assert split == [], (width, split)                                     # no badge on any card spans two lines
        for sel, explainer in ((".comfort-badge", "editorial"), (".bag-unknown", "No checked-bag price is available")):
            badge = first.locator(sel)
            badge.scroll_into_view_if_needed()
            assert_one_line(badge, (sel, width))
            bb = badge.bounding_box()
            assert badge.evaluate("el => getComputedStyle(el).borderBottomStyle") == "dotted"
            cx = bb["x"] + bb["width"] / 2
            # Taps around it still land on it. A point may instead fall to a
            # NEIGHBOURING tap target whose own 45px hit area overlaps this
            # one's (at 430px the known-cost badge wraps right under the
            # route line): that is the neighbour's area winning an overlap,
            # not a hole — so the point must land on this badge or on
            # another [data-tip] trigger, never on plain text.
            owner = lambda y: page.evaluate(
                "([x, y, s]) => { const e = document.elementFromPoint(x, y); if (!e) return null;"
                " if (e.closest(s)) return 'self'; const t = e.closest('[data-tip]'); return t ? t.className : 'text:' + e.className; }",
                [cx, y, sel])
            above, below = owner(bb["y"] - 13), owner(bb["y"] + bb["height"] + 13)
            assert above == "self", (sel, width, above, bb)
            assert below == "self" or (below and not below.startswith("text:")), (sel, width, below, bb)
            page.tap(sel)
            expect(tip).to_be_visible()
            expect(tip).to_contain_text(explainer)
            expect(badge).to_have_attribute("aria-describedby", "tooltip")
            page.tap(".tagline")
            expect(tip).to_be_hidden()
    finally:
        ctx.close()


def test_board_renders_expanded_and_toggles_when_storage_is_unavailable(page, app_server):
    """localStorage that throws (private mode, a locked-down browser) means
    expanded, no error, and a toggle that still works for the session."""
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script(
        "Object.defineProperty(window, 'localStorage', { get() { throw new Error('storage disabled'); } });"
    )
    page.goto(app_server)     # storage is blocked: nothing can be remembered, so this is a first visit...
    page.fill("#date", "2026-09-01")
    page.fill("#location", "olden")
    page.locator("#locSuggest button", has_text="Oldenzaal").click()   # ...and the location is chosen by hand
    page.wait_for_selector(".result", timeout=10000)
    assert page.evaluate("() => { try { localStorage; return 'reachable'; } catch (e) { return 'throws'; } }") == "throws"
    toggle = page.locator("#boardToggle")
    rows = page.locator(".board-row")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(rows.first).to_be_visible()
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(rows.first).to_be_hidden()
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(rows.first).to_be_visible()
    assert errors == [], errors


# ---- Batch T1: dates can't contradict each other; validation speaks plainly


def no_requests(page):
    """Hold every /api/search and count what the browser tried to send."""
    sent = []
    page.route("**/api/search", lambda route: sent.append(route))
    return sent


def test_return_follows_a_departure_moved_past_it(app_page):
    """A return is set; the departure then moves past it. The return moves
    with it, keeping the trip length (whole calendar days), its label echo
    follows, and the search succeeds — no request with contradicting dates
    is ever sent. A return still after the new departure is left alone."""
    results = app_page.locator("#results")
    ret = app_page.locator("#returnDate")
    ret_label = app_page.locator("label.field:has(#returnDate) > .field-label")
    app_page.fill("#returnDate", "2026-09-05")                        # a 4-day trip from 1 Sep
    app_page.wait_for_selector(".leg-label", timeout=10000)
    sent = no_requests(app_page)
    app_page.fill("#date", "2026-09-10")                               # past the return
    expect(ret).to_have_value("2026-09-14")                            # same 4 days
    expect(ret_label).to_have_text("RETURN · MON 14 SEP", use_inner_text=True)
    expect(app_page.locator("#searchError")).to_have_count(0)
    wait_for_held(app_page, sent, 1)
    body = sent[0].request.post_data_json
    assert (body["departure_date"], body["return_date"]) == ("2026-09-10", "2026-09-14"), body
    release(sent[0])
    settled(app_page)
    expect(results.locator(".result").first.locator(".leg-label").first).to_contain_text("OUT")
    app_page.unroute("**/api/search")

    with app_page.expect_response("**/api/search"):
        app_page.fill("#date", "2026-09-12")                           # still before the 14th: untouched
    expect(ret).to_have_value("2026-09-14")
    settled(app_page)
    expect(app_page.locator("#searchError")).to_have_count(0)


def test_return_keeps_its_gap_across_a_dst_change(browser, app_server):
    """The gap is counted in calendar days via Date.UTC, so a trip that
    straddles the end of summer time (25 Oct 2026 in Europe/Amsterdam)
    keeps exactly its length when the departure moves — local Date
    subtraction would make those seven days 169 hours and lose a day. A
    return with no usable old gap (none, or on the departure) lands one
    day after the new departure."""
    ctx = browser.new_context(timezone_id="Europe/Amsterdam")
    page = ctx.new_page()
    try:
        seed_home(page)
        page.goto(app_server)
        page.fill("#date", "2026-10-20")
        page.wait_for_selector(".result", timeout=10000)
        page.fill("#returnDate", "2026-10-27")                        # 7 days across the DST change
        page.wait_for_selector(".leg-label", timeout=10000)
        with page.expect_response("**/api/search"):
            page.fill("#date", "2026-10-28")
        expect(page.locator("#returnDate")).to_have_value("2026-11-04")   # exactly 7 days
        settled(page)
        expect(page.locator("#searchError")).to_have_count(0)
        page.fill("#returnDate", "2026-10-28")                        # on the departure: refused (T1.2)...
        expect(page.locator("#searchError")).to_be_visible()
        with page.expect_response("**/api/search"):
            page.fill("#date", "2026-11-10")                          # ...so the old gap is unusable: one day
        expect(page.locator("#returnDate")).to_have_value("2026-11-11")
        settled(page)
        expect(page.locator("#searchError")).to_have_count(0)
    finally:
        ctx.close()


def test_a_return_on_or_before_the_departure_is_refused_before_any_request(app_page):
    """A return typed or picked directly on or before the departure never
    leaves the browser: the error block says so in plain words, with no
    retry (retrying cannot help), the status region announces it, and no
    request is sent. Correcting the return searches normally again."""
    message = "Return date must be after the departure date — adjust the dates above."
    results = app_page.locator("#results")
    sent = no_requests(app_page)
    app_page.fill("#returnDate", "2026-09-01")                        # on the departure
    error = app_page.locator("#searchError")
    expect(error).to_have_text(message)
    expect(app_page.locator("#retryFailed")).to_have_count(0)
    expect(app_page.locator("#searchStatus")).to_have_text(message)
    expect(results.locator(".result")).to_have_count(0)                # no stale cards under the message
    expect(results).to_have_attribute("aria-busy", "false")
    expect(app_page.locator("#resultsTitle")).to_have_text("Flights")
    app_page.fill("#returnDate", "2026-08-20")                        # before it
    expect(error).to_have_text(message)
    app_page.wait_for_timeout(400)
    assert sent == [], "a contradicting pair of dates reached the network"
    app_page.unroute("**/api/search")
    with app_page.expect_response("**/api/search"):
        app_page.fill("#returnDate", "2026-09-05")                    # corrected
    settled(app_page)
    expect(error).to_have_count(0)
    expect(results.locator(".result").first.locator(".leg-label").first).to_contain_text("OUT")


def test_a_422_is_explained_in_plain_language_without_a_retry(app_page):
    """The server's backstop speaks plainly too. A 422 whose detail names
    the known contradiction shows the friendly sentence; any other detail
    is quoted after "Please check the search fields", field first, without
    Pydantic's "Value error, " prefix; a string detail is quoted as is.
    None of them offers a retry; the status region announces each. A 500
    still reads "Search failed — server error 500" with a retry."""
    message = "Return date must be after the departure date — adjust the dates above."
    error = app_page.locator("#searchError")
    status = app_page.locator("#searchStatus")

    def reject(detail):
        return lambda route: route.fulfill(status=422, json={"detail": detail})

    app_page.route("**/api/search", reject([{"type": "value_error", "loc": ["body"],
                                             "msg": "Value error, return_date must be after departure_date",
                                             "input": {}}]))
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    expect(error).to_have_text(message)
    expect(app_page.locator("#retryFailed")).to_have_count(0)
    expect(status).to_have_text(message)
    expect(app_page.locator("#results")).to_have_attribute("aria-busy", "false")
    app_page.unroute("**/api/search")

    app_page.route("**/api/search", reject([{"type": "less_than_equal", "loc": ["body", "radius_minutes"],
                                             "msg": "Input should be less than or equal to 180", "input": 999}]))
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    expect(error).to_have_text("Please check the search fields — radius_minutes: Input should be less than or equal to 180.")
    expect(app_page.locator("#retryFailed")).to_have_count(0)
    app_page.unroute("**/api/search")

    app_page.route("**/api/search", reject("Unknown destination"))     # the string form
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    expect(error).to_have_text("Please check the search fields — Unknown destination.")
    expect(status).to_have_text("Please check the search fields — Unknown destination.")
    app_page.unroute("**/api/search")

    app_page.route("**/api/search", lambda route: route.fulfill(status=500, body="boom"))
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    expect(error).to_have_text("Search failed — server error 500. retry")   # unchanged
    expect(app_page.locator("#retryFailed")).to_be_visible()


def test_footer_names_the_provider_only_after_a_response(page, app_server):
    """The colophon never claims a data source it has not heard from: while
    the first search is pending it reads "data: —", and the response fills
    it in. (The live site must never show "mock provider" before a
    successful search.)"""
    held = hold_searches(page)
    seed_home(page)
    page.goto(app_server)
    note = page.locator("#providerNote")
    expect(note).to_have_text("data: —")
    expect(page.locator("#pendingNote")).to_be_visible()
    wait_for_held(page, held, 1)
    expect(note).to_have_text("data: —")                               # still, while pending
    release(held[0])
    expect(note).to_have_text(re.compile(r"^1 adult · \d+ airports? · data: mock provider$"))


def test_an_older_delayed_422_never_disturbs_a_newer_search(app_page):
    """Search A is held; search B (another destination) starts and succeeds
    at once. A then resolves with a 422. Its explanation belongs to a search
    that no longer owns the screen: B's cards, title and status region stay
    exactly as they were and no error block appears."""
    results = app_page.locator("#results")
    held = []

    def hold_first_only(route):
        if held:
            route.fulfill(response=route.fetch())                      # B and later: served at once
        else:
            held.append(route)                                         # A: held back

    app_page.route("**/api/search", hold_first_only)
    pick_destination(app_page, "copen", "Kastrup")                     # A
    wait_for_held(app_page, held, 1)
    with app_page.expect_response("**/api/search"):
        pick_destination(app_page, "oslo", "Gardermoen")               # B, fast
    settled(app_page)
    expect(results.locator(".result").first.locator(".code").last).to_have_text("OSL")
    title = app_page.locator("#resultsTitle").text_content()
    status = app_page.locator("#searchStatus").text_content()
    count = results.locator(".result").count()
    assert count > 0 and N_OPTIONS.match(title), (count, title)
    try:
        held[0].fulfill(status=422, json={"detail": [{"type": "value_error", "loc": ["body"],
                                                      "msg": "Value error, return_date must be after departure_date",
                                                      "input": {}}]})
    except Exception:
        pass   # the browser abandoned A when B began — that IS the late-arrival case
    app_page.wait_for_timeout(400)
    expect(results.locator(".result")).to_have_count(count)            # nothing changed
    expect(results.locator(".result").first.locator(".code").last).to_have_text("OSL")
    expect(app_page.locator("#resultsTitle")).to_have_text(title)
    expect(app_page.locator("#searchStatus")).to_have_text(status)
    expect(app_page.locator("#searchError")).to_have_count(0)
    expect(results).to_have_attribute("aria-busy", "false")


def test_return_keeps_its_gap_across_a_year_boundary(app_page):
    """A five-day trip over New Year (28 Dec 2026 -> 2 Jan 2027); the
    departure moves to 5 Jan 2027 -> the return is 10 Jan 2027, still five
    days, and both label echoes spell the new year as ’27."""
    from datetime import date
    suffix = "" if date.today().year == 2027 else " ’27"
    ret = app_page.locator("#returnDate")
    dep_label = app_page.locator("label.field:has(#date) > .field-label")
    ret_label = app_page.locator("label.field:has(#returnDate) > .field-label")
    with app_page.expect_response("**/api/search"):
        app_page.fill("#date", "2026-12-28")
    with app_page.expect_response("**/api/search"):
        app_page.fill("#returnDate", "2027-01-02")                     # 5 days
    app_page.wait_for_selector(".leg-label", timeout=10000)
    with app_page.expect_response("**/api/search") as moved:
        app_page.fill("#date", "2027-01-05")                           # past the return, into the new year
    expect(ret).to_have_value("2027-01-10")                            # same 5 days
    sent = moved.value.request.post_data_json                          # ...and that is what was searched
    assert (sent["departure_date"], sent["return_date"]) == ("2027-01-05", "2027-01-10")
    expect(dep_label).to_have_text("DEPARTURE · TUE 5 JAN" + suffix, use_inner_text=True)
    expect(ret_label).to_have_text("RETURN · SUN 10 JAN" + suffix, use_inner_text=True)
    settled(app_page)
    expect(app_page.locator("#searchError")).to_have_count(0)
    expect(app_page.locator(".result").first.locator(".leg-label").first).to_contain_text("OUT")


# ---------- Batch P: travellers (adults) ----------

def js_round(x):
    """Math.round, as app.js's eur() does it (Python's round() is banker's)."""
    return math.floor(x + 0.5)


def record_search_bodies(page):
    """The JSON body of every /api/search request sent from now on."""
    bodies = []
    page.on("request", lambda req: bodies.append(req.post_data_json)
            if req.method == "POST" and req.url.endswith("/api/search") else None)
    return bodies


def footer_for(adults):
    return re.compile(rf"^{adults} adult{'' if adults == 1 else 's'} · \d+ airports? · data: mock provider$")


def apply_travellers(page, clicks=1):
    """Step the adults up ``clicks`` times, press Apply, return the response's JSON."""
    for _ in range(clicks):
        page.click("#adultsPlus")
    with page.expect_response("**/api/search") as resp:
        page.click("#adultsApply")
    data = resp.value.json()
    expect(page.locator("#results")).to_have_attribute("aria-busy", "false")
    return data


def test_travellers_stepper_runs_from_one_to_nine_and_is_labelled(app_page):
    """− / + with the number between, 1 to 9, each end disabled; the group
    is "Travellers", the number "Adults", the buttons say what they do."""
    bodies = record_search_bodies(app_page)
    group = app_page.locator(".travellers-field")
    expect(group).to_have_attribute("role", "group")
    expect(app_page.locator("#" + group.get_attribute("aria-labelledby"))).to_have_text("Travellers")
    out, minus, plus = app_page.locator("#adultsOut"), app_page.locator("#adultsMinus"), app_page.locator("#adultsPlus")
    expect(out).to_have_attribute("aria-label", "Adults")
    expect(minus).to_have_attribute("aria-label", "Fewer adults")
    expect(plus).to_have_attribute("aria-label", "More adults")
    expect(out).to_have_text("1")
    expect(app_page.locator("#adultsUnit")).to_have_text("adult")
    expect(minus).to_be_disabled()
    expect(plus).to_be_enabled()
    for n in range(2, 10):
        plus.click()
        expect(out).to_have_text(str(n))
    expect(app_page.locator("#adultsUnit")).to_have_text("adults")
    expect(plus).to_be_disabled()                                    # nine is the ceiling
    app_page.evaluate("document.getElementById('adultsPlus').click()")
    expect(out).to_have_text("9")
    for n in range(8, 0, -1):
        minus.click()
        expect(out).to_have_text(str(n))
    expect(minus).to_be_disabled()                                   # one is the floor
    app_page.wait_for_timeout(400)                                   # past the 250 ms debounce
    assert bodies == []                                              # sixteen clicks, not one search


def test_changing_travellers_searches_only_on_apply(app_page):
    """Stepping changes the number, not the results; Apply — enabled only
    while there is something to apply — runs exactly ONE search, carrying
    the adults."""
    bodies = record_search_bodies(app_page)
    apply = app_page.locator("#adultsApply")
    cards_before = app_page.locator("#results").inner_html()
    expect(apply).to_be_disabled()                                   # nothing to apply yet
    expect(app_page.locator("#providerNote")).to_have_text(footer_for(1))
    app_page.click("#adultsPlus")
    app_page.click("#adultsPlus")
    expect(app_page.locator("#adultsOut")).to_have_text("3")
    expect(apply).to_be_enabled()
    app_page.wait_for_timeout(400)
    assert bodies == []                                              # no search per click
    assert app_page.locator("#results").inner_html() == cards_before
    with app_page.expect_response("**/api/search"):
        apply.click()
    settled(app_page)
    assert [b["adults"] for b in bodies] == [3]                      # exactly one request, for three
    expect(apply).to_be_disabled()
    expect(app_page.locator("#providerNote")).to_have_text(footer_for(3))
    app_page.click("#adultsMinus")                                   # back towards the applied number...
    expect(apply).to_be_enabled()
    app_page.click("#adultsPlus")                                    # ...and at it: nothing to apply
    expect(apply).to_be_disabled()
    assert len(bodies) == 1


def test_every_other_search_trigger_carries_the_number_shown(app_page):
    """One search path: a search started by anything else (here a toggle)
    asks for the adults the stepper shows — the form and the request never
    disagree — and leaves nothing to apply."""
    bodies = record_search_bodies(app_page)
    app_page.click("#adultsPlus")
    expect(app_page.locator("#adultsApply")).to_be_enabled()
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    settled(app_page)
    assert [b["adults"] for b in bodies] == [2]
    expect(app_page.locator("#adultsApply")).to_be_disabled()
    expect(app_page.locator("#providerNote")).to_have_text(footer_for(2))
    expect(app_page.locator(".r-party").first).to_contain_text("for 2 adults")


def test_a_party_change_is_a_new_query_not_a_re_ranking(app_page):
    """Other travellers means other fares: the old cards go and the
    placeholder shows (queryKey carries the adults). A filter change for
    the same party still only dims."""
    results = app_page.locator("#results")
    held = hold_searches(app_page)
    app_page.click("#adultsPlus")
    app_page.click("#adultsApply")
    expect(app_page.locator("#pendingNote")).to_be_visible()
    expect(results.locator(".result")).to_have_count(0)              # one-adult cards never linger as two-adult results
    expect(results).not_to_have_class(UPDATING)
    wait_for_held(app_page, held, 1)
    release(held[0])
    expect(results.locator(".r-party").first).to_contain_text("for 2 adults")
    app_page.click("#fParking")                                      # same party, re-priced
    expect(results).to_have_class(UPDATING)
    expect(app_page.locator("#pendingNote")).to_have_count(0)
    wait_for_held(app_page, held, 2)
    release(held[1])
    expect(results).not_to_have_class(UPDATING)
    expect(results.locator(".r-party").first).to_contain_text("for 2 adults")


def test_an_older_one_adult_response_never_overwrites_two_adult_results(app_page):
    """Ownership: a one-adult search is still on its way when a two-adult
    search starts and finishes. The old answer arriving afterwards changes
    nothing — cards, averages, footer and status stay two-adult."""
    results = app_page.locator("#results")
    held = hold_searches(app_page)
    app_page.click("#fParking")                                      # search A: one adult, held
    wait_for_held(app_page, held, 1)
    app_page.click("#adultsPlus")
    app_page.click("#adultsApply")                                   # search B: two adults
    wait_for_held(app_page, held, 2)
    assert (held[0].request.post_data_json["adults"], held[1].request.post_data_json["adults"]) == (1, 2)
    release(held[1])
    expect(results).to_have_attribute("aria-busy", "false")
    n_cards = results.locator(".result").count()
    assert n_cards > 1
    expect(results.locator(".r-party")).to_have_count(n_cards)
    expect(app_page.locator("#providerNote")).to_have_text(footer_for(2))
    expect(app_page.locator("#searchStatus")).to_have_text(re.compile(r"^\d+ options? for 2 adults$"))
    snapshot = (results.inner_html(), app_page.locator("#providerNote").text_content(),
                app_page.locator("#searchStatus").text_content())
    release_late(held[0])                                            # the one-adult answer, late
    app_page.wait_for_timeout(400)
    assert (results.inner_html(), app_page.locator("#providerNote").text_content(),
            app_page.locator("#searchStatus").text_content()) == snapshot
    expect(results.locator(".r-party").first).to_contain_text("for 2 adults")


def test_an_unapplied_change_survives_the_pending_searchs_answer(app_page):
    """Two adults are being searched; the stepper moves on to three, not
    applied. The answer is labelled from the RESPONSE — two adults — and
    Apply stays enabled: finishing a search doesn't use up a newer choice."""
    bodies = record_search_bodies(app_page)
    held = hold_searches(app_page)
    app_page.click("#adultsPlus")
    app_page.click("#adultsApply")                                   # two adults, held
    wait_for_held(app_page, held, 1)
    expect(app_page.locator("#adultsApply")).to_be_disabled()
    app_page.click("#adultsPlus")                                    # three shown, not applied
    expect(app_page.locator("#adultsOut")).to_have_text("3")
    expect(app_page.locator("#adultsApply")).to_be_enabled()
    app_page.wait_for_timeout(400)
    assert len(held) == 1                                            # stepping searched nothing
    release(held[0])
    results = app_page.locator("#results")
    expect(results).to_have_attribute("aria-busy", "false")
    expect(results.locator(".r-party").first).to_contain_text("for 2 adults")
    expect(results.locator(".r-cost").first).to_contain_text("for 2")
    expect(app_page.locator("#providerNote")).to_have_text(footer_for(2))
    expect(app_page.locator("#searchStatus")).to_have_text(re.compile(r"for 2 adults$"))
    expect(app_page.locator("#adultsOut")).to_have_text("3")         # the form still shows the newer choice
    expect(app_page.locator("#adultsApply")).to_be_enabled()         # ...and it is still there to apply
    app_page.unroute("**/api/search")
    with app_page.expect_response("**/api/search"):
        app_page.click("#adultsApply")
    settled(app_page)
    assert [b["adults"] for b in bodies] == [2, 3]
    expect(app_page.locator("#providerNote")).to_have_text(footer_for(3))


def test_two_adults_show_the_party_total_and_a_labelled_average(app_page):
    """The headline stays the true cost — now the party's — and right under
    it one labelled line says who it is for and the average per person. The
    cost line says "for 2", prices or includes the bags (plural), and marks
    parking and fuel as one car's."""
    one = {r["flight"]["id"]: r["cost"] for r in app_page.evaluate(
        """async () => (await (await fetch('/api/search', {method: 'POST', headers: {'Content-Type': 'application/json'},
             body: JSON.stringify({lat: 52.3127, lon: 6.9291, radius_minutes: 120, destination: 'ARN',
                                   departure_date: '2026-09-01', trip_days: 4})})).json()).results""")}
    data = apply_travellers(app_page)
    assert data["adults"] == 2 and len(data["results"]) > 1
    cards = app_page.locator(".result")
    expect(cards).to_have_count(len(data["results"]))
    for i, res in enumerate(data["results"]):
        cost, card = res["cost"], cards.nth(i)
        assert cost["passengers"] == 2
        expect(card.locator(".r-total-num")).to_have_text(f"€{js_round(cost['total_eur'])}")
        expect(card.locator(".r-total-label")).to_have_text("true cost")
        expect(card.locator(".r-party")).to_have_text(
            f"for 2 adults · avg €{js_round(cost['per_person_eur'])} per person")
        line = card.locator(".r-cost").inner_text()
        assert f"ticket €{js_round(cost['ticket_eur'])} for 2" in line, line
        assert "(one car)" in line, line
        assert len(re.findall(r"\(bags included\)|\+ bags €\d+", line)) == 1, line
        assert not re.search(r"\(bag included\)|\+ bag €", line), line          # never the singular for a party
    # The car is shared: same flight, two adults -> same parking and fuel, more ticket.
    shared = [(one[r["flight"]["id"]], r["cost"]) for r in data["results"] if r["flight"]["id"] in one]
    assert shared
    for single, party in shared:
        assert (party["parking_eur"], party["fuel_eur"]) == (single["parking_eur"], single["fuel_eur"])
        assert party["ticket_eur"] > single["ticket_eur"]


def test_party_average_says_so_when_the_bags_are_not_priced(app_page):
    """An average that leaves required bags out must not read as complete:
    with the bag price unknown the party line adds "bags extra, price
    unknown", next to the "known cost" label."""
    def mark_winner_unknown(route):
        resp = route.fetch()
        data = resp.json()
        for res in data.get("results", [])[:1]:
            res["cost"]["bag_eur"] = None
            res["cost"]["bag_unknown"] = True
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", mark_winner_unknown)
    data = apply_travellers(app_page)
    assert data["adults"] == 2
    first, second = app_page.locator(".result").nth(0), app_page.locator(".result").nth(1)
    expect(first.locator(".r-total-label")).to_have_text("known cost")
    expect(first.locator(".r-party")).to_have_text(
        re.compile(r"^for 2 adults · avg €\d+ per person · bags extra, price unknown$"))
    expect(first.locator(".r-cost")).to_contain_text("bag ?")
    expect(second.locator(".r-party")).to_have_text(re.compile(r"^for 2 adults · avg €\d+ per person$"))


def test_one_adult_shows_no_party_wording(app_page):
    """For one traveller the cards are what they always were: no party
    line, no "for 1", no "(one car)", singular bag wording. The only
    additions are the footer's "1 adult" and the toggle's exact label."""
    assert app_page.locator(".result").count() > 1
    expect(app_page.locator(".r-party")).to_have_count(0)
    for text in app_page.locator(".r-cost").all_inner_texts():
        assert re.match(r"^ticket €\d+( \(bag included\)| \+ bag €\d+| \+ bag \?)? \+ parking €\d+ \+ fuel €\d+\s+· ", text), text
        assert "one car" not in text and "bags" not in text and " for " not in text, text
    expect(app_page.locator("#searchStatus")).to_have_text(re.compile(r"^\d+ options?$"))
    expect(app_page.locator("#providerNote")).to_have_text(footer_for(1))
    expect(app_page.locator("#fBag")).to_have_text("One checked bag per traveller")


def test_footer_states_the_party_and_the_airports_of_the_response(app_page):
    data = apply_travellers(app_page, clicks=3)
    assert data["adults"] == 4
    n = len(data["airports_in_radius"])
    expect(app_page.locator("#providerNote")).to_have_text(
        f"4 adults · {n} airport{'' if n == 1 else 's'} · data: mock provider")


@pytest.mark.parametrize("width", [320, 360, 390])
def test_travellers_and_the_party_line_fit_a_phone(browser, app_server, width):
    """Phone widths, touch: the stepper's buttons are 44px targets inside
    the console; nothing scrolls sideways; the headline keeps its size and
    stays inside the card with the party line under it — also in its
    longest form (bags unpriced) — and no part of that line splits."""
    def mark_winner_unknown(route):
        resp = route.fetch()
        data = resp.json()
        for res in data.get("results", [])[:1]:
            res["cost"]["bag_eur"] = None
            res["cost"]["bag_unknown"] = True
        route.fulfill(response=resp, json=data)

    ctx = browser.new_context(viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    try:
        page.route("**/api/search", mark_winner_unknown)
        seed_home(page)
        page.goto(app_server)
        page.fill("#date", "2026-09-01")
        page.wait_for_selector(".result", timeout=10000)
        console = page.locator(".console").bounding_box()
        for sel in ("#adultsMinus", "#adultsPlus", "#adultsApply"):
            box = page.locator(sel).bounding_box()
            assert box["height"] >= 44, (sel, width, box)
            assert box["x"] >= console["x"] and box["x"] + box["width"] <= console["x"] + console["width"], (sel, width, box)
        assert page.locator("#adultsMinus").bounding_box()["width"] >= 44
        assert page.locator("#adultsPlus").bounding_box()["width"] >= 44
        bag_chip = page.locator("#fBag").bounding_box()
        assert bag_chip["x"] + bag_chip["width"] <= console["x"] + console["width"], (width, bag_chip)
        page.locator("#adultsPlus").tap()
        with page.expect_response("**/api/search"):
            page.locator("#adultsApply").tap()
        page.wait_for_selector(".r-party", timeout=10000)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), width   # no sideways scroll
        problems = page.evaluate("""() => [...document.querySelectorAll('.result')].map((card, i) => {
            const c = card.getBoundingClientRect();
            const inside = (el) => { const r = el.getBoundingClientRect(); return r.left >= c.left - 0.5 && r.right <= c.right + 0.5; };
            const head = card.querySelector('.r-headline'), party = card.querySelector('.r-party'), num = card.querySelector('.r-total-num');
            const bad = [];
            if (!inside(head)) bad.push('headline outside the card');
            if (!party || !inside(party)) bad.push('party line missing or outside the card');
            if (party && party.getBoundingClientRect().top < num.getBoundingClientRect().bottom - 0.5) bad.push('party line not under the number');
            if (getComputedStyle(num).fontSize !== '24px') bad.push('headline number resized: ' + getComputedStyle(num).fontSize);
            if (num.getClientRects().length !== 1) bad.push('headline number split');
            for (const part of card.querySelectorAll('.r-party .nb')) if (part.getClientRects().length !== 1) bad.push('split: ' + part.textContent);
            return bad.length ? [i, bad] : null;
          }).filter(Boolean)""")
        assert problems == [], (width, problems)
        expect(page.locator(".result").first.locator(".r-party")).to_contain_text("bags extra, price unknown")
    finally:
        ctx.close()


# ---------- Batch H: the booking hand-off ----------
#
# The browser only CONSUMES the hand-off the server sends (kind, label, url,
# note): what the server builds for which airline, party and bag toggle is
# tested in tests/test_handoff.py through /api/search. Here the page gets
# FIXED payloads for the three kinds and for "no link", and is checked for
# what it does with them.

HANDOFF_SEARCH = {
    "kind": "search", "label": "Search on airline site",
    "url": ("https://www.flysas.com/en/book-new/revenue/flights?origin=AMS&destination=ARN"
            "&outboundDate=2026-11-26&inboundDate=2026-11-30&adults=2&youths=0&children=0&infants=0"),
    "note": ("Opens SAS with your route, dates and travellers filled in. Compare the same flights with one "
             "checked bag per traveller: our €588 covers tickets and bags; the airline may include bags in "
             "a fare or sell them separately. This itinerary includes flights marketed by another airline. "
             "You may not find the exact combination on the airline's site."),
}
HANDOFF_SITE = {
    "kind": "site", "label": "Visit airline website", "url": "https://www.klm.nl/",
    "note": ("Opens the KLM website. You'll need to enter the route and dates yourself. "
             "Prices and seats on the airline's site may differ."),
}
HANDOFF_PROVIDER = {
    "kind": "provider", "label": "Open on example.com", "url": "https://example.com/book/AMSARN0",
    "note": "Opens the link our flight-data supplier attached to this fare.",
}


# A supplier hostname far wider than a phone card: the label must wrap, not
# push the card (or the page) sideways. No hyphens: nothing in it is a natural
# break point, so only overflow-wrap can fold it.
LONG_HOST = "reservations.bookingpartnerflightsandholidaysinternational.exampletravelgroupworldwide.example"
HANDOFF_PROVIDER_LONG = {**HANDOFF_PROVIDER, "label": f"Open on {LONG_HOST}",
                         "url": f"https://{LONG_HOST}/deal?id=7"}


def with_handoffs(page, handoffs, first_bag_unknown=False):
    """From now on every search response carries these hand-offs on its first
    cards, in order (None = no link); every later card gets none."""
    def patch(route):
        resp = route.fetch()
        data = resp.json()
        for i, res in enumerate(data.get("results", [])):
            res["handoff"] = handoffs[i] if i < len(handoffs) else None
        if first_bag_unknown and data.get("results"):
            data["results"][0]["cost"]["bag_eur"] = None
            data["results"][0]["cost"]["bag_unknown"] = True
        route.fulfill(response=resp, json=data)
    page.route("**/api/search", patch)


def test_mock_cards_offer_the_suppliers_link_and_never_say_book(app_page):
    """Mock fares carry a supplier link, so every card shows "Open on
    example.com ↗" — the old "book ↗" is gone from the page — opening in a
    new tab with no opener and no referrer, with the supplier note only."""
    cards = app_page.locator(".result")
    n = cards.count()
    assert n > 1
    links = app_page.locator(".r-handoff .handoff-link")
    expect(links).to_have_count(n)
    for i in range(n):
        link = cards.nth(i).locator(".handoff-link")
        expect(link).to_have_text("Open on example.com ↗")
        assert link.get_attribute("href").startswith("https://example.com/book/")
        assert link.get_attribute("target") == "_blank"
        assert link.get_attribute("rel") == "noopener noreferrer"
        expect(cards.nth(i).locator(".handoff-note")).to_have_text(
            "Opens the link our flight-data supplier attached to this fare.")
    assert not re.search(r"\bbook\b", app_page.locator("#results").inner_text(), re.I)
    expect(app_page.locator(".book-link")).to_have_count(0)


def test_each_kind_of_handoff_renders_its_own_label_link_and_note(app_page):
    """search / site / provider / none, as the server would send them: the
    label with ONE arrow added by the page, the exact URL, the note word for
    word under it — and for "no link" nothing at all, not an empty row."""
    assert app_page.locator(".result").count() >= 5
    with_handoffs(app_page, [HANDOFF_SEARCH, HANDOFF_SITE, HANDOFF_PROVIDER, None])
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    settled(app_page)
    cards = app_page.locator(".result")
    for i, payload in enumerate([HANDOFF_SEARCH, HANDOFF_SITE, HANDOFF_PROVIDER]):
        block = cards.nth(i).locator(".r-handoff")
        expect(block).to_have_count(1)
        link = block.locator("a.handoff-link")
        expect(link).to_have_text(payload["label"] + " ↗")
        assert link.inner_text().count("↗") == 1                     # the arrow once, added here
        assert link.get_attribute("href") == payload["url"]          # & in the query survives escaping
        assert link.get_attribute("target") == "_blank"
        assert link.get_attribute("rel") == "noopener noreferrer"
        expect(block.locator(".handoff-note")).to_have_text(payload["note"])
        # ...under the cost line, inside the card.
        assert block.bounding_box()["y"] >= cards.nth(i).locator(".r-cost").bounding_box()["y"]
    expect(cards.nth(0).locator(".handoff-link")).to_have_text("Search on airline site ↗")
    expect(cards.nth(1).locator(".handoff-link")).to_have_text("Visit airline website ↗")
    expect(cards.nth(2).locator(".handoff-link")).to_have_text("Open on example.com ↗")
    for i in range(3, cards.count()):                                # no entry for this airline
        expect(cards.nth(i).locator(".r-handoff")).to_have_count(0)
        expect(cards.nth(i).locator("a")).to_have_count(0)
    expect(app_page.locator(".r-handoff")).to_have_count(3)


def test_the_page_follows_whatever_note_the_response_carries(app_page):
    """The note belongs to the response on screen: when the next response
    brings another note for the same card (the server writes a different
    comparison sentence when the bag toggle changes), the page shows that
    one — it keeps nothing and composes nothing itself."""
    toggle_off = {**HANDOFF_SEARCH, "note": ("Opens SAS with your route, dates and travellers filled in. "
                                             "Prices and seats on the airline's site may differ.")}

    def by_toggle(route):
        resp = route.fetch()
        data = resp.json()
        wanted = route.request.post_data_json["filters"]["include_bag"]
        for res in data.get("results", []):
            res["handoff"] = HANDOFF_SEARCH if wanted else toggle_off
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", by_toggle)
    note = app_page.locator(".result").first.locator(".handoff-note")
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    expect(note).to_have_text(HANDOFF_SEARCH["note"])
    with app_page.expect_response("**/api/search"):
        app_page.click("#fBag")                                      # bag toggle off
    expect(note).to_have_text(toggle_off["note"])
    with app_page.expect_response("**/api/search"):
        app_page.click("#fBag")                                      # ...and on again
    expect(note).to_have_text(HANDOFF_SEARCH["note"])


def test_handoff_text_is_text_and_a_url_that_is_not_http_renders_nothing(app_page):
    """The page's last check: label and note are escaped, and a hand-off
    whose URL is not http(s) is not rendered at all — no link, no note."""
    hostile = {"kind": "site", "label": '<img src=x onerror="window.__pwned = 1">Visit',
               "url": "https://www.klm.nl/?a=1&b=<2>\"", "note": '<b>Opens</b> the KLM website & more "quoted"'}
    bad_urls = ["javascript:alert(1)", "//example.com/x", "/relative", "", "data:text/html,x", None]
    with_handoffs(app_page, [hostile] + [{**HANDOFF_SITE, "url": u} for u in bad_urls])
    assert app_page.locator(".result").count() >= 2
    with app_page.expect_response("**/api/search"):
        app_page.click("#fParking")
    settled(app_page)
    cards = app_page.locator(".result")
    first = cards.first.locator(".r-handoff")
    expect(first.locator(".handoff-link")).to_have_text('<img src=x onerror="window.__pwned = 1">Visit ↗')
    expect(first.locator(".handoff-note")).to_have_text('<b>Opens</b> the KLM website & more "quoted"')
    assert first.locator(".handoff-link").get_attribute("href") == hostile["url"]
    expect(first.locator("img, b")).to_have_count(0)
    assert app_page.evaluate("window.__pwned") is None
    expect(app_page.locator(".r-handoff")).to_have_count(1)          # none of the non-http ones rendered
    expect(app_page.locator('a[href^="javascript"], a[href^="data"]')).to_have_count(0)


@pytest.mark.parametrize("width", [320, 360, 390])
def test_handoff_fits_a_phone_and_leaves_the_bag_tooltip_alone(browser, app_server, width):
    """Phone widths, touch. The link is a 44px tap target and the block stays
    inside the card — no sideways scroll, every card as wide as before —
    also when the label is a supplier hostname much wider than the card: it
    wraps inside its 44px-or-taller row instead of overflowing. And
    the link's tap area is its own box: it reaches no higher than the block
    it sits in, so it can never take a tap meant for "bag ?" in the cost
    line above — checked where the two naturally sit, and again with "bag ?"
    forced onto the line directly above the link (the worst case)."""
    ctx = browser.new_context(viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    try:
        seed_home(page)
        page.goto(app_server)
        page.fill("#date", "2026-09-01")
        page.wait_for_selector(".result", timeout=10000)
        assert page.locator(".result").count() >= 4
        widths_before = page.evaluate(
            "[...document.querySelectorAll('.result')].map(c => Math.round(c.getBoundingClientRect().width))")

        with_handoffs(page, [HANDOFF_SEARCH, HANDOFF_SITE, HANDOFF_PROVIDER_LONG, None], first_bag_unknown=True)
        with page.expect_response("**/api/search"):
            page.locator("#fParking").tap()
        page.wait_for_selector(".bag-unknown", timeout=10000)
        expect(page.locator("#results")).to_have_attribute("aria-busy", "false")

        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), width
        assert page.evaluate(
            "[...document.querySelectorAll('.result')].map(c => Math.round(c.getBoundingClientRect().width))"
        ) == widths_before                                               # the note widened no card
        problems = page.evaluate("""() => [...document.querySelectorAll('.result')].map((card, i) => {
            const c = card.getBoundingClientRect(), block = card.querySelector('.r-handoff');
            if (!block) return null;
            const bad = [], link = block.querySelector('.handoff-link'), note = block.querySelector('.handoff-note');
            const cost = card.querySelector('.r-cost').getBoundingClientRect();
            for (const [name, el] of [['block', block], ['link', link], ['note', note]]) {
              const r = el.getBoundingClientRect();
              if (r.left < c.left - 0.5 || r.right > c.right + 0.5) bad.push(name + ' outside the card');
            }
            const l = link.getBoundingClientRect();
            if (l.height < 44) bad.push('link tap target ' + l.height + 'px');
            if (link.scrollWidth > link.clientWidth + 1) bad.push('label overflows its link box');
            if (l.width > block.getBoundingClientRect().width + 0.5) bad.push('link wider than its block');
            if (l.top < cost.bottom - 0.5) bad.push('link box reaches into the cost line');
            if (l.top < block.getBoundingClientRect().top - 0.5) bad.push('link box reaches above its block');
            for (const pseudo of ['::before', '::after'])
              if (getComputedStyle(link, pseudo).content !== 'none') bad.push('link has a ' + pseudo + ' hit area');
            if (note.getBoundingClientRect().top < l.bottom - 0.5) bad.push('note under the link overlaps it');
            return bad.length ? [i, bad] : null;
          }).filter(Boolean)""")
        assert problems == [], (width, problems)

        # The long hostname really is wider than the card in one line (so it
        # HAD to wrap), it is all there, and its row is still a 44px target.
        long_link = page.locator(".result").nth(2).locator(".handoff-link")
        expect(long_link).to_have_text(f"Open on {LONG_HOST} ↗")
        one_line, available = long_link.evaluate("""el => {
            const probe = el.cloneNode(true);
            probe.style.cssText = 'position:absolute; visibility:hidden; white-space:nowrap; max-width:none; overflow-wrap:normal';
            el.parentElement.appendChild(probe);
            const w = probe.getBoundingClientRect().width;
            probe.remove();
            return [w, el.parentElement.getBoundingClientRect().width];
        }""")
        assert one_line > available, (width, one_line, available)
        box = long_link.bounding_box()
        assert box["height"] >= 44 and box["width"] <= available + 0.5, (width, box, available)

        first = page.locator(".result").first
        badge, link, tip = first.locator(".bag-unknown"), first.locator(".handoff-link"), page.locator("#tooltip")
        owner = lambda x, y: page.evaluate(
            "([x, y]) => { const e = document.elementFromPoint(x, y); if (!e) return 'nothing';"
            " if (e.closest('.handoff-link')) return 'link'; if (e.closest('.bag-unknown')) return 'badge';"
            " return 'other'; }", [x, y])

        def check_badge_and_link():
            badge.scroll_into_view_if_needed()
            b, l = badge.bounding_box(), link.bounding_box()
            assert l["y"] >= b["y"] + b["height"], (width, b, l)             # the boxes never overlap
            cx = b["x"] + b["width"] / 2
            for y in (b["y"] + 1, b["y"] + b["height"] / 2, b["y"] + b["height"] - 1):
                assert owner(cx, y) == "badge", (width, y)                   # on the badge: always the badge
            y = b["y"] + b["height"]
            while y < l["y"] - 0.5:                                          # between badge and link box: never the link
                assert owner(cx, y) != "link", (width, y, b, l)
                y += 2
            for y in (l["y"] + 2, l["y"] + l["height"] / 2, l["y"] + l["height"] - 2):
                assert owner(l["x"] + l["width"] / 2, y) == "link", (width, y)   # inside its box: the link
            badge.tap()
            expect(tip).to_be_visible()
            expect(tip).to_contain_text("No checked-bag price is available")
            assert len(ctx.pages) == 1                                       # the tap opened a tooltip, not a tab
            page.locator(".wordmark").tap()                                  # dismiss
            expect(tip).to_be_hidden()

        check_badge_and_link()                                               # as laid out
        # Worst case: "bag ?" alone on the cost line, directly above the link.
        first.locator(".r-cost").evaluate(
            "el => { const b = el.querySelector('.bag-unknown'); el.replaceChildren(b); }")
        check_badge_and_link()
    finally:
        ctx.close()


# ---------- Batch R: remembered on this device ----------
#
# These tests are about remembering itself, so they start UNSEEDED — a true
# first visit — and never use seed_home(): an init script runs again on
# every reload and would quietly undo a Forget. What is stored is read
# straight from localStorage; what is searched, from the request bodies.

START_PROMPT = "Choose where you start from, or use your location."
REMEMBERED_NOTE = "Remembered on this device · Forget"
FOOTER_LINE = "This browser remembers your start location and settings for future visits."
FORGET_FAILED = "This browser wouldn't clear the saved location — it may come back when you reload the page."
ENSCHEDE = {"name": "Enschede, NL", "lat": 52.2215, "lon": 6.8937}


def stored_prefs(page):
    return page.evaluate(
        "(k) => { const raw = localStorage.getItem(k); return raw === null ? null : JSON.parse(raw); }", PREFS_KEY)


def first_visit(page, app_server):
    """Open the app with nothing remembered. Returns the (live) list of the
    bodies of every /api/search request the page makes from now on."""
    bodies = record_search_bodies(page)
    page.goto(app_server)
    expect(page.locator("#startPrompt")).to_be_visible()
    return bodies


def page_errors(page):
    """Uncaught exceptions and console errors, from now on."""
    seen = []
    page.on("pageerror", lambda e: seen.append(f"pageerror: {e}"))
    page.on("console", lambda m: seen.append(f"console: {m.text}") if m.type == "error" else None)
    return seen


def choose_town(page, typed="ensch", name="Enschede"):
    """Type, wait for the suggestion, pick it — and wait for the search it starts."""
    page.fill("#location", typed)
    suggestion = page.locator("#locSuggest button", has_text=name)
    expect(suggestion).to_be_visible()
    with page.expect_response("**/api/search"):
        suggestion.click()
    settled(page)


def set_radius(page, minutes):
    """Move the slider the way a drag does: the value, then an input event."""
    page.evaluate("""(m) => { const r = document.getElementById('radius'); r.value = m;
                               r.dispatchEvent(new Event('input', { bubbles: true })); }""", minutes)


def expect_first_visit_screen(page):
    """The state before any location: prompt on the board and in the results,
    empty focused field, nothing claimed in the footer, no note."""
    expect(page.locator("#startPrompt")).to_have_text(START_PROMPT)
    expect(page.locator("#boardPrompt")).to_have_text(START_PROMPT)
    expect(page.locator(".result")).to_have_count(0)
    expect(page.locator("#pendingNote")).to_have_count(0)
    expect(page.locator("#location")).to_have_value("")
    expect(page.locator("#location")).to_be_focused()
    expect(page.locator("#resultsTitle")).to_have_text("Flights")
    expect(page.locator("#providerNote")).to_have_text("data: —")
    expect(page.locator("#boardCount")).to_have_text("")
    expect(page.locator("#rememberNote")).to_be_hidden()
    expect(page.locator("#results")).to_have_attribute("aria-busy", "false")
    expect(page.locator("#results")).not_to_have_class(UPDATING)


def expect_default_controls(page):
    """Every control as the page ships it."""
    expect(page.locator("#radius")).to_have_value("120")
    expect(page.locator("#radiusOut")).to_have_text("2H00")
    for chip, pressed in (("#fDirect", "false"), ("#fNoLcc", "false"), ("#fBag", "true"), ("#fParking", "true")):
        expect(page.locator(chip)).to_have_attribute("aria-pressed", pressed)
    expect(page.locator("#tripDays")).to_have_value("4")
    expect(page.locator("#tripDaysField")).to_be_visible()
    for select in ("#fComfort", "#fDepart", "#fHomeBy"):
        expect(page.locator(select)).to_have_value("")
    expect(page.locator("#adultsOut")).to_have_text("1")
    expect(page.locator("#adultsApply")).to_be_disabled()
    expect(page.locator("#returnDate")).to_have_value("")
    expect(page.locator("#date")).to_have_value(page.evaluate(
        "() => { const d = new Date(); d.setDate(d.getDate() + 30); return d.toISOString().slice(0, 10); }"))
    expect(page.locator("#destination")).to_have_value("Stockholm Arlanda (ARN)")
    for slider, value in (("#wCost", "50"), ("#wTime", "30"), ("#wComfort", "10"), ("#wDirect", "20")):
        expect(page.locator(slider)).to_have_value(value)
    expect(page.locator(".preset-btn.on")).to_have_text("Best overall")


def test_first_visit_does_not_search_and_asks_where_to_start(page, app_server):
    """Nothing remembered: no flight search — not on load, not later — until
    there is a location. The field is empty and focused, the board and the
    results say what to do, and nothing at all has gone to the API."""
    api_calls = []
    page.on("request", lambda r: api_calls.append(r.url) if "/api/" in r.url else None)
    errors = page_errors(page)
    bodies = first_visit(page, app_server)
    expect_first_visit_screen(page)
    expect(page.locator("#location")).to_have_attribute("placeholder", "Town or address")
    # Short enough to be read whole in the field at this width (the instruction itself is on the board and in the results).
    assert page.locator("#location").evaluate("""el => {
        const probe = document.createElement('span');
        probe.textContent = el.placeholder;
        probe.style.cssText = 'position:absolute; visibility:hidden; white-space:nowrap; font:' + getComputedStyle(el).font;
        document.body.appendChild(probe);
        const cs = getComputedStyle(el);
        const room = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
        const fits = probe.getBoundingClientRect().width <= room;
        probe.remove();
        return fits;
    }""")
    expect_default_controls(page)
    page.wait_for_timeout(700)
    assert bodies == [] and api_calls == []
    assert stored_prefs(page) is None                                # looking is not remembering
    assert errors == []


def test_nothing_is_searched_until_a_location_is_chosen_then_exactly_once(page, app_server):
    """A fresh visitor moves the radius, toggles every chip, changes trip
    length and comfort, picks a ranking preset, steps the travellers and
    presses Apply, and types a town — suggestions load, but that is not a
    flight search: /api/search stays at zero. Picking the suggestion then
    makes exactly ONE search, with the chosen coordinates and the controls
    as they stand."""
    bodies = first_visit(page, app_server)
    page.fill("#date", "2026-09-01")
    set_radius(page, 90)
    page.select_option("#tripDays", "7")
    for chip in ("#fDirect", "#fNoLcc", "#fBag", "#fParking"):
        page.click(chip)
    page.select_option("#fComfort", "3")
    page.click("#weightsToggle")
    page.locator(".preset-btn", has_text="Cheapest").click()
    page.click("#adultsPlus")
    page.click("#adultsApply")                                       # Apply is a search trigger like any other
    with page.expect_response("**/api/geocode**"):
        page.fill("#location", "ensch")
    suggestion = page.locator("#locSuggest button", has_text="Enschede")
    expect(suggestion).to_be_visible()                               # suggestions may load...
    page.wait_for_timeout(700)
    assert bodies == []                                              # ...flight searches may not
    expect(page.locator("#startPrompt")).to_be_visible()

    with page.expect_response("**/api/search"):
        suggestion.click()
    settled(page)
    page.wait_for_timeout(700)
    assert len(bodies) == 1
    body = bodies[0]
    assert (body["lat"], body["lon"]) == (ENSCHEDE["lat"], ENSCHEDE["lon"])
    assert (body["radius_minutes"], body["trip_days"], body["adults"]) == (90, 7, 2)
    assert (body["departure_date"], body["destination"]) == ("2026-09-01", "ARN")
    f = body["filters"]
    assert (f["direct_only"], f["exclude_low_cost"], f["include_bag"], f["include_parking"], f["min_comfort"]) == \
           (True, True, False, False, 3)
    assert body["weights"]["cost"] == 80                             # the "Cheapest" preset
    expect(page.locator("#location")).to_have_value("Enschede, NL")
    expect(page.locator("#startPrompt")).to_have_count(0)


def test_a_queued_slider_search_and_an_immediate_search_are_one_search(page, app_server):
    """The slider searches after 250 ms. Move it and at once choose a town:
    the town's search is the only one — the queued one is cancelled, not run
    a quarter of a second later as a second request. Counted after the
    debounce has had ample time to fire. Same when a chip follows the slider."""
    bodies = first_visit(page, app_server)
    page.fill("#date", "2026-09-01")
    page.fill("#location", "ensch")
    expect(page.locator("#locSuggest button", has_text="Enschede")).to_be_visible()
    page.evaluate("""() => {
        const r = document.getElementById('radius');
        r.value = 90; r.dispatchEvent(new Event('input', { bubbles: true }));           // queues a search
        document.querySelector('#locSuggest button')
          .dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }));   // an immediate one
    }""")
    page.wait_for_timeout(800)
    assert len(bodies) == 1, [b["radius_minutes"] for b in bodies]
    assert (bodies[0]["radius_minutes"], bodies[0]["lat"]) == (90, ENSCHEDE["lat"])
    settled(page)

    page.evaluate("""() => {
        const r = document.getElementById('radius');
        r.value = 105; r.dispatchEvent(new Event('input', { bubbles: true }));
        document.getElementById('fParking').click();
    }""")
    page.wait_for_timeout(800)
    assert [b["radius_minutes"] for b in bodies] == [90, 105]        # one more, not two


def test_remembered_note_is_about_the_location_not_about_a_setting(page, app_server):
    """A saved setting alone shows no note — and survives a reload without
    turning the page into a returning visit. The note appears when a town is
    chosen, with Forget in it."""
    bodies = first_visit(page, app_server)
    note = page.locator("#rememberNote")
    expect(note).to_be_hidden()
    set_radius(page, 90)
    assert stored_prefs(page) == {"v": 1, "radius": 90}
    expect(note).to_be_hidden()                                      # a radius is not "your location, remembered"

    page.reload()
    expect_first_visit_screen(page)                                  # still a first visit...
    expect(page.locator("#radius")).to_have_value("90")              # ...with the setting kept
    expect(page.locator("#radiusOut")).to_have_text("1H30")
    page.wait_for_timeout(600)
    assert bodies == []

    choose_town(page)
    expect(note).to_be_visible()
    expect(note).to_have_text(REMEMBERED_NOTE)
    assert stored_prefs(page)["location"] == ENSCHEDE
    assert len(bodies) == 1 and bodies[0]["radius_minutes"] == 90


def test_a_returning_visit_is_prefilled_and_searches_on_load(page, app_server):
    """The accepted consequence, pinned: with a remembered origin the page
    searches on load, to the default destination — origin -> Stockholm."""
    bodies = first_visit(page, app_server)
    choose_town(page)
    assert stored_prefs(page) == {"v": 1, "location": ENSCHEDE, "adults": 1}
    assert len(bodies) == 1
    with page.expect_response("**/api/search"):
        page.reload()
    settled(page)
    expect(page.locator("#location")).to_have_value("Enschede, NL")
    expect(page.locator("#rememberNote")).to_be_visible()
    expect(page.locator("#startPrompt")).to_have_count(0)
    expect(page.locator("#boardPrompt")).to_have_count(0)
    assert len(bodies) == 2
    again = bodies[1]
    assert (again["lat"], again["lon"], again["destination"]) == (ENSCHEDE["lat"], ENSCHEDE["lon"], "ARN")
    expect(page.locator("#providerNote")).to_have_text(footer_for(1))


def test_each_setting_is_stored_the_moment_it_changes(page, app_server):
    """Radius, the four chips, trip length, comfort: each in storage as soon
    as it changes — before any location exists, and without a search. "Show
    everything" resets three of them from code, and those are stored too."""
    bodies = first_visit(page, app_server)
    set_radius(page, 75)
    assert stored_prefs(page) == {"v": 1, "radius": 75}
    page.click("#fDirect")
    assert stored_prefs(page)["direct"] is True
    page.click("#fNoLcc")
    assert stored_prefs(page)["noLcc"] is True
    page.click("#fBag")
    assert stored_prefs(page)["bag"] is False
    page.select_option("#tripDays", "14")
    assert stored_prefs(page)["tripDays"] == 14
    page.click("#fParking")
    assert stored_prefs(page)["parking"] is False
    page.select_option("#fComfort", "2.5")
    assert stored_prefs(page) == {"v": 1, "radius": 75, "direct": True, "noLcc": True, "bag": False,
                                  "tripDays": 14, "parking": False, "minComfort": 2.5}
    page.select_option("#fComfort", "")
    assert stored_prefs(page)["minComfort"] is None                  # "any" is a choice too
    page.select_option("#fComfort", "3.5")
    page.wait_for_timeout(500)
    assert bodies == []                                              # storing never searches

    def some_hidden(route):
        resp = route.fetch()
        data = resp.json()
        data["hidden_by_filters"] = 3
        route.fulfill(response=resp, json=data)

    page.route("**/api/search", some_hidden)
    choose_town(page)
    expect(page.locator("#hiddenNote")).to_be_visible()
    with page.expect_response("**/api/search"):
        page.click("#clearFilters")                                  # "show everything"
    settled(page)
    after = stored_prefs(page)
    assert (after["direct"], after["noLcc"], after["minComfort"]) == (False, False, None)
    assert (after["bag"], after["parking"], after["radius"], after["tripDays"]) == (False, False, 75, 14)   # not filters: untouched


def test_reload_restores_every_remembered_control_before_the_first_search(page, app_server):
    """What is stored is in the controls before the page searches: the one
    request on load already carries all of it."""
    page.goto(app_server)
    page.evaluate("([k, v]) => localStorage.setItem(k, v)", [PREFS_KEY, json.dumps({
        "v": 1, "location": ENSCHEDE, "radius": 150, "tripDays": 7, "direct": True, "noLcc": True,
        "bag": False, "parking": True, "minComfort": 3, "adults": 4})])
    bodies = record_search_bodies(page)
    with page.expect_response("**/api/search"):
        page.reload()
    settled(page)
    assert len(bodies) == 1
    body = bodies[0]
    assert (body["lat"], body["lon"], body["radius_minutes"], body["trip_days"], body["adults"]) == \
           (ENSCHEDE["lat"], ENSCHEDE["lon"], 150, 7, 4)
    f = body["filters"]
    assert (f["direct_only"], f["exclude_low_cost"], f["include_bag"], f["include_parking"], f["min_comfort"]) == \
           (True, True, False, True, 3)
    expect(page.locator("#location")).to_have_value("Enschede, NL")
    expect(page.locator("#radius")).to_have_value("150")
    expect(page.locator("#radiusOut")).to_have_text("2H30")
    assert page.locator("#radius").evaluate("el => el.style.getPropertyValue('--fill')") == "80%"   # the track follows
    for chip, pressed in (("#fDirect", "true"), ("#fNoLcc", "true"), ("#fBag", "false"), ("#fParking", "true")):
        expect(page.locator(chip)).to_have_attribute("aria-pressed", pressed)
    expect(page.locator("#tripDays")).to_have_value("7")
    expect(page.locator("#fComfort")).to_have_value("3")
    expect(page.locator("#adultsOut")).to_have_text("4")
    expect(page.locator("#adultsUnit")).to_have_text("adults")
    expect(page.locator("#adultsApply")).to_be_disabled()            # four is what was searched: nothing to apply
    expect(page.locator("#providerNote")).to_have_text(footer_for(4))


def test_adults_are_remembered_when_a_search_uses_them_not_on_a_bare_step(page, app_server):
    bodies = first_visit(page, app_server)
    choose_town(page)
    assert stored_prefs(page)["adults"] == 1
    page.click("#adultsPlus")
    page.click("#adultsPlus")
    expect(page.locator("#adultsOut")).to_have_text("3")
    page.wait_for_timeout(400)
    assert stored_prefs(page)["adults"] == 1                         # stepped, not searched: not remembered
    with page.expect_response("**/api/search"):
        page.click("#adultsApply")
    settled(page)
    assert stored_prefs(page)["adults"] == 3
    assert [b["adults"] for b in bodies] == [1, 3]


def test_adults_committed_by_another_trigger_are_remembered_too(page, app_server):
    """Step 1 -> 3, then move the radius without Apply: that search asks for
    three, so three is remembered — and is what a reload restores."""
    bodies = first_visit(page, app_server)
    choose_town(page)
    page.click("#adultsPlus")
    page.click("#adultsPlus")
    with page.expect_response("**/api/search"):
        set_radius(page, 90)
    settled(page)
    assert (bodies[-1]["adults"], bodies[-1]["radius_minutes"]) == (3, 90)
    assert stored_prefs(page)["adults"] == 3
    with page.expect_response("**/api/search"):
        page.reload()
    settled(page)
    expect(page.locator("#adultsOut")).to_have_text("3")
    expect(page.locator("#adultsApply")).to_be_disabled()
    assert bodies[-1]["adults"] == 3


def test_forget_clears_everything_and_returns_to_a_first_visit_without_reloading(page, app_server):
    """Forget: the key is gone, every control is back to what the page ships
    with — the remembered ones and dates, destination, time filter and
    ranking as well — the first-visit screen is back with the field empty
    and focused, and none of it took a reload. A reload afterwards is still
    a first visit. The board's own collapsed preference is not touched."""
    bodies = first_visit(page, app_server)
    errors = page_errors(page)
    page.fill("#date", "2026-09-01")
    page.fill("#returnDate", "2026-09-05")
    set_radius(page, 90)
    page.click("#fDirect")
    page.click("#fBag")
    page.select_option("#fComfort", "2.5")
    page.select_option("#fDepart", "08:00")
    page.select_option("#fHomeBy", "20:00")
    page.click("#weightsToggle")
    page.locator(".preset-btn", has_text="Fastest").click()
    page.click("#adultsPlus")
    choose_town(page)
    pick_destination(page, "copen", "Kastrup")
    settled(page)
    page.click("#boardToggle")                                       # collapsed: its own key
    assert stored_prefs(page)["location"] == ENSCHEDE
    searched = len(bodies)
    page.evaluate("window.__same_document = true")

    page.click("#forgetBtn")
    assert stored_prefs(page) is None
    expect_first_visit_screen(page)
    expect_default_controls(page)
    expect(page.locator("#forgetFailNote")).to_be_hidden()
    expect(page.locator("#searchStatus")).to_have_text("")
    assert page.evaluate("window.__same_document") is True           # no reload happened
    assert page.evaluate("localStorage.getItem('radius.board.collapsed')") == "1"
    page.wait_for_timeout(700)
    assert len(bodies) == searched                                   # Forget searched nothing
    assert errors == []

    page.reload()
    expect_first_visit_screen(page)
    expect_default_controls(page)
    page.wait_for_timeout(600)
    assert len(bodies) == searched and stored_prefs(page) is None


def test_forget_wins_against_a_search_still_under_way(page, app_server):
    """A search is out when Forget is pressed; its answer arrives afterwards.
    The screen stays a first visit and nothing is remembered again."""
    bodies = first_visit(page, app_server)
    held = hold_searches(page)
    page.fill("#location", "ensch")
    page.locator("#locSuggest button", has_text="Enschede").click()
    wait_for_held(page, held, 1)
    expect(page.locator("#pendingNote")).to_be_visible()
    page.click("#forgetBtn")
    expect_first_visit_screen(page)
    release_late(held[0])                                            # the forgotten search's answer
    page.wait_for_timeout(3000)                                      # past the 2.5 s "still searching" line too
    expect_first_visit_screen(page)
    expect(page.locator("#stillNote")).to_have_count(0)
    assert stored_prefs(page) is None
    assert len(bodies) == 1


def test_forget_stops_a_quota_countdown(page, app_server):
    """The amber countdown updates every second; after Forget it is gone and
    stays gone — an old timer must not keep writing to the reset screen."""
    def limit_some(route):
        resp = route.fetch()
        data = resp.json()
        data["rate_limited"] = ["DUS"]
        data["rate_limit_reset_seconds"] = 40
        route.fulfill(response=resp, json=data)

    first_visit(page, app_server)
    page.route("**/api/search", limit_some)
    choose_town(page)
    note = page.locator("#quotaNote")
    expect(note).to_be_visible()
    expect(note).to_contain_text("try again in about")
    page.click("#forgetBtn")
    expect(note).to_be_hidden()
    page.wait_for_timeout(2300)                                      # two ticks of the old countdown
    expect(note).to_be_hidden()
    assert note.inner_html() == ""
    expect_first_visit_screen(page)


def test_forget_wins_against_use_my_location_still_under_way(browser, app_server):
    """"Use my location" asks the browser for a position and then the server
    for its name. Pressed, then forgotten while that second answer is out:
    the late answer neither saves the place again nor searches from it.
    (First the plain path: it resolves, searches and is remembered.)"""
    ctx = browser.new_context(geolocation={"latitude": 52.2215, "longitude": 6.8937}, permissions=["geolocation"])
    page = ctx.new_page()
    try:
        bodies = first_visit(page, app_server)
        with page.expect_response("**/api/search"):
            page.click("#geoBtn")
        settled(page)
        expect(page.locator("#location")).to_have_value("Enschede, NL")      # the nearest place, named
        assert stored_prefs(page)["location"] == {"name": "Enschede, NL", "lat": 52.2215, "lon": 6.8937}
        expect(page.locator("#rememberNote")).to_be_visible()
        searched = len(bodies)

        held = []
        page.route("**/api/reverse**", lambda route: held.append(route))
        page.click("#geoBtn")
        wait_for_held(page, held, 1)
        page.click("#forgetBtn")
        expect_first_visit_screen(page)
        held[0].fulfill(response=held[0].fetch())                    # the name arrives after Forget
        page.wait_for_timeout(700)
        expect_first_visit_screen(page)
        expect(page.locator("#geoBtn")).to_have_text("◎")
        assert stored_prefs(page) is None
        assert len(bodies) == searched
    finally:
        ctx.close()


def test_forget_that_the_browser_refuses_is_reported_not_pretended(page, app_server):
    """The browser will not remove (or overwrite) what it stored. The page is
    reset all the same — and says that the saved location may come back on
    reload, which is exactly what happens. The first successful write
    afterwards replaces the old object, and the warning goes."""
    first_visit(page, app_server)
    errors = page_errors(page)
    choose_town(page)
    page.evaluate("""() => {
        window.__orig = { remove: Storage.prototype.removeItem, set: Storage.prototype.setItem };
        Storage.prototype.removeItem = function () { throw new Error('remove refused'); };
        Storage.prototype.setItem = function () { throw new Error('write refused'); };
    }""")
    page.click("#forgetBtn")
    expect_first_visit_screen(page)                                  # the page in front of the visitor is reset
    failed = page.locator("#forgetFailNote")
    expect(failed).to_be_visible()
    expect(failed).to_have_text(FORGET_FAILED)
    assert stored_prefs(page)["location"] == ENSCHEDE                # ...but the browser still has it
    assert errors == []

    page.evaluate("() => { Storage.prototype.setItem = window.__orig.set; }")   # writing works again
    set_radius(page, 90)
    expect(failed).to_be_hidden()
    assert stored_prefs(page) == {"v": 1, "radius": 90}              # the old object, location and all, is replaced


def test_a_location_the_browser_would_not_clear_does_come_back_on_reload(page, app_server):
    bodies = first_visit(page, app_server)
    choose_town(page)
    page.evaluate("""() => {
        Storage.prototype.removeItem = function () { throw new Error('remove refused'); };
        Storage.prototype.setItem = function () { throw new Error('write refused'); };
    }""")
    page.click("#forgetBtn")
    expect(page.locator("#forgetFailNote")).to_be_visible()
    with page.expect_response("**/api/search"):
        page.reload()                                                # a fresh document: storage behaves again
    settled(page)
    expect(page.locator("#location")).to_have_value("Enschede, NL")  # as the note warned
    expect(page.locator("#rememberNote")).to_be_visible()
    assert len(bodies) == 2


def test_forget_falls_back_to_overwriting_when_removal_alone_is_refused(page, app_server):
    first_visit(page, app_server)
    choose_town(page)
    page.evaluate("() => { Storage.prototype.removeItem = function () { throw new Error('remove refused'); }; }")
    page.click("#forgetBtn")
    expect_first_visit_screen(page)
    expect(page.locator("#forgetFailNote")).to_be_hidden()           # it WAS cleared, another way
    assert stored_prefs(page) == {"v": 1}
    page.reload()
    expect_first_visit_screen(page)


VALID_REST = {"direct": True, "bag": False}


@pytest.mark.parametrize("raw", [
    "{not json",
    "",
    "null",
    '"a string"',
    "[1, 2, 3]",
    "42",
    json.dumps({"v": 2, "location": ENSCHEDE, "radius": 90}),          # another version
    json.dumps({"location": ENSCHEDE, "radius": 90}),                  # no version
    json.dumps({"v": "1", "location": ENSCHEDE, "radius": 90}),
])
def test_a_broken_stored_object_is_ignored_whole_and_replaced_on_the_next_write(page, app_server, raw):
    errors = page_errors(page)
    page.add_init_script(f"localStorage.setItem({json.dumps(PREFS_KEY)}, {json.dumps(raw)});")
    bodies = first_visit(page, app_server)
    expect_first_visit_screen(page)
    expect_default_controls(page)
    page.wait_for_timeout(500)
    assert bodies == [] and errors == []
    set_radius(page, 90)
    assert stored_prefs(page) == {"v": 1, "radius": 90}              # the broken value is gone
    choose_town(page)                                                # and the page simply works
    assert errors == []


@pytest.mark.parametrize("field,bad_values,control,default", [
    ("radius", [125, 15, 195, 90.5, "90", None, True], "#radius", "120"),
    ("tripDays", [5, 0, 3, "7", 7.5, None], "#tripDays", "4"),
    ("minComfort", [4, 2, "3", 0, True], "#fComfort", ""),
    ("adults", [0, 10, 12, -1, 2.5, "2", None], "#adultsOut", "1"),
])
def test_a_stored_value_that_is_not_one_of_the_controls_choices_is_ignored(page, app_server, field, bad_values, control, default):
    """Field by field: the bad one falls back to its default, the location
    and the other settings are still restored, and the page searches."""
    errors = page_errors(page)
    page.goto(app_server)
    for bad in bad_values:
        page.evaluate("([k, v]) => localStorage.setItem(k, v)",
                      [PREFS_KEY, json.dumps({"v": 1, "location": ENSCHEDE, **VALID_REST, field: bad})])
        with page.expect_response("**/api/search"):
            page.reload()
        settled(page)
        target = page.locator(control)
        if control == "#adultsOut":
            expect(target).to_have_text(default)
        else:
            expect(target).to_have_value(default)
        expect(page.locator("#location")).to_have_value("Enschede, NL")
        expect(page.locator("#fDirect")).to_have_attribute("aria-pressed", "true")     # the valid neighbours came back
        expect(page.locator("#fBag")).to_have_attribute("aria-pressed", "false")
    assert errors == []


def test_a_stored_chip_that_is_not_a_boolean_is_ignored(page, app_server):
    page.goto(app_server)
    page.evaluate("([k, v]) => localStorage.setItem(k, v)", [PREFS_KEY, json.dumps({
        "v": 1, "location": ENSCHEDE, "direct": "yes", "noLcc": 1, "bag": None, "parking": "false", "radius": 90})])
    with page.expect_response("**/api/search"):
        page.reload()
    settled(page)
    for chip, pressed in (("#fDirect", "false"), ("#fNoLcc", "false"), ("#fBag", "true"), ("#fParking", "true")):
        expect(page.locator(chip)).to_have_attribute("aria-pressed", pressed)
    expect(page.locator("#radius")).to_have_value("90")


@pytest.mark.parametrize("location", [
    {"name": "Enschede, NL", "lat": 95, "lon": 6.8937},                 # one coordinate out of range
    {"name": "Enschede, NL", "lat": 52.2215, "lon": 181},
    {"name": "Enschede, NL", "lat": "52.2215", "lon": 6.8937},          # ...or not a number
    {"name": "Enschede, NL", "lat": 52.2215, "lon": None},
    {"name": "Enschede, NL", "lat": 52.2215},                           # ...or missing
    {"name": "", "lat": 52.2215, "lon": 6.8937},
    {"name": "   ", "lat": 52.2215, "lon": 6.8937},
    {"lat": 52.2215, "lon": 6.8937},
    {"name": 7, "lat": 52.2215, "lon": 6.8937},
    "Enschede, NL",
    [52.2215, 6.8937],
])
def test_a_stored_location_is_restored_whole_or_not_at_all(page, app_server, location):
    """One bad coordinate never gives half an origin: no location, so no
    search and no note — while a valid setting beside it is still applied."""
    errors = page_errors(page)
    bodies = record_search_bodies(page)
    page.goto(app_server)
    page.evaluate("([k, v]) => localStorage.setItem(k, v)",
                  [PREFS_KEY, json.dumps({"v": 1, "location": location, "radius": 90})])
    page.reload()
    expect_first_visit_screen(page)
    expect(page.locator("#radius")).to_have_value("90")
    page.wait_for_timeout(500)
    assert bodies == [] and errors == []


def test_blocked_storage_is_a_first_visit_that_still_searches(page, app_server):
    """localStorage that throws (a private window, a locked-down browser):
    the page is a first visit, choosing a town searches for this session,
    nothing claims to be remembered — no note, no footer sentence — and
    nothing errors."""
    errors = page_errors(page)
    page.add_init_script(
        "Object.defineProperty(window, 'localStorage', { get() { throw new Error('storage disabled'); } });"
    )
    bodies = first_visit(page, app_server)
    expect_first_visit_screen(page)
    expect(page.locator("#rememberLine")).to_be_hidden()             # it would not be true here
    set_radius(page, 90)
    page.click("#fDirect")
    choose_town(page)
    assert len(bodies) == 1 and bodies[0]["radius_minutes"] == 90
    expect(page.locator("#rememberNote")).to_be_hidden()
    expect(page.locator("#rememberLine")).to_be_hidden()
    expect(page.locator("#forgetBtn")).to_be_hidden()
    with page.expect_response("**/api/search"):
        page.click("#fParking")                                      # and it keeps working
    assert errors == []
    page.reload()
    expect_first_visit_screen(page)                                  # nothing was remembered


def test_footer_says_what_the_browser_remembers_and_no_more(page, app_server):
    first_visit(page, app_server)
    line = page.locator("#rememberLine")
    expect(line).to_be_visible()
    expect(line).to_have_text(FOOTER_LINE)
    assert page.locator("footer.colophon").inner_text().count("remembers") == 1
    choose_town(page)
    expect(line).to_be_visible()
    expect(line).to_have_text(FOOTER_LINE)
    expect(page.locator("#providerNote")).to_have_text(footer_for(1))     # next to the data line, which is unchanged


@pytest.mark.parametrize("width", [320, 360])
def test_remembered_note_and_forget_fit_under_the_field_on_a_phone(browser, app_server, width):
    """Phone widths, touch: the note sits under the location field, inside
    it; nothing scrolls sideways; Forget is a 44px target in its own box —
    it erases, so it must not take a tap meant for the location field above
    it or the destination field below — and a tap on it forgets."""
    ctx = browser.new_context(viewport={"width": width, "height": 844}, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    try:
        first_visit(page, app_server)
        page.fill("#location", "ensch")
        suggestion = page.locator("#locSuggest button", has_text="Enschede")
        expect(suggestion).to_be_visible()
        field_box = page.locator("#location").bounding_box()
        s = suggestion.bounding_box()
        assert abs(s["y"] - (field_box["y"] + field_box["height"])) < 12, (width, s, field_box)   # opens right under the input
        with page.expect_response("**/api/search"):
            suggestion.tap()
        settled(page)
        note, forget = page.locator("#rememberNote"), page.locator("#forgetBtn")
        expect(note).to_be_visible()
        expect(note).to_have_text(REMEMBERED_NOTE)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), width
        boxes = page.evaluate("""() => Object.fromEntries(
            ['#rememberNote', '#forgetBtn', '#location', '#geoBtn', '#destination', '.loc-field', '.console']
              .map(sel => { const r = document.querySelector(sel).getBoundingClientRect();
                            return [sel, { left: r.left, right: r.right, top: r.top, bottom: r.bottom }]; }))""")
        n, f, loc, field = boxes["#rememberNote"], boxes["#forgetBtn"], boxes["#location"], boxes[".loc-field"]
        assert n["top"] >= loc["bottom"] - 0.5, (width, n, loc)                    # under the field
        assert n["left"] >= field["left"] - 0.5 and n["right"] <= field["right"] + 0.5, (width, n, field)
        assert f["right"] <= boxes[".console"]["right"] and f["left"] >= boxes[".console"]["left"]
        assert f["bottom"] - f["top"] >= 44 and f["right"] - f["left"] >= 44, (width, f)
        for other in ("#location", "#geoBtn", "#destination"):                    # its box touches no neighbour's
            o = boxes[other]
            apart = f["bottom"] <= o["top"] + 0.5 or f["top"] >= o["bottom"] - 0.5 or \
                    f["right"] <= o["left"] + 0.5 or f["left"] >= o["right"] - 0.5
            assert apart, (width, other, f, o)
        owner = lambda x, y: page.evaluate(
            "([x, y]) => { const e = document.elementFromPoint(x, y); return e ? (e.id || e.className || e.tagName) : 'nothing'; }", [x, y])
        fx = (f["left"] + f["right"]) / 2
        for y in (f["top"] + 2, (f["top"] + f["bottom"]) / 2, f["bottom"] - 2):
            assert owner(fx, y) == "forgetBtn", (width, y)
        lx = (loc["left"] + loc["right"]) / 2
        for y in (loc["top"] + 2, loc["bottom"] - 2):
            assert owner(lx, y) == "location", (width, y)                          # the field's own edge stays the field's
        d = boxes["#destination"]
        assert owner((d["left"] + d["right"]) / 2, d["top"] + 2) == "destination", width
        assert page.evaluate("getComputedStyle(document.getElementById('forgetBtn'), '::after').content") == "none"

        forget.tap()
        expect(page.locator("#startPrompt")).to_be_visible()
        expect(note).to_be_hidden()
        expect(page.locator("#location")).to_have_value("")
        assert stored_prefs(page) is None
    finally:
        ctx.close()


# ---------- Batch R2: four edge cases around remembering ----------

ZWOLLE = {"latitude": 52.5168, "longitude": 6.0830}      # where the test browser "is" — not Enschede


def test_a_town_chosen_by_hand_wins_over_an_older_use_my_location(browser, app_server):
    """"Use my location" is pressed and its name lookup is still out when the
    visitor picks a town by hand. The lookup's answer arrives afterwards and
    must change nothing: ONE search, from the town, and the town is what is
    stored — not the place the browser reported."""
    ctx = browser.new_context(geolocation=ZWOLLE, permissions=["geolocation"])
    page = ctx.new_page()
    try:
        bodies = first_visit(page, app_server)
        held = []
        page.route("**/api/reverse**", lambda route: held.append(route))
        page.click("#geoBtn")
        wait_for_held(page, held, 1)                                 # the position is in; its name is being looked up
        choose_town(page)                                            # Enschede, by hand
        expect(page.locator("#geoBtn")).to_have_text("◎")            # nothing shows as still running
        held[0].fulfill(response=held[0].fetch())                    # Zwolle's name arrives now
        page.wait_for_timeout(800)
        assert len(bodies) == 1
        assert (bodies[0]["lat"], bodies[0]["lon"]) == (ENSCHEDE["lat"], ENSCHEDE["lon"])
        assert stored_prefs(page)["location"] == ENSCHEDE
        expect(page.locator("#location")).to_have_value("Enschede, NL")
        expect(page.locator("#rememberNote")).to_be_visible()
    finally:
        ctx.close()


def test_a_newer_use_my_location_attempt_disowns_the_older_one(browser, app_server):
    """Pressed twice: only the latest attempt may search and save. The older
    lookup, answered last, does nothing."""
    ctx = browser.new_context(geolocation=ZWOLLE, permissions=["geolocation"])
    page = ctx.new_page()
    try:
        bodies = first_visit(page, app_server)
        held = []
        page.route("**/api/reverse**", lambda route: held.append(route))
        page.click("#geoBtn")
        wait_for_held(page, held, 1)
        page.click("#geoBtn")
        wait_for_held(page, held, 2)
        with page.expect_response("**/api/search"):
            held[1].fulfill(response=held[1].fetch())                # the newer attempt answers first
        settled(page)
        expect(page.locator("#location")).to_have_value("Zwolle, NL")
        held[0].fulfill(response=held[0].fetch())                    # the older one, late
        page.wait_for_timeout(800)
        assert len(bodies) == 1
        assert stored_prefs(page)["location"] == {"name": "Zwolle, NL", "lat": 52.5168, "lon": 6.083}
    finally:
        ctx.close()


def test_forget_drops_a_destination_lookup_still_under_way(page, app_server):
    """The destination field has a suggestion lookup out when Forget is
    pressed. Its answer must not open a list under the field that has just
    been reset — and a lookup still waiting out its debounce is never sent."""
    first_visit(page, app_server)
    choose_town(page)
    held = []
    page.route("**/api/airports**", lambda route: held.append(route))
    page.fill("#destination", "copen")
    wait_for_held(page, held, 1)
    page.click("#forgetBtn")
    expect(page.locator("#destination")).to_have_value("Stockholm Arlanda (ARN)")
    # Answer only after the field's own blur clean-up (150 ms) has run: from
    # then on nothing but the picker's reset keeps a late answer's list shut.
    page.wait_for_timeout(400)
    held[0].fulfill(response=held[0].fetch())                        # Copenhagen's airports, after Forget
    page.wait_for_timeout(600)
    expect(page.locator("#destSuggest")).to_be_hidden()
    expect(page.locator("#destSuggest button")).to_have_count(0)
    expect_first_visit_screen(page)

    page.unroute("**/api/airports**")
    choose_town(page)                                                # a location again, so Forget is there
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/airports" in r.url else None)
    page.evaluate("""() => {
        const d = document.getElementById('destination');
        d.value = 'oslo'; d.dispatchEvent(new Event('input', { bubbles: true }));     // queues a lookup (250 ms)
        document.getElementById('forgetBtn').click();                                   // ...which Forget cancels
    }""")
    page.wait_for_timeout(700)
    assert asked == []
    expect(page.locator("#destSuggest button")).to_have_count(0)
    expect(page.locator("#destination")).to_have_value("Stockholm Arlanda (ARN)")


def test_note_appears_when_a_later_write_stores_the_location_after_all(page, app_server):
    """The write that should have stored the location throws; the next write
    of anything succeeds. Every write puts the whole object, so the location
    IS stored from then on — and the note must say so, with Forget."""
    first_visit(page, app_server)
    page.evaluate("""() => { window.__set = Storage.prototype.setItem;
                             Storage.prototype.setItem = function () { throw new Error('write refused'); }; }""")
    choose_town(page)
    note = page.locator("#rememberNote")
    expect(note).to_be_hidden()                                      # not stored: nothing to claim
    expect(page.locator("#rememberLine")).to_be_hidden()
    assert stored_prefs(page) is None

    page.evaluate("() => { Storage.prototype.setItem = window.__set; }")
    with page.expect_response("**/api/search"):
        set_radius(page, 90)                                         # an unrelated setting, successfully written
    assert stored_prefs(page) == {"v": 1, "location": ENSCHEDE, "radius": 90, "adults": 1}
    expect(note).to_be_visible()
    expect(note).to_have_text(REMEMBERED_NOTE)
    expect(page.locator("#rememberLine")).to_be_visible()
    settled(page)
    page.click("#forgetBtn")                                         # and Forget really removes it
    assert stored_prefs(page) is None


@pytest.mark.parametrize("length,shortened", [(200, False), (201, True), (500, True)])
def test_a_long_place_name_is_saved_within_the_limit_and_restores(page, app_server, length, shortened):
    """What is saved must be something the page will accept back. A display
    name over 200 characters is shortened — the chosen coordinates are kept
    exactly — so the location is still there after a reload instead of
    silently vanishing. A name of exactly 200 is stored as it is."""
    name = ("Llanfairpwllgwyngyll " * 30)[:length]
    assert len(name) == length
    place = {"name": name, "lat": 53.2212, "lon": -4.2001}
    page.route("**/api/geocode**", lambda route: route.fulfill(json=[place]))
    bodies = first_visit(page, app_server)
    page.fill("#location", "llan")
    suggestion = page.locator("#locSuggest button").first
    expect(suggestion).to_be_visible()
    with page.expect_response("**/api/search"):
        suggestion.click()
    settled(page)
    saved = stored_prefs(page)["location"]
    expected_name = name[:199] + "…" if shortened else name
    assert saved == {"name": expected_name, "lat": 53.2212, "lon": -4.2001}
    assert len(saved["name"]) <= 200
    expect(page.locator("#location")).to_have_value(expected_name)   # the field shows what was stored
    expect(page.locator("#rememberNote")).to_be_visible()

    with page.expect_response("**/api/search"):
        page.reload()                                                # ...and it comes back
    settled(page)
    expect(page.locator("#location")).to_have_value(expected_name)
    expect(page.locator("#rememberNote")).to_be_visible()
    assert (bodies[-1]["lat"], bodies[-1]["lon"]) == (53.2212, -4.2001)
    assert stored_prefs(page)["location"] == saved


def test_a_location_that_would_not_be_accepted_back_is_not_stored(page, app_server):
    """Saving uses the rule reading uses. A place without a usable name is
    searched from for this visit, but not stored and not claimed as
    remembered — and it replaces, rather than leaves behind, an older
    stored location that is no longer the origin."""
    bodies = first_visit(page, app_server)
    choose_town(page)                                                # Enschede is stored
    assert stored_prefs(page)["location"] == ENSCHEDE
    page.route("**/api/geocode**", lambda route: route.fulfill(json=[{"name": "   ", "lat": 51.0, "lon": 5.0}]))
    page.fill("#location", "nameless")
    suggestion = page.locator("#locSuggest button").first
    suggestion.wait_for(state="attached")
    with page.expect_response("**/api/search"):
        suggestion.dispatch_event("mousedown")
    settled(page)
    assert (bodies[-1]["lat"], bodies[-1]["lon"]) == (51.0, 5.0)     # searched from, for now
    assert "location" not in stored_prefs(page)                      # ...but neither it nor Enschede is stored
    expect(page.locator("#rememberNote")).to_be_hidden()
    page.unroute("**/api/geocode**")
    page.reload()
    expect_first_visit_screen(page)


# ---------- the destination is never an origin ----------

DEST_ONLY_NOTE = "AMS is your destination and the only airport within your driving radius. Widen the radius or choose another destination."


def _search_to(page, iata):
    """A response matched on its REQUEST body, not the URL: choosing a town
    starts a search to the current destination, and a URL-only match could
    capture that one instead of the search this step triggers."""
    return page.expect_response(lambda r: "/api/search" in r.url and r.request.post_data_json["destination"] == iata)


def _from_amsterdam(page):
    """Pick Amsterdam by hand and let ITS search (to the default ARN) settle
    before the test moves on."""
    page.fill("#location", "amster")
    with page.expect_response("**/api/search"):
        page.locator("#locSuggest button", has_text="Amsterdam").click()
    settled(page)


def _ams_board_row(page):
    return page.locator(".board-row:not(.out)", has=page.locator(".board-iata", has_text="AMS"))


def test_the_destination_in_range_is_marked_on_the_board_and_not_searched(app_page):
    """From Amsterdam to AMS: the AMS row stays on the board with its drive
    time and is marked "Destination only"; the other airports are searched
    and their cards show; no card departs from AMS."""
    _from_amsterdam(app_page)
    with _search_to(app_page, "AMS") as got:
        pick_destination(app_page, "AMS", "Schiphol")
    data = got.value.json()
    assert data["skipped_destination"] == "AMS"
    settled(app_page)
    row = _ams_board_row(app_page)
    expect(row).to_have_count(1)
    expect(row.locator(".board-drive")).to_contain_text("km")                             # the drive time stays
    expect(row.locator(".board-destination")).to_have_text("Destination only")
    expect(app_page.locator(".board-row:not(.out) .board-destination")).to_have_count(1)   # only that row
    expect(app_page.locator(".result").first).to_be_visible()
    assert app_page.locator(".result .r-route", has_text="AMS").count() == 0
    expect(app_page.locator("#destNote")).to_be_hidden()                                 # others were searched: no note


def test_the_destination_as_the_only_airport_in_range_is_said_in_three_places(app_page):
    """Radius 30 from Amsterdam reaches AMS alone. The results area says so
    with the airport named, the status region announces the same sentence
    (not the generic empty text), and the board row is marked. The next
    ordinary search clears all three."""
    _from_amsterdam(app_page)
    with _search_to(app_page, "AMS"):
        pick_destination(app_page, "AMS", "Schiphol")
    settled(app_page)
    with _search_to(app_page, "AMS") as got:
        set_radius(app_page, 30)
    assert got.value.json()["results"] == [] and got.value.json()["skipped_destination"] == "AMS"
    settled(app_page)
    note = app_page.locator("#destNote")
    expect(note).to_be_visible()
    expect(note).to_have_text(DEST_ONLY_NOTE)
    expect(app_page.locator("#searchStatus")).to_have_text(DEST_ONLY_NOTE)
    expect(app_page.locator("#results .result")).to_have_count(0)
    expect(app_page.locator("#results .empty")).to_have_count(0)                          # not the generic empty state too
    expect(app_page.locator(".board-row:not(.out) .board-destination")).to_have_text(["Destination only"])

    with _search_to(app_page, "ARN"):
        pick_destination(app_page, "ARN", "Arlanda")                                      # an ordinary search again
    settled(app_page)
    expect(note).to_be_hidden()
    expect(app_page.locator("#searchStatus")).not_to_have_text(DEST_ONLY_NOTE)
    expect(app_page.locator(".board-destination")).to_have_count(0)


def test_other_airports_in_range_with_every_flight_hidden_is_not_the_destination_only_case(app_page):
    """Amsterdam to AMS at a radius that reaches RTM and EIN, with a comfort
    filter no flight meets: the ordinary empty state and the hidden-flights
    note, the board label on AMS — and NOT the destination-only note, which
    would be a false claim and would hide the "relax a filter" guidance."""
    _from_amsterdam(app_page)
    with _search_to(app_page, "AMS"):
        pick_destination(app_page, "AMS", "Schiphol")
    settled(app_page)
    with _search_to(app_page, "AMS") as got:
        app_page.select_option("#fComfort", "3.5")
    data = got.value.json()
    assert data["results"] == [] and data["hidden_by_filters"] > 0 and len(data["airports_in_radius"]) > 1
    settled(app_page)
    expect(app_page.locator("#results .empty")).to_have_text("No flights in range. Widen the radius, or relax a filter.")
    expect(app_page.locator("#hiddenNote")).to_be_visible()
    expect(app_page.locator("#hiddenNote")).to_contain_text("hidden by your filters")
    expect(_ams_board_row(app_page).locator(".board-destination")).to_have_text("Destination only")
    expect(app_page.locator("#destNote")).to_be_hidden()
    expect(app_page.locator("#searchStatus")).to_have_text("No flights in range")


def test_other_airports_in_range_that_failed_is_not_the_destination_only_case(app_page):
    """The non-filter route to zero results: the other airports failed. The
    red failure note names them; the destination-only note stays hidden."""
    _from_amsterdam(app_page)
    with _search_to(app_page, "AMS"):
        pick_destination(app_page, "AMS", "Schiphol")
    settled(app_page)

    def all_failed(route):
        resp = route.fetch()
        data = resp.json()
        data["failed_airports"] = sorted(a["airport"]["iata"] for a in data["airports_in_radius"]
                                         if a["airport"]["iata"] != "AMS")
        data["results"] = []
        route.fulfill(response=resp, json=data)

    app_page.route("**/api/search", all_failed)
    with _search_to(app_page, "AMS"):
        app_page.click("#fParking")
    settled(app_page)
    expect(app_page.locator("#failNote")).to_be_visible()
    expect(app_page.locator("#failNote")).to_contain_text("Couldn't search")
    expect(app_page.locator("#results .empty")).to_be_visible()
    expect(_ams_board_row(app_page).locator(".board-destination")).to_have_text("Destination only")
    expect(app_page.locator("#destNote")).to_be_hidden()
    expect(app_page.locator("#searchStatus")).not_to_have_text(DEST_ONLY_NOTE)


def test_nothing_in_range_with_the_destination_elsewhere_is_the_ordinary_empty_state(app_page):
    """The slider's floor is 30 minutes, which from Oldenzaal reaches no
    airport at all (and from Amsterdam still reaches AMS, so the page cannot
    produce "nothing in range" there). Destination AMS, radius 30, from
    Oldenzaal: the normal no-airports state — no skipped_destination, an
    empty board, no destination-only note and no such announcement."""
    with _search_to(app_page, "AMS"):
        pick_destination(app_page, "AMS", "Schiphol")
    settled(app_page)
    with _search_to(app_page, "AMS") as got:
        set_radius(app_page, 30)
    data = got.value.json()
    assert data["airports_in_radius"] == [] and data["skipped_destination"] is None
    settled(app_page)
    expect(app_page.locator("#destNote")).to_be_hidden()
    expect(app_page.locator("#searchStatus")).not_to_have_text(DEST_ONLY_NOTE)
    expect(app_page.locator(".board-row:not(.out)")).to_have_count(0)
    expect(app_page.locator(".board-destination")).to_have_count(0)
    expect(app_page.locator("#results .result")).to_have_count(0)
