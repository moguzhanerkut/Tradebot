# tests/feed/test_clob_ws.py
"""CLOB emir defteri akisi testleri.

Butun mesajlar canli yakalamadan (2026-09-10) gelen
`tests/fixtures/clob_capture.json` icindedir. Ag kullanilmaz.
"""
import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

import polybot.feed.clob_ws as clob_ws
from polybot.core.config import load_config
from polybot.core.types import BookLevel
from polybot.feed.clob_ws import BookStore, OrderBook, build_subscription, stream

FIX = Path(__file__).parent.parent / "fixtures" / "clob_capture.json"
_CAPTURE = json.loads(FIX.read_text(encoding="utf-8"))

# Yakalamadaki tek marketin iki token'i: Up ve Down.
TOKEN_UP, TOKEN_DOWN = _CAPTURE["clobTokenIds"]
MESSAGES = _CAPTURE["messages"]


def _first(event_type: str, asset_id: str | None = None) -> dict:
    for msg in MESSAGES:
        if msg.get("event_type") != event_type:
            continue
        if asset_id is None or msg.get("asset_id") == asset_id:
            return msg
    raise AssertionError(f"fixture'da yok: {event_type} {asset_id}")


BOOK_UP = _first("book", TOKEN_UP)        # 99 bid, 0 ask (tek tarafli)
BOOK_DOWN = _first("book", TOKEN_DOWN)    # 0 bid, 99 ask
PRICE_CHANGE = _first("price_change")     # tek mesaj, iki token
LAST_TRADE = _first("last_trade_price")
TICK_SIZE = _first("tick_size_change")

BOOK_TS_MS = int(BOOK_UP["timestamp"])


def _ts() -> datetime:
    return datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)


def _entry(asset_id: str, price: str, size: str, side: str) -> dict:
    """price_changes dizisindeki bir girdinin canli bicimi."""
    return {"asset_id": asset_id, "price": price, "size": size, "side": side,
            "hash": "0" * 40, "best_bid": "0.99", "best_ask": "1"}


# --- abonelik -----------------------------------------------------------

def test_build_subscription_exact_format():
    assert build_subscription([TOKEN_UP, TOKEN_DOWN]) == {
        "assets_ids": [TOKEN_UP, TOKEN_DOWN],
        "type": "market",
    }


# --- OrderBook: snapshot ------------------------------------------------

def test_snapshot_gives_highest_bid_and_no_ask_on_one_sided_book():
    """Canli yakalamada defter tek tarafliydi: 99 bid, 0 ask."""
    book = OrderBook(TOKEN_UP)
    book.apply_snapshot(BOOK_UP)

    best = book.best_bid()
    assert best is not None
    assert best.price == 0.99          # en yuksek alis
    assert best.size == 17280.43
    assert book.best_ask() is None     # tek tarafli defter gecerli
    assert book.last_ts_ms == BOOK_TS_MS


def test_snapshot_gives_lowest_ask_on_ask_only_book():
    book = OrderBook(TOKEN_DOWN)
    book.apply_snapshot(BOOK_DOWN)

    best = book.best_ask()
    assert best is not None
    assert best.price == 0.01          # en dusuk satis
    assert book.best_bid() is None


def test_to_snapshot_orders_both_sides_ascending_and_uses_timestamp_as_seq():
    """`seq` diye bir alan gelmiyor; son gorulen timestamp (ms) kullanilir.
    Ask seviyeleri telde azalan sirada geliyor, artan siraya cevrilmeli."""
    store = BookStore()
    store.handle(BOOK_UP)
    store.handle(BOOK_DOWN)

    up = store.book(TOKEN_UP).to_snapshot(_ts())
    down = store.book(TOKEN_DOWN).to_snapshot(_ts())

    assert [lv.price for lv in up.bids] == sorted(lv.price for lv in up.bids)
    assert len(up.bids) == 99 and up.asks == []
    assert [lv.price for lv in down.asks] == sorted(lv.price for lv in down.asks)
    # Telde ilk gelen ask 0.99'du; artan sirada sonuncu olmali.
    assert down.asks[0].price == 0.01 and down.asks[-1].price == 0.99
    assert up.seq == BOOK_TS_MS
    assert up.ts == _ts() and up.token_id == TOKEN_UP


# --- BookStore: price_change yonlendirmesi ------------------------------

