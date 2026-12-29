"""Integration tests for enrichment, filters, and the /api/search flow.

These run fully offline. An autouse fixture forces mock mode regardless of
what API keys are in the environment, so the suite never makes a live call —
fast, deterministic, and safe to run anywhere.
"""
import os
import pytest
from datetime import datetime
from fastapi.testclient import TestClient

from app import config
from app.enrichment import passes_filters, true_cost
from app.main import app
from app.schemas import Airport, FlightOption, Leg, ReachableAirport, SearchFilters

client = TestClient(app)


@pytest.fixture(autouse=True)
def force_mock_providers(monkeypatch):
    """Make flight AND geo lookups use mock providers, never a live API.

    flight_providers() is @lru_cache'd, so we must (1) remove any real keys
    from the environment and (2) clear the cache both before and after, so a
    cached live-provider tuple can't leak in or out of these tests.
    """
    monkeypatch.delenv("DUFFEL_API_KEY", raising=False)
    monkeypatch.delenv("KIWI_API_KEY", raising=False)
    monkeypatch.delenv("ORS_API_KEY", raising=False)
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()
    yield
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()


def leg(**over):
    base = dict(origin="EIN", destination="ARN",
        departure=datetime(2026,7,1,6,30), arrival=datetime(2026,7,1,8,40),
        duration_minutes=130, stops=0)
    base.update(over); return Leg(**base)


def flight(**over):
    """One-way fixture. Leg-level overrides (departure, arrival, stops)
    route to the single leg; trip-level ones stay on the option."""
    leg_keys = {"departure", "arrival", "duration_minutes", "stops", "via"}
    leg_over = {k: v for k, v in over.items() if k in leg_keys}
    opt_over = {k: v for k, v in over.items() if k not in leg_keys}
    base = dict(id="t1", origin="EIN", destination="ARN", airline_code="FR",
        airline_name="Ryanair", legs=[leg(**leg_over)],
        price_eur=79.0, bag_included=False, bag_fee_eur=55.0)
    base.update(opt_over); return FlightOption(**base)


def round_trip(**over):
    """Round-trip fixture: EIN->ARN out on 1 July, back on 5 July."""
    base = dict(id="rt1", origin="EIN", destination="ARN", airline_code="FR",
        airline_name="Ryanair",
        legs=[
            leg(),
            leg(origin="ARN", destination="EIN",
                departure=datetime(2026,7,5,17,0), arrival=datetime(2026,7,5,19,10)),
        ],
        price_eur=145.0, bag_included=False, bag_fee_eur=55.0)
    base.update(over); return FlightOption(**base)

def reachable():
    ap = Airport(iata="EIN", name="Eindhoven", city="Eindhoven", country="NL", lat=51.45, lon=5.37,
        buffer_minutes=120, parking_eur_day=8.5)
    return ReachableAirport(airport=ap, drive_minutes=75, drive_km=125)

def test_bag_toggle_changes_cost_not_visibility():
    f, r = flight(), reachable()
    wb = true_cost(f,r,4,True); wo = true_cost(f,r,4,False)
    assert wb.bag_eur == 55.0 and wo.bag_eur == 0.0 and wb.total_eur - wo.total_eur == 55.0
    assert passes_filters(f, SearchFilters(include_bag=True))

def test_true_cost_composition():
    cost = true_cost(flight(), reachable(), 4, True)
    assert cost.parking_eur == 34.0 and cost.fuel_eur == 32.5
    assert cost.total_eur == 79 + 55 + 34 + 32.5

def test_arrive_before_rejects_next_day_arrival():
    """The overnight bug: a red-eye arriving 00:30 NEXT DAY must fail an
    'arrive before 21:00' filter, even though 00:30 < 21:00 on the clock."""
    red_eye = flight(
        departure=datetime(2026,7,1,22,30),
        arrival=datetime(2026,7,2,0,30),      # next day
    )
    assert not passes_filters(red_eye, SearchFilters(arrive_before="21:00"))

def test_arrive_before_same_day_still_works():
    early = flight(departure=datetime(2026,7,1,6,30), arrival=datetime(2026,7,1,8,40))
    assert passes_filters(early, SearchFilters(arrive_before="21:00"))
    late = flight(departure=datetime(2026,7,1,18,0), arrival=datetime(2026,7,1,21,30))
    assert not passes_filters(late, SearchFilters(arrive_before="21:00"))

def test_filters_are_dealbreakers():
    assert not passes_filters(flight(stops=1), SearchFilters(direct_only=True))
    assert not passes_filters(flight(), SearchFilters(min_comfort=3.0))
    assert not passes_filters(flight(), SearchFilters(exclude_low_cost=True))
    # depart_after is "leave home after"; with no drive and no buffer passed
    # (the defaults) the leave-home time IS the 06:30 take-off.
    assert not passes_filters(flight(), SearchFilters(depart_after="07:00"))
    assert passes_filters(flight(), SearchFilters(depart_after="06:00"))

def test_search_endpoint_full_flow():
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-07-01","trip_days":4}
    r = client.post("/api/search", json=payload); assert r.status_code == 200
    data = r.json()
    assert data["provider"] == "mock"   # fixture forces mock, no live call
    assert len(data["results"]) > 0
    assert [x["score"] for x in data["results"]] == sorted([x["score"] for x in data["results"]], reverse=True)
    first = data["results"][0]
    assert {"ticket_eur","bag_eur","parking_eur","fuel_eur","total_eur"} <= set(first["cost"])
    assert {"cost","time","comfort","directness"} <= set(first["breakdown"])
    assert data["failed_airports"] == []   # mock provider never fails
    assert first["flight"]["source"] == "mock"   # results carry attribution
    assert data["drive_times_estimated"] is True    # mock geo IS the estimator: say so

class ExplodingGeo:
    """A geo provider whose every call fails — simulates ORS being down,
    rate-limited, or the network being gone. Unique ``name`` keeps its cache
    key distinct, so cached_drive_times can never serve it a stale hit."""
    name = "exploding-geo"

    async def drive_times(self, lat, lon, airports):
        raise RuntimeError("boom: geo API down")

    async def geocode(self, query, limit=5):
        raise RuntimeError("boom: geo API down")

    async def reverse_geocode(self, lat, lon):
        raise RuntimeError("boom: geo API down")


