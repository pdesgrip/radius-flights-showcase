"""Duffel HTTP contract — what we SEND and how we MAP what comes back — over
httpx.MockTransport. No network, no real ids, no secrets.

Fixtures in tests/fixtures/ are SYNTHETIC — authored for this repository
(fictional carrier ZZ "Example Air", invented ids, times and prices; each
file says so in its ``_fixture_note``). Only their shape follows Duffel's
documented responses: the offer-request response (POST /air/offer_requests?return_offers=true —
which never carries available_services) and the single-offer response
(GET /air/offers/{id}?return_available_services=true — the only place the
purchasable extras, and so the bag price, come from). Each baggage service
names the segments and passengers it covers. The GET returns the WHOLE
offer, and Duffel documents that a retrieved offer may be repriced — the
repriced fixture is the single offer at €198.33 instead of the €98.33 the
search quoted.
"""
import asyncio
import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.flights.base import OfferGone, OfferRefresh, RefreshFailure, refresh_offer_safe
from app.flights.duffel import (
    MAX_COVER_SEGMENTS, DuffelProvider, _party_bag_fee, refresh_from_payload,
)

FIXTURES = Path(__file__).parent / "fixtures"
OFFER_REQUEST = json.loads((FIXTURES / "duffel_offer_request_response.json").read_text("utf-8"))
SINGLE_OFFER = json.loads((FIXTURES / "duffel_single_offer_with_services.json").read_text("utf-8"))
REPRICED = json.loads((FIXTURES / "duffel_single_offer_repriced.json").read_text("utf-8"))
ROUND_TRIP = json.loads((FIXTURES / "duffel_round_trip_offer_with_services.json").read_text("utf-8"))

WHEN = date(2026, 10, 20)
KEY = "duffel_test_not_a_real_token"
EXPIRES = datetime(2026, 11, 3, 9, 45, tzinfo=timezone.utc)   # the fixtures' expires_at


class Recorder:
    """A MockTransport that records every request and answers by route."""

    def __init__(self, routes):
        self.routes = routes        # {(method, path): response-or-callable}
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            answer = self.routes.get((request.method, request.url.path))
            if answer is None:
                return httpx.Response(404, json={"errors": [{"title": "Not Found"}]})
            return answer(request) if callable(answer) else answer
        return httpx.MockTransport(handle)


def _provider(routes) -> tuple[DuffelProvider, Recorder]:
    rec = Recorder(routes)
    return DuffelProvider(KEY, transport=rec.transport()), rec


def _flight_by_id(flights, offer_id):
    return next(f for f in flights if f.id == offer_id)


# ---------- (a) what we send ----------