def test_price_change_updates_both_tokens_of_the_market():
    """Tek price_change mesaji hem Up hem Down token'ini gunceller;
    ust seviyedeki `market` ikisinin ortak condition id'sidir."""
    store = BookStore()
    store.handle(BOOK_UP)
    store.handle(BOOK_DOWN)

    touched = store.handle(PRICE_CHANGE)

    assert sorted(touched) == sorted([TOKEN_UP, TOKEN_DOWN])
    # Yakalamadaki girdiler: Up 0.01 BUY 4435.21, Down 0.99 SELL 4435.21
    assert store.book(TOKEN_UP).bids[0.01] == 4435.21
    assert store.book(TOKEN_DOWN).asks[0.99] == 4435.21


def test_zero_size_removes_the_level():
    store = BookStore()
    store.handle(BOOK_UP)
    assert 0.01 in store.book(TOKEN_UP).bids

    store.handle({"event_type": "price_change", "timestamp": str(BOOK_TS_MS + 10),
                  "price_changes": [_entry(TOKEN_UP, "0.01", "0", "BUY")]})

    assert 0.01 not in store.book(TOKEN_UP).bids
    assert store.book(TOKEN_UP).best_bid().price == 0.99


def test_zero_size_level_in_a_snapshot_is_not_kept():
    """Sifir boyutlu seviye "kaldirildi" demek; defterin tepesine hayalet
    seviye yazmak arsivi yanlislastirirdi."""
    book = OrderBook(TOKEN_UP)
    book.apply_snapshot(dict(BOOK_UP, bids=[{"price": "0.99", "size": "0"},
                                            {"price": "0.98", "size": "12.5"}]))

    assert book.best_bid() == BookLevel(0.98, 12.5)


def test_price_change_for_token_without_snapshot_writes_no_book(
):
    """Snapshot'i gelmemis token icin yanlis defter yazmaktansa yazma.

    AMA MESAJ GELDI: donen liste CANLILIK olcusudur, "defter kuruldu mu"
    degil. Olcut "mesaj geldi mi" olmali - yoksa snapshot'i gecikmis bir
    token, mesajlari akarken OLU sayilir.
    """
    store = BookStore()

    seen = store.handle(PRICE_CHANGE)

    assert store.books == {}
    assert store.book(TOKEN_UP) is None
    # Defter YOK ama mesaj GELDI: token canlilik isareti almali.
    assert sorted(seen) == sorted([TOKEN_UP, TOKEN_DOWN])


def test_price_change_routes_only_known_tokens_of_a_mixed_message():
    store = BookStore()
    store.handle(BOOK_UP)

    seen = store.handle(PRICE_CHANGE)

    # DEFTER yalnizca snapshot'i gelmis token icin kurulur...
    assert store.book(TOKEN_DOWN) is None
    assert store.book(TOKEN_UP) is not None
    # ...ama MESAJ ikisi icin de geldi; donen liste canliligi olcer.
    assert sorted(seen) == sorted([TOKEN_UP, TOKEN_DOWN])


# --- parca filtresi -----------------------------------------------------
#
# Sunucu bir marketin `price_changes` dizisinin TAMAMINI, o marketin HERHANGI
# bir token'ina abone olan HER baglantiya yolluyor (2026-09-11 canli olcumu:
# yalnizca UP'a abone tek baglanti 15.229 price_change aldi, 15.229'unda da
# DOWN girdisi vardi). Bir marketin iki token'i ayri parcalara dustugu icin
# ayni girdi iki baglantidan iki kez geliyordu.

def test_entries_for_a_token_this_connection_did_not_subscribe_are_ignored():
    """Baglanti yalnizca KENDI abone oldugu token'lari uygular."""
    store = BookStore()
    store.handle(BOOK_UP)
    store.handle(BOOK_DOWN)
    before = dict(store.book(TOKEN_DOWN).asks)

    touched = store.handle(PRICE_CHANGE, {TOKEN_UP})

    assert touched == [TOKEN_UP]
    assert store.book(TOKEN_UP).bids[0.01] == 4435.21
    # Down defteri hic dokunulmadi: ne veri yazildi ne esik ilerledi.
    assert store.book(TOKEN_DOWN).asks == before
    assert store.book(TOKEN_DOWN).last_ts_ms == BOOK_TS_MS
    assert store.book(TOKEN_DOWN).stale_drops == 0


def test_every_entry_for_a_subscribed_token_is_applied():
    """Filtre SADECE baskasinin token'ini eler; abone olunan her girdi uygulanir."""
    store = BookStore()
    store.handle(BOOK_UP)
    store.handle(BOOK_DOWN)

    touched = store.handle(PRICE_CHANGE, {TOKEN_UP, TOKEN_DOWN})

    assert sorted(touched) == sorted([TOKEN_UP, TOKEN_DOWN])
    assert store.book(TOKEN_UP).bids[0.01] == 4435.21
    assert store.book(TOKEN_DOWN).asks[0.99] == 4435.21


