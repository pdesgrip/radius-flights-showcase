"""Shared data models.

Everything that crosses a module boundary is a typed model, so providers can
be swapped without touching scoring or the API.

A trip is a LIST OF LEGS. Today that's one leg (one-way) or two (round trip,
out + back). The list shape is deliberate future-proofing: a mix-and-match
provider or multi-city search later just makes longer lists — no rewrite.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

# 24h clock, zero-padded: the only shape the time filters accept. Anything
# else is a 422 at the door, never a ValueError deep in the filter code.
HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class Airport(BaseModel):
    iata: str
    name: str
    city: str
    country: str
    lat: float
    lon: float
    buffer_minutes: int = Field(description="Recommended arrive-before-departure buffer")
    parking_eur_day: float


class GeocodeResult(BaseModel):
    """One candidate location for a free-text place query."""
    name: str
    lat: float
    lon: float


class ReachableAirport(BaseModel):
    """An airport plus how hard it is to get to from the user's location."""
    airport: Airport
    drive_minutes: int
    drive_km: int
    # When this airport's fares were fetched from the provider (UTC) — set
    # by the search for the airports it served, None for one that was
    # rate-limited or failed. The UI turns it into "prices checked N min ago".
    fetched_at: datetime | None = None


class Leg(BaseModel):
    """One flight journey: A to B on a day, possibly with stops."""
    origin: str
    destination: str
    departure: datetime
    arrival: datetime
    duration_minutes: int
    stops: int
    via: list[str] = []


class FlightOption(BaseModel):
    """A bookable trip as one provider offers it: one price, 1..n legs.

    ``origin`` is the home-side airport — where the car gets parked. For a
    round trip the last leg arrives back there by construction (two-slice
    offers), which is what keeps the parking/fuel story coherent.
    """
    id: str
    origin: str
    destination: str
    airline_code: str
    airline_name: str
    legs: list[Leg] = Field(min_length=1)
    # The PARTY's ticket: the provider's one price for all ``passengers``
    # together, whole trip, taxes in. Never a per-person fare, and never a
    # one-adult fare multiplied — the provider quoted this party.
    price_eur: float
    # True only when EVERY passenger has a checked bag on EVERY segment: one
    # traveller's included bag never covers another's.
    bag_included: bool
    # Tri-state, and a PARTY figure. Included fare -> 0.0 (nothing extra to
    # pay). Not included -> the surcharge for one checked bag per traveller
    # across the whole trip: the sum of the services needed to cover each
    # traveller's missing allowance (not "one bag × passengers"), or None =
    # unknown. Unknown for one traveller is unknown for the party — never a
    # partial sum. The default is None on purpose: a provider that never
    # priced the bag must read as "unknown", never as "free".
    bag_fee_eur: float | None = None
    # True once a provider was actually asked about the bag (the offer was
    # refreshed). Then an unknown fee means "no checked-bag price is
    # available through our data — the airline may still sell one"; False +
    # unknown means "nobody asked" (past the lookup cap, or the lookup
    # failed). Wording and tests only: dedupe treats every unknown alike.
    bag_fee_checked: bool = False
    # The provider's own expiry for this offer (aware UTC), when it states
    # one. A cached offer past it is dropped on read, never shown. None =
    # no expiry known (mock, Kiwi): never dropped on that account.
    expires_at: datetime | None = None
    booking_url: str = ""
    source: str = ""  # which provider produced this option (duffel, kiwi, mock)
    # True when some segment is MARKETED by another airline than
    # ``airline_code`` — known from a present, non-empty marketing code that
    # differs; a missing code is not evidence and never sets it. Says
    # nothing about who operates a flight. The hand-off note uses it: the
    # airline's own site may not sell this exact combination.
    mixed_carriers: bool = False
    # How many adults ``price_eur`` and ``bag_fee_eur`` are for. Entries
    # cached before party sizes existed read as 1 — and can never be served
    # to a larger party, because the party is part of the cache key.
    passengers: int = Field(default=1, ge=1)

    @property
    def outbound(self) -> Leg:
        return self.legs[0]

    @property
    def return_leg(self) -> Leg | None:
        return self.legs[1] if len(self.legs) > 1 else None

    @property
    def is_round_trip(self) -> bool:
        return len(self.legs) > 1


class ScoreBreakdown(BaseModel):
    cost: float
    time: float
    comfort: float
    directness: float


class CostBreakdown(BaseModel):
    """The trip's cost for the whole party. Ticket and bag are party figures;
    parking and fuel are counted ONCE — one car, however many travel."""
    ticket_eur: float
    bag_eur: float | None          # None = wanted, not included, price unknown
    bag_unknown: bool = False      # True -> total_eur EXCLUDES the bag
    parking_eur: float
    fuel_eur: float
    total_eur: float
    passengers: int = 1
    # total_eur / passengers. With bag_unknown it is the per-person share of
    # the KNOWN part, exactly as total_eur is the known part.
    per_person_eur: float


