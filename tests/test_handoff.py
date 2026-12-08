"""The booking hand-off (Batch H): one honest link per card, or none.

Three kinds — a link the flight-data supplier attached (``provider``), the
airline's site on a verified prefilled search (``search``), the airline's
site to be searched by hand (``site``) — and a note that says what the link
does and what to compare. Built per card when the response is assembled.
No network; the /api/search tests use stub providers.
"""
import copy
import json
import re
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.flights.duffel import offer_to_flight
from app.handoff import (
    AIRLINE_SITES, BAG_UNKNOWN_NOTE, MIXED_CARRIERS_NOTE, NO_BAG_NOTE, PROVIDER_NOTE, AirlineSite,
    build_handoff,
)
from app.main import app
from app.schemas import FlightOption, Leg

client = TestClient(app)
FIXTURES = Path(__file__).parent / "fixtures"
STATIC = Path(__file__).parent.parent / "app" / "static"

# The two URLs Paul opened on 28 October 2026 (PC and phone) and saw land on
# SAS's prefilled results — the preservation targets, character for character.
VERIFIED_RETURN = ("https://www.flysas.com/en/book-new/revenue/flights?origin=AMS&destination=ARN"
                   "&outboundDate=2026-11-26&inboundDate=2026-11-30&adults=2&youths=0&children=0&infants=0")
VERIFIED_ONE_WAY = ("https://www.flysas.com/en/book-new/revenue/flights?origin=AMS&destination=ARN"
                    "&outboundDate=2026-11-26&adults=2&youths=0&children=0&infants=0")


@pytest.fixture(autouse=True)
def force_mock_providers(monkeypatch):
    """Never a live API: the keys are set to EMPTY (the project rule — set
    "", never delete: a deleted variable is one a .env could fill back in,
    an empty one is not), provider caches cleared, a fresh flight cache."""
    from app import cache as cache_mod
    for key in ("DUFFEL_API_KEY", "KIWI_API_KEY", "ORS_API_KEY"):
        monkeypatch.setenv(key, "")
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()
    cache_mod._cache = None
    yield
    config.flight_providers.cache_clear()
    config.geo_provider.cache_clear()


def fare(code="SK", origin="AMS", destination="ARN", out=(2026, 11, 26), back=(2026, 11, 30), **over):
    """A Duffel-shaped fare: no supplier link unless one is given."""
    legs = [Leg(origin=origin, destination=destination, departure=datetime(*out, 9, 0),
                arrival=datetime(*out, 11, 5), duration_minutes=125, stops=0)]
    if back is not None:
        legs.append(Leg(origin=destination, destination=origin, departure=datetime(*back, 17, 0),
                        arrival=datetime(*back, 19, 10), duration_minutes=130, stops=0))
    base = dict(id=f"{code}-{origin}", origin=origin, destination=destination, airline_code=code,
                airline_name="whatever the supplier calls it", legs=legs, price_eur=300.0,
                bag_included=False, bag_fee_eur=60.0, booking_url="", source="test", passengers=2)
    base.update(over)
    return FlightOption(**base)


def handoff(flight, adults=2, include_bag=True, bag_unknown=False):
    return build_handoff(flight, adults=adults, include_bag=include_bag, bag_unknown=bag_unknown)


# ---------- the verified SAS search: preserved character for character ----------

def test_sas_return_search_reproduces_the_verified_url_exactly():
    h = handoff(fare())
    assert h.kind == "search" and h.label == "Search on airline site"
    assert h.url == VERIFIED_RETURN


def test_sas_one_way_search_drops_the_inbound_date_and_nothing_else():
    h = handoff(fare(back=None))
    assert h.url == VERIFIED_ONE_WAY
    assert "inboundDate" not in h.url


def test_sas_search_starts_from_the_cards_own_airport_and_party():
    """A SAS fare out of Rotterdam searches from RTM — the card's airport,
    not the one the pattern was verified with — and for the request's party."""
    assert handoff(fare(origin="RTM")).url == VERIFIED_RETURN.replace("origin=AMS", "origin=RTM")
    assert handoff(fare(), adults=1).url == VERIFIED_RETURN.replace("adults=2", "adults=1")
    assert handoff(fare(origin="ams", destination="arn")).url == VERIFIED_RETURN      # codes go out upper-case


