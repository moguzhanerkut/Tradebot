"""Arsiv yazici. Sicak yolda tamponlar, periyodik olarak DuckDB'ye yazar."""
import logging
import threading
from contextlib import contextmanager
from pathlib import Path

import duckdb
import pyarrow as pa

from polybot.core.types import BookSnapshot, Market, PriceTick
from polybot.store.schema import SCHEMA

log = logging.getLogger(__name__)

# Yazma yolu neden `executemany` DEGIL (2026-09-11 olcumu, ag yok, ayni dosya):
#
#     executemany            14.5074s        232 satir/s
#     pyarrow INSERT..SELECT  0.0273s    122.951 satir/s     -> 531x
#
# Canli kosumda bir ornekleme turu 48 token x ~70 seviye = 3.360 satirdi ve
# `executemany` ile 15,5 saniye suruyordu; 1 Hz olmasi gereken defter kadansi
# canlida 0,069 Hz olculdu (15 kat yavas) ve donmus defterler taze zaman
# damgasiyla arsive girdi. Yavaslik diskte, OneDrive'da ya da antiviruste
# degil, DuckDB'nin parametre BAGLAMA yolunda: ayni dosyaya INSERT..SELECT
# saniyede yuz binlerce satir yaziyor. pyarrow zaten proje bagimliligi.
_ARROW_SCHEMAS = {
    "prices": pa.schema([
        ("ts", pa.timestamp("us", tz="UTC")),
        ("source", pa.string()),
        ("symbol", pa.string()),
        ("price", pa.float64()),
    ]),
    "books": pa.schema([
        ("ts", pa.timestamp("us", tz="UTC")),
        ("token_id", pa.string()),
        ("side", pa.string()),
        ("price", pa.float64()),
        ("size", pa.float64()),
        ("seq", pa.int64()),
    ]),
    "trades": pa.schema([
        ("ts", pa.timestamp("us", tz="UTC")),
        ("token_id", pa.string()),
        ("price", pa.float64()),
        ("size", pa.float64()),
        ("side", pa.string()),
        ("fee_rate_bps", pa.float64()),
    ]),
}


def _arrow_table(table: str, rows: list[tuple]) -> pa.Table:
    """Satir listesini tablonun semasiyla Arrow tablosuna cevirir.

    Sema ACIKCA verilir: cikarima birakilirsa bastan sona None olan bir sutun
    (ornegin hic fee_rate_bps gelmemis bir parti) `null` tipine dusup INSERT'i
    patlatirdi.
    """
    schema = _ARROW_SCHEMAS[table]
    columns = list(zip(*rows))
    return pa.Table.from_arrays(
        [pa.array(col, type=field.type) for col, field in zip(columns, schema)],
        schema=schema,
    )

