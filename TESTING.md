# How Radius Flights is tested

*Paul Desgrippes — December 2026*

Radius Flights is a flight-comparison web app (FastAPI + vanilla JavaScript; the private app ran on Render, and this public showcase is deployed there in demo mode at [radius-flights-showcase.onrender.com](https://radius-flights-showcase.onrender.com)) that searches every airport within a driving radius of your home and ranks the options on true cost — ticket, checked bag, parking, fuel — and door-to-door time. It has 397 backend tests and 153 browser tests, run locally before every change and on GitHub Actions on every pull request to main and every push to it, on Python 3.13 and 3.14, with a separate job that proves the production install boots from a clean environment.

The count matters less than what the tests are for. Six examples, each with the reason it exists, and a note on three defects caught in review. (The complete list, generated from the code and kept current by CI, is [TEST_INVENTORY.md](TEST_INVENTORY.md).)

## 1. Time under test control: the supplier's rate limit

The flight-data supplier allowed ten search requests a minute for the whole app, and one user search fans out into several. The quota logic — a queue, burst slots, refusals with a countdown, a cooldown on HTTP 429 — had to be right, and tests that wait real seconds would be slow and flaky. So the quota takes its clock as a dependency, and the tests inject a fake one:

```python
class FakeClock:
    """Monotonic time under test control; ``sleep`` advances it and yields
    once so other tasks interleave like they would under a real loop."""
    def __init__(self, t=1000.0):
        self.t = t
    def now(self):
        return self.t
    async def sleep(self, s):
        self.t += s
        await asyncio.sleep(0)


def test_dispatch_past_the_deadline_refuses_without_waiting_or_reserving():
    """The token would arrive in 60 s; the deadline is 20 s away: the caller
    learns "60 s" immediately, nothing was waited for, and no slot was
    reserved — a later caller with time to spare still gets the next token."""
    q, clock = quota(limit=1)
    async def run():
        assert await take(q, ) is None
        t0 = clock.t
        assert await take(q, deadline=clock.t + 20) == QuotaExceeded(reset_at=t0 + 60.0)
        assert clock.t == t0                                     # no waiting
        assert await take(q, deadline=clock.t + 100) is None   # the slot was not burnt
        assert clock.t == t0 + 60.0
    asyncio.run(run())
```

A second clock variant only advances when the test says so, which lets a test hold a waiter in the queue while it cancels it or shrinks the window. The whole quota suite runs in well under a second.

## 2. The client that walks away

A browser aborts its request when the user starts a new search. If the server kept working on the abandoned one, it would spend a scarce quota token on an answer nobody wanted. The test drives the real application through the ASGI interface — middleware included — with a scripted disconnect, and asserts the consequence that matters: the provider was never called and the token is still there.

```python
def test_browser_abort_cancels_the_search_and_spends_no_token(monkeypatch):
    """The browser aborts the request while the search is waiting for a
    quota token. The disconnect must reach the search task: the fan-out is
    cancelled, nobody is left waiting on the key, the provider is never
    called, and the token the window gets at the reset is still there."""
    ...
    async def run():
        request = _asyncio.create_task(_asgi_post("/api/search", ONE_AIRPORT, disconnect))
        await _asyncio.sleep(0.1)                               # the search is waiting for its token
        assert _waiters.get(KEY, 0) == 1 and fp.calls == []
        disconnect.set()                                        # the browser went away
        await _asyncio.sleep(0.1)
        assert _waiters.get(KEY, 0) == 0, "the disconnect never reached the search"
        ...
    assert fp.calls == []                                       # never sent
    assert fp.search_quota.remaining == 1                       # the reset's token is untouched
```

A companion test checks the opposite case: when two identical searches share one in-flight request and one caller leaves, the other still gets its answer.

## 3. A real response as the acceptance test

Every fare used to be for one adult. Before building party pricing, I captured one real two-adult quote from the supplier and traced it through the existing code. It showed a latent pricing error: the bag-cost algorithm priced two travellers' bags at €80 where the supplier's own services said €160, because it never looked at which traveller a service belonged to. That captured quote became the acceptance test — it had to fail on the old code and pass on the new — alongside five hand-written fixtures for the cases the real quote didn't exercise (unequal allowances, a service spanning two passengers, missing ids, incomplete coverage, a problem too large to solve).

*In this public repository the captured quote itself is not redistributed — it is the supplier's data. The acceptance test runs on a synthetic twin, `tests/fixtures/synthetic_two_adults_offer.json`: a fictional carrier, invented ids and times, and the same structure and the same two figures (427.74 for the tickets, four €40 services) as the real capture.*

```python
def test_two_adult_offer_prices_a_bag_for_each_traveller():
    """THE acceptance case. Tickets 427.74 for two; nothing included; each
    traveller needs two directional €40 services -> 160.00 (the old cover
    said 80.00: one traveller's worth next to a ticket for two). The
    figures mirror a real capture that is not redistributed; the offer
    itself is synthetic."""
    f = offer_to_flight(data(TWO_ADULTS), "AMS", "ARN")
    assert f.price_eur == 427.74
    assert f.bag_included is False
    assert f.bag_fee_eur == 160.0
    assert f.passengers == 2
```

The three existing one-adult fixtures are required to produce exactly the values they produced before — the regression guard for the path that was already right.

## 4. The outbound contract, as literal strings

No test ever calls a live API; third-party responses are fixtures — recorded and sanitised in the private repository, synthetic ones in the suppliers' documented shapes in this public one. That creates a blind spot: a typo in a URL constant would pass every test and fail only in production. So one test captures every outbound call the app makes to the map service and asserts the method and the exact destination as literal strings — deliberately not imported from the code under test — and, while it is there, that the API key travels in a header and never in a URL (where an HTTP client's error text would log it).

```python
    assert [(method, url) for method, url, _, _ in calls] == [
        ("GET", "https://api.heigit.org/pelias/v1/search"),                          # forward geocoding
        ("GET", "https://api.heigit.org/pelias/v1/reverse"),                         # reverse geocoding
        ("POST", "https://api.heigit.org/openrouteservice/v2/matrix/driving-car"),   # drive times (Matrix V2)
    ]
```

This test is the one that changed when the map provider moved to a new host — which is the point of it.

## 5. Races in the browser, made deterministic

The page can have several things in flight at once: a search, a slower earlier search, a "use my location" lookup, a debounced slider. The browser suite (Playwright, against the app in mock mode) holds requests at the network layer and releases them by hand, so a race that would be luck on a real network is reproduced every time:

```python
def hold_searches(page):
    """Hold every /api/search request; the test releases them by hand."""
    held = []
    page.route("**/api/search", lambda route: held.append(route))
    return held


def test_an_older_one_adult_response_never_overwrites_two_adult_results(app_page):
    """Ownership: a one-adult search is still on its way when a two-adult
    search starts and finishes. The old answer arriving afterwards changes
    nothing — cards, averages, footer and status stay two-adult."""
    held = hold_searches(app_page)
    app_page.click("#fParking")                                      # search A: one adult, held
    app_page.click("#adultsPlus"); app_page.click("#adultsApply")    # search B: two adults
    release(held[1])
    ...snapshot of the rendered page...
    release_late(held[0])                                            # the one-adult answer, late
    assert page_now == snapshot
```

The same harness covers a GPS answer arriving after the user pressed Forget, a destination lookup arriving after a reset, touch-target overlap on three phone widths, and a first visit that must send no request at all. When a test like this is added, I remove the fix on purpose to check that the test fails without it.

## 6. A secret can never reach a fixture

Fixtures are captured from live APIs by small scripts that read the key from a local `.env`, send at most two or three requests, and write only an allowlist of fields. The scripts refuse to write any body that contains the token, and the tests prove that refusal — including the case where the token appears inside a nested value:

```python
def test_a_body_carrying_the_key_is_refused(lib):
    token = "test_key_0000_not_a_real_one"
    with pytest.raises(SystemExit) as stop:
        lib.assert_no_token(json.dumps({"data": {"note": f"echo {token}"}}), token)
    assert token not in str(stop.value)                                        # the refusal does not repeat it
    lib.assert_no_token('{"data": {}}', token)                                 # no raise
    lib.assert_no_token('{"data": {}}', "")                                    # nothing to look for
```

*The capture scripts and the fixtures they wrote are not part of this public repository. The functions every capture went through are: `scripts/capture_lib.py` (the allowlist sanitiser, the list of what it dropped, the token refusal, the blanking of opaque ids), tested in `tests/test_capture_lib.py` on bodies written for the tests.*

Opaque per-search identifiers are blanked at write time, and the test for that checks that nothing else in the fixture changed.

## 7. Three defects caught in review

Independent review identified three defects that now have regression coverage:

- Collapsed clamp range: when Q1 equalled Q3 despite differing values, the scoring normalisation could assign an outlier the same score as the repeated values. The fix uses the raw range in that case, with five regression tests covering the affected axes and input shapes.
- Destination searched as an origin: a search to AMS could dispatch an AMS -> AMS request. The destination now remains visible and marked on the airport board but is excluded from provider searches. The destination-only case returns an explanation without a provider call.
- False "only airport" note: pull-request review caught an overbroad message before merge; it never shipped. Regression tests cover the two cases it would have misreported: all flights filtered out, and failures at every other airport.

These cases show how review findings become concrete regression tests.

## How it runs

Both suites run from a git worktree outside the repository before every delivery, so the real `.env` cannot be reached; the conftests force mock mode and blank the provider keys. On every pull request to main and every push to it, GitHub Actions runs the API suite and the browser suite on Python 3.13 and 3.14, and a third job builds a clean virtual environment from the production requirements alone, boots the app in production mode with dummy keys and checks `/healthz`. In this public repository a fourth job builds the demo's Docker image, runs it with no environment at all and repeats a visitor's first visit in a real browser. Each change ships — in the private repository — with a `CHANGES.md` entry that records what was tested, on which Python, and what was deliberately not verified.

## Beside the suites: the API from the outside

The two suites test the application from inside the process. A Postman collection (`postman/`) tests it the way a client would — HTTP in, HTTP out, no imports: 29 requests in four folders (health and HTTP contract, airport and location lookups, the search's business rules, and thirteen negative and boundary cases that must answer 422 with a readable reason), 98 named assertion groups. It runs with Newman against the Docker image in its own GitHub Actions workflow, and in the Postman app for a walk-through. It deliberately does not repeat what pytest proves better — quota behaviour, cancellation, supplier contracts — and it only ever runs against the demo: a guard refuses a non-local `base_url` unless told otherwise, and probes the page once per run for the demo marker before anything is sent — a development server, a gated one or an unreachable one gets no API request at all.

A TypeScript slice (`e2e-ts/`) ports eight of the browser tests to `@playwright/test`: strict TypeScript, page objects (`SearchPage`, `ResultCard`), locators by role, label and `data-testid` only, web-first assertions and no fixed waits. It covers the demo's first visit, the "Try Amsterdam" journey with the request body asserted, the direct-only filter, the return-date validation, a 500 and an aborted request via `page.route`, the quota note via a response fetched and patched in flight, a browser without geolocation, and the API through Playwright's request context. Playwright starts the server itself in demo mode with the gate and the provider keys blanked, and a global-setup guard refuses to run against any server whose page is not stamped as the demo (a reused development-mode server on the port aborts the run — `demo-guard.spec.ts` proves it); no retries anywhere, a trace kept for every failure; a separate CI job type-checks it, runs it, and keeps the HTML report and the traces of any failure.

## How the tests are built: agentic workflow

Paul writes the requirement and its acceptance criteria, reviews what comes back and decides what merges; a coding agent (Claude; for the Postman collection, ChatGPT's Codex) writes the code and the tests and runs them.

**From requirement to merged spec.** The requirement is a written brief: what must be shown, what is out of bounds (here: demo mode only, no live supplier, no secrets, the private search mechanism stays abstracted) and what "done" means. The agent reads the existing tests and reports what they start and cover before writing anything, proposes the list of specs and waits for a yes; then writes, runs the suite locally and hands over a diff on a branch. The agent pushes nothing; Paul reviews and pushes.

**Triage of a failure.** A red run is read before it is touched: the assertion, the screenshot or trace, and the app code it is about. The question is which is wrong, the test's expectation or the app's behaviour — the app's documented intent decides. A test built on a wrong assumption is corrected and said so; a real defect becomes an app fix with the test kept as its proof. Retries never make a failure go away. Paul decides when the two disagree.

**Review before merge, and what CI enforces.** Paul reads the whole diff, checks that nothing from the private repository leaked in, and reads the run output. CI then enforces it on every pull request to `main` and every push to it: both Python suites on 3.13 and 3.14, the production-install check, the Docker image's first visit, the Postman collection against the image and the TypeScript suite — each a job that fails when a test fails.

**Worked example, from this port.** The first run of the TypeScript suite failed three of eleven tests. Two shared one test-side mistake: `getByRole('status')` matched three elements, because the page's two `<output>` read-outs carry that role too — fixed by giving the status region an accessible name (`aria-label="Search status"`) and locating it by name. The third was a wrong assumption: the test expected `/healthz` in `openapi.json`, but `app/main.py` registers it with `include_in_schema=False` on purpose. The test was corrected, not the app. After the fixes: 11 passed, and 55 of 55 across five repeats.

What this suite is not: it is not a count to be proud of. It is the set of things that have gone wrong, or that a reviewer argued could go wrong, each pinned so it cannot go wrong again unnoticed.