def test_search_survives_geo_provider_failure(monkeypatch, caplog):
    """The parachute test: when the drive-time lookup explodes, /api/search
    must still answer — haversine estimates instead of a 500 — and must
    honestly flag the estimates via drive_times_estimated."""
    monkeypatch.setattr("app.main.geo_provider", lambda: ExplodingGeo())
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-07-01","trip_days":4}
    with caplog.at_level("ERROR", logger="radius.geo"):
        r = client.post("/api/search", json=payload)
    assert r.status_code == 200
    data = r.json()
    assert data["drive_times_estimated"] is True
    assert len(data["airports_in_radius"]) > 0   # fallback produced real reach data
    assert len(data["results"]) > 0              # ...and flights still flowed through
    assert "falling back" in caplog.text         # the failure is loud in the log, not silent


def test_filters_report_hidden_count():
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN","departure_date":"2026-07-01"}
    op = client.post("/api/search", json={**payload,"filters":{}}).json()
    fil = client.post("/api/search", json={**payload,"filters":{"exclude_low_cost":True,"direct_only":True}}).json()
    assert fil["hidden_by_filters"] == len(op["results"]) - len(fil["results"])


def test_invalid_destination_is_rejected_not_silent():
    """A malformed IATA code must 422 with a clear message, not return an
    empty result set that looks like 'no flights'."""
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,
        "destination":"A1!","departure_date":"2026-07-01"}
    r = client.post("/api/search", json=payload)
    assert r.status_code == 422


# ---------- round trips ----------

from app.enrichment import door_to_door_minutes, parking_days, trip_directness


def test_round_trip_parking_uses_real_dates():
    rt = round_trip()          # out 1 July, back 5 July -> car parked 5 days
    assert parking_days(rt, fallback_days=99) == 5
    cost = true_cost(rt, reachable(), trip_days=99, include_bag=False)
    assert cost.parking_eur == 8.5 * 5   # the 99-day estimate is ignored

def test_one_way_parking_keeps_the_estimate():
    assert parking_days(flight(), fallback_days=4) == 4

def test_round_trip_door_to_door_covers_both_legs():
    ow, rt, r = flight(), round_trip(), reachable()
    one = door_to_door_minutes(ow, r)               # 75 + 120 + 130
    both = door_to_door_minutes(rt, r)              # + 120 + 130 + 75
    assert one == 75 + 120 + 130
    assert both == one + 120 + 130 + 75

def test_trip_directness_averages_legs():
    mixed = round_trip()
    mixed.legs[1] = leg(origin="ARN", destination="EIN", stops=1,
        departure=datetime(2026,7,5,17,0), arrival=datetime(2026,7,5,21,40),
        duration_minutes=280)
    assert trip_directness(round_trip()) == 1.0          # direct both ways
    assert trip_directness(mixed) == (1.0 + 0.4) / 2     # direct out, 1 stop back

def test_home_by_filter_on_return_leg():
    late_home = round_trip()
    late_home.legs[1] = leg(origin="ARN", destination="EIN",
        departure=datetime(2026,7,5,22,30), arrival=datetime(2026,7,6,0,40))
    assert not passes_filters(late_home, SearchFilters(return_arrive_before="21:00"))
    assert passes_filters(round_trip(), SearchFilters(return_arrive_before="21:00"))
    # One-way trips ignore the return filter entirely.
    assert passes_filters(flight(), SearchFilters(return_arrive_before="21:00"))

def test_direct_only_judges_every_leg():
    sneaky = round_trip()
    sneaky.legs[1] = leg(origin="ARN", destination="EIN", stops=1,
        departure=datetime(2026,7,5,17,0), arrival=datetime(2026,7,5,21,40))
    assert not passes_filters(sneaky, SearchFilters(direct_only=True))

def test_round_trip_endpoint_full_flow():
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-09-01","return_date":"2026-09-05"}
    r = client.post("/api/search", json=payload)
    assert r.status_code == 200
    data = r.json()
    assert len(data["results"]) > 0
    for res in data["results"]:
        assert len(res["flight"]["legs"]) == 2
        out, ret = res["flight"]["legs"]
        assert out["origin"] == res["flight"]["origin"]
        assert ret["destination"] == res["flight"]["origin"]   # car retrieved

def test_return_before_departure_is_rejected():
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-09-05","return_date":"2026-09-01"}
    assert client.post("/api/search", json=payload).status_code == 422


def test_parking_toggle_zeroes_parking_in_both_modes():
    """Dropped off = no car at the airport, whatever the trip shape."""
    ow = true_cost(flight(), reachable(), trip_days=4, include_bag=False, include_parking=False)
    rt = true_cost(round_trip(), reachable(), trip_days=4, include_bag=False, include_parking=False)
    assert ow.parking_eur == 0.0 and rt.parking_eur == 0.0
    # And the totals differ from the parked equivalents by exactly the parking.
    parked = true_cost(round_trip(), reachable(), trip_days=4, include_bag=False)
    assert parked.total_eur - rt.total_eur == parked.parking_eur

def test_parking_toggle_via_endpoint_round_trip():
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-09-01","return_date":"2026-09-05",
        "filters":{"include_parking": False}}
    r = client.post("/api/search", json=payload)
    assert r.status_code == 200
    results = r.json()["results"]
    assert len(results) > 0
    assert all(res["cost"]["parking_eur"] == 0.0 for res in results)


# ---------- input validation: 422 at the door, never a 500 inside ----------

@pytest.mark.parametrize("field,value", [
    ("depart_after", "abc"),
    ("depart_after", "25:99"),
    ("arrive_before", "7"),
    ("return_arrive_before", "9:00"),   # HH:MM means zero-padded
])
def test_malformed_time_filter_is_rejected_not_crashed(field, value):
    """The time filters used to reach _hhmm() unchecked: 'abc' raised deep
    in the filter code (a 500), '25:99' silently hid every flight (a 200
    with nothing in it). Both are now a 422 naming the field."""
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-07-01","filters":{field: value}}
    r = client.post("/api/search", json=payload)
    assert r.status_code == 422
    assert field in r.text

def test_well_formed_time_filters_still_pass():
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-07-01",
        "filters":{"depart_after":"06:00","arrive_before":"23:59","return_arrive_before":"00:00"}}
    assert client.post("/api/search", json=payload).status_code == 200

