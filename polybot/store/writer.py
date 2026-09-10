"""Arsiv yazici. Sicak yolda tamponlar, periyodik olarak DuckDB'ye yazar."""
import logging
from pathlib import Path

import duckdb

from polybot.core.types import BookSnapshot, Market, PriceTick
from polybot.store.schema import SCHEMA

log = logging.getLogger(__name__)


class Archive:
    def __init__(self, data_dir: Path, flush_every: int = 500) -> None:
        data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(str(data_dir / "polybot.duckdb"))
        # TIMESTAMPTZ okumalari makinenin yerel saatine cevrilmesin; hep UTC donsun.
        self._con.execute("SET TimeZone='UTC'")
        for stmt in SCHEMA:
            self._con.execute(stmt)
        self._flush_every = flush_every
        self._prices: list[tuple] = []
        self._books: list[tuple] = []
        self._trades: list[tuple] = []

    def write_market(self, m: Market) -> None:
        """Marketi kaydeder. Ayni slug tekrar gelirse yok sayilir."""
        self._con.execute(
            "INSERT INTO markets VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (slug) DO NOTHING",
            [m.market_id, m.slug, m.asset, m.horizon_s, m.range_start,
             m.range_end, m.twap_window_s, m.token_up, m.token_down],
        )

    def write_price(self, t: PriceTick) -> None:
        self._prices.append((t.ts, t.source, t.symbol, t.price))
        self._maybe_flush()

    def write_book(self, s: BookSnapshot) -> None:
        for lvl in s.bids:
            self._books.append((s.ts, s.token_id, "bid", lvl.price, lvl.size, s.seq))
        for lvl in s.asks:
            self._books.append((s.ts, s.token_id, "ask", lvl.price, lvl.size, s.seq))
        self._maybe_flush()

    def write_trade(self, ts, token_id: str, price: float, size: float,
                    side: str, fee_rate_bps: float | None = None) -> None:
        """Gerceklesen islem (`last_trade_price`). Faz 3 kalibrasyonu icin."""
        self._trades.append((ts, token_id, price, size, side, fee_rate_bps))
        self._maybe_flush()

    def _maybe_flush(self) -> None:
        # Trade'ler de sayilir: sayilmasaydi yalnizca trade akan bir donemde
        # tampon esige hic ulasmaz ve kayitlar kapanisa kadar diske inmezdi.
        if len(self._prices) + len(self._books) + len(self._trades) >= self._flush_every:
            self.flush()

    def flush(self) -> None:
        """Tamponu diske yazar."""
        if self._prices:
            self._con.executemany("INSERT INTO prices VALUES (?,?,?,?)", self._prices)
            self._prices.clear()
        if self._books:
            self._con.executemany("INSERT INTO books VALUES (?,?,?,?,?,?)", self._books)
            self._books.clear()
        if self._trades:
            self._con.executemany("INSERT INTO trades VALUES (?,?,?,?,?,?)", self._trades)
            self._trades.clear()

    def query(self, sql: str) -> list[tuple]:
        return self._con.execute(sql).fetchall()

    def close(self) -> None:
        self.flush()
        self._con.close()
