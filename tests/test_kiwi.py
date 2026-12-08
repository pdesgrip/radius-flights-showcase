"""Kiwi (Tequila) adapter: dormant until a partnership lands, but its
contract must still be honest. No network calls."""
import asyncio
from datetime import date

from app.flights.kiwi import KiwiProvider


def test_round_trip_request_is_refused_honestly(caplog):
    """No round-trip mapping yet. Pricing a one-way fare as a round trip
    would be a silently wrong number; None routes the airport into the
    honest failed_airports path, and the log says why."""
    with caplog.at_level("WARNING", logger="radius.flights"):
        got = asyncio.run(KiwiProvider("key").search_airport(
            "AMS", "ARN", date(2026, 7, 1), return_date=date(2026, 7, 5)))
    assert got is None
    assert "no round-trip mapping" in caplog.text and "AMS" in caplog.text


def test_party_request_is_refused_not_priced_for_one_adult():
    """The dormant adapter was only ever mapped for one adult. Asked for a
    party it raises before any request — and through the safe wrapper that
    is the honest failed-airport path, never one-adult prices for two."""
    import pytest
    from app.flights.base import search_airport_safe

    with pytest.raises(NotImplementedError, match="one adult only"):
        asyncio.run(KiwiProvider("key").search_airport("AMS", "ARN", date(2026, 7, 1), adults=2))
    assert asyncio.run(search_airport_safe(KiwiProvider("key"), "AMS", "ARN", date(2026, 7, 1), adults=2)) is None
