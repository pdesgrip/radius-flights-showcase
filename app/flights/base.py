"""Flight providers and multi-provider aggregation.

A provider answers one question: "what flights leave this airport for this
destination on this date?" The aggregation, enrichment, and scoring layers
never know which provider an answer came from.

Failure policy: one failing (provider, airport) pair must not sink the whole
search — but it must not be SILENT either. Failures are logged with the full
exception and reported back to the caller so the UI can say "these airports
couldn't be searched" instead of quietly showing fewer options. For a product
whose pitch is completeness, a silently missing airport is the worst bug.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Awaitable, Callable, Protocol, TypeVar, runtime_checkable

import httpx

from ..schemas import FlightOption
from .quota import ABANDONED, BUSY, Abandoned, Busy, QuotaBound, QuotaExceeded, reset_in_seconds

logger = logging.getLogger("radius.flights")

# A 429 whose reset lies further out than this isn't worth holding a user's
# search open for — give up into the honest failed_airports path instead.
# (Quota-bound providers don't use this: their 429s cool the shared window
# down and the retry goes through the quota, against the search deadline.)
RATE_LIMIT_MAX_WAIT = 10.0
_RATE_LIMIT_DEFAULT_WAIT = 2.0


def _rate_limit_wait(exc: httpx.HTTPStatusError) -> float | None:
    """Seconds to pause before ONE retry of a 429, or None to give up now.

    Duffel's guidance: retry after the time in ``ratelimit-reset`` (an
    RFC 2616 date). ``Retry-After`` (seconds) is the generic fallback;
    with neither header, wait briefly.
    """
    wait = reset_in_seconds(exc.response.headers)
    if wait is None:
        wait = _RATE_LIMIT_DEFAULT_WAIT
    return wait if wait <= RATE_LIMIT_MAX_WAIT else None


class FlightProvider(Protocol):
    name: str

    async def search_airport(
        self,
        origin: str,
        destination: str,
        departure_date: date,
        return_date: date | None = None,
        adults: int = 1,
    ) -> list[FlightOption] | None:
        """All options from one origin airport, priced for ``adults``
        travellers together: every option's ``price_eur`` and ``bag_fee_eur``
        are PARTY figures as the provider quotes them, and its ``passengers``
        says so. With ``return_date``, options are complete round trips (two
        legs, one price). None = this provider cannot answer this shape of
        question (see the Kiwi adapter), which the aggregator reports as a
        failed airport rather than a wrong price; a provider that cannot
        price a party raises instead of returning one-adult fares."""
        ...


@dataclass(frozen=True)
class OfferRefresh:
    """What the provider says NOW about a fare found in the search: the
    current price (a retrieved offer may be repriced since the search), whether
    a checked bag is included, and the fee for one when it isn't. ``None`` fee
    = no checked-bag price is available through the provider's data — the
    airline may still sell one at check-in, so it is unknown, never free.
    Applied to the flight as ONE snapshot: never the search-time ticket with
    a refreshed bag, or vice versa. ``expires_at`` (aware UTC) is the
    retrieved offer's expiry, when the provider states one."""
    price_eur: float
    bag_included: bool
    bag_fee_eur: float | None
    expires_at: datetime | None = None


class OfferGone(Exception):
    """Raised by ``refresh_offer`` when the fare can't be bought as searched:
    the provider says the offer no longer exists (404, expired), or the
    refreshed offer is unusable (malformed, non-EUR, wrong id or shape). The
    fare is DROPPED, never shown on stale numbers."""


class RefreshFailure(Enum):
    """How a refresh ended when it did not produce a snapshot."""
    UNVERIFIED = "unverified"   # transient failure: keep the fare, bag unknown, not checked
    GONE = "gone"               # definite: drop the fare


@runtime_checkable
class BagFeeSource(Protocol):
    """Optional provider capability: retrieve ONE option again after the
    search, when the search response itself can't carry the bag price
    (Duffel: purchasable extras only come back from the single-offer GET) —
    and, since that GET returns the whole offer, its current price too.
    Providers without it (mock, Kiwi) simply never get asked."""

    async def refresh_offer(self, flight: FlightOption) -> OfferRefresh:
        """The offer as it stands now. Raises ``OfferGone`` when the fare must
        be dropped; any other exception is a transient failure."""
        ...


T = TypeVar("T")


