"""Duffel adapter (https://duffel.com).

Set ``DUFFEL_API_KEY`` and the app uses live fares from Duffel. Sign up is
free and self-serve, with a sandbox you develop against at zero cost — you
only pay (~$3) per actual booking.

Duffel's search is a TWO-STEP flow, and pricing a bag is a THIRD:

  1. POST /air/offer_requests with the trip (origin, destination, date,
     passengers — the whole party in ONE request, one {"type": "adult"}
     per adult), ``return_offers=true`` for priced offers inline.
  2. Each offer = a buyable itinerary. An offer has slices; a slice has
     segments. One-way search = one slice.
  3. GET /air/offers/{id}?return_available_services=true for the offers we
     keep: ONLY the single-offer endpoint documents that parameter, so the
     offer-request response never carries purchasable extras. (Live
     incident: the POST used to send it, nothing came back, and every fare
     was silently costed with a FREE bag.) The GET returns the WHOLE offer,
     and Duffel documents that a retrieved offer may carry a different
     price than the search did — so the refresh is applied as one snapshot:
     price, bag allowance and bag fee together (``OfferRefresh``). An empty
     available_services list can also mean Duffel doesn't support
     ancillaries for that airline, so an unpriced bag is "no price
     available through our data", never "the airline sells no bag". The
     aggregator decides which offers are worth the extra call (see
     cached_lookups).

Mapping notes, verified against a real sandbox response:
  * Prices are EUR (total_currency on the offer). total_amount includes tax
    and is the price "for all passengers" (Duffel's Offers schema): the
    PARTY's ticket, never multiplied here.
  * Baggage allowance lives at segments[].passengers[].baggages[], entries
    like {"type": "checked", "quantity": 1}, one entry per passenger
    (``passenger_id``). A fare with a checked bag needs no extra fee. A
    carry-on-only fare does — and its price comes from the offer's
    available_services (type "baggage", metadata.type "checked"), where
    each service names the segments and passengers it covers.
  * The party. Duffel assigns the passenger ids (offer ``passengers[].id``)
    and refers to them from the segments and the services. Everything about
    bags is worked out per passenger × segment: "included" means every
    passenger on every segment, and the surcharge is the sum of the
    services needed to cover each traveller's missing allowance — see
    ``_party_bag_fee``.
"""

from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timezone
from typing import NamedTuple

import httpx

from ..schemas import FlightOption, Leg
from .base import FlightProvider, OfferGone, OfferRefresh
from .quota import SearchQuota

logger = logging.getLogger("radius.flights")

OFFER_REQUESTS_URL = "https://api.duffel.com/air/offer_requests"
OFFERS_URL = "https://api.duffel.com/air/offers"
DUFFEL_VERSION = "v2"
_ISO_DUR = re.compile(r"P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?", re.IGNORECASE)


def _parse_iso_duration(value: str | None) -> int:
    """ISO-8601 duration (e.g. 'PT2H10M') -> minutes. 0 if unparseable."""
    if not value:
        return 0
    m = _ISO_DUR.fullmatch(value.strip())
    if not m:
        return 0
    days, hours, mins = (int(g or 0) for g in m.groups())
    return days * 1440 + hours * 60 + mins


def _local(dt_str: str) -> datetime:
    """Duffel emits local times like '2026-07-01T06:30:00' (naive)."""
    return datetime.fromisoformat(dt_str.replace("Z", "+00:00")).replace(tzinfo=None)


def _offer_segments(offer: dict) -> list[dict]:
    """Every segment of every slice, in trip order."""
    return [seg for sl in offer.get("slices") or [] for seg in sl.get("segments") or []]


