"""scripts/capture_lib.py — the four functions between a supplier's response
and a fixture file: the allowlist sanitiser, the list of what it dropped,
the refusal to write a body that carries the API key, and the blanking of
opaque ids in URLs.

Every body here is written for these tests (fictional carrier ZZ, invented
ids and amounts). No network, no files.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://api.example.com"
LONG = "Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9vYmFyYmF6cXV4Zm9v"      # 52 base64url characters: an opaque id
UUID = "00000000-1111-4222-8333-444444444444"                       # 36 characters: not an opaque id

KEEP_PLACE = {"iata_code": True}
KEEP_OFFER = {
    "id": True, "total_amount": True, "total_currency": True,
    "owner": {"iata_code": True, "name": True},
    "passengers": {"id": True, "type": True},
    "slices": {"duration": True, "segments": {
        "id": True, "departing_at": True, "origin": KEEP_PLACE, "destination": KEEP_PLACE,
        "passengers": {"passenger_id": True, "baggages": {"type": True, "quantity": True}},
    }},
    "available_services": {"type": True, "total_amount": True, "total_currency": True, "metadata": True},
}


@pytest.fixture(scope="module")
def lib():
    spec = importlib.util.spec_from_file_location("capture_lib", ROOT / "scripts" / "capture_lib.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _raw_offer():
    """An offer as an API might return it: the allowlisted fields and a good
    deal more."""
    return {
        "id": "off_1", "live_mode": True, "created_at": "2026-11-03T09:00:00Z",
        "total_amount": "98.33", "total_currency": "EUR", "total_emissions_kg": "120",
        "owner": {"iata_code": "ZZ", "name": "Example Air", "logo_symbol_url": "https://img.example.com/zz.svg"},
        "payment_requirements": {"requires_instant_payment": True},
        "passengers": [{"id": "pas_1", "type": "adult", "given_name": None, "family_name": None,
                        "loyalty_programme_accounts": []}],
        "slices": [{
            "id": "sli_1", "duration": "PT2H", "fare_brand_name": "Light",
            "segments": [{
                "id": "seg_1", "departing_at": "2026-12-08T07:00:00", "distance": "1100.5",
                "origin": {"iata_code": "AMS", "terminal": "2", "city_name": "Amsterdam", "latitude": 52.3},
                "destination": {"iata_code": "ARN", "time_zone": "Europe/Stockholm"},
                "aircraft": {"iata_code": "32N", "name": "Example Jet"},
                "passengers": [{"passenger_id": "pas_1", "fare_basis_code": "XYZ",
                                "baggages": [{"type": "carry_on", "quantity": 1, "weight_kg": 8}]}],
            }],
        }],
        "available_services": [{"id": "ase_1", "type": "baggage", "total_amount": "31.67", "total_currency": "EUR",
                                "metadata": {"type": "checked", "maximum_weight_kg": 23}}],
    }


# ---------- sanitise ----------

def test_sanitiser_keeps_only_the_allowlisted_fields(lib):
    out = lib.sanitise(_raw_offer(), KEEP_OFFER)
    assert set(out) == {"id", "total_amount", "total_currency", "owner", "passengers", "slices", "available_services"}
    assert out["owner"] == {"iata_code": "ZZ", "name": "Example Air"}
    assert out["passengers"] == [{"id": "pas_1", "type": "adult"}]
    seg = out["slices"][0]["segments"][0]
    assert set(seg) == {"id", "departing_at", "origin", "destination", "passengers"}
    assert seg["origin"] == {"iata_code": "AMS"}                               # terminal, city, coordinates gone
    assert seg["passengers"] == [{"passenger_id": "pas_1", "baggages": [{"type": "carry_on", "quantity": 1}]}]
    # True keeps a value whole — here the service's metadata, both keys
    assert out["available_services"] == [{"type": "baggage", "total_amount": "31.67", "total_currency": "EUR",
                                          "metadata": {"type": "checked", "maximum_weight_kg": 23}}]
    text = json.dumps(out)
    for dropped in ("live_mode", "created_at", "logo_symbol_url", "payment_requirements", "fare_basis_code",
                    "given_name", "family_name", "loyalty_programme", "total_emissions_kg", "distance", "city_name",
                    "aircraft", "weight_kg\": 8"):
        assert dropped not in text, dropped


def test_sanitiser_drops_a_field_nobody_listed(lib):
    """An allowlist, not a blocklist: what the API adds tomorrow is dropped
    without anyone having to know its name."""
    raw = {**_raw_offer(), "added_next_year": {"anything": "at all"}, "client_key": "secret-looking-thing"}
    out = lib.sanitise(raw, KEEP_OFFER)
    assert "added_next_year" not in out and "client_key" not in out
    assert out == lib.sanitise(_raw_offer(), KEEP_OFFER)


def test_sanitiser_leaves_its_input_alone_and_copes_with_odd_shapes(lib):
    raw = _raw_offer()
    before = json.dumps(raw, sort_keys=True)
    lib.sanitise(raw, KEEP_OFFER)
    assert json.dumps(raw, sort_keys=True) == before
    assert lib.sanitise([], KEEP_OFFER) == []
    assert lib.sanitise({}, KEEP_OFFER) == {}
    assert lib.sanitise({"owner": None, "slices": "n/a"}, KEEP_OFFER) == {"owner": None, "slices": "n/a"}   # scalars stay


# ---------- dropped_paths ----------

def test_dropped_paths_names_what_was_removed_and_never_a_value(lib):
    paths = lib.dropped_paths(_raw_offer(), KEEP_OFFER)
    assert paths == sorted(paths)                                              # stable order for a report
    assert paths == [
        "available_services[].id",
        "created_at",
        "live_mode",
        "owner.logo_symbol_url",
        "passengers[].family_name",
        "passengers[].given_name",
        "passengers[].loyalty_programme_accounts",
        "payment_requirements",
        "slices[].fare_brand_name",
        "slices[].id",
        "slices[].segments[].aircraft",
        "slices[].segments[].destination.time_zone",
        "slices[].segments[].distance",
        "slices[].segments[].origin.city_name",
        "slices[].segments[].origin.latitude",
        "slices[].segments[].origin.terminal",
        "slices[].segments[].passengers[].baggages[].weight_kg",
        "slices[].segments[].passengers[].fare_basis_code",
        "total_emissions_kg",
    ]
    text = " ".join(paths)
    for value in ("Example Jet", "Amsterdam", "XYZ", "52.3", "img.example.com"):
        assert value not in text, value


def test_dropped_paths_is_empty_when_everything_is_allowed_and_lists_each_path_once(lib):
    assert lib.dropped_paths(lib.sanitise(_raw_offer(), KEEP_OFFER), KEEP_OFFER) == []
    assert lib.dropped_paths(_raw_offer(), True) == []
    many = {"offers": [{"id": "a", "x": 1}, {"id": "b", "x": 2}, {"id": "c", "y": 3}]}
    assert lib.dropped_paths(many, {"offers": {"id": True}}) == ["offers[].x", "offers[].y"]
    assert lib.dropped_paths({"x": 1}, {}, prefix="data") == ["data.x"]


# ---------- assert_no_token ----------

def test_a_body_carrying_the_key_is_refused(lib):
    token = "test_key_0000_not_a_real_one"
    with pytest.raises(SystemExit) as stop:
        lib.assert_no_token(json.dumps({"data": {"note": f"echo {token}"}}), token)
    assert token not in str(stop.value)                                        # the refusal does not repeat it
    lib.assert_no_token('{"data": {}}', token)                                 # no raise
    lib.assert_no_token('{"data": {}}', "")                                    # nothing to look for


# ---------- blank_opaque_ids ----------

def test_opaque_ids_in_urls_are_blanked_and_nothing_else(lib):
    count: list[int] = []
    doc = {
        "self": {"href": f"{BASE}/v4/offers?d={LONG}==379cc7f1c30{{&cabin,withUpsell}}", "templated": True},
        "upsell": f"{BASE}/v4/products/{LONG}=5ef371f0cf3/upsell-offers",
        "lowest": f"{BASE}/v3/lowest-fares?d={LONG}&dateInterval={{dateInterval}}",
        "cart": [f"{BASE}/v4/products/{UUID}/cart"],                           # a UUID is not an opaque id: kept
        "id": UUID, "notAUrl": LONG, "label": "1 checked bag (23 kg)", "n": 98.33, "none": None,
    }
    assert lib.blank_opaque_ids(doc, count) == {
        "self": {"href": f"{BASE}/v4/offers?d=BLANKED{{&cabin,withUpsell}}", "templated": True},
        "upsell": f"{BASE}/v4/products/BLANKED/upsell-offers",
        "lowest": f"{BASE}/v3/lowest-fares?d=BLANKED&dateInterval={{dateInterval}}",
        "cart": [f"{BASE}/v4/products/{UUID}/cart"],
        "id": UUID, "notAUrl": LONG, "label": "1 checked bag (23 kg)", "n": 98.33, "none": None,
    }
    assert sum(count) == 3
    assert LONG in doc["upsell"]                                               # a copy: what was passed in is unchanged


def test_blanking_counts_nothing_when_there_is_nothing_to_blank(lib):
    count: list[int] = []
    doc = {"href": f"{BASE}/v4/products/{UUID}/cart", "short": f"{BASE}/x?d=abc123"}
    assert lib.blank_opaque_ids(doc, count) == doc
    assert count == []
    assert lib.blank_opaque_ids(f"{BASE}/x?d={LONG}") == f"{BASE}/x?d=BLANKED"   # the counter is optional