@pytest.mark.parametrize("lat,lon", [(999, 6.9), (52.3, -200), (-90.5, 0)])
def test_out_of_range_coordinates_are_rejected(lat, lon):
    payload = {"lat":lat,"lon":lon,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-07-01"}
    assert client.post("/api/search", json=payload).status_code == 422


# ---------- review batch A ----------

def test_configured_estimator_flags_estimates_and_live_geo_does_not(monkeypatch):
    """drive_times_estimated is about WHERE the numbers came from, not about
    whether something failed: the haversine estimator as the configured
    provider (no ORS key) is an estimate too. A working non-estimator
    provider clears the flag."""
    from app.geo.mock import HaversineEstimator
    assert isinstance(config.geo_provider(), HaversineEstimator)   # fixture: no key
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-07-01"}
    assert client.post("/api/search", json=payload).json()["drive_times_estimated"] is True

    class LiveLikeGeo:
        """Not the estimator; answers like a road-network provider would."""
        name = "live-like-geo"
        async def drive_times(self, lat, lon, airports):
            return await HaversineEstimator().drive_times(lat, lon, airports)
        async def geocode(self, q, limit=5): return []
        async def reverse_geocode(self, lat, lon): return None
    monkeypatch.setattr("app.main.geo_provider", lambda: LiveLikeGeo())
    assert client.post("/api/search", json=payload).json()["drive_times_estimated"] is False


@pytest.mark.parametrize("bad", ["1e400", "NaN", "-Infinity"])
def test_non_finite_weight_is_422_not_null_scores(bad):
    """inf slipped past scoring's >= 0 guard and yielded a 200 full of null
    scores. It is a 422 now — and a real one: the error body echoes the
    offending input, which FastAPI could not serialize (a 500) until the
    validation handler rendered non-finite floats as strings."""
    raw = ('{"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",'
           '"departure_date":"2026-07-01","weights":{"cost":' + bad + '}}')
    r = client.post("/api/search", content=raw, headers={"content-type": "application/json"})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert any("weights" in [str(x) for x in e["loc"]] for e in detail)


@pytest.mark.parametrize("bad", ["1e307", "-1", "1001"])
def test_out_of_range_weight_is_422(bad):
    """Review #4: 1e307 is finite, passed allow_inf_nan=False, and overflowed
    to inf inside scoring — a 200 full of null scores again. Weights are
    bounded 0..1000 now; a negative or oversized one is a 422."""
    raw = ('{"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",'
           '"departure_date":"2026-07-01","weights":{"cost":' + bad + '}}')
    r = client.post("/api/search", content=raw, headers={"content-type": "application/json"})
    assert r.status_code == 422
    assert any("weights" in [str(x) for x in e["loc"]] for e in r.json()["detail"])
    ok = client.post("/api/search", json={"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-07-01","weights":{"cost":1000,"time":0}})
    assert ok.status_code == 200 and all(isinstance(x["score"], float) for x in ok.json()["results"])


def test_infinite_coordinate_is_a_real_422_now():
    """Same serialization trap, different field (flagged last batch)."""
    raw = ('{"lat":1e400,"lon":6.9291,"radius_minutes":120,'
           '"destination":"ARN","departure_date":"2026-07-01"}')
    r = client.post("/api/search", content=raw, headers={"content-type": "application/json"})
    assert r.status_code == 422 and "lat" in r.text


def test_parking_days_counts_the_landing_day_of_a_red_eye_return():
    """Out day 1 10:00; back departs day 2 22:30 and LANDS day 3 00:30. The
    car is collected on day 3, so it sat three calendar days — the old
    departure-date maths said two."""
    rt = round_trip()
    rt.legs[1] = leg(origin="ARN", destination="EIN",
        departure=datetime(2026,7,2,22,30), arrival=datetime(2026,7,3,0,30))
    assert parking_days(rt, fallback_days=99) == 3


def test_home_by_counts_the_drive_from_the_airport():
    """Same 19:30 landing, 'home by 20:00': passes from a 20-minute airport,
    fails from a 90-minute one. Home is the front door, not the gate."""
    rt = round_trip()
    rt.legs[1] = leg(origin="ARN", destination="EIN",
        departure=datetime(2026,7,5,17,0), arrival=datetime(2026,7,5,19,30))
    f = SearchFilters(return_arrive_before="20:00")
    assert passes_filters(rt, f, home_drive_minutes=20)
    assert not passes_filters(rt, f, home_drive_minutes=90)
    assert passes_filters(rt, f)                          # default: landing time, as before
    # The outbound filters ignore the drive entirely.
    assert passes_filters(flight(), SearchFilters(arrive_before="08:45"), home_drive_minutes=600)


def test_search_passes_each_airports_own_drive_to_the_home_by_filter(monkeypatch):
    """Wiring proof: the endpoint hands passes_filters the drive time of the
    flight's own origin airport — and every airport's, not just one."""
    import app.main as m
    seen = {}
    real = m.passes_filters
    def spy(fl, filters, home_drive_minutes=0, home_buffer_minutes=0):
        seen[fl.origin] = home_drive_minutes
        return real(fl, filters, home_drive_minutes=home_drive_minutes,
                    home_buffer_minutes=home_buffer_minutes)
    monkeypatch.setattr(m, "passes_filters", spy)
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-09-01","return_date":"2026-09-05",
        "filters":{"return_arrive_before":"23:00"}}
    data = client.post("/api/search", json=payload).json()
    drives = {r["airport"]["iata"]: r["drive_minutes"] for r in data["airports_in_radius"]}
    assert len(seen) > 1
    assert all(seen[iata] == drives[iata] for iata in seen)


# ---------- review batch B: honest baggage cost ----------

def test_true_cost_bag_is_tri_state():
    r = reachable()
    known = true_cost(flight(bag_fee_eur=55.0), r, 4, include_bag=True)
    assert (known.bag_eur, known.bag_unknown) == (55.0, False)
    included = true_cost(flight(bag_included=True, bag_fee_eur=0.0), r, 4, include_bag=True)
    assert (included.bag_eur, included.bag_unknown) == (0.0, False)
    unknown = true_cost(flight(bag_fee_eur=None), r, 4, include_bag=True)
    assert (unknown.bag_eur, unknown.bag_unknown) == (None, True)
    assert unknown.total_eur == included.total_eur          # the total EXCLUDES the unknown bag
    assert unknown.total_eur == known.total_eur - 55.0
    # Not wanting a bag makes "unknown" irrelevant: no flag, no term.
    off = true_cost(flight(bag_fee_eur=None), r, 4, include_bag=False)
    assert (off.bag_eur, off.bag_unknown) == (0.0, False)