async def _once_with_429_retry(
    attempt: Callable[[], Awaitable[T]],
    what: str,
    failure_level: int = logging.ERROR,
    passthrough: tuple[type[BaseException], ...] = (),
) -> T | None:
    """Run ``attempt`` once; on a 429 with a near reset, wait and try ONCE
    more. Any failure -> None, logged in full at ``failure_level`` — except
    ``passthrough`` exceptions, which are the attempt's own verdicts (an
    offer that is definitely gone) and are re-raised untouched.

    The one polite retry (live incident 2026-08-26: a wide-radius fan-out
    burned Duffel's per-minute window and every airport bounced). Anything
    else, or a reset too far out, falls through to the honest failure path.
    ``what`` names the call for the log ("flight search: provider=... ")."""
    try:
        return await attempt()
    except passthrough:
        raise
    except httpx.HTTPStatusError as exc:
        wait = _rate_limit_wait(exc) if exc.response.status_code == 429 else None
        if wait is None:
            logger.log(failure_level, "%s failed", what, exc_info=True)
            return None
        logger.warning("rate limited (429): %s — retrying once in %.1fs", what, wait)
        await asyncio.sleep(wait)
        try:
            return await attempt()
        except passthrough:
            raise
        except Exception:
            logger.log(failure_level, "%s failed after 429 retry", what, exc_info=True)
            return None
    except Exception:
        logger.log(failure_level, "%s failed", what, exc_info=True)
        return None


async def search_airport_safe(
    provider: FlightProvider,
    origin: str,
    destination: str,
    departure_date: date,
    return_date: date | None = None,
    deadline_s: float | None = None,
    still_wanted: Callable[[], bool] | None = None,
    adults: int = 1,
) -> list[FlightOption] | None | QuotaExceeded | Abandoned | Busy:
    """Run one lookup. Returns the flights, None on failure, a
    ``QuotaExceeded`` when the provider's quota would not have let the
    request out before the deadline, ``BUSY`` when a token was available
    but no burst slot came free in time, or ``ABANDONED`` when
    ``still_wanted`` said nobody is waiting any more — in all of which no
    request was made.

    None (not []) so callers can tell "airport searched, no flights" apart
    from "search failed" — they are very different answers. The exception is
    logged in full so the terminal always shows WHY something failed (bad
    API key, network, invalid IATA code, provider outage...).

    A quota-bound provider (``search_quota``) goes through ONE dispatch:
    eligibility in the window queue first, a burst slot second, the token
    at the very moment the request leaves — the deadline, a cooldown
    announced meanwhile and a caller gone are all seen before the token is
    taken, and a refusal is raised before the body so the provider is never
    called on one. A 429 cools the shared window down for every search and
    is retried ONCE through another dispatch — which means not at all when
    the reset lies past the deadline. Other providers keep the plain
    one-429-retry courtesy.
    """
    what = (f"flight search: provider={provider.name} origin={origin} dest={destination} "
            f"date={departure_date} adults={adults}")
    call = lambda: provider.search_airport(origin, destination, departure_date, return_date, adults=adults)
    if not isinstance(provider, QuotaBound):
        return await _once_with_429_retry(call, what)
    quota = provider.search_quota
    deadline = None if deadline_s is None else quota.clock() + deadline_s
    for attempt in (1, 2):
        try:
            async with quota.dispatch(deadline, still_wanted):
                try:
                    return await call()
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code != 429:
                        logger.error("%s failed", what, exc_info=True)
                        return None
                    quota.cooldown(exc.response.headers)
                except Exception:
                    logger.error("%s failed", what, exc_info=True)
                    return None
        except QuotaExceeded as refused:
            return refused
        except Abandoned:
            return ABANDONED
        except Busy:
            return BUSY
        if attempt == 1:
            logger.warning("rate limited (429): %s — retrying once through the quota", what)
            continue
        logger.warning("%s: still rate limited after one retry — reported as quota-limited", what)
        return QuotaExceeded(reset_at=quota.next_token_at())
    return None   # unreachable; keeps the type checker honest


