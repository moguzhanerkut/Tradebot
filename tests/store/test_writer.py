# tests/store/test_writer.py
import ast
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import polybot.store.schema as schema
import polybot.store.writer as writer
from polybot.core.types import Market, PriceTick, BookSnapshot, BookLevel
from polybot.store.schema import MARKET_COLUMNS, SCHEMA
from polybot.store.writer import Archive


def _market():
    s = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    return Market("m1", "btc-updown-15m-1789152300", "btc", 900,
                  s, s + timedelta(seconds=900), 60, "tok_up", "tok_down")


def test_market_roundtrip(tmp_path):
    a = Archive(tmp_path)
    a.write_market(_market())
    a.flush()
    rows = a.query("SELECT slug, asset, twap_window_s FROM markets")
    assert rows == [("btc-updown-15m-1789152300", "btc", 60)]
    a.close()


def test_market_write_is_idempotent(tmp_path):
    """Kesif dongusu ayni marketi tekrar tekrar gorur; cift kayit olmamali."""
    a = Archive(tmp_path)
    a.write_market(_market())
    a.write_market(_market())
    a.flush()
    assert a.query("SELECT count(*) FROM markets")[0][0] == 1
    a.close()


def test_price_ticks_accumulate(tmp_path):
    a = Archive(tmp_path)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    for i in range(3):
        a.write_price(PriceTick(t0 + timedelta(seconds=i), "chainlink", "BTC/USD", 60000.0 + i))
    a.flush()
    rows = a.query("SELECT price FROM prices ORDER BY ts")
    assert [r[0] for r in rows] == [60000.0, 60001.0, 60002.0]
    a.close()


def test_book_snapshot_stores_both_sides(tmp_path):
    a = Archive(tmp_path)
    snap = BookSnapshot(
        datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc), "tok_up",
        bids=[BookLevel(0.48, 840.0)], asks=[BookLevel(0.52, 100.0)], seq=7,
    )
    a.write_book(snap)
    a.flush()
    rows = a.query("SELECT side, price, size, seq FROM books ORDER BY side")
    assert rows == [("ask", 0.52, 100.0, 7), ("bid", 0.48, 840.0, 7)]
    a.close()


def test_survives_reopen(tmp_path):
    a = Archive(tmp_path); a.write_market(_market()); a.flush(); a.close()
    b = Archive(tmp_path)
    assert b.query("SELECT count(*) FROM markets")[0][0] == 1
    b.close()


def test_buffer_auto_flushes_at_threshold(tmp_path):
    """Sicak yolda tampon dolunca elle flush beklemeden diske inmeli."""
    a = Archive(tmp_path, flush_every=2)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    a.write_price(PriceTick(t0, "chainlink", "BTC/USD", 60000.0))
    assert a.query("SELECT count(*) FROM prices")[0][0] == 0     # esik dolmadi
    a.write_price(PriceTick(t0 + timedelta(seconds=1), "chainlink", "BTC/USD", 60001.0))
    assert a.query("SELECT count(*) FROM prices")[0][0] == 2     # esikte yazildi
    a.close()


def test_timestamps_read_back_as_utc_aware(tmp_path):
    """TIMESTAMPTZ okumasi duckdb'de pytz ister; okunamayan zaman damgasi ise yaramaz."""
    a = Archive(tmp_path)
    a.write_market(_market())
    a.flush()
    start, end = a.query("SELECT range_start, range_end FROM markets")[0]
    assert start == datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    assert (end - start).total_seconds() == 900
    # Yerel saat dilimi donerse an dogru olsa bile serilestirme makineye gore degisir
    assert start.utcoffset() == timedelta(0)
    assert start.strftime("%Y-%m-%dT%H:%M:%S%z") == "2026-09-10T12:00:00+0000"
    a.close()


