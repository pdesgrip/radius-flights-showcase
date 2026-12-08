"""Enrichment and filtering.

Turns a raw ``FlightOption`` (1..n legs) into the numbers scoring needs:

* **True cost** = ticket (already the whole trip's price) + bag + parking +
  round-trip fuel. For round trips, parking uses the REAL trip length from
  the dates — the estimate dropdown is only for one-way searches. A wanted
  bag whose price the airline didn't publish is UNKNOWN: it is left out of
  the total and flagged (``bag_unknown``), never costed as free.
* **Door-to-door** = the total travelling hours of the trip: each leg costs
  its airport buffer + flight time, plus the drive at each home-side end.
* **Directness** for scoring is the AVERAGE of the legs' components, so a
  direct-out/one-stop-back trip lands between clean and messy rather than
  being judged only by its worst leg.

Filters are hard constraints applied before scoring. ``depart_after`` and
``arrive_before`` judge the OUTBOUND; ``return_arrive_before`` is the
family-friendly "home by" filter on the return leg — anchored to the return
leg's own departure date so a red-eye landing after midnight correctly fails.
"Home" means the front door, not the terminal, at both ends of the trip:

* ``depart_after`` is "leave home after". The caller passes the home
  airport's drive time and check-in buffer; both are subtracted from the
  outbound take-off, and the result — the time the user must leave the
  house — is compared with HH:MM on the outbound date. The same 09:00
  take-off passes a 06:30 filter from a 20-minute airport with a 60-minute
  buffer and fails from a 90-minute airport with a 90-minute buffer.
* ``return_arrive_before`` adds the drive home to the landing time, so the
  same landing can pass from a 20-minute airport and fail from a 90-minute
  one. (``arrive_before`` on the outbound stays an airport time.)
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from .schemas import CostBreakdown, FlightOption, Leg, ReachableAirport, SearchFilters
from .scoring import directness_component

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
FUEL_EUR_PER_KM = 0.13
UNKNOWN_AIRLINE_COMFORT = 3.0

with open(DATA_DIR / "comfort.json", encoding="utf-8") as f:
    AIRLINES = json.load(f)


def airline_comfort(code: str) -> float:
    return float(AIRLINES.get(code, {}).get("comfort", UNKNOWN_AIRLINE_COMFORT))


def airline_is_low_cost(code: str) -> bool:
    return bool(AIRLINES.get(code, {}).get("low_cost", False))


def parking_days(flight: FlightOption, fallback_days: int) -> int:
    """Round trips: real calendar days the car sits, from the dates — dropped
    off on the outbound departure day, collected on the day the return leg
    LANDS at home (its arrival, not its departure: a red-eye that takes off
    day 2 and lands 00:30 on day 3 is collected on day 3). One-way: the
    user-supplied estimate (today's behaviour, unchanged)."""
    ret = flight.return_leg
    if ret is None:
        return max(fallback_days, 0)   # 0 = dropped off, no parking cost
    return max((ret.arrival.date() - flight.outbound.departure.date()).days + 1, 1)


def true_cost(
    flight: FlightOption,
    reachable: ReachableAirport,
    trip_days: int,
    include_bag: bool,
    include_parking: bool = True,
) -> CostBreakdown:
    """The whole party's cost of this trip. The ticket and the bag are party
    figures already (``flight.price_eur`` is the provider's quote for
    ``flight.passengers`` travellers, ``flight.bag_fee_eur`` their one-bag-
    each surcharge) — nothing here multiplies by the party. Parking and
    fuel are counted ONCE: one car drives to the airport and sits there,
    however many people are in it."""
    bag: float | None = 0.0
    bag_unknown = False
    if include_bag and not flight.bag_included:
        if flight.bag_fee_eur is None:
            bag, bag_unknown = None, True   # wanted, not included, unpriced
        else:
            bag = flight.bag_fee_eur
    if include_parking:
        days = parking_days(flight, trip_days)
        parking = round(reachable.airport.parking_eur_day * days, 2)
    else:
        parking = 0.0   # dropped off — no car sits at the airport
    fuel = round(reachable.drive_km * 2 * FUEL_EUR_PER_KM, 2)
    total = round(flight.price_eur + (bag or 0.0) + parking + fuel, 2)   # known part only
    return CostBreakdown(
        ticket_eur=flight.price_eur, bag_eur=bag, bag_unknown=bag_unknown,
        parking_eur=parking, fuel_eur=fuel, total_eur=total,
        passengers=flight.passengers,
        per_person_eur=round(total / flight.passengers, 2),   # of the known part, like the total
    )


def door_to_door_minutes(flight: FlightOption, reachable: ReachableAirport) -> int:
    """Total travelling minutes for the whole trip. One-way (one leg) is
    exactly the old formula; a round trip adds the return leg's buffer +
    flight plus the drive home."""
    legs_time = sum(reachable.airport.buffer_minutes + leg.duration_minutes
                    for leg in flight.legs)
    # One drive per home-side end: out to the airport, and (round trip) back.
    drives = reachable.drive_minutes * (2 if flight.is_round_trip else 1)
    # One-way keeps a single buffer only? No: one leg -> one buffer. Exactly
    # the previous drive + buffer + duration.
    return legs_time + drives


def trip_directness(flight: FlightOption) -> float:
    """Mean of the legs' non-linear directness components."""
    comps = [directness_component(leg.stops) for leg in flight.legs]
    return sum(comps) / len(comps)


def _hhmm(v: str) -> tuple[int, int]:
    h, m = v.split(":")
    return int(h), int(m)


def _arrives_by(leg: Leg, hhmm: str, extra_minutes: int = 0) -> bool:
    """True if the leg's arrival (plus ``extra_minutes`` of onward travel) is
    no later than HH:MM on the leg's own departure date. Next-day arrivals
    therefore fail — the overnight rule."""
    h, m = _hhmm(hhmm)
    limit = leg.departure.replace(hour=h, minute=m, second=0, microsecond=0)
    return leg.arrival + timedelta(minutes=extra_minutes) <= limit


def passes_filters(
    flight: FlightOption,
    filters: SearchFilters,
    home_drive_minutes: int = 0,
    home_buffer_minutes: int = 0,
) -> bool:
    """Hard constraints. ``home_drive_minutes`` is the drive between the
    front door and the home airport; ``home_buffer_minutes`` is that airport's
    check-in buffer. Together they turn ``depart_after`` into "leave home
    after" (take-off minus both); the drive alone turns
    ``return_arrive_before`` into "home by" (landing plus the drive). Both
    default to 0, so a caller that passes neither judges the airport times
    exactly as before."""
    if filters.direct_only and any(leg.stops > 0 for leg in flight.legs):
        return False
    if filters.min_comfort is not None and airline_comfort(flight.airline_code) < filters.min_comfort:
        return False
    if filters.exclude_low_cost and airline_is_low_cost(flight.airline_code):
        return False
    out = flight.outbound
    if filters.depart_after:
        # "Leave home after": the front door, not the gate. Anchored to the
        # outbound date, so a red-eye you'd have to leave for the evening
        # before fails too.
        h, m = _hhmm(filters.depart_after)
        earliest = out.departure.replace(hour=h, minute=m, second=0, microsecond=0)
        leave_home = out.departure - timedelta(minutes=home_drive_minutes + home_buffer_minutes)
        if leave_home < earliest:
            return False
    if filters.arrive_before and not _arrives_by(out, filters.arrive_before):
        return False
    if filters.return_arrive_before:
        ret = flight.return_leg
        if ret is not None and not _arrives_by(
            ret, filters.return_arrive_before, extra_minutes=home_drive_minutes
        ):
            return False
    return True
