"""The search quota (batch C): tokens per minute shared by every search,
a 429 that closes the window for everyone, a deadline that turns a hopeless
wait into an honest "try again in N s", nearest-first service, coalesced
identical searches, and headers that correct our picture of the window —
always downward. A fake clock drives time: no real sleeps.
"""
import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from app.cached_lookups import cached_search_airport, cached_search_many
from app.flights.base import OfferRefresh, RefreshFailure, refresh_offer_safe, search_airport_safe
from app.flights.quota import ABANDONED, BUSY, Abandoned, Busy, QuotaExceeded, SearchQuota, reset_in_seconds
from app.schemas import FlightOption, Leg

WHEN = date(2026, 10, 20)


class FakeClock:
    """Monotonic time under test control; ``sleep`` advances it and yields
    once so other tasks interleave like they would under a real loop."""
    def __init__(self, t=1000.0):
        self.t = t
    def now(self):
        return self.t
    async def sleep(self, s):
        self.t += s
        await asyncio.sleep(0)


class ManualClock(FakeClock):
    """A fake clock that only the TEST advances: a sleeper stays asleep
    until ``t`` is moved past its wake time — so a waiter can be held in
    the queue while the test cancels it or changes the window."""
    async def sleep(self, s):
        target = self.t + s
        while self.t < target:
            await asyncio.sleep(0.001)


def quota(limit=10, burst=3, clock=None, **kw):
    clock = clock or FakeClock()
    q = SearchQuota(limit=limit, burst=burst, clock=clock.now, sleep=clock.sleep, name="fake", **kw)
    return q, clock


async def take(q, deadline=None, still_wanted=None):
    """One dispatch with an empty body: None = a token was taken, else the
    refusal dispatch RAISED (QuotaExceeded / ABANDONED / BUSY), returned the
    way search_airport_safe returns it. The slot is released on exit."""
    try:
        async with q.dispatch(deadline, still_wanted):
            return None
    except QuotaExceeded as refused:
        return refused
    except Abandoned:
        return ABANDONED
    except Busy:
        return BUSY


def _flight(origin):
    return FlightOption(id=f"{origin}-1", origin=origin, destination="ARN",
        airline_code="KL", airline_name="KLM",
        legs=[Leg(origin=origin, destination="ARN",
                  departure=datetime(2026,10,20,7,0), arrival=datetime(2026,10,20,9,0),
                  duration_minutes=120, stops=0)],
        price_eur=120.0, bag_included=True, bag_fee_eur=0.0)


def _429(reset_in):
    req = httpx.Request("POST", "https://api.example.test/air/offer_requests")
    resp = httpx.Response(429, headers={"retry-after": str(reset_in)}, request=req)
    return httpx.HTTPStatusError("429", request=req, response=resp)


class QuotaProvider:
    """A quota-bound provider that 429s once for the origins in ``once_429``."""
    name = "quota-fake"

    def __init__(self, q, once_429=(), reset_in=30, delay=0.0):
        self.search_quota = q
        self.calls: list[str] = []
        self.once_429 = set(once_429)
        self.reset_in = reset_in
        self.delay = delay

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.calls.append(origin)
        if self.delay:
            await asyncio.sleep(self.delay)
        if origin in self.once_429:
            self.once_429.discard(origin)
            raise _429(self.reset_in)
        return [_flight(origin)]


def _fresh_cache():
    from app import cache as cache_mod
    cache_mod._cache = None


# ---------- the bucket ----------

def test_tokens_refill_on_schedule():
    """Two tokens per window: two go out at once, the third waits for the
    reset — exactly 60 s after the FIRST request opened the window — and
    arrives on schedule, not before."""
    q, clock = quota(limit=2)
    async def run():
        assert await take(q, ) is None
        assert await take(q, ) is None
        assert q.remaining == 0
        assert q.seconds_until_token() == 60.0
        clock.t += 59.0
        assert q.seconds_until_token() == 1.0
        clock.t += 1.0
        assert q.remaining == 2                    # refilled on schedule
        assert await take(q, ) is None
        assert q.remaining == 1
    asyncio.run(run())


