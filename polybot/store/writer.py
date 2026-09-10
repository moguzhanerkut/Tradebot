"""Arsiv yazici. Sicak yolda tamponlar, periyodik olarak DuckDB'ye yazar."""
import logging
import threading
from pathlib import Path

import duckdb

from polybot.core.types import BookSnapshot, Market, PriceTick
from polybot.store.schema import SCHEMA

log = logging.getLogger(__name__)

# Sink coktugunde (dolu disk, kapali DB kolu) flush basarisiz olur ve tampon
# BILEREK temizlenmez - yazilamamis satir sessizce kaybolmasin. Ama sinirsiz
# birakilirsa her yeni yazim gitgide buyuyen bir executemany'yi olay dongusu
# icinde yeniden dener: bir saatlik ariza yuz binlerce satira ciker, CLOB
# callback'i durur ve olculmus `1013 slow consumer` kopmasi da ustune gelir.
# Yerel bir ariza boylece toplam arizaya donusur. Bu yuzden tampon sinirlidir:
# en eskiyi kaybetmek, yeniyi toplayan donguyu durdurmaktan iyidir.
# 1 Hz'de ~50 token x ~100 seviye = ~5.000 satir/sn, yani ~10 saniyelik defter.
MAX_BUFFERED_ROWS = 50_000
# Satir satir degil parca parca dusurulur: hem tekrar tekrar log basmaz hem de
# her yazimda listenin basindan silme maliyeti olusmaz.
_DROP_CHUNK_RATIO = 0.1


class Archive:
    def __init__(self, data_dir: Path, flush_every: int = 500,
                 read_only: bool = False) -> None:
        data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / "polybot.duckdb"
        # Arayuz sunucusu arsivi salt-okunur acar: yazma kolu toplayicinindir,
        # okuyan surec yanlislikla bile semayi ya da satirlari degistirmemeli.
        if read_only and not path.exists():
            # Salt-okunur baglanti dosyayi yoktan var edemez; toplayici henuz
            # hic calismadiysa bos ama semali bir dosya birakilir, yoksa her
            # sorgu "table does not exist" ile patlar.
            boot = duckdb.connect(str(path))
            for stmt in SCHEMA:
                boot.execute(stmt)
            boot.close()
        self._con = duckdb.connect(str(path), read_only=read_only)
        # TIMESTAMPTZ okumalari makinenin yerel saatine cevrilmesin; hep UTC donsun.
        self._con.execute("SET TimeZone='UTC'")
        if not read_only:
            for stmt in SCHEMA:
                self._con.execute(stmt)
        self._flush_every = flush_every
        self._prices: list[tuple] = []
        self._books: list[tuple] = []
        self._trades: list[tuple] = []
        self._dropped: dict[str, int] = {}
        self._read_lock = threading.Lock()
        self._drop_events: dict[str, int] = {}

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

    def _trim(self, name: str, rows: list) -> None:
        """Tamponu ust sinirda tutar; dusurulen satirlari loglar."""
        if len(rows) <= MAX_BUFFERED_ROWS:
            return
        chunk = max(1, int(MAX_BUFFERED_ROWS * _DROP_CHUNK_RATIO))
        drop = min(len(rows), max(chunk, len(rows) - MAX_BUFFERED_ROWS))
        del rows[:drop]
        self._dropped[name] = self._dropped.get(name, 0) + drop
        events = self._drop_events[name] = self._drop_events.get(name, 0) + 1
        # Surekli bir arizada defter hizinda (~5.000 satir/sn) saniyede bir
        # satir loglanirdi; ilki ve sonra her 10. dusurme yazilir, kumulatif
        # toplam her mesajda oldugu icin bilgi kaybolmaz.
        if events == 1 or events % 10 == 0:
            log.error(
                "%s tamponu %d satir sinirini asti: en eski %d satir KALICI "
                "olarak dusuruldu (bu tamponda toplam %d). Sink hala yazmiyor; "
                "disk dolu ya da DB kolu kapali olabilir.",
                name, MAX_BUFFERED_ROWS, drop, self._dropped[name],
            )

    def dropped_rows(self) -> dict[str, int]:
        """Tampon sinirina takilip kalici olarak kaybedilen satir sayilari."""
        return dict(self._dropped)

    def _maybe_flush(self) -> None:
        self._trim("prices", self._prices)
        self._trim("books", self._books)
        self._trim("trades", self._trades)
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

    # Okumalar tek bir DuckDB baglantisini paylasir ve baglanti es zamanli
    # kullanima uygun degildir: `execute` ile `fetchall` arasina baska bir is
    # parcacigi girerse sonuc kumeleri KARISIR. Arayuz sunucusu senkron
    # endpoint'leri is parcacigi havuzunda kosturuyor (defter 1 Hz, islemler
    # 3 sn), yani istekler gercekten ust uste biniyor; olculen sonuc
    # /api/trades'in defter satirlarini trade sutunlariyla dondurmesiydi.
    # Yazma yolu (toplayici) tek is parcaciklidir, bu kilit onu baglamaz.
    def query(self, sql: str) -> list[tuple]:
        with self._read_lock:
            return self._con.execute(sql).fetchall()

    def query_params(self, sql: str, params: list) -> list[tuple]:
        """Disaridan gelen deger iceren sorgular icin. `?` yer tutucu kullanin;
        deger SQL metnine hicbir zaman gomulmez."""
        with self._read_lock:
            return self._con.execute(sql, params).fetchall()

    def close(self) -> None:
        self.flush()
        self._con.close()
