"""Radius Flights API. Run: uvicorn app.main:app --reload"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .auth import BetaGateMiddleware
from .security_headers import SecurityHeadersMiddleware
from .config import flight_providers, geo_provider, is_demo, load_airports
from .geo.base import error_summary
from .geo.mock import HaversineEstimator, haversine_km
from .schemas import GeocodeResult
from .enrichment import airline_comfort, door_to_door_minutes, passes_filters, trip_directness, true_cost
from .handoff import build_handoff
from .cached_lookups import cached_drive_times, cached_search_many
from .logging_config import configure_logging
from .schemas import ScoreBreakdown, ScoredFlight, SearchRequest, SearchResponse
from .scoring import Scorable, score_options
import logging

# Once, at import: the "radius" family gets its handler and level (LOG_LEVEL).
# Idempotent, so --reload and a reload in tests never stack handlers.
configure_logging()
logger = logging.getLogger("radius.geo")
search_logger = logging.getLogger("radius.search")

app = FastAPI(title="Radius Flights", version="0.2.0")
# No CORS middleware on purpose: the frontend is served by this app, so the
# API is same-origin. Middleware order: later = outer. The beta gate wraps
# everything (static mount included); the security headers wrap the gate, so
# even its 401 carries them.
app.add_middleware(BetaGateMiddleware)
app.add_middleware(SecurityHeadersMiddleware)


def _finite(obj):
    """Render non-finite floats as strings. FastAPI's JSON response refuses
    inf/nan, and a validation error echoes the offending input — so a
    hand-crafted 1e400 in a request turned a clean 422 into a 500."""
    if isinstance(obj, float) and not math.isfinite(obj):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_finite(v) for v in obj]
    return obj


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": _finite(jsonable_encoder(exc.errors()))})


@app.api_route("/healthz", methods=["GET", "HEAD"], include_in_schema=False)
async def healthz(request: Request) -> Response:
    """The host's health check. Open (the beta gate exempts exactly this
    path, GET/HEAD) and self-contained: no provider, no cache, no I/O —
    it must answer in milliseconds even with the flight quota exhausted.
    HEAD gets the status alone, no body."""
    if request.method == "HEAD":
        return Response(status_code=200, media_type="application/json")
    return JSONResponse({"status": "ok", "version": app.version})


import json as _json

_DEST_PATH = Path(__file__).resolve().parent.parent / "data" / "destinations.json"
with open(_DEST_PATH, encoding="utf-8") as _f:
    _DESTINATIONS = _json.load(_f)


@app.get("/api/airports")
async def airport_search(q: str) -> list[dict]:
    """Destination-airport autocomplete. Matches IATA, city, or airport name.
    IATA prefix matches rank first (typing 'bar' should offer Barcelona, but
    typing 'BCN' should put BCN top)."""
    q = q.strip().lower()
    if len(q) < 2:
        return []
    iata_hits, text_hits = [], []
    for a in _DESTINATIONS:
        if a["iata"].lower().startswith(q):
            iata_hits.append(a)
        elif q in a["city"].lower() or q in a["name"].lower():
            text_hits.append(a)
    return (iata_hits + text_hits)[:7]


@app.get("/api/geocode", response_model=list[GeocodeResult])
async def geocode(q: str) -> list[GeocodeResult]:
    """Resolve a free-text place name to candidate locations. Proxied through
    the backend so the geo API key never reaches the browser."""
    q = q.strip()
    if len(q) < 2:
        return []
    geo = geo_provider()
    try:
        return await geo.geocode(q, limit=5)
    except Exception as exc:
        # Loud in the log, honest to the client. A 503 says "the geocoder is
        # down, not your query" — an unhandled 500 would say nothing useful.
        # Class, status and path only: the query string of the failed GET
        # holds the place the user typed, and httpx quotes the full URL in
        # its message, so neither the message nor a traceback may be logged.
        logger.error("geocode failed: provider=%s error=%s", geo.name, error_summary(exc))
        raise HTTPException(
            status_code=503, detail="Geocoding is temporarily unavailable — try again shortly."
        )


@app.get("/api/reverse", response_model=GeocodeResult | None)
async def reverse(
    lat: float = Query(ge=-90, le=90, allow_inf_nan=False),
    lon: float = Query(ge=-180, le=180, allow_inf_nan=False),
) -> GeocodeResult | None:
    """Coordinates -> place name, so 'use my location' can show WHERE the
    search is actually from (and the user can spot a wrong browser fix)."""
    geo = geo_provider()
    try:
        return await geo.reverse_geocode(lat, lon)
    except Exception as exc:
        # A failed lookup just means the UI shows coordinates — degraded,
        # not broken, so a WARNING; same privacy rule as geocode (the query
        # string of the failed GET is the user's position).
        logger.warning("reverse geocode failed: provider=%s error=%s", geo.name, error_summary(exc))
        return None


# Straight-line distance can never beat road distance, so any airport beyond
# radius x generous-max-speed as the crow flies is provably unreachable and
# never needs a real drive-time lookup. This is what keeps the ORS matrix call
# small (free tier caps at 25 locations) when the airport DB grows EU-wide.
PREFILTER_MAX_SPEED_KMH = 130.0


def prefilter_airports(lat: float, lon: float, radius_minutes: int, airports):
    max_km = radius_minutes / 60.0 * PREFILTER_MAX_SPEED_KMH
    return [a for a in airports if haversine_km(lat, lon, a.lat, a.lon) <= max_km]


async def _client_gone(request: Request) -> None:
    """Resolves when the client disconnects. After the body has been read,
    the only message left on the request channel is http.disconnect — which
    uvicorn (and the middlewares) deliver the moment the browser aborts.
    Nothing cancels a running handler on its own, so the search watches."""
    while True:
        message = await request.receive()
        if message["type"] == "http.disconnect":
            return


def _being_cancelled() -> bool:
    """Whether a cancellation is aimed at the current task — a cancel()
    request not yet consumed by uncancel(). This is the handler asking
    about itself from its own ``finally``."""
    me = asyncio.current_task()
    return me is not None and me.cancelling() > 0


async def _cancel_and_settle(task: asyncio.Task) -> None:
    """Cancel ``task`` and wait until it has really finished. Runs in the
    handler's ``finally`` — which may itself be mid-cancellation: Starlette's
    middleware stack runs the handler under anyio task groups whose
    cancellation is level-triggered, re-raising CancelledError at EVERY
    await, so one await here could return before the task is done. Keep
    waiting until it is; the handler's own cancellation is re-raised by
    the caller afterwards, never swallowed here."""
    task.cancel()
    while not task.done():
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _stop_watching(gone: asyncio.Task) -> None:
    """The last step of the handler's cleanup: settle the disconnect
    watcher, so no task outlives its request — and then, if a cancellation
    was aimed at the handler (before this cleanup or during it), re-raise
    it: the suppressed awaits must never turn a cancelled handler into one
    that returns a response."""
    await _cancel_and_settle(gone)
    if _being_cancelled():
        raise asyncio.CancelledError()


_AIRLINE_CODE = re.compile(r"[A-Z0-9]{2,3}")


def _handoff_counts(results: list[ScoredFlight]) -> tuple[dict[str, int], list[str]]:
    """Per returned card: which kind of hand-off link it got, or none — and
    the distinct airline codes of the cards that got none (the airlines to
    add to app/handoff.py next). Link AVAILABILITY only: nothing here knows
    about clicks or whether a fare matched. The four counts sum to the
    number of cards. Codes come from supplier data, so anything that is
    not a plain 2-3 character code is logged as "??"."""
    counts = {"provider": 0, "search": 0, "site": 0, "none": 0}
    missing: set[str] = set()
    for r in results:
        if r.handoff is not None:
            counts[r.handoff.kind] += 1
            continue
        counts["none"] += 1
        code = (r.flight.airline_code or "").upper()
        missing.add(code if _AIRLINE_CODE.fullmatch(code) else "??")
    return counts, sorted(missing)


def _log_search_summary(req: SearchRequest, started: float, *, airports: int, served: int,
                        limited: int, busy: int, failed: int, results: int, hidden: int,
                        cached: int, handoff: dict[str, int] | None = None,
                        handoff_missing: list[str] | None = None, skipped_destination: int = 0) -> None:
    """ONE line per search, once the response is assembled. Counts only:
    never the home coordinates, the location name, the client address or
    any header — the destination, radius and number of adults are the
    whole of what a line says about the request. ``handoff=`` counts the
    returned cards by link kind (they sum to ``results``);
    ``handoff_missing=`` names the airlines without a link, only when
    there are any."""
    h = handoff or {"provider": 0, "search": 0, "site": 0, "none": 0}
    missing = f" handoff_missing={','.join(handoff_missing)}" if handoff_missing else ""
    search_logger.info(
        "search: dest=%s radius=%d adults=%d airports=%d served=%d skipped_destination=%d limited=%d busy=%d failed=%d "
        "results=%d hidden=%d cached=%d handoff=provider:%d search:%d site:%d none:%d%s took=%.1fs",
        req.destination.upper(), req.radius_minutes, req.adults, airports, served, skipped_destination,
        limited, busy, failed, results, hidden, cached, h["provider"], h["search"], h["site"], h["none"],
        missing, time.monotonic() - started,
    )


@app.post("/api/search", response_model=SearchResponse)
async def search(req: SearchRequest, request: Request) -> SearchResponse:
    started = time.monotonic()
    geo = geo_provider()
    providers = flight_providers()

    candidates = prefilter_airports(req.lat, req.lon, req.radius_minutes, load_airports())
    if not candidates:
        _log_search_summary(req, started, airports=0, served=0, limited=0, busy=0, failed=0,
                            results=0, hidden=0, cached=0)
        return SearchResponse(
            airports_in_radius=[], airports_out_of_radius=[], results=[],
            hidden_by_filters=0, failed_airports=[],
            provider="+".join(p.name for p in providers),
            adults=req.adults,
            demo=is_demo(),
        )
    # Honest flag: True whenever the numbers are straight-line estimates —
    # because the estimator IS the configured provider (no ORS key), or
    # because live routing failed and we fell back to it below.
    drive_times_estimated = isinstance(geo, HaversineEstimator)
    try:
        reach = await cached_drive_times(geo, req.lat, req.lon, candidates)
    except Exception as exc:
        # Class, status and path only (see error_summary): a traceback would
        # quote the provider's error, and a geo call's URL can carry the
        # user's position.
        logger.error("geo provider failed (%s); falling back to haversine estimates",
                     error_summary(exc))
        reach = await HaversineEstimator().drive_times(req.lat, req.lon, candidates)
        drive_times_estimated = True

    reach.sort(key=lambda r: r.drive_minutes)
    in_radius = [r for r in reach if r.drive_minutes <= req.radius_minutes]
    out_of_radius = [r for r in reach if r.drive_minutes > req.radius_minutes]
    by_iata = {r.airport.iata: r for r in in_radius}

    # The destination is never an origin. It stays listed — it is in reach —
    # but is not asked for flights to itself; the response names it. With no
    # origin left there is nothing to search — because the destination was
    # the only airport in reach, or because no airport was in reach at all
    # (the straight-line prefilter let some through, every drive time was
    # too long) — so: an honest empty answer, no provider call, no token.
    dest = req.destination.upper()
    origins = [iata for iata in by_iata if iata.upper() != dest]
    skipped_destination = dest if len(origins) < len(by_iata) else None
    if not origins:
        _log_search_summary(req, started, airports=len(by_iata), served=0, limited=0, busy=0, failed=0,
                            results=0, hidden=0, cached=0,
                            skipped_destination=int(skipped_destination is not None))
        return SearchResponse(
            airports_in_radius=in_radius, airports_out_of_radius=out_of_radius, results=[],
            hidden_by_filters=0, failed_airports=[],
            drive_times_estimated=drive_times_estimated,
            skipped_destination=skipped_destination,
            provider="+".join(p.name for p in providers),
            adults=req.adults,
            demo=is_demo(),
        )

    # by_iata preserves drive-time order: when quota tokens are scarce the
    # nearest airports are served first, so a partial result is the useful part.
    # The fan-out runs as a task watched for the browser going away: app.js
    # aborts the previous search on every new one, and a disconnected search
    # stops dispatching work that no remaining caller needs — its callers are
    # counted out, and a fetch nobody waits for drops out before its token.
    # A request already sent has spent its token and may finish and populate
    # the cache. The watcher is cancelled AND awaited in the finally below —
    # on completion, on error and on cancellation of this handler — so no
    # task outlives the request; a cancelled handler also cancels its
    # fan-out and waits for it to settle (the per-key waiter accounting in
    # cached_search_airport has then run; the inner fetch stays shielded
    # for any other caller), then the watcher, and ends cancelled.
    fan_task = asyncio.create_task(cached_search_many(
        list(providers), origins=origins,
        destination=req.destination.upper(), departure_date=req.departure_date,
        return_date=req.return_date,
        include_bag=req.filters.include_bag,   # dedupe keeps the cheapest ALL-IN duplicate
        adults=req.adults,                     # one request per airport for the whole party
    ), name="radius.search.fanout")
    gone = asyncio.create_task(_client_gone(request), name="radius.search.disconnect-watch")
    try:
        done, _ = await asyncio.wait({fan_task, gone}, return_when=asyncio.FIRST_COMPLETED)
        if fan_task not in done:
            fan_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await fan_task
            logger.info("search abandoned: client disconnected (dest=%s, %d airports)",
                        req.destination.upper(), len(origins))
            return Response(status_code=499)   # the client is gone; nobody reads this
        fan = fan_task.result()
        return _assemble(req, started, fan, in_radius, out_of_radius, by_iata,
                         drive_times_estimated, providers, skipped_destination)
    finally:
        if _being_cancelled() and not fan_task.done():
            await _cancel_and_settle(fan_task)   # nobody will read its result; its waiter is counted out
        await _stop_watching(gone)


def _assemble(req: SearchRequest, started: float, fan, in_radius, out_of_radius, by_iata,
              drive_times_estimated: bool, providers, skipped_destination: str | None = None) -> SearchResponse:
    """Filter, price, score and rank the fan-out's flights into the response,
    then log the one summary line."""
    for iata, at in fan.fetched_at.items():
        by_iata[iata].fetched_at = at          # "prices checked N min ago", per served airport

    kept, hidden = [], 0
    for fl in fan.flights:
        if fl.origin not in by_iata:
            continue
        reachable = by_iata[fl.origin]
        # "Home" means the front door at both ends: "leave home after"
        # subtracts this airport's buffer and drive from take-off, "home by"
        # adds the drive to the landing.
        if not passes_filters(fl, req.filters,
                              home_drive_minutes=reachable.drive_minutes,
                              home_buffer_minutes=reachable.airport.buffer_minutes):
            hidden += 1
            continue
        kept.append({
            "flight": fl, "reachable": reachable,
            "comfort": airline_comfort(fl.airline_code),
            "cost": true_cost(fl, reachable, req.trip_days,
                              req.filters.include_bag, req.filters.include_parking),
            "door": door_to_door_minutes(fl, reachable),
        })

    scores = score_options(
        [Scorable(key=k["flight"].id, true_cost_eur=k["cost"].total_eur,
                  door_to_door_minutes=k["door"], comfort=k["comfort"],
                  directness=trip_directness(k["flight"])) for k in kept],
        weights=req.weights,
    )

    results = [
        ScoredFlight(
            flight=k["flight"], from_airport=k["reachable"], comfort=k["comfort"],
            cost=k["cost"], door_to_door_minutes=k["door"],
            score=scores[k["flight"].id][0],
            breakdown=ScoreBreakdown(**scores[k["flight"].id][1]),
            # Per card, here and only here: the note depends on THIS request's
            # bag toggle and party and on this card's cost, while the fare
            # underneath is cached across toggle changes.
            handoff=build_handoff(k["flight"], adults=req.adults,
                                  include_bag=req.filters.include_bag,
                                  bag_unknown=k["cost"].bag_unknown),
        )
        for k in kept
    ]
    results.sort(key=lambda r: r.score, reverse=True)

    response = SearchResponse(
        airports_in_radius=in_radius, airports_out_of_radius=out_of_radius,
        results=results, hidden_by_filters=hidden,
        failed_airports=fan.failed,
        rate_limited=fan.rate_limited, rate_limit_reset_seconds=fan.reset_seconds(),   # live, as of now
        busy_airports=fan.busy,
        drive_times_estimated=drive_times_estimated,
        skipped_destination=skipped_destination,
        provider="+".join(p.name for p in providers),
        adults=req.adults,
        demo=is_demo(),
    )
    handoff, handoff_missing = _handoff_counts(results)
    _log_search_summary(
        req, started, airports=len(by_iata), served=len(fan.fetched_at),
        limited=len(fan.rate_limited), busy=len(fan.busy), failed=len(fan.failed),
        results=len(results), hidden=hidden, cached=len(fan.cached),
        handoff=handoff, handoff_missing=handoff_missing,
        skipped_destination=int(skipped_destination is not None),
    )
    return response


DEMO_MARK = ('<html lang="en">', '<html lang="en" data-demo="true">')


class PageFiles(StaticFiles):
    """The frontend's files, exactly as StaticFiles serves them — with one
    difference in demo mode: index.html goes out with ``data-demo="true"``
    on its <html> element. That attribute is how the page learns, before it
    has made a single request, that every fare it is about to show is
    fictional (app.js shows the demo banner on it). Outside demo mode
    nothing here does anything."""

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        if (is_demo() and isinstance(response, FileResponse) and response.status_code == 200
                and Path(response.path).name == "index.html"):
            html = Path(response.path).read_text(encoding="utf-8")
            plain, marked = DEMO_MARK
            # no-cache: a browser must not keep the marked page for a server
            # that is no longer the demo (or the unmarked one for one that is)
            return HTMLResponse(html.replace(plain, marked, 1), headers={"Cache-Control": "no-cache"})
        return response


static_dir = Path(__file__).resolve().parent / "static"
if static_dir.exists():
    app.mount("/", PageFiles(directory=static_dir, html=True), name="static")
