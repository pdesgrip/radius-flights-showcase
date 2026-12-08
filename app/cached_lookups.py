"""Cache-aware wrappers around the slow provider calls.

Providers stay cache-unaware — they just fetch. These helpers wrap them so the
API layer gets caching for free, and the cache keys live in one place.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Callable

from .cache import DRIVE_TIME_TTL, FLIGHT_TTL, get_cache
from .geo.base import GeoProvider
from .flights.base import (
    BagFeeSource, FlightProvider, RefreshFailure, identity, refresh_offer_safe,
    search_airport_safe,
)
from .flights.quota import Abandoned, Busy, QuotaBound, QuotaExceeded
from .schemas import Airport, FlightOption, ReachableAirport

logger = logging.getLogger("radius.flights")

# How long one search may wait for a provider's quota token before an
# airport is reported as quota-limited instead of attempted. Waiting is
# only ever for the window to reset, so the honest answer past this point
# is "try again in N s", not a slower page.
SEARCH_DEADLINE_S = 20.0

# One in-flight fetch per cache key. Concurrent identical misses — a slider
# drag fires several searches, each aborted by the next on the client but
# not on the server — await the same task instead of each spending a quota
# token on the same question. Entries clear when the task finishes. The
# waiter count per key lets a fetch whose callers have ALL gone drop out
# before it takes a token.
_inflight: dict[str, asyncio.Task] = {}
_waiters: dict[str, int] = {}


@dataclass(frozen=True)
class AirportSearch:
    """One airport's fares, when they were fetched from the provider, and
    whether THIS answer came from the cache. ``from_cache`` is explicit,
    never inferred from the fetch time: True only for a cache hit in
    ``cached_search_airport``; a caller that joins an in-flight lookup is
    coalesced, not cached, and shares the fetcher's fresh result (False)."""
    flights: list[FlightOption]
    fetched_at: datetime
    from_cache: bool = False


@dataclass
class SearchFanout:
    """What a multi-airport search produced: the deduplicated flights; the
    airports where NO provider answered (failed); the airports the
    provider's quota would not have let us ask about before the deadline
    (rate_limited: not attempted, so honestly "try again in N s", never a
    silent gap); the airports a token was available for but no burst slot
    came free in time (busy: the minute is not spent, retry any time); per
    rate-limited airport the instant its window resets TOGETHER WITH the
    refusing quota's own clock, so ``reset_seconds()`` is computed live
    when the response is built and never precomputed; and, per served
    airport, when its fares were fetched. Outcomes aggregate per airport
    across providers: failed only when no provider answered; a provider
    whose only offers had expired answered nothing; one provider's expired
    or empty answer never overrides another's valid or genuinely empty
    one. ``cached`` names the airports whose every SUCCESSFUL answer came
    from the cache (one fresh answer = not cached). A provider that
    attempted a call and failed is not excluded by this metric, so
    ``cached`` does not prove that no provider call was made for the
    airport — it counts airports the cache answered, for the summary line."""
    flights: list[FlightOption]
    failed: list[str]
    rate_limited: list[str]
    busy: list[str] = field(default_factory=list)
    # Every quota refusal: (airport, reset instant, that quota's own clock).
    resets: list[tuple[str, float, Callable[[], float]]] = field(default_factory=list)
    fetched_at: dict[str, datetime] = field(default_factory=dict)
    cached: list[str] = field(default_factory=list)

    def reset_seconds(self) -> int:
        """Seconds until the quota-limited airports can be asked again — as
        of NOW, each reset measured with its own quota's clock, the longest
        wait reported: the other airports' searches and refreshes between
        refusal and response are subtracted."""
        return max((max(0, math.ceil(at - clock())) for _, at, clock in self.resets), default=0)

# Offer refreshes (the bag-price lookups) are one GET per offer, so cap them
# per (provider, airport). Candidates are the fares that could still win
# their physical flight once priced (see _refresh_candidates); the cap is
# spent breadth-first — the cheapest candidate of every flight, then the
# runners-up — so it still buys the cheapest flights first. Everything past
# the cap stays honestly unknown ("+ bag ?"), and dedupe never lets such a
# fare hide a priced or included sibling.
BAG_FEE_LOOKUPS_PER_AIRPORT = 4


def _refresh_slot(provider: FlightProvider):
    """``async with _refresh_slot(provider)``: the provider's process-wide
    refresh cap when it has a quota, a no-op otherwise (test fakes)."""
    if isinstance(provider, QuotaBound):
        return provider.search_quota.refresh_in_flight()
    return contextlib.nullcontext()


