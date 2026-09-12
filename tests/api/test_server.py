"""FastAPI backend testleri.

Ag yok: her test gecici bir dizindeki Archive uzerinde calisir.
"""
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import duckdb
import pytest
from fastapi.testclient import TestClient

from polybot.api.readonly import ArchiveUnavailable
from polybot.api.server import app_factory, create_app
from polybot.core.types import BookLevel, BookSnapshot, Market, PriceTick
from polybot.store.writer import Archive

S = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)


def _market(slug="btc-updown-15m-1789152300", asset="btc", horizon=900, twap=60,
            offset_s=0):
    start = S + timedelta(seconds=offset_s)
    return Market(f"m-{slug}", slug, asset, horizon, start,
                  start + timedelta(seconds=horizon), twap, "tok_up", "tok_down")


@pytest.fixture
def archive(tmp_path):
    a = Archive(tmp_path)
    a.write_market(_market())
    a.write_price(PriceTick(S, "polymarket_rtds", "btcusdt", 60000.0))
    a.flush()
    yield a
    a.close()


@pytest.fixture
def client(archive):
    return TestClient(create_app(archive))


def test_health_reports_archive_counts(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["markets"] == 1
    assert body["prices"] == 1
    assert body["books"] == 0
    assert body["trades"] == 0


def test_health_reports_the_newest_archived_timestamps(client, archive):
    """Toplayicinin hala yaziyor olmasinin kaniti sayaclarin degil, son
    kaydin tazeligidir; arayuz bunu gosterecek."""
    archive.write_book(BookSnapshot(S, "tok_up", [BookLevel(0.48, 840.0)],
                                    [BookLevel(0.52, 100.0)], 1_789_152_300_000))
    archive.flush()
    body = client.get("/api/health").json()
    assert body["last_price_ts"] == "2026-09-10T12:00:00Z"
    assert body["last_book_ts"] == "2026-09-10T12:00:00Z"
    assert body["last_trade_ts"] is None


def test_markets_endpoint_returns_market(client):
    r = client.get("/api/markets")
    assert r.status_code == 200
    rows = r.json()
    assert rows[0]["slug"] == "btc-updown-15m-1789152300"
    assert rows[0]["twap_window_s"] == 60
    assert rows[0]["token_up"] == "tok_up"
    assert rows[0]["range_end"] == "2026-09-10T12:15:00Z"


def test_markets_endpoint_lists_newest_first(client, archive):
    archive.write_market(_market("eth-updown-5m-1789152600", "eth", 300, 30,
                                 offset_s=900))
    archive.flush()
    slugs = [m["slug"] for m in client.get("/api/markets").json()]
    assert slugs == ["eth-updown-5m-1789152600", "btc-updown-15m-1789152300"]


def test_prices_endpoint_filters_by_symbol(client):
    assert len(client.get("/api/prices?symbol=btcusdt").json()) == 1
    assert client.get("/api/prices?symbol=dogeusdt").json() == []


def test_prices_endpoint_returns_oldest_first_for_charting(client, archive):
    for i in range(1, 4):
        archive.write_price(PriceTick(S + timedelta(seconds=i), "polymarket_rtds",
                                      "btcusdt", 60000.0 + i))
    archive.flush()
    rows = client.get("/api/prices?symbol=btcusdt&limit=3").json()
    # limit en yeni 3 tick'i secer, sonra grafige artan zamanda verilir.
    assert [r["price"] for r in rows] == [60001.0, 60002.0, 60003.0]


def test_prices_endpoint_does_not_interpolate_sql(client):
    """Parametreli sorgu: enjeksiyon denemesi veri degil, sadece bos donmeli."""
    r = client.get("/api/prices", params={"symbol": "btcusdt' OR '1'='1"})
    assert r.status_code == 200
    assert r.json() == []


def test_book_endpoint_returns_only_the_newest_snapshot(client, archive):
    """`seq` kaynagin milisaniye zaman damgasini tasir, sira numarasi degil.
    Defter degismeden 1 Hz ile iki kez orneklenirse iki farkli `ts` ayni
    `seq` ile arsivlenir; en buyuk `seq`'e gore secmek iki ani birden
    dondurup defteri ikiye katlar."""
    seq = 1_789_152_300_000
    for i in (0, 1):
        archive.write_book(BookSnapshot(
            S + timedelta(seconds=i), "tok_up",
            [BookLevel(0.48, 840.0)], [BookLevel(0.52, 100.0)], seq,
        ))
    archive.flush()
    book = client.get("/api/book/tok_up").json()
    assert book == {"bids": [{"price": 0.48, "size": 840.0}],
                    "asks": [{"price": 0.52, "size": 100.0}],
                    "ts": "2026-09-10T12:00:01Z"}


def test_book_endpoint_sorts_levels_best_price_first(client, archive):
    archive.write_book(BookSnapshot(
        S, "tok_up",
        [BookLevel(0.40, 10.0), BookLevel(0.48, 840.0)],
        [BookLevel(0.60, 5.0), BookLevel(0.52, 100.0)], 1,
    ))
    archive.flush()
    book = client.get("/api/book/tok_up").json()
    assert [b["price"] for b in book["bids"]] == [0.48, 0.40]
    assert [a["price"] for a in book["asks"]] == [0.52, 0.60]


def test_book_endpoint_empty_for_unknown_token(client):
    r = client.get("/api/book/bilinmeyen")
    assert r.status_code == 200
    assert r.json() == {"bids": [], "asks": [], "ts": None}


def test_book_endpoint_does_not_interpolate_sql(client, archive):
    archive.write_book(BookSnapshot(S, "tok_up", [BookLevel(0.48, 1.0)], [], 1))
    archive.flush()
    r = client.get("/api/book/tok_up' OR '1'='1")
    assert r.status_code == 200
    assert r.json()["bids"] == []


def test_trades_endpoint_returns_newest_first(client, archive):
    for i, price in enumerate((0.51, 0.52, 0.53)):
        archive.write_trade(S + timedelta(seconds=i), "tok_up", price, 10.0,
                            "BUY", 0.0)
    archive.flush()
    rows = client.get("/api/trades").json()
    assert [r["price"] for r in rows] == [0.53, 0.52, 0.51]
    assert rows[0]["token_id"] == "tok_up"
    assert rows[0]["side"] == "BUY"
    assert rows[0]["ts"] == "2026-09-10T12:00:02Z"


def test_trades_endpoint_filters_by_token(client, archive):
    archive.write_trade(S, "tok_up", 0.51, 10.0, "BUY", 0.0)
    archive.write_trade(S, "tok_down", 0.49, 10.0, "SELL", 0.0)
    archive.flush()
    rows = client.get("/api/trades", params={"token_id": "tok_down"}).json()
    assert [r["price"] for r in rows] == [0.49]


def test_trades_endpoint_empty_for_unknown_token(client):
    r = client.get("/api/trades", params={"token_id": "bilinmeyen"})
    assert r.status_code == 200
    assert r.json() == []


def test_concurrent_requests_do_not_mix_results(archive):
    """FastAPI senkron endpoint'leri is parcacigi havuzunda kosturur; arayuz
    defteri 1 Hz, islemleri 3 sn'de bir cekiyor, yani istekler GERCEKTEN ust
    uste biner. Tek DuckDB baglantisi es zamanli kullanilirsa bir istegin
    `fetchall`'i digerinin sonucunu alir: canli olcumde /api/trades defter
    satirlarini trade sutunlariyla dondurdu (`{"ts": "bid", "size": <zaman>}`)
    ve arayuz coktu."""
    archive.write_trade(S, "tok_up", 0.51, 10.0, "BUY", 0.0)
    archive.write_book(BookSnapshot(
        S, "tok_up",
        [BookLevel(0.40 + i / 100, 10.0 + i) for i in range(30)],
        [BookLevel(0.70 + i / 100, 10.0 + i) for i in range(30)], 1))
    for i in range(200):
        archive.write_price(PriceTick(S + timedelta(seconds=i),
                                      "polymarket_rtds", "btcusdt", 60000.0 + i))
    archive.flush()

    problems: list[str] = []
    with TestClient(create_app(archive)) as client:
        def hammer(kind):
            for _ in range(30):
                if kind == "trades":
                    for row in client.get("/api/trades").json():
                        if row["token_id"] != "tok_up" or not isinstance(
                                row["size"], (int, float)):
                            problems.append(f"trades kirlendi: {row}")
                elif kind == "book":
                    body = client.get("/api/book/tok_up").json()
                    for lvl in body["bids"] + body["asks"]:
                        if not isinstance(lvl["price"], (int, float)):
                            problems.append(f"defter kirlendi: {lvl}")
                else:
                    for row in client.get("/api/prices?symbol=btcusdt").json():
                        if not isinstance(row["price"], (int, float)):
                            problems.append(f"fiyat kirlendi: {row}")

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(hammer, ["trades", "book", "prices"] * 2))

    assert not problems, problems[:3]


