"""Duffel adapter tests — mapping (against offers in Duffel's documented
shape, written for these tests: fictional carriers, invented ids, times and
prices) and the multi-provider fan-out. No network calls."""
import asyncio, json
from datetime import date, datetime
from app.flights.duffel import (
    offer_to_flight, offers_to_flights, _parse_iso_duration, _has_checked_bag, _party_bag_fee,
)
from app.flights.base import dedupe, search_many
from app.schemas import FlightOption, Leg

# A one-way offer with the checked bag included (FMO->ARN). The fields the
# adapter does not read (base_amount, tax_amount, fare_brand_name) are there
# to show it ignores them.
SAMPLE_INCLUDED_BAG = {
    "id": "off_sample_1", "total_amount": "72.18", "total_currency": "EUR",
    "base_amount": "60.93", "tax_amount": "11.25", "available_services": None,
    "owner": {"iata_code": "ZZ", "name": "Example Air"},
    "slices": [{"duration": "PT1H50M", "fare_brand_name": "Standard", "segments": [{
        "departing_at": "2026-07-29T20:15:00", "arriving_at": "2026-07-29T22:05:00",
        "marketing_carrier": {"iata_code": "ZZ", "name": "Example Air"},
        "destination": {"iata_code": "ARN"},
        "passengers": [{"baggages": [
            {"quantity": 1, "type": "checked"}, {"quantity": 1, "type": "carry_on"}
        ], "passenger_id": "pas_1"}],
    }]}],
}

# Carry-on only fare with a purchasable checked bag in available_services.
SAMPLE_NO_BAG = {
    "id": "off_sample_2", "total_amount": "41.60", "total_currency": "EUR",
    "owner": {"iata_code": "XZ", "name": "Sample Jet"},
    "available_services": [{
        "type": "baggage", "total_amount": "27.45", "total_currency": "EUR",
        "metadata": {"type": "checked", "maximum_weight_kg": 20},
    }],
    "slices": [{"duration": "PT2H05M", "segments": [{
        "id": "seg_1", "departing_at": "2026-07-29T06:20:00", "arriving_at": "2026-07-29T08:25:00",
        "marketing_carrier": {"iata_code": "XZ", "name": "Sample Jet"},
        "destination": {"iata_code": "ARN"},
        "passengers": [{"baggages": [{"quantity": 1, "type": "carry_on"}], "passenger_id": "pas_1"}],
    }]}],
}

def test_iso_duration_parsing():
    assert _parse_iso_duration("PT1H50M") == 110
    assert _parse_iso_duration("PT2H05M") == 125
    assert _parse_iso_duration("PT55M") == 55
    assert _parse_iso_duration("PT3H") == 180
    assert _parse_iso_duration(None) == 0
    assert _parse_iso_duration("garbage") == 0

def test_included_bag_offer_maps_correctly():
    f = offer_to_flight(SAMPLE_INCLUDED_BAG, "FMO", "ARN")
    assert f is not None
    assert f.airline_code == "ZZ" and f.airline_name == "Example Air"
    assert len(f.legs) == 1
    out = f.legs[0]
    assert out.stops == 0 and out.via == []
    assert out.duration_minutes == 110
    assert out.departure == datetime(2026,7,29,20,15) and out.arrival == datetime(2026,7,29,22,5)
    assert f.price_eur == 72.18
    assert f.bag_included is True
    assert f.bag_fee_eur == 0.0   # included -> no fee

def test_carry_on_only_offer_prices_the_bag():
    f = offer_to_flight(SAMPLE_NO_BAG, "NRN", "ARN")
    assert f.bag_included is False
    assert f.bag_fee_eur == 27.45   # pulled from available_services
    assert f.price_eur == 41.60


ROUND_TRIP_OFFER = {
    "id": "off_rt_1", "total_amount": "138.64", "total_currency": "EUR",
    "owner": {"iata_code": "ZZ", "name": "Example Air"},
    "available_services": None,
    "slices": [
        {"duration": "PT1H50M", "segments": [{
            "departing_at": "2026-09-01T08:25:00", "arriving_at": "2026-09-01T10:15:00",
            "origin": {"iata_code": "FMO"}, "destination": {"iata_code": "ARN"},
            "marketing_carrier": {"iata_code": "ZZ", "name": "Example Air"},
            "passengers": [{"baggages": [{"quantity": 1, "type": "checked"}]}],
        }]},
        {"duration": "PT2H05M", "segments": [{
            "departing_at": "2026-09-05T17:10:00", "arriving_at": "2026-09-05T19:15:00",
            "origin": {"iata_code": "ARN"}, "destination": {"iata_code": "FMO"},
            "marketing_carrier": {"iata_code": "ZZ", "name": "Example Air"},
            "passengers": [{"baggages": [{"quantity": 1, "type": "checked"}]}],
        }]},
    ],
}


