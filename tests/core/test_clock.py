# tests/core/test_clock.py
from datetime import datetime, timedelta, timezone

import pytest

from polybot.core.clock import twap_progress, twap_window_for, utc_now


def test_utc_now_is_timezone_aware():
    assert utc_now().tzinfo is not None


def test_twap_window_15m_is_60s():
    assert twap_window_for(900) == 60


def test_twap_window_5m_is_30s():
    assert twap_window_for(300) == 30


def test_twap_window_unknown_horizon_raises():
    with pytest.raises(ValueError):
        twap_window_for(3600)


def test_progress_zero_before_window_opens():
    end = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
    now = end - timedelta(seconds=120)      # pencere daha acilmadi
    assert twap_progress(now, end, 60) == 0.0


def test_progress_half_at_window_midpoint():
    end = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
    now = end - timedelta(seconds=30)       # 60sn pencerenin 30sn'si gecti
    assert twap_progress(now, end, 60) == pytest.approx(0.5)


def test_progress_one_at_and_after_end():
    end = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
    assert twap_progress(end, end, 60) == 1.0
    assert twap_progress(end + timedelta(seconds=5), end, 60) == 1.0


def test_progress_zero_exactly_at_window_open():
    """Pencerenin acildigi an tam sinir: ilerleme 0.0 olmali."""
    end = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
    now = end - timedelta(seconds=60)       # pencere tam bu an aciliyor
    assert twap_progress(now, end, 60) == 0.0


def test_progress_rejects_non_positive_window():
    """Gecersiz pencere sessizce 0.0 donmemeli; fiyatlama motorunu yanlisliga surukler."""
    end = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        twap_progress(end, end, 0)
    with pytest.raises(ValueError):
        twap_progress(end, end, -60)


def test_progress_rejects_naive_now():
    """Naive yerel saat sessizce hesaplanirsa TWAP UTC farki kadar kayar."""
    end = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="now"):
        twap_progress(datetime(2026, 9, 10, 11, 59, 30), end, 60)


def test_progress_rejects_naive_range_end():
    now = datetime(2026, 9, 10, 11, 59, 30, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="range_end"):
        twap_progress(now, datetime(2026, 9, 10, 12, 0, 0), 60)


def test_progress_rejects_both_naive():
    """Iki taraf da naive olunca sessizce hesaplaniyordu; artik hata."""
    with pytest.raises(ValueError):
        twap_progress(
            datetime(2026, 9, 10, 11, 59, 30),
            datetime(2026, 9, 10, 12, 0, 0),
            60,
        )