def test_book_snapshot_for_an_unsubscribed_token_is_ignored():
    """Snapshot da parcaya aittir; baska parcanin token'i icin defter acilmaz."""
    store = BookStore()

    assert store.handle(BOOK_DOWN, {TOKEN_UP}) == []
    assert store.books == {}


def test_cross_shard_copies_no_longer_look_like_stale_updates():
    """Iki parca AYNI mesaji aliyor ve aralarinda sira garantisi yok.

    Filtresiz halde ikinci baglantinin kopyasi, esigi o arada ilerletmis
    guncellemeye gore geri gitmis gorunuyor ve `stale_drops` sayaciyla
    bagiriyordu - gercek bir zaman damgasi arizasi bu gurultunun icinde
    gorunmez olur.
    """
    older = {"event_type": "price_change", "timestamp": str(BOOK_TS_MS + 10),
             "price_changes": [_entry(TOKEN_UP, "0.50", "10", "BUY"),
                               _entry(TOKEN_DOWN, "0.50", "10", "SELL")]}
    newer = {"event_type": "price_change", "timestamp": str(BOOK_TS_MS + 20),
             "price_changes": [_entry(TOKEN_UP, "0.60", "20", "BUY"),
                               _entry(TOKEN_DOWN, "0.60", "20", "SELL")]}

    def run(filtered: bool) -> BookStore:
        store = BookStore()
        store.handle(BOOK_UP)
        store.handle(BOOK_DOWN)
        up = {TOKEN_UP} if filtered else None
        down = {TOKEN_DOWN} if filtered else None
        # UP baglantisi ikisini de isledi, DOWN baglantisi arkadan geliyor.
        store.handle(older, up)
        store.handle(newer, up)
        store.handle(older, down)
        store.handle(newer, down)
        return store

    unfiltered = run(False)
    assert unfiltered.book(TOKEN_DOWN).stale_drops == 1      # arizanin kendisi

    store = run(True)
    assert store.book(TOKEN_UP).stale_drops == 0
    assert store.book(TOKEN_DOWN).stale_drops == 0
    # Ve hicbir gercek guncelleme kaybolmadi: iki defter de son duruma vardi.
    assert store.book(TOKEN_UP).bids[0.50] == 10
    assert store.book(TOKEN_UP).bids[0.60] == 20
    assert store.book(TOKEN_DOWN).asks[0.50] == 10
    assert store.book(TOKEN_DOWN).asks[0.60] == 20


def test_standalone_store_without_a_shard_applies_everything():
    """`tokens=None` = filtre yok. BookStore tek basina kullanilabilir kalmali."""
    store = BookStore()
    store.handle(BOOK_UP, None)
    store.handle(BOOK_DOWN, None)

    assert sorted(store.handle(PRICE_CHANGE, None)) == sorted([TOKEN_UP, TOKEN_DOWN])


def test_empty_shard_filter_is_not_confused_with_no_filter():
    """Bos kume "hicbir sey" demek; None "hepsi" demek. Karistirilirsa
    filtre sessizce kapanir."""
    store = BookStore()
    store.handle(BOOK_UP)
    before = dict(store.book(TOKEN_UP).bids)

    assert store.handle(PRICE_CHANGE, frozenset()) == []
    assert store.book(TOKEN_UP).bids == before


# --- eskilik korumasi ---------------------------------------------------

def test_backwards_timestamp_is_dropped_and_counted():
    """`seq` olmadigi icin tek tutarlilik korumasi timestamp'in geri
    gitmemesi."""
    book = OrderBook(TOKEN_UP)
    book.apply_snapshot(BOOK_UP)

    book.apply_price_change_entry(
        _entry(TOKEN_UP, "0.555", "1000", "BUY"), BOOK_TS_MS - 1)

    assert 0.555 not in book.bids          # yeni seviye acilmadi
    assert book.stale_drops == 1
    assert book.last_ts_ms == BOOK_TS_MS


def test_same_millisecond_update_is_applied():
    """Saniyede ~252 mesaj geliyor; ayni milisaniyedeki guncellemeler
    gercek veridir, eskilik sayilip atilmamali."""
    book = OrderBook(TOKEN_UP)
    book.apply_snapshot(BOOK_UP)

    book.apply_price_change_entry(
        _entry(TOKEN_UP, "0.555", "1000", "BUY"), BOOK_TS_MS)

    assert book.bids[0.555] == 1000.0
    assert book.stale_drops == 0