def test_template_values_are_escaped_so_they_cannot_break_the_url():
    """Codes are validated upstream; the builder does not rely on it. A
    value with & = # ? or a space can neither add a parameter nor cut one."""
    h = handoff(fare(destination="A&B=1#x ?"))
    assert "destination=A%26B%3D1%23X%20%3F&outboundDate=2026-11-26" in h.url
    query = h.url.split("?", 1)[1]
    assert [pair.split("=")[0] for pair in query.split("&")] == [
        "origin", "destination", "outboundDate", "inboundDate", "adults", "youths", "children", "infants"]
    assert "#" not in h.url


# ---------- the table ----------

def test_the_table_is_exactly_the_five_airlines_and_only_sas_has_a_search():
    assert set(AIRLINE_SITES) == {"SK", "KL", "LH", "LO", "HV"}
    assert [c for c, s in AIRLINE_SITES.items() if s.search_template] == ["SK"]
    assert AIRLINE_SITES["SK"].verified == "2026-10-28 PC+phone (Paul)"
    assert all(s.verified is None for c, s in AIRLINE_SITES.items() if c != "SK")
    assert all(s.code == code for code, s in AIRLINE_SITES.items())


@pytest.mark.parametrize("code,url,name", [
    ("KL", "https://www.klm.nl/", "KLM"),
    ("LH", "https://www.lufthansa.com/", "Lufthansa"),
    ("LO", "https://www.lot.com/nl/en", "LOT"),
    ("HV", "https://www.transavia.com/en-NL/book-a-flight/flights/search/", "Transavia"),
])
def test_airlines_without_a_verified_search_link_their_site(code, url, name):
    h = handoff(fare(code=code))
    assert (h.kind, h.label, h.url) == ("site", "Visit airline website", url)
    assert h.note.startswith(f"Opens the {name} website. You'll need to enter the route and dates yourself. ")


def test_an_airline_that_is_not_in_the_table_gets_no_link():
    """Not a guessed homepage: nothing."""
    for code in ("AF", "U2", "FR", "??", "", "ZZ"):
        assert handoff(fare(code=code)) is None
    assert handoff(fare(code="kl")).kind == "site"            # the lookup is by code, whatever its case


def test_a_search_template_must_carry_its_evidence_and_only_known_fields():
    """Adding an airline is one entry — and a template is a claim that the
    URL works, so it is refused without the verified string."""
    with pytest.raises(ValueError, match="verified"):
        AirlineSite(code="XX", name="X", site_url="https://x.example/",
                    search_template="https://x.example/s?o={origin}")
    with pytest.raises(ValueError, match="unknown template field"):
        AirlineSite(code="XX", name="X", site_url="https://x.example/", verified="2026-11-19 phone",
                    search_template="https://x.example/s?o={origin}&c={cabin}")
    with pytest.raises(ValueError, match="inbound"):
        AirlineSite(code="XX", name="X", site_url="https://x.example/", verified="2026-11-19 phone",
                    search_template="https://x.example/s?o={origin}&back={inbound}")
    with pytest.raises(ValueError, match="upper-case"):
        AirlineSite(code="xx", name="X", site_url="https://x.example/")
    AirlineSite(code="XX", name="X", site_url="https://x.example/", verified="2026-11-19 phone",
                search_template="https://x.example/s?o={origin}[&back={inbound}]")


# ---------- the note ----------

COMPARE = ("Compare the same flights with one checked bag per traveller: our €360 covers tickets and "
           "bags; the airline may include bags in a fare or sell them separately.")


def test_search_note_says_what_opens_and_what_to_compare():
    assert handoff(fare()).note == f"Opens SAS with your route, dates and travellers filled in. {COMPARE}"


def test_the_comparison_sentence_follows_the_bag_toggle_and_the_bag_state():
    """Toggle on + bag priced or included: ticket PLUS bags, the figure the
    airline can match. Toggle on + bag unknown: say the figure leaves bags
    out. Toggle off: no figure at all."""
    priced = fare()                                                  # 300 + 60
    assert handoff(priced).note.endswith(COMPARE)
    included = fare(bag_included=True, bag_fee_eur=0.0)
    assert "our €300 covers tickets and bags" in handoff(included).note
    unknown = fare(bag_fee_eur=None)
    assert handoff(unknown, bag_unknown=True).note.endswith(BAG_UNKNOWN_NOTE)
    assert handoff(unknown, bag_unknown=False).note.endswith(BAG_UNKNOWN_NOTE)   # an unpriced bag is never a figure
    for f in (priced, included, unknown):
        note = handoff(f, include_bag=False).note
        assert note.endswith(NO_BAG_NOTE) and "€" not in note
    assert BAG_UNKNOWN_NOTE == ("Our figure excludes checked bags, whose price we couldn't get; "
                                "the airline may include them in a fare or sell them separately.")
    assert NO_BAG_NOTE == "Prices and seats on the airline's site may differ."


