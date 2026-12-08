"""Cache tests: TTL behaviour, and proof that cached lookups actually avoid
re-calling the provider (the whole point)."""
import asyncio
import time
from datetime import date, datetime

from datetime import timedelta, timezone

from app.cache import MemoryCache
from app.cached_lookups import cached_drive_times, cached_search_airport as _csa, cached_search_many
from app.flights.base import OfferGone, OfferRefresh
from app.schemas import Airport, FlightOption, Leg


async def cached_search_airport(*a, **kw):
    """The flights of one airport (the fetch time is tested separately)."""
    got = await _csa(*a, **kw)
    return got.flights if hasattr(got, "flights") else got


def test_memory_cache_basic_get_set():
    c = MemoryCache()
    assert c.get("missing") is None
    c.set("k", 42, ttl_seconds=10)
    assert c.get("k") == 42

def test_memory_cache_expires():
    c = MemoryCache()
    c.set("k", "v", ttl_seconds=0)  # already expired
    time.sleep(0.01)
    assert c.get("k") is None

def test_memory_cache_clear():
    c = MemoryCache()
    c.set("k", "v", ttl_seconds=100)
    c.clear()
    assert c.get("k") is None


class CountingGeo:
    name = "counting-geo"
    def __init__(self): self.calls = 0
    async def drive_times(self, lat, lon, airports):
        self.calls += 1
        from app.schemas import ReachableAirport
        return [ReachableAirport(airport=a, drive_minutes=30, drive_km=40) for a in airports]


class CountingFlights:
    name = "counting-flights"
    def __init__(self): self.calls = 0
    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.calls += 1
        return [FlightOption(id=f"{origin}1", origin=origin, destination=destination,
            airline_code="KL", airline_name="KLM",
            legs=[Leg(origin=origin, destination=destination,
                      departure=datetime(2026,7,1,7,0), arrival=datetime(2026,7,1,9,0),
                      duration_minutes=120, stops=0)],
            price_eur=120.0, bag_included=True)]


def _airport():
    return Airport(iata="AMS", name="Schiphol", city="Amsterdam", country="NL",
        lat=52.31, lon=4.77, buffer_minutes=150, parking_eur_day=11.0)


def test_drive_times_cached_second_call_skips_provider():
    from app import cache as cache_mod
    cache_mod._cache = None  # fresh cache for this test
    geo = CountingGeo()
    aps = [_airport()]
    r1 = asyncio.run(cached_drive_times(geo, 52.3127, 6.9291, aps))
    r2 = asyncio.run(cached_drive_times(geo, 52.3127, 6.9291, aps))
    assert geo.calls == 1                      # provider hit once, not twice
    assert [x.airport.iata for x in r1] == [x.airport.iata for x in r2]

def test_nearby_coords_share_cache_entry():
    from app import cache as cache_mod
    cache_mod._cache = None
    geo = CountingGeo()
    aps = [_airport()]
    asyncio.run(cached_drive_times(geo, 52.3127, 6.9291, aps))
    asyncio.run(cached_drive_times(geo, 52.3128, 6.9292, aps))  # ~10m away
    assert geo.calls == 1                      # rounded key -> shared entry

def test_flights_cached_second_call_skips_provider():
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = CountingFlights()
    asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert fp.calls == 1

def test_different_route_misses_cache():
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = CountingFlights()
    asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    asyncio.run(cached_search_airport(fp, "AMS", "BCN", date(2026,7,1)))  # different dest
    assert fp.calls == 2


class FlakyFlights:
    """Fails on the first call, succeeds afterwards."""
    name = "flaky"
    def __init__(self): self.calls = 0
    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("transient outage")
        return [FlightOption(id=f"{origin}1", origin=origin, destination=destination,
            airline_code="KL", airline_name="KLM",
            legs=[Leg(origin=origin, destination=destination,
                      departure=datetime(2026,7,1,7,0), arrival=datetime(2026,7,1,9,0),
                      duration_minutes=120, stops=0)],
            price_eur=120.0, bag_included=True)]