def test_snapshot_recovers_a_book_frozen_by_a_skewed_timestamp():
    """Ileri kaymis tek bir zaman damgasi esigi gercek zamanin onune atar
    ve o andan sonra her gercek guncelleme reddedilir. Snapshot delta degil
    tam durum oldugu icin esige takilmaz: donmus defterin tek cikis yolu."""
    store = BookStore()
    store.handle(BOOK_UP)
    skewed = str(BOOK_TS_MS + 3_600_000)                  # bir saat ileri
    store.handle({"event_type": "price_change", "timestamp": skewed,
                  "price_changes": [_entry(TOKEN_UP, "0.421", "1.0", "BUY")]})

    # Kaymadan sonra gercek guncellemeler reddediliyor: defter donmus.
    store.handle({"event_type": "price_change", "timestamp": str(BOOK_TS_MS + 10),
                  "price_changes": [_entry(TOKEN_UP, "0.431", "2.0", "BUY")]})
    assert 0.431 not in store.book(TOKEN_UP).bids
    assert store.book(TOKEN_UP).stale_drops == 1

    # Yeni snapshot defteri de esigi de geri aliyor.
    store.handle(dict(BOOK_UP, timestamp=str(BOOK_TS_MS + 20),
                      bids=[{"price": "0.441", "size": "3.0"}], asks=[]))
    assert store.book(TOKEN_UP).bids == {0.441: 3.0}
    assert store.book(TOKEN_UP).last_ts_ms == BOOK_TS_MS + 20

    # ve normal guncellemeler yeniden uygulaniyor.
    store.handle({"event_type": "price_change", "timestamp": str(BOOK_TS_MS + 30),
                  "price_changes": [_entry(TOKEN_UP, "0.451", "4.0", "BUY")]})
    assert store.book(TOKEN_UP).bids[0.451] == 4.0


def test_stale_drop_is_logged(caplog):
    """Sessizce guncelleme dusuren bir defter fark edilmez; en az bir uyari
    cikmali."""
    book = OrderBook(TOKEN_UP)
    book.apply_snapshot(BOOK_UP)

    with caplog.at_level(logging.WARNING, logger="polybot.feed.clob_ws"):
        book.apply_price_change_entry(
            _entry(TOKEN_UP, "0.555", "1000", "BUY"), BOOK_TS_MS - 1)

    assert book.stale_drops == 1
    assert any(TOKEN_UP in r.getMessage() for r in caplog.records)


# --- defteri degistirmeyen mesajlar -------------------------------------

def test_the_store_totals_stale_drops_across_all_books():
    """`stale_drops` defter BASINA duruyordu ve hicbir yerden yayinlanmiyordu.

    Bir token'in snapshot'i kesilip delta'lari esik nedeniyle reddedilirse
    defter DONAR, dedup yazmaz ve arsivde `schema.py`'nin saydigi uc
    sebebe eklenen, LISTELENMEMIS BIR DORDUNCU bosluk sebebi olusur.
    """
    store = BookStore()
    store.handle(BOOK_UP)
    assert store.stale_drops() == 0

    store.book(TOKEN_UP).apply_price_change_entry(
        _entry(TOKEN_UP, "0.555", "1000", "BUY"), BOOK_TS_MS - 1)

    assert store.stale_drops() == 1


def test_forgetting_a_book_does_not_forget_its_stale_drops():
    """Sayac, defteriyle birlikte SILINEMEZ.

    Toplayici her yeniden abonelikte butun defterleri bellekten dusuruyor
    (olculdu: 100,9 dakikada 42 kez). Sayac defterin icinde kalsaydi,
    "hic bayat guncelleme olmadi" ile "olanlar 42 kez silindi" tek
    sayiya - sifira - cokerdi ve insanin gordugu sakin olan olurdu.
    """
    store = BookStore()
    store.handle(BOOK_UP)
    store.book(TOKEN_UP).apply_price_change_entry(
        _entry(TOKEN_UP, "0.555", "1000", "BUY"), BOOK_TS_MS - 1)

    store.forget(TOKEN_UP)

    assert store.book(TOKEN_UP) is None
    assert store.stale_drops() == 1


