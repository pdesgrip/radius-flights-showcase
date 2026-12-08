"""Kiwi.com (Tequila) adapter.

Set ``KIWI_API_KEY`` and the app uses live data instead of the mock —
no other change needed. Register at https://tequila.kiwi.com to get a
key (free; affiliate model).

This adapter maps Kiwi's response shape into our ``FlightOption``
contract. Field mapping is based on Tequila's /v2/search endpoint —
verify against current docs when you wire in your key, and mind the
terms of service around caching fare data.
"""

from __future__ import annotations

import logging
from datetime import date, datetime

import httpx

from ..schemas import FlightOption, Leg
from .base import FlightProvider

logger = logging.getLogger("radius.flights")

SEARCH_URL = "https://api.tequila.kiwi.com/v2/search"


class KiwiProvider(FlightProvider):
    name = "kiwi-tequila"

    def __init__(self, api_key: str):
        self._key = api_key

    async def search_airport(
        self,
        origin: str,
        destination: str,
        departure_date: date,
        return_date: date | None = None,
        adults: int = 1,
    ) -> list[FlightOption] | None:
        if adults != 1:
            # This adapter is dormant and has only ever been mapped for one
            # adult: whether Tequila's ``price`` and ``bags_price`` are party
            # figures can't be checked without a live response. Refusing is
            # the honest failed_airports path; returning one-adult prices
            # for a party would be a silently wrong total.
            raise NotImplementedError(
                f"the kiwi adapter prices one adult only (asked for {adults})")
        if return_date is not None:
            # No round-trip mapping yet. Returning one-way fares as if they
            # were round trips would be a silently wrong price — the one
            # number this product exists to get right. None = the honest
            # failed_airports path ("couldn't search X"), never a wrong €.
            logger.warning(
                "kiwi adapter has no round-trip mapping yet: origin=%s dest=%s "
                "— reporting the airport as failed rather than pricing one-way fares",
                origin, destination,
            )
            return None
        d = departure_date.strftime("%d/%m/%Y")
        params = {
            "fly_from": origin,
            "fly_to": destination,
            "date_from": d,
            "date_to": d,
            "curr": "EUR",
            "limit": 20,
            "sort": "price",
        }
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(
                SEARCH_URL, params=params, headers={"apikey": self._key}
            )
            r.raise_for_status()
            data = r.json()

        out: list[FlightOption] = []
        for item in data.get("data", []):
            routes = item.get("route", [])
            stops = max(len(routes) - 1, 0)
            via = [leg["flyTo"] for leg in routes[:-1]] if stops else []
            dep = datetime.fromisoformat(item["local_departure"].replace("Z", "+00:00"))
            arr = datetime.fromisoformat(item["local_arrival"].replace("Z", "+00:00"))
            bags_price = item.get("bags_price", {}) or {}
            bag_fee = float(bags_price.get("1", 0.0))
            out.append(
                FlightOption(
                    id=str(item.get("id", "")),
                    origin=origin,
                    destination=destination,
                    airline_code=(item.get("airlines") or ["??"])[0],
                    airline_name=(item.get("airlines") or ["Unknown"])[0],
                    legs=[Leg(
                        origin=origin, destination=destination,
                        departure=dep.replace(tzinfo=None),
                        arrival=arr.replace(tzinfo=None),
                        duration_minutes=int(item.get("duration", {}).get("total", 0) / 60),
                        stops=stops, via=via,
                    )],
                    price_eur=float(item.get("price", 0.0)),
                    bag_included=bag_fee == 0.0,
                    bag_fee_eur=bag_fee,
                    booking_url=item.get("deep_link", ""),
                    source="kiwi",
                )
            )
        return out