def test_search_scores_a_mix_of_known_and_unknown_bags(monkeypatch):
    """End to end: a provider whose fares mix included / priced / unknown
    bags. Every result scores on its known cost, unknown ones are flagged,
    and None serializes as JSON null rather than breaking the response."""
    class MixedBags:
        name = "mixed-bags"
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            def mk(i, price, included, fee):
                return FlightOption(id=f"{origin}-{i}", origin=origin, destination=destination,
                    airline_code="KL", airline_name="KLM",
                    legs=[Leg(origin=origin, destination=destination,
                              departure=datetime(2026,7,1,6+i,0), arrival=datetime(2026,7,1,8+i,0),
                              duration_minutes=120, stops=0)],
                    price_eur=price, bag_included=included, bag_fee_eur=fee, source="test")
            return [mk(0, 150.0, True, 0.0), mk(1, 100.0, False, 40.0), mk(2, 90.0, False, None)]

    monkeypatch.setattr("app.main.flight_providers", lambda: (MixedBags(),))
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-07-01","filters":{"include_bag": True}}
    r = client.post("/api/search", json=payload)
    assert r.status_code == 200
    by_suffix = {res["flight"]["id"].rsplit("-", 1)[1]: res for res in r.json()["results"]
                 if res["flight"]["origin"] == "FMO"}
    assert by_suffix["0"]["cost"]["bag_eur"] == 0.0 and by_suffix["0"]["cost"]["bag_unknown"] is False
    assert by_suffix["1"]["cost"]["bag_eur"] == 40.0 and by_suffix["1"]["cost"]["bag_unknown"] is False
    assert by_suffix["2"]["cost"]["bag_eur"] is None and by_suffix["2"]["cost"]["bag_unknown"] is True
    assert by_suffix["2"]["cost"]["total_eur"] == by_suffix["2"]["cost"]["ticket_eur"] \
        + by_suffix["2"]["cost"]["parking_eur"] + by_suffix["2"]["cost"]["fuel_eur"]
    assert all(isinstance(res["score"], float) for res in by_suffix.values())
    # Bag toggle off: nothing is unknown any more.
    off = client.post("/api/search", json={**payload, "filters": {"include_bag": False}}).json()
    assert not any(res["cost"]["bag_unknown"] for res in off["results"])


# ---------- change-set D: the UI says what it means ----------

def test_leave_home_after_counts_the_drive_and_the_buffer():
    """depart_after means "leave home after". The same 09:00 take-off, filter
    06:30: from a 20-minute airport with a 60-minute buffer you leave at
    07:40 (passes); from a 90-minute airport with a 90-minute buffer you
    leave at 06:00 (fails). Take-off time alone would pass both."""
    nine = flight(departure=datetime(2026,7,1,9,0), arrival=datetime(2026,7,1,11,10))
    f = SearchFilters(depart_after="06:30")
    assert passes_filters(nine, f, home_drive_minutes=20, home_buffer_minutes=60)
    assert not passes_filters(nine, f, home_drive_minutes=90, home_buffer_minutes=90)
    assert passes_filters(nine, f)                          # default: take-off time, as before
    # Anchored to the outbound date: a 00:30 red-eye you'd leave for at
    # 21:30 the evening before fails a 06:00 filter even though 21:30 > 06:00.
    red_eye = flight(departure=datetime(2026,7,2,0,30), arrival=datetime(2026,7,2,2,40))
    assert not passes_filters(red_eye, SearchFilters(depart_after="06:00"),
                              home_drive_minutes=90, home_buffer_minutes=90)
    # The return-leg filter is untouched by the buffer.
    assert passes_filters(round_trip(), SearchFilters(return_arrive_before="21:00"),
                          home_drive_minutes=20, home_buffer_minutes=600)


def test_search_passes_each_airports_own_drive_and_buffer_to_leave_home_after(monkeypatch):
    """Wiring proof: with depart_after set, the endpoint hands passes_filters
    the drive time AND the check-in buffer of the flight's own origin
    airport — every airport's, not one shared value."""
    import app.main as m
    seen = {}
    real = m.passes_filters
    def spy(fl, filters, home_drive_minutes=0, home_buffer_minutes=0):
        seen[fl.origin] = (home_drive_minutes, home_buffer_minutes)
        return real(fl, filters, home_drive_minutes=home_drive_minutes,
                    home_buffer_minutes=home_buffer_minutes)
    monkeypatch.setattr(m, "passes_filters", spy)
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN",
        "departure_date":"2026-09-01","filters":{"depart_after":"05:00"}}
    data = client.post("/api/search", json=payload).json()
    expected = {r["airport"]["iata"]: (r["drive_minutes"], r["airport"]["buffer_minutes"])
                for r in data["airports_in_radius"]}
    assert len(seen) > 1
    assert len({b for _, b in seen.values()}) > 1, "the fixture must span more than one buffer"
    assert all(seen[iata] == expected[iata] for iata in seen)


# ---------- batch C: live within the provider's search quota ----------

def test_search_reports_quota_limited_airports_nearest_first(monkeypatch, caplog):
    """A quota-bound provider with one token left: the nearest airport is
    searched, the rest come back in rate_limited with one reset figure —
    not in failed_airports, and without a provider call — and the served
    airport's flights still show. Logged at WARNING so it reaches the host."""
    from app.flights.quota import SearchQuota

    class FakeClock:
        t = 1000.0
        def now(self): return self.t
        async def sleep(self, s): self.t += s

    clock = FakeClock()
    class QuotaBoundProvider:
        name = "quota-bound"
        def __init__(self):
            self.search_quota = SearchQuota(limit=1, clock=clock.now, sleep=clock.sleep, name="fake")
            self.calls = []
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            self.calls.append(origin)
            return [FlightOption(id=f"{origin}-1", origin=origin, destination=destination,
                airline_code="KL", airline_name="KLM",
                legs=[Leg(origin=origin, destination=destination,
                          departure=datetime(2026,7,1,7,0), arrival=datetime(2026,7,1,9,0),
                          duration_minutes=120, stops=0)],
                price_eur=120.0, bag_included=True, bag_fee_eur=0.0, source="test")]

    fp = QuotaBoundProvider()
    monkeypatch.setattr("app.main.flight_providers", lambda: (fp,))
    from app import cache as cache_mod
    cache_mod._cache = None
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":120,"destination":"ARN","departure_date":"2026-07-01"}
    with caplog.at_level("WARNING", logger="radius.flights"):
        r = client.post("/api/search", json=payload)
    assert r.status_code == 200
    data = r.json()
    nearest = data["airports_in_radius"][0]["airport"]["iata"]
    assert fp.calls == [nearest]                                       # one token: the nearest airport
    others = [a["airport"]["iata"] for a in data["airports_in_radius"][1:]]
    assert data["rate_limited"] == sorted(others)
    assert data["rate_limit_reset_seconds"] == 60
    assert data["failed_airports"] == []
    assert {res["flight"]["origin"] for res in data["results"]} == {nearest}
    assert "search quota reached for %d airports" % len(others) in caplog.text
    assert "reset in 60s" in caplog.text
    # The served airport says when its fares were fetched; the unserved ones don't.
    assert data["airports_in_radius"][0]["fetched_at"] is not None
    assert all(a["fetched_at"] is None for a in data["airports_in_radius"][1:])


# ---------- batch C4 (1b): a browser abort must reach the search ----------