def test_last_trade_price_leaves_book_untouched():
    store = BookStore()
    store.handle(BOOK_UP)
    before = dict(store.book(TOKEN_UP).bids)

    assert store.handle(LAST_TRADE) == []
    assert store.book(TOKEN_UP).bids == before


def test_tick_size_change_is_logged_and_harmless():
    """Canli yakalamada 0.01 -> 0.001 degisimi gercekten gorunuyor."""
    store = BookStore()
    store.handle(BOOK_UP)

    assert store.handle(TICK_SIZE) == []
    assert store.book(TOKEN_UP).best_bid().price == 0.99


def test_unknown_event_type_is_ignored():
    assert BookStore().handle({"event_type": "yeni_bir_sey", "asset_id": TOKEN_UP}) == []


@pytest.mark.parametrize("msg", [
    None,
    "duz metin",
    {},
    {"event_type": "book"},                                   # asset_id yok
    {"event_type": "book", "asset_id": TOKEN_UP, "bids": "liste degil"},
    {"event_type": "book", "asset_id": TOKEN_UP,
     "bids": [{"price": "abc", "size": "1"}], "asks": None, "timestamp": "yok"},
    {"event_type": "price_change"},                           # price_changes yok
    {"event_type": "price_change", "price_changes": {}},
    {"event_type": "price_change", "timestamp": "1789070944329",
     "price_changes": ["girdi degil", {"asset_id": TOKEN_UP}]},
])
def test_handle_never_raises_on_malformed(msg):
    store = BookStore()
    store.handle(BOOK_UP)
    assert isinstance(store.handle(msg), list)


def test_empty_book_has_no_best_levels_and_snapshots_cleanly():
    book = OrderBook(TOKEN_UP)
    assert book.best_bid() is None and book.best_ask() is None
    snap = book.to_snapshot(_ts())
    assert snap.bids == [] and snap.asks == [] and snap.seq == 0


# --- stream -------------------------------------------------------------

class _FakeWS:
    """Verilen mesajlari sirayla dondurur, bitince kopar."""

    def __init__(self, messages):
        self.messages = list(messages)
        self.sent = []

    async def send(self, raw):
        self.sent.append(raw)

    async def recv(self):
        if not self.messages:
            raise OSError("baglanti dustu")
        return self.messages.pop(0)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _IdleWS(_FakeWS):
    """Mesajlari bitince kopmaz, gercek soket gibi bekler."""

    async def recv(self):
        if self.messages:
            return self.messages.pop(0)
        await asyncio.Event().wait()


class _FakeConnect:
    """Her cagrida yeni bir sahte baglanti verir ve cagrilari kaydeder."""

    def __init__(self, factory):
        self._factory = factory
        self.sockets = []
        self.urls = []

    def __call__(self, url, **kwargs):
        self.urls.append(url)
        ws = self._factory(len(self.sockets))
        self.sockets.append(ws)
        return ws

    @property
    def subscriptions(self) -> list[dict]:
        return [json.loads(ws.sent[0]) for ws in self.sockets if ws.sent]


class _RaisingWS(_FakeWS):
    """Mesajlarini verdikten sonra verilen istisnayla kopar."""

    def __init__(self, messages, exc):
        super().__init__(messages)
        self._exc = exc

    async def recv(self):
        if self.messages:
            return self.messages.pop(0)
        raise self._exc


def _slow_consumer_close() -> ConnectionClosedError:
    """Canlida 24 token abone olununca gelen kapanis."""
    return ConnectionClosedError(
        Close(1013, "try again later - slow consumer: send buffer full"), None)


def _install(monkeypatch, connect) -> list[float]:
    """Sahte baglantiyi kurar; beklenen geri cekilme surelerini toplar."""
    monkeypatch.setattr(clob_ws.websockets, "connect", connect)
    real_sleep = asyncio.sleep        # yama global asyncio.sleep'i degistiriyor
    delays: list[float] = []

    async def no_wait(seconds):       # gercekten beklemek testte anlamsiz
        delays.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(clob_ws.asyncio, "sleep", no_wait)
    return delays


class _LogWatcher(logging.Handler):
    """Beklenen log satiri yazilir yazilmaz bir olayi kurar.

    Sabit `sleep` ile beklemek yerine kullanilir: log gercekten o anda mi
    yaziliyor, yoksa vardiya sonunda mi, ancak boyle ayirt edilebilir.
    """

    def __init__(self, needle: str, event: asyncio.Event):
        super().__init__()
        self._needle = needle
        self._event = event

    def emit(self, record):
        if self._needle in record.getMessage():
            self._event.set()