def test_offer_request_contract():
    """POST to the offer-requests URL with return_offers only — NOT
    return_available_services, which Duffel documents on the single-offer
    GET (sending it here returned nothing and every bag was costed free)."""
    p, rec = _provider({("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST)})
    flights = asyncio.run(p.search_airport("AMS", "ARN", WHEN, return_date=date(2026, 10, 24)))

    assert len(rec.requests) == 1
    req = rec.requests[0]
    assert req.method == "POST"
    assert str(req.url).split("?")[0] == "https://api.duffel.com/air/offer_requests"
    assert dict(req.url.params) == {"return_offers": "true"}
    assert req.headers["Authorization"] == f"Bearer {KEY}"
    assert req.headers["Duffel-Version"] == "v2"
    assert req.headers["Content-Type"] == "application/json"
    assert req.headers["Accept"] == "application/json"
    body = json.loads(req.content)
    assert body == {"data": {
        "slices": [
            {"origin": "AMS", "destination": "ARN", "departure_date": "2026-10-20"},
            {"origin": "ARN", "destination": "AMS", "departure_date": "2026-10-24"},
        ],
        "passengers": [{"type": "adult"}],
        "cabin_class": "economy",
    }}
    # Mapping: GBP offer dropped; included bag -> 0.0; carry-on fares UNKNOWN.
    assert [f.id for f in flights] == [
        "off_0000ExampleAirStandard1", "off_0000ExampleAirLight0003", "off_0000ExampleAirBasic0004",
    ]
    standard = _flight_by_id(flights, "off_0000ExampleAirStandard1")
    light = _flight_by_id(flights, "off_0000ExampleAirLight0003")
    basic = _flight_by_id(flights, "off_0000ExampleAirBasic0004")
    assert standard.bag_included is True and standard.bag_fee_eur == 0.0
    assert light.bag_included is False and light.bag_fee_eur is None
    assert basic.bag_included is False and basic.bag_fee_eur is None
    assert (light.price_eur, light.airline_code, light.airline_name) == (98.33, "ZZ", "Example Air")


def test_single_offer_services_contract():
    """GET /air/offers/{id}?return_available_services=true, same auth headers;
    the answer is one snapshot: the retrieved price, the allowance, and the
    cheapest EUR checked-bag service covering the segment as the fee.
    Carry-on, seat and GBP services are ignored."""
    p, rec = _provider({
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(200, json=SINGLE_OFFER),
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
    })
    flights = asyncio.run(p.search_airport("AMS", "ARN", WHEN))
    light = _flight_by_id(flights, "off_0000ExampleAirLight0003")
    fresh = asyncio.run(p.refresh_offer(light))

    assert fresh == OfferRefresh(price_eur=98.33, bag_included=False, bag_fee_eur=31.67, expires_at=EXPIRES)
    req = rec.requests[-1]
    assert req.method == "GET"
    assert str(req.url).split("?")[0] == "https://api.duffel.com/air/offers/off_0000ExampleAirLight0003"
    assert dict(req.url.params) == {"return_available_services": "true"}
    assert req.headers["Authorization"] == f"Bearer {KEY}"
    assert req.headers["Duffel-Version"] == "v2"
    assert req.headers["Accept"] == "application/json"


def test_refresh_reports_the_retrieved_price_not_the_search_price():
    """Review #4: the search quoted €98.33; the retrieved offer says €198.33
    with a €31.67 bag. The snapshot carries 198.33 + 31.67 (all-in 230),
    never 98.33 + 31.67."""
    p, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(200, json=REPRICED),
    })
    light = _light_flight(p)
    assert light.price_eur == 98.33
    fresh = asyncio.run(refresh_offer_safe(p, light))
    assert fresh == OfferRefresh(price_eur=198.33, bag_included=False, bag_fee_eur=31.67, expires_at=EXPIRES)
    assert round(fresh.price_eur + fresh.bag_fee_eur, 2) == 230.0


# ---------- (b) mapping the services payload ----------

def test_min_cost_cover_is_exact_not_greedy():
    """Review #4: a €20 service for the outbound plus a €25 service for BOTH
    segments: greedy took the €20 first and then the €25 = 45. The €25
    alone covers the trip. Exact minimum-cost cover: 25."""
    offer = json.loads(json.dumps(ROUND_TRIP["data"]))
    both = ["seg_0000ExampleAirReturnOut", "seg_0000ExampleAirReturnBck"]
    offer["available_services"] = [
        {"type": "baggage", "total_amount": "20.00", "total_currency": "EUR",
         "metadata": {"type": "checked"}, "segment_ids": [both[0]]},
        {"type": "baggage", "total_amount": "25.00", "total_currency": "EUR",
         "metadata": {"type": "checked"}, "segment_ids": both},
    ]
    assert _party_bag_fee(offer) == 25.0
    # And when two singles ARE cheaper than the bundle, they win: 10 + 12 < 25.
    offer["available_services"].append(
        {"type": "baggage", "total_amount": "10.00", "total_currency": "EUR",
         "metadata": {"type": "checked"}, "segment_ids": [both[0]]})
    offer["available_services"].append(
        {"type": "baggage", "total_amount": "12.00", "total_currency": "EUR",
         "metadata": {"type": "checked"}, "segment_ids": [both[1]]})
    assert _party_bag_fee(offer) == 22.0


def test_cover_gives_up_beyond_the_segment_cap_never_truncates():
    """The exact cover enumerates 2^n masks over the segments that need a
    bag. Past MAX_COVER_SEGMENTS the trip is unknown — even with a service
    that would cover everything — rather than priced over a subset."""
    def trip(n_segments):
        seg = json.loads(json.dumps(SINGLE_OFFER["data"]["slices"][0]["segments"][0]))
        segs = [{**seg, "id": f"seg_{i}"} for i in range(n_segments)]
        return {"slices": [{"segments": segs}],
                "available_services": [{"type": "baggage", "total_amount": "40.00",
                                        "total_currency": "EUR", "metadata": {"type": "checked"}}]}
    assert MAX_COVER_SEGMENTS == 10
    assert _party_bag_fee(trip(10)) == 40.0
    assert _party_bag_fee(trip(11)) is None


def test_round_trip_bag_is_one_service_per_segment_summed():
    """A checked bag BOTH WAYS is two services (one per segment): 29.50 + 35.25."""
    assert _party_bag_fee(ROUND_TRIP["data"]) == 64.75


def test_round_trip_with_one_segment_unpriced_is_unknown():
    """No service covers the return segment -> the trip can't be priced.
    Unknown (None), never the outbound half and never 0."""
    offer = json.loads(json.dumps(ROUND_TRIP["data"]))
    offer["available_services"] = [
        s for s in offer["available_services"] if "seg_0000ExampleAirReturnBck" not in s["segment_ids"]
    ]
    assert _party_bag_fee(offer) is None


def test_whole_offer_service_covers_every_segment():
    """A service without segment_ids applies to the whole offer (the sandbox
    shape): one price covers both segments."""
    offer = json.loads(json.dumps(ROUND_TRIP["data"]))
    offer["available_services"] = [{
        "type": "baggage", "total_amount": "40.00", "total_currency": "EUR",
        "metadata": {"type": "checked"},
    }]
    assert _party_bag_fee(offer) == 40.0


def test_services_present_but_no_checked_bag_is_unknown():
    """Only carry-on/seat services after a SUCCESSFUL fetch = no checked-bag
    price available through our data (Duffel may not support ancillaries
    for the airline; the airline may still sell one). Unknown, not free."""
    offer = json.loads(json.dumps(SINGLE_OFFER["data"]))
    offer["available_services"] = [
        s for s in offer["available_services"] if (s.get("metadata") or {}).get("type") != "checked"
    ]
    assert _party_bag_fee(offer) is None
    offer["available_services"] = []
    assert _party_bag_fee(offer) is None


def test_answered_no_bag_is_distinct_from_failed_lookup():
    """The provider answered with no checked-bag price: a snapshot with
    fee None (the caller records the refresh). A failed lookup is
    UNVERIFIED instead — the fare keeps its search-time numbers, unchecked."""
    offer = json.loads(json.dumps(SINGLE_OFFER))
    offer["data"]["available_services"] = []
    p, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(200, json=offer),
    })
    light = _light_flight(p)
    assert asyncio.run(refresh_offer_safe(p, light)) == OfferRefresh(98.33, False, None, EXPIRES)