def test_failure_is_not_cached():
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = FlakyFlights()
    r1 = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert r1 is None                    # first call fails, reported as None
    r2 = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert r2 is not None and len(r2) == 1   # retried, NOT served a cached failure
    assert fp.calls == 2


def test_memory_cache_bounded():
    c = MemoryCache(max_entries=3)
    for i in range(5):
        c.set(f"k{i}", i, ttl_seconds=100)
    # never exceeds the cap; oldest evicted first
    assert len(c._store) <= 3
    assert c.get("k0") is None and c.get("k4") == 4

def test_cached_values_are_json_serializable():
    """Redis-readiness: cached payloads must survive JSON round-tripping."""
    import json as _json
    from app.cache import get_cache
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = CountingFlights()
    asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    key = "flights:counting-flights:AMS:ARN:2026-07-01:oneway:a1"
    stored = get_cache().get(key)
    assert stored is not None, "the entry must exist — an obsolete key once made this test serialise None"
    assert len(stored["flights"]) == 1 and stored["fetched_at"]   # the entry: fares + when they were fetched
    _json.dumps(stored)  # raises TypeError if any datetime survived


# ---------- bag-price lookups: cached with the flight, capped, never fatal ----------

class PricingFlights:
    """Returns ``n`` carry-on fares at distinct prices and can refresh them
    (price bags). Knobs: ``fail_ids`` raise (transient), ``gone_ids`` raise
    OfferGone, ``repriced`` maps id -> the retrieved price, ``fees`` maps
    id -> the retrieved fee (None = no price available), ``included_ids``
    come back with the bag included."""
    name = "pricing-flights"

    def __init__(self, n=6, fail_ids=(), fares=None, repriced=None, fees=None,
                 gone_ids=(), included_ids=()):
        self.searches = 0
        self.fee_calls: list[str] = []
        self.n = n
        self.fail_ids = set(fail_ids)
        self.fares = fares      # optional explicit list of (id, hour, price, included, fee)
        self.repriced = repriced or {}
        self.fees = fees or {}
        self.gone_ids = set(gone_ids)
        self.included_ids = set(included_ids)

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.searches += 1
        specs = self.fares or [(f"{origin}{i}", 6 + i, 100.0 + 10 * i, False, None) for i in range(self.n)]
        return [FlightOption(id=fid, origin=origin, destination=destination,
            airline_code="HV", airline_name="Transavia",
            legs=[Leg(origin=origin, destination=destination,
                      departure=datetime(2026,7,1,hour,0), arrival=datetime(2026,7,1,hour+2,0),
                      duration_minutes=120, stops=0)],
            price_eur=price, bag_included=included, bag_fee_eur=fee)
            for fid, hour, price, included, fee in specs]

    async def refresh_offer(self, flight):
        self.fee_calls.append(flight.id)
        if flight.id in self.fail_ids:
            raise RuntimeError("services endpoint down")
        if flight.id in self.gone_ids:
            raise OfferGone("HTTP 404: the offer is no longer available")
        price = self.repriced.get(flight.id, flight.price_eur)
        if flight.id in self.included_ids:
            return OfferRefresh(price, True, 0.0)
        fee = self.fees[flight.id] if flight.id in self.fees else 20.0 + flight.price_eur / 100
        return OfferRefresh(price, False, fee)


def test_bag_fees_are_cached_with_the_flight():
    """Second call: no search AND no fee lookups — the enriched flights come
    straight from the cache."""
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = PricingFlights(n=2)
    first = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    second = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert fp.searches == 1 and fp.fee_calls == ["AMS0", "AMS1"]
    assert [f.bag_fee_eur for f in first] == [21.0, 21.1]
    assert [f.bag_fee_eur for f in second] == [21.0, 21.1]    # None survives JSON too (below)