def _sink(seen: list):
    """`on_message(msg, tokens)` imzali, mesaji biriktiren tuketici."""
    def on_message(msg, tokens):
        seen.append(msg)
    return on_message


async def _cancel(task):
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_stream_sends_subscription_and_dispatches_messages(monkeypatch):
    connect = _FakeConnect(lambda n: _FakeWS([json.dumps(BOOK_UP)]))
    _install(monkeypatch, connect)
    seen = []

    await stream(load_config(), [TOKEN_UP], _sink(seen),
                 should_run=lambda: not seen)

    assert connect.urls == [load_config().clob_ws_url]
    assert connect.subscriptions == [build_subscription([TOKEN_UP])]
    assert [m["event_type"] for m in seen] == ["book"]


async def test_stream_shards_tokens_across_concurrent_connections(monkeypatch):
    """24 token'a tek baglantidan abone olununca sunucu 1013 slow consumer
    ile kapatiyor; abonelik parcalanmali.

    Sahte soketler mesajlari bitince kopmadan bekler: parcalar sirayla
    calissaydi ikinci ve ucuncu baglanti hic acilmaz, test asardi.
    """
    tokens = [f"tok{i}" for i in range(17)]
    all_connected = asyncio.Event()

    def factory(index):
        if index == 2:                      # ucuncu ve son parca
            all_connected.set()
        return _IdleWS([json.dumps(BOOK_UP)])

    connect = _FakeConnect(factory)
    _install(monkeypatch, connect)
    seen = []

    task = asyncio.create_task(
        stream(load_config(), tokens, _sink(seen), max_per_conn=8))
    await asyncio.wait_for(all_connected.wait(), timeout=2)
    await _cancel(task)

    subs = connect.subscriptions
    assert len(subs) == 3                                   # 8 + 8 + 1
    assert [len(s["assets_ids"]) for s in subs] == [8, 8, 1]
    assert sorted(t for s in subs for t in s["assets_ids"]) == sorted(tokens)
    assert len(seen) == 3            # her parca kendi mesajini iletti


async def test_stream_tells_the_callback_which_tokens_the_connection_subscribed(monkeypatch):
    """Sunucu marketin butun girdilerini her aboneye yolluyor; "bu mesaj kimin
    icin" sorusunun cevabi mesajda degil, geldigi BAGLANTIDA. Tuketici bunu
    bilmezse ayni girdiyi iki parcadan iki kez uygular."""
    tokens = [f"tok{i}" for i in range(17)]
    all_connected = asyncio.Event()

    def factory(index):
        if index == 2:                      # ucuncu ve son parca
            all_connected.set()
        return _IdleWS([json.dumps(BOOK_UP)])

    connect = _FakeConnect(factory)
    _install(monkeypatch, connect)
    seen: list = []

    task = asyncio.create_task(
        stream(load_config(), tokens, lambda m, t: seen.append(t),
               max_per_conn=8))
    await asyncio.wait_for(all_connected.wait(), timeout=2)
    await _cancel(task)

    # Her parca KENDI aboneligini bildirdi; birlesimleri butun token kumesi.
    assert sorted(sorted(s) for s in seen) == [
        sorted(shard) for shard in clob_ws.shard_tokens(tokens, 8)]
    assert all(isinstance(s, frozenset) for s in seen)


async def test_stream_accepts_a_list_of_messages_in_one_frame(monkeypatch):
    frame = json.dumps([BOOK_UP, PRICE_CHANGE])
    connect = _FakeConnect(lambda n: _FakeWS([frame]))
    _install(monkeypatch, connect)
    seen = []

    await stream(load_config(), [TOKEN_UP], _sink(seen),
                 should_run=lambda: len(seen) < 2)

    assert [m["event_type"] for m in seen] == ["book", "price_change"]


async def test_stream_survives_malformed_frame_without_dropping_connection(monkeypatch):
    connect = _FakeConnect(lambda n: _FakeWS(["", "json degil", json.dumps(BOOK_UP)]))
    _install(monkeypatch, connect)
    seen = []

    await stream(load_config(), [TOKEN_UP], _sink(seen),
                 should_run=lambda: not seen)

    assert len(connect.sockets) == 1        # yeniden baglanmadi
    assert len(seen) == 1


async def test_stream_reconnects_after_drop(monkeypatch):
    connect = _FakeConnect(lambda n: _FakeWS([json.dumps(BOOK_UP)]))
    _install(monkeypatch, connect)
    seen = []

    await stream(load_config(), [TOKEN_UP], _sink(seen),
                 should_run=lambda: len(seen) < 2)

    assert len(connect.sockets) == 2