def test_trade_roundtrip(tmp_path):
    """last_trade_price mesajlari gerceklesen islemleri veriyor; Faz 3
    kalibrasyonu icin arsivlenir."""
    a = Archive(tmp_path)
    ts = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    a.write_trade(ts, "tok_up", 0.999, 10.0, "SELL", 0.0)
    a.flush()
    assert a.query("SELECT ts, token_id, price, size, side, fee_rate_bps FROM trades") == [
        (ts, "tok_up", 0.999, 10.0, "SELL", 0.0)
    ]
    a.close()


def test_trade_buffer_counts_toward_the_flush_threshold(tmp_path):
    """Trade'ler tamponda birikip esige sayilmazsa kapanisa kadar diske inmez."""
    a = Archive(tmp_path, flush_every=2)
    ts = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    a.write_trade(ts, "tok_up", 0.5, 1.0, "BUY", 0.0)
    assert a.query("SELECT count(*) FROM trades")[0][0] == 0
    a.write_trade(ts, "tok_up", 0.6, 1.0, "BUY", 0.0)
    assert a.query("SELECT count(*) FROM trades")[0][0] == 2
    a.close()


class _BrokenSink:
    """Yazimi reddeden ama okumaya izin veren baglanti (dolu disk taklidi)."""

    def __init__(self, con):
        self._con = con

    def executemany(self, *args, **kwargs):
        raise OSError("disk dolu")

    def register(self, *args, **kwargs):
        # Arrow yolu da yazma yolunun parcasi: bozuk sink burada da patlar.
        raise OSError("disk dolu")

    def execute(self, *args, **kwargs):
        if "INSERT" in str(args[0]).upper():
            raise OSError("disk dolu")
        return self._con.execute(*args, **kwargs)

    def cursor(self):
        return self._con.cursor()

    def close(self):
        self._con.close()


def test_buffer_is_capped_while_the_sink_is_down(tmp_path, caplog, monkeypatch):
    """flush basarisiz olunca tampon temizlenmiyor (dogru); ama sinirlanmazsa
    her yeni yazim gitgide buyuyen bir executemany'yi olay dongusu icinde
    yeniden dener. Bir saatlik dolu disk, CLOB callback'ini durdurup olculmus
    1013 slow consumer kopmasini da ustune getirirdi."""
    monkeypatch.setattr(writer, "MAX_BUFFERED_ROWS", 20)
    a = Archive(tmp_path, flush_every=5)
    a._con = _BrokenSink(a._con)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)

    with caplog.at_level(logging.WARNING, logger="polybot.store.writer"):
        for i in range(200):
            try:
                a.write_price(PriceTick(t0 + timedelta(seconds=i), "polymarket_rtds",
                                        "btcusdt", float(i)))
            except OSError:
                pass                      # cagiran taraf (Collector._write) sayar

    assert len(a._prices) <= writer.MAX_BUFFERED_ROWS
    dropped = [r for r in caplog.records if "dusuruldu" in r.getMessage()]
    assert dropped, "dusurulen satirlar loglanmali"
    # En yeni veri korunur: kaybedilecekse en eskisi kaybedilmeli.
    assert a._prices[-1][3] == 199.0


class _SpyCon:
    """Gercek baglantiyi sarar, executemany cagrilarini sayar."""

    def __init__(self, con):
        self._con = con
        self.executemany_calls = 0

    def executemany(self, *args, **kwargs):
        self.executemany_calls += 1
        return self._con.executemany(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._con, name)


def test_flush_does_not_use_executemany(tmp_path):
    """Olculdu: bu dosyada executemany ~232 satir/sn, pyarrow INSERT..SELECT
    ~123.000 satir/sn. Bir ornekleme turu (48 token x ~70 seviye = 3.360
    satir) executemany ile 14,5 saniye suruyordu; 1 Hz kadansi bu yuzden
    0,069 Hz olarak olculdu."""
    a = Archive(tmp_path)
    spy = a._con = _SpyCon(a._con)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    for i in range(50):
        a.write_price(PriceTick(t0 + timedelta(seconds=i), "polymarket_rtds",
                                "btcusdt", float(i)))
    a.flush()

    assert spy.executemany_calls == 0, "yavas baglama yolu kullanilmamali"
    assert a.query("SELECT count(*) FROM prices")[0][0] == 50
    assert a.query("SELECT price FROM prices ORDER BY ts")[0][0] == 0.0
    a.close()