def test_the_comparison_figure_rounds_like_the_card():
    assert "our €588 covers" in handoff(fare(price_eur=427.74, bag_fee_eur=160.0)).note     # 587.74
    assert "our €101 covers" in handoff(fare(price_eur=100.5, bag_included=True, bag_fee_eur=0.0)).note


def test_mixed_carrier_sentence_only_when_the_flag_is_set_and_in_neutral_words():
    plain, mixed = handoff(fare()), handoff(fare(mixed_carriers=True))
    assert MIXED_CARRIERS_NOTE not in plain.note
    assert mixed.note == plain.note + " " + MIXED_CARRIERS_NOTE
    assert MIXED_CARRIERS_NOTE == ("This itinerary includes flights marketed by another airline. "
                                   "You may not find the exact combination on the airline's site.")
    assert handoff(fare(code="KL", mixed_carriers=True)).note.endswith(MIXED_CARRIERS_NOTE)
    for claim in ("flown by", "operated by", "issued by"):                   # never more than the data supports
        assert claim not in mixed.note


def test_no_note_or_label_ever_says_book():
    cards = [handoff(fare()), handoff(fare(code="KL")), handoff(fare(mixed_carriers=True)),
             handoff(fare(booking_url="https://example.com/x")), handoff(fare(), include_bag=False)]
    for h in cards:
        assert not re.search(r"\bbook", (h.label + " " + h.note).lower())


# ---------- the supplier's own link ----------

def test_a_valid_supplier_link_wins_and_carries_only_its_own_note():
    """SAS with a verified search AND a mixed itinerary: the supplier's link
    still comes first — and since it may open a third party's site, neither
    the comparison nor the mixed-carrier sentence (both about "the airline's
    site") appears."""
    h = handoff(fare(booking_url="https://example.com/book/AMSARN0", mixed_carriers=True))
    assert (h.kind, h.label, h.url) == ("provider", "Open on example.com", "https://example.com/book/AMSARN0")
    assert h.note == PROVIDER_NOTE == "Opens the link our flight-data supplier attached to this fare."
    assert handoff(fare(booking_url="https://example.com/x"), include_bag=False).note == PROVIDER_NOTE


def test_an_unknown_airline_with_a_valid_supplier_link_gets_the_provider_link():
    h = handoff(fare(code="U2", booking_url="https://partner.example.org/deal?id=7"))
    assert (h.kind, h.label, h.url) == ("provider", "Open on partner.example.org",
                                        "https://partner.example.org/deal?id=7")


@pytest.mark.parametrize("bad", [
    "/book/AMSARN0",                         # relative
    "book/AMSARN0",
    "//example.com/book",                    # scheme-relative
    "javascript:alert(1)",
    "data:text/html,<p>hi</p>",
    "ftp://example.com/x",
    "https://user:pw@evil.example/x",        # embedded credentials
    "https://user@evil.example/x",
    "https:///no-host",
    "https:\\\\evil.example",                # backslashes: no host
    "https://exa mple.com/",                 # whitespace
    "https://example.com/\nx",               # control character
    "https://example.com:notaport/",
    "https://[::1]/x",                       # an address, not a name we can show
    "https://example..com/x",                # hostname that does not convert (empty label)
    "https://exa_mple.com/x",                # ...a character no hostname may hold
    "https://-bad.example/x",                # ...a label starting with a hyphen
    "https://" + "a" * 64 + ".example/x",    # ...a label over 63 characters
    "",
])
def test_an_unusable_supplier_link_is_treated_as_absent(bad):
    """SK then gets its verified search; an airline without an entry gets nothing."""
    h = handoff(fare(booking_url=bad))
    assert (h.kind, h.url) == ("search", VERIFIED_RETURN)
    assert handoff(fare(code="U2", booking_url=bad)) is None