async def test_stream_survives_a_raising_consumer(monkeypatch):
    """Tuketici hatasi soket hatasi degil. Disaridaki yeniden baglanma
    try'ina birakilsaydi saglam bir soket kapatilir, gidis-donuste bu
    baglantinin butun mesajlari kaybolurdu."""
    seen = []

    def sink(msg, tokens):
        seen.append(msg)
        if len(seen) == 1:
            raise RuntimeError("arsivci patladi")

    connect = _FakeConnect(
        lambda n: _FakeWS([json.dumps(BOOK_UP), json.dumps(LAST_TRADE)]))
    delays = _install(monkeypatch, connect)

    # Sinirli: hatanin sonsuz yeniden baglanma dongusune donmesi testi
    # asmakla kalmali, takmakla degil.
    await asyncio.wait_for(
        stream(load_config(), [TOKEN_UP], sink, should_run=lambda: len(seen) < 2),
        timeout=2)

    assert len(connect.sockets) == 1                  # yeniden baglanmadi
    assert delays == []                               # geri cekilme yok
    assert [m["event_type"] for m in seen] == ["book", "last_trade_price"]


async def test_backoff_does_not_reset_just_because_data_arrived(monkeypatch):
    """1013'te sunucu once bir yigin mesaj basip sonra kapatiyor. "Veri
    geldi" olcutu ile geri cekilme her seferinde 1sn'ye donerdi: saniyede
    bir yeniden baglanip ayni duvara toslamak."""
    connect = _FakeConnect(lambda n: _FakeWS([json.dumps(BOOK_UP)]))
    delays = _install(monkeypatch, connect)
    seen = []

    await stream(load_config(), [TOKEN_UP], _sink(seen),
                 should_run=lambda: len(delays) < 2)

    assert delays == [1.0, 2.0]                       # buyuyor
    assert len(seen) == 2                             # her kosuda veri geldi


async def test_backoff_resets_after_a_connection_that_stayed_up(monkeypatch):
    """Bir sure ayakta kalabilen baglanti saglikliydi; sonraki kopusta
    bastan baslanmali."""
    connect = _FakeConnect(lambda n: _FakeWS([json.dumps(BOOK_UP)]))
    delays = _install(monkeypatch, connect)
    monkeypatch.setattr(clob_ws, "_STABLE_CONN_S", 0.0)
    seen = []

    await stream(load_config(), [TOKEN_UP], _sink(seen),
                 should_run=lambda: len(delays) < 2)

    assert delays == [1.0, 1.0]


async def test_slow_consumer_close_backs_off_hard_and_names_the_cause(
        monkeypatch, caplog):
    """1013 siradan bir kopus degil: sunucu "try again later" diyor ve
    muhtemel neden tek baglantidaki token sayisi."""
    connect = _FakeConnect(
        lambda n: _RaisingWS([json.dumps(BOOK_UP)], _slow_consumer_close()))
    delays = _install(monkeypatch, connect)
    seen = []

    with caplog.at_level(logging.ERROR, logger="polybot.feed.clob_ws"):
        await stream(load_config(), [TOKEN_UP], _sink(seen),
                     should_run=lambda: not delays)

    assert delays == [30.0]                           # tavana ciktik
    messages = [r.getMessage() for r in caplog.records]
    assert any("1013" in m and "max_per_conn" in m for m in messages)


async def test_stream_isolates_a_failed_shard_from_its_siblings(
        monkeypatch, caplog):
    """Bir parca beklenmedik sekilde cikarsa gather firlayip kardesleri
    beklenmeyen gorevler olarak birakmamali: stream'i yeniden baslatan bir
    yonetici ayni token'lar icin baglantiyi ikiye katlardi."""
    seen = []
    calls = []

    def should_run():
        calls.append(1)
        if len(calls) == 1:                            # ilk parcayi dusur
            raise RuntimeError("yonetici bozuk")
        return len(seen) < 1

    connect = _FakeConnect(lambda n: _FakeWS([json.dumps(BOOK_UP)]))
    _install(monkeypatch, connect)

    with caplog.at_level(logging.INFO, logger="polybot.feed.clob_ws"):
        await asyncio.wait_for(
            stream(load_config(), ["a", "b"], _sink(seen),
                   should_run=should_run, max_per_conn=1), timeout=2)

    assert len(seen) == 1                              # kardes parca calisti
    messages = [r.getMessage() for r in caplog.records]
    assert any("parcasi oldu" in m for m in messages)          # olen parca
    assert any("1 tanesi hata ile dustu" in m for m in messages)  # ozet