def test_dispatch_waits_for_the_reset_when_the_deadline_allows():
    q, clock = quota(limit=1)
    async def run():
        assert await take(q, ) is None
        t0 = clock.t
        assert await take(q, deadline=clock.t + 100) is None   # waits (fake sleep) for the reset
        assert clock.t == t0 + 60.0
    asyncio.run(run())


def test_dispatch_past_the_deadline_refuses_without_waiting_or_reserving():
    """The token would arrive in 60 s; the deadline is 20 s away: the caller
    learns "60 s" immediately, nothing was waited for, and no slot was
    reserved — a later caller with time to spare still gets the next token."""
    q, clock = quota(limit=1)
    async def run():
        assert await take(q, ) is None
        t0 = clock.t
        assert await take(q, deadline=clock.t + 20) == QuotaExceeded(reset_at=t0 + 60.0)
        assert clock.t == t0                                     # no waiting
        assert await take(q, deadline=clock.t + 100) is None   # the slot was not burnt
        assert clock.t == t0 + 60.0
    asyncio.run(run())


def test_429_cooldown_closes_the_window_for_everyone():
    """Search A gets a 429 whose reset is 30 s out — past the 20 s deadline,
    so A is NOT retried and comes back quota-limited. Search B, a different
    airport on the same quota, is refused up front without a provider call:
    it does not burn its own retry on a window already known to be closed.
    After the reset, B goes through."""
    q, clock = quota(limit=10)
    p = QuotaProvider(q, once_429={"AMS"}, reset_in=30)
    async def run():
        a = await search_airport_safe(p, "AMS", "ARN", WHEN, deadline_s=20)
        assert a == QuotaExceeded(reset_at=clock.t + 30.0)
        assert p.calls == ["AMS"]                                # one attempt, no blind retry
        b = await search_airport_safe(p, "RTM", "ARN", WHEN, deadline_s=20)
        assert b == QuotaExceeded(reset_at=clock.t + 30.0)
        assert p.calls == ["AMS"]                                # B never called the provider
        clock.t += 30.0
        c = await search_airport_safe(p, "RTM", "ARN", WHEN, deadline_s=20)
        assert isinstance(c, list) and c[0].origin == "RTM"
        assert p.calls == ["AMS", "RTM"]
    asyncio.run(run())


def test_429_with_a_near_reset_is_retried_once_through_the_quota():
    """Reset in 5 s, deadline 20 s: the retry waits for the window (through
    the quota, so it respects everyone's cooldown) and then succeeds."""
    q, clock = quota(limit=10)
    p = QuotaProvider(q, once_429={"AMS"}, reset_in=5)
    async def run():
        t0 = clock.t
        got = await search_airport_safe(p, "AMS", "ARN", WHEN, deadline_s=20)
        assert isinstance(got, list) and got[0].origin == "AMS"
        assert p.calls == ["AMS", "AMS"]
        assert clock.t >= t0 + 5.0
    asyncio.run(run())


def test_headers_resize_align_and_correct_the_window_downward_only(caplog):
    q, clock = quota(limit=10)
    async def run():
        with caplog.at_level("WARNING", logger="radius.flights"):
            q.observe({"ratelimit-limit": "20"})
        assert q.limit == 20 and q.remaining == 10               # resized; ours never grows past what we had
        assert "window resized from headers to 20/60s" in caplog.text
        reset = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30))
        # A lower remaining is adopted (the response's reset lies ahead: this window)...
        q.observe({"ratelimit-remaining": "3", "ratelimit-reset": reset})
        assert q.remaining == 3
        # ...a higher one is not: the server is the authority only downward.
        q.observe({"ratelimit-remaining": "19", "ratelimit-reset": reset})
        assert q.remaining == 3
        # The reset aligned our window to the server's.
        for _ in range(3):
            assert await take(q, ) is None
        assert 29.0 <= q.seconds_until_token() <= 30.0
        # A reset already in the past by our clock is skew, not a free refill.
        q.observe({"ratelimit-reset": format_datetime(datetime.now(timezone.utc) - timedelta(seconds=5))})
        assert 29.0 <= q.seconds_until_token() <= 30.0
    asyncio.run(run())