def test_all_columns_survive_the_arrow_path(tmp_path):
    """Tip donusumu sessizce bozulursa arsiv kullanilmaz hale gelir."""
    a = Archive(tmp_path)
    ts = datetime(2026, 9, 10, 12, 0, 30, 500000, tzinfo=timezone.utc)
    a.write_book(BookSnapshot(ts, "tok_up", [BookLevel(0.48, 840.0)],
                              [BookLevel(0.52, 100.0)], seq=1789079401066))
    a.write_trade(ts, "tok_up", 0.999, 10.0, "SELL", 0.0)
    a.write_trade(ts, "tok_dn", 0.001, 1.0, "BUY", None)   # fee bos gelebilir
    a.flush()

    assert a.query("SELECT ts, side, price, size, seq FROM books ORDER BY side") == [
        (ts, "ask", 0.52, 100.0, 1789079401066),
        (ts, "bid", 0.48, 840.0, 1789079401066),
    ]
    assert a.query(
        "SELECT token_id, side, fee_rate_bps FROM trades ORDER BY token_id") == [
        ("tok_dn", "BUY", None), ("tok_up", "SELL", 0.0)]
    a.close()


def test_flush_falls_back_to_the_slow_path_if_conversion_fails(
        tmp_path, caplog, monkeypatch):
    """Arrow donusumu beklenmedik bir degerde patlarsa veri kaybedilmez:
    yavas yola dusulur ve bu gurultuyle loglanir."""
    def boom(table, rows):
        raise ValueError("donusturulemedi")

    monkeypatch.setattr(writer, "_arrow_table", boom)
    a = Archive(tmp_path)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    a.write_price(PriceTick(t0, "polymarket_rtds", "btcusdt", 1.0))

    with caplog.at_level(logging.WARNING, logger="polybot.store.writer"):
        a.flush()

    assert a.query("SELECT count(*) FROM prices")[0][0] == 1
    assert any("yavas" in r.getMessage() for r in caplog.records)
    a.close()


def test_rows_written_during_a_flush_are_not_lost(tmp_path):
    """Flush artik ayri bir is parcaciginda kosuyor: yazim surerken olay
    dongusu tamponlamaya devam eder. Tampon INSERT sonrasi korkorune
    temizlenirse o satirlar sessizce kaybolur."""
    a = Archive(tmp_path)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    a.write_price(PriceTick(t0, "polymarket_rtds", "btcusdt", 1.0))
    real_execute = a._con.execute
    late = PriceTick(t0 + timedelta(seconds=1), "polymarket_rtds", "btcusdt", 2.0)

    class _RacingCon:
        def __init__(self, con):
            self._con = con
            self.raced = False

        def execute(self, *args, **kwargs):
            result = real_execute(*args, **kwargs)
            if not self.raced and "INSERT" in str(args[0]).upper():
                self.raced = True
                a.write_price(late)      # "olay dongusu" araya girdi
            return result

        def __getattr__(self, name):
            return getattr(self._con, name)

    a._con = _RacingCon(a._con)
    a.flush()

    assert a.query("SELECT count(*) FROM prices")[0][0] == 1   # ilki yazildi
    a.flush()
    assert a.query("SELECT price FROM prices ORDER BY ts") == [(1.0,), (2.0,)]
    a.close()