def test_bag_fee_lookups_capped_to_cheapest_bagless_flights(caplog):
    """The cap buys refreshes for the CHEAPEST bag-less physical flights
    first — not the first N fares, not fares that already have an included
    or known bag, and a second family of one flight (f3-light) only after
    every flight's cheapest family. Prices arrive shuffled so an unsorted
    implementation fails."""
    from app import cache as cache_mod
    from app.cached_lookups import BAG_FEE_LOOKUPS_PER_AIRPORT
    cache_mod._cache = None
    fares = [
        ("f7-light", 13, 150.0, False, None),   # 7th cheapest bag-less flight: past the cap
        ("f2-light", 8,  100.0, False, None),
        ("f4-light", 10, 120.0, False, None),
        ("f1-std",   7,   90.0, True,  0.0),    # included: never looked up
        ("f3-light", 9,  110.0, False, None),
        ("f3-basic", 9,  105.0, False, None),   # same flight as f3-light, cheaper family -> the one looked up
        ("f6-light", 12, 140.0, False, None),
        ("f5-light", 11, 130.0, False, None),
        ("f0-known", 6,   80.0, False, 30.0),   # already priced: never looked up
    ]
    fp = PricingFlights(fares=fares)
    with caplog.at_level("INFO", logger="radius.flights"):
        flights = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert BAG_FEE_LOOKUPS_PER_AIRPORT == 4
    assert fp.fee_calls == ["f2-light", "f3-basic", "f4-light", "f5-light"]   # cheapest first, one per flight
    by_id = {f.id: f for f in flights}
    assert all(by_id[i].bag_fee_checked for i in fp.fee_calls)
    for i in ("f6-light", "f7-light", "f3-light"):
        assert by_id[i].bag_fee_eur is None and not by_id[i].bag_fee_checked   # past the cap: nobody asked
    assert by_id["f1-std"].bag_fee_eur == 0.0 and by_id["f0-known"].bag_fee_eur == 30.0   # untouched
    assert "capped" in caplog.text and "4 of 7 candidate fares across 6 flights" in caplog.text   # never a silent cap


def test_failed_bag_fee_lookup_keeps_flight_as_unknown(caplog):
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = PricingFlights(n=2, fail_ids={"AMS0"})
    with caplog.at_level("WARNING", logger="radius.flights"):
        flights = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert flights is not None and len(flights) == 2          # the airport did not fail
    by_id = {f.id: f for f in flights}
    assert by_id["AMS0"].bag_fee_eur is None and by_id["AMS1"].bag_fee_eur == 21.1   # one unknown, the other priced
    assert not by_id["AMS0"].bag_fee_checked and by_id["AMS1"].bag_fee_checked        # a failure is not "no bag"
    assert by_id["AMS0"].price_eur == 100.0                                              # and not a reprice either
    assert caplog.text.count("offer refresh") == 1


def test_unknown_bag_fee_round_trips_through_the_cache():
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = PricingFlights(n=6)
    asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    again = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert {f.id: f.bag_fee_eur for f in again}["AMS5"] is None   # JSON null -> None, not 0


def test_providers_without_bag_pricing_are_left_alone():
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = CountingFlights()          # no checked_bag_fee method
    flights = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert flights[0].bag_included is True and fp.calls == 1


# ---------- batch E: every sibling that could still win is refreshed BEFORE the collapse ----------

def _search_many(fp, include_bag=True):
    from app import cache as cache_mod
    cache_mod._cache = None
    fan = asyncio.run(cached_search_many([fp], ["AMS"], "ARN", date(2026,7,1), include_bag=include_bag))
    assert fan.failed == [] and fan.rate_limited == []
    return {f.id: f for f in fan.flights}