def _passenger_ids(offer: dict) -> list[str | None]:
    """The offer's roster: one entry per passenger, in the offer's order.

    A PARTY (two or more entries in the offer's ``passengers``) must name
    every passenger with a non-empty id, all distinct — bags are matched to
    travellers by id, and two entries sharing one would collapse two
    travellers into one set of cells while still counting as two. Anything
    else is a malformed offer: ValueError, so the search skips the offer
    (logged) and a refresh drops the fare. Never a priced guess.

    ONE passenger is the only case allowed to be anonymous (None): a single
    entry without an id, or no passenger list at all with at most one
    ``passenger_id`` on the segments — the shape of hand-built one-adult
    payloads. No list but several ids on the segments is a party nobody
    declared: malformed."""
    listed = offer.get("passengers")
    if isinstance(listed, list) and listed:
        ids = [p.get("id") if isinstance(p, dict) else None for p in listed]
        if len(ids) == 1:
            return [ids[0] if isinstance(ids[0], str) and ids[0] else None]
        if any(not isinstance(i, str) or not i for i in ids):
            raise ValueError("a party offer lists a passenger without an id")
        if len(set(ids)) != len(ids):
            raise ValueError("a party offer lists the same passenger id twice")
        return ids
    on_segments = {
        p.get("passenger_id")
        for seg in _offer_segments(offer)
        for p in seg.get("passengers") or []
        if isinstance(p.get("passenger_id"), str) and p.get("passenger_id")
    }
    if len(on_segments) > 1:
        raise ValueError("the offer names several passengers on its segments but lists none")
    return [next(iter(on_segments))] if on_segments else [None]


def _has_checked_bag(segment: dict, passenger_id: str | None, sole: bool) -> bool:
    """True if THIS passenger's fare includes at least one checked bag on
    this segment. In a party an allowance counts only for the passenger its
    entry names: an entry without a ``passenger_id``, or naming someone not
    asked about, is credited to nobody — one traveller's included bag never
    covers another's. ``sole`` (a party of one) keeps the one-adult reading
    for everything that CAN'T contradict it: an entry without an id is that
    passenger's, and when the roster's own id is unknown (None) every entry
    is. But an entry that explicitly names a DIFFERENT passenger than the
    one on the roster is somebody else's allowance, in a party of one as in
    any other: credited to nobody."""
    for p in segment.get("passengers") or []:
        entry_id = p.get("passenger_id")
        if sole:
            named = isinstance(entry_id, str) and entry_id != ""
            if named and passenger_id is not None and entry_id != passenger_id:
                continue
        elif entry_id != passenger_id:
            continue
        for bag in p.get("baggages") or []:
            if bag.get("type") == "checked" and int(bag.get("quantity", 0)) > 0:
                return True
    return False


def _missing_cells(roster: list[str | None], segments: list[dict]) -> list[list[int]]:
    """Per passenger (roster order), the indexes of the segments where that
    passenger has NO included checked bag — the cells that need purchased
    coverage. A passenger with no entry on a segment has no bag there."""
    sole = len(roster) == 1
    return [[i for i, seg in enumerate(segments) if not _has_checked_bag(seg, pid, sole)]
            for pid in roster]