def test_two_slice_offer_maps_to_two_legs():
    f = offer_to_flight(ROUND_TRIP_OFFER, "FMO", "ARN")
    assert f is not None and len(f.legs) == 2
    out, ret = f.legs
    assert (out.origin, out.destination) == ("FMO", "ARN")
    assert (ret.origin, ret.destination) == ("ARN", "FMO")   # car retrieved
    assert ret.departure == datetime(2026,9,5,17,10)
    assert f.price_eur == 138.64        # ONE price for the whole trip
    assert f.bag_included is True       # bag on every segment of every leg

def test_bag_missing_on_one_leg_means_not_included():
    lopsided = {**ROUND_TRIP_OFFER, "slices": [
        ROUND_TRIP_OFFER["slices"][0],
        {**ROUND_TRIP_OFFER["slices"][1], "segments": [{
            **ROUND_TRIP_OFFER["slices"][1]["segments"][0],
            "passengers": [{"baggages": [{"quantity": 1, "type": "carry_on"}]}],
        }]},
    ]}
    f = offer_to_flight(lopsided, "FMO", "ARN")
    assert f.bag_included is False

def test_bag_detection_helpers():
    seg_with = SAMPLE_INCLUDED_BAG["slices"][0]["segments"][0]
    seg_without = SAMPLE_NO_BAG["slices"][0]["segments"][0]
    assert _has_checked_bag(seg_with, None, True) is True      # a party of one: every entry is theirs
    assert _has_checked_bag(seg_without, None, True) is False

def test_party_bag_fee_is_unknown_when_no_services():
    """No services = no price, NOT a free bag. (This used to assert 0.0 —
    and with the offer-request never carrying services, every live fare
    was costed with a free bag. The one number the product exists to get
    right.)"""
    assert _party_bag_fee({**SAMPLE_NO_BAG, "available_services": None}) is None
    assert _party_bag_fee({**SAMPLE_NO_BAG, "available_services": []}) is None
    assert _party_bag_fee({"available_services": None}) is None   # no segments either

def test_malformed_offer_returns_none():
    assert offer_to_flight({"id": "x"}, "AMS", "ARN") is None
    assert offer_to_flight({"slices": [{"segments": []}]}, "AMS", "ARN") is None

# --- multi-provider aggregation ---
class FakeProvider:
    def __init__(self, name, by_origin): self.name = name; self._f = by_origin
    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        return self._f.get(origin, [])

def _mk(origin, code, price, dep_h):
    return FlightOption(id=f"{origin}{code}{price}", origin=origin, destination="ARN",
        airline_code=code, airline_name=code,
        legs=[Leg(origin=origin, destination="ARN",
                  departure=datetime(2026,7,1,dep_h,0),
                  arrival=datetime(2026,7,1,dep_h+2,0),
                  duration_minutes=120, stops=0)],
        price_eur=price, bag_included=True)

def test_two_providers_merge():
    p1 = FakeProvider("a", {"AMS": [_mk("AMS","KL",200,7)]})
    p2 = FakeProvider("b", {"DUS": [_mk("DUS","EW",110,8)]})
    res, failed = asyncio.run(search_many([p1,p2], ["AMS","DUS"], "ARN", date(2026,7,1)))
    assert {f.origin for f in res} == {"AMS","DUS"} and len(res) == 2
    assert failed == []

def test_duplicate_flight_keeps_cheaper():
    p1 = FakeProvider("a", {"AMS": [_mk("AMS","KL",200,7)]})
    p2 = FakeProvider("b", {"AMS": [_mk("AMS","KL",180,7)]})
    res, _ = asyncio.run(search_many([p1,p2], ["AMS"], "ARN", date(2026,7,1)))
    assert len(res) == 1 and res[0].price_eur == 180.0

def test_failing_provider_does_not_sink_search():
    class Boom:
        name = "boom"
        async def search_airport(self, *a, **kw): raise RuntimeError("down")
    good = FakeProvider("good", {"AMS": [_mk("AMS","KL",200,7)]})
    res, failed = asyncio.run(search_many([Boom(), good], ["AMS"], "ARN", date(2026,7,1)))
    # Another provider answered for AMS, so the airport is NOT failed
    assert len(res) == 1 and res[0].airline_code == "KL"
    assert failed == []