def test_reset_header_parsing():
    soon = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10))
    assert 9.0 <= reset_in_seconds({"ratelimit-reset": soon}) <= 10.0
    assert reset_in_seconds({"retry-after": "7"}) == 7.0
    assert reset_in_seconds({"ratelimit-reset": "garbage", "retry-after": "nope"}) is None
    assert reset_in_seconds({}) is None


# ---------- through the fan-out ----------

def test_search_over_the_deadline_reports_rate_limited_nearest_first(caplog):
    """Two tokens, four airports sorted by drive time: the two nearest are
    searched, the two others are reported quota-limited with the seconds
    until the window resets — and the provider is never asked about them."""
    _fresh_cache()
    q, clock = quota(limit=2)
    p = QuotaProvider(q)
    with caplog.at_level("WARNING", logger="radius.flights"):
        fan = asyncio.run(
            cached_search_many([p], ["FMO", "GRQ", "NRN", "DTM"], "ARN", WHEN, deadline_s=20))
    assert p.calls == ["FMO", "GRQ"]
    assert sorted(f.origin for f in fan.flights) == ["FMO", "GRQ"]
    assert (fan.failed, fan.rate_limited, fan.reset_seconds()) == ([], ["DTM", "NRN"], 60)
    assert set(fan.fetched_at) == {"FMO", "GRQ"}                 # served airports only carry a fetch time
    assert "search quota reached for 2 airports (DTM, NRN), reset in 60s" in caplog.text


def test_two_concurrent_identical_searches_make_one_provider_call():
    """Coalescing: a slider drag fires several searches; two identical cache
    misses in flight at once share one task and one quota token."""
    _fresh_cache()
    q, clock = quota(limit=10)
    p = QuotaProvider(q, delay=0.01)
    async def run():
        a, b = await asyncio.gather(
            cached_search_airport(p, "AMS", "ARN", WHEN, deadline_s=20),
            cached_search_airport(p, "AMS", "ARN", WHEN, deadline_s=20),
        )
        return a, b
    a, b = asyncio.run(run())
    assert p.calls == ["AMS"]
    assert [f.id for f in a.flights] == [f.id for f in b.flights] == ["AMS-1"]
    assert q.remaining == 9                                      # one token, not two


def test_coalesced_search_survives_the_first_caller_going_away():
    """The browser aborts the first request mid-drag; the second, identical
    one must still get its answer — the shared task is shielded."""
    _fresh_cache()
    q, clock = quota(limit=10)
    p = QuotaProvider(q, delay=0.02)
    async def run():
        first = asyncio.create_task(cached_search_airport(p, "AMS", "ARN", WHEN, deadline_s=20))
        await asyncio.sleep(0)                                   # let it register the in-flight task
        second = asyncio.create_task(cached_search_airport(p, "AMS", "ARN", WHEN, deadline_s=20))
        await asyncio.sleep(0.005)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        return await second
    got = asyncio.run(run())
    assert [f.id for f in got.flights] == ["AMS-1"] and p.calls == ["AMS"]


def test_quota_refusals_are_never_cached():
    _fresh_cache()
    q, clock = quota(limit=1)
    p = QuotaProvider(q)
    async def run():
        assert (await cached_search_airport(p, "AMS", "ARN", WHEN, deadline_s=20)).flights[0].origin == "AMS"
        assert await cached_search_airport(p, "RTM", "ARN", WHEN, deadline_s=20) == QuotaExceeded(reset_at=clock.t + 60.0)
        clock.t += 60.0
        assert (await cached_search_airport(p, "RTM", "ARN", WHEN, deadline_s=20)).flights[0].origin == "RTM"
    asyncio.run(run())
    assert p.calls == ["AMS", "RTM"]


def test_providers_without_a_quota_are_untouched():
    """The mock provider (and Kiwi) declare no quota: the plain path, no
    tokens, no deadline — the suites stay fast."""
    class Plain:
        name = "plain"
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            return [_flight(origin)]
    got = asyncio.run(search_airport_safe(Plain(), "AMS", "ARN", WHEN, deadline_s=0))
    assert isinstance(got, list) and got[0].origin == "AMS"


# ---------- batch C2 ----------