def test_mixed_allowance_offer_only_buys_the_missing_segment():
    """'Standard' out (bag included), 'Light' back (carry-on only): one
    offer, a bag on one slice. Only the return segment needs buying, so the
    fee is that segment's service — not both, and not unknown when the
    airline sells no extra bag on the segment that already has one."""
    offer = json.loads(json.dumps(ROUND_TRIP["data"]))
    offer["slices"][0]["segments"][0]["passengers"][0]["baggages"] = [
        {"type": "carry_on", "quantity": 1}, {"type": "checked", "quantity": 1}]
    assert _party_bag_fee(offer) == 35.25                    # services for both: only the return counts
    offer["available_services"] = [s for s in offer["available_services"]
                                   if "seg_0000ExampleAirReturnBck" in s["segment_ids"]]
    assert _party_bag_fee(offer) == 35.25                    # service for the return only: still priceable
    # Both segments already carry a bag: nothing to buy, whatever is on sale.
    offer["slices"][1]["segments"][0]["passengers"][0]["baggages"] = [{"type": "checked", "quantity": 1}]
    assert _party_bag_fee(offer) == 0.0


def test_garbage_services_are_skipped_not_priced():
    """Fail closed on anything that could corrupt the true cost: an explicit
    empty segment_ids (covers nothing), a non-finite or negative amount, a
    service with no currency (unlike the previous code, which assumed EUR)."""
    base = json.loads(json.dumps(SINGLE_OFFER["data"]))
    good = base["available_services"][0]
    def only(service):
        o = json.loads(json.dumps(base)); o["available_services"] = [service]; return o
    assert _party_bag_fee(only({**good, "segment_ids": []})) is None
    assert _party_bag_fee(only({**good, "total_amount": "NaN"})) is None
    assert _party_bag_fee(only({**good, "total_amount": "Infinity"})) is None
    assert _party_bag_fee(only({**good, "total_amount": "-5.00"})) is None
    assert _party_bag_fee(only({**good, "total_currency": None})) is None
    assert _party_bag_fee(only({**good, "segment_ids": None})) == 31.67   # absent = whole offer
    assert _party_bag_fee(only(good)) == 31.67