def test_sibling_that_could_still_win_is_refreshed_before_collapsing(caplog):
    """The reviewer's table, bag wanted: Basic €100 (bag €21 -> €121 all-in),
    Light €110 unpriced, Standard €130 included. Before: one lookup per
    flight went to Basic, Light competed on ticket alone and WON as
    "€110 + bag ?", and the confirmed €121 option was dropped. Now Light's
    ticket is below the flight's best known all-in (130), so it is asked
    too (its bag is €30 -> €140), and dedupe keeps the €121 fare."""
    fares = [("basic", 7, 100.0, False, None), ("light", 7, 110.0, False, None), ("std", 7, 130.0, True, 0.0)]
    fp = PricingFlights(fares=fares, fees={"basic": 21.0, "light": 30.0})
    with caplog.at_level("INFO", logger="radius.flights"):
        kept = _search_many(fp)
    assert sorted(fp.fee_calls) == ["basic", "light"]          # both could still win: both asked
    assert list(kept) == ["basic"]
    assert (kept["basic"].price_eur, kept["basic"].bag_fee_eur) == (100.0, 21.0)
    assert "capped" not in caplog.text
    # A sibling that could NOT win (ticket already above the best known
    # all-in) is never asked: Light at €135 vs Standard €130 included.
    fp2 = PricingFlights(fares=[("basic", 7, 100.0, False, None), ("light", 7, 135.0, False, None),
                                ("std", 7, 130.0, True, 0.0)], fees={"basic": 21.0})
    kept2 = _search_many(fp2)
    assert fp2.fee_calls == ["basic"] and list(kept2) == ["basic"]
    # Bag not wanted: the cheapest ticket, whatever the bags.
    assert list(_search_many(PricingFlights(fares=fares, fees={"basic": 21.0, "light": 30.0}),
                             include_bag=False)) == ["basic"]


def test_all_unknown_group_keeps_the_cheapest_ticket():
    """No sibling could be priced (the provider answers with no fee): the
    whole group is unknown, so the cheapest ticket survives as "+ bag ?"."""
    fares = [("basic", 7, 100.0, False, None), ("light", 7, 110.0, False, None)]
    fp = PricingFlights(fares=fares, fees={"basic": None, "light": None})
    kept = _search_many(fp)
    assert list(kept) == ["basic"]
    assert kept["basic"].bag_fee_eur is None and kept["basic"].bag_fee_checked


def test_cap_exhausted_before_a_competing_sibling_keeps_the_confirmed_fare(caplog):
    """The fallback rule when the per-airport cap bites: four flights' cheapest
    families use up the four lookups, so flight A's Light (€110, could still
    win against Standard €130) is never asked. It stays unknown — and an
    unknown never beats the confirmed €121 Basic, so A shows €121, not
    "€110 + bag ?". The cap is logged."""
    from app.cached_lookups import BAG_FEE_LOOKUPS_PER_AIRPORT
    assert BAG_FEE_LOOKUPS_PER_AIRPORT == 4
    fares = [("a-basic", 7, 100.0, False, None), ("a-light", 7, 110.0, False, None), ("a-std", 7, 130.0, True, 0.0),
             ("b-basic", 8, 101.0, False, None), ("c-basic", 9, 102.0, False, None), ("d-basic", 10, 103.0, False, None)]
    fp = PricingFlights(fares=fares, fees={"a-basic": 21.0, "b-basic": 20.0, "c-basic": 20.0, "d-basic": 20.0})
    with caplog.at_level("INFO", logger="radius.flights"):
        kept = _search_many(fp)
    assert fp.fee_calls == ["a-basic", "b-basic", "c-basic", "d-basic"]   # breadth first, cap reached
    assert set(kept) == {"a-basic", "b-basic", "c-basic", "d-basic"}
    assert (kept["a-basic"].price_eur, kept["a-basic"].bag_fee_eur) == (100.0, 21.0)
    assert "capped" in caplog.text and "4 of 5 candidate fares across 4 flights" in caplog.text


def test_refresh_price_decrease_is_applied():
    """Search said €120; the retrieved offer says €90 with a €20 bag. The
    fare shows 90 + 20, and the cheaper snapshot is what gets cached."""
    fp = PricingFlights(fares=[("x", 7, 120.0, False, None)], repriced={"x": 90.0}, fees={"x": 20.0})
    kept = _search_many(fp)
    assert (kept["x"].price_eur, kept["x"].bag_fee_eur, kept["x"].bag_fee_checked) == (90.0, 20.0, True)
    again = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert again[0].price_eur == 90.0 and fp.fee_calls == ["x"]         # cached snapshot, no second refresh


