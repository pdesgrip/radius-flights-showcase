"""The party's bags (Batch P): allowances and services are read per passenger
× segment, never "any passenger has a bag" and never "one bag × passengers".

The acceptance case is ``synthetic_two_adults_offer.json``: two adults, four
€40 services — one per passenger per direction. The surcharge is 160.00,
where a passenger-blind cover returned 80.00. That offer is SYNTHETIC
(fictional carrier ZZ, invented ids and times); its two figures — 427.74
for the tickets, 160.00 for the bags — mirror a real two-adult capture that
is not redistributed. The five ``duffel_synthetic_party_*`` fixtures are the
shapes that offer does not exercise; each carries a ``_fixture_note`` saying
what it is and what it must price at. No network.
"""
import copy
import json
import logging
from pathlib import Path

import pytest

from app.flights.base import OfferGone
from app.flights.duffel import (
    MAX_COVER_SEGMENTS, MAX_JOINT_COVER_CELLS, _bag_included, _party_bag_fee, _passenger_ids,
    offer_to_flight, offers_to_flights, refresh_from_payload,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text("utf-8"))


def data(name: str) -> dict:
    return copy.deepcopy(load(name)["data"])


TWO_ADULTS = "synthetic_two_adults_offer.json"
A, B, C = "pas_synth_A", "pas_synth_B", "pas_synth_C"


# ---------- the two-adult acceptance offer ----------

def test_two_adult_offer_prices_a_bag_for_each_traveller():
    """THE acceptance case. Tickets 427.74 for two; nothing included; each
    traveller needs two directional €40 services -> 160.00 (the old cover
    said 80.00: one traveller's worth next to a ticket for two). The
    figures mirror a real capture that is not redistributed; the offer
    itself is synthetic."""
    f = offer_to_flight(data(TWO_ADULTS), "AMS", "ARN")
    assert f.price_eur == 427.74
    assert f.bag_included is False
    assert f.bag_fee_eur == 160.0
    assert f.passengers == 2
    assert round(f.price_eur + f.bag_fee_eur, 2) == 587.74


@pytest.mark.parametrize("name,price,fee", [
    ("duffel_single_offer_with_services.json", 98.33, 31.67),
    ("duffel_round_trip_offer_with_services.json", 171.42, 64.75),
    ("duffel_single_offer_repriced.json", 198.33, 31.67),
])
def test_one_adult_fixtures_price_exactly_as_before(name, price, fee):
    """No regression for a party of one: each one-adult fixture prices at
    its own ticket and the cheapest cover of its segments, as the
    passenger-blind code did."""
    f = offer_to_flight(data(name), "AMS", "ARN")
    assert (f.price_eur, f.bag_included, f.bag_fee_eur, f.passengers) == (price, False, fee, 1)


def test_refresh_gives_the_same_snapshot_as_the_first_mapping():
    """refresh_from_payload and offer_to_flight share the bag functions."""
    payload = load(TWO_ADULTS)
    mapped = offer_to_flight(copy.deepcopy(payload["data"]), "AMS", "ARN")
    fresh = refresh_from_payload(payload, mapped)
    assert (fresh.price_eur, fresh.bag_included, fresh.bag_fee_eur) == (427.74, False, 160.0)
    assert (fresh.price_eur, fresh.bag_included, fresh.bag_fee_eur) == \
           (mapped.price_eur, mapped.bag_included, mapped.bag_fee_eur)


def test_refresh_for_another_party_size_is_not_this_fare():
    """A one-adult fare refreshed into a two-passenger offer (or the
    reverse) is another price for another party: dropped, never applied."""
    payload = load(TWO_ADULTS)
    mapped = offer_to_flight(copy.deepcopy(payload["data"]), "AMS", "ARN")
    with pytest.raises(OfferGone, match="2 passenger"):
        refresh_from_payload(payload, mapped.model_copy(update={"passengers": 1}))


def test_refresh_with_a_malformed_roster_drops_the_fare():
    payload = load(TWO_ADULTS)
    mapped = offer_to_flight(copy.deepcopy(payload["data"]), "AMS", "ARN")
    payload["data"]["passengers"][1]["id"] = payload["data"]["passengers"][0]["id"]
    with pytest.raises(OfferGone, match="passenger list"):
        refresh_from_payload(payload, mapped)


