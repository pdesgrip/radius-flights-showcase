# Provenance

This repository is a public copy of a private project. It was made from a
clean export (`git archive`) of the private repository's `main` at commit
`df80dd27b3909a2d7c83fb05ce8a605afb0c87a3` — an export, not a clone, so no
history came along — and then reduced and extended as described below. It
has one commit.

Every file in the tree is listed here with where it comes from. Four kinds
of origin are used:

- **Written for this project** — code, tests, configuration and prose
  written for Radius Flights (see "How this project is run" in the README
  for how, and with which tools).
- **Hand-authored data** — small tables typed for this project, with the
  public source of any coordinates named.
- **Synthetic fixture** — a test fixture authored from scratch in the shape
  a supplier's API documents. No value in it was returned by a supplier.
- **Third-party asset** — someone else's work, with its licence.

## The files

| Files | Origin |
| --- | --- |
| `app/*.py`, `app/flights/*.py`, `app/geo/*.py` | Written for this project. `app/flights/mock.py` generates the demo's fares: they are fictional and deterministic, labelled with real airlines' names and codes so the comparison reads like one; no fare, schedule or availability in it comes from an airline or a supplier. `app/geo/mock.py` holds a twelve-town table (name and town-centre coordinates to four decimals, typed by hand) for offline geocoding. `app/handoff.py` holds the public home-page addresses of five airlines. |
| `app/static/index.html`, `app/static/app.js`, `app/static/styles.css` | Written for this project. No framework, no bundled library, no icon set, no image. The two typefaces are **not** in this repository — see "Loaded at run time" below. |
| `data/airports.json` | Hand-authored data: the 14 airports of the launch region — IATA code, name, city, country, coordinates, a check-in buffer in minutes and a parking price per day. The buffers and parking prices are the author's own estimates, not quoted prices. The coordinates were typed to four decimals when the project began and their source was not recorded then; on 8 December 2026 all 14 were compared with the airports' entries on [OurAirports](https://ourairports.com/data/) (whose data is released to the public domain) and each lies within 0.6 km of the reference point given there. |
| `data/destinations.json` | Hand-authored data: 122 destination airports for the autocomplete — IATA code, airport name, city, country. Names and codes only; no coordinates. |
| `data/comfort.json` | Hand-authored data: 35 airlines with the author's own editorial comfort rating (2.0–5.0) and a low-cost flag. Not taken from any rating service. |
| `tests/*.py`, `tests_ui/*.py` | Written for this project. Every response body that appears inline in a test (flight offers, geocoder and routing answers) was written for that test. |
| `tests/fixtures/duffel_offer_request_response.json`, `duffel_single_offer_with_services.json`, `duffel_single_offer_repriced.json`, `duffel_round_trip_offer_with_services.json` | Synthetic fixtures, authored from scratch for this repository in the shape of Duffel's documented offer-request and offer responses: a fictional carrier (`ZZ`, "Example Air"), invented ids, times and prices. They replace four fixtures of the same names in the private repository. |
| `tests/fixtures/synthetic_two_adults_offer.json`, `synthetic_two_adults_search.json` | Synthetic fixtures, authored from scratch for this repository. The private repository tests against a real two-adult quote captured from the supplier; that capture is not redistributed. These are its synthetic twins: the same structure (two passengers, no checked bag on any segment, four baggage services each naming one passenger and one direction) and the same two figures the acceptance test asserts (427.74 for the tickets, 40.00 per service) — everything else invented. |
| `tests/fixtures/duffel_synthetic_party_*.json` (five files) | Synthetic fixtures, hand-designed in the private project for the party-pricing cases the real quote did not exercise; each carries a `_fixture_note` saying what it is and what it must price at. Unchanged here except the fictional carrier's name. |
| `scripts/capture_lib.py` | Written for this project. The sanitiser functions of the private repository's capture scripts (allowlist, dropped-paths list, token refusal, blanking of opaque ids), moved into one module. The capture scripts themselves are not published. |
| `scripts/first_visit.py`, `scripts/check_prod_install.sh` | Written for this project. |
| `docs/screenshots/demo-960.png`, `docs/screenshots/demo-phone.png` | Made for this repository by `scripts/first_visit.py --shots`: screenshots of this app in demo mode, searched from Amsterdam. Every fare shown is fictional; the airline names are labels on the mock provider's output. |
| `Dockerfile`, `.dockerignore`, `.github/workflows/tests.yml` | Written for this project (the workflow extends the private repository's with the Docker job). |
| `postman/Radius.postman_collection.json`, `postman/README.md`, `.github/workflows/postman.yml`, `scripts/postman_guard_stub.js`, `scripts/check_postman_guard.sh` | Written for this project: a Postman collection against the demo (fictional data only; two collection variables, `base_url` and `allow_remote`; no credentials), its notes, the workflow that runs it with Newman against the Docker image, and the stub server and shell check that prove the collection's demo guard sends nothing to a server that is not the demo. |
| `e2e-ts/**` | Written for this project: a TypeScript Playwright port of eight browser tests (page objects, fixtures, an API wrapper), its config, README and lockfile. `node_modules/` is not in the repository; `@playwright/test`, `typescript` and `@types/node` are fetched from npm by `npm ci` (versions pinned in `e2e-ts/package.json`). |
| `requirements.txt`, `constraints.txt`, `requirements-dev.txt`, `.python-version` | Written for this project: version pins. The packages they name are installed from PyPI when you install or build; none is copied into this repository. |
| `.env.example`, `.gitignore`, `.gitattributes` | Written for this project. `.env.example` holds variable names and no values. |
| `README.md`, `TESTING.md`, `PROVENANCE.md` | Written for this project. `TESTING.md` is the author's page "How Radius Flights is tested", with its numbers and fixture notes adjusted to this public tree. |

## Loaded at run time, not included

- **Typefaces.** The page asks Google Fonts for Archivo and IBM Plex Mono
  (both published under the SIL Open Font License 1.1). No font file is in
  this repository.
- **Newman** (Postman's command-line runner, Apache-2.0) is fetched from npm by `npx` when the Postman workflow or the local command in `postman/README.md` runs; it is not in this repository.
- **Python packages.** FastAPI, uvicorn, httpx, certifi, pydantic and
  python-dotenv in production; pytest, pytest-asyncio, Playwright,
  pytest-playwright and pip-audit for development — each under its own
  licence, fetched from PyPI.

## Removed from the private tree before publication

- Every fixture captured from a supplier's API, and the fixtures derived
  from such captures (replaced by the synthetic ones above).
- The scripts that made those captures, and the tests of their request
  builders.
- The investigation notes that discuss suppliers' responses.
- The project's internal working documents (change log, working agreement
  and tool configuration).
- The commit history.

Nothing in this repository is a supplier's response, a supplier's licensed
data, a credential, or a private person's data.