def _round_coord(x: float) -> float:
    """~100m precision. Two searches from essentially the same spot share a
    cache entry instead of missing on a meaningless 6th-decimal difference."""
    return round(x, 3)


async def cached_drive_times(
    geo: GeoProvider, lat: float, lon: float, airports: list[Airport]
) -> list[ReachableAirport]:
    """Drive times for ALL airports from a location. Cached for a week, keyed
    on the rounded origin + the provider. The airport set is stable, so we key
    on location alone and fetch the whole matrix once."""
    cache = get_cache()
    # The candidate set is part of the key: the prefilter varies which airports
    # are asked about by radius, and a cached small-radius answer must never be
    # reused for a larger radius (it would silently drop airports).
    fingerprint = ",".join(sorted(a.iata for a in airports))
    key = f"drive:{geo.name}:{_round_coord(lat)}:{_round_coord(lon)}:{fingerprint}"
    hit = cache.get(key)
    if hit is not None:
        return [ReachableAirport(**r) for r in hit]

    result = await geo.drive_times(lat, lon, airports)
    # mode="json" -> plain dict/str/number values (datetimes become ISO strings),
    # so the same payload works unchanged in a RedisCache later. Pydantic
    # re-parses ISO strings transparently on the way back out.
    cache.set(key, [r.model_dump(mode="json") for r in result], DRIVE_TIME_TTL)
    return result


def _unexpired(flights: list[FlightOption], now: datetime, key: str, where: str = "the cache") -> list[FlightOption]:
    """Drop offers whose provider-stated expiry has passed — loudly, saying
    WHERE (the cache, a fresh search, the response) so "no flights found"
    and "offers became unavailable" stay distinguishable in the log.
    Offers without an expiry (mock, Kiwi) are never dropped on that account."""
    kept = [f for f in flights if f.expires_at is None or f.expires_at > now]
    dropped = len(flights) - len(kept)
    if dropped:
        logger.warning("dropped %d expired offer(s) from %s (%d left): %s", dropped, where, len(kept), key)
    return kept


async def cached_search_airport(
    provider: FlightProvider,
    origin: str,
    destination: str,
    departure_date: date,
    return_date: date | None = None,
    deadline_s: float | None = None,
    adults: int = 1,
) -> AirportSearch | None | QuotaExceeded | Abandoned:
    """One airport's flights for a route+date+party, bag prices included,
    with the time they were fetched. Keyed per provider+origin+destination+
    date+adults — the party is in the key because the fares themselves are
    party fares: one adult and two adults never share a cache entry or an
    in-flight fetch. Filters and the bag toggle are NOT in the key, so
    every filter change is a hit, and nudging the slider only costs
    provider calls for airports that newly enter range. (Entries written
    before the party existed had no ``:a{n}`` suffix and can no longer be
    read.) Cached AFTER the refreshes, so a hit skips those
    too. Expiry is applied on a hit, on a fresh result after enrichment and
    before caching, and once more when the fan-out assembles the response
    (a WARNING says how many and where); an entry whose offers have ALL
    expired is a miss, refetched token permitting, rather than an empty
    airport — and a fresh answer whose offers were ALL already expired on
    arrival is a FAILURE (None): not cached, not an answer, so another
    provider's valid or genuinely empty answer decides the airport and
    the next search asks again.

    The search draws on the provider's process-wide quota when it has one,
    under ``deadline_s``; refreshes run under the provider's refresh cap.

    Coalesced: concurrent identical misses share one in-flight task, awaited
    through ``asyncio.shield`` so one caller going away (an aborted browser
    request) never cancels the work the others wait on — and a fetch whose
    callers have ALL gone drops out before it takes a token.

    Failures (None), quota refusals (QuotaExceeded), busy slots (Busy) and
    abandoned fetches are NOT cached — a transient provider error must not
    be remembered as "no flights"."""
    cache = get_cache()
    ret = return_date.isoformat() if return_date else "oneway"
    key = f"flights:{provider.name}:{origin}:{destination}:{departure_date.isoformat()}:{ret}:a{adults}"
    hit = cache.get(key)
    if hit is not None:
        cached = [FlightOption(**f) for f in hit["flights"]]
        live = _unexpired(cached, datetime.now(timezone.utc), key)
        if live or not cached:
            return AirportSearch(live, datetime.fromisoformat(hit["fetched_at"]), from_cache=True)
        # every cached offer has expired: treat as a miss and ask again

    async def fetch():
        result = await search_airport_safe(
            provider, origin, destination, departure_date, return_date,
            deadline_s=deadline_s, still_wanted=lambda: _waiters.get(key, 0) > 0,
            adults=adults,
        )
        if result is None or isinstance(result, (QuotaExceeded, Busy)):
            return result
        if isinstance(result, Abandoned):
            return None                                  # nobody is listening
        result = await _price_bags(provider, origin, result)
        fetched_at = datetime.now(timezone.utc)
        live = _unexpired(result, fetched_at, key, "a fresh search")
        if result and not live:
            logger.warning("fresh search returned only expired offers — a failure, not cached: %s", key)
            return None
        cache.set(key, {"fetched_at": fetched_at.isoformat(),
                        "flights": [f.model_dump(mode="json") for f in live]}, FLIGHT_TTL)
        return AirportSearch(live, fetched_at)

    task = _inflight.get(key)
    if task is None:
        task = asyncio.create_task(fetch())
        _inflight[key] = task
        task.add_done_callback(lambda t: _inflight.pop(key, None) if _inflight.get(key) is t else None)
    _waiters[key] = _waiters.get(key, 0) + 1
    try:
        return await asyncio.shield(task)
    finally:
        left = _waiters.get(key, 1) - 1
        if left > 0:
            _waiters[key] = left
        else:
            _waiters.pop(key, None)