def test_offer_without_id_is_never_fetched():
    p, rec = _provider({})
    from tests.test_duffel import _mk
    noid = _mk("AMS", "KL", 100, 7).model_copy(update={"id": ""})
    assert asyncio.run(refresh_offer_safe(p, noid)) is RefreshFailure.UNVERIFIED
    assert rec.requests == []


# ---------- failure policy for the extra call ----------

def _light_flight(p):
    flights = asyncio.run(p.search_airport("AMS", "ARN", WHEN))
    return _flight_by_id(flights, "off_0000ExampleAirLight0003")


def test_failed_services_fetch_is_unknown_and_warned(caplog):
    """A 500 on the single-offer GET must not fail the airport: the flight
    stays, its bag is unknown, and ONE warning says why."""
    p, rec = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(500, json={"errors": []}),
    })
    light = _light_flight(p)
    with caplog.at_level("WARNING", logger="radius.flights"):
        got = asyncio.run(refresh_offer_safe(p, light))
    assert got is RefreshFailure.UNVERIFIED     # a failed lookup is NOT "no bag" and NOT "gone"
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "offer refresh" in r.getMessage()]
    assert len(warnings) == 1
    assert "off_0000ExampleAirLight0003" in warnings[0].getMessage()


def test_gone_offer_is_dropped_with_one_warning(caplog):
    """Review #4 amendment: a 404 means the offer no longer exists — the
    fare is DROPPED (GONE), with one WARNING naming it, never shown on
    stale search-time numbers."""
    p, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(404, json={"errors": [{"code": "not_found"}]}),
    })
    light = _light_flight(p)
    caplog.clear()   # the search itself logs one count line (the fixture carries a GBP offer: unsupported=1)
    with caplog.at_level("WARNING", logger="radius.flights"):
        assert asyncio.run(refresh_offer_safe(p, light)) is RefreshFailure.GONE
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "dropping" in warnings[0].getMessage() and "off_0000ExampleAirLight0003" in warnings[0].getMessage()


def test_expired_offer_error_is_gone_but_other_4xx_is_transient():
    """A 4xx whose error says the offer expired / is no longer available is
    definite (GONE). A 4xx that says nothing of the kind, like a 401, is
    treated like any other failure: the fare is kept, unverified."""
    expired = httpx.Response(422, json={"errors": [{"type": "invalid_state_error", "code": "offer_no_longer_available"}]})
    p, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): expired,
    })
    light = _light_flight(p)
    assert asyncio.run(refresh_offer_safe(p, light)) is RefreshFailure.GONE
    p2, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(401, json={"errors": [{"code": "unauthorized"}]}),
    })
    assert asyncio.run(refresh_offer_safe(p2, _light_flight(p2))) is RefreshFailure.UNVERIFIED


