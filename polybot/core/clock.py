"""Zaman ve TWAP penceresi hesaplari. Ag bagimliligi yoktur."""
from datetime import datetime, timedelta, timezone

_TWAP_WINDOWS = {900: 60, 300: 30}


def utc_now() -> datetime:
    """Timezone-aware simdiki UTC zamani."""
    return datetime.now(timezone.utc)


def twap_window_for(horizon_s: int) -> int:
    """Market ufkuna karsilik gelen TWAP ortalama penceresi (saniye).

    15dk -> 60sn, 5dk -> 30sn. Baska ufuk desteklenmez.
    """
    try:
        return _TWAP_WINDOWS[horizon_s]
    except KeyError:
        raise ValueError(f"desteklenmeyen ufuk: {horizon_s}s") from None


def _require_aware(value: datetime, name: str) -> None:
    """Naive datetime sessizce yerel saat gibi hesaplanir; UTC farki kadar kayar."""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError(f"{name} timezone-aware olmali, naive datetime verildi")


def twap_progress(now: datetime, range_end: datetime, twap_window_s: int) -> float:
    """TWAP penceresinin ne kadarinin gerceklestigi: 0.0 ile 1.0 arasi.

    Pencere range_end'den twap_window_s once acilir. Pencere acilmadan once
    0.0, kapandiktan sonra 1.0 doner.

    twap_window_s pozitif olmali ve iki datetime de timezone-aware olmali;
    aksi halde ValueError.
    """
    if twap_window_s <= 0:
        raise ValueError(f"twap_window_s pozitif olmali: {twap_window_s}")
    _require_aware(now, "now")
    _require_aware(range_end, "range_end")
    window_start = range_end - timedelta(seconds=twap_window_s)
    elapsed = (now - window_start).total_seconds()
    if elapsed <= 0:
        return 0.0
    if elapsed >= twap_window_s:
        return 1.0
    return elapsed / twap_window_s