def test_live_websocket_pushes_health(client):
    with client.websocket_connect("/ws/live") as ws:
        msg = ws.receive_json()
    assert msg["markets"] == 1
    assert msg["prices"] == 1


class _ThreadRecordingArchive:
    """Her sorgunun HANGI is parcaciginda kostugunu kaydeder."""

    def __init__(self, inner):
        self._inner = inner
        self.threads: list[int] = []

    def query(self, sql):
        self.threads.append(threading.get_ident())
        return self._inner.query(sql)

    def query_params(self, sql, params):
        self.threads.append(threading.get_ident())
        return self._inner.query_params(sql, params)


def test_no_database_call_runs_on_the_event_loop(archive):
    """API toplayici sureci icinde barinacak: olay dongusu CLOB callback'ini
    tasiyor ve olculen trafik tek marketin iki token'inden ~252 msg/sn. Sunucu
    bir DuckDB sorgusunu dongude kosturursa callback bekler ve sunucu
    baglantiyi `1013 slow consumer` ile kapatir. Senkron endpoint'leri FastAPI
    zaten havuza atiyor; WS itmesi de atmali."""
    spy = _ThreadRecordingArchive(archive)
    app = create_app(spy)

    loop_thread: list[int] = []

    @app.get("/deneme/dongu")
    async def _loop_thread():          # async: olay dongusunde kosar
        loop_thread.append(threading.get_ident())
        return {}

    with TestClient(app) as client:
        client.get("/deneme/dongu")
        with client.websocket_connect("/ws/live") as ws:
            ws.receive_json()
        client.get("/api/health")
        client.get("/api/book/tok_up")

    assert loop_thread, "olay dongusu is parcacigi tespit edilemedi"
    assert spy.threads, "hic sorgu kosmadi"
    assert loop_thread[0] not in spy.threads, (
        "veritabani cagrisi olay dongusunde kostu"
    )