def test_remaining_is_adopted_only_from_a_response_of_the_current_window():
    """A slow answer from the PREVIOUS window arrives after we rolled into a
    new one, saying remaining 0 with a reset that is already past: it says
    nothing about this window, so our fresh count stands. A response whose
    reset lies ahead is adopted as before; one with no reset at all is not."""
    q, clock = quota(limit=10)
    async def run():
        for _ in range(10):
            assert await take(q, ) is None
        assert q.remaining == 0
        clock.t += 60.0                                          # rolled: a fresh window
        assert q.remaining == 10
        past = format_datetime(datetime.now(timezone.utc) - timedelta(seconds=5))
        q.observe({"ratelimit-limit": "10", "ratelimit-remaining": "0", "ratelimit-reset": past})
        assert q.remaining == 10                                 # old-window response ignored
        q.observe({"ratelimit-remaining": "0"})                  # no reset: can't place it, ignored
        assert q.remaining == 10
        ahead = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30))
        q.observe({"ratelimit-remaining": "4", "ratelimit-reset": ahead})
        assert q.remaining == 4                                  # this window: adopted
    asyncio.run(run())


class RefreshGauge:
    """A quota-bound provider whose refreshes report how many ran at once."""
    name = "refresh-gauge"

    def __init__(self, q, fail_refresh=False):
        self.search_quota = q
        self.inflight = self.peak = 0
        self.fail_refresh = fail_refresh

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        return [FlightOption(id=f"{origin}{i}", origin=origin, destination=destination,
            airline_code="HV", airline_name="Transavia",
            legs=[Leg(origin=origin, destination=destination,
                      departure=datetime(2026,10,20,6+i,0), arrival=datetime(2026,10,20,8+i,0),
                      duration_minutes=120, stops=0)],
            price_eur=80.0 + i, bag_included=False, bag_fee_eur=None) for i in range(3)]

    async def refresh_offer(self, flight):
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            await asyncio.sleep(0.005)
            if self.fail_refresh:
                raise _429(0)              # near reset: the GET's own one-retry courtesy fires
            return OfferRefresh(flight.price_eur, False, 25.0)
        finally:
            self.inflight -= 1


def test_refreshes_from_concurrent_searches_share_one_cap_of_three():
    """Three fan-outs of ten airports, three refreshes each — ninety GETs —
    never more than three in flight across all of them: the cap is the
    provider's, not the search's."""
    _fresh_cache()
    q, clock = quota(limit=100, burst=3)
    p = RefreshGauge(q)
    async def run():
        return await asyncio.gather(*(
            cached_search_many([p], [f"{k}{i:02d}" for i in range(10)], "ARN", WHEN, deadline_s=20)
            for k in "ABC"))
    fans = asyncio.run(run())
    assert all(fan.failed == [] and fan.rate_limited == [] for fan in fans)
    assert sum(len(fan.flights) for fan in fans) == 90
    assert p.peak <= 3


def test_refresh_429_stays_unverified_and_never_touches_the_search_window(caplog):
    """A 429 on the single-offer GET is that endpoint's business: the fare
    keeps its search-time numbers, unverified, and the search window's
    count is exactly what the search left it."""
    q, clock = quota(limit=10)
    p = RefreshGauge(q, fail_refresh=True)
    async def run():
        got = await search_airport_safe(p, "AMS", "ARN", WHEN, deadline_s=20)
        assert q.remaining == 9
        with caplog.at_level("WARNING", logger="radius.flights"):
            assert await refresh_offer_safe(p, got[0]) is RefreshFailure.UNVERIFIED
        assert q.remaining == 9                                  # untouched
        assert q.seconds_until_token() == 0.0                    # no cooldown either
        assert "after 429 retry" in caplog.text                  # the GET's own courtesy ran...
        assert "window closed" not in caplog.text                # ...and never cooled the search window
    asyncio.run(run())