async def test_a_dying_shard_is_logged_while_its_siblings_still_run(monkeypatch):
    """Uretimde kardes parcalar sonsuza kadar calisir, yani `gather` hic
    donmez. Hata yalnizca gather sonrasinda taransaydi olen parcanin 8
    token'i surec boyunca hic akmadan, tek satir log bile cikmadan
    kaybolurdu - degistirdigi hatadan daha sessiz bir ariza."""
    died = asyncio.Event()
    watcher = _LogWatcher("parcasi oldu", died)
    clob_ws.log.addHandler(watcher)
    calls = []

    def should_run():
        calls.append(1)
        if len(calls) == 1:                            # ilk parcayi dusur
            raise RuntimeError("yonetici bozuk")
        return True                                    # kardes hic durmaz

    connect = _FakeConnect(lambda n: _IdleWS([json.dumps(BOOK_UP)]))
    _install(monkeypatch, connect)
    seen = []
    task = asyncio.create_task(
        stream(load_config(), ["a", "b"], _sink(seen),
               should_run=should_run, max_per_conn=1))
    try:
        # Sinirli bekleme: log gecikirse test asar, takilmaz.
        await asyncio.wait_for(died.wait(), timeout=2)
        assert not task.done()             # kardes parca hala calisiyor
        assert len(seen) == 1              # ve veri iletmeye devam etti
    finally:
        clob_ws.log.removeHandler(watcher)
        await _cancel(task)


async def test_stream_does_not_connect_without_tokens(monkeypatch):
    connect = _FakeConnect(lambda n: _FakeWS([]))
    _install(monkeypatch, connect)

    await stream(load_config(), [], lambda m, t: None)

    assert connect.urls == []


async def test_stream_propagates_cancellation(monkeypatch):
    """Gorev 10 gorevi iptal ettiginde yeniden baglanma dongusune dusmemeli."""
    started = asyncio.Event()

    class _Hanging(_FakeWS):
        async def recv(self):
            started.set()
            await asyncio.Event().wait()

    connect = _FakeConnect(lambda n: _Hanging([]))
    _install(monkeypatch, connect)

    task = asyncio.create_task(
        stream(load_config(), [TOKEN_UP, "tok2"], lambda m, t: None, max_per_conn=1))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()


# --- son tur inceleme: yeniden baglanmada defter sifirlama ---------------

async def test_reconnect_resets_the_books_before_subscribing(monkeypatch):
    """Kopus sonrasi defterler sifirlanmazsa, yeni `book` snapshot'indan ONCE
    ulasan `price_change`ler KOPUS ONCESI defterin uzerine uygulanir ve ortaya
    cikan melez defter arsive taze bir degisiklik diye girer. Sifirlama
    abonelikten ONCE olmali: sonra olsaydi arada gelen ilk snapshot silinirdi.
    """
    connect = _FakeConnect(lambda n: _FakeWS([json.dumps(BOOK_UP)]))
    _install(monkeypatch, connect)
    sent_at_reset = []

    def on_reset(token_ids):
        assert token_ids == [TOKEN_UP]
        sent_at_reset.append(list(connect.sockets[-1].sent))

    await stream(load_config(), [TOKEN_UP], lambda m, t: None,
                 should_run=lambda: len(connect.sockets) < 2,
                 on_reset=on_reset)

    assert len(connect.sockets) == 2, "test kurulumu: yeniden baglanilmali"
    assert sent_at_reset == [[], []], "sifirlama abonelik gonderilmeden once"


async def test_a_failing_reset_hook_does_not_drop_the_connection(
        monkeypatch, caplog):
    """Tuketici arizasi soket arizasi degil: kanca patlarsa saglam baglantiyi
    kapatmak o parcanin butun mesajlarini kaybettirirdi."""
    connect = _FakeConnect(lambda n: _FakeWS([json.dumps(BOOK_UP)]))
    _install(monkeypatch, connect)
    seen = []

    def boom(_token_ids):
        raise RuntimeError("kanca patladi")

    with caplog.at_level(logging.ERROR, logger="polybot.feed.clob_ws"):
        await stream(load_config(), [TOKEN_UP], _sink(seen),
                     should_run=lambda: not seen, on_reset=boom)

    assert [m["event_type"] for m in seen] == ["book"], "mesaj yine islenmeli"
    assert len(connect.sockets) == 1
