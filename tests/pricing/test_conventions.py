import math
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
    # -120 disarida; ortalama yalnizca -50 ve -30'dan gelir
    t = _ticks([(-120, 1.0), (-50, 40.0), (-30, 60.0)])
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
    t = _ticks([(-40, 100.0), (-30, 100.0), (+1, 999.0), (+50, 999.0)])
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


# --- Veri yeterliligi esikleri (fix turu 1) ---------------------------------

def test_spot_refuses_a_stale_tick():
    """RTDS susarsa 40 dakikalik fiyat guvenle strike diye donmemeli."""
    stale = _ticks([(-2400, 100.0)])
    assert strike_from_ticks(stale, T0, 60.0, StrikeConvention.SPOT_AT_OPEN) is None


def test_spot_staleness_defaults_to_the_twap_window():
    """Varsayilan sinir window_s: TWAP dalinin zaten sahip oldugu sinir."""
    inside = _ticks([(-60, 100.0)])          # tam sinirda: kabul
    outside = _ticks([(-61, 100.0)])         # bir saniye disarida: red
    assert strike_from_ticks(inside, T0, 60.0, StrikeConvention.SPOT_AT_OPEN) == 100.0
    assert strike_from_ticks(outside, T0, 60.0, StrikeConvention.SPOT_AT_OPEN) is None
    # 5dk market (window 30s) daha sikidir - esik pencereyle olceklenir
    assert strike_from_ticks(inside, T0, 30.0, StrikeConvention.SPOT_AT_OPEN) is None


def test_spot_staleness_bound_is_caller_owned():
    stale = _ticks([(-2400, 100.0)])
    assert strike_from_ticks(stale, T0, 60.0, StrikeConvention.SPOT_AT_OPEN,
                             max_staleness_s=3600.0) == 100.0
    # Sinirsizlik ancak ACIKCA istenir; sessiz bir sinirsiz yol yok
    assert strike_from_ticks(stale, T0, 60.0, StrikeConvention.SPOT_AT_OPEN,
                             max_staleness_s=math.inf) == 100.0
    assert strike_from_ticks(stale, T0, 60.0, StrikeConvention.SPOT_AT_OPEN,
                             max_staleness_s=10.0) is None


def test_twap_refuses_a_single_tick_window():
    """Tek tick'lik "TWAP" sayisal olarak spot'tur; Gorev 7 bunu yanlis
    okur - iki konvansiyon anlasti sanir, oysa orada veri yoktur."""
    t = _ticks([(-2, 100.0)])
    spot = strike_from_ticks(t, T0, 60.0, StrikeConvention.SPOT_AT_OPEN)
    twap = strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN)
    assert spot == 100.0
    assert twap is None


def test_twap_gap_then_one_tick_is_refused():
    """-60 ile -3 arasi bosluk, -2'de tek tick: kapsama yok."""
    t = _ticks([(-300, 10.0), (-2, 100.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN) is None


def test_min_ticks_is_caller_owned():
    t = _ticks([(-2, 100.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.TWAP_AT_OPEN,
                             min_ticks=1) == 100.0
    dense = _ticks([(-40, 100.0), (-20, 200.0)])
    assert strike_from_ticks(dense, T0, 60.0, StrikeConvention.TWAP_AT_OPEN,
                             min_ticks=3) is None
    assert strike_from_ticks(dense, T0, 60.0, StrikeConvention.TWAP_AT_OPEN,
                             min_ticks=2) == pytest.approx(150.0)


def test_min_ticks_does_not_constrain_spot():
    """SPOT tanimi geregi tek tick kullanir; min_ticks onu baglamaz."""
    t = _ticks([(-2, 100.0)])
    assert strike_from_ticks(t, T0, 60.0, StrikeConvention.SPOT_AT_OPEN,
                             min_ticks=5) == 100.0


def test_invalid_thresholds_raise():
    t = _ticks([(-2, 100.0)])
    with pytest.raises(ValueError):
        strike_from_ticks(t, T0, 60.0, StrikeConvention.SPOT_AT_OPEN, min_ticks=0)
    with pytest.raises(ValueError):
        strike_from_ticks(t, T0, 60.0, StrikeConvention.SPOT_AT_OPEN,
                          max_staleness_s=0.0)
    with pytest.raises(ValueError):
        strike_from_ticks(t, T0, 60.0, StrikeConvention.SPOT_AT_OPEN,
                          max_staleness_s=float("nan"))
    with pytest.raises(ValueError):
        strike_from_ticks(t, T0, float("nan"), StrikeConvention.SPOT_AT_OPEN)


def test_naive_datetime_raises_value_error_not_type_error():
    """Cagiran `except ValueError` ile bozuk marketi atlayabilmeli."""
    naive_open = datetime(2026, 9, 11, 12, 0, 0)
    with pytest.raises(ValueError):
        strike_from_ticks(_ticks([(-2, 100.0)]), naive_open, 60.0,
                          StrikeConvention.SPOT_AT_OPEN)
    naive_tick = [PriceTick(datetime(2026, 9, 11, 11, 59, 58),
                            "polymarket_rtds", "btcusdt", 100.0)]
    with pytest.raises(ValueError):
        strike_from_ticks(naive_tick, T0, 60.0, StrikeConvention.SPOT_AT_OPEN)