def test_the_label_and_the_destination_come_from_the_same_validated_host():
    """The hostname shown is the hostname opened: lower-case, ASCII. An
    internationalised name shows — and is opened — in its xn-- form, so a
    look-alike cannot pose as a familiar site in the label.

    And it is the host a BROWSER would open for that link (UTS-46,
    non-transitional): ``straße.example`` is ``xn--strae-oqa.example``.
    Python's built-in codec says ``strasse.example`` — another site — so
    this asserts the destination itself, not merely that label and URL
    agree with each other."""
    h = handoff(fare(booking_url="HTTPS://Example.COM:8443/a/b?c=d&e=f#top"))
    assert (h.label, h.url) == ("Open on example.com", "https://example.com:8443/a/b?c=d&e=f#top")
    idn = handoff(fare(booking_url="https://bücher.example/kaufen?x=1"))
    assert (idn.label, idn.url) == ("Open on xn--bcher-kva.example", "https://xn--bcher-kva.example/kaufen?x=1")
    eszett = handoff(fare(booking_url="https://straße.example/fare"))
    assert eszett.url == "https://xn--strae-oqa.example/fare"
    assert eszett.label == "Open on xn--strae-oqa.example"
    assert "strasse" not in eszett.url and "strasse" not in eszett.label
    upper = handoff(fare(booking_url="https://STRASSE.example/fare"))        # a real "strasse" stays itself
    assert upper.url == "https://strasse.example/fare"
    for h in (h, idn, eszett, upper):
        assert h.url.split("/")[2].split(":")[0] == h.label.removeprefix("Open on ")


# ---------- mixed carriers: the Duffel mapping ----------

def duffel_offer(owner, marketing, operating=None):
    """One slice, one segment per marketing code. ``None`` = no code given."""
    operating = operating or marketing
    carrier = lambda code: {} if code is None else {"iata_code": code, "name": f"Airline {code}"}
    segments = [{
        "id": f"seg_{i}", "departing_at": f"2026-11-26T{8 + 3 * i:02d}:00:00",
        "arriving_at": f"2026-11-26T{10 + 3 * i:02d}:00:00",
        "origin": {"iata_code": "AMS"}, "destination": {"iata_code": "ARN"},
        "marketing_carrier": carrier(m), "operating_carrier": carrier(o),
        "passengers": [{"passenger_id": "pas_1", "baggages": [{"type": "checked", "quantity": 1}]}],
    } for i, (m, o) in enumerate(zip(marketing, operating))]
    offer = {"id": "off_mix", "total_amount": "200.00", "total_currency": "EUR",
             "passengers": [{"id": "pas_1", "type": "adult"}],
             "slices": [{"duration": "PT5H", "segments": segments}]}
    if owner is not None:
        offer["owner"] = {"iata_code": owner, "name": f"Airline {owner}"}
    return offer


def test_a_segment_marketed_by_another_airline_sets_the_flag():
    f = offer_to_flight(duffel_offer("SK", ["SK", "LH"]), "AMS", "ARN")
    assert (f.airline_code, f.mixed_carriers) == ("SK", True)
    assert MIXED_CARRIERS_NOTE in handoff(f, adults=1).note


def test_another_operating_carrier_alone_does_not_set_the_flag():
    """SK owns and markets every flight; LH operates one. Who operates is a
    different fact, and not the one the note talks about."""
    f = offer_to_flight(duffel_offer("SK", ["SK", "SK"], operating=["SK", "LH"]), "AMS", "ARN")
    assert f.mixed_carriers is False
    assert MIXED_CARRIERS_NOTE not in handoff(f, adults=1).note


@pytest.mark.parametrize("marketing", [["SK", None], ["SK", ""], ["SK", "  "], [None, None]])
def test_a_missing_or_empty_marketing_code_is_not_evidence_of_another_airline(marketing):
    assert offer_to_flight(duffel_offer("SK", marketing), "AMS", "ARN").mixed_carriers is False


def test_without_an_owner_the_first_marketing_carrier_names_the_card_and_gets_the_link():
    """Today's fallback: no owner, SK markets every segment -> the card is
    SAS's, nothing is mixed, and the SAS search is what it links."""
    f = offer_to_flight(duffel_offer(None, ["SK", "SK"]), "AMS", "ARN")
    assert (f.airline_code, f.mixed_carriers) == ("SK", False)
    assert handoff(f, adults=1).kind == "search"
    f2 = offer_to_flight(duffel_offer(None, ["SK", "LH"]), "AMS", "ARN")     # named after the first, second differs
    assert (f2.airline_code, f2.mixed_carriers) == ("SK", True)
    assert offer_to_flight(duffel_offer(None, [None, "LH"]), "AMS", "ARN").mixed_carriers is False   # "??": nothing known to differ from