# Sink coktugunde (dolu disk, kapali DB kolu) flush basarisiz olur ve tampon
# BILEREK temizlenmez - yazilamamis satir sessizce kaybolmasin. Ama sinirsiz
# birakilirsa her yeni yazim gitgide buyuyen bir executemany'yi olay dongusu
# icinde yeniden dener: bir saatlik ariza yuz binlerce satira ciker, CLOB
# callback'i durur ve olculmus `1013 slow consumer` kopmasi da ustune gelir.
# Yerel bir ariza boylece toplam arizaya donusur. Bu yuzden tampon sinirlidir:
# en eskiyi kaybetmek, yeniyi toplayan donguyu durdurmaktan iyidir.
#
# Sinir olculmus sayilara gore secildi (once 50.000'di, varsayimla):
#   - Canli yuk: 48 token x ~70 seviye = ~3.360 satir/tur, 1 Hz. Tekrarlanan
#     defterler artik yazilmadigi icin (bkz. collector.sample_books_once)
#     gercek hiz bunun altinda.
#   - Yeni yazma yolu ~123.000 satir/sn: 200.000 satirlik dolu bir tampon
#     sink geri gelince ~1,6 saniyede bosalir.
# Yani 200.000 satir ~60 saniyelik tam hizli defter demek: 30 saniyelik bir
# DB kilidi ya da gecici disk arizasi artik TEK SATIR kaybettirmiyor, eski
# 50.000'lik sinir ise ~15 saniyede dusurmeye baslardi.
MAX_BUFFERED_ROWS = 200_000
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
        # Yazma yolu ile cursor dogurmayi ayni kilit korur: ikisi de
        # `self._con` uzerinde is gorur. RLock cunku close() flush() cagirir.
        self._lock = threading.RLock()
        self._drop_events: dict[str, int] = {}

    def write_market(self, m: Market) -> None:
        """Marketi kaydeder. Ayni slug tekrar gelirse yok sayilir."""
        with self._lock:
            self._con.execute(
                "INSERT INTO markets VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (slug) DO NOTHING",
                [m.market_id, m.slug, m.asset, m.horizon_s, m.range_start,
                 m.range_end, m.twap_window_s, m.token_up, m.token_down],
            )

    def write_price(self, t: PriceTick) -> None:
        self._prices.append((t.ts, t.source, t.symbol, t.price))
        self._maybe_flush()

    def write_book(self, s: BookSnapshot) -> None:
        """Defter goruntusunu tamponlar.

        FAZ 2 OKUYUCUSU ICIN: `books` tablosunda bir token icin ARDISIK iki
        ornekleme aninda satir gormemek "toplanmadi" demek DEGIL, "degismedi"
        demektir. Toplayici defteri yalnizca kaynak zaman damgasi (`seq`)
        ilerlediginde yazar; iki satir arasindaki bosluk boyunca gecerli
        defter, o bosluktan onceki son satirdir. Bu, donmus defterin taze
        zaman damgasiyla tekrar tekrar yazilmasini engellemek icin bilerek
        boyledir (canlida 7 turda ~24.000 bayat satir olculdu).
        """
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
        # flush_every=0 -> otomatik flush YOK. Toplayici bunu kullanir: yazim
        # ayri bir is parcaciginda, kendi zamanlayicisiyla yapilir. Sicak
        # yolda flush tetiklemek butun olay dongusunu durduruyordu (canlida
        # 127.0.0.1'e ConnectTimeout, sifir market donen kesif, kopan CLOB
        # keepalive'i - hicbiri gercek ag arizasi degildi).
        if not self._flush_every:
            return
        if len(self._prices) + len(self._books) + len(self._trades) >= self._flush_every:
            self.flush()

    def _insert(self, table: str, rows: list[tuple]) -> None:
        """Satirlari Arrow uzerinden tek INSERT..SELECT ile yazar.

        Donusum beklenmedik bir degerde patlarsa veri kaybedilmez: yavas
        baglama yoluna dusulur ve bu gurultuyle loglanir.
        """
        try:
            arrow = _arrow_table(table, rows)
        except Exception:
            log.warning(
                "%s icin Arrow donusumu basarisiz, yavas baglama yoluna "
                "dusuluyor (%d satir)", table, len(rows), exc_info=True,
            )
            placeholders = ",".join("?" * len(_ARROW_SCHEMAS[table]))
            self._con.executemany(
                f"INSERT INTO {table} VALUES ({placeholders})", rows)
            return
        view = f"_arrow_{table}"
        self._con.register(view, arrow)
        try:
            self._con.execute(f"INSERT INTO {table} SELECT * FROM {view}")
        finally:
            self._con.unregister(view)

    def flush(self) -> None:
        """Tamponu diske yazar. AYRI BIR IS PARCACIGINDAN cagrilabilir.

        Tampon once kilit altinda KOPARILIR, yazim kilit disinda yapilir.
        Yazim surerken olay dongusu tamponlamaya devam ettigi icin bu sart:
        eski kod INSERT'ten sonra listeyi oldugu gibi temizliyordu, yani o
        sirada eklenen her satir sessizce kaybolurdu.

        Yazim patlarsa satirlar (en eskisi basta olacak sekilde) tampona geri
        konur ve istisna cagirana birakilir - kalici arizayi sayan ve
        yukselten taraf odur.
        """
        with self._lock:
            batches = [
                ("prices", self._prices),
                ("books", self._books),
                ("trades", self._trades),
            ]
            self._prices, self._books, self._trades = [], [], []
        for table, rows in batches:
            if not rows:
                continue
            try:
                with self._lock:
                    self._insert(table, rows)
            except Exception:
                self._restore(table, rows)
                raise

    def _restore(self, table: str, rows: list[tuple]) -> None:
        """Yazilamamis satirlari tamponun BASINA geri koyar (sira korunur)."""
        with self._lock:
            buffer = {"prices": self._prices, "books": self._books,
                      "trades": self._trades}[table]
            buffer[:0] = rows

    # Bir DuckDB baglantisi TEK bir sonuc kumesi tutar: `execute` ile
    # `fetchall` arasina baska bir cagri girerse sonuclar KARISIR. Olculen
    # ariza buydu - /api/trades defter satirlarini trade sutun adlariyla
    # dondurup arayuzu cokertti. Kilitle siraya dizmek bunu gizler ama okumayi
    # yazmanin ardina kuyruklar; API toplayici sureci ICINDE barinirken
    # (bkz. polybot/api/embed.py) olay dongusu yazarken havuz is parcaciklari
    # okuyor, yani gercek yalitim gerekiyor. Her okuma kendi cursor'unu alir:
    # cursor ayni veritabanina bagli AYRI bir oturumdur, kendi sonuc kumesi
    # vardir ve paralel kosar. Kilit yalnizca cursor'u dogurma ve yazma
    # anlarini korur, sorgunun kendisini degil.
    @contextmanager
    def _cursor(self):
        with self._lock:
            cur = self._con.cursor()
        try:
            # Cursor yeni bir oturumdur ve baglantinin TimeZone ayarini MIRAS
            # ALMAZ; kurulmazsa TIMESTAMPTZ makinenin yerel saatinde okunur.
            cur.execute("SET TimeZone='UTC'")
            yield cur
        finally:
            cur.close()

    def query(self, sql: str) -> list[tuple]:
        with self._cursor() as cur:
            return cur.execute(sql).fetchall()

    def query_params(self, sql: str, params: list) -> list[tuple]:
        """Disaridan gelen deger iceren sorgular icin. `?` yer tutucu kullanin;
        deger SQL metnine hicbir zaman gomulmez."""
        with self._cursor() as cur:
            return cur.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._lock:
            self.flush()
            self._con.close()