def test_abandoned_fetch_never_takes_a_token():
    """The only caller for an airport whose token is 60 s away gives up (an
    aborted slider drag). The queued fetch sees that nobody is waiting and
    drops out — before the slot, or at its next wake, whichever comes
    first: no request, no token spent, nothing cached — and the next
    window's token is still there for the next real search."""
    _fresh_cache()
    from app.cached_lookups import _inflight
    q, clock = quota(limit=1)
    p = QuotaProvider(q)
    async def run():
        assert (await cached_search_airport(p, "AMS", "ARN", WHEN, deadline_s=100)).flights   # the one token
        waiter = asyncio.create_task(cached_search_airport(p, "RTM", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0)                                   # it registers and its fetch is queued
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        await asyncio.sleep(0.01)                                # the fetch notices nobody is waiting and drops out
        assert p.calls == ["AMS"] and not _inflight
        clock.t += 60.0
        assert q.remaining == 1                                  # the new window's token was not taken
        got = await cached_search_airport(p, "RTM", "ARN", WHEN, deadline_s=100)
        assert got.flights[0].origin == "RTM" and p.calls == ["AMS", "RTM"]
    asyncio.run(run())


def test_dispatch_reports_abandoned_before_reserving():
    q, clock = quota(limit=1)
    async def run():
        assert await take(q, ) is None
        assert await take(q, deadline=None, still_wanted=lambda: False) is ABANDONED
        clock.t += 60.0
        assert q.remaining == 1                                  # nothing was reserved
    asyncio.run(run())


# ---------- batch C3: one dispatch primitive, live reset, no extra allowance ----------

class HoldingProvider:
    """A quota-bound provider whose searches block until released, so slots
    stay occupied for as long as a test needs; optionally one of them 429s."""
    name = "holding"

    def __init__(self, q, reset_in=30):
        self.search_quota = q
        self.release = asyncio.Event()
        self.started: list[str] = []
        self.calls: list[str] = []
        self.fail_429 = set()
        self.reset_in = reset_in

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.started.append(origin)
        await self.release.wait()
        self.calls.append(origin)
        if origin in self.fail_429:
            self.fail_429.discard(origin)
            raise _429(self.reset_in)
        return [_flight(origin)]


def test_cooldown_announced_while_queued_on_slots_dispatches_none_before_reset():
    """Three requests hold the burst slots; three more are queued on them.
    One in-flight answer is a 429 with a 30 s reset. The queued three get
    their slots as the first three finish — and take no token: the window
    is closed, the reset lies past their 20 s deadline, so they are refused
    without a request. Nothing dispatches before the reset."""
    q, clock = quota(limit=10, burst=3)
    p = HoldingProvider(q)
    p.fail_429 = {"A1"}
    async def run():
        tasks = [asyncio.create_task(search_airport_safe(p, o, "ARN", WHEN, deadline_s=20))
                 for o in ["A1", "A2", "A3", "B1", "B2", "B3"]]
        await asyncio.sleep(0.01)
        assert p.started == ["A1", "A2", "A3"]                   # three in flight, three queued on slots
        p.release.set()
        results = await asyncio.gather(*tasks)
        assert p.calls == ["A1", "A2", "A3"]                     # the queued three never called the provider
        assert isinstance(results[1], list) and isinstance(results[2], list)
        assert results[0] == QuotaExceeded(reset_at=clock.t + 30.0)       # the 429'd one: retry refused, reset past the deadline
        assert all(r == QuotaExceeded(reset_at=clock.t + 30.0) for r in results[3:])
    asyncio.run(run())


def test_deadline_passing_while_queued_on_a_slot_is_reported_not_sent():
    """B1 had a token available and was waiting for a SLOT when its deadline
    passed: never sent, reported as BUSY (slot starvation — the minute is
    not spent), and no token taken."""
    q, clock = quota(limit=10, burst=3)
    p = HoldingProvider(q)
    async def run():
        tasks = [asyncio.create_task(search_airport_safe(p, o, "ARN", WHEN, deadline_s=20))
                 for o in ["A1", "A2", "A3", "B1"]]
        await asyncio.sleep(0.01)
        assert p.started == ["A1", "A2", "A3"]
        clock.t += 25.0                                          # B1's deadline passes while it waits for a slot
        p.release.set()
        results = await asyncio.gather(*tasks)
        assert p.calls == ["A1", "A2", "A3"]                     # B1 was never sent...
        assert results[3] is BUSY                                # ...and is reported as busy, not quota
        assert q.remaining == 7                                  # ...and took no token
    asyncio.run(run())


def test_cancellation_releases_the_slot_and_the_queue_entry():
    """Cancel one request waiting on a slot and one waiting in the token
    queue: neither blocks what comes after — the next search gets a slot
    and a token in its turn."""
    q, clock = quota(limit=1, burst=1, clock=ManualClock())
    p = HoldingProvider(q)
    async def run():
        first = asyncio.create_task(search_airport_safe(p, "A1", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        assert p.started == ["A1"]                               # holds the slot and the only token
        on_slot = asyncio.create_task(search_airport_safe(p, "A2", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        on_slot.cancel()
        with pytest.raises(asyncio.CancelledError):
            await on_slot
        p.release.set()
        assert isinstance(await first, list)                     # slot free again
        in_queue = asyncio.create_task(search_airport_safe(p, "A3", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)                                # A3 holds the slot, queued for the next window
        in_queue.cancel()
        with pytest.raises(asyncio.CancelledError):
            await in_queue
        assert q._queue == [] and q._burst._value == 1           # both resources back
        clock.t += 60.0
        got = await search_airport_safe(p, "A4", "ARN", WHEN, deadline_s=100)
        assert isinstance(got, list) and p.calls == ["A1", "A4"]
    asyncio.run(run())


def test_cancellation_and_rollover_never_create_extra_allowance():
    """Over any window the provider sees at most ``limit`` requests, whatever
    is queued, cancelled or rolled over: a dropped waiter gives nothing
    back because nothing was handed to it, and takes nothing with it."""
    q, clock = quota(limit=2, burst=5, clock=ManualClock())
    p = QuotaProvider(q)
    seen: list[float] = []
    real = p.search_airport
    async def stamped(*a, **kw):
        seen.append(clock.t)
        return await real(*a, **kw)
    p.search_airport = stamped
    async def run():
        tasks = [asyncio.create_task(search_airport_safe(p, f"A{i}", "ARN", WHEN, deadline_s=500))
                 for i in range(7)]
        await asyncio.sleep(0.01)
        assert len(seen) == 2                                    # window 0: two served, five queued
        for t in tasks[2:5]:
            t.cancel()                                           # three queued waiters give up
        await asyncio.gather(*tasks[2:5], return_exceptions=True)
        clock.t += 60.0                                          # window 1
        await asyncio.gather(*tasks[:2], tasks[5], tasks[6])
        assert len(seen) == 4                                    # exactly two more: the cancels bought nothing
        clock.t += 60.0                                          # window 2
        later = [asyncio.create_task(search_airport_safe(p, f"A{i}", "ARN", WHEN, deadline_s=500))
                 for i in range(7, 10)]
        await asyncio.sleep(0.01)
        assert len(seen) == 6                                    # two served, one queued
        clock.t += 60.0                                          # window 3
        await asyncio.gather(*later)
    asyncio.run(run())
    windows = {}
    for t in seen:
        w = int((t - 1000.0) // 60)
        windows[w] = windows.get(w, 0) + 1
    assert windows == {0: 2, 1: 2, 2: 2, 3: 1}


def test_reset_seconds_is_live_when_the_response_is_built():
    """Refused at 60 s; 25 s of other airports' work before the response is
    assembled: the response says 35, not 60."""
    _fresh_cache()
    q, clock = quota(limit=1)
    p = QuotaProvider(q)
    fan = asyncio.run(cached_search_many([p], ["FMO", "GRQ"], "ARN", WHEN, deadline_s=20))
    assert fan.rate_limited == ["GRQ"] and [(o, at) for o, at, _ in fan.resets] == [("GRQ", 1060.0)]
    assert fan.reset_seconds() == 60
    clock.t += 25.0
    assert fan.reset_seconds() == 35
    clock.t += 40.0
    assert fan.reset_seconds() == 0


# ---------- batch C4: eligibility first, slot second, token at sending; busy; raised refusals ----------

def test_abandonment_is_rechecked_after_the_slot_wait_before_the_token():
    """C4 item 1. A caller with a token available waits for a burst slot;
    while it waits, every caller behind it goes away. When the slot frees it
    must NOT take the token (the old fast path did): abandoned, nothing
    sent, the window untouched."""
    q, clock = quota(limit=10, burst=1)
    p = HoldingProvider(q)
    wanted = {"b": True}
    async def run():
        a = asyncio.create_task(search_airport_safe(p, "A1", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        assert p.started == ["A1"]                               # holds the only slot
        b = asyncio.create_task(search_airport_safe(p, "B1", "ARN", WHEN, deadline_s=100,
                                                    still_wanted=lambda: wanted["b"]))
        await asyncio.sleep(0.01)                                # B1: eligible, waiting for the slot
        wanted["b"] = False                                      # ...and its callers vanish
        p.release.set()
        assert isinstance(await a, list)
        assert await b is ABANDONED
        assert p.calls == ["A1"] and q.remaining == 9            # B1 took no token
    asyncio.run(run())


def test_window_waiters_hold_no_slot():
    """C4 item 2. burst=1, no token left: a caller waiting for the reset sits
    in the window queue holding NO slot — the slot stays free while zero
    bodies run — and gets both slot and token at the reset."""
    q, clock = quota(limit=1, burst=1, clock=ManualClock())
    p = QuotaProvider(q)
    async def run():
        assert await take(q) is None                             # the one token
        waiter = asyncio.create_task(search_airport_safe(p, "B1", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.02)
        assert len(q._queue) == 1 and q._burst._value == 1       # waiting for the window, slot free
        assert p.calls == []
        clock.t += 60.0
        assert isinstance(await waiter, list) and p.calls == ["B1"]
        assert q._queue == [] and q._burst._value == 1
    asyncio.run(run())


def test_fifo_holds_when_a_cooldown_bounces_a_caller_at_the_recheck():
    """C4 item 2. B is eligible and waiting for the slot A holds; C arrives
    behind B. A's answer is a 429 (cooldown, reset 5 s). B gets the slot,
    finds the window closed at the recheck, releases the slot and goes back
    to waiting IN ITS PLACE; so does C. At the reset the order is B, C,
    then A's own retry, which joined last."""
    q, clock = quota(limit=10, burst=1, clock=ManualClock())
    p = HoldingProvider(q, reset_in=5)
    p.fail_429 = {"A1"}
    async def run():
        a = asyncio.create_task(search_airport_safe(p, "A1", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        b = asyncio.create_task(search_airport_safe(p, "B1", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        c = asyncio.create_task(search_airport_safe(p, "C1", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        p.release.set()                                          # A1 answers: 429 -> cooldown
        await asyncio.sleep(0.05)
        assert q.remaining == 0 and q._burst._value == 1         # window closed; nobody holds the slot
        assert len(q._queue) == 3                                # B, C, and A's retry, waiting in line
        clock.t += 5.0                                           # the reset
        results = await asyncio.gather(a, b, c)
        assert p.calls == ["A1", "B1", "C1", "A1"]               # FIFO across bounce and retry
        assert all(isinstance(r, list) for r in results)
    asyncio.run(run())


def test_cancellation_at_every_wait_point_leaves_queue_slot_and_tokens_clean():
    """C4 item 2. Cancel a caller (a) waiting in the window queue, (b) waiting
    for a slot with a token available, (c) back in the queue after a
    cooldown bounced it at the recheck: each time the queue is empty again,
    the slot is free, and the token count is exactly what it was."""
    q, clock = quota(limit=2, burst=1, clock=ManualClock())
    p = HoldingProvider(q, reset_in=5)

    async def cancelled(task):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    async def run():
        # (a) window queue: both tokens gone, a third caller waits for the reset
        for _ in range(2):
            assert await take(q) is None
        t = asyncio.create_task(search_airport_safe(p, "W", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.02)
        assert len(q._queue) == 1 and q._burst._value == 1
        await cancelled(t)
        assert q._queue == [] and q._burst._value == 1 and q.remaining == 0
        # (b) slot wait: tokens back, A holds the slot, S waits for it
        clock.t += 60.0
        assert q.remaining == 2
        a = asyncio.create_task(search_airport_safe(p, "A", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        s = asyncio.create_task(search_airport_safe(p, "S", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        assert q.remaining == 1 and len(q._queue) == 1 and q._burst._value == 0
        await cancelled(s)
        assert q._queue == [] and q.remaining == 1               # S took nothing, holds nothing
        # (c) bounced at the recheck: A's answer is a 429, R had the slot next
        r = asyncio.create_task(search_airport_safe(p, "R", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        p.fail_429 = {"A"}
        p.release.set()
        await asyncio.sleep(0.05)                                # A: 429 -> cooldown; R: slot, recheck, bounce
        assert q.remaining == 0 and q._burst._value == 1
        assert len(q._queue) == 2                                # R (in its place) and A's retry
        await cancelled(r)
        assert len(q._queue) == 1 and q._burst._value == 1 and q.remaining == 0
        await cancelled(a)
        assert q._queue == [] and q._burst._value == 1 and q.remaining == 0
        clock.t += 5.0
        assert q.remaining == 2                                  # the reset gives back exactly the window
    asyncio.run(run())


def test_slot_starvation_is_busy_not_quota():
    """C4 item 3. burst=1, one slow body holding the slot, a second caller with
    tokens available and a short deadline: BUSY, never QuotaExceeded — and
    the fan-out reports it as busy, not rate-limited, not failed."""
    _fresh_cache()
    q, clock = quota(limit=10, burst=1)
    p = HoldingProvider(q)
    async def run():
        a = asyncio.create_task(search_airport_safe(p, "A1", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        got = await search_airport_safe(p, "B1", "ARN", WHEN, deadline_s=0.05)   # 50 ms, real time
        assert got is BUSY and q.remaining == 9 and p.calls == []
        fan = await cached_search_many([p], ["B1", "C1"], "ARN", WHEN, deadline_s=0.05)
        assert (fan.busy, fan.rate_limited, fan.failed) == (["B1", "C1"], [], [])
        assert fan.reset_seconds() == 0
        p.release.set()
        assert isinstance(await a, list)
    asyncio.run(run())


def test_refusals_are_raised_and_the_body_never_runs():
    """C4 item 4. On every refusal dispatch raises before the body: a body
    that records whether it ran never runs."""
    q, clock = quota(limit=2, burst=1)
    ran = []
    async def attempt(**kw):
        async with q.dispatch(**kw):
            ran.append(True)
    async def run():
        with pytest.raises(Abandoned):
            await attempt(still_wanted=lambda: False)
        for _ in range(2):
            async with q.dispatch():
                pass                                             # both tokens gone now
        with pytest.raises(QuotaExceeded) as e:
            await attempt(deadline=clock.t + 20)
        assert e.value == QuotaExceeded(reset_at=clock.t + 60.0)
        clock.t += 60.0                                          # two tokens again; A1 takes one and the slot
        p = HoldingProvider(q)
        holder = asyncio.create_task(search_airport_safe(p, "A1", "ARN", WHEN, deadline_s=100))
        await asyncio.sleep(0.01)
        with pytest.raises(Busy):
            await attempt(deadline=clock.t + 0.05)
        p.release.set()
        await holder
        assert ran == []
    asyncio.run(run())


def test_reset_seconds_uses_each_quotas_own_clock():
    """C4 item 6. Two quota-bound providers with clocks of different origins
    both refuse. The response figure is right when built and still right
    when the clocks move before it is built — because each reset instant is
    kept with its own clock and nothing is precomputed."""
    _fresh_cache()
    q1, clock1 = quota(limit=1, clock=FakeClock(1000.0))
    q2, clock2 = quota(limit=1, clock=FakeClock(5000.0))
    p1, p2 = QuotaProvider(q1), QuotaProvider(q2)
    p1.name, p2.name = "one", "two"
    async def run():
        for q in (q1, q2):
            assert await take(q) is None                         # both windows spent
        return await cached_search_many([p1, p2], ["FMO"], "ARN", WHEN, deadline_s=20)
    fan = asyncio.run(run())
    assert fan.rate_limited == ["FMO"] and fan.reset_seconds() == 60
    clock1.t += 25.0
    clock2.t += 10.0
    assert fan.reset_seconds() == 50                             # max(35, 50), each by its own clock
    clock2.t += 45.0
    assert fan.reset_seconds() == 35
