"""Sistem genelinde kullanilan cekirdek veri tipleri."""
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Market:
    market_id: str
    slug: str
    asset: str            # "btc", "eth", "sol", "xrp"
    horizon_s: int        # 900 (15dk) veya 300 (5dk)
    range_start: datetime
    range_end: datetime
    twap_window_s: int
    token_up: str
    token_down: str
    # Market'in kendi cryptoMarketConfig'inden okunan otoriter TWAP penceresi.
    # Konfig tasimayan event'lerde None; twap_window_s o durumda sabit ufuk
    # tablosundan (clock.twap_window_for) doldurulur. Kalibrasyon pencerenin
    # olculmus mu varsayilmis mi oldugunu bu alandan ayirt eder.
    twap_lookback_s: int | None = None
    resolution_source: str = ""
    # Pencerenin NEDEN olculmus ya da varsayilmis oldugu (bkz.
    # gamma.TWAP_*). YALNIZCA KESIF ANINDA doldurulur; arsivden yeniden
    # kurulan bir Market'te `None` olur ve bu "kaydedilmedi" demektir,
    # "olculdu" ya da "varsayildi" DEGIL - ucu ayri gerceklerdir.
    # Olculmus/varsayilmis ayrimini `twap_lookback_s` (None => varsayim)
    # zaten tasiyor ve o alan arsivde de duruyor; burasi yalnizca
    # varsayimin SEBEBINI tasir.
    twap_window_reason: str | None = None


@dataclass(frozen=True)
class PriceTick:
    ts: datetime
    source: str           # "polymarket_rtds" (Binance turevi, Chainlink degil)
    symbol: str           # "btcusdt" (RTDS sembol bicimi)
    price: float


@dataclass(frozen=True)
class BookLevel:
    price: float
    size: float


@dataclass(frozen=True)
class BookSnapshot:
    ts: datetime
    token_id: str
    bids: list[BookLevel]   # artan fiyat sirasi
    asks: list[BookLevel]   # artan fiyat sirasi
    seq: int


@dataclass(frozen=True)
class Resolution:
    """Bir marketin GERCEKTEN nasil kapandigi.

    Kalibrasyonun tek referansi budur; belirsiz bir sonucu tahminle doldurmak
    yerine hic Resolution uretilmez (bkz. gamma.parse_resolution).
    """
    market_id: str
    slug: str
    outcome: str          # "Up" | "Down"
    resolved_at: datetime
    source: str
