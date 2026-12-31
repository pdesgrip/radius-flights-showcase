# Radius Flights

[![tests](https://github.com/pdesgrip/radius-flights-showcase/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/pdesgrip/radius-flights-showcase/actions/workflows/tests.yml)
[![postman](https://github.com/pdesgrip/radius-flights-showcase/actions/workflows/postman.yml/badge.svg?branch=main)](https://github.com/pdesgrip/radius-flights-showcase/actions/workflows/postman.yml)

**Live demo: [radius-flights-showcase.onrender.com](https://radius-flights-showcase.onrender.com)** —
this repository running in demo mode: fictional fares and estimated drive
times, and no call to any flight supplier. Press "Try Amsterdam".

[Try the demo](https://radius-flights-showcase.onrender.com) · [Read a real defect investigation](TESTING.md#3-a-real-response-as-the-acceptance-test) · [See the test inventory](TEST_INVENTORY.md)

Radius is a flight-comparison web app that searches from **where you live**,
not from an airport. You give it a location and how far you are willing to
drive; it finds every airport inside that driving radius and puts every
flight from all of them into one comparison.

The comparison is ranked on what the trip really costs and takes: the
**true cost** (ticket, checked bags for the whole party, airport parking,
fuel for the drive), the **door-to-door time** (drive, check-in buffer,
flight), comfort and directness. Every score carries its explanation, and
the page says so plainly whenever a number is an estimate or a price is
unknown. It is a FastAPI backend and a vanilla-JavaScript frontend with no
build step.

**Status:** the private beta is on hold pending a permitted fare supplier.
This repository is a public copy of the code for review, deployed as the
live demo above from `main` once CI has passed; the demo runs on
**fictional fares** and estimated drive times, and contains no supplier data
and no keys.

| 960 px | Phone |
| --- | --- |
| ![The demo at 960 px: a search from Amsterdam](docs/screenshots/demo-960.png) | ![The demo on a phone: the ranked result cards](docs/screenshots/demo-phone.png) |

Both screenshots are the demo, searched from Amsterdam, taken with Playwright
by `scripts/first_visit.py`.

## Run the demo

The quickest way is the [live demo](https://radius-flights-showcase.onrender.com).
To run the same thing yourself:

**With Docker** — no keys, no configuration:

```bash
git clone https://github.com/pdesgrip/radius-flights-showcase.git
cd radius-flights-showcase
docker build -t radius-flights-demo .
docker run --rm -p 8000:8000 radius-flights-demo
# open http://localhost:8000 and press "Try Amsterdam"
```

The image runs the app as `APP_ENV=demo`: the built-in mock flight provider
and straight-line drive-time estimates are forced whatever the environment
holds, no `.env` is read, and the page carries a banner — "Demo — fictional
fares and estimated drive times. Nothing here is a real price." — shown only
because the server marks the page as the demo. The container
runs as a non-root user, listens on port 8000 and answers `GET /healthz`.

**Locally, in a virtual environment** (Python 3.13 or 3.14):

```bash
python -m venv .venv
source .venv/bin/activate            # Windows (Git Bash): source .venv/Scripts/activate
pip install -r requirements-dev.txt  # the pinned production set + the test tooling
APP_ENV=demo uvicorn app.main:app    # open http://127.0.0.1:8000
```

Without `APP_ENV` the app starts in `development` mode: the same mock
providers and the same page, without the demo banner and the "Try Amsterdam"
button. `.env.example` lists every setting; none is needed.

## How it is tested

```bash
playwright install chromium          # once per machine: the UI suite's browser
python -m pytest tests/ -q           # API suite — 397 tests
python -m pytest tests_ui/ -q        # browser suite (Playwright) — 153 tests
```

Both suites are offline and deterministic: they force mock mode and never
call a live API. On every pull request to `main` and every push to it, GitHub Actions runs both on Python
3.13 and 3.14, proves that the production install boots from a clean
environment, and builds the Docker image, runs it with no environment at all
and repeats a visitor's first visit in a real browser
(`.github/workflows/tests.yml`). A push to `main` whose checks pass is then
deployed to the live demo on Render.

A third layer tests the running server from the outside: a Postman
collection of 29 requests (98 assertion groups) covering the HTTP contract,
the lookups, the search's business rules and its validation errors, run with
Newman against the Docker image in its own workflow
(`.github/workflows/postman.yml`). It needs no keys; see
[postman/README.md](postman/README.md).

A fourth, smaller layer is a TypeScript suite (`e2e-ts/`, `@playwright/test`,
strict TypeScript, page objects, role and test-id locators): 17 tests across
10 spec files: eight ported browser tests, four API-contract tests and five
demo-guard tests — the core journey, a filter, form validation, an error
state via network mocking, a response patched in flight, the API through
Playwright's request context, and the guard that keeps the suite on the demo. Playwright starts the app in demo mode
itself; it runs as its own job in the same workflow and uploads the HTML
report and traces. See [e2e-ts/README.md](e2e-ts/README.md).

What the tests are for — six examples, each with the reason it exists, and a
note on three defects caught in review — is in
**[TESTING.md](TESTING.md)**. The complete list — every test in every suite,
grouped by area, generated from the code by `scripts/test_inventory.py` and
checked in CI — is **[TEST_INVENTORY.md](TEST_INVENTORY.md)**.

## Architecture

```
app/main.py            the endpoints; a search = airports in the radius -> fan-out -> price -> score -> rank
app/config.py          provider wiring and the three modes (development, demo, production)
app/geo/               drive times + geocoding: openrouteservice (live), haversine estimator (mock and fallback)
app/flights/           flight providers that stack (duffel, kiwi, mock) and the supplier's search quota
app/cached_lookups.py  caching, coalescing of identical in-flight searches, offer expiry (app/cache.py)
app/enrichment.py      true cost for the party, door-to-door time, comfort, the filters
app/scoring.py         the ranking engine: weighted, relative to the result set, pure and I/O-free
app/handoff.py         the one link a result card may carry, and the note saying what it opens
app/static/            the frontend: index.html, app.js, styles.css — no framework, no build step
data/                  hand-authored tables: the airports, airline comfort ratings, destinations
```

## How this project is run

Every change goes the same way: **proposal → review → implement → both
suites green → review → land.** A change starts as a written brief; a
proposal (what, why, which files, which tests) is reviewed before any code is
written; the implementation is one small change-set with its tests; both
suites must be green before it is delivered; the diff is reviewed again; then
it is landed, and CI repeats the suites on two Python versions.

AI tooling is part of that process, and it is stated plainly here: the
implementation is written with **Claude Code**, and designs and diffs are
reviewed by **independent models** before they land. The author's role is
the briefs, the design decisions, the reviews, the test gates and the
deployment — what gets built, what is refused, and when a change is good
enough to ship.

## What is not in this repository

Nothing licensed, private or supplier-confidential: no supplier responses
(the test fixtures are synthetic, written for this repository), no capture
scripts, no investigation notes. This repository started from a clean,
single-commit export of the private code; subsequent changes have their own
pull-request history here. **[PROVENANCE.md](PROVENANCE.md)** lists every
file and where it comes from.

## Licence and contact

All rights reserved. Source published for review; recruiters and reviewers
may use the live demo or run it locally for evaluation.

Paul Desgrippes — paul@radiusflights.com
