"""Fiyatlama katmaninin ortak girdi kontrolleri.

Bu katmanda girdi hatasi HER ZAMAN ValueError'dir. Cagiran taraf bozuk bir
marketi tek bir `except ValueError` ile atlayabilsin diye: naive datetime'in
TypeError firlatmasi ya da NaN'in sessizce NaN fiyat uretmesi bu sozlesmeyi
bozar ve "atla" yolunu calismaz hale getirir.
"""
from datetime import datetime
from math import isfinite, isnan


def require_aware(value: datetime, name: str) -> None:
    """Naive datetime sessizce yerel saat gibi hesaplanir; UTC farki kadar kayar."""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError(f"{name} timezone-aware olmali, naive datetime verildi")


def require_finite(value: float, name: str) -> None:
    """NaN ve sonsuz degerler karsilastirmalari sessizce False yapar.

    Ornegin `NaN < 0` False'tur: NaN bir sigma tum dogrulamalardan gecer ve
    fiyat NaN olarak doner. Bu, atlanmasi gereken marketi atlanmis gostermez.
    """
    if not isfinite(value):
        raise ValueError(f"{name} sonlu bir sayi olmali: {value}")


def require_positive(value: float, name: str, *, allow_inf: bool = False) -> None:
    """Pozitif esik kontrolu; NaN acikca reddedilir.

    `allow_inf=True` "sinir yok" anlamindaki `math.inf`'e izin verir.
    """
    if isnan(value):
        raise ValueError(f"{name} NaN olamaz")
    if not allow_inf and not isfinite(value):
        raise ValueError(f"{name} sonlu bir sayi olmali: {value}")
    if value <= 0:
        raise ValueError(f"{name} pozitif olmali: {value}")