def test_unusable_refresh_is_gone():
    """Fail closed, like the search-time guard: a refreshed offer that is
    non-EUR, carries another offer's id, has a different segment shape, or
    no usable price is not the fare we priced — drop it."""
    p, _ = _provider({("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST)})
    light = _light_flight(p)
    def variant(**changes):
        o = json.loads(json.dumps(SINGLE_OFFER)); o["data"].update(changes); return o
    ok = refresh_from_payload(variant(), light)
    assert ok == OfferRefresh(98.33, False, 31.67, EXPIRES)
    assert light.expires_at == EXPIRES                           # the search-time offer carries it too
    with pytest.raises(OfferGone, match="not EUR"):
        refresh_from_payload(variant(total_currency="GBP"), light)
    with pytest.raises(OfferGone, match="id"):
        refresh_from_payload(variant(id="off_someone_else"), light)
    two_segments = json.loads(json.dumps(SINGLE_OFFER))
    seg = two_segments["data"]["slices"][0]["segments"][0]
    two_segments["data"]["slices"][0]["segments"].append({**seg, "id": "seg_extra"})
    with pytest.raises(OfferGone, match="shape"):
        refresh_from_payload(two_segments, light)
    with pytest.raises(OfferGone, match="price"):
        refresh_from_payload(variant(total_amount=None), light)
    with pytest.raises(OfferGone, match="price"):
        refresh_from_payload(variant(total_amount="0"), light)
    with pytest.raises(OfferGone, match="no data"):
        refresh_from_payload({"data": None}, light)
    # Through the provider: the GET answers with a GBP offer -> GONE.
    p3, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(200, json=variant(total_currency="GBP")),
    })
    assert asyncio.run(refresh_offer_safe(p3, _light_flight(p3))) is RefreshFailure.GONE
    # Malformed in a way no guard anticipated (a segment that is a bare
    # string, and a body that is not JSON): still GONE, never "transient".
    p4, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(200, json=variant(slices=[{"segments": "x"}])),
    })
    assert asyncio.run(refresh_offer_safe(p4, _light_flight(p4))) is RefreshFailure.GONE
    p5, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(200, content=b"<html>not json</html>"),
    })
    assert asyncio.run(refresh_offer_safe(p5, _light_flight(p5))) is RefreshFailure.GONE


def test_refresh_where_the_bag_becomes_included():
    """The retrieved offer now carries a checked bag on its segment: the
    snapshot says included, fee 0 — whatever services are on sale."""
    offer = json.loads(json.dumps(SINGLE_OFFER))
    offer["data"]["slices"][0]["segments"][0]["passengers"][0]["baggages"].append(
        {"type": "checked", "quantity": 1})
    p, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): httpx.Response(200, json=offer),
    })
    light = _light_flight(p)
    assert light.bag_included is False
    assert asyncio.run(refresh_offer_safe(p, light)) == OfferRefresh(98.33, True, 0.0, EXPIRES)


def test_services_fetch_gets_one_polite_429_retry():
    """Same courtesy as the search: a 429 with a near reset is retried once."""
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"errors": []})
        return httpx.Response(200, json=SINGLE_OFFER)

    p, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): flaky,
    })
    light = _light_flight(p)
    assert asyncio.run(refresh_offer_safe(p, light)) == OfferRefresh(98.33, False, 31.67, EXPIRES)
    assert calls["n"] == 2


def test_services_fetch_persistent_429_is_unknown_after_one_retry(caplog):
    calls = {"n": 0}

    def always(request):
        calls["n"] += 1
        return httpx.Response(429, headers={"retry-after": "0"}, json={"errors": []})

    p, _ = _provider({
        ("POST", "/air/offer_requests"): httpx.Response(201, json=OFFER_REQUEST),
        ("GET", "/air/offers/off_0000ExampleAirLight0003"): always,
    })
    light = _light_flight(p)
    with caplog.at_level("WARNING", logger="radius.flights"):
        assert asyncio.run(refresh_offer_safe(p, light)) is RefreshFailure.UNVERIFIED
    assert calls["n"] == 2          # exactly one retry, then honest unknown — never "gone"
    assert "after 429 retry" in caplog.text


