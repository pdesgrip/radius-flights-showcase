"""Mock flight provider.

Deterministic (seeded by route + date), so the same search always returns the
same flights — sane UI, sane tests. Airline mixes per airport mirror reality.

Round trips: outbound and return legs are generated independently (the return
seeded by the reversed route + return date), then paired same-airline into
complete offers priced at 90% of the two one-way fares — mirroring how real
round trips undercut two singles.
"""

from __future__ import annotations

import hashlib
import random
from datetime import date, datetime, timedelta

from ..schemas import FlightOption, Leg
from .base import FlightProvider

AIRPORT_AIRLINES = {
    "AMS": [("KL", "KLM", 0.5), ("HV", "Transavia", 0.25), ("U2", "easyJet", 0.15), ("AF", "Air France", 0.1)],
    "RTM": [("HV", "Transavia", 0.7), ("U2", "easyJet", 0.3)],
    "EIN": [("FR", "Ryanair", 0.5), ("HV", "Transavia", 0.35), ("W6", "Wizz Air", 0.15)],
    "GRQ": [("HV", "Transavia", 1.0)],
    "DUS": [("EW", "Eurowings", 0.5), ("LH", "Lufthansa", 0.3), ("SK", "SAS", 0.2)],
    "FMO": [("LH", "Lufthansa", 0.7), ("EW", "Eurowings", 0.3)],
    "DTM": [("W6", "Wizz Air", 0.6), ("FR", "Ryanair", 0.4)],
    "CGN": [("EW", "Eurowings", 0.45), ("SK", "SAS", 0.2), ("W6", "Wizz Air", 0.2), ("LH", "Lufthansa", 0.15)],
    "NRN": [("FR", "Ryanair", 1.0)],
    "HAJ": [("LH", "Lufthansa", 0.5), ("EW", "Eurowings", 0.5)],
    "BRE": [("FR", "Ryanair", 0.5), ("LH", "Lufthansa", 0.5)],
    "HAM": [("EW", "Eurowings", 0.4), ("LH", "Lufthansa", 0.3), ("AY", "Finnair", 0.3)],
    "BRU": [("SN", "Brussels Airlines", 0.6), ("LH", "Lufthansa", 0.2), ("VY", "Vueling", 0.2)],
    "CRL": [("FR", "Ryanair", 0.8), ("W6", "Wizz Air", 0.2)],
}
LEGACY = {"KL", "LH", "SK", "SN", "AY", "AF"}
HUBS = {"AMS", "DUS", "BRU", "HAM"}

ROUND_TRIP_DISCOUNT = 0.90

# ONE deliberately marked fare: the first option out of this airport carries
# ``mixed_carriers`` — so the flag exists in mock data without pretending to
# infer anything from a connection. (Mock fares always carry a supplier
# link, and a supplier-link card never shows the mixed-carrier sentence, so
# in mock mode the flag is visible in the API response only.)
MIXED_CARRIERS_EXAMPLE_ORIGIN = "FMO"


def _rng(origin: str, destination: str, d: date) -> random.Random:
    seed = hashlib.sha256(f"{origin}|{destination}|{d.isoformat()}".encode()).digest()
    return random.Random(int.from_bytes(seed[:8], "big"))


def _pick(rng, pool):
    return rng.choices(pool, weights=[w for _, _, w in pool], k=1)[0]


def _one_way(origin: str, destination: str, d: date, pool_airport: str | None = None) -> list[dict]:
    """Raw one-way candidates. The airline pool comes from ``pool_airport``
    (default: the origin). Return legs of a round trip pass the HOME airport
    here — an airline flies its route both ways, and destination airports
    (ARN, BCN...) aren't in the home-region table."""
    pool_airport = pool_airport or origin
    if pool_airport not in AIRPORT_AIRLINES:
        return []
    rng = _rng(origin, destination, d)
    n = rng.randint(2, 4) if pool_airport in HUBS else rng.randint(1, 2)
    out = []
    for i in range(n):
        code, name, _ = _pick(rng, AIRPORT_AIRLINES[pool_airport])
        base = rng.randint(110, 150)
        direct = rng.random() < (0.75 if origin in HUBS else 0.6)
        stops = 0 if direct else 1
        via = [] if direct else [rng.choice(["FRA", "MUC", "CPH", "VIE"])]
        duration = base if direct else base + rng.randint(70, 160)
        dep_hour = rng.choice([6, 7, 8, 9, 10, 11, 13, 14, 16, 17, 19, 21])
        dep = datetime.combine(d, datetime.min.time()) + timedelta(
            hours=dep_hour, minutes=rng.choice([0, 15, 25, 40, 50]))
        legacy = code in LEGACY
        price = rng.uniform(140, 240) if legacy else rng.uniform(45, 130)
        if not direct:
            price *= 0.85
        out.append({
            "i": i, "code": code, "name": name,
            "leg": Leg(origin=origin, destination=destination, departure=dep,
                       arrival=dep + timedelta(minutes=duration),
                       duration_minutes=duration, stops=stops, via=via),
            "price": round(price),
            "bag_included": legacy,
            "bag_fee": 0.0 if legacy else round(rng.uniform(30, 60)),
        })
    return out


class MockFlightProvider(FlightProvider):
    name = "mock"

    async def search_airport(
        self,
        origin: str,
        destination: str,
        departure_date: date,
        return_date: date | None = None,
        adults: int = 1,
    ) -> list[FlightOption]:
        """The mock's party rule is plain and stated: each adult pays the
        one-adult fare and, when the bag isn't included, the one-adult bag
        fee — so ``adults=1`` is exactly the flights it always returned.
        No invented group discount. (That a QUOTED party fare is never
        multiplied on its way to the response is tested with a stub
        provider whose quotes are deliberately not linear.)"""
        outs = _one_way(origin, destination, departure_date)
        if return_date is None:
            return [
                FlightOption(
                    id=f"{origin}-{destination}-{departure_date}-{o['i']}",
                    origin=origin, destination=destination,
                    airline_code=o["code"], airline_name=o["name"],
                    legs=[o["leg"]], price_eur=o["price"] * adults,
                    bag_included=o["bag_included"], bag_fee_eur=o["bag_fee"] * adults,
                    booking_url=f"https://example.com/book/{origin}{destination}{o['i']}",
                    source="mock", passengers=adults,
                    mixed_carriers=origin == MIXED_CARRIERS_EXAMPLE_ORIGIN and o["i"] == 0,
                )
                for o in outs
            ]

        # Round trips: pair same-airline out/back into complete offers.
        rets = _one_way(destination, origin, return_date, pool_airport=origin)
        offers: list[FlightOption] = []
        for o in outs:
            matches = [r for r in rets if r["code"] == o["code"]]
            for j, r in enumerate(matches[:2]):  # at most two pairings per outbound
                price = round((o["price"] + r["price"]) * ROUND_TRIP_DISCOUNT)
                offers.append(
                    FlightOption(
                        id=f"{origin}-{destination}-{departure_date}-{return_date}-{o['i']}-{j}",
                        origin=origin, destination=destination,
                        airline_code=o["code"], airline_name=o["name"],
                        legs=[o["leg"], r["leg"]],
                        price_eur=price * adults,
                        bag_included=o["bag_included"],
                        bag_fee_eur=max(o["bag_fee"], r["bag_fee"]) * adults,
                        booking_url=f"https://example.com/book/{origin}{destination}rt{o['i']}{j}",
                        source="mock", passengers=adults,
                        mixed_carriers=origin == MIXED_CARRIERS_EXAMPLE_ORIGIN and o["i"] == 0 and j == 0,
                    )
                )
        return offers