def test_failed_flush_keeps_rows_oldest_first_for_retry(tmp_path):
    a = Archive(tmp_path, flush_every=0)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    for i in range(3):
        a.write_price(PriceTick(t0 + timedelta(seconds=i), "polymarket_rtds",
                                "btcusdt", float(i)))
    broken = a._con
    a._con = _BrokenSink(broken)
    try:
        a.flush()
    except OSError:
        pass
    a.write_price(PriceTick(t0 + timedelta(seconds=3), "polymarket_rtds",
                            "btcusdt", 3.0))
    a._con = broken

    a.flush()
    assert a.query("SELECT price FROM prices ORDER BY ts") == [
        (0.0,), (1.0,), (2.0,), (3.0,)]
    a.close()


def test_flush_every_zero_disables_automatic_flushing(tmp_path):
    """Toplayici kendi zamanlayicisiyla ve AYRI IS PARCACIGINDA flush eder;
    yazimin olay dongusunde tetiklenmesi butun surecin durmasi demekti."""
    a = Archive(tmp_path, flush_every=0)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    for i in range(2000):
        a.write_price(PriceTick(t0 + timedelta(seconds=i), "polymarket_rtds",
                                "btcusdt", float(i)))
    assert a.query("SELECT count(*) FROM prices")[0][0] == 0
    a.flush()
    assert a.query("SELECT count(*) FROM prices")[0][0] == 2000
    a.close()


class _FailsOneTable:
    """Yalnizca belirtilen tablonun INSERT'ini reddeder; gerisi normal."""

    def __init__(self, con, table):
        self._con = con
        self._table = table

    def execute(self, *args, **kwargs):
        if f"INSERT INTO {self._table}" in str(args[0]):
            raise OSError("disk dolu")
        return self._con.execute(*args, **kwargs)

    def executemany(self, sql, rows):
        if f"INSERT INTO {self._table}" in str(sql):
            raise OSError("disk dolu")
        return self._con.executemany(sql, rows)

    def __getattr__(self, name):
        return getattr(self._con, name)


def _fill_all(a, t0):
    a.write_price(PriceTick(t0, "polymarket_rtds", "btcusdt", 1.0))
    a.write_book(BookSnapshot(t0, "tok", [BookLevel(0.5, 10.0)], [], seq=7))
    a.write_trade(t0, "tok", 0.5, 1.0, "BUY", 0.0)


def test_one_failing_table_does_not_discard_the_other_buffers(tmp_path):
    """Uc tampon birden koparilip yalnizca patlayan tablo geri konursa,
    digerlerinin satirlari sessizce yok olur - Collector._write istisnayi
    yuttugu icin kimse fark etmez. Bu, yerine gectigi koddan daha kotudur."""
    a = Archive(tmp_path, flush_every=0)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    _fill_all(a, t0)
    good = a._con
    a._con = _FailsOneTable(good, "prices")     # ILK tablo patliyor

    try:
        a.flush()
    except OSError:
        pass

    a._con = good
    # Patlayan tablonun disindaki satirlar kaybolmamis olmali.
    assert a.query("SELECT count(*) FROM books")[0][0] == 1
    assert a.query("SELECT count(*) FROM trades")[0][0] == 1
    # Patlayan tablo yeniden denenmek uzere tamponda duruyor.
    a.flush()
    assert a.query("SELECT count(*) FROM prices")[0][0] == 1


def test_a_failing_table_is_reported_even_when_others_succeed(tmp_path):
    a = Archive(tmp_path, flush_every=0)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    _fill_all(a, t0)
    a._con = _FailsOneTable(a._con, "trades")   # SON tablo patliyor

    try:
        a.flush()
    except OSError:
        pass
    else:
        raise AssertionError("ariza cagirana bildirilmeliydi")


class _HalfWriter:
    """executemany'nin ortasinda kopan sink: satirlarin bir kismini yazar."""

    def __init__(self, con):
        self._con = con

    def executemany(self, sql, rows):
        self._con.executemany(sql, rows[:1])   # yarisi yazildi
        raise OSError("yarida koptu")

    def __getattr__(self, name):
        return getattr(self._con, name)