# ---------- batch C: the offer-request response feeds the search quota ----------

def test_offer_request_headers_feed_the_quota(caplog):
    """ratelimit-limit resizes the window and a lower ratelimit-remaining is
    adopted — from the search response itself, so the provider's picture of
    the window is never more optimistic than the server's."""
    from app.flights.quota import SearchQuota
    q = SearchQuota(limit=10, name="duffel")
    from email.utils import format_datetime
    from datetime import timedelta
    ahead = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30))
    rec = Recorder({("POST", "/air/offer_requests"): httpx.Response(
        201, json=OFFER_REQUEST,
        headers={"ratelimit-limit": "8", "ratelimit-remaining": "2", "ratelimit-reset": ahead})})
    p = DuffelProvider(KEY, transport=rec.transport(), quota=q)
    assert p.search_quota is q
    with caplog.at_level("WARNING", logger="radius.flights"):
        asyncio.run(p.search_airport("AMS", "ARN", WHEN))
    assert q.limit == 8 and q.remaining == 2
    assert "window resized from headers to 8/60s" in caplog.text
    assert "remaining corrected from headers to 2" in caplog.text


# ---------- Batch P: the party goes to Duffel in ONE request ----------

TWO_ADULTS_SEARCH = json.loads((FIXTURES / "synthetic_two_adults_search.json").read_text("utf-8"))
PARTY_OUT, PARTY_BACK = date(2026, 12, 8), date(2026, 12, 15)


def _dropped_lines(caplog) -> list[str]:
    """The per-airport count line(s): offers dropped as malformed or mismatched."""
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("offers dropped:")]


def test_offer_request_sends_one_adult_entry_per_adult_and_nothing_else_changes():
    """adults=3 -> three {"type": "adult"} in the ONE offer request; the
    rest of the payload, the URL and the query are those of one adult."""
    bodies = {}
    for n in (1, 3):
        p, rec = _provider({("POST", "/air/offer_requests"): httpx.Response(201, json={"data": {"offers": []}})})
        assert asyncio.run(p.search_airport("AMS", "ARN", WHEN, return_date=date(2026, 10, 24), adults=n)) == []
        assert len(rec.requests) == 1                      # the whole party in one request
        assert dict(rec.requests[0].url.params) == {"return_offers": "true"}
        bodies[n] = json.loads(rec.requests[0].content)
    assert bodies[3]["data"]["passengers"] == [{"type": "adult"}, {"type": "adult"}, {"type": "adult"}]
    assert bodies[1]["data"].pop("passengers") == [{"type": "adult"}]
    bodies[3]["data"].pop("passengers")
    assert bodies[1] == bodies[3]


def test_two_adult_search_maps_party_fares_unmultiplied(caplog):
    """A two-adult search (the synthetic fixture: thirty offers): every fare
    is for two, priced at the offer's own total — 427.74 the cheapest."""
    p, _ = _provider({("POST", "/air/offer_requests"): httpx.Response(201, json=TWO_ADULTS_SEARCH)})
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        flights = asyncio.run(p.search_airport("AMS", "ARN", PARTY_OUT, return_date=PARTY_BACK, adults=2))
    assert len(flights) == 30
    assert all(f.passengers == 2 for f in flights)
    assert min(f.price_eur for f in flights) == 427.74
    totals = {o["id"]: float(o["total_amount"]) for o in TWO_ADULTS_SEARCH["data"]["offers"]}
    assert all(f.price_eur == totals[f.id] for f in flights)
    assert all(f.bag_included or f.bag_fee_eur is None for f in flights)   # the search carries no services
    assert _dropped_lines(caplog) == []                                     # nothing dropped: nothing logged