def _dup(price, *, included=False, fee=None, checked=True):
    """Same physical flight (AMS KL 07:00), different fare family. ``checked``
    = a provider was asked about the bag (the normal case after a search)."""
    f = _mk("AMS", "KL", price, 7)
    return f.model_copy(update={"id": f"AMSKL{price}{'i' if included else 'f'}{'c' if checked else 'u'}",
                                "bag_included": included, "bag_fee_eur": fee,
                                "bag_fee_checked": checked})

def test_dedupe_keeps_cheapest_all_in_not_cheapest_ticket():
    """€100 + €60 bag vs €130 included: the €130 fare is cheaper all-in and
    must survive. Bag toggle off: the €100 ticket wins, as before."""
    a, b = _dup(100, fee=60.0), _dup(130, included=True)
    assert dedupe([a, b], include_bag=True) == [b]
    assert dedupe([b, a], include_bag=True) == [b]     # order-independent
    assert dedupe([a, b], include_bag=False) == [a]

def test_dedupe_known_or_included_bag_beats_looked_up_unknown():
    """After the lookup, unknown means no checked-bag price is available
    through our data — the airline may still sell one, but we can't cost
    it. A fare with a known or included bag wins regardless of ticket."""
    unknown, included = _dup(100, fee=None), _dup(130, included=True)
    assert dedupe([unknown, included]) == [included]
    assert dedupe([included, unknown]) == [included]     # order-independent
    known = _dup(125, fee=20.0)                          # €145 all-in, still beats unknown
    assert dedupe([unknown, known]) == [known]
    # Only unknowns in the group: cheapest ticket.
    u2 = _dup(120, fee=None)
    assert dedupe([u2, unknown]) == [unknown]
    # Toggle off: unknown is irrelevant, cheapest ticket wins.
    assert dedupe([unknown, included], include_bag=False) == [unknown]


def test_dedupe_unknown_bag_never_beats_a_priced_or_included_sibling():
    """Review #4: a never-asked fare used to compete on its ticket alone and
    hide a fully priced sibling (Light €110 "+ bag ?" beat a confirmed
    Basic €121 all-in). Now an unknown bag loses to ANY known all-in,
    asked or not — the aggregator refreshes every sibling that could still
    win before this collapse, so what reaches dedupe unknown stays behind
    the sure thing. Unknown wins only when the whole group is unknown
    (cheapest ticket). Toggle off: cheapest ticket, as ever."""
    unasked, included = _dup(100, fee=None, checked=False), _dup(130, included=True)
    assert dedupe([unasked, included]) == [included]
    assert dedupe([included, unasked]) == [included]              # order-independent
    priced = _dup(100, fee=21.0)                                  # the €121 confirmed option
    light = _dup(110, fee=None, checked=False)                    # never asked
    assert dedupe([priced, light, included]) == [priced]          # the reviewer's table keeps €121
    asked = _dup(90, fee=None, checked=True)                      # asked: no price available
    assert dedupe([asked, light]) == [asked]                      # all unknown: cheapest ticket, asked or not
    cheaper_unknown = _dup(105, fee=None, checked=False)
    assert dedupe([light, cheaper_unknown]) == [cheaper_unknown]  # all unknown, never asked: cheapest ticket
    assert dedupe([unasked, included], include_bag=False) == [unasked]
    assert dedupe([priced, light, included], include_bag=False) == [priced]   # €100 ticket

def test_dedupe_all_in_tie_break_among_known():
    cheap_ticket, cheap_all_in = _dup(100, fee=10.0), _dup(105, included=True)   # 110 vs 105
    assert dedupe([cheap_ticket, cheap_all_in]) == [cheap_all_in]

def test_airport_reported_failed_when_no_provider_answers():
    class Boom:
        name = "boom"
        async def search_airport(self, *a, **kw): raise RuntimeError("down")
    good = FakeProvider("good", {"AMS": [_mk("AMS","KL",200,7)]})
    # good has nothing for DUS but succeeds (empty list) -> DUS answered, not failed
    res, failed = asyncio.run(search_many([Boom(), good], ["AMS","DUS"], "ARN", date(2026,7,1)))
    assert failed == []
    # Only the failing provider covers -> failure surfaces
    res2, failed2 = asyncio.run(search_many([Boom()], ["AMS","DUS"], "ARN", date(2026,7,1)))
    assert res2 == [] and failed2 == ["AMS", "DUS"]