import asyncio as _asyncio
import json as _json


async def _asgi_post(path, payload, disconnect=None, sent=None):
    """Drive the real ASGI app (middlewares included) through one request's
    lifecycle: the body, then — when ``disconnect`` is set — an
    http.disconnect, exactly as uvicorn delivers one when the browser aborts.
    Returns the ASGI messages the app sent; pass ``sent`` (a list) to read
    them even when the request never completes."""
    body = _json.dumps(payload).encode()
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "",
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode())],
        "client": ("127.0.0.1", 1234), "server": ("testserver", 80),
    }
    state = {"body_sent": False}

    async def receive():
        if not state["body_sent"]:
            state["body_sent"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        if disconnect is None:
            await _asyncio.Event().wait()          # a client that never goes away
        await disconnect.wait()
        return {"type": "http.disconnect"}

    sent = [] if sent is None else sent

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    return sent


class _ManualClock:
    """Only the test moves time; a sleeper polls until it has."""
    def __init__(self, t=1000.0): self.t = t
    def now(self): return self.t
    async def sleep(self, s):
        target = self.t + s
        while self.t < target:
            await _asyncio.sleep(0.001)


def _waiting_provider(clock):
    """A quota-bound provider whose only token is already spent, with the
    reset 10 s away by the fake clock — so a search WAITS for it (within the
    20 s deadline) and the disconnect can arrive mid-wait."""
    from app.flights.quota import SearchQuota

    class Provider:
        name = "waiting"
        def __init__(self):
            self.search_quota = SearchQuota(limit=1, clock=clock.now, sleep=clock.sleep, name="fake")
            self.calls = []
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            self.calls.append(origin)
            return [FlightOption(id=f"{origin}-1", origin=origin, destination=destination,
                airline_code="KL", airline_name="KLM",
                legs=[Leg(origin=origin, destination=destination,
                          departure=datetime(2026,7,1,7,0), arrival=datetime(2026,7,1,9,0),
                          duration_minutes=120, stops=0)],
                price_eur=120.0, bag_included=True, bag_fee_eur=0.0, source="test")]

    fp = Provider()
    q = fp.search_quota
    # Spend the one token at t=1000 (window resets at 1060), then stand at 1050.
    async def spend():
        async with q.dispatch():
            pass
    _asyncio.run(spend())
    clock.t = 1050.0
    return fp


ONE_AIRPORT = {"lat":52.3127,"lon":6.9291,"radius_minutes":65,"destination":"ARN","departure_date":"2026-07-01"}
KEY = "flights:waiting:FMO:ARN:2026-07-01:oneway:a1"


def test_browser_abort_cancels_the_search_and_spends_no_token(monkeypatch):
    """The browser aborts the request while the search is waiting for a
    quota token. The disconnect must reach the search task: the fan-out is
    cancelled, nobody is left waiting on the key, the provider is never
    called, and the token the window gets at the reset is still there."""
    from app import cache as cache_mod
    from app.cached_lookups import _waiters
    cache_mod._cache = None
    clock = _ManualClock()
    fp = _waiting_provider(clock)
    monkeypatch.setattr("app.main.flight_providers", lambda: (fp,))
    disconnect = _asyncio.Event()

    async def run():
        request = _asyncio.create_task(_asgi_post("/api/search", ONE_AIRPORT, disconnect))
        await _asyncio.sleep(0.1)                               # the search is waiting for its token
        assert _waiters.get(KEY, 0) == 1 and fp.calls == []
        disconnect.set()                                        # the browser went away
        await _asyncio.sleep(0.1)
        assert _waiters.get(KEY, 0) == 0, "the disconnect never reached the search"
        clock.t += 1.0                                          # the queued fetch wakes: nobody waiting -> drops out
        await _asyncio.sleep(0.05)
        sent = await _asyncio.wait_for(request, 1.0)            # the handler ended (the client is gone either way)
        return sent

    sent = _asyncio.run(run())
    assert fp.calls == []                                       # never sent
    clock.t = 1061.0
    assert fp.search_quota.remaining == 1                       # the reset's token is untouched
    assert sent and sent[0]["type"] == "http.response.start"


def test_coalesced_caller_survives_the_other_callers_abort(monkeypatch):
    """Two identical searches share one fetch. One browser aborts; the other
    still gets its result, and the provider is called exactly once."""
    from app import cache as cache_mod
    from app.cached_lookups import _waiters
    cache_mod._cache = None
    clock = _ManualClock()
    fp = _waiting_provider(clock)
    monkeypatch.setattr("app.main.flight_providers", lambda: (fp,))
    disconnect = _asyncio.Event()

    async def run():
        doomed = _asyncio.create_task(_asgi_post("/api/search", ONE_AIRPORT, disconnect))
        survivor = _asyncio.create_task(_asgi_post("/api/search", ONE_AIRPORT))
        await _asyncio.sleep(0.1)
        assert _waiters.get(KEY, 0) == 2
        disconnect.set()
        await _asyncio.sleep(0.1)
        assert _waiters.get(KEY, 0) == 1, "the abort should count one caller out, not both"
        clock.t = 1061.0                                        # the window resets: the shared fetch goes out
        sent = await _asyncio.wait_for(survivor, 2.0)
        await _asyncio.wait_for(doomed, 1.0)
        return sent

    sent = _asyncio.run(run())
    assert fp.calls == ["FMO"]                                  # once, for both
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 200
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    data = _json.loads(body)
    assert [r["flight"]["origin"] for r in data["results"]] == ["FMO"]


def test_search_reports_busy_airports_separately(monkeypatch):
    """C4 item 3 at the endpoint: with tokens to spare but one slow search
    holding the single connection slot past a short deadline, the other
    airports come back as busy_airports — not rate_limited (no countdown),
    not failed — and the served airport's flights show."""
    from app.flights.quota import SearchQuota
    import app.main as m
    import app.cached_lookups as cl

    class SlowProvider:
        name = "slow"
        def __init__(self):
            self.search_quota = SearchQuota(limit=10, burst=1, name="fake")
            self.calls = []
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            self.calls.append(origin)
            await _asyncio.sleep(0.3)
            return [FlightOption(id=f"{origin}-1", origin=origin, destination=destination,
                airline_code="KL", airline_name="KLM",
                legs=[Leg(origin=origin, destination=destination,
                          departure=datetime(2026,7,1,7,0), arrival=datetime(2026,7,1,9,0),
                          duration_minutes=120, stops=0)],
                price_eur=120.0, bag_included=True, bag_fee_eur=0.0, source="test")]

    fp = SlowProvider()
    monkeypatch.setattr("app.main.flight_providers", lambda: (fp,))
    real = cl.cached_search_many
    monkeypatch.setattr(m, "cached_search_many", lambda *a, **kw: real(*a, **{**kw, "deadline_s": 0.1}))
    from app import cache as cache_mod
    cache_mod._cache = None
    payload = {"lat":52.3127,"lon":6.9291,"radius_minutes":100,"destination":"ARN","departure_date":"2026-07-01"}
    r = client.post("/api/search", json=payload)
    assert r.status_code == 200
    data = r.json()
    nearest = data["airports_in_radius"][0]["airport"]["iata"]
    assert fp.calls == [nearest]
    others = sorted(a["airport"]["iata"] for a in data["airports_in_radius"][1:])
    assert data["busy_airports"] == others
    assert data["rate_limited"] == [] and data["rate_limit_reset_seconds"] == 0
    assert data["failed_airports"] == []
    assert {res["flight"]["origin"] for res in data["results"]} == {nearest}


# ---------- batch L (amendment F): the disconnect watcher never outlives its request ----------

WATCHER = "radius.search.disconnect-watch"


def _spy_on_watcher(monkeypatch):
    """Record the watcher task itself, so a test can assert it is done — and
    make it take a moment to wind down after cancellation, so "cancelled"
    and "cancelled AND awaited" are distinguishable: a handler that only
    cancels has already answered while the watcher is still finishing."""
    import app.main as m
    real = m._client_gone
    seen = []

    async def spy(request):
        seen.append(_asyncio.current_task())
        try:
            return await real(request)
        except _asyncio.CancelledError:
            await _asyncio.sleep(0.02)
            raise

    monkeypatch.setattr(m, "_client_gone", spy)
    return seen


def _pending_watchers():
    return [t for t in _asyncio.all_tasks() if t.get_name() == WATCHER]


def test_disconnect_watcher_is_awaited_on_normal_completion(monkeypatch):
    seen = _spy_on_watcher(monkeypatch)

    async def run():
        sent = await _asgi_post("/api/search", ONE_AIRPORT)          # a client that never goes away
        assert seen and seen[0].done() and seen[0].cancelled()       # cancelled AND finished
        assert _pending_watchers() == []
        return sent

    sent = _asyncio.run(run())
    assert sent[0]["type"] == "http.response.start" and sent[0]["status"] == 200


def test_disconnect_watcher_is_awaited_when_the_handler_errors(monkeypatch):
    seen = _spy_on_watcher(monkeypatch)

    def boom(*a, **kw):
        raise RuntimeError("scoring exploded")
    monkeypatch.setattr("app.main.score_options", boom)

    async def run():
        with pytest.raises(Exception) as info:                        # the 500 is re-raised by the stack
            await _asgi_post("/api/search", ONE_AIRPORT)
        assert "scoring exploded" in repr(info.value)
        assert seen and seen[0].done()
        assert _pending_watchers() == []

    _asyncio.run(run())


def test_disconnect_watcher_is_awaited_when_the_handler_is_cancelled(monkeypatch):
    """The server tears the handler down mid-search (shutdown, a timeout):
    the finally still cancels and awaits the watcher."""
    from app import cache as cache_mod
    cache_mod._cache = None
    seen = _spy_on_watcher(monkeypatch)
    clock = _ManualClock()
    fp = _waiting_provider(clock)
    monkeypatch.setattr("app.main.flight_providers", lambda: (fp,))

    async def run():
        request = _asyncio.create_task(_asgi_post("/api/search", ONE_AIRPORT))
        await _asyncio.sleep(0.1)                                     # waiting for its token; the watcher is up
        assert seen and not seen[0].done()
        request.cancel()
        with pytest.raises(_asyncio.CancelledError):
            await request
        assert seen[0].done()                                         # the watcher went with it
        assert _pending_watchers() == []

    _asyncio.run(run())


# ---------- batch L2: cancellation during cleanup, and the fan-out ----------

def _spy_on_fanout(monkeypatch):
    """Record each request's fan-out task — and make it take a moment to
    wind down after cancellation, like the watcher spy: a handler that only
    cancels its fan-out has already ended while the task is still finishing,
    and the middleware stack's own ticks would otherwise hide that."""
    import app.main as m
    real = m.cached_search_many
    fans = []

    async def spy(*a, **kw):
        fans.append(_asyncio.current_task())
        try:
            return await real(*a, **kw)
        except _asyncio.CancelledError:
            await _asyncio.sleep(0.02)
            raise

    monkeypatch.setattr(m, "cached_search_many", spy)
    return fans


def test_handler_cancelled_during_cleanup_ends_cancelled_not_answered(monkeypatch):
    """The fan-out has completed and the response is assembled; the handler
    is in its finally, awaiting the watcher, when the server cancels it.
    The suppressed await must not swallow that: the cleanup helper raises
    CancelledError, the request task ends cancelled, and no response start
    is ever sent."""
    import app.main as m
    cleanup_started = _asyncio.Event()
    seen = []
    real_gone = m._client_gone

    async def slow_watcher(request):
        seen.append(_asyncio.current_task())
        try:
            return await real_gone(request)
        except _asyncio.CancelledError:
            cleanup_started.set()                                    # the handler is in its finally now
            await _asyncio.sleep(0.05)
            raise
    monkeypatch.setattr(m, "_client_gone", slow_watcher)

    outcome = []
    real_stop = m._stop_watching

    async def observed_stop(gone):
        try:
            await real_stop(gone)
        except _asyncio.CancelledError:
            outcome.append("cancelled")
            raise
        outcome.append("returned")
    monkeypatch.setattr(m, "_stop_watching", observed_stop)

    async def run():
        sent = []
        request = _asyncio.create_task(_asgi_post("/api/search", ONE_AIRPORT, sent=sent))
        await _asyncio.wait_for(cleanup_started.wait(), 5)         # fan-out done, cleanup in progress
        request.cancel()
        with pytest.raises(_asyncio.CancelledError):
            await request
        assert seen[0].done()                                         # the watcher was done when the cancellation surfaced
        assert request.cancelled()
        assert outcome == ["cancelled"]                               # the helper re-raised, never returned
        assert not any(msg["type"] == "http.response.start" for msg in sent)

    _asyncio.run(run())


def test_handler_cancellation_cancels_the_fan_out_but_not_a_coalesced_caller(monkeypatch):
    """Two identical searches share one quota-waiting fetch. The first
    handler is cancelled mid-wait: by the time its cancellation surfaces
    its fan-out task is done (cancelled) and it is counted out of the key
    — the handler settled the fan-out inside its cleanup; the second
    caller still gets its result, the provider is called once, and nobody
    is left waiting."""
    from app import cache as cache_mod
    from app.cached_lookups import _waiters
    cache_mod._cache = None
    clock = _ManualClock()
    fp = _waiting_provider(clock)
    monkeypatch.setattr("app.main.flight_providers", lambda: (fp,))
    fans = _spy_on_fanout(monkeypatch)

    async def run():
        first = _asyncio.create_task(_asgi_post("/api/search", ONE_AIRPORT))
        second = _asyncio.create_task(_asgi_post("/api/search", ONE_AIRPORT))
        await _asyncio.sleep(0.1)                                     # both wait on the one fetch
        assert _waiters.get(KEY, 0) == 2 and len(fans) == 2
        first.cancel()
        with pytest.raises(_asyncio.CancelledError):
            await first
        assert fans[0].done() and fans[0].cancelled()                 # settled before the cancellation surfaced
        assert _waiters.get(KEY, 0) == 1, "the cancelled search should be counted out, the other not"
        assert not fans[1].done()                                     # the survivor's fan-out still waits
        clock.t = 1061.0                                              # the window resets: the shared fetch goes out
        sent = await _asyncio.wait_for(second, 2.0)
        assert _waiters.get(KEY, 0) == 0
        return sent

    sent = _asyncio.run(run())
    assert fp.calls == ["FMO"]                                        # once, for the survivor
    start = next(msg for msg in sent if msg["type"] == "http.response.start")
    assert start["status"] == 200
    body = b"".join(msg.get("body", b"") for msg in sent if msg["type"] == "http.response.body")
    assert [r["flight"]["origin"] for r in _json.loads(body)["results"]] == ["FMO"]


# ---------- Batch P: party size (adults) ----------

PARTY_PAYLOAD = {"lat": 52.3127, "lon": 6.9291, "radius_minutes": 120, "destination": "ARN",
                 "departure_date": "2026-07-01", "trip_days": 4}


def test_party_cost_counts_the_car_once_and_reports_per_person():
    """Ticket and bag are party figures; parking and fuel are ONE car's.
    Two adults pay exactly one adult's parking and fuel."""
    r = reachable()
    one = true_cost(flight(), r, 4, True)                                   # 79 + 55 + 34 + 32.5
    two = true_cost(flight(price_eur=149.0, bag_fee_eur=110.0, passengers=2), r, 4, True)
    assert (two.parking_eur, two.fuel_eur) == (one.parking_eur, one.fuel_eur) == (34.0, 32.5)
    assert two.total_eur == 149 + 110 + 34 + 32.5
    assert (two.passengers, two.per_person_eur) == (2, 162.75)              # 325.50 / 2
    assert (one.passengers, one.per_person_eur) == (1, one.total_eur)
    # Bag unknown: per person is of the KNOWN part, like the total.
    unknown = true_cost(flight(price_eur=149.0, bag_fee_eur=None, passengers=2), r, 4, True)
    assert unknown.bag_unknown and unknown.total_eur == 149 + 34 + 32.5
    assert unknown.per_person_eur == 107.75                                 # 215.50 / 2


def test_the_best_airport_can_change_with_the_party():
    """Party totals — not per-person fares — are what gets ranked. A costs
    €100 per adult with €80 of parking and fuel; B €150 per adult with €10.
    One adult: 180 vs 160, B wins. Two adults: 280 vs 310, A wins — the
    shared car costs are paid once while the tickets double."""
    from app.scoring import Scorable, score_options

    def reach(parking_day, km):
        ap = Airport(iata="EIN", name="x", city="x", country="NL", lat=51.45, lon=5.37,
                     buffer_minutes=120, parking_eur_day=parking_day)
        return ReachableAirport(airport=ap, drive_minutes=60, drive_km=km)

    near_cheap_fare = reach(13.5, 100)      # 4 days × 13.50 = 54 parking + 26 fuel = €80 on the ground
    far_dear_fare = reach(1.2, 20)          # 4.80 parking + 5.20 fuel = €10

    def ranking(adults):
        a = true_cost(flight(id="A", price_eur=100.0 * adults, bag_included=True, bag_fee_eur=0.0,
                             passengers=adults), near_cheap_fare, 4, True)
        b = true_cost(flight(id="B", price_eur=150.0 * adults, bag_included=True, bag_fee_eur=0.0,
                             passengers=adults), far_dear_fare, 4, True)
        scores = score_options(
            [Scorable(key=k, true_cost_eur=c.total_eur, door_to_door_minutes=300, comfort=3.0, directness=1.0)
             for k, c in (("A", a), ("B", b))],
            weights={"cost": 100, "time": 0, "comfort": 0, "directness": 0})
        return (a.total_eur, b.total_eur), max(scores, key=lambda k: scores[k][0])

    assert ranking(1) == ((180.0, 160.0), "B")
    assert ranking(2) == ((280.0, 310.0), "A")


class QuotedParty:
    """A provider whose party quotes are deliberately NOT linear: one adult
    €100, two adults €173. Anything downstream that multiplied a fare by
    the party (200, 346) or divided it would show."""
    name = "quoted-party"
    QUOTES = {1: 100.0, 2: 173.0}

    def __init__(self):
        self.asked: list[tuple[str, int]] = []

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.asked.append((origin, adults))
        return [FlightOption(
            id=f"{origin}-quoted", origin=origin, destination=destination,
            airline_code="KL", airline_name="KLM",
            legs=[Leg(origin=origin, destination=destination,
                      departure=datetime(2026, 7, 1, 8, 0), arrival=datetime(2026, 7, 1, 10, 0),
                      duration_minutes=120, stops=0)],
            price_eur=self.QUOTES[adults], bag_included=True, bag_fee_eur=0.0,
            source="test", passengers=adults)]


def test_a_quoted_party_fare_reaches_the_response_unmultiplied(monkeypatch):
    from app import cache as cache_mod
    cache_mod._cache = None
    fp = QuotedParty()
    monkeypatch.setattr("app.main.flight_providers", lambda: (fp,))

    two = client.post("/api/search", json={**PARTY_PAYLOAD, "adults": 2})
    assert two.status_code == 200
    data = two.json()
    n = len(data["airports_in_radius"])
    assert data["adults"] == 2 and len(data["results"]) == n > 1
    for res in data["results"]:
        assert res["cost"]["ticket_eur"] == 173.0            # the quote — not 200, not 346
        assert res["flight"]["passengers"] == res["cost"]["passengers"] == 2
        assert res["cost"]["per_person_eur"] == round(res["cost"]["total_eur"] / 2, 2)
    assert sorted(fp.asked) == sorted((r["airport"]["iata"], 2) for r in data["airports_in_radius"])  # one request per airport

    one = client.post("/api/search", json=PARTY_PAYLOAD).json()             # adults omitted = 1
    assert one["adults"] == 1
    assert all(res["cost"]["ticket_eur"] == 100.0 and res["cost"]["passengers"] == 1
               and res["cost"]["per_person_eur"] == res["cost"]["total_eur"] for res in one["results"])
    assert len(fp.asked) == 2 * n            # the one-adult search was NOT answered from the two-adult cache
    client.post("/api/search", json={**PARTY_PAYLOAD, "adults": 2})
    assert len(fp.asked) == 2 * n            # ...and each party hits its own entry afterwards


@pytest.mark.parametrize("bad", [0, 10, -1, 1.5, "two", None])
def test_adults_outside_one_to_nine_is_422(bad):
    r = client.post("/api/search", json={**PARTY_PAYLOAD, "adults": bad})
    assert r.status_code == 422
    assert any("adults" in (item.get("loc") or []) for item in r.json()["detail"])


@pytest.mark.parametrize("ok", [1, 9])
def test_adults_one_and_nine_are_accepted(ok):
    r = client.post("/api/search", json={**PARTY_PAYLOAD, "adults": ok})
    assert r.status_code == 200 and r.json()["adults"] == ok


def test_every_result_of_one_search_is_for_the_same_party():
    """Scoring normalises within one response; that is only meaningful if
    every option in it is for the same party."""
    data = client.post("/api/search", json={**PARTY_PAYLOAD, "adults": 3,
                                            "return_date": "2026-07-05"}).json()
    assert data["adults"] == 3 and data["results"]
    assert {(r["flight"]["passengers"], r["cost"]["passengers"]) for r in data["results"]} == {(3, 3)}
    # Empty radius: the party is still echoed.
    nowhere = client.post("/api/search", json={**PARTY_PAYLOAD, "lat": -60.0, "lon": -140.0, "adults": 4}).json()
    assert nowhere["results"] == [] and nowhere["adults"] == 4


def test_mock_party_is_the_one_adult_fare_per_adult():
    """adults=1 is exactly what the mock always returned; a party is each
    adult paying that fare and that bag fee (no invented discount)."""
    import asyncio
    from datetime import date
    from app.flights.mock import MockFlightProvider

    p = MockFlightProvider()
    for ret in (None, date(2026, 7, 5)):
        default = asyncio.run(p.search_airport("AMS", "ARN", date(2026, 7, 1), ret))
        one = asyncio.run(p.search_airport("AMS", "ARN", date(2026, 7, 1), ret, adults=1))
        two = asyncio.run(p.search_airport("AMS", "ARN", date(2026, 7, 1), ret, adults=2))
        assert default and one == default and all(f.passengers == 1 for f in one)
        assert [(f.id, f.price_eur, f.bag_fee_eur, f.passengers) for f in two] == \
               [(f.id, f.price_eur * 2, f.bag_fee_eur * 2, 2) for f in one]


# ---------- the destination is never an origin ----------
# From Amsterdam, with AMS as the destination, AMS is inside the radius. It
# must still be listed — it IS in reach — but never asked for flights to
# itself; the response says which airport was skipped, and when it was the
# only airport in reach the answer is an honest empty one, with no provider
# call at all.

AMSTERDAM = {"lat": 52.3676, "lon": 4.9041, "departure_date": "2026-07-01"}


class _RecordingProvider:
    name = "recording"

    def __init__(self):
        self.calls = []

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.calls.append((origin, destination))
        return [FlightOption(id=f"{origin}-{destination}", origin=origin, destination=destination,
                             airline_code="KL", airline_name="KLM",
                             legs=[Leg(origin=origin, destination=destination,
                                       departure=datetime(2026, 7, 1, 7, 0), arrival=datetime(2026, 7, 1, 9, 0),
                                       duration_minutes=120, stops=0)],
                             price_eur=120.0, bag_included=True, bag_fee_eur=0.0, source="test")]


def _recording(monkeypatch):
    fp = _RecordingProvider()
    monkeypatch.setattr("app.main.flight_providers", lambda: (fp,))
    from app import cache as cache_mod
    cache_mod._cache = None
    return fp


def test_the_destination_in_radius_is_listed_but_never_searched(monkeypatch):
    fp = _recording(monkeypatch)
    r = client.post("/api/search", json={**AMSTERDAM, "destination": "AMS", "radius_minutes": 120})
    assert r.status_code == 200
    data = r.json()
    in_radius = [a["airport"]["iata"] for a in data["airports_in_radius"]]
    assert "AMS" in in_radius and len(in_radius) > 1                  # listed: it is in reach
    assert "AMS" not in [o for o, _ in fp.calls]                       # never asked AMS -> AMS
    assert sorted(o for o, _ in fp.calls) == sorted(i for i in in_radius if i != "AMS")   # the others were
    assert data["skipped_destination"] == "AMS"
    assert data["results"] and all(x["from_airport"]["airport"]["iata"] != "AMS" for x in data["results"])
    ams = next(a for a in data["airports_in_radius"] if a["airport"]["iata"] == "AMS")
    assert ams["fetched_at"] is None                                   # nothing was fetched for it


def test_a_lower_case_destination_is_skipped_the_same(monkeypatch):
    fp = _recording(monkeypatch)
    r = client.post("/api/search", json={**AMSTERDAM, "destination": "ams", "radius_minutes": 120})
    assert r.status_code == 200
    assert "AMS" not in [o for o, _ in fp.calls]
    assert r.json()["skipped_destination"] == "AMS"


def test_the_only_airport_in_radius_being_the_destination_is_an_honest_empty_answer(monkeypatch):
    """Radius 30 from Amsterdam reaches AMS and nothing else (AMS is 19 min
    by the estimator; 15 would reach nothing at all)."""
    fp = _recording(monkeypatch)
    r = client.post("/api/search", json={**AMSTERDAM, "destination": "AMS", "radius_minutes": 30})
    assert r.status_code == 200
    data = r.json()
    assert [a["airport"]["iata"] for a in data["airports_in_radius"]] == ["AMS"]
    assert data["results"] == []
    assert data["skipped_destination"] == "AMS"
    assert fp.calls == []                                              # no provider call, no token spent
    assert data["failed_airports"] == [] and data["rate_limited"] == [] and data["busy_airports"] == []


def test_a_destination_out_of_radius_leaves_the_field_unset(monkeypatch):
    fp = _recording(monkeypatch)
    r = client.post("/api/search", json={**AMSTERDAM, "destination": "ARN", "radius_minutes": 120})
    assert r.status_code == 200
    assert r.json()["skipped_destination"] is None
    assert fp.calls                                                    # a normal fan-out
