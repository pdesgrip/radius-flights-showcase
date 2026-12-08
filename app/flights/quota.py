"""Duffel's search quota, enforced before a request leaves the process.

Duffel's default LIVE limit is 10 offer requests per 60 seconds (limits vary
per endpoint; responses carry ratelimit-limit, ratelimit-remaining and
ratelimit-reset). Reproduced in prod 2026-09-30: a 7-airport round trip
works, a second one within the minute fails 5 of 7 with 429s on
/air/offer_requests. The per-search Semaphore(3) that used to gate offer
requests saw only its own search, so two searches burned the window
together and each learned about it from its own 429s.

``SearchQuota`` is one object per live provider instance — and the provider
is one per process — so every concurrent search shares it:

* a fixed window mirroring the headers: ``limit`` tokens until a reset
  instant, default 10 per 60 s counted from the first request;
  ratelimit-limit resizes it, ratelimit-reset aligns it, and a LOWER
  ratelimit-remaining than ours is adopted, never a higher one — the
  server is the authority, and the asymmetry is the conservative kind (it
  is also how we will learn whether the refresh GETs share the window);
* a 429 empties the window until its reset for everyone, so a second
  search never burns its own retry on a window already known to be closed;
* tokens go out in arrival order, and the fan-out starts airports
  nearest-first, so a partial result is the useful part;
* a deadline: a token that would arrive after it is NOT waited for — the
  caller learns the seconds until it would and reports the airport as
  rate-limited rather than failed, and no request is made;
* a burst cap of 3 requests in flight — a minute quota is not a licence to
  fire ten at once at systems that police bursts separately.

Only providers that declare the capability (a ``search_quota`` attribute —
see ``QuotaBound``) are throttled: the mock provider isn't, so the suites
stay fast. The clock and sleep are injectable so tests drive a fake clock.
Quota events log at WARNING: until the logging item lands, INFO never
reaches the host's log, and these are the lines to look for this week.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Awaitable, Callable, Mapping, Protocol, runtime_checkable

logger = logging.getLogger("radius.flights")

DEFAULT_LIMIT = 10
DEFAULT_WINDOW_S = 60.0
DEFAULT_BURST = 3            # offer requests in flight at once
DEFAULT_REFRESH_BURST = 3    # single-offer GETs in flight at once — a different endpoint, its own cap
# A queued waiter sleeps in slices no longer than this and recomputes its
# place each time, so a waiter ahead of it that leaves (cancelled, abandoned,
# refused) moves it up within a second rather than leaving a window unused.
WAKE_SLICE_S = 1.0


def reset_in_seconds(headers: Mapping[str, str]) -> float | None:
    """Seconds until the provider's window resets, from ``ratelimit-reset``
    (an RFC 2616 date, Duffel's shape) or ``Retry-After`` (seconds); None
    when neither header is usable. Never negative."""
    if reset := headers.get("ratelimit-reset"):
        try:
            delta = (parsedate_to_datetime(reset) - datetime.now(timezone.utc)).total_seconds()
            return max(delta, 0.0)
        except (TypeError, ValueError):
            pass
    if retry_after := headers.get("retry-after"):
        try:
            return max(float(retry_after), 0.0)
        except ValueError:
            pass
    return None


class QuotaExceeded(Exception):
    """A search that was NOT made because its token would not arrive before
    the deadline, a 429 said the window is closed past it, or the deadline
    passed while it waited for the window. ``reset_at`` = the instant (the
    quota's clock) a token would be available; the response turns it into
    seconds at the moment it is built, so the figure is live, never stale.
    Raised by ``dispatch`` before the body; ``search_airport_safe`` returns
    the instance."""

    def __init__(self, reset_at: float) -> None:
        super().__init__(reset_at)
        self.reset_at = reset_at

    def __eq__(self, other: object) -> bool:
        return isinstance(other, QuotaExceeded) and other.reset_at == self.reset_at

    def __hash__(self) -> int:
        return hash(("QuotaExceeded", self.reset_at))

    def __repr__(self) -> str:
        return f"QuotaExceeded(reset_at={self.reset_at!r})"


class Abandoned(Exception):
    """A search that was NOT made because every caller waiting for it went
    away before it could be dispatched (an aborted slider drag, a browser
    that disconnected). Nothing to report to anyone: no request, no token
    spent, nothing cached."""


class Busy(Exception):
    """A search that was NOT made because, with a token available, no burst
    slot came free before the deadline — the provider's connections are
    busy, the minute is NOT spent. Its own outcome: not a quota refusal
    (nothing to count down), not a failure (nothing went wrong). Retry any
    time."""


ABANDONED = Abandoned()
BUSY = Busy()


class SearchQuota:
    """The window model is wake-and-take: nothing is pre-allocated. Waiters
    sit in a FIFO queue and sleep until the instant their token can exist;
    at the reset the window simply refills and the queue takes tokens in
    order as it wakes. A waiter that is cancelled or abandoned is just
    removed from the queue, so cancellation and window rollover can never
    create extra allowance — there is no refund because nothing was ever
    handed out early."""

    def __init__(
        self,
        limit: int = DEFAULT_LIMIT,
        window_s: float = DEFAULT_WINDOW_S,
        burst: int = DEFAULT_BURST,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        name: str = "search",
        refresh_burst: int = DEFAULT_REFRESH_BURST,
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self.clock = clock
        self._sleep = sleep
        self.name = name
        self._remaining = limit          # tokens of the CURRENT window not yet taken
        self._reset_at: float | None = None   # window end (clock units); None until the first request
        self._queue: list[object] = []   # waiters, in arrival order
        self._changed = asyncio.Event()  # set (and replaced) whenever the queue shortens
        self._burst = asyncio.Semaphore(burst)
        self._refresh_burst = asyncio.Semaphore(refresh_burst)

    # ---- window bookkeeping ----
    def _roll(self, now: float) -> None:
        """Open the first window on the first request; refill as windows pass."""
        if self._reset_at is None:
            self._reset_at = now + self.window_s
            return
        while now >= self._reset_at:
            self._remaining = self.limit
            self._reset_at += self.window_s

    def _eta(self, position: int, now: float) -> float:
        """When the waiter at ``position`` in the queue (0 = next) gets a
        token: now if the current window still has one for it, else the
        reset of the window that will."""
        if position < self._remaining:
            return now
        return self._reset_at + ((position - self._remaining) // self.limit) * self.window_s

    def seconds_until_token(self) -> float:
        """How long a NEW arrival would wait for a token; 0 when one is free."""
        now = self.clock()
        self._roll(now)
        return max(0.0, self._eta(len(self._queue), now) - now)

    def next_token_at(self) -> float:
        """The instant (clock units) a new arrival's token would exist."""
        now = self.clock()
        self._roll(now)
        return self._eta(len(self._queue), now)

    # ---- dispatch ----
    @contextlib.asynccontextmanager
    async def dispatch(
        self,
        deadline: float | None = None,
        still_wanted: Callable[[], bool] | None = None,
    ):
        """``async with quota.dispatch(deadline, still_wanted):`` — the ONE way
        a request leaves the process. Eligibility first, slot second, token
        at the moment of sending:

        1. join the FIFO window queue and wait there — holding NO slot —
           until it is head-of-queue with a token available, or be refused:
           deadline passed, token too late for the deadline
           (``QuotaExceeded``), nobody waiting any more (``Abandoned``).
           Only the head goes on to the slot, so FIFO holds by construction;
           a waiter behind the head waits on a change notification, not a
           spin;
        2. take a burst slot, bounded by the remaining deadline in real
           time — none in time means ``Busy``: the minute is not spent;
        3. re-check at the moment of sending: still wanted, deadline, and
           the window — a cooldown announced meanwhile sends the request
           back to step 1 in its place, slot released;
        4. take the token, leave the queue, run the body, release the slot.

        Refusals are RAISED before the body, so the body can only run when
        the request may be sent. A cancellation at any wait point leaves the
        queue, the slot and the token count clean."""
        me = object()
        self._queue.append(me)
        slot = False
        try:
            while True:
                await self._wait_eligible(me, deadline, still_wanted)
                timeout = None if deadline is None else max(0.0, deadline - self.clock())
                try:
                    await asyncio.wait_for(self._burst.acquire(), timeout=timeout)
                except asyncio.TimeoutError:
                    raise Busy() from None
                slot = True
                now = self.clock()
                self._roll(now)
                if still_wanted is not None and not still_wanted():
                    raise Abandoned()
                if deadline is not None and now > deadline:
                    raise Busy()                       # the slot wait ate the deadline
                if self._remaining == 0:
                    self._burst.release()              # the window closed meanwhile (a cooldown):
                    slot = False                       # back in line, in my place, holding nothing
                    continue
                self._remaining -= 1                   # the token, at the instant of sending
                self._leave(me)
                yield
                return
        finally:
            if me in self._queue:
                self._leave(me)
            if slot:
                self._burst.release()

    def _leave(self, me: object) -> None:
        """Out of the line — and everyone behind is told the line moved."""
        self._queue.remove(me)
        self._changed.set()
        self._changed = asyncio.Event()

    async def _wait_eligible(
        self, me: object, deadline: float | None, still_wanted: Callable[[], bool] | None
    ) -> None:
        while True:
            now = self.clock()
            self._roll(now)
            if still_wanted is not None and not still_wanted():
                raise Abandoned()
            position = self._queue.index(me)
            eta = self._eta(position, now)
            if deadline is not None and now > deadline:
                # Past the deadline. If a token existed for this position the
                # wait was for the line and its slot, not the window: Busy.
                raise Busy() if eta <= now else QuotaExceeded(reset_at=eta)
            if position == 0 and self._remaining > 0:
                return
            if deadline is not None and eta > deadline:
                raise QuotaExceeded(reset_at=eta)
            if eta <= now:
                # A token exists for this position; only the head is missing.
                # Wait for the line to move (real time, capped at a slice).
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._changed.wait(), timeout=WAKE_SLICE_S)
            else:
                await self._sleep(min(eta - now, WAKE_SLICE_S))

    def refresh_in_flight(self) -> asyncio.Semaphore:
        """``async with quota.refresh_in_flight():`` around a single-offer
        GET. One process-wide cap for the provider, like the search burst
        cap, so refreshes from several concurrent searches never pile up —
        and separate from the search window: a refresh 429 never touches
        it (the refresh keeps its own one-retry courtesy, then stays
        unverified)."""
        return self._refresh_burst

    def cooldown(self, headers: Mapping[str, str]) -> None:
        """A 429 arrived: nobody gets a token until the reset it names. The
        header is the authority in both directions here — our window end was
        a guess counted from our first request, the server's is a fact. With
        no usable header: keep our window, but at least a short pause.
        Waiters already queued wake, see the new reset and sleep on."""
        now = self.clock()
        self._roll(now)
        reset_in = reset_in_seconds(headers)
        self._remaining = 0
        if reset_in is not None:
            self._reset_at = now + reset_in
        else:
            self._reset_at = max(self._reset_at or 0.0, now + 2.0)
            reset_in = self._reset_at - now
        logger.warning("%s quota: 429 — window closed for everyone, reset in %.0fs", self.name, reset_in)

    def observe(self, headers: Mapping[str, str]) -> None:
        """Learn from any response's rate-limit headers. The limit resizes
        the window; the reset aligns it; a LOWER remaining than ours is
        adopted, never a higher one — and only when that response's reset
        lies ahead, i.e. it describes the window we are in. A response whose
        reset is already past (a slow answer from the previous window) or
        that names no reset says nothing about the current window, so its
        remaining is ignored; a past reset is also skew, not a free refill."""
        now = self.clock()
        self._roll(now)
        limit = _int(headers.get("ratelimit-limit"))
        if limit and limit != self.limit:
            logger.warning("%s quota: window resized from headers to %d/%.0fs (was %d)",
                           self.name, limit, self.window_s, self.limit)
            self.limit = limit
            self._remaining = min(self._remaining, limit)
        reset_in = reset_in_seconds(headers)
        if reset_in is None or reset_in <= 0:
            return   # not this window: nothing below applies
        self._reset_at = now + reset_in
        remaining = _int(headers.get("ratelimit-remaining"))
        if remaining is not None and remaining < self._remaining:
            logger.warning("%s quota: remaining corrected from headers to %d (we counted %d)",
                           self.name, remaining, self._remaining)
            self._remaining = remaining

    # ---- introspection (tests, logs) ----
    @property
    def remaining(self) -> int:
        self._roll(self.clock())
        return self._remaining


def _int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(float(value))
    except ValueError:
        return None


@runtime_checkable
class QuotaBound(Protocol):
    """Provider capability: this provider's searches draw on a quota."""
    search_quota: SearchQuota