def test_slow_path_failure_is_all_or_nothing(tmp_path, monkeypatch):
    """Yavas yol `INSERT..SELECT` gibi tek atomik ifade DEGIL: yarida
    koparsa bir kismi yazilmis olur, _restore butun partiyi geri koyar ve
    yeniden deneme o satirlari IKINCI kez yazardi."""
    def boom(table, rows):
        raise ValueError("arrow yok")

    monkeypatch.setattr(writer, "_arrow_table", boom)
    a = Archive(tmp_path, flush_every=0)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    for i in range(3):
        a.write_price(PriceTick(t0 + timedelta(seconds=i), "polymarket_rtds",
                                "btcusdt", float(i)))
    good = a._con
    a._con = _HalfWriter(good)

    try:
        a.flush()
    except OSError:
        pass

    a._con = good
    assert a.query("SELECT count(*) FROM prices")[0][0] == 0, "yarim yazim geri alinmali"
    a.flush()      # yeniden deneme
    assert a.query("SELECT price FROM prices ORDER BY ts") == [(0.0,), (1.0,), (2.0,)]
    a.close()


def test_dropped_rows_bump_a_per_table_generation_counter(tmp_path, monkeypatch):
    """Dusurulen satir KALICI kayiptir; tamponlayan taraf bunu ogrenebilmeli.

    `_write` True donuyor olmasi "yazildi" degil "tamponlandi" demek. Tampon
    sinirinda satir dusurulunce o tablonun ustune kurulmus her "degismedi"
    varsayimi gecersizdir (bkz. Collector.sample_books_once): sayac artar,
    tuketici durumunu sifirlar.
    """
    monkeypatch.setattr(writer, "MAX_BUFFERED_ROWS", 4)
    a = Archive(tmp_path, flush_every=0)          # otomatik flush yok
    ts = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)

    assert a.drop_generation("books") == 0
    assert a.dropped_rows() == {}

    for i in range(4):
        a.write_book(BookSnapshot(ts + timedelta(seconds=i), "tok",
                                  [BookLevel(0.48, 840.0 + i)],
                                  [BookLevel(0.52, 100.0)], 1_789_079_401_066))

    assert a.drop_generation("books") >= 1, "dusurme gorunur olmali"
    assert a.dropped_rows()["books"] > 0
    # Baska tablolar etkilenmez: kayip tablo basina raporlanir.
    assert a.drop_generation("prices") == 0
    assert "prices" not in a.dropped_rows()
    a.close()


def test_close_releases_the_file_lock_even_when_flush_explodes(tmp_path):
    """Patlayan bir `flush`, DOSYA KILIDINI arkasinda birakamaz.

    `close()` once `flush()` cagiriyordu ve o istisna edildiginde
    `self._con.close()` HIC kosmuyordu. DuckDB tek yazarli: kilit dosyada
    kalinca ayni dizini acmaya calisan her sonraki surec (ve salt-okunur
    API) "baska bir surec tutuyor" hatasi alir - yani kapanmayi
    bilmeyen bir arsiv, kendisinden sonraki HER arsivi engeller.

    Istisna yine de cagirana verilir: kapanista kaybedilen tampon sessizce
    yutulursa "kapandi" ile "kapandi ama satirlar gitti" tek duruma coker.
    """
    a = Archive(tmp_path)

    def boom():
        raise OSError("disk dolu")

    a.flush = boom
    try:
        a.close()
    except OSError:
        pass
    else:
        raise AssertionError("flush istisnasi cagirana verilmeli")

    # Baglanti gercekten kapandiysa uzerinde sorgu kosmaz.
    try:
        a._con.execute("SELECT 1")
    except Exception:
        return
    raise AssertionError("flush patlayinca da baglanti kapatilmali")


# ---------------------------------------- TAM SATIRIN TEK KAYNAGI OLMASI