def test_offers_for_another_party_are_dropped_with_one_count_per_airport(caplog):
    """A fare for another passenger count is never shown as this party's.
    ONE line for the airport with the count — codes and counts only."""
    body = json.loads(json.dumps(TWO_ADULTS_SEARCH))
    for offer in body["data"]["offers"][:3]:
        offer["passengers"] = offer["passengers"][:1]
    p, _ = _provider({("POST", "/air/offer_requests"): httpx.Response(201, json=body)})
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        flights = asyncio.run(p.search_airport("AMS", "ARN", PARTY_OUT, return_date=PARTY_BACK, adults=2))
    assert len(flights) == 27 and all(f.passengers == 2 for f in flights)
    assert _dropped_lines(caplog) == [
        "offers dropped: provider=duffel origin=AMS dest=ARN adults=2 malformed=0 unsupported=0 mismatched=3"]


def test_an_airport_whose_every_offer_is_for_another_party_has_failed(caplog):
    """All 30 offers are for two; one adult was asked for. An empty answer
    would read as "no flights on this route": it is a failed airport."""
    from app.flights.base import search_airport_safe
    from app.flights.duffel import PartyMismatch

    p, _ = _provider({("POST", "/air/offer_requests"): httpx.Response(201, json=TWO_ADULTS_SEARCH)})
    with pytest.raises(PartyMismatch):
        asyncio.run(p.search_airport("AMS", "ARN", PARTY_OUT, return_date=PARTY_BACK, adults=1))
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        got = asyncio.run(search_airport_safe(p, "AMS", "ARN", PARTY_OUT, PARTY_BACK, adults=1))
    assert got is None                                     # the failed_airports path
    assert _dropped_lines(caplog) == [
        "offers dropped: provider=duffel origin=AMS dest=ARN adults=1 malformed=0 unsupported=0 mismatched=30"]

# ---------- Batch P2: every lost offer counts towards the airport's outcome ----------
#
# An offer is lost in one of three ways: MALFORMED (the mapping raised),
# UNSUPPORTED (offer_to_flight returned None: not in EUR, no slices) or
# MISMATCHED (for another number of passengers). Provider level, all cases:
# no offers -> an empty success; offers, all lost -> a failed airport; a
# mix -> the valid ones, and one line with the three counts.

def _malformed(offer: dict) -> dict:
    """The same offer with an unusable price: offer_to_flight raises on it."""
    return {**offer, "total_amount": "NaN"}


def _unsupported(offer: dict) -> dict:
    """The same offer in a currency we don't handle: offer_to_flight returns None."""
    return {**offer, "total_currency": "GBP"}


def _other_party(offer: dict) -> dict:
    """The same offer for one passenger where two were asked for."""
    return {**offer, "passengers": offer["passengers"][:1]}


def _party_provider(mutate):
    body = json.loads(json.dumps(TWO_ADULTS_SEARCH))
    body["data"]["offers"] = mutate(body["data"]["offers"])
    return _provider({("POST", "/air/offer_requests"): httpx.Response(201, json=body)})[0]


def _search_two_adults(p):
    return asyncio.run(p.search_airport("AMS", "ARN", PARTY_OUT, return_date=PARTY_BACK, adults=2))


def _safe_search_two_adults(p):
    from app.flights.base import search_airport_safe
    return asyncio.run(search_airport_safe(p, "AMS", "ARN", PARTY_OUT, PARTY_BACK, adults=2))


def test_zero_offers_is_an_empty_success_not_a_failure(caplog):
    """The airport answered and has nothing on this route: [] — through the
    safe wrapper too ([] and not None) — and no count line."""
    p = _party_provider(lambda offers: [])
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        assert _search_two_adults(p) == []
        assert _safe_search_two_adults(p) == []
    assert _dropped_lines(caplog) == []


