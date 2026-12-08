"""The booking hand-off: where a card can send someone to look for the fare.

Limited and honest on purpose. We cannot reproduce a fare on anybody's
site, so a card never says "book": it offers, at most, ONE link and a note
that says what the link does and what to compare.

Three kinds, in this order of precedence:

  provider  the flight-data supplier attached a link to this very fare
            (``FlightOption.booking_url``). Shown as "Open on <hostname>"
            — the hostname is the only thing we know about where it goes.
  search    the airline's own site, opened on a PREFILLED search (route,
            dates, travellers). Only for an airline whose URL pattern has
            been opened and seen to work — recorded in ``verified``.
  site      the airline's own site, homepage or search form. The traveller
            enters the trip themselves.

An airline that is not in ``AIRLINE_SITES`` gets no link at all: never a
guessed homepage. The table is keyed by IATA code only and knows nothing
about which supplier produced a fare.

The hand-off is built PER CARD when a response is assembled (app.main),
never when a fare is mapped or cached: its note depends on the request's
bag toggle and the card's cost state, and a cached fare outlives both.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from urllib.parse import quote, urlsplit, urlunsplit

import idna   # pinned in constraints.txt; a direct dependency of httpx, so always in the production install

from .schemas import FlightOption, Handoff

SEARCH_LABEL = "Search on airline site"
SITE_LABEL = "Visit airline website"

PROVIDER_NOTE = "Opens the link our flight-data supplier attached to this fare."
MIXED_CARRIERS_NOTE = ("This itinerary includes flights marketed by another airline. "
                       "You may not find the exact combination on the airline's site.")
BAG_UNKNOWN_NOTE = ("Our figure excludes checked bags, whose price we couldn't get; "
                    "the airline may include them in a fare or sell them separately.")
NO_BAG_NOTE = "Prices and seats on the airline's site may differ."

_TEMPLATE_FIELDS = {"origin", "destination", "outbound", "inbound", "adults"}
_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_OPTIONAL_GROUP = re.compile(r"\[([^\[\]]*)\]")


@dataclass(frozen=True)
class AirlineSite:
    code: str                 # IATA, upper
    name: str
    site_url: str             # the airline's booking homepage, label "Visit airline website"
    search_template: str | None = None   # verified prefilled search, label "Search on airline site"
    verified: str | None = None          # "2026-10-28 PC+phone (Paul)" — None when no template

    def __post_init__(self) -> None:
        """A template is a claim that the URL works. It needs its evidence
        (``verified``: when, on what, by whom) and may only use the fields
        ``build_handoff`` fills — so a bad entry fails when the module is
        imported, never while a search is being answered. ``{inbound}`` must
        sit in a [bracketed] group: the part a one-way search leaves out."""
        if self.code != self.code.upper() or not self.code:
            raise ValueError(f"AirlineSite code must be an upper-case IATA code: {self.code!r}")
        if self.search_template is None:
            return
        if not self.verified:
            raise ValueError(f"{self.code}: a search_template needs a verified string (date, devices, who)")
        fields = set(_PLACEHOLDER.findall(self.search_template))
        if not fields <= _TEMPLATE_FIELDS:
            raise ValueError(f"{self.code}: unknown template field(s) {sorted(fields - _TEMPLATE_FIELDS)}")
        if "inbound" in _PLACEHOLDER.findall(_OPTIONAL_GROUP.sub("", self.search_template)):
            raise ValueError(f"{self.code}: {{inbound}} must be inside a [bracketed] optional group")


# How to add an airline: one entry. ``site_url`` alone gives "Visit airline
# website". Add ``search_template`` ONLY after the built URL has been opened
# on a phone and landed on the prefilled search — and write that down in
# ``verified``. SAS: youths/children/infants stay 0 until the app has them.
AIRLINE_SITES: dict[str, AirlineSite] = {site.code: site for site in (
    AirlineSite(
        code="SK", name="SAS", site_url="https://www.flysas.com/en/",
        search_template=("https://www.flysas.com/en/book-new/revenue/flights"
                         "?origin={origin}&destination={destination}&outboundDate={outbound}"
                         "[&inboundDate={inbound}]&adults={adults}&youths=0&children=0&infants=0"),
        verified="2026-10-28 PC+phone (Paul)",
    ),
    AirlineSite(code="KL", name="KLM", site_url="https://www.klm.nl/"),
    AirlineSite(code="LH", name="Lufthansa", site_url="https://www.lufthansa.com/"),
    AirlineSite(code="LO", name="LOT", site_url="https://www.lot.com/nl/en"),
    AirlineSite(code="HV", name="Transavia",
                site_url="https://www.transavia.com/en-NL/book-a-flight/flights/search/"),
)}


def _fill(template: str, values: dict[str, str | None]) -> str:
    """The template with every value percent-encoded (nothing is "safe": a
    value containing & or # can never add or cut a parameter). A [bracketed]
    group is dropped whole when one of its fields has no value."""
    def group(match: re.Match) -> str:
        part = match.group(1)
        return "" if any(values.get(name) is None for name in _PLACEHOLDER.findall(part)) else part

    kept = _OPTIONAL_GROUP.sub(group, template)
    return _PLACEHOLDER.sub(lambda m: quote(str(values[m.group(1)]), safe=""), kept)


_ASCII_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.?")


def _supplier_link(raw: str) -> tuple[str, str] | None:
    """A supplier-attached link we are willing to show, as (hostname for the
    label, URL to open) — or None, and the airline table decides instead.

    It must be an absolute http(s) URL with a hostname and no embedded
    credentials (``user:pass@host`` is how a link dresses up as another
    site). The hostname is taken in its ASCII form, so an internationalised
    look-alike shows as ``xn--…`` instead of posing as a familiar name — and
    the URL we hand out is REBUILT around that same host: the label and the
    destination can't disagree. Anything that doesn't parse, or whose host
    doesn't convert, is treated as absent.

    The conversion is the ``idna`` package's UTS-46 mapping, non-transitional
    — what browsers do. Python's built-in "idna" codec is the older
    IDNA 2003: it turns ``straße.example`` into ``strasse.example``, a
    DIFFERENT site than the one a browser opens for that link, so the label
    and the destination would both have named the wrong host."""
    if not isinstance(raw, str) or not raw or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return None
    try:
        parts = urlsplit(raw)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        if parts.username is not None or parts.password is not None:
            return None
        host = idna.encode(parts.hostname, uts46=True).decode("ascii").lower()
        port = parts.port           # ValueError on a port that isn't one
    except (ValueError, UnicodeError):   # idna.IDNAError is a UnicodeError: the airline table decides
        return None
    if not _ASCII_HOST.fullmatch(host):
        return None                 # IPv6 literals and odd characters: not a name we can show honestly
    netloc = host if port is None else f"{host}:{port}"
    return host, urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _eur(amount: float) -> str:
    """Whole euros, halves up — the same rounding as the card's own figures."""
    return f"€{math.floor(amount + 0.5)}"


def _comparison(flight: FlightOption, include_bag: bool, bag_unknown: bool) -> str:
    """What to hold against the airline's price. The only figure of ours the
    airline can match is TICKET PLUS BAGS — never the ticket alone when bags
    are wanted, and never the card's headline, which adds parking and fuel.
    It describes what to compare; it does not predict what the airline's
    site will show first."""
    if not include_bag:
        return NO_BAG_NOTE
    if bag_unknown or (not flight.bag_included and flight.bag_fee_eur is None):
        return BAG_UNKNOWN_NOTE
    figure = flight.price_eur + (0.0 if flight.bag_included else flight.bag_fee_eur)
    return (f"Compare the same flights with one checked bag per traveller: our {_eur(figure)} "
            "covers tickets and bags; the airline may include bags in a fare or sell them separately.")


def build_handoff(flight: FlightOption, *, adults: int, include_bag: bool,
                  bag_unknown: bool) -> Handoff | None:
    """The one link this card may offer, or None.

    ``adults`` and ``include_bag`` are the REQUEST's; ``bag_unknown`` is this
    card's cost state. The link goes to ``flight.airline_code`` — the airline
    the card is named after (the offer's owner, or failing that the first
    segment's marketing carrier), which is why no note ever says who issues
    the ticket. A supplier link, when valid, wins over everything and gets
    only its own note: it may open a third party's site, where "the
    airline's site" would be false."""
    supplier = _supplier_link(flight.booking_url)
    if supplier is not None:
        host, url = supplier
        return Handoff(kind="provider", label=f"Open on {host}", url=url, note=PROVIDER_NOTE)

    site = AIRLINE_SITES.get((flight.airline_code or "").upper())
    if site is None:
        return None
    if site.search_template:
        back = flight.return_leg
        url = _fill(site.search_template, {
            "origin": flight.origin.upper(),
            "destination": flight.destination.upper(),
            "outbound": flight.outbound.departure.date().isoformat(),
            "inbound": back.departure.date().isoformat() if back is not None else None,
            "adults": str(int(adults)),
        })
        kind, label = "search", SEARCH_LABEL
        opening = f"Opens {site.name} with your route, dates and travellers filled in."
    else:
        url, kind, label = site.site_url, "site", SITE_LABEL
        opening = f"Opens the {site.name} website. You'll need to enter the route and dates yourself."
    sentences = [opening, _comparison(flight, include_bag, bag_unknown)]
    if flight.mixed_carriers:
        sentences.append(MIXED_CARRIERS_NOTE)
    return Handoff(kind=kind, label=label, url=url, note=" ".join(sentences))