def _refresh_candidates(flights: list[FlightOption]) -> tuple[list[FlightOption], int]:
    """The fares worth a refresh call, in the order the cap should spend on
    them, plus the number of physical flights they belong to.

    A fare needs asking only if it could still WIN its physical flight's
    dedupe once priced: bag-less, unpriced, never asked, AND its ticket
    below the flight's best KNOWN all-in (a priced sibling's ticket + fee,
    or an included sibling's ticket). A €110 'Light' next to a €130
    'Standard' with the bag included could still win, so it is asked; a
    €140 one could not, so it isn't. A flight with no known fare has no
    bound — every unpriced family is a candidate. This is what stops a
    never-asked fare from ever hiding a fully priced sibling (review #4).

    Breadth first: the cheapest candidate of every flight, then each
    flight's runner-up, and so on, each round cheapest first — so a capped
    budget still buys the cheapest flights' cheapest families before it
    spends on siblings."""
    groups: dict[tuple, list[FlightOption]] = {}
    for f in flights:
        groups.setdefault(identity(f), []).append(f)
    rounds: list[list[FlightOption]] = []
    n_flights = 0
    for members in groups.values():
        known = [f.price_eur + (0.0 if f.bag_included else f.bag_fee_eur)
                 for f in members if f.bag_included or f.bag_fee_eur is not None]
        bound = min(known, default=math.inf)
        unpriced = sorted(
            (f for f in members
             if not f.bag_included and f.bag_fee_eur is None and not f.bag_fee_checked
             and f.price_eur < bound),
            key=lambda f: f.price_eur,
        )
        if unpriced:
            n_flights += 1
        for k, f in enumerate(unpriced):
            if len(rounds) <= k:
                rounds.append([])
            rounds[k].append(f)
    ordered = [f for rnd in rounds for f in sorted(rnd, key=lambda f: f.price_eur)]
    return ordered, n_flights


async def _price_bags(
    provider: FlightProvider, origin: str, flights: list[FlightOption]
) -> list[FlightOption]:
    """Refresh the fares that could still win their flight, in place, and
    return the fares that survive.

    Only providers that can (BagFeeSource). The N first candidates (see
    _refresh_candidates) get one refresh each, under the provider's
    process-wide refresh cap. A refresh that answers is applied as ONE
    snapshot — current price, bag allowance, bag fee, expiry — and the fare
    is marked ``bag_fee_checked``. A transient failure leaves the fare
    untouched and unchecked (a lost lookup is not "no bag"). A fare the
    provider says is gone (404, expired) or hands back unusable is dropped
    from the results — stale numbers are worse than a gap. The cap is
    logged, not silent."""
    import asyncio

    if not isinstance(provider, BagFeeSource):
        return flights
    candidates, n_flights = _refresh_candidates(flights)
    todo = candidates[:BAG_FEE_LOOKUPS_PER_AIRPORT]
    if len(candidates) > len(todo):
        logger.info(
            "offer refreshes capped: provider=%s origin=%s priced %d of %d candidate fares across %d flights",
            provider.name, origin, len(todo), len(candidates), n_flights,
        )
    gone: set[int] = set()

    async def one(f: FlightOption) -> None:
        async with _refresh_slot(provider):
            got = await refresh_offer_safe(provider, f)
        if got is RefreshFailure.GONE:
            gone.add(id(f))
            return
        if got is RefreshFailure.UNVERIFIED:
            return
        f.price_eur = got.price_eur
        f.bag_included = got.bag_included
        f.bag_fee_eur = 0.0 if got.bag_included else got.bag_fee_eur
        f.expires_at = got.expires_at
        f.bag_fee_checked = True

    await asyncio.gather(*(one(f) for f in todo))
    return [f for f in flights if id(f) not in gone]