def _string_literals(path):
    """Bir Python dosyasindaki TUM dize sabitleri (docstring'ler dahil)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)]


def test_the_market_column_list_matches_the_DDL():
    """`MARKET_COLUMNS` ile `CREATE TABLE markets` AYNI SIRADA olmali.

    `write_market` sutun adlarini bu listeden yaziyor; liste DDL'den
    ayrisirsa yazim baska bir sutuna duser ve arsiv, okuyanin
    goremeyecegi bicimde bozulur. Iki yer elle senkron tutulamaz - bag
    burada zorlaniyor.
    """
    ddl = next(t for t in SCHEMA if "CREATE TABLE IF NOT EXISTS markets" in t)
    body = ddl.split("(", 1)[1]
    names = []
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("--") or line.startswith(")"):
            continue
        names.append(line.split()[0].rstrip(","))
    assert tuple(names) == MARKET_COLUMNS, (names, MARKET_COLUMNS)


def test_no_module_hand_writes_the_markets_column_list():
    """`markets` tam satirini ELLE yazan ikinci bir SQL olamaz.

    OLCULEN KUSUR: dort ayri yer (`api/server.py`, `research/calibration.py`,
    `research/coverage_audit.py`, `shadow/engine.py`) sutun listesini elle
    yaziyor ve satiri KONUMLA (`row[7]`, `row[8]`, ...) aciyordu. Biri
    duzeltilince siralar AYRISTI: duzeltilmis uc `twap_lookback_s`i
    token'lardan ONCE, otekiler SONRA sayiyordu - yani "duzeltilmis"
    sirayi kopyalayan biri otekini bozardi. Kayma zaten tam boyle
    olmustu.

    Bu test, o dort kopyadan BESINCISININ dogmasini engelliyor: bir dize
    sabiti `markets`ten okuyor/yaziyorsa ve sutun adlarindan BES ya da
    fazlasini kendi icinde sayiyorsa, tam satiri elle yaziyor demektir.

    ESIK OLCULDU, secilmedi: tam satir ONBIR ad sayar; kod tabanindaki
    en "kalabalik" mesru sorgu `resolve.py`nin JOIN'i ve UC ad sayiyor
    (`market_id`, `slug`, `range_end` - ama yalnizca `m.slug` OKUYOR).
    Bes, ikisinin arasinda ve ikisine de uzak.

    KOR NOKTASI YAZILI: dort ya da daha az ad sayan elle yazilmis bir
    SELECT bu testten GECER. Oyle bir sorgu `Market` KURAMAZ (on bir
    alan gerekiyor), yani bu dosyanin kusur sinifini uretemez - ama
    baska bir kusur uretebilir ve bu test onu GORMEZ.
    """
    root = Path(__file__).resolve().parents[2] / "polybot"
    schema_file = Path(schema.__file__).resolve()
    offenders = []
    for path in sorted(root.rglob("*.py")):
        if path.resolve() == schema_file:
            continue
        for text in _string_literals(path):
            if "markets" not in text:
                continue
            named = [c for c in MARKET_COLUMNS
                     if re.search(rf"\b{c}\b", text)]
            if len(named) >= 5:
                offenders.append((str(path.relative_to(root)), named))
    assert not offenders, (
        f"`markets` tam satirini elle yazan SQL: {offenders}. "
        f"`store.schema.MARKET_SELECT` kullanin ve satiri "
        f"`market_from_row` ile ADLARLA cozun.")


def test_the_published_market_fields_are_a_subset_of_the_row():
    """`/api/markets`in yayinladigi alanlar tam satirin ALT KUMESI.

    Yayinlanan liste kendi SIRASINI koruyor (o sira JSON anahtar sirasi
    ve yanit sozlesmesinin parcasi), ama ADLARI tam satirdan gelmek
    ZORUNDA: listeye tabloda olmayan bir ad girerse SELECT calisma
    aninda patlar ve bunu ancak o uca giden bir istek gosterir."""
    from polybot.api.server import _MARKET_COLS

    extra = set(_MARKET_COLS) - set(MARKET_COLUMNS)
    assert not extra, f"`markets` tablosunda olmayan yayinlanan alan: {extra}"
