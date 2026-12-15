# Radius API regression in Postman

Black-box HTTP tests for the public showcase, complementing pytest and Playwright. Run only against the local demo with fictional fares and estimated drive times. No keys or supplier calls are required.

## Run locally

From the repository root:

```sh
docker build -t radius-flights-demo .
docker run --rm -p 8000:8000 radius-flights-demo
```

Import `postman/Radius.postman_collection.json` into Postman Desktop, select Run, and execute all folders. The collection variable `base_url` defaults to `http://127.0.0.1:8000`. A collection-level pre-request script refuses any other host unless the collection variable `allow_remote` is set to `true` — a guard against running the fictional-fare assertions against a real deployment by accident, not a security boundary. To run against a remote demo, set `base_url` and `allow_remote=true` (Newman: `--env-var base_url=https://… --env-var allow_remote=true`).

Alternatively, with Node.js:

```sh
npx --yes newman@6.2.1 run postman/Radius.postman_collection.json
```

A nonzero exit code indicates failure. The separate GitHub Actions workflow (`.github/workflows/postman.yml`) builds the Docker image and runs the same collection against it on every push to `main` and on pull requests that touch the app, the data, the image or the collection.

## Coverage

| Folder | Requests | Purpose |
| --- | ---: | --- |
| Smoke and HTTP contract | 3 | Health, HEAD, security headers, OpenAPI |
| Airport and location lookup | 9 | Autocomplete, geocoding, reverse lookup, invalid input |
| Search business rules | 4 | Party pricing, ranking, door-to-door time, filters, empty results |
| Search negative and boundary tests | 13 | Bounds, required fields, malformed values, cross-field dates |

29 requests contain 98 named assertion groups, not 98 independent test cases. Fixed fictional dates keep mock inputs repeatable. Cost checks allow cents rounding. Direct-only searches may validly return no results; the unfiltered and optional-charge searches require nonempty results.

Provider failure injection, real supplier contracts, quota and cancellation remain the responsibility of pytest. OpenAPI operation presence is checked, not full schema conformance. Authentication is intentionally excluded from the unauthenticated demo. No live performance claim is made.
