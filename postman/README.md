# Radius API regression in Postman

Black-box HTTP tests for the public showcase, complementing pytest and Playwright. Run only against the local demo with fictional fares and estimated drive times. No keys or supplier calls are required.

## Run locally

From the repository root:

```sh
docker build -t radius-flights-demo .
docker run --rm -p 8000:8000 radius-flights-demo
```

Import `postman/Radius.postman_collection.json` into Postman Desktop, select Run, and execute all folders. The collection variable `base_url` defaults to `http://127.0.0.1:8000`.

## The demo guard

A collection-level pre-request script runs before every request and refuses to send it unless two things hold, checked in that order and in separate branches:

1. **`base_url` is local** (`127.0.0.1` or `localhost`) — or the collection variable `allow_remote` is `true`. A rejected remote gets no HTTP request at all, not even the probe below. To run against a remote demo deliberately: `--env-var base_url=https://… --env-var allow_remote=true`.
2. **The server is the demo.** The first request of a run probes `GET /` once and requires a 200 whose page carries `data-demo="true"` — the marker the app stamps on `<html>` only when it runs with `APP_ENV=demo` (`/healthz` says nothing about the mode and is exempt from the beta gate, so it is not enough). A 401 (a `BETA_PASSWORD` gate), any other status, a missing marker, a timeout or a connection failure are refusals. The verdict is cached for the run against the resolved `base_url`; a different `base_url` is probed again. `allow_remote` does not relax this check: remote is allowed, non-demo never is.

On a refusal every request records one failed assertion naming the reason and is skipped (`pm.execution.skipRequest()`), so the run is red and nothing reaches `/api/`. The same rule is applied to the TypeScript suite by `e2e-ts/support/demoGuard.ts`.

Two consequences for reading a run: Newman's summary table counts the probe, so a full green run shows **30 requests executed** for the 29 in the collection; and the 98 assertion groups are the collection's own — the guard's assertion appears only when it fails.

The guard is verified with `scripts/check_postman_guard.sh`: Newman runs the search folder against `scripts/postman_guard_stub.js`, a server whose `GET /` answers slowly and without the marker, and the check passes only if the run is red and the stub's log shows exactly one `GET /` and no request to `/api/`. CI runs it on every change to the collection. It is verified on **Newman 6.2.1 only** — Postman Desktop was not available where this was built; the script uses only `pm.variables`, `pm.sendRequest`, `pm.test` and `pm.execution.skipRequest`, all documented for the desktop sandbox, but a first desktop run should be watched.

Alternatively, with Node.js:

```sh
npx --yes newman@6.2.1 run postman/Radius.postman_collection.json
```

A nonzero exit code indicates failure. The separate GitHub Actions workflow (`.github/workflows/postman.yml`) builds the Docker image, runs the same collection against it, and then runs the demo-guard check, on every push to `main` and on pull requests that touch the app, the data, the image, the collection or the guard check.

## Coverage

| Folder | Requests | Purpose |
| --- | ---: | --- |
| Smoke and HTTP contract | 3 | Health, HEAD, security headers, OpenAPI |
| Airport and location lookup | 9 | Autocomplete, geocoding, reverse lookup, invalid input |
| Search business rules | 4 | Party pricing, ranking, door-to-door time, filters, empty results |
| Search negative and boundary tests | 13 | Bounds, required fields, malformed values, cross-field dates |

29 requests contain 98 named assertion groups, not 98 independent test cases. Fixed fictional dates keep mock inputs repeatable. Cost checks allow cents rounding. Direct-only searches may validly return no results; the unfiltered and optional-charge searches require nonempty results.

Provider failure injection, real supplier contracts, quota and cancellation remain the responsibility of pytest. OpenAPI operation presence is checked, not full schema conformance. Authentication is intentionally excluded from the unauthenticated demo. No live performance claim is made.