def _expires_at(offer: dict) -> datetime | None:
    """The offer's ``expires_at`` ('2026-09-27T08:30:00.000000Z') as an
    aware UTC datetime, or None when absent or unreadable. Kept on the
    flight so a cached offer that has expired is dropped on read rather
    than shown."""
    raw = offer.get("expires_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _bag_included(offer: dict) -> bool:
    """A checked bag is "included" only if EVERY passenger has one on EVERY
    segment of EVERY leg. Raises ValueError on a malformed roster."""
    segments = _offer_segments(offer)
    return bool(segments) and not any(_missing_cells(_passenger_ids(offer), segments))


def _offer_price(offer: dict) -> float:
    """The offer's total (EUR — the caller guards the currency). Present,
    finite and above zero, or ValueError: a MISSING total_amount used to
    read as a €0 ticket that would have won every ranking, and "NaN" or a
    negative string parsed without complaint."""
    raw = offer.get("total_amount")
    if raw is None:
        raise ValueError("total_amount missing")
    amount = float(raw)   # ValueError on garbage
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError(f"total_amount is not a positive finite number: {raw!r}")
    return amount


# The exact cover below enumerates every subset of the cells that still need
# a bag (2^n masks). A problem larger than its cap is not priced, never
# truncated: unknown beats a number that leaves cells out.
#
# Per passenger (the usual case: every service names one traveller) the
# cells are that passenger's segments, capped here.
MAX_COVER_SEGMENTS = 10
# When a service couples travellers (one price naming several passengers)
# the cells are passenger × segment pairs in ONE problem, capped here. Two
# passengers on a two-stop return is 2 × 6 = 12. Provisional: no real
# coupled offer has been observed yet.
MAX_JOINT_COVER_CELLS = 16


class _BagService(NamedTuple):
    """One purchasable checked-bag service: its price, and the passengers
    (roster indexes) and segments (trip indexes) it covers. One purchase
    covers all of them — a service naming two travellers is priced once."""
    amount: float
    passengers: frozenset[int]
    segments: frozenset[int]


def _bag_services(offer: dict, roster: list[str | None], segments: list[dict]) -> list[_BagService]:
    """The offer's checked-bag services we can rely on, each with what it
    covers. Fail closed on everything uncertain:

    * type "baggage", metadata.type "checked", priced in EUR, a finite
      amount >= 0 — as before;
    * ``maximum_quantity``, when stated, must allow at least one purchase
      (absent = purchasable: hand-built one-adult payloads carry none);
    * ``segment_ids``: absent = the whole offer, an explicit empty list =
      nothing; ids that are not this offer's segments are ignored;
    * ``passenger_ids``: an explicit empty list = nobody. In a PARTY an
      absent list is NOT "everyone": nothing documents that, and reading it
      so would let one €40 service cover nine travellers — the service is
      left out, and the bag ends unknown unless others complete the cover.
      Ids that are not on the roster are ignored. With ONE passenger an
      absent list means that passenger (the one-adult behaviour), and a
      stated list must name them when their id is known."""
    sole = len(roster) == 1
    seg_index = {seg.get("id"): i for i, seg in enumerate(segments) if seg.get("id")}
    pax_index = {pid: i for i, pid in enumerate(roster) if pid is not None}
    out: list[_BagService] = []
    for s in offer.get("available_services") or []:
        if s.get("type") != "baggage":
            continue
        if (s.get("total_currency") or "").upper() != "EUR":
            continue  # non-EUR or unlabelled price would corrupt the true-cost total (fail closed, like the offer)
        if (s.get("metadata") or {}).get("type") != "checked":
            continue
        try:
            amount = float(s.get("total_amount"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(amount) or amount < 0:
            continue  # garbage must never reach the cache or the JSON response
        quantity = s.get("maximum_quantity")
        if quantity is not None:
            try:
                if int(quantity) < 1:
                    continue   # listed, but not one unit can be bought
            except (TypeError, ValueError):
                continue
        seg_ids = s.get("segment_ids")
        if seg_ids is None:
            covered_segments = frozenset(range(len(segments)))
        else:
            covered_segments = frozenset(seg_index[i] for i in seg_ids if i in seg_index)
        pax_ids = s.get("passenger_ids")
        if pax_ids is None:
            covered_passengers = frozenset({0}) if sole else frozenset()
        elif sole and roster[0] is None:
            covered_passengers = frozenset({0}) if pax_ids else frozenset()
        else:
            covered_passengers = frozenset(pax_index[i] for i in pax_ids if i in pax_index)
        if covered_segments and covered_passengers:
            out.append(_BagService(amount, covered_passengers, covered_segments))
    return out


def _min_cover(full: int, services: list[tuple[float, int]]) -> float | None:
    """Cheapest set of ``services`` (price, bitmask of cells covered) whose
    union is ``full`` — or None when no combination covers every cell.
    EXACT, not greedy: a €20 service for the outbound plus a €25 service
    for both segments must price at 25, not 45 (greedy took both)."""
    best = [math.inf] * (full + 1)
    best[0] = 0.0
    for mask in range(full + 1):        # masks only grow, so ascending order is a topological order
        if best[mask] == math.inf:
            continue
        for amount, cover in services:
            new = mask | cover
            if best[mask] + amount < best[new]:
                best[new] = best[mask] + amount
    return best[full] if best[full] < math.inf else None


def _party_bag_fee(offer: dict) -> float | None:
    """The PARTY's checked-bag surcharge — one checked bag per traveller
    across the WHOLE trip — from the offer's available_services, or None
    when it can't be priced completely.

    It is "the sum of the services required to cover each traveller's
    missing allowance", deliberately not "one bag × passengers": travellers
    can hold different allowances, and a service can cover one traveller on
    one direction (as in a real two-adult quote: four €40 services, one per
    passenger per direction — €160 for two) or several at once.

    The cells are passenger × segment pairs where that passenger's fare
    includes no checked bag. Each usable service (``_bag_services``) is
    reduced to the missing cells it covers. Then:

    * DECOMPOSED — no service covers missing cells of two travellers: one
      exact cover per passenger over that passenger's missing segments
      (MAX_COVER_SEGMENTS each), summed. A party of one always lands here,
      and it is the one-adult computation unchanged.
    * JOINT — some service spans travellers, so per-passenger covers would
      pay for it twice: one exact cover over all the missing cells,
      MAX_JOINT_COVER_CELLS at most.

    A problem over its cap, or a cell no service covers, makes the whole
    party's bag None: unknown is not free, and a partial party total is a
    wrong total. No segments -> None; nothing missing -> 0.0. Raises
    ValueError on a malformed roster (see ``_passenger_ids``)."""
    segments = _offer_segments(offer)
    if not segments:
        return None
    roster = _passenger_ids(offer)
    missing = _missing_cells(roster, segments)
    needed = {(p, seg) for p, segs in enumerate(missing) for seg in segs}
    if not needed:
        return 0.0   # every traveller already carries a bag on every segment: nothing to buy
    reduced: list[tuple[float, frozenset[tuple[int, int]]]] = []
    for service in _bag_services(offer, roster, segments):
        cells = frozenset((p, seg) for p in service.passengers for seg in service.segments
                          if (p, seg) in needed)
        if cells:
            reduced.append((service.amount, cells))

    coupled = any(len({p for p, _ in cells}) > 1 for _, cells in reduced)
    if not coupled:
        total = 0.0
        for p, segs in enumerate(missing):
            if not segs:
                continue
            if len(segs) > MAX_COVER_SEGMENTS:
                return None  # never truncate the cover
            bit = {seg: 1 << k for k, seg in enumerate(segs)}
            mine = [(amount, sum(bit[seg] for _, seg in cells))
                    for amount, cells in reduced if next(iter(cells))[0] == p]
            cost = _min_cover((1 << len(segs)) - 1, mine)
            if cost is None:
                return None  # this traveller can't be covered: the party's bag is unknown
            total += cost
        return round(total, 2)

    if len(needed) > MAX_JOINT_COVER_CELLS:
        return None  # never truncate the cover
    bit = {cell: 1 << k for k, cell in enumerate(sorted(needed))}
    cost = _min_cover((1 << len(needed)) - 1,
                      [(amount, sum(bit[cell] for cell in cells)) for amount, cells in reduced])
    return None if cost is None else round(cost, 2)


def offer_to_flight(offer: dict, origin: str, destination: str) -> FlightOption | None:
    """Map ONE Duffel offer to our FlightOption contract. None if malformed
    or priced in a currency we don't handle."""
    # Currency guard: the whole pipeline is EUR. The sandbox returns EUR, but
    # live mode across markets may not — and a GBP fare read as EUR silently
    # corrupts the one number this product exists to get right. Skip anything
    # that isn't explicitly EUR (a missing field also fails closed).
    if (offer.get("total_currency") or "").upper() != "EUR":
        return None

    slices = offer.get("slices") or []
    if not slices:
        return None

    legs: list[Leg] = []
    all_segments: list[dict] = []
    for sl in slices:
        segments = sl.get("segments") or []
        if not segments:
            return None
        all_segments.extend(segments)
        first, last = segments[0], segments[-1]
        dep = _local(first["departing_at"])
        arr = _local(last["arriving_at"])
        duration_min = _parse_iso_duration(sl.get("duration"))
        if duration_min == 0:
            duration_min = max(int((arr - dep).total_seconds() // 60), 0)
        legs.append(Leg(
            origin=(first.get("origin") or {}).get("iata_code", origin),
            destination=(last.get("destination") or {}).get("iata_code", destination),
            departure=dep,
            arrival=arr,
            duration_minutes=duration_min,
            stops=len(segments) - 1,
            via=[v for v in
                 ((seg.get("destination") or {}).get("iata_code", "") for seg in segments[:-1])
                 if v],
        ))

    first_seg = all_segments[0]
    owner = offer.get("owner") or {}
    mkt = first_seg.get("marketing_carrier") or {}
    airline_code = owner.get("iata_code") or mkt.get("iata_code", "??")
    airline_name = owner.get("name") or mkt.get("name", "Unknown")
    # Mixed carriers: some segment is MARKETED by another airline than the
    # one the card is named after. Only a present, non-empty marketing code
    # that differs is evidence; a missing code never is, and neither is an
    # unknown airline_code ("??"). Operating carriers are a different fact
    # and are not looked at.
    marketed_by = {code.upper() for code in
                   ((seg.get("marketing_carrier") or {}).get("iata_code") for seg in all_segments)
                   if isinstance(code, str) and code.strip()}
    mixed_carriers = airline_code != "??" and bool(marketed_by - {str(airline_code).upper()})

    # A checked bag is "included" only if EVERY passenger has one on EVERY
    # segment of EVERY leg. Otherwise the party's surcharge comes from
    # available_services when present (the single-offer GET) and is UNKNOWN
    # (None) when not — never 0.0. A malformed roster raises here, and the
    # offer is skipped by offers_to_flights.
    passengers = len(_passenger_ids(offer))
    bag_included = _bag_included(offer)
    bag_fee = 0.0 if bag_included else _party_bag_fee(offer)

    return FlightOption(
        id=offer.get("id", ""),
        origin=origin,
        destination=destination,
        airline_code=airline_code,
        airline_name=airline_name,
        legs=legs,
        price_eur=_offer_price(offer),   # EUR (guarded above), incl. tax; whole trip, ALL passengers; raises on garbage
        bag_included=bag_included,
        bag_fee_eur=bag_fee,
        expires_at=_expires_at(offer),
        booking_url="",  # Duffel attaches no link to an offer; the hand-off comes from app/handoff.py
        source="duffel",
        passengers=passengers,
        mixed_carriers=mixed_carriers,
    )


def offers_to_flights(offers: list[dict], origin: str, destination: str) -> list[FlightOption]:
    """Map every offer we can; skip the ones we can't. The house failure
    policy, applied per offer: one malformed offer (a missing, zero, NaN or
    negative total_amount, a segment missing departing_at) must not sink the
    whole airport — the other offers are real, bookable answers. The skip
    is logged with the exception so the terminal shows WHAT was wrong,
    never silent."""
    return _map_offers(offers, origin, destination)[0]


def _map_offers(offers: list[dict], origin: str, destination: str) -> tuple[list[FlightOption], int, int]:
    """``offers_to_flights`` plus HOW MANY offers did not make it, by reason:
    ``malformed`` — the mapping raised (logged per offer, with what was
    wrong); ``unsupported`` — ``offer_to_flight`` returned None: an offer we
    deliberately don't handle (not priced in EUR, or without slices or
    segments), set aside by a guard rather than failing on an error. The
    provider needs both counts: an airport whose offers were all lost has
    not answered "no flights" — it has failed."""
    out: list[FlightOption] = []
    malformed = unsupported = 0
    for offer in offers:
        try:
            mapped = offer_to_flight(offer, origin, destination)
        except Exception:
            malformed += 1
            offer_id = offer.get("id") if isinstance(offer, dict) else None
            logger.warning(
                "skipping malformed Duffel offer: id=%s origin=%s dest=%s",
                offer_id, origin, destination, exc_info=True,
            )
            continue
        if mapped is None:
            unsupported += 1
        else:
            out.append(mapped)
    return out, malformed, unsupported


_GONE_HINTS = ("expired", "no_longer_available", "not_found", "not_available")


def _says_gone(r: httpx.Response) -> bool:
    """True when the provider's answer means the offer can't be bought any
    more: 404/410 outright, or a 4xx (not a 429 — that is rate limiting)
    whose error code/type/title says expired or no longer available."""
    if r.status_code in (404, 410):
        return True
    if not (400 <= r.status_code < 500) or r.status_code == 429:
        return False
    try:
        errors = (r.json() or {}).get("errors") or []
    except Exception:
        return False
    for e in errors:
        if not isinstance(e, dict):
            continue
        text = " ".join(str(e.get(k) or "") for k in ("code", "type", "title")).lower()
        if any(hint in text for hint in _GONE_HINTS):
            return True
    return False


def refresh_from_payload(payload: dict, flight: FlightOption) -> OfferRefresh:
    """Map a single-offer GET body to an ``OfferRefresh`` for ``flight`` —
    or raise ``OfferGone``. Same fail-closed guards as the search-time
    mapping (EUR only; price present, finite, > 0; a usable passenger
    roster), plus three identity checks: the refreshed offer must carry the
    id we asked for, its slices must have the same segment counts as the
    fare we hold — a different shape means it is not the trip we priced —
    and it must be for the same number of passengers: a price for another
    party is not this fare's price. The bag state comes from the same
    functions as the first mapping, so the two can't disagree."""
    offer = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(offer, dict):
        raise OfferGone("refreshed offer has no data")
    if offer.get("id") != flight.id:
        raise OfferGone(f"refreshed offer id {offer.get('id')!r} is not {flight.id!r}")
    if (offer.get("total_currency") or "").upper() != "EUR":
        raise OfferGone(f"refreshed offer priced in {offer.get('total_currency')!r}, not EUR")
    try:
        price = _offer_price(offer)
    except (TypeError, ValueError) as exc:
        raise OfferGone(f"refreshed offer has no usable price: {exc}") from exc
    slices = offer.get("slices") or []
    shape = [len(sl.get("segments") or []) if isinstance(sl, dict) else 0 for sl in slices]
    expected = [leg.stops + 1 for leg in flight.legs]
    if shape != expected:
        raise OfferGone(f"refreshed offer shape {shape} differs from the fare's {expected}")
    try:
        passengers = len(_passenger_ids(offer))
    except ValueError as exc:
        raise OfferGone(f"refreshed offer has an unusable passenger list: {exc}") from exc
    if passengers != flight.passengers:
        raise OfferGone(f"refreshed offer is for {passengers} passenger(s), the fare for {flight.passengers}")
    included = _bag_included(offer)
    return OfferRefresh(
        price_eur=price,
        bag_included=included,
        bag_fee_eur=0.0 if included else _party_bag_fee(offer),
        expires_at=_expires_at(offer),
    )


class NoUsableOffers(RuntimeError):
    """The airport returned offers and not one of them can be shown: each
    was malformed (the mapping raised), unsupported (not in EUR, or without
    slices or segments) or for another number of passengers than the search
    asked for — in any combination. A failure, not "no flights": the
    airport flies the route, we just can't show a fare from this answer."""


class PartyMismatch(NoUsableOffers):
    """The pure case: nothing was malformed or unsupported — every offer
    the airport returned was for a different number of passengers than
    asked for."""


class DuffelProvider(FlightProvider):
    name = "duffel"

    def __init__(
        self,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
        quota: SearchQuota | None = None,
    ):
        self._key = api_key
        self._transport = transport   # tests inject httpx.MockTransport; live = None
        # One quota per provider instance, and the instance is one per
        # process (config.flight_providers is cached): every concurrent
        # search draws on the same window. Tests inject one with a fake clock.
        self.search_quota = quota or SearchQuota(name="duffel")

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self._transport)

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._key}",
            "Duffel-Version": DUFFEL_VERSION,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def search_airport(
        self,
        origin: str,
        destination: str,
        departure_date: date,
        return_date: date | None = None,
        adults: int = 1,
    ) -> list[FlightOption]:
        """ONE offer request for the whole party — never one per person and
        never one adult multiplied: the offers' ``total_amount`` is then the
        party's fare as the airline prices it."""
        slices = [{
            "origin": origin,
            "destination": destination,
            "departure_date": departure_date.isoformat(),
        }]
        if return_date is not None:
            slices.append({
                "origin": destination,
                "destination": origin,
                "departure_date": return_date.isoformat(),
            })
        payload = {
            "data": {
                "slices": slices,
                "passengers": [{"type": "adult"} for _ in range(adults)],
                "cabin_class": "economy",
            }
        }
        # return_offers: priced offers inline. Purchasable extras (the bag
        # price) are NOT available here — see refresh_offer.
        params = {"return_offers": "true"}
        async with self._client(30) as client:
            r = await client.post(
                OFFER_REQUESTS_URL, json=payload, params=params, headers=self._headers()
            )
            self.search_quota.observe(r.headers)   # limit / remaining / reset, on every answer
            r.raise_for_status()
            data = r.json()

        offers = (data.get("data") or {}).get("offers") or []
        flights, malformed, unsupported = _map_offers(offers, origin, destination)
        # Three ways an offer is lost: malformed (the mapping raised),
        # unsupported (not in EUR, no slices — set aside on purpose) and
        # mismatched (a fare for another party must never be shown as this
        # party's). ONE line per airport with the three counts (codes and
        # counts only) — the per-offer "skipping malformed" lines say WHAT
        # was wrong, this one says how much of the answer is gone. When
        # offers came back and nothing is left, for any combination of the
        # three, the airport FAILED: an empty list would read as "no flights
        # on this route". No offers at all stays an honest empty answer.
        kept = [f for f in flights if f.passengers == adults]
        mismatched = len(flights) - len(kept)
        if malformed or unsupported or mismatched:
            logger.warning(
                "offers dropped: provider=%s origin=%s dest=%s adults=%d "
                "malformed=%d unsupported=%d mismatched=%d",
                self.name, origin, destination, adults, malformed, unsupported, mismatched,
            )
            if not kept:
                failure = NoUsableOffers if (malformed or unsupported) else PartyMismatch
                raise failure(
                    f"none of the offers from {origin} can be shown for {adults} adult(s): "
                    f"{malformed} malformed, {unsupported} unsupported, "
                    f"{mismatched} for another passenger count")
        return kept

    async def refresh_offer(self, flight: FlightOption) -> OfferRefresh:
        """Retrieve this offer again via the single-offer GET — the only
        endpoint that returns available_services — and report it as one
        snapshot: current price, bag allowance, bag fee.

        Verdicts: a 404/410, or a 4xx whose error says the offer expired or
        is no longer available, and any refreshed payload that fails the
        guards (non-EUR, unusable price, another offer's id, a different
        segment shape, unreadable JSON) raise ``OfferGone`` — the fare is
        dropped. Other HTTP failures raise as they are; the aggregator's safe
        wrapper keeps the fare with its bag unknown, plus a warning. Never a
        failed airport either way."""
        params = {"return_available_services": "true"}
        async with self._client(15) as client:
            r = await client.get(
                f"{OFFERS_URL}/{flight.id}", params=params, headers=self._headers()
            )
        if _says_gone(r):
            raise OfferGone(f"HTTP {r.status_code}: the offer is no longer available")
        r.raise_for_status()
        try:
            payload = r.json()
            return refresh_from_payload(payload, flight)
        except OfferGone:
            raise
        except Exception as exc:   # unreadable JSON, or a shape the guards didn't anticipate
            raise OfferGone(f"malformed refreshed offer: {exc!r}") from exc
