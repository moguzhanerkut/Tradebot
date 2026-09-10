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
