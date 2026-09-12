# tests/core/test_types.py
"""Alan adi sozlesmesini kilitler: yeniden adlandirma tum tuketicileri kirar."""
from dataclasses import fields

from polybot.core.types import (BookLevel, BookSnapshot, Market, PriceTick,
                               Resolution)


def test_market_field_names():
    assert tuple(f.name for f in fields(Market)) == (
        "market_id", "slug", "asset", "horizon_s", "range_start",
        "range_end", "twap_window_s", "token_up", "token_down",
        "twap_lookback_s", "resolution_source", "twap_window_reason",
    )


def test_price_tick_field_names():
    assert tuple(f.name for f in fields(PriceTick)) == ("ts", "source", "symbol", "price")


def test_book_level_field_names():
    assert tuple(f.name for f in fields(BookLevel)) == ("price", "size")


def test_book_snapshot_field_names():
    assert tuple(f.name for f in fields(BookSnapshot)) == (
        "ts", "token_id", "bids", "asks", "seq",
    )


def test_resolution_field_names():
    assert tuple(f.name for f in fields(Resolution)) == (
        "market_id", "slug", "outcome", "resolved_at", "source",
    )