# ---------- the five synthetic shapes ----------

def test_a_unequal_allowances_price_only_the_traveller_without_a_bag():
    """One traveller's included bag never covers another's — and is never
    bought again either."""
    offer = data("duffel_synthetic_party_unequal_allowances.json")
    assert _bag_included(offer) is False          # B has none; "any passenger has one" said True
    assert _party_bag_fee(offer) == 65.0          # B out 30 + B back 35; A's 60 is not bought
    f = offer_to_flight(offer, "AMS", "ARN")
    assert (f.bag_included, f.bag_fee_eur, f.passengers) == (False, 65.0, 2)


def test_a_service_naming_a_covered_traveller_too_does_not_couple_the_problem():
    """Coupling is judged on the MISSING cells: a service naming A and B,
    where A already has the bag everywhere, covers only B's cells — it is
    simply a cheaper way to cover B (50 beats 30 + 35)."""
    offer = data("duffel_synthetic_party_unequal_allowances.json")
    offer["available_services"].append({
        "id": "ase_both", "type": "baggage", "total_amount": "50.00", "total_currency": "EUR",
        "metadata": {"type": "checked"}, "passenger_ids": [A, B], "segment_ids": ["seg_out", "seg_back"],
    })
    assert _party_bag_fee(offer) == 50.0


def test_b_a_service_spanning_both_passengers_is_priced_once():
    offer = data("duffel_synthetic_party_shared_service.json")
    assert _party_bag_fee(offer) == 100.0         # once — not 200, and cheaper than the four singles (120)
    # Exact, not "always take the shared one": make it dearer than the singles.
    shared = next(s for s in offer["available_services"] if s["id"] == "ase_shared")
    shared["total_amount"] = "130.00"
    assert _party_bag_fee(offer) == 120.0


def test_b_joint_cover_mixes_a_shared_service_with_single_ones():
    """Shared on the outbound only (50), singles on the return (30 each):
    the joint minimum is 50 + 30 + 30, which no per-passenger cover finds."""
    offer = data("duffel_synthetic_party_shared_service.json")
    shared = next(s for s in offer["available_services"] if s["id"] == "ase_shared")
    shared.update(total_amount="50.00", segment_ids=["seg_out"])
    assert _party_bag_fee(offer) == 110.0


def test_c_segment_and_passenger_id_conventions():
    offers = copy.deepcopy(load("duffel_synthetic_party_id_conventions.json")["offers"])
    assert _party_bag_fee(offers["absent_segment_ids"]) == 120.0          # absent = the whole offer
    assert _party_bag_fee(offers["empty_segment_ids"]) is None            # [] = nothing: A is uncovered
    # In a PARTY an unidentified service covers nobody we can name — never
    # "everyone for one price" (40.00 for two, or for nine).
    assert _party_bag_fee(offers["absent_passenger_ids"]) is None
    assert _party_bag_fee(offers["absent_passenger_ids_beside_named"]) == 120.0   # ignored, not 40
    assert _party_bag_fee(offers["empty_passenger_ids"]) is None          # [] = nobody
    # ONE passenger: an absent list is that passenger (one-adult behaviour).
    assert _party_bag_fee(offers["one_adult_absent_passenger_ids"]) == 40.0


def test_d_one_uncovered_cell_makes_the_whole_party_unknown():
    offer = data("duffel_synthetic_party_incomplete_coverage.json")
    assert _party_bag_fee(offer) is None          # never 90.00, the part that could be priced
    f = offer_to_flight(offer, "AMS", "ARN")
    assert f.bag_included is False and f.bag_fee_eur is None and f.passengers == 2


def test_e_joint_problem_above_the_cap_is_unknown_not_truncated():
    offer = data("duffel_synthetic_party_joint_cap_overflow.json")
    assert 3 * 6 > MAX_JOINT_COVER_CELLS
    assert _party_bag_fee(offer) is None
    # The cap is the JOINT problem's: without the spanning service the same
    # 18 cells are three independent 6-cell covers, and price.
    offer["available_services"] = [s for s in offer["available_services"] if s["id"] != "ase_span_AB_out"]
    assert _party_bag_fee(offer) == 240.0