def test_ticket_amount_must_be_present_finite_and_positive(caplog):
    """Review #4: a MISSING total_amount became a €0 ticket that would win
    every ranking, and "NaN" / "-100" parsed without complaint. Each is now
    a malformed offer: skipped with the per-offer WARNING, never priced."""
    import logging
    import pytest
    from app.flights.duffel import _offer_price
    for bad in ("NaN", "-100", "0", "0.00", "Infinity", "-Infinity", "abc", None):
        with pytest.raises((ValueError, TypeError)):
            _offer_price({**SAMPLE_NO_BAG, "total_amount": bad})
    with pytest.raises(ValueError):
        _offer_price({k: v for k, v in SAMPLE_NO_BAG.items() if k != "total_amount"})   # missing
    assert _offer_price({**SAMPLE_NO_BAG, "total_amount": "0.01"}) == 0.01
    offers = [
        {**SAMPLE_NO_BAG, "id": "off_nan", "total_amount": "NaN"},
        {**SAMPLE_NO_BAG, "id": "off_neg", "total_amount": "-100"},
        {**SAMPLE_NO_BAG, "id": "off_zero", "total_amount": "0"},
        {**SAMPLE_NO_BAG, "id": "off_inf", "total_amount": "Infinity"},
        {k: v for k, v in {**SAMPLE_NO_BAG, "id": "off_missing"}.items() if k != "total_amount"},
        SAMPLE_NO_BAG,
    ]
    with caplog.at_level("WARNING", logger="radius.flights"):
        got = offers_to_flights(offers, "NRN", "ARN")
    assert [f.id for f in got] == ["off_sample_2"]
    skipped = [r for r in caplog.records if r.levelno == logging.WARNING and "skipping malformed" in r.getMessage()]
    assert len(skipped) == 5                                       # one per bad offer, never silent
    named = {r.getMessage().split("id=")[1].split()[0] for r in skipped}
    assert named == {"off_nan", "off_neg", "off_zero", "off_inf", "off_missing"}


def test_non_eur_offer_is_rejected():
    gbp = {**SAMPLE_INCLUDED_BAG, "total_currency": "GBP"}
    assert offer_to_flight(gbp, "FMO", "ARN") is None
    missing = {k: v for k, v in SAMPLE_INCLUDED_BAG.items() if k != "total_currency"}
    assert offer_to_flight(missing, "FMO", "ARN") is None  # fails closed

def test_non_eur_bag_service_is_ignored():
    offer = {**SAMPLE_NO_BAG, "available_services": [{
        "type": "baggage", "total_amount": "25.00", "total_currency": "GBP",
        "metadata": {"type": "checked"},
    }]}
    f = offer_to_flight(offer, "NRN", "ARN")
    assert f.bag_included is False and f.bag_fee_eur is None   # unpriceable, not free


# --- per-offer failure isolation ---

def test_one_malformed_offer_does_not_sink_the_airport(caplog):
    """House failure policy, applied per offer: a null total_amount or a
    segment missing departing_at used to raise out of the whole airport's
    search (every other offer lost, airport marked failed). Now that offer
    is skipped — loudly — and the good ones still flow."""
    null_price = {**SAMPLE_NO_BAG, "id": "off_bad_price", "total_amount": None}
    no_departure = {"id": "off_bad_seg", "total_currency": "EUR", "total_amount": "1.00",
        "slices": [{"segments": [{"arriving_at": "2026-07-29T08:25:00"}]}]}
    with caplog.at_level("WARNING", logger="radius.flights"):
        got = offers_to_flights(
            [SAMPLE_INCLUDED_BAG, null_price, no_departure, SAMPLE_NO_BAG], "FMO", "ARN")
    assert [f.id for f in got] == ["off_sample_1", "off_sample_2"]
    assert "off_bad_price" in caplog.text and "off_bad_seg" in caplog.text   # never silent


def test_offer_expiry_is_kept_as_aware_utc():
    """Duffel's expires_at ('...Z') rides on the flight as an aware UTC
    datetime; absent or unreadable -> None (never dropped on that account)."""
    from datetime import timezone
    f = offer_to_flight({**SAMPLE_NO_BAG, "expires_at": "2026-07-29T05:00:00.000000Z"}, "NRN", "ARN")
    assert f.expires_at == datetime(2026, 7, 29, 5, 0, tzinfo=timezone.utc)
    assert offer_to_flight(SAMPLE_NO_BAG, "NRN", "ARN").expires_at is None
    assert offer_to_flight({**SAMPLE_NO_BAG, "expires_at": "soon"}, "NRN", "ARN").expires_at is None