def test_refresh_that_includes_the_bag_is_applied_as_one_snapshot():
    """The retrieved offer carries the bag after all (and a new price): the
    fare becomes included, fee 0, at the retrieved price — never the old
    price with the new allowance."""
    fp = PricingFlights(fares=[("x", 7, 100.0, False, None)], repriced={"x": 125.0}, included_ids={"x"})
    kept = _search_many(fp)
    f = kept["x"]
    assert (f.price_eur, f.bag_included, f.bag_fee_eur, f.bag_fee_checked) == (125.0, True, 0.0, True)


def test_gone_offer_is_dropped_from_results_and_cache():
    """A refresh that says the offer is gone drops that fare — from what the
    search returns AND from what gets cached — while its siblings and the
    other flights are untouched."""
    fares = [("gone", 7, 100.0, False, None), ("std", 7, 130.0, True, 0.0), ("other", 9, 150.0, False, None)]
    fp = PricingFlights(fares=fares, gone_ids={"gone"}, fees={"other": 25.0})
    kept = _search_many(fp)
    assert set(kept) == {"std", "other"}
    cached = asyncio.run(cached_search_airport(fp, "AMS", "ARN", date(2026,7,1)))
    assert {f.id for f in cached} == {"std", "other"} and sorted(fp.fee_calls) == ["gone", "other"]


def test_refresh_can_change_which_sibling_wins():
    """Basic looked cheapest at €100, but the retrieved offer says €150 and a
    €21 bag: €171 all-in loses to Standard €130 included. The dedupe runs
    on the refreshed numbers, so Standard wins."""
    fares = [("basic", 7, 100.0, False, None), ("std", 7, 130.0, True, 0.0)]
    fp = PricingFlights(fares=fares, repriced={"basic": 150.0}, fees={"basic": 21.0})
    kept = _search_many(fp)
    assert list(kept) == ["std"]


# ---------- batch C2: provider expiry, fetch time ----------

class ExpiringFlights:
    """Fares that carry a provider-stated expiry (``expires_in`` seconds from
    the search; None = no expiry) and count searches."""
    name = "expiring"

    def __init__(self, expires_in=(None,)):
        self.searches = 0
        self.expires_in = expires_in

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.searches += 1
        now = datetime.now(timezone.utc)
        return [FlightOption(id=f"{origin}{i}", origin=origin, destination=destination,
            airline_code="KL", airline_name="KLM",
            legs=[Leg(origin=origin, destination=destination,
                      departure=datetime(2026,7,1,6+i,0), arrival=datetime(2026,7,1,8+i,0),
                      duration_minutes=120, stops=0)],
            price_eur=100.0 + i, bag_included=True, bag_fee_eur=0.0,
            expires_at=None if e is None else now + timedelta(seconds=e))
            for i, e in enumerate(self.expires_in)]


def test_expired_cached_offers_are_dropped_on_read_and_logged(caplog):
    """One offer good for a tenth of a second, one for an hour, one with no
    expiry: the fresh fetch serves all three; a cache hit a moment later
    serves two, says it dropped one from the cache, and makes no new
    search — the entry is still live."""
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = ExpiringFlights(expires_in=(0.1, 3600, None))
    first = asyncio.run(_csa(fp, "AMS", "ARN", date(2026,7,1)))
    assert [f.id for f in first.flights] == ["AMS0", "AMS1", "AMS2"]     # all valid when fetched
    time.sleep(0.15)
    with caplog.at_level("WARNING", logger="radius.flights"):
        again = asyncio.run(_csa(fp, "AMS", "ARN", date(2026,7,1)))
    assert [f.id for f in again.flights] == ["AMS1", "AMS2"]
    assert fp.searches == 1
    assert "dropped 1 expired offer(s) from the cache (2 left)" in caplog.text
    assert again.fetched_at == first.fetched_at                           # the entry's own fetch time


