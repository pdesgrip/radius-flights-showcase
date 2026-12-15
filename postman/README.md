# Radius API regression in Postman

Black-box HTTP tests for the public showcase, complementing pytest and Playwright. Run only against the local demo with fictional fares and estimated drive times. No keys or supplier calls are required.

## Run locally

From the repository root:

```sh
docker build -t radius-flights-demo .
docker run --rm -p 8000:8000 radius-flights-demo
```

Import `postman/Radius.postman_collection.json` into Postman Desktop, select Run, and execute all folders. The collection variable `base_url` defaults to `http://127.0.0.1:8000`.

Alternatively, with Node.js:

```sh
npx --yes newman@6.2.1 run postman/Radius.postman_collection.json
```

A nonzero exit code indicates failure. The separate GitHub Actions workflow runs the same collection against the Docker demo.

## Coverage

| Folder | Requests | Purpose |
| --- | ---: | --- |
| Smoke and HTTP contract | 3 | Health, HEAD, security headers, OpenAPI |
| Airport and location lookup | 9 | Autocomplete, geocoding, reverse lookup, invalid input |
| Search business rules | 4 | Party pricing, ranking, door-to-door time, filters, empty results |
| Search negative and boundary tests | 13 | Bounds, required fields, malformed values, cross-field dates |

29 requests contain 98 named assertion groups, not 98 independent test cases. Fixed fictional dates keep mock inputs repeatable. Cost checks allow cents rounding. Direct-only searches may validly return no results; the unfiltered and optional-charge searches require nonempty results.

Provider failure injection, real supplier contracts, quota and cancellation remain the responsibility of pytest. OpenAPI operation presence is checked, not full schema conformance. Authentication is intentionally excluded from the unauthenticated demo. No live performance claim is made.

## Interview demonstration

Run the health check, inspect the two-adult search response, show the post-response JavaScript assertions, then run all folders and inspect the expected 422 cases. Explain how Newman's exit code can serve as a CI quality gate. The local URL guard is a convenience, not a network security boundary.
