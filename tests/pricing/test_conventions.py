from datetime import datetime, timedelta, timezone

import pytest

from polybot.core.types import PriceTick
from polybot.pricing.conventions import StrikeConvention, strike_from_ticks

T0 = datetime(2026, 9, 11, 12, 0, 0, tzinfo=timezone.utc)


def _ticks(pairs):
    return [PriceTick(T0 + timedelta(seconds=s), "polymarket_rtds", "btcusdt", p)
            for s, p in pairs]


def test_spot_convention_takes_last_tick_at_or_before_open():
    t = _ticks([(-3, 100.0), (-1, 101.0), (+2, 999.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.SPOT_AT_OPEN) == 101.0


def test_twap_convention_averages_the_lookback_window():
    t = _ticks([(-90, 1.0), (-40, 100.0), (-20, 200.0), (+5, 999.0)])
    # [-60, 0] penceresine yalnizca -40 ve -20 giriyor
    got = strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN)
    assert got == pytest.approx(150.0)


def test_twap_excludes_ticks_before_the_lookback():
    t = _ticks([(-120, 1.0), (-30, 50.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN) == 50.0


def test_returns_none_without_usable_ticks():
    assert strike_from_ticks([], T0, 60.0, StrikeConvention.SPOT_AT_OPEN) is None
    future_only = _ticks([(+1, 5.0)])
    assert strike_from_ticks(future_only, T0, 60.0, StrikeConvention.SPOT_AT_OPEN) is None


def test_twap_returns_none_when_window_has_no_ticks():
    t = _ticks([(-300, 1.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN) is None


def test_unsorted_input_is_handled():
    t = _ticks([(-1, 101.0), (-3, 100.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.SPOT_AT_OPEN) == 101.0


# --- Brief'in otesinde eklenen sinir testleri -------------------------------

def test_tick_exactly_at_open_counts_for_both_conventions():
    """"Aralik basindaki fiyat" - tam T0'daki tick dahildir."""
    t = _ticks([(-10, 100.0), (0, 200.0), (+1, 999.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.SPOT_AT_OPEN) == 200.0
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN) == pytest.approx(150.0)


def test_twap_window_start_is_inclusive():
    """Pencere [T0 - W, T0] kapali araliktir; tam sinirdaki tick sayilir."""
    t = _ticks([(-60, 100.0), (-30, 200.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN) == pytest.approx(150.0)


def test_twap_ignores_future_ticks():
    t = _ticks([(-30, 100.0), (+1, 999.0), (+50, 999.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN) == 100.0


def test_twap_is_unweighted_arithmetic_mean_regardless_of_order():
    """Sirasiz girdi ayni ortalamayi vermeli - siralamaya bagimlilik yok."""
    pairs = [(-5, 3.0), (-50, 1.0), (-20, 2.0)]
    got = strike_from_ticks(_ticks(pairs), T0, 60.0, StrikeConvention.TWAP_AT_OPEN)
    assert got == pytest.approx(2.0)


def test_two_conventions_can_disagree():
    """Ikisi ayni sayiyi vermek zorunda degil; Gorev 7 hangisi dogru diye olcer."""
    t = _ticks([(-50, 100.0), (-2, 110.0)])
    spot = strike_from_ticks(t, T0, 60.0, StrikeConvention.SPOT_AT_OPEN)
    twap = strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN)
    assert spot == 110.0
    assert twap == pytest.approx(105.0)
    assert spot != twap


def test_no_default_convention():
    """Konvansiyon acikca verilmeli - sessiz bir varsayilan tahmini kodlardi."""
    with pytest.raises(TypeError):
        strike_from_ticks(_ticks([(-1, 100.0)]), T0, 60.0)


def test_non_positive_window_raises():
    with pytest.raises(ValueError):
        strike_from_ticks(_ticks([(-1, 100.0)]), T0, 0.0, StrikeConvention.TWAP_AT_OPEN)


def test_convention_members_are_exactly_the_two_readings():
    assert {c.name for c in StrikeConvention} == {"SPOT_AT_OPEN", "TWAP_AT_OPEN"}