def test_all_expired_cache_entry_is_a_miss_not_an_empty_airport():
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = ExpiringFlights(expires_in=(0.1, 0.1))
    first = asyncio.run(_csa(fp, "AMS", "ARN", date(2026,7,1)))
    assert [f.id for f in first.flights] == ["AMS0", "AMS1"]            # valid when fetched: cached
    time.sleep(0.15)                                                     # ...and now both expired
    again = asyncio.run(_csa(fp, "AMS", "ARN", date(2026,7,1)))
    assert fp.searches == 2                                              # refetched, not served empty
    assert [f.id for f in again.flights] == ["AMS0", "AMS1"]            # fresh again


def test_fetch_time_travels_with_the_fares():
    """A miss stamps the fetch; a hit returns that stamp, not now; the
    fan-out reports it per airport and only for airports it served."""
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = ExpiringFlights(expires_in=(None,))
    before = datetime.now(timezone.utc)
    first = asyncio.run(_csa(fp, "AMS", "ARN", date(2026,7,1)))
    assert before <= first.fetched_at <= datetime.now(timezone.utc)
    assert first.fetched_at.tzinfo is not None
    again = asyncio.run(_csa(fp, "AMS", "ARN", date(2026,7,1)))
    assert again.fetched_at == first.fetched_at
    fan = asyncio.run(cached_search_many([fp], ["AMS", "RTM"], "ARN", date(2026,7,1)))
    assert set(fan.fetched_at) == {"AMS", "RTM"} and fan.fetched_at["AMS"] == first.fetched_at


# ---------- batch C3: expiry on fresh results; outcomes aggregate per airport ----------

class SlowRefresh:
    """Carry-on fares that expire ``expires_in`` seconds after the search and
    a refresh that takes ``refresh_s`` real seconds — long enough for an
    offer to expire while the enrichment waits."""
    name = "slow-refresh"

    def __init__(self, expires_in=(0.01,), refresh_s=0.03):
        self.expires_in = expires_in
        self.refresh_s = refresh_s
        self.searches = 0

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.searches += 1
        now = datetime.now(timezone.utc)
        return [FlightOption(id=f"{origin}{i}", origin=origin, destination=destination,
            airline_code="HV", airline_name="Transavia",
            legs=[Leg(origin=origin, destination=destination,
                      departure=datetime(2026,7,1,6+i,0), arrival=datetime(2026,7,1,8+i,0),
                      duration_minutes=120, stops=0)],
            price_eur=100.0 + i, bag_included=False, bag_fee_eur=None,
            expires_at=None if e is None else now + timedelta(seconds=e))
            for i, e in enumerate(self.expires_in)]

    async def refresh_offer(self, flight):
        await asyncio.sleep(self.refresh_s)
        return OfferRefresh(flight.price_eur, False, 20.0, expires_at=flight.expires_at)


def test_fresh_offer_already_expired_is_never_returned_or_cached(caplog):
    from app import cache as cache_mod
    from app.cache import get_cache
    cache_mod._cache = None
    fp = ExpiringFlights(expires_in=(-1,))
    with caplog.at_level("WARNING", logger="radius.flights"):
        got = asyncio.run(_csa(fp, "AMS", "ARN", date(2026,7,1)))
    assert got is None                                                   # a failure, not "no flights"
    assert get_cache().get("flights:expiring:AMS:ARN:2026-07-01:oneway:a1") is None
    assert "dropped 1 expired offer(s) from a fresh search (0 left)" in caplog.text
    assert "returned only expired offers — a failure, not cached" in caplog.text
    asyncio.run(_csa(fp, "AMS", "ARN", date(2026,7,1)))
    assert fp.searches == 2                                              # the next search asks again