def test_app_factory_is_callable_with_no_arguments(tmp_path, monkeypatch):
    """`uvicorn --factory` fabrikayi argumansiz cagirir; create_app(archive)
    orada dogrudan kullanilamaz."""
    monkeypatch.setenv("POLYBOT_DATA_DIR", str(tmp_path))
    Archive(tmp_path).close()                 # toplayici bir kez kosmus
    app = app_factory()
    with TestClient(app) as c:
        body = c.get("/api/health").json()
    assert body["markets"] == 0
    assert body["ok"] is True


def test_app_factory_opens_the_archive_read_only(tmp_path, monkeypatch):
    """Toplayici ayni dosyayi yazarak tutuyor; API asla yazma koluna girmemeli."""
    monkeypatch.setenv("POLYBOT_DATA_DIR", str(tmp_path))
    Archive(tmp_path).close()
    app = app_factory()
    with TestClient(app) as c:
        c.get("/api/health")
    # DuckDB'nin yazmayi reddetmesi beklenir; cikplak Exception, arsivin hic
    # acilamamasi (ArchiveUnavailable) durumunu da gecmis sayardi.
    with pytest.raises(duckdb.InvalidInputException):
        app.state.archive.query("CREATE TABLE deneme (a INTEGER)")


def test_app_factory_does_not_invent_an_archive_that_is_not_there(
        tmp_path, monkeypatch):
    """Baska bir calisma dizininden baslatilan bir API kendine IKINCI bir bos
    arsiv yaratip `ok: true` ile sifir sayaclar donduruyordu: "toplayici
    hicbir sey toplamiyor" ile "yanlis dosyaya bakiyorum" ayni ekrana
    dusuyordu. Yuksek sesle durmali."""
    monkeypatch.setenv("POLYBOT_DATA_DIR", str(tmp_path / "yok"))
    app = app_factory()
    with TestClient(app) as c:
        body = c.get("/api/health").json()

    assert body["ok"] is False
    assert "yok" in body["detail"]
    assert not list((tmp_path / "yok").glob("*.duckdb")), "dosya YARATILMAMALI"