def test_all_offers_malformed_is_a_failed_airport(caplog):
    """Offers came back and every one was skipped as malformed. [] would
    say "no flights on this route"; the truth is the answer was unusable."""
    from app.flights.duffel import NoUsableOffers, PartyMismatch

    p = _party_provider(lambda offers: [_malformed(o) for o in offers[:4]])
    with pytest.raises(NoUsableOffers, match="4 malformed, 0 unsupported, 0 for another passenger count") as failure:
        _search_two_adults(p)
    assert not isinstance(failure.value, PartyMismatch)          # nothing here was about the party
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        assert _safe_search_two_adults(p) is None                # failed_airports, not an empty answer
    assert _dropped_lines(caplog) == [
        "offers dropped: provider=duffel origin=AMS dest=ARN adults=2 malformed=4 unsupported=0 mismatched=0"]
    skipped = [r for r in caplog.records if "skipping malformed Duffel offer" in r.getMessage()]
    assert len(skipped) == 4                                     # each still named, with its traceback


def test_all_offers_mismatched_is_a_failed_airport(caplog):
    """Every offer is for one passenger, two were asked for: the pure
    party case keeps its own exception."""
    from app.flights.duffel import PartyMismatch

    p = _party_provider(lambda offers: [_other_party(o) for o in offers[:5]])
    with pytest.raises(PartyMismatch, match="0 malformed, 0 unsupported, 5 for another passenger count"):
        _search_two_adults(p)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        assert _safe_search_two_adults(p) is None
    assert _dropped_lines(caplog) == [
        "offers dropped: provider=duffel origin=AMS dest=ARN adults=2 malformed=0 unsupported=0 mismatched=5"]


def test_all_offers_unsupported_is_a_failed_airport(caplog):
    """Every offer is priced in a currency we don't handle. They were set
    aside on purpose, but the airport still flies the route: an empty
    answer would be wrong, so it is a failed airport."""
    from app.flights.duffel import NoUsableOffers, PartyMismatch

    p = _party_provider(lambda offers: [_unsupported(o) for o in offers[:3]])
    with pytest.raises(NoUsableOffers, match="0 malformed, 3 unsupported, 0 for another passenger count") as failure:
        _search_two_adults(p)
    assert not isinstance(failure.value, PartyMismatch)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        assert _safe_search_two_adults(p) is None
    assert _dropped_lines(caplog) == [
        "offers dropped: provider=duffel origin=AMS dest=ARN adults=2 malformed=0 unsupported=3 mismatched=0"]


def test_all_offers_lost_for_a_combination_of_reasons_is_a_failed_airport(caplog):
    """No single reason covers the response; together they leave nothing."""
    from app.flights.duffel import NoUsableOffers, PartyMismatch

    def mutate(offers):
        return ([_malformed(o) for o in offers[:2]] + [_unsupported(offers[2])]
                + [_other_party(o) for o in offers[3:6]])

    p = _party_provider(mutate)
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        with pytest.raises(NoUsableOffers, match="2 malformed, 1 unsupported, 3 for another passenger count") as failure:
            _search_two_adults(p)
    assert not isinstance(failure.value, PartyMismatch)          # PartyMismatch only when the other two are zero
    assert _dropped_lines(caplog) == [
        "offers dropped: provider=duffel origin=AMS dest=ARN adults=2 malformed=2 unsupported=1 mismatched=3"]


def test_a_mix_returns_only_the_valid_offers_and_counts_the_rest(caplog):
    """30 offers: 2 malformed, 1 unsupported, 3 for another party, 24 good.
    The 24 are returned — exactly those, untouched — and ONE line carries
    the three counts."""
    def mutate(offers):
        return ([_malformed(o) for o in offers[:2]] + [_unsupported(offers[2])]
                + [_other_party(o) for o in offers[3:6]] + offers[6:])

    good_ids = [o["id"] for o in TWO_ADULTS_SEARCH["data"]["offers"][6:]]
    p = _party_provider(mutate)
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        flights = _search_two_adults(p)
    assert [f.id for f in flights] == good_ids and len(flights) == 24
    assert all(f.passengers == 2 for f in flights)
    assert _dropped_lines(caplog) == [
        "offers dropped: provider=duffel origin=AMS dest=ARN adults=2 malformed=2 unsupported=1 mismatched=3"]
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="radius.flights"):
        assert [f.id for f in _safe_search_two_adults(p)] == good_ids   # an answered airport, not a failed one