def test_offer_expiring_during_the_refresh_wait_is_dropped_before_caching(caplog):
    from app import cache as cache_mod
    from app.cache import get_cache
    cache_mod._cache = None
    fp = SlowRefresh(expires_in=(0.01, 3600), refresh_s=0.03)
    with caplog.at_level("WARNING", logger="radius.flights"):
        got = asyncio.run(_csa(fp, "AMS", "ARN", date(2026,7,1)))
    assert [f.id for f in got.flights] == ["AMS1"]
    stored = get_cache().get("flights:slow-refresh:AMS:ARN:2026-07-01:oneway:a1")
    assert [f["id"] for f in stored["flights"]] == ["AMS1"]            # the survivor is what gets cached
    assert "from a fresh search (1 left)" in caplog.text


def test_outcomes_aggregate_per_airport_across_providers():
    """One provider's expired offers never override another's valid result
    or genuine empty answer; failed only when NO provider answered."""
    from app import cache as cache_mod
    cache_mod._cache = None
    expired = ExpiringFlights(expires_in=(-1,)); expired.name = "expired-only"
    valid = ExpiringFlights(expires_in=(None,)); valid.name = "valid"
    class Empty:
        name = "empty"
        async def search_airport(self, *a, **kw): return []
    class Boom:
        name = "boom"
        async def search_airport(self, *a, **kw): raise RuntimeError("down")
    fan = asyncio.run(cached_search_many([expired, valid], ["AMS"], "ARN", date(2026,7,1)))
    assert [f.id for f in fan.flights] == ["AMS0"] and fan.failed == []  # the valid provider's answer stands
    cache_mod._cache = None
    fan = asyncio.run(cached_search_many([expired, Empty()], ["AMS"], "ARN", date(2026,7,1)))
    assert fan.flights == [] and fan.failed == []                        # answered (empty), not failed
    cache_mod._cache = None
    fan = asyncio.run(cached_search_many([Boom(), expired], ["AMS"], "ARN", date(2026,7,1)))
    assert fan.flights == [] and fan.failed == ["AMS"]                   # expired-only is NOT an answer (C4)
    cache_mod._cache = None
    fan = asyncio.run(cached_search_many([Boom()], ["AMS"], "ARN", date(2026,7,1)))
    assert fan.failed == ["AMS"]                                         # nobody answered


def test_last_offer_expiring_by_assembly_means_the_provider_answered_nothing():
    """C4 item 5, assembly stage: AMS's only offer is valid when fetched and
    cached, but expires while the slow RTM search holds the fan-out open.
    At assembly the provider has no live offer left for AMS, so with no
    other provider AMS is failed — while RTM's genuinely empty answer is a
    success."""
    from app import cache as cache_mod
    cache_mod._cache = None

    class SlowElsewhere(ExpiringFlights):
        name = "slow-elsewhere"
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            if origin == "RTM":
                await asyncio.sleep(0.08)                                # keeps the fan-out open...
                return []                                                # ...and answers nothing, genuinely
            return await super().search_airport(origin, destination, departure_date, return_date, adults=adults)

    fp = SlowElsewhere(expires_in=(0.02,))                               # ...while AMS's offer expires
    fan = asyncio.run(cached_search_many([fp], ["AMS", "RTM"], "ARN", date(2026,7,1)))
    assert fan.flights == [] and fan.failed == ["AMS"]


# ---------- batch L (amendment A): "cached" is explicit, never inferred ----------

def test_from_cache_is_true_only_for_a_cache_hit():
    """A miss is False; the same question again is True without a provider
    call; two callers coalesced on one in-flight lookup both get the fresh
    answer — not cached — and the provider is called once."""
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = CountingFlights()
    when = date(2026, 7, 1)
    first = asyncio.run(_csa(fp, "AMS", "FCO", when))
    assert first.from_cache is False and fp.calls == 1
    again = asyncio.run(_csa(fp, "AMS", "FCO", when))
    assert again.from_cache is True and fp.calls == 1
    assert again.flights == first.flights

    class Slow(CountingFlights):
        name = "slow-flights"
        async def search_airport(self, *a, **kw):
            await asyncio.sleep(0.05)
            return await super().search_airport(*a, **kw)
    slow = Slow()

    async def two_at_once():
        return await asyncio.gather(_csa(slow, "AMS", "FCO", when), _csa(slow, "AMS", "FCO", when))
    a, b = asyncio.run(two_at_once())
    assert slow.calls == 1                                        # coalesced...
    assert a.from_cache is False and b.from_cache is False        # ...not cached