def test_health_carries_the_collector_status(archive):
    """Arsiv sayaclari yaniltici: `last_book_ts` butun token'larin MAX'i,
    yani 48 token'in 8'i tamamen sussa bile taze kalir. Kalici satir kaybi da
    arsivde hicbir iz birakmaz. Ikisi de saglik yanitinda gorunmeli."""
    status = {"tokens_tracked": 48, "tokens_live": 40, "tokens_silent": 8,
              "silent_tokens": ["a", "b"], "dropped_total": 12,
              "dropped_rows": {"books": 12}}
    with TestClient(create_app(archive, status=lambda: status)) as c:
        body = c.get("/api/health").json()

    assert body["collector"]["tokens_silent"] == 8
    assert body["collector"]["dropped_total"] == 12


def test_health_without_a_collector_reports_null_not_zero(client):
    """Ayri surecte kosan API toplayici durumunu BILEMEZ; sifir gostermek
    "her sey yolunda" diye okunurdu."""
    assert client.get("/api/health").json()["collector"] is None


def test_a_failing_collector_status_does_not_break_health(archive):
    def boom():
        raise RuntimeError("durum okunamadi")

    with TestClient(create_app(archive, status=boom)) as c:
        body = c.get("/api/health").json()
    assert body["ok"] is True
    assert body["collector"] is None


# --- KILITLI arsiv ile BOS arsiv AYRI cevaplar -------------------------

class _LockedArchive:
    """Her sorguda `ArchiveUnavailable` atan arsiv: toplayici dosyayi tutuyor."""

    def query(self, sql):
        raise ArchiveUnavailable("baska bir surec dosyayi tutuyor")

    def query_params(self, sql, params):
        raise ArchiveUnavailable("baska bir surec dosyayi tutuyor")


@pytest.fixture
def locked_client():
    return TestClient(create_app(_LockedArchive()))


@pytest.mark.parametrize("path", [
    "/api/markets",
    "/api/prices?symbol=btcusdt",
    "/api/book/tok_up",
    "/api/trades",
])
def test_a_locked_archive_is_not_reported_as_an_empty_one(locked_client, path):
    """`_rows` `ArchiveUnavailable`i yutup `[]` donuyordu.

    Sonuc: `/api/markets` bos donuyor ve pano "Henuz market arsivlenmedi.
    Toplayici ilk kesif turunu tamamlayinca buraya duser." yaziyordu -
    arsiv kilitliyken SPESIFIK, SAKIN ve YANLIS. Ustelik baslik ayni anda
    "arsiv kilitli" diyordu: IKI PANEL CELISIYORDU. `/api/health` ayrimi
    yapiyordu, tekil uclar yapmiyordu.
    """
    r = locked_client.get(path)
    assert r.status_code == 503
    assert "tutuyor" in r.json()["detail"]


def test_an_empty_archive_still_answers_with_an_empty_list(client):
    """Ayrimin oteki yarisi: GERCEKTEN bos arsiv 200 + [] doner."""
    r = client.get("/api/trades")
    assert r.status_code == 200
    assert r.json() == []