class Handoff(BaseModel):
    """The one link a card may offer, and the note that says what it does
    (see app/handoff.py). ``provider`` = a link the flight-data supplier
    attached to the fare; ``search`` = the airline's site on a verified
    prefilled search; ``site`` = the airline's site, trip to be entered by
    hand. ``label`` is plain text — never "book" — and the page adds its own
    arrow. Never a promise that our fare carries over."""
    kind: Literal["provider", "search", "site"]
    label: str
    url: str
    note: str


class ScoredFlight(BaseModel):
    """A trip after enrichment and scoring — what the API returns."""
    flight: FlightOption
    from_airport: ReachableAirport
    comfort: float
    cost: CostBreakdown
    door_to_door_minutes: int
    score: float
    breakdown: ScoreBreakdown
    # Built per card when the response is assembled, from the request's
    # adults and bag toggle and this card's cost — never cached with the
    # fare. None = no link for this airline (and nothing is rendered).
    handoff: Handoff | None = None


class SearchFilters(BaseModel):
    direct_only: bool = False
    min_comfort: float | None = None
    exclude_low_cost: bool = False
    include_bag: bool = True
    include_parking: bool = True   # off = dropped off, no car at the airport
    depart_after: str | None = Field(
        default=None, pattern=HHMM,
        description="HH:MM, earliest time to leave home for the outbound (take-off minus airport buffer and drive)",
    )
    arrive_before: str | None = Field(
        default=None, pattern=HHMM, description="HH:MM, outbound arrival"
    )
    return_arrive_before: str | None = Field(
        default=None, pattern=HHMM, description="HH:MM, return-leg arrival — the 'home by' filter"
    )


class SearchRequest(BaseModel):
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lon: float = Field(ge=-180, le=180, allow_inf_nan=False)
    radius_minutes: int = Field(default=120, ge=15, le=300)
    destination: str = Field(
        min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$",
        description="IATA airport code, e.g. ARN",
    )
    departure_date: date
    return_date: date | None = Field(
        default=None, description="Set for a round trip; omit for one-way"
    )
    trip_days: int = Field(
        default=4, ge=0, le=60,   # 0 = no parking (dropped off / not returning)
        description="Parking estimate for ONE-WAY searches; round trips compute it from the dates",
    )
    # Adults only (children and infants need ages — a later batch). Nine is
    # the airlines' ceiling for one order, as Duffel's Orders reference
    # states it; the provider is asked for the whole party in ONE request.
    adults: int = Field(default=1, ge=1, le=9, description="Number of adult travellers, 1..9")
    filters: SearchFilters = SearchFilters()
    # Finite AND bounded: 1e400 parses to inf, and a finite 1e307 overflows
    # to inf inside scoring — both produced a 200 full of null scores. A
    # weight is a proportion the UI expresses as 0..100; 0..1000 leaves
    # room, anything else is a 422.
    weights: dict[str, Annotated[float, Field(allow_inf_nan=False, ge=0, le=1000)]] | None = Field(
        default=None, description="Per-component weights (cost/time/comfort/directness), each 0..1000"
    )

    @model_validator(mode="after")
    def _return_after_departure(self):
        if self.return_date is not None and self.return_date <= self.departure_date:
            raise ValueError("return_date must be after departure_date")
        return self


class SearchResponse(BaseModel):
    airports_in_radius: list[ReachableAirport]
    airports_out_of_radius: list[ReachableAirport]
    results: list[ScoredFlight]
    hidden_by_filters: int
    failed_airports: list[str] = []
    # Airports NOT attempted because the flight provider's quota would not
    # have let the request out before the search deadline — distinct from
    # failed: nothing went wrong, the minute is spent. One window, so one
    # reset figure for all of them.
    rate_limited: list[str] = []
    rate_limit_reset_seconds: int = 0
    # Airports a quota token was available for but no connection slot came
    # free in time — the minute is not spent, nothing went wrong: retry.
    busy_airports: list[str] = []
    drive_times_estimated: bool = False
    # The destination's own IATA code when it lies inside the driving radius:
    # it is listed in airports_in_radius (it IS in reach) but was never asked
    # for flights to itself. None when the destination is out of range. On
    # its own it says nothing about why results are empty — the page treats
    # "the destination was the only airport in reach" as this field set AND
    # airports_in_radius holding exactly that one airport.
    skipped_destination: str | None = None
    provider: str
    # The party this response was built for — the UI labels cards, footer
    # and status from here, never from whatever the form shows by now.
    adults: int = 1
    # True only under APP_ENV=demo: every fare in this response is fictional
    # and every drive time a straight-line estimate. The page shows its demo
    # banner when told so — here, or by the data-demo attribute the server
    # puts on the page itself in demo mode — never on its own.
    demo: bool = False