async def refresh_offer_safe(
    provider: BagFeeSource, flight: FlightOption
) -> OfferRefresh | RefreshFailure:
    """Retrieve one option again. Three outcomes, never an exception:

    * an ``OfferRefresh`` — the provider answered; apply it as one snapshot
      (its fee may be None: no checked-bag price available through the
      provider, which is unknown, never free);
    * ``RefreshFailure.UNVERIFIED`` — the lookup itself failed (network, 5xx,
      a 429 still failing after the one polite retry): keep the fare, bag
      unknown and NOT marked as checked — a transient outage is not "no
      bag" — with ONE warning line;
    * ``RefreshFailure.GONE`` — the provider said the offer is no longer
      available (404, expired) or handed back something unusable: drop the
      fare, with ONE warning naming it. Stale numbers are worse than a gap.

    A refresh never fails the airport."""
    what = f"offer refresh: provider={provider.name} origin={flight.origin} flight={flight.id}"
    if not flight.id:
        logger.warning("%s: no offer id, cannot refresh — bag stays unknown", what)
        return RefreshFailure.UNVERIFIED
    try:
        got = await _once_with_429_retry(
            lambda: provider.refresh_offer(flight), what,
            failure_level=logging.WARNING, passthrough=(OfferGone,),
        )
    except OfferGone as why:
        logger.warning("%s: dropping the fare — %s", what, why)
        return RefreshFailure.GONE
    return got if got is not None else RefreshFailure.UNVERIFIED


async def search_many(
    providers: list[FlightProvider],
    origins: list[str],
    destination: str,
    departure_date: date,
    return_date: date | None = None,
    include_bag: bool = True,
    adults: int = 1,
) -> tuple[list[FlightOption], list[str]]:
    """Fan one search across every provider AND airport, in parallel.

    Returns (flights, failed_origins): the merged de-duplicated flights, plus
    the airports where every provider failed — so the UI can be honest about
    gaps. An airport only counts as failed if NO provider answered for it.
    """
    pairs = [(p, o) for p in providers for o in origins]
    batches = await asyncio.gather(
        *(search_airport_safe(p, o, destination, departure_date, return_date, adults=adults)
          for p, o in pairs)
    )

    flights: list[FlightOption] = []
    answered: set[str] = set()
    attempted: set[str] = set()
    for (provider, origin), batch in zip(pairs, batches):
        attempted.add(origin)
        if batch is None or isinstance(batch, (QuotaExceeded, Abandoned, Busy)):
            continue   # this uncached path has no deadline, so quota refusals are plain failures
        answered.add(origin)
        flights.extend(batch)

    failed = sorted(attempted - answered)
    return dedupe(flights, include_bag=include_bag), failed


def identity(f: FlightOption) -> tuple:
    """The physical flight: origin + destination + airline + exact
    departure/arrival instants + stop count. Two fare families of one
    flight, or two providers quoting it, share an identity. The party is
    not part of it: every flight of one search is for the same party."""
    return (f.origin, f.destination, f.airline_code,
            tuple((l.departure.isoformat(), l.arrival.isoformat(), l.stops) for l in f.legs))


def _all_in_rank(f: FlightOption, include_bag: bool) -> tuple[int, float]:
    """Sort key for "which duplicate to keep": lower wins.

    Bag toggle off: ticket only. Bag wanted: a fare with a KNOWN all-in
    (ticket + fee, or the ticket when the bag is included) always beats one
    whose bag is unknown, whatever the tickets — a confirmed option is never
    hidden behind a maybe. Among knowns: cheapest all-in. Unknown wins only
    when the whole group is unknown, and then the cheapest ticket shows as
    an honest "+ bag ?". Whether anyone ASKED about the bag no longer
    matters here: the aggregator refreshes every sibling that could still
    win BEFORE this collapse (see cached_lookups), so an unknown that
    reaches dedupe is one that couldn't be resolved."""
    if not include_bag or f.bag_included:
        return (0, f.price_eur)
    if f.bag_fee_eur is not None:
        return (0, f.price_eur + f.bag_fee_eur)
    return (1, f.price_eur)


def dedupe(flights: list[FlightOption], include_bag: bool = True) -> list[FlightOption]:
    """Two providers (or two fare families of one flight) can return the same
    physical flight. Collapse duplicates, keeping the cheapest ALL-IN option
    — ticket plus the bag when one is wanted — never merely the cheapest
    ticket: a €100 + €60-bag fare must not hide a €130-included one.
    Within an identity group the drive and parking are the same, so ticket
    + bag IS the all-in difference."""
    best: dict[tuple, FlightOption] = {}
    for f in flights:
        key = identity(f)
        if key not in best or _all_in_rank(f, include_bag) < _all_in_rank(best[key], include_bag):
            best[key] = f
    return list(best.values())