async def cached_search_many(
    providers: list[FlightProvider],
    origins: list[str],
    destination: str,
    departure_date: date,
    return_date: date | None = None,
    include_bag: bool = True,
    deadline_s: float | None = SEARCH_DEADLINE_S,
    adults: int = 1,
) -> SearchFanout:
    """Multi-provider fan-out, but every (provider, airport) lookup goes
    through the per-airport cache (see SearchFanout for what comes back).
    ``origins`` arrive sorted by drive time and tokens go out in arrival
    order, so when tokens are scarce the nearest airports are the ones
    served. The search calls are paced by each provider's quota (one per
    process, shared by every search: tokens per minute and a burst cap);
    the refresh calls by the provider's own process-wide refresh cap.
    Importing here (not at module load) keeps the dependency direction
    clean."""
    import asyncio

    from .flights.base import dedupe

    pairs = [(p, o) for p in providers for o in origins]

    async def one(p: FlightProvider, o: str):
        return await cached_search_airport(
            p, o, destination, departure_date, return_date, deadline_s=deadline_s, adults=adults
        )

    batches = await asyncio.gather(*(one(p, o) for p, o in pairs))
    now = datetime.now(timezone.utc)
    flights: list[FlightOption] = []
    answered: set[str] = set()
    attempted: set[str] = set()
    limited: list[tuple[str, float, Callable[[], float]]] = []
    busy_seen: set[str] = set()
    fetched_at: dict[str, datetime] = {}
    from_cache: dict[str, list[bool]] = {}   # per answered airport, one flag per answering provider
    for (provider, origin), batch in zip(pairs, batches):
        attempted.add(origin)
        if batch is None:
            continue
        if isinstance(batch, QuotaExceeded):
            # Every refusal keeps its reset instant WITH its own quota's
            # clock: the seconds are computed when the response is built.
            clock = provider.search_quota.clock if isinstance(provider, QuotaBound) else time.monotonic
            limited.append((origin, batch.reset_at, clock))
            continue
        if isinstance(batch, Busy):
            busy_seen.add(origin)
            continue
        # Once more at assembly: an offer that expired while the other
        # airports were being searched is dropped, per provider, so one
        # provider's expired offers never touch another's. A provider whose
        # LAST offer just expired answered nothing.
        live = _unexpired(batch.flights, now, f"{provider.name}:{origin}", "the response")
        if batch.flights and not live:
            continue
        answered.add(origin)   # a genuinely empty answer is an answer
        flights.extend(live)
        # Several providers for one airport: the oldest fetch is the honest age.
        fetched_at[origin] = min(fetched_at.get(origin, batch.fetched_at), batch.fetched_at)
        from_cache.setdefault(origin, []).append(batch.from_cache)
    limited_origins = {o for o, _, _ in limited}
    rate_limited = sorted(o for o in limited_origins if o not in answered)
    busy = sorted(o for o in busy_seen if o not in answered and o not in limited_origins)
    failed = sorted(attempted - answered - set(rate_limited) - set(busy))
    cached = sorted(o for o, flags in from_cache.items() if all(flags))
    fan = SearchFanout(dedupe(flights, include_bag=include_bag), failed, rate_limited, busy,
                       [r for r in limited if r[0] in rate_limited], fetched_at, cached=cached)
    if rate_limited:
        logger.warning("search quota reached for %d airports (%s), reset in %ds",
                       len(rate_limited), ", ".join(rate_limited), fan.reset_seconds())
    if busy:
        logger.warning("search capacity busy for %d airports (%s): no slot before the deadline",
                       len(busy), ", ".join(busy))
    return fan