@pytest.mark.parametrize("name", [
    "synthetic_two_adults_offer.json", "duffel_single_offer_with_services.json",
    "duffel_round_trip_offer_with_services.json", "duffel_single_offer_repriced.json",
])
def test_the_offer_fixtures_are_single_carrier(name):
    offer = json.loads((FIXTURES / name).read_text("utf-8"))["data"]
    assert offer_to_flight(offer, "AMS", "ARN").mixed_carriers is False


# ---------- through /api/search: built per card, from the request ----------

LEIDEN = {"lat": 52.16, "lon": 4.49, "radius_minutes": 120, "destination": "ARN"}   # RTM and AMS in reach


class DuffelShaped:
    """A supplier that attaches no link, like Duffel: per airport one SAS
    and one KLM return fare."""
    name = "duffel-shaped"

    def __init__(self, supplier_url=""):
        self.calls = 0
        self.supplier_url = supplier_url

    async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
        self.calls += 1
        day, back = departure_date.timetuple()[:3], return_date.timetuple()[:3]
        return [
            fare(code="SK", origin=origin, out=day, back=back, id=f"{origin}-SK", price_eur=300.0,
                 bag_fee_eur=60.0, passengers=adults, booking_url=self.supplier_url),
            fare(code="KL", origin=origin, out=day, back=back, id=f"{origin}-KL", price_eur=280.0,
                 bag_included=True, bag_fee_eur=0.0, passengers=adults, booking_url=self.supplier_url,
                 legs=[Leg(origin=origin, destination=destination, departure=datetime(*day, 13, 0),
                           arrival=datetime(*day, 15, 0), duration_minutes=120, stops=0),
                       Leg(origin=destination, destination=origin, departure=datetime(*back, 20, 0),
                           arrival=datetime(*back, 22, 0), duration_minutes=120, stops=0)]),
        ]


def _search(monkeypatch, provider, **over):
    monkeypatch.setattr("app.main.flight_providers", lambda: (provider,))
    r = client.post("/api/search", json={**LEIDEN, "departure_date": "2026-11-26",
                                         "return_date": "2026-11-30", "adults": 2, **over})
    assert r.status_code == 200
    return r.json()


def test_search_returns_a_sas_search_link_and_a_klm_site_link_per_card(monkeypatch):
    """The server path, both kinds: SAS cards carry the prefilled search
    from THEIR airport — the AMS card exactly the verified URL, the RTM card
    the same with origin=RTM — and KLM cards the site link."""
    data = _search(monkeypatch, DuffelShaped())
    cards = {r["flight"]["id"]: r for r in data["results"]}
    assert {"AMS-SK", "RTM-SK", "AMS-KL", "RTM-KL"} <= set(cards)
    assert cards["AMS-SK"]["handoff"] == {
        "kind": "search", "label": "Search on airline site", "url": VERIFIED_RETURN,
        "note": f"Opens SAS with your route, dates and travellers filled in. {COMPARE}"}
    assert cards["RTM-SK"]["handoff"]["url"] == VERIFIED_RETURN.replace("origin=AMS", "origin=RTM")
    for card_id in ("AMS-KL", "RTM-KL"):
        h = cards[card_id]["handoff"]
        assert (h["kind"], h["label"], h["url"]) == ("site", "Visit airline website", "https://www.klm.nl/")
        assert "our €280 covers tickets and bags" in h["note"]
    assert all(r["flight"]["booking_url"] == "" for r in data["results"])


def test_one_cached_fare_gives_the_note_of_each_requests_bag_toggle(monkeypatch):
    """The fare is cached across toggle changes; the note is not. Toggle on,
    then off, then on again: three notes, one round of provider calls."""
    fp = DuffelShaped()
    on = _search(monkeypatch, fp)
    calls = fp.calls
    off = _search(monkeypatch, fp, filters={"include_bag": False})
    on_again = _search(monkeypatch, fp)
    assert fp.calls == calls                                      # the same cached fares all along
    note = lambda data: next(r for r in data["results"] if r["flight"]["id"] == "AMS-SK")["handoff"]["note"]
    assert note(on).endswith(COMPARE) and note(on_again) == note(on)
    assert note(off) == f"Opens SAS with your route, dates and travellers filled in. {NO_BAG_NOTE}"


