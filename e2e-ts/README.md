# e2e-ts — the TypeScript Playwright slice

A port of eight of the browser tests to `@playwright/test` with TypeScript
(strict), the page object model, role/test-id locators and web-first
assertions. It is an addition beside the Python suites, not a replacement:
`tests/` and `tests_ui/` are unchanged and still the larger suites.

It runs **only against demo mode**. Playwright starts the app itself
(`webServer` in `playwright.config.ts`) with `APP_ENV=demo`, which forces
the built-in mock flight provider and estimated drive times whatever keys
exist on the machine. No fare supplier is called, no secret is read.

## What is in it

| Spec | Shows |
|---|---|
| `demo-first-visit.spec.ts` | the empty state: banner and "Try Amsterdam" before any request, nothing searched |
| `try-amsterdam.spec.ts` | the core journey: one tap, one search, fictional fares; the request body is asserted |
| `direct-filter.spec.ts` | a filter: fewer cards, the hidden-flights note, every survivor direct |
| `return-date-validation.spec.ts` | form validation: a return on/before the departure is refused before any request |
| `server-error-retry.spec.ts` | an error state via network mocking (`route.fulfill` 500, `route.abort`) and a working retry |
| `quota-note.spec.ts` | response mutation (`route.fetch` + patch): the supplier-quota note, countdown and retry |
| `geolocation-unavailable.spec.ts` | an init script removes `navigator.geolocation`; the page explains itself |
| `api-contract.spec.ts` | the API from the outside with Playwright's `request` context, no browser |

`pages/` holds the page objects (`SearchPage`, `ResultCard`), `support/` the
fixtures (a seeded returning visitor, a pinned date) and the API wrapper.

## Prerequisites

Node.js LTS (22) with npm, and the repository's Python virtualenv (the
server under test). The commands below are for Git Bash on Windows; each is
one line.

## Install

```
cd "/c/Users/<you>/path/to/radius-flights-showcase/e2e-ts"
```

```
npm ci
```

```
npx playwright install chromium
```

## Run

Activate the Python virtualenv first, in the same shell, so `python` is the
one with the app's requirements (Playwright starts `python -m uvicorn`):

```
source ../.venv/Scripts/activate
```

```
npm test
```

Other useful forms:

```
npm run test:headed
```

```
npx playwright test tests/quota-note.spec.ts
```

```
npm run report
```

```
npm run typecheck
```

If a server is already running on port 8767 the suite reuses it (locally
only; in CI it always starts its own).

## Where failures land

A failing test leaves a screenshot and a trace under `test-results/`
(`trace: 'retain-on-failure'`); in CI both are uploaded as workflow
artifacts together with the HTML report. Open a trace with:

```
npx playwright show-trace test-results/<folder>/trace.zip
```

There are no retries, locally or in CI, on purpose: a flaky test fails,
where its cause can be fixed, rather than passing on a second attempt.
