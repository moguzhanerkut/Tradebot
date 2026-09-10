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