def test_a_supplier_link_takes_precedence_on_the_same_fares(monkeypatch):
    data = _search(monkeypatch, DuffelShaped(supplier_url="https://partner.example.org/deal?id=7"))
    assert data["results"]
    for r in data["results"]:
        assert r["handoff"] == {"kind": "provider", "label": "Open on partner.example.org",
                                "url": "https://partner.example.org/deal?id=7", "note": PROVIDER_NOTE}


def test_the_comparison_figure_is_ticket_plus_bags_never_the_headline_total(monkeypatch):
    """The two-adult offer through /api/search, parking and fuel on: the
    card's headline includes the car, the note's figure does not — €588 =
    427.74 + 160.00, the number the airline's own site can match. The offer
    is synthetic (fictional carrier ZZ), so the airline table gets an entry
    for ZZ for the length of this test — without one there is no link."""
    offer = json.loads((FIXTURES / "synthetic_two_adults_offer.json").read_text("utf-8"))["data"]
    monkeypatch.setitem(AIRLINE_SITES, "ZZ",
                        AirlineSite(code="ZZ", name="Example Air", site_url="https://www.example.com/"))

    class SyntheticOffer:
        name = "synthetic-two-adult-offer"
        async def search_airport(self, origin, destination, departure_date, return_date=None, adults=1):
            if origin != "AMS":
                return []
            mapped = offer_to_flight(copy.deepcopy(offer), origin, destination)
            return [mapped.model_copy(update={"expires_at": None})]      # the fixture's expiry is long past

    data = _search(monkeypatch, SyntheticOffer(), departure_date="2026-12-08", return_date="2026-12-15")
    assert len(data["results"]) == 1
    card = data["results"][0]
    cost = card["cost"]
    assert (cost["ticket_eur"], cost["bag_eur"], cost["passengers"]) == (427.74, 160.0, 2)
    assert cost["parking_eur"] > 0 and cost["fuel_eur"] > 0
    assert cost["total_eur"] == round(427.74 + 160.0 + cost["parking_eur"] + cost["fuel_eur"], 2) > 587.74
    h = card["handoff"]
    assert (h["kind"], h["url"]) == ("site", "https://www.example.com/")
    assert "our €588 covers tickets and bags" in h["note"]
    figures = re.findall(r"€\d+", h["note"])
    assert figures == ["€588"]                                    # one figure, and it is not the headline
    assert f"€{round(cost['total_eur'])}" != "€588" and "€428" not in h["note"]


def test_mock_fares_carry_the_supplier_link_and_one_marked_mixed_fare(monkeypatch):
    """Mock mode: every card is a ``provider`` card on example.com — the
    old "book" link's replacement — and exactly one fare out of the marked
    airport carries the mixed-carriers flag."""
    import asyncio
    from datetime import date
    from app.flights.mock import MIXED_CARRIERS_EXAMPLE_ORIGIN, MockFlightProvider

    r = client.post("/api/search", json={"lat": 52.3127, "lon": 6.9291, "radius_minutes": 120,
                                         "destination": "ARN", "departure_date": "2026-07-01"})
    data = r.json()
    assert data["provider"] == "mock" and len(data["results"]) > 1
    for res in data["results"]:
        h = res["handoff"]
        assert (h["kind"], h["label"], h["note"]) == ("provider", "Open on example.com", PROVIDER_NOTE)
        assert h["url"] == res["flight"]["booking_url"] and h["url"].startswith("https://example.com/book/")
    marked = [res["flight"] for res in data["results"] if res["flight"]["mixed_carriers"]]
    assert len(marked) == 1 and marked[0]["origin"] == MIXED_CARRIERS_EXAMPLE_ORIGIN == "FMO"

    p = MockFlightProvider()
    for origin in ("FMO", "AMS", "DUS"):
        flights = asyncio.run(p.search_airport(origin, "ARN", date(2026, 7, 1)))
        assert [f.mixed_carriers for f in flights] == [origin == "FMO" and i == 0 for i in range(len(flights))]


# ---------- the page ----------

def test_the_page_has_no_book_wording_and_reads_only_the_handoff():
    js = (STATIC / "app.js").read_text("utf-8")
    assert "book ↗" not in js
    assert "booking_url" not in js                 # the browser renders the server's hand-off, nothing else
    assert "book-link" not in js and "book-link" not in (STATIC / "styles.css").read_text("utf-8")
    assert 'rel="noopener noreferrer"' in js
