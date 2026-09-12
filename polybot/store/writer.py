"""Arsiv yazici. Sicak yolda tamponlar, periyodik olarak DuckDB'ye yazar."""
import logging
import threading
from contextlib import contextmanager
from enum import Enum
from pathlib import Path

import duckdb
import pyarrow as pa

from polybot.core.types import BookSnapshot, Market, PriceTick, Resolution
from polybot.store.schema import MARKET_COLUMNS, SCHEMA

log = logging.getLogger(__name__)


class ResolutionWrite(Enum):
    """`write_resolution` ne yaptigi.

    UC AYRI durum UC AYRI deger doner; bool yeterli DEGILDIR. "Yazilmadi"
    iki bambaska sey olabilir: sonuc aynidir (sikici, normal) ya da sonuc
    CELISIYORDUR (arsivin tek gercek referansi upstream ile uyusmuyor,
    insan karar vermeli). Tek bir False ikisini ayni gosterirdi ve cagiran
    da onlari ayni sayardi.
    """
    INSERTED = "inserted"     # yeni satir yazildi
    UNCHANGED = "unchanged"   # kayitli satir ayni sonucu tasiyor
    CONFLICT = "conflict"     # kayitli sonuc FARKLI; satir korundu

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
        path = data_dir / "polybot.duckdb"
        # Arayuz sunucusu arsivi salt-okunur acar: yazma kolu toplayicinindir,
        # okuyan surec yanlislikla bile semayi ya da satirlari degistirmemeli -
        # dizini bile yaratmaz.
        if not read_only:
            data_dir.mkdir(parents=True, exist_ok=True)
        if read_only and not path.exists():
            # ONCEDEN: burada bos ama semali bir dosya yaratiliyordu, "arayuz
            # toplayicidan once acilirsa sorgular patlamasin" diye. Sonucu
            # sessiz ve kotuydu: baska bir CALISMA DIZININDEN baslatilan bir
            # API kendine IKINCI bir bos arsiv uydurur, `ok: true` ve her
            # sayacta sifir dondurur - yani "toplayici hicbir sey toplamiyor"
            # ile "yanlis dosyaya bakiyorum" ayirt edilemez hale gelirdi.
            # Arayuzun tek isi arsivi dogru gostermek; yanlis dosyayi dogru
            # gostermektense hicbir sey gostermemeli.
            raise FileNotFoundError(
                f"arsiv dosyasi yok: {path.resolve()} "
                "(toplayici hic calismadi ya da calisma dizini/POLYBOT_DATA_DIR "
                "yanlis). Salt-okunur kol dosya YARATMAZ."
            )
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
        # IKI AYRI KILIT, bilerek:
        #   _lock        -> baglanti (INSERT, cursor dogurma). Bir flush bunu
        #                   yazim boyunca tutar.
        #   _buffer_lock -> tampon listeleri. Yalnizca mikrosaniyeler tutulur.
        # Tek kilit olsaydi tamponlama (olay dongusu) yazimi (is parcacigi)
        # beklerdi ve Bulgu 2'nin kucuk bir surumu geri gelirdi. Kilit sirasi
        # HER ZAMAN _buffer_lock -> _lock; close() bu yuzden flush'i kilit
        # DISINDA cagirir.
        self._lock = threading.RLock()
        self._buffer_lock = threading.RLock()
        self._drop_events: dict[str, int] = {}

    def write_market(self, m: Market) -> None:
        """Marketi kaydeder. Ayni slug tekrar gelirse yok sayilir."""
        with self._lock:
            # SUTUNLAR ADIYLA YAZILIR. Konumsal `VALUES (?,?,...)` sutun
            # sirasina koru korune guveniyordu: DDL'de bir sutunun yeri
            # degistiginde yazim sessizce BASKA bir sutuna duser ve arsiv,
            # okuyanin goremeyecegi bicimde bozulurdu.
            self._con.execute(
                f"INSERT INTO markets ({', '.join(MARKET_COLUMNS)}) "
                f"VALUES ({', '.join('?' * len(MARKET_COLUMNS))}) "
                f"ON CONFLICT (slug) DO NOTHING",
                [getattr(m, c) for c in MARKET_COLUMNS],
            )

    def write_resolution(self, r: Resolution) -> ResolutionWrite:
        """Market sonucunu kaydeder. Kayitli satir KORUNUR.

        INSERTED / UNCHANGED / CONFLICT doner (bkz. ResolutionWrite).
        Cagiran boylece "kac yeni sonuc arsivlendi", "kaci dogrulandi" ve
        "kaci CELISTI" sorularini ayri ayri cevaplayabilir. Yeniden kontrol
        penceresi ayni marketleri tekrar tekrar getirir: degismeyenler
        yazilmis gibi sayilsaydi sayac anlamini yitirirdi, celisenler
        sessiz kalsaydi insanin harekete gecmesi gereken tek olay
        "yapacak is yoktu" diye raporlanirdi.

        TAMPONLANMAZ, write_market gibi dogrudan yazar. Hacim kucuk (market
        basina tek satir) ve tablo market_id uzerinde PRIMARY KEY tasiyor;
        Arrow'lu toplu yazim yolu catisma cozemedigi icin tamponlansaydi
        ikinci kez gelen bir sonuc butun flush partisini patlatir ve
        `flush` basarisiz partiyi tampona GERI KOYDUGU icin tampon kalici
        olarak zehirlenirdi.

        ZATEN KAYITLI BIR MARKET TEKRAR GELIRSE: ayni sonucsa sessizce
        gecilir (backfill ayni marketi tekrar gormesi normaldir). SONUC
        FARKLIYSA log.error - iki sonuc ve iki zamanla birlikte.
        Bu tablo kanit kapisinin olctugu TEK referans: uzerine sessizce
        yazmak yanlis kalibrasyonu gizler, sessizce yok saymak ise UMA'nin
        bir marketi tersine yeniden cozdugunu kimseye duyurmaz. Ikisi de
        kabul edilemez, bu yuzden satir korunur ve INSANA haber verilir.
        """
        with self._lock:
            stored = self._con.execute(
                "SELECT outcome, resolved_at FROM resolutions WHERE market_id = ?",
                [r.market_id],
            ).fetchone()
            if stored is None:
                self._con.execute(
                    "INSERT INTO resolutions VALUES (?,?,?,?,?)",
                    [r.market_id, r.slug, r.outcome, r.resolved_at, r.source],
                )
                return ResolutionWrite.INSERTED
        if stored[0] != r.outcome:
            log.error(
                "SONUC DEGISTI, arsivdeki satir KORUNDU: %s (market %s) "
                "arsivde %r (%s), simdi gelen %r (%s). Kalibrasyonun tek "
                "referansi bu tablo; hangisinin dogru olduguna insan karar "
                "vermeli.",
                r.slug, r.market_id, stored[0], stored[1], r.outcome,
                r.resolved_at,
            )
            return ResolutionWrite.CONFLICT
        return ResolutionWrite.UNCHANGED

    def write_price(self, t: PriceTick) -> None:
        # Kilit sart: flush tamponu kopardigi anla Arrow'a cevirdigi an
        # arasinda eklenen bir satir kopan listeye dusup kaybolabilirdi.
        # Pencere mikrosaniye ama kaybin turu tam da kopar-yaz-geri koy
        # duzeninin ortadan kaldirmak icin var oldugu tur.
        with self._buffer_lock:
            self._prices.append((t.ts, t.source, t.symbol, t.price))
            self._maybe_flush()

    def write_book(self, s: BookSnapshot) -> None:
        """Defter goruntusunu tamponlar.

        FAZ 2 OKUYUCUSU ICIN: `books` tablosunda bir token icin ARDISIK iki
        ornekleme aninda satir gormemek "toplanmadi" demek DEGIL, "defter
        degismedi" demektir; o bosluk boyunca gecerli defter, bosluktan
        onceki son satirdir.

        Toplayici defteri yalnizca ICERIGI (fiyat/boyut seviyeleri) en son
        arsivlenen goruntuden farkliysa yazar - `seq` ilerledi diye degil.
        `seq` tek basina iki yonde de yanlis olurdu: donmus defterde
        ilerlemez (canlida 7 turda ~24.000 bayat satir olculdu), ayni
        milisaniyeli guncellemelerde ise defter degistigi halde ilerlemez
        (`OrderBook._accept_delta`), yani gercek bir degisiklik yazilmadan
        gecerdi. Kural `collector.sample_books_once` icindedir.
        """
        with self._buffer_lock:
            for lvl in s.bids:
                self._books.append(
                    (s.ts, s.token_id, "bid", lvl.price, lvl.size, s.seq))
            for lvl in s.asks:
                self._books.append(
                    (s.ts, s.token_id, "ask", lvl.price, lvl.size, s.seq))
            self._maybe_flush()

    def write_trade(self, ts, token_id: str, price: float, size: float,
                    side: str, fee_rate_bps: float | None = None) -> None:
        """Gerceklesen islem (`last_trade_price`). Faz 3 kalibrasyonu icin."""
        with self._buffer_lock:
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

    def drop_generation(self, name: str) -> int:
        """`name` tamponunda kac kez satir DUSURULDUGU (kumulatif olay sayisi).

        Tamponlayan taraf icin: `write_*` cagrisinin sessizce donmesi
        "arsivlendi" DEGIL "tamponlandi" demektir. Bu sayac artmissa o
        tablonun "su satirlar arsivde" varsayimlarinin tamami gecersizdir;
        satirlar kalici olarak silinmistir. `Collector.sample_books_once`
        defterin degismedigini soyleyen dedup durumunu bu sayacla sifirlar -
        yoksa dusurulen bir degisiklik "defter degismedi" diye okunur ve
        arsivde bir daha hic gorunmez.
        """
        return self._drop_events.get(name, 0)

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
            # ISLEM icinde: `INSERT..SELECT` tek ifade oldugu icin ya hep ya
            # hic, ama `executemany` degil. Yarida koparsa satirlarin bir
            # kismi yazilmis olur; _restore butun partiyi tampona geri
            # koydugu icin yeniden deneme o satirlari IKINCI kez yazardi.
            self._con.execute("BEGIN TRANSACTION")
            try:
                self._con.executemany(
                    f"INSERT INTO {table} VALUES ({placeholders})", rows)
                self._con.execute("COMMIT")
            except Exception:
                try:
                    self._con.execute("ROLLBACK")
                except Exception:
                    # Geri alma da patlarsa asil arizayi maskeleme.
                    log.exception("%s yavas yolunda ROLLBACK basarisiz", table)
                raise
            return
        view = f"_arrow_{table}"
        self._con.register(view, arrow)
        try:
            self._con.execute(f"INSERT INTO {table} SELECT * FROM {view}")
        finally:
            self._con.unregister(view)

    def _detach(self, table: str) -> list[tuple]:
        """Bir tablonun tamponunu koparip yerine bos liste baglar."""
        with self._buffer_lock:
            rows = self._buffers()[table]
            setattr(self, f"_{table}", [])
            return rows

    def _restore(self, table: str, rows: list[tuple]) -> None:
        """Yazilamamis satirlari tamponun BASINA geri koyar (sira korunur)."""
        with self._buffer_lock:
            self._buffers()[table][:0] = rows

    def _buffers(self) -> dict[str, list]:
        return {"prices": self._prices, "books": self._books,
                "trades": self._trades}

    def flush(self) -> None:
        """Tamponu diske yazar. AYRI BIR IS PARCACIGINDAN cagrilabilir.

        Her tablo KENDI basina koparilir, yazilir ve gerekirse geri konur.
        Ucu birden koparilip yalnizca patlayan tablo geri konsaydi, digerlerinin
        satirlari sessizce yok olurdu: `Collector._write` istisnayi yuttugu
        icin kimse fark etmezdi ve bu, yerine gectigi koddan (her tamponu
        yalnizca kendi INSERT'i basarili olunca temizleyen kod) daha kotu
        olurdu.

        Tampon kopariliyor cunku yazim surerken olay dongusu tamponlamaya
        devam eder; INSERT sonrasi listeyi korkorune temizlemek o sirada
        eklenen her satiri kaybettirirdi.

        Bir tablonun arizasi digerlerini durdurmaz - biri bozukken oteki iki
        akisi da kaybetmenin anlami yok. Arizalar toplanir, satirlari (en
        eskisi basta olacak sekilde) tampona geri konur ve ILK istisna
        cagirana birakilir: kalici arizayi sayan ve yukselten taraf odur.
        """
        failures = []
        for table in ("prices", "books", "trades"):
            rows = self._detach(table)
            if not rows:
                continue
            try:
                with self._lock:
                    self._insert(table, rows)
            except Exception as exc:
                self._restore(table, rows)
                failures.append((table, exc))
        if failures:
            if len(failures) > 1:
                log.error(
                    "%d tablonun yazimi basarisiz: %s",
                    len(failures), ", ".join(t for t, _ in failures),
                )
            raise failures[0][1]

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

    def query_df(self, sql: str, params: list | None = None) -> pa.Table:
        """Toplu okuma icin Arrow tablosu dondurur.

        Kalibrasyon on binlerce satiri bir kerede okur; satir satir Python
        tuple'i uretmek yerine sutunlu Arrow tablosu alinir (yazma yolunda
        olculen 531x farkin okuma tarafindaki karsiligi).
        """
        with self._cursor() as cur:
            cur.execute(sql, params if params is not None else [])
            return cur.to_arrow_table()

    def close(self) -> None:
        """Tamponu indirir ve baglantiyi KAPATIR - flush patlasa bile.

        `try/finally` sart: `flush()` istisna ederse (dolu disk, kapali DB
        kolu) eski hal `self._con.close()`a HIC ulasmiyordu ve DuckDB
        kilidi dosyada kaliyordu. DuckDB tek yazarli, yani kalan bir kilit
        yalnizca bu sureci degil, ayni arsivi acmaya calisan HER sonraki
        sureci -salt-okunur API dahil- disarida birakir: kapanmayi
        beceremeyen bir arsiv, kendisinden sonraki hepsini engeller.

        Istisna yutulmaz, cagirana verilir: "kapandi" ile "kapandi ama
        tampondaki satirlar kalici olarak kayboldu" ayri gerceklerdir ve
        insanin gordugu surum sakin olan olmamali.
        """
        try:
            # flush KILIT DISINDA: kendi kilitlerini _buffer_lock -> _lock
            # sirasiyla alir. Burada once _lock alinsaydi sira tersine doner
            # ve tamponlayan bir is parcacigiyla kilitlenme riski dogardi.
            self.flush()
        finally:
            with self._lock:
                self._con.close()
