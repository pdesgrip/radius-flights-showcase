"""429 resilience: one polite retry honoring the provider's reset hint, and
the fan-out burst throttle. House rule: degrade honestly — persistent rate
limiting must land in failed_airports, never crash and never silently vanish.

Born from a live incident (2026-08-26): a wide-radius search fanned 8-10
simultaneous Duffel calls, burned the per-minute allowance, and every
airport 429'd.
"""

import asyncio
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime

import httpx

from app.cached_lookups import cached_search_many
from app.flights.base import search_airport_safe

WHEN = date(2026, 9, 29)


def _rate_limit_error(reset_in_seconds: float | None) -> httpx.HTTPStatusError:
    """A 429 like Duffel's, with ratelimit-reset as an RFC 2616 date."""
    headers = {}
    if reset_in_seconds is not None:
        headers["ratelimit-reset"] = format_datetime(
            datetime.now(timezone.utc) + timedelta(seconds=reset_in_seconds)
        )
    request = httpx.Request("POST", "https://api.example.test/offers")
    response = httpx.Response(429, headers=headers, request=request)
    return httpx.HTTPStatusError("429", request=request, response=response)


class RateLimitedProvider:
    """429s for the first ``failures`` calls, then answers normally."""

    def __init__(self, name="flaky", failures=1, reset_in=0.0):
        self.name = name
        self.failures = failures
        self.reset_in = reset_in
        self.calls = 0

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.calls += 1
        if self.calls <= self.failures:
            raise _rate_limit_error(self.reset_in)
        return []


def test_single_429_retries_and_succeeds():
    p = RateLimitedProvider(failures=1)
    out = asyncio.run(search_airport_safe(p, "AMS", "FCO", WHEN))
    assert out == []          # answered on the retry: real result, not a failure
    assert p.calls == 2


def test_persistent_429_fails_honestly():
    p = RateLimitedProvider(failures=99)
    out = asyncio.run(search_airport_safe(p, "AMS", "FCO", WHEN))
    assert out is None        # -> failed_airports -> the red note in the UI
    assert p.calls == 2       # exactly one retry, never a hammering loop


def test_far_future_reset_gives_up_immediately():
    """A reset an hour away is not worth holding a user's search open for."""
    p = RateLimitedProvider(failures=99, reset_in=3600)
    out = asyncio.run(search_airport_safe(p, "AMS", "FCO", WHEN))
    assert out is None
    assert p.calls == 1       # no retry at all


def test_missing_reset_header_still_retries():
    p = RateLimitedProvider(failures=99, reset_in=None)   # bare 429, no headers
    out = asyncio.run(search_airport_safe(p, "AMS", "FCO", WHEN))
    assert out is None
    assert p.calls == 2       # default short wait, one retry, honest failure


def test_fanout_concurrency_capped():
    """The burst throttles: 10 airports must never mean 10 simultaneous
    search calls (the quota's burst cap), and the refresh calls — a
    different endpoint, on their own per-search gate so they can never
    starve a search — are capped on their own. The two are measured
    separately because they are separate by design."""
    from app.flights.quota import SearchQuota

    class GaugeProvider:
        name = "gauge"

        def __init__(self):
            self.search_inflight = self.search_peak = 0
            self.refresh_inflight = self.refresh_peak = 0
            self.fee_calls = 0
            # Plenty of tokens: what this measures is the burst cap, not the minute.
            self.search_quota = SearchQuota(limit=100, burst=3)

        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            self.search_inflight += 1
            self.search_peak = max(self.search_peak, self.search_inflight)
            await asyncio.sleep(0.01)   # hold the slot long enough to overlap
            self.search_inflight -= 1
            # Three carry-on fares per airport -> three refreshes each.
            from app.schemas import FlightOption, Leg
            return [FlightOption(id=f"{origin}{i}", origin=origin, destination=destination,
                airline_code="HV", airline_name="Transavia",
                legs=[Leg(origin=origin, destination=destination,
                          departure=datetime(2026,9,29,6+i,0), arrival=datetime(2026,9,29,8+i,0),
                          duration_minutes=120, stops=0)],
                price_eur=80.0 + i, bag_included=False, bag_fee_eur=None) for i in range(3)]

        async def refresh_offer(self, flight):
            self.fee_calls += 1
            self.refresh_inflight += 1
            self.refresh_peak = max(self.refresh_peak, self.refresh_inflight)
            await asyncio.sleep(0.01)
            self.refresh_inflight -= 1
            from app.flights.base import OfferRefresh
            return OfferRefresh(flight.price_eur, False, 25.0)

    g = GaugeProvider()
    origins = [f"A{i:02d}" for i in range(10)]
    from app import cache as cache_mod
    cache_mod._cache = None
    # Under a deadline: the regression this guards against (holding a gate
    # slot across search AND lookups) is a deadlock, and a hang is not a
    # red test.
    fan = asyncio.run(asyncio.wait_for(
        cached_search_many([g], origins, "FCO", WHEN), timeout=10))
    assert fan.failed == [] and fan.rate_limited == []
    assert g.fee_calls == 30                 # the refreshes really ran (10 airports x 3)
    assert g.search_peak <= 3                # never more than 3 searches in flight...
    assert g.refresh_peak <= 3               # ...nor more than 3 refreshes (the provider's own cap)
    assert all(f.bag_fee_eur == 25.0 for f in fan.flights)