# ---------- caps, quantities ----------

def _long_trip(n_segments: int, passengers: list[str]) -> dict:
    """One slice of ``n_segments`` segments, nobody with a bag, one
    whole-trip €40 service per passenger."""
    segs = [{
        "id": f"seg_{i}", "departing_at": f"2026-12-08T{6 + i:02d}:00:00", "arriving_at": f"2026-12-08T{6 + i:02d}:40:00",
        "origin": {"iata_code": "AAA"}, "destination": {"iata_code": "BBB"},
        "passengers": [{"passenger_id": p, "baggages": [{"type": "checked", "quantity": 0}]} for p in passengers],
    } for i in range(n_segments)]
    return {
        "id": "off_long", "total_amount": "500.00", "total_currency": "EUR",
        "passengers": [{"id": p, "type": "adult"} for p in passengers],
        "slices": [{"duration": "PT12H", "segments": segs}],
        "available_services": [{
            "type": "baggage", "total_amount": "40.00", "total_currency": "EUR", "metadata": {"type": "checked"},
            "passenger_ids": [p], "segment_ids": [s["id"] for s in segs],
        } for p in passengers],
    }


def test_per_passenger_cap_holds_for_each_traveller_of_a_party():
    assert _party_bag_fee(_long_trip(MAX_COVER_SEGMENTS, [A, B])) == 80.0      # 2 × 10 cells, decomposed
    assert _party_bag_fee(_long_trip(MAX_COVER_SEGMENTS + 1, [A, B])) is None  # 11 for one traveller: unknown


def test_a_service_that_cannot_be_bought_even_once_is_not_a_cover():
    offer = data("duffel_synthetic_party_unequal_allowances.json")
    b_back = next(s for s in offer["available_services"] if s["id"] == "ase_B_back")
    b_back["maximum_quantity"] = 0
    assert _party_bag_fee(offer) is None          # B's return leg has no purchasable service left
    b_back["maximum_quantity"] = "plenty"
    assert _party_bag_fee(offer) is None          # unreadable: fail closed
    del b_back["maximum_quantity"]
    assert _party_bag_fee(offer) == 65.0          # not stated = purchasable (the one-adult payloads)


# ---------- the roster ----------

def test_roster_must_name_every_passenger_of_a_party_once():
    base = data("duffel_synthetic_party_shared_service.json")
    assert _passenger_ids(base) == [A, B]

    twice = copy.deepcopy(base)
    twice["passengers"][1]["id"] = A              # two entries, one id: would pass a length check
    with pytest.raises(ValueError, match="twice"):
        _passenger_ids(twice)

    for bad in (None, "", 7):
        blank = copy.deepcopy(base)
        blank["passengers"][0]["id"] = bad
        with pytest.raises(ValueError, match="without an id"):
            _passenger_ids(blank)

    undeclared = copy.deepcopy(base)
    del undeclared["passengers"]                  # two ids on the segments, no roster
    with pytest.raises(ValueError, match="lists none"):
        _passenger_ids(undeclared)


def test_malformed_party_offer_is_skipped_never_priced(caplog):
    good = data("duffel_synthetic_party_shared_service.json")
    twice = copy.deepcopy(good)
    twice["id"] = "off_synth_twice"
    twice["passengers"][1]["id"] = A
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        flights = offers_to_flights([twice, good], "AMS", "ARN")
    assert [f.id for f in flights] == ["off_synth_shared"]
    assert "skipping malformed Duffel offer: id=off_synth_twice" in caplog.text


def test_one_anonymous_passenger_is_the_only_allowed_fallback():
    offers = copy.deepcopy(load("duffel_synthetic_party_id_conventions.json")["offers"])
    single = offers["one_adult_absent_passenger_ids"]
    assert _passenger_ids(single) == [A]
    single["passengers"] = [{"type": "adult"}]    # one entry, no id
    assert _passenger_ids(single) == [None]
    del single["passengers"]                      # no list; one id on the segments
    assert _passenger_ids(single) == [A]
    assert _party_bag_fee(single) == 40.0