def test_fanout_cached_names_only_airports_every_answering_provider_served_from_cache():
    """Two providers for one airport: warm only A's entry and the airport is
    mixed (A a hit, B fresh) — not cached. Warm both and it is. Counted
    per airport, not per (provider, airport) pair."""
    from app import cache as cache_mod
    cache_mod._cache = None
    a, b = CountingFlights(), CountingFlights()
    b.name = "counting-flights-b"
    when = date(2026, 7, 1)
    asyncio.run(_csa(a, "AMS", "FCO", when))                                   # A warm, B cold
    fan = asyncio.run(cached_search_many([a, b], ["AMS"], "FCO", when))
    assert fan.cached == [] and (a.calls, b.calls) == (1, 1)                   # mixed: not cached
    fan = asyncio.run(cached_search_many([a, b], ["AMS"], "FCO", when))
    assert fan.cached == ["AMS"] and (a.calls, b.calls) == (1, 1)              # both hits now
    fan = asyncio.run(cached_search_many([a, b], ["AMS", "EIN"], "FCO", when))
    assert fan.cached == ["AMS"]                                               # EIN was cold
    fan = asyncio.run(cached_search_many([a, b], ["AMS", "EIN"], "FCO", when))
    assert fan.cached == ["AMS", "EIN"]


# ---------- Batch P: the party is part of the cache and coalescing key ----------

def test_one_adult_and_two_adults_never_share_a_cache_entry_or_a_fetch():
    from app import cache as cache_mod
    from app.cache import get_cache
    cache_mod._cache = None

    class SlowParty:
        name = "slow-party"
        def __init__(self): self.calls = []
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            self.calls.append(adults)
            await asyncio.sleep(0.05)              # long enough for the other callers to arrive
            return [FlightOption(id=f"{origin}-{adults}", origin=origin, destination=destination,
                airline_code="KL", airline_name="KLM",
                legs=[Leg(origin=origin, destination=destination,
                          departure=datetime(2026,7,1,7,0), arrival=datetime(2026,7,1,9,0),
                          duration_minutes=120, stops=0)],
                price_eur=100.0 * adults, bag_included=True, passengers=adults)]

    fp = SlowParty()
    day = date(2026, 7, 1)

    async def together():
        return await asyncio.gather(
            _csa(fp, "AMS", "ARN", day, adults=1),
            _csa(fp, "AMS", "ARN", day, adults=2),
            _csa(fp, "AMS", "ARN", day, adults=2),
        )

    one, two, two_again = asyncio.run(together())
    assert sorted(fp.calls) == [1, 2]              # the two 2-adult callers shared ONE fetch; 1 and 2 never did
    assert [f.passengers for f in one.flights] == [1]
    assert [f.passengers for f in two.flights] == [2] == [f.passengers for f in two_again.flights]

    cache = get_cache()
    assert cache.get("flights:slow-party:AMS:ARN:2026-07-01:oneway:a1")["flights"][0]["passengers"] == 1
    assert cache.get("flights:slow-party:AMS:ARN:2026-07-01:oneway:a2")["flights"][0]["passengers"] == 2
    assert cache.get("flights:slow-party:AMS:ARN:2026-07-01:oneway") is None   # the pre-party key is gone

    hit = asyncio.run(_csa(fp, "AMS", "ARN", day, adults=2))
    assert hit.from_cache and hit.flights[0].passengers == 2 and sorted(fp.calls) == [1, 2]

    # The fan-out hands the party down: a third size is a third question.
    fan = asyncio.run(cached_search_many([fp], ["AMS"], "ARN", day, adults=3))
    assert sorted(fp.calls) == [1, 2, 3] and [f.passengers for f in fan.flights] == [3]