def test_allowance_entries_count_only_for_the_passenger_they_name():
    """A's bag is recorded on an entry that names nobody / somebody else:
    in a party it is credited to nobody, so A needs buying too."""
    offer = data("duffel_synthetic_party_unequal_allowances.json")
    assert _party_bag_fee(offer) == 65.0
    for seg in (s for sl in offer["slices"] for s in sl["segments"]):
        del seg["passengers"][0]["passenger_id"]              # A's entry, now anonymous
    assert _party_bag_fee(offer) == 125.0                     # A 30+30 and B 30+35
    for seg in (s for sl in offer["slices"] for s in sl["segments"]):
        seg["passengers"][0]["passenger_id"] = "pas_someone_else"
    assert _party_bag_fee(offer) == 125.0
    for seg in (s for sl in offer["slices"] for s in sl["segments"]):
        seg["passengers"] = seg["passengers"][1:]             # A has no entry at all
    assert _party_bag_fee(offer) == 125.0


def test_a_service_for_passengers_not_on_the_roster_covers_nobody():
    offer = data("duffel_synthetic_party_incomplete_coverage.json")
    offer["available_services"].append({
        "id": "ase_stranger", "type": "baggage", "total_amount": "5.00", "total_currency": "EUR",
        "metadata": {"type": "checked"}, "passenger_ids": ["pas_someone_else"], "segment_ids": ["seg_back"],
    })
    assert _party_bag_fee(offer) is None          # B's return leg is still uncovered


# ---------- Batch P2: one passenger, but the allowance names somebody else ----------

def test_one_passenger_is_not_credited_with_a_bag_that_names_another_passenger():
    """Roster: passenger A alone. The segments carry an included checked bag
    on an entry that explicitly names passenger B. That is not A's bag: the
    fare is NOT "bag included", and A's bag is priced from the services
    (or unknown) like any missing allowance."""
    offers = copy.deepcopy(load("duffel_synthetic_party_id_conventions.json")["offers"])
    offer = offers["one_adult_absent_passenger_ids"]              # roster [A], no bag, one €40 whole-trip service
    assert _passenger_ids(offer) == [A]
    segments = [s for sl in offer["slices"] for s in sl["segments"]]
    for seg in segments:
        seg["passengers"] = [{"passenger_id": B, "baggages": [{"type": "checked", "quantity": 1}]}]
    assert _bag_included(offer) is False                          # was True: "every entry is the sole passenger's"
    assert _party_bag_fee(offer) == 40.0
    f = offer_to_flight(offer, "AMS", "ARN")
    assert (f.bag_included, f.bag_fee_eur, f.passengers) == (False, 40.0, 1)
    offer["available_services"] = []
    assert _party_bag_fee(offer) is None                          # and unknown, never free, without a service


def test_one_passenger_keeps_bags_that_cannot_contradict_the_roster():
    """What stays as it was for one adult: an entry naming the roster's own
    passenger, an entry with no id at all, and — when the roster's id is
    itself unknown — any entry, whoever it names."""
    offers = copy.deepcopy(load("duffel_synthetic_party_id_conventions.json")["offers"])
    offer = offers["one_adult_absent_passenger_ids"]
    segments = [s for sl in offer["slices"] for s in sl["segments"]]
    bag = [{"type": "checked", "quantity": 1}]

    for seg in segments:
        seg["passengers"] = [{"passenger_id": A, "baggages": bag}]         # names the roster's passenger
    assert _bag_included(offer) is True and _party_bag_fee(offer) == 0.0

    for entry_id in (None, ""):
        for seg in segments:
            seg["passengers"] = [{"passenger_id": entry_id, "baggages": bag}]
        assert _bag_included(offer) is True
    for seg in segments:
        seg["passengers"] = [{"baggages": bag}]                            # no id at all (hand-built payloads)
    assert _bag_included(offer) is True

    offer["passengers"] = [{"type": "adult"}]                              # the roster's own id is unknown
    for seg in segments:
        seg["passengers"] = [{"passenger_id": B, "baggages": bag}]
    assert _passenger_ids(offer) == [None]
    assert _bag_included(offer) is True
