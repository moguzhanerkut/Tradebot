# tests/test_collector.py
"""Toplayici orkestrator testleri.

Ag kullanilmaz: kesif, CLOB ve RTDS akislari sahtelenir. Defter mesajlari
canli yakalamadan (`tests/fixtures/clob_capture.json`) gelir.

Dongu testlerinde sabit `sleep` ile senkronizasyon YAPILMAZ; acik
`asyncio.Event` sinyalleri `wait_for` ile sinirlandirilarak beklenir.
"""
import asyncio
import json
import logging
import re
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import polybot.collector as collector
import polybot.store.writer as writer
from polybot.collector import Collector
from polybot.core.config import Config
from polybot.core.types import BookLevel, BookSnapshot, Market, PriceTick
from polybot.feed import gamma
from polybot.feed.clob_ws import OrderBook
from polybot.feed.rtds import symbols_for
from polybot.store.writer import Archive
from tests.dashboard_sources import (
    JS_REGEX_PRECEDING as _JS_REGEX_PRECEDING,
    dashboard_sources as _dashboard_sources,
    strip_js_comments as _strip_js_comments,
)

FIX = Path(__file__).parent / "fixtures" / "clob_capture.json"
_CAPTURE = json.loads(FIX.read_text(encoding="utf-8"))
TOKEN_UP, TOKEN_DOWN = _CAPTURE["clobTokenIds"]
MESSAGES = _CAPTURE["messages"]


def _first(event_type: str, asset_id: str | None = None) -> dict:
    for msg in MESSAGES:
        if msg.get("event_type") != event_type:
            continue
        if asset_id is None or msg.get("asset_id") == asset_id:
            return msg
    raise AssertionError(f"fixture'da yok: {event_type}")


BOOK_UP = _first("book", TOKEN_UP)
PRICE_CHANGE = _first("price_change")
LAST_TRADE = _first("last_trade_price")


def _config(tmp_path, **kw) -> Config:
    return replace(Config(), data_dir=Path(tmp_path), **kw)


def _market(slug="btc-updown-5m-1789070700", up="tok_up", down="tok_down",
            start=None) -> Market:
    # Varsayilan olarak SU AN acik bir market: suresi dolmus marketler
    # izlemeden dusuruluyor (bkz. test_expired_markets_stop_being_tracked).
    start = start or collector.utc_now()
    return Market("m1", slug, "btc", 300, start,
                  start + timedelta(seconds=300), 30, up, down)


class _StubDiscover:
    """gamma.discover yerine gecen sahte; her cagrida siradaki sonucu verir."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    async def __call__(self, client, config):
        self.calls += 1
        if not self.results:
            return []
        value = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(value, Exception):
            raise value
        return list(value)


def _spy(obj, name: str, event: asyncio.Event):
    """Bir metodu sararak cagrildiginda Event set eder (sabit sleep yerine)."""
    original = getattr(obj, name)

    def wrapper(*args, **kwargs):
        try:
            return original(*args, **kwargs)
        finally:
            event.set()

    setattr(obj, name, wrapper)


async def _cancel(task) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


# --- kesif ---------------------------------------------------------------

async def test_discovery_writes_markets_and_tracks_tokens(monkeypatch, tmp_path):
    monkeypatch.setattr(collector.gamma, "discover",
                        _StubDiscover([_market(up="up1", down="down1")]))
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    markets = await c.run_discovery_once()

    assert [m.slug for m in markets] == ["btc-updown-5m-1789070700"]
    archive.flush()
    assert archive.query("SELECT count(*) FROM markets")[0][0] == 1
    assert c.tracked_tokens == {"up1", "down1"}
    assert "btc-updown-5m-1789070700" in c.markets
    archive.close()


async def test_zero_market_discovery_is_an_error_with_a_running_count(
        monkeypatch, tmp_path, caplog):
    """Gorev 6 outcomes dogrulamasi beklenmedik etiketlerde her marketi sessizce
    dusuruyor. Sifir market = "sistem hicbir market gormuyor"; tek sinyal budur.
    """
    monkeypatch.setattr(collector.gamma, "discover", _StubDiscover([]))
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    with caplog.at_level(logging.ERROR, logger="polybot.collector"):
        await c.run_discovery_once()
        await c.run_discovery_once()

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 2
    assert c.empty_discovery_cycles == 2
    # Ardisik sayac mesajda gorunmeli; operator kacinci turda oldugunu bilmeli.
    assert "2" in errors[-1].getMessage()
    archive.close()


async def test_zero_market_counter_resets_after_a_good_cycle(monkeypatch, tmp_path):
    stub = _StubDiscover([], [_market()])
    monkeypatch.setattr(collector.gamma, "discover", stub)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    await c.run_discovery_once()
    assert c.empty_discovery_cycles == 1
    await c.run_discovery_once()
    assert c.empty_discovery_cycles == 0
    archive.close()


async def test_expired_markets_stop_being_tracked(monkeypatch, tmp_path):
    """tracked_tokens surekli buyurse 5dk'lik marketler yuzunden token sayisi
    saatler icinde yuzlere cikar ve her biri icin baglanti acilir."""
    base = collector.utc_now()
    old = _market(slug="btc-updown-5m-1", up="old_up", down="old_down", start=base)
    later = base + timedelta(hours=1)
    fresh = _market(slug="btc-updown-5m-2", up="new_up", down="new_down",
                    start=later)
    monkeypatch.setattr(collector.gamma, "discover", _StubDiscover([old], [fresh]))
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    await c.run_discovery_once()
    assert c.tracked_tokens == {"old_up", "old_down"}
    # Saat bir saat ilerledi: eski marketin penceresi coktan kapandi.
    monkeypatch.setattr(collector, "utc_now", lambda: later)
    await c.run_discovery_once()
    assert c.tracked_tokens == {"new_up", "new_down"}
    archive.close()


async def test_discovery_loop_survives_a_failing_cycle(monkeypatch, tmp_path):
    """Kesif hatasi toplayiciyi dusurmez."""
    stub = _StubDiscover(RuntimeError("gamma patladi"), [_market()])
    monkeypatch.setattr(collector.gamma, "discover", stub)
    monkeypatch.setattr(collector, "DISCOVERY_INTERVAL_S", 0.001)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    wrote = asyncio.Event()
    _spy(archive, "write_market", wrote)

    task = asyncio.create_task(c._discovery_loop())
    await asyncio.wait_for(wrote.wait(), timeout=2)
    await _cancel(task)

    assert stub.calls >= 2
    archive.close()


# --- defter mesajlari: sicak yol arsive DOKUNMAZ -------------------------

async def test_book_message_updates_memory_but_never_writes_to_archive(tmp_path):
    """Canlida tek marketin iki token'i ~252 msg/sn uretiyor; her mesajda
    defter yazmak saniyede ~25.000 satir demek ve bizi 1013 ile attiran davranis.

    `flush()` cagrilmadan sorgu sormak bu testi degersiz kilardi: yazici
    tamponluyor, yazsak da sayac sifir gorunurdu."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({TOKEN_UP})     # abonelik yalnizca izlenen token'a acilir

    c.handle_book_message(BOOK_UP)

    archive.flush()
    assert archive.query("SELECT count(*) FROM books")[0][0] == 0
    # Mesaj gercekten islendi (bos gecmedi) ve ayni defterin ornekleyici
    # tarafindan yazildiginda satir uretecegi kanitlanir: yani yukaridaki
    # sifir "hicbir sey olmadi"dan degil, "yazilmadi"dan geliyor.
    assert c.book_store.book(TOKEN_UP) is not None
    c.sample_books_once()
    archive.flush()
    assert archive.query("SELECT count(*) FROM books")[0][0] > 0
    archive.close()


async def test_book_callback_never_raises(tmp_path):
    """Callback'ten kacan istisna bir yeniden baglanmaya ve o parcadaki tum
    mesajlarin kaybina mal olur."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    def boom(msg, tokens=None):
        raise RuntimeError("bozuk mesaj")

    c.book_store.handle = boom
    c.handle_book_message(BOOK_UP)          # istisna disari cikmamali
    c.handle_book_message("mesaj degil")
    archive.close()


async def test_price_change_without_snapshot_creates_no_book(tmp_path):
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    c.handle_book_message(PRICE_CHANGE)

    assert c.book_store.books == {}
    c.sample_books_once()
    archive.flush()
    assert archive.query("SELECT count(*) FROM books")[0][0] == 0
    archive.close()


# --- sabit kadansli ornekleme -------------------------------------------

async def test_sample_books_loop_writes_rows(tmp_path):
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path, book_sample_hz=200.0), archive)
    c._set_tracked_tokens({TOKEN_UP})
    c.handle_book_message(BOOK_UP)
    sampled = asyncio.Event()
    _spy(archive, "write_book", sampled)

    task = asyncio.create_task(c._sample_books_loop())
    await asyncio.wait_for(sampled.wait(), timeout=2)
    await _cancel(task)

    archive.flush()
    rows = archive.query("SELECT DISTINCT token_id FROM books")
    assert rows == [(TOKEN_UP,)]
    archive.close()


def test_empty_books_are_not_sampled(tmp_path):
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"bos_token"})
    c.book_store.books["bos_token"] = OrderBook("bos_token")

    c.sample_books_once()

    assert "bos_token" in c.book_store.books   # izleniyor: dusurulmedi, atlandi

    archive.flush()
    assert archive.query("SELECT count(*) FROM books")[0][0] == 0
    archive.close()


# --- trade'ler ------------------------------------------------------------

def test_last_trade_price_is_archived(tmp_path):
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    c.handle_book_message(LAST_TRADE)

    archive.flush()
    rows = archive.query(
        "SELECT token_id, price, size, side, fee_rate_bps FROM trades")
    assert rows == [(LAST_TRADE["asset_id"], 0.999, 10.0, "SELL", 0.0)]
    ts = archive.query("SELECT ts FROM trades")[0][0]
    assert ts.timestamp() == 1789070946.199
    archive.close()


def test_trade_from_an_unsubscribed_token_is_not_archived_twice(tmp_path):
    """Defter guncellemesi tekrara dayaniklidir (mutlak seviye), trade satiri
    degildir: iki parca da yazsaydi ayni islem arsive IKI KEZ girerdi."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    token = LAST_TRADE["asset_id"]

    c.handle_book_message(LAST_TRADE, frozenset({"baska_parcanin_tokeni"}))

    archive.flush()
    assert archive.query("SELECT count(*) FROM trades")[0][0] == 0
    assert c.foreign_trades == 1          # sessizce degil, sayilarak atlandi

    # Sahibi olan parca ayni islemi bir kez yazar: kayip yok.
    c.handle_book_message(LAST_TRADE, frozenset({token}))
    archive.flush()
    assert archive.query("SELECT count(*) FROM trades")[0][0] == 1
    archive.close()


def test_entries_of_another_shard_do_not_make_its_tokens_look_alive(tmp_path):
    """Bu, filtresiz halin SESSIZ arizasiydi: olu bir parcanin token'lari, es
    token'lari baska parcada aktigi icin canli gorunuyordu - `_silent_shards`
    alarmi hic atesleyemezdi."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({TOKEN_UP, TOKEN_DOWN})
    up_shard = frozenset({TOKEN_UP})

    c.handle_book_message(BOOK_UP, up_shard)
    c.handle_book_message(_first('book', TOKEN_DOWN), up_shard)  # capraz kopya
    c.handle_book_message(PRICE_CHANGE, up_shard)  # icinde DOWN girdisi de var

    assert TOKEN_UP in c._token_seen
    assert TOKEN_DOWN not in c._token_seen
    assert c.book_store.book(TOKEN_DOWN) is None
    archive.close()


def test_malformed_trade_is_skipped_not_archived(tmp_path):
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    c.handle_book_message({"event_type": "last_trade_price", "asset_id": "t",
                           "price": "abc", "size": "1", "timestamp": "1"})

    archive.flush()
    assert archive.query("SELECT count(*) FROM trades")[0][0] == 0
    archive.close()


# --- fiyat tick'leri ------------------------------------------------------

def test_handle_price_archives_tick(tmp_path):
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    tick = PriceTick(datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc),
                     "polymarket_rtds", "btcusdt", 77216.0)

    c.handle_price(tick)

    archive.flush()
    assert archive.query("SELECT symbol, price FROM prices") == [("btcusdt", 77216.0)]
    archive.close()


# --- C4: sink arizasi sayilir ve yukseltilir ------------------------------

def test_repeated_sink_failures_escalate_and_name_the_consequence(tmp_path, caplog):
    """Kalici sink arizasi = gelen her kaydin sessizce kaybi. Tick basina
    traceback basmak bunu siradan log gurultusu gibi gosterirdi."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    def boom(_tick):
        raise OSError("disk dolu")

    archive.write_price = boom
    tick = PriceTick(datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc),
                     "polymarket_rtds", "btcusdt", 1.0)

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        for _ in range(collector.SINK_FAILURE_ALERT_EVERY):
            c.handle_price(tick)

    assert c.sink_failures["price"] == collector.SINK_FAILURE_ALERT_EVERY
    # Her arizada log basilmaz; esikte yukseltilir.
    assert len(caplog.records) < collector.SINK_FAILURE_ALERT_EVERY
    escalated = [r for r in caplog.records
                 if r.levelno >= logging.ERROR
                 and str(collector.SINK_FAILURE_ALERT_EVERY) in r.getMessage()]
    assert escalated, "esikte yukseltilmis bir ERROR bekleniyordu"
    archive.close()


def test_sink_recovery_resets_the_failure_count(tmp_path):
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    real = archive.write_price

    def boom(_tick):
        raise OSError("disk dolu")

    archive.write_price = boom
    tick = PriceTick(datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc),
                     "polymarket_rtds", "btcusdt", 1.0)
    c.handle_price(tick)
    assert c.sink_failures["price"] == 1

    archive.write_price = real
    c.handle_price(tick)
    assert c.sink_failures.get("price", 0) == 0
    archive.close()


# --- C5: CLOB supervizoru -------------------------------------------------

async def test_clob_supervisor_restarts_stream_when_tokens_change(
        monkeypatch, tmp_path):
    """5dk'lik marketler surekli yenileniyor. Supervizor olmadan collector
    yalnizca acilistaki marketlere abone kalir ve arsiv bir sure sonra bosalir."""
    calls: list[list[str]] = []
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def fake_stream(config, token_ids, on_message, *args, **kwargs):
        calls.append(list(token_ids))
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.set()
            raise

    monkeypatch.setattr(collector.clob_ws, "stream", fake_stream)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"a"})

    task = asyncio.create_task(c._clob_supervisor())
    await asyncio.wait_for(started.wait(), timeout=2)
    started.clear()

    c._set_tracked_tokens({"a", "b"})
    await asyncio.wait_for(started.wait(), timeout=2)
    await asyncio.wait_for(stopped.wait(), timeout=2)
    await _cancel(task)

    assert [sorted(call) for call in calls] == [["a"], ["a", "b"]]
    # Canli kumenin kendisi gecilseydi ilk cagrinin icerigi sonradan degisirdi.
    assert calls[0] == ["a"]
    archive.close()


async def test_clob_supervisor_does_not_restart_when_tokens_are_unchanged(
        monkeypatch, tmp_path):
    calls: list[list[str]] = []
    started = asyncio.Event()

    async def fake_stream(config, token_ids, on_message, *args, **kwargs):
        calls.append(list(token_ids))
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(collector.clob_ws, "stream", fake_stream)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"a"})

    task = asyncio.create_task(c._clob_supervisor())
    await asyncio.wait_for(started.wait(), timeout=2)
    # Ayni kume: yeniden baslatma olmamali (her yeniden baslatma bir abonelik
    # kesintisi ve yeni baglanti demek).
    c._set_tracked_tokens({"a"})
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await _cancel(task)

    assert len(calls) == 1
    archive.close()


async def test_clob_supervisor_cancels_stream_on_shutdown(monkeypatch, tmp_path):
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def fake_stream(config, token_ids, on_message, *args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.set()
            raise

    monkeypatch.setattr(collector.clob_ws, "stream", fake_stream)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"a"})

    task = asyncio.create_task(c._clob_supervisor())
    await asyncio.wait_for(started.wait(), timeout=2)
    await _cancel(task)

    await asyncio.wait_for(stopped.wait(), timeout=2)
    archive.close()


# --- flush dongusu --------------------------------------------------------

async def test_flush_loop_flushes_periodically(monkeypatch, tmp_path):
    monkeypatch.setattr(collector, "FLUSH_INTERVAL_S", 0.001)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    flushed = asyncio.Event()
    c.handle_price(PriceTick(datetime(2026, 9, 10, tzinfo=timezone.utc),
                             "polymarket_rtds", "btcusdt", 1.0))
    _spy(archive, "flush", flushed)

    task = asyncio.create_task(c._flush_loop())
    await asyncio.wait_for(flushed.wait(), timeout=2)
    await _cancel(task)

    assert archive.query("SELECT count(*) FROM prices")[0][0] == 1
    archive.close()


# --- giris noktasi: C1 ve C2 ---------------------------------------------

class _FakeArchive:
    def __init__(self, *args, **kwargs):
        self.closed = False

    def close(self):
        self.closed = True


class _FakeDPI:
    def __init__(self, *args, **kwargs):
        self.ensured = False

    def ensure_running(self):
        self.ensured = True
        return True


async def test_run_collector_passes_guard_interval_explicitly(monkeypatch, tmp_path):
    """C1: guard'in tazelik toleransi interval_s'ten turuyor (2 * interval_s).
    Varsayilana guvenmek iliskiyi cagri yerinde gorunmez kilar."""
    seen = {}

    class _FakeGuard:
        def __init__(self, dpi, probe, interval_s=None, **kwargs):
            seen["interval_s"] = interval_s

        async def run(self):
            return None

    class _FakeCollector:
        def __init__(self, config, archive, guard=None, client=None):
            seen["guard"] = guard

        async def run(self):
            return None

    monkeypatch.setattr(collector, "ConnectionGuard", _FakeGuard)
    monkeypatch.setattr(collector, "Collector", _FakeCollector)

    await collector._run_collector(_config(tmp_path), _FakeArchive(),
                                   client=object(), dpi=_FakeDPI())

    assert seen["interval_s"] == collector.GUARD_INTERVAL_S
    assert seen["interval_s"] is not None


async def test_amain_closes_archive_and_explains_the_wait_on_ctrl_c(
        monkeypatch, tmp_path, caplog):
    """C2: guard kurtarmasi `asyncio.to_thread` ile calisir ve baslamis bir
    thread iptal edilemez; ekranda UAC promptu varken Ctrl+C kapanisi asabilir."""
    archives = []

    def make_archive(*args, **kwargs):
        archives.append(_FakeArchive())
        return archives[-1]

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    async def boom(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(collector, "load_config", lambda: _config(tmp_path))
    monkeypatch.setattr(collector, "GoodbyeDPI", _FakeDPI)
    monkeypatch.setattr(collector, "Archive", make_archive)
    monkeypatch.setattr(collector, "_make_client", lambda config: _FakeClient())
    monkeypatch.setattr(collector, "_run_collector", boom)

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        await collector._amain()

    assert archives and archives[0].closed, "arsiv her halukarda kapatilmali"
    text = " ".join(r.getMessage() for r in caplog.records).lower()
    assert "uac" in text


# --- run(): butun katmanlarin baglanmasi ---------------------------------

async def test_run_starts_discovery_price_and_book_layers(monkeypatch, tmp_path):
    """run() bir yazim hatasiyla bir katmani hic baslatmazsa surec saglikli
    gorunur ve o katmanin verisi arsivde hic olusmaz."""
    stub = _StubDiscover([_market(up="up1", down="down1")])
    monkeypatch.setattr(collector.gamma, "discover", stub)
    monkeypatch.setattr(collector, "DISCOVERY_INTERVAL_S", 3600)
    monkeypatch.setattr(collector, "FLUSH_INTERVAL_S", 3600)
    clob_started = asyncio.Event()
    rtds_started = asyncio.Event()
    seen = {}

    async def fake_clob(config, token_ids, on_message, *args, **kwargs):
        seen["clob_tokens"] = sorted(token_ids)
        seen["on_message"] = on_message
        clob_started.set()
        await asyncio.Event().wait()

    async def fake_rtds(config, symbols, on_tick, *args, **kwargs):
        seen["symbols"] = list(symbols)
        seen["on_tick"] = on_tick
        seen["on_restart"] = kwargs.get("on_restart")
        rtds_started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(collector.clob_ws, "stream", fake_clob)
    monkeypatch.setattr(collector.rtds, "stream", fake_rtds)
    archive = Archive(tmp_path)
    config = _config(tmp_path, book_sample_hz=200.0)
    c = Collector(config, archive)
    sampled = asyncio.Event()
    _spy(archive, "write_book", sampled)

    task = asyncio.create_task(c.run())
    await asyncio.wait_for(clob_started.wait(), timeout=2)
    await asyncio.wait_for(rtds_started.wait(), timeout=2)
    # Defter ornekleme dongusu de ayakta: sicak yol yazmadigina gore arsivde
    # defter satiri ancak bu donguden gelebilir. Mesaj kesfin izledigi
    # token'a ait olmali, aksi halde olu defter olarak dusurulur.
    c.handle_book_message({**BOOK_UP, "asset_id": "up1"})
    await asyncio.wait_for(sampled.wait(), timeout=2)
    await _cancel(task)

    assert stub.calls == 1                      # acilista bir kesif turu
    assert seen["clob_tokens"] == ["down1", "up1"]
    assert seen["on_message"] == c.handle_book_message
    assert seen["symbols"] == config.assets
    assert seen["on_tick"] == c.handle_price
    # Yeniden baglanma sayaci BAGLI OLMALI: baglanmazsa `rtds_restarts_*`
    # sonsuza kadar 0 kalir ve sayacin var olmasi hicbir sey soylemez.
    assert seen["on_restart"] == c.handle_rtds_restart
    archive.close()


# --- self-review sonrasi eklenenler --------------------------------------

def test_books_of_untracked_tokens_are_dropped_not_sampled_forever(tmp_path):
    """Suresi dolmus marketin defteri bellekte kalirsa 1 Hz ile sonsuza kadar
    arsivlenir: saatler sonra arsivin cogu donmus olu defter olur."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"baska_token"})

    c.handle_book_message(BOOK_UP)          # TOKEN_UP artik izlenmiyor
    c.sample_books_once()

    archive.flush()
    assert archive.query("SELECT count(*) FROM books")[0][0] == 0
    assert TOKEN_UP not in c.book_store.books


async def test_clob_supervisor_restarts_a_stream_that_died_on_its_own(
        monkeypatch, tmp_path):
    """stream() beklenmedik bicimde donerse (butun parcalar hata ile bitti)
    kimse fark etmezse CLOB verisi bir daha hic gelmez ve surec saglikli
    gorunur."""
    starts = []
    restarted = asyncio.Event()

    async def fake_stream(config, token_ids, on_message, *args, **kwargs):
        starts.append(list(token_ids))
        if len(starts) == 1:
            return                          # ilk deneme kendiliginden bitti
        restarted.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(collector.clob_ws, "stream", fake_stream)
    monkeypatch.setattr(collector, "SUPERVISOR_RECHECK_S", 0.01)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"a"})

    task = asyncio.create_task(c._clob_supervisor())
    await asyncio.wait_for(restarted.wait(), timeout=2)
    await _cancel(task)

    assert starts == [["a"], ["a"]]
    archive.close()


# --- duzeltme turu 1 ------------------------------------------------------

async def test_books_stop_being_archived_once_discovery_goes_to_zero(
        monkeypatch, tmp_path):
    """C3 senaryosunun ta kendisi: kesif kalici olarak sifir market donerse
    (outcomes etiketleri degisti) marketler suresi dolup dusuyor ama abonelik
    ayakta kaliyordu. Donmus defterler TAZE ts ile 1 Hz'de sonsuza kadar
    yazilirsa arsiv bayat veriyi canli veri diye kaydeder."""
    base = collector.utc_now()
    live = _market(slug="btc-updown-5m-1", up="up1", down="down1", start=base)
    stub = _StubDiscover([live], [])          # once bir market, sonra hep bos
    monkeypatch.setattr(collector.gamma, "discover", stub)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    await c.run_discovery_once()
    c.handle_book_message({**BOOK_UP, "asset_id": "up1"})
    assert c.sample_books_once() == 1                  # market canli

    # Saat ilerledi: market bitti ve kesif artik hicbir sey dondurmuyor.
    monkeypatch.setattr(collector, "utc_now", lambda: base + timedelta(hours=1))
    await c.run_discovery_once()

    assert c.tracked_tokens == set()
    assert c.sample_books_once() == 0
    assert "up1" not in c.book_store.books
    archive.flush()
    rows = archive.query("SELECT count(*) FROM books")[0][0]
    for _ in range(3):                                 # kadans donmeye devam etsin
        c.sample_books_once()
    archive.flush()
    assert archive.query("SELECT count(*) FROM books")[0][0] == rows
    archive.close()


async def test_expiry_is_applied_even_when_discovery_raises(monkeypatch, tmp_path):
    """Kesif istisna atarsa _refresh_tracked_tokens hic calismaz ve suresi
    dolmus marketler sonsuza kadar izlenir; bayat arsivin ikinci yolu budur."""
    base = collector.utc_now()
    live = _market(slug="btc-updown-5m-1", up="up1", down="down1", start=base)
    stub = _StubDiscover([live], RuntimeError("gamma patladi"))
    monkeypatch.setattr(collector.gamma, "discover", stub)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    await c.run_discovery_once()
    assert c.tracked_tokens == {"up1", "down1"}

    monkeypatch.setattr(collector, "utc_now", lambda: base + timedelta(hours=1))
    try:
        await c.run_discovery_once()
    except RuntimeError:
        pass

    assert c.tracked_tokens == set()
    archive.close()


# --- duzeltme turu 3: guard'in gercek tuketicisi -------------------------

class _FakeGuard:
    """is_healthy() cagrilarini sayar; testin sabit sleep'siz beklemesini saglar."""

    def __init__(self, healthy=True, checks_needed=3):
        self.healthy = healthy
        self.checks = 0
        self._needed = checks_needed
        self.checked = asyncio.Event()

    def is_healthy(self) -> bool:
        self.checks += 1
        if self.checks >= self._needed:
            self.checked.set()
        return self.healthy


async def test_discovery_is_skipped_while_the_connection_is_unhealthy(
        monkeypatch, tmp_path, caplog):
    """Olu bir baglantidan Gamma'yi dovmek anlamsiz; guard'in durumu da
    loglardan gorunmeli."""
    stub = _StubDiscover([_market()])
    monkeypatch.setattr(collector.gamma, "discover", stub)
    monkeypatch.setattr(collector, "DISCOVERY_INTERVAL_S", 0.001)
    archive = Archive(tmp_path)
    guard = _FakeGuard(healthy=False)
    c = Collector(_config(tmp_path), archive, guard)
    discovered = asyncio.Event()
    _spy(archive, "write_market", discovered)

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        task = asyncio.create_task(c._discovery_loop())
        await asyncio.wait_for(guard.checked.wait(), timeout=2)
        assert stub.calls == 0, "bozuk baglantida kesif denenmemeli"

        guard.healthy = True
        await asyncio.wait_for(discovered.wait(), timeout=2)
        await _cancel(task)

    assert stub.calls >= 1
    # Gecisler loglanir, her turda degil: tur basina log saniyede bir satir
    # olurdu ve gercek gecis kaybolurdu.
    unhealthy = [r for r in caplog.records if "kesif duraklatildi" in r.getMessage()]
    healthy = [r for r in caplog.records if "kesif suruyor" in r.getMessage()]
    assert len(unhealthy) == 1
    assert len(healthy) == 1


async def test_discovery_runs_without_a_guard(monkeypatch, tmp_path):
    """guard=None (testler ve arac scriptleri) kesfi durdurmamali."""
    stub = _StubDiscover([_market()])
    monkeypatch.setattr(collector.gamma, "discover", stub)
    monkeypatch.setattr(collector, "DISCOVERY_INTERVAL_S", 0.001)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive, guard=None)
    discovered = asyncio.Event()
    _spy(archive, "write_market", discovered)

    task = asyncio.create_task(c._discovery_loop())
    await asyncio.wait_for(discovered.wait(), timeout=2)
    await _cancel(task)
    archive.close()


# --- duzeltme turu 4: sink basina sayac ----------------------------------

async def test_one_failing_sink_escalates_even_while_others_succeed(
        monkeypatch, tmp_path, caplog):
    """write_market tamponsuz calisir: sayac genel-ardisik oldugunda araya
    giren basarili bir fiyat yazimi onu sifirliyor ve C4 ERROR'u hic
    atesledigi olmuyordu."""
    monkeypatch.setattr(collector.gamma, "discover", _StubDiscover([_market()]))
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    tick = PriceTick(collector.utc_now(), "polymarket_rtds", "btcusdt", 1.0)

    def boom(_m):
        raise OSError("disk dolu")

    archive.write_market = boom

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        for _ in range(collector.SINK_FAILURE_ALERT_EVERY):
            await c.run_discovery_once()
            c.handle_price(tick)          # basarili yazim baskasini sifirlamaz

    assert c.sink_failures["market"] == collector.SINK_FAILURE_ALERT_EVERY
    assert c.sink_failures.get("price", 0) == 0
    escalated = [r for r in caplog.records
                 if r.levelno >= logging.ERROR and "market" in r.getMessage()
                 and str(collector.SINK_FAILURE_ALERT_EVERY) in r.getMessage()]
    assert escalated, "basarisiz sink icin C4 ERROR'u atesleme"
    archive.close()


# --- duzeltme turu 2: takili kalan saglik yoklamasi ----------------------

async def test_a_stuck_unhealthy_guard_keeps_escalating(
        monkeypatch, tmp_path, caplog):
    """Guard'in yoklama gorevi olur ya da DPI ayaga kalkmazsa kesif suresiz
    duraklar: canli marketler suresi dolup duser, tracked_tokens bosalir ve
    (Bulgu 1 duzeltmesi geregi) arsive hicbir sey yazilmaz. Tek bir bayat
    uyari satiri bunu gorunmez kilar; sayac periyodik olarak tekrar bagirmali."""
    stub = _StubDiscover([_market()])
    monkeypatch.setattr(collector.gamma, "discover", stub)
    monkeypatch.setattr(collector, "DISCOVERY_INTERVAL_S", 0.001)
    monkeypatch.setattr(collector, "HEALTH_SKIP_ALERT_EVERY", 3)
    archive = Archive(tmp_path)
    guard = _FakeGuard(healthy=False, checks_needed=9)
    c = Collector(_config(tmp_path), archive, guard)

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        task = asyncio.create_task(c._discovery_loop())
        await asyncio.wait_for(guard.checked.wait(), timeout=2)
        await _cancel(task)

    assert stub.calls == 0
    assert c.skipped_discovery_cycles >= 6
    # Sonuc adiyla anilmali: "baglanti blipledi" degil, "arsive yazilmiyor".
    escalations = [r for r in caplog.records
                   if r.levelno >= logging.ERROR
                   and "ARSIVE HICBIR SEY YAZILMIYOR" in r.getMessage()]
    assert len(escalations) >= 2, "esik asildikca yeniden bagirmali"
    assert "3" in escalations[0].getMessage()     # kacinci tur oldugu yazili
    archive.close()


async def test_recovery_after_skipped_cycles_resets_and_reports(
        monkeypatch, tmp_path, caplog):
    stub = _StubDiscover([_market()])
    monkeypatch.setattr(collector.gamma, "discover", stub)
    monkeypatch.setattr(collector, "DISCOVERY_INTERVAL_S", 0.001)
    monkeypatch.setattr(collector, "HEALTH_SKIP_ALERT_EVERY", 3)
    archive = Archive(tmp_path)
    guard = _FakeGuard(healthy=False, checks_needed=4)
    c = Collector(_config(tmp_path), archive, guard)
    discovered = asyncio.Event()
    _spy(archive, "write_market", discovered)

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        task = asyncio.create_task(c._discovery_loop())
        await asyncio.wait_for(guard.checked.wait(), timeout=2)
        skipped = c.skipped_discovery_cycles
        guard.healthy = True
        await asyncio.wait_for(discovered.wait(), timeout=2)
        await _cancel(task)

    assert skipped >= 3
    assert c.skipped_discovery_cycles == 0
    recovery = [r for r in caplog.records if "kesif suruyor" in r.getMessage()]
    assert len(recovery) == 1
    assert str(skipped) in recovery[0].getMessage() or "atlanan" in recovery[0].getMessage()
    archive.close()


async def test_health_check_failure_does_not_kill_the_discovery_loop(
        monkeypatch, tmp_path):
    """Saglik yoklamasi dongunun `except` bloğunun disindaydi: bugun duz bir
    alan okumasi oldugu icin zararsiz, ama patlarsa dongu tumden olurdu."""
    stub = _StubDiscover([_market()])
    monkeypatch.setattr(collector.gamma, "discover", stub)
    monkeypatch.setattr(collector, "DISCOVERY_INTERVAL_S", 0.001)
    archive = Archive(tmp_path)

    class _BoomGuard:
        def __init__(self):
            self.calls = 0

        def is_healthy(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("guard patladi")
            return True

    c = Collector(_config(tmp_path), archive, _BoomGuard())
    discovered = asyncio.Event()
    _spy(archive, "write_market", discovered)

    task = asyncio.create_task(c._discovery_loop())
    await asyncio.wait_for(discovered.wait(), timeout=2)
    await _cancel(task)
    archive.close()


# --- duzeltme turu 3: canli dogrulamada bulunan uretim arizalari ---------

def _book_msg(token: str, ts_ms: int, price: str = "0.76") -> dict:
    """Canli bicimde tek seviyeli `book` snapshot'i."""
    return {"event_type": "book", "asset_id": token, "timestamp": str(ts_ms),
            "bids": [{"price": price, "size": "100"}], "asks": []}


def test_unchanged_book_is_not_archived_again(tmp_path):
    """Canlida 7 ardisik tur BIREBIR ayni defteri TAZE ts ile yazdi (~24.000
    bayat satir); yalnizca `seq` gercegi soyluyordu. Defter degismediyse
    yazilmaz."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    c.handle_book_message(_book_msg("tok", 1789079401066))

    assert c.sample_books_once() == 1
    assert c.sample_books_once() == 0        # degismedi -> yazilmaz
    assert c.sample_books_once() == 0

    archive.flush()
    assert archive.query("SELECT count(DISTINCT ts) FROM books")[0][0] == 1
    archive.close()


def test_book_is_archived_again_once_it_actually_changes(tmp_path):
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    c.handle_book_message(_book_msg("tok", 1789079401066))
    assert c.sample_books_once() == 1
    assert c.sample_books_once() == 0

    c.handle_book_message(_book_msg("tok", 1789079402000, price="0.77"))
    assert c.sample_books_once() == 1

    archive.flush()
    rows = archive.query("SELECT DISTINCT seq FROM books ORDER BY seq")
    assert rows == [(1789079401066,), (1789079402000,)]
    archive.close()


def test_dedup_state_is_dropped_with_the_book(tmp_path):
    """Token izlemeden cikip geri gelirse yeni defteri yazilabilmeli."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    c.handle_book_message(_book_msg("tok", 1789079401066))
    assert c.sample_books_once() == 1

    c._set_tracked_tokens(set())
    c.sample_books_once()                      # defter dusuruldu
    c._set_tracked_tokens({"tok"})
    c.handle_book_message(_book_msg("tok", 1789079401066))

    assert c.sample_books_once() == 1
    assert "tok" in c._sampled_state
    archive.close()


async def test_flush_does_not_run_on_the_event_loop(monkeypatch, tmp_path):
    """Canlida flush 15,5 saniye surdu ve olay dongusunde kostugu icin HER
    SEYI durdurdu: 127.0.0.1'e ConnectTimeout, sifir market donen kesif,
    "baglanti bozuldu" ve ~31 saniyede kopan CLOB keepalive'i. Hicbiri ag
    arizasi degildi."""
    monkeypatch.setattr(collector, "FLUSH_INTERVAL_S", 0.001)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    seen = {}
    done = asyncio.Event()

    def fake_flush():
        seen["thread"] = threading.get_ident()
        loop.call_soon_threadsafe(done.set)

    archive.flush = fake_flush
    task = asyncio.create_task(c._flush_loop())
    await asyncio.wait_for(done.wait(), timeout=2)
    await _cancel(task)

    assert seen["thread"] != loop_thread, "yazim olay dongusunde kosmamali"
    archive.close()


async def test_market_writes_do_not_run_on_the_event_loop(monkeypatch, tmp_path):
    """write_market yazma kilidini alir; flush ayri is parcaciginda surerken
    dongude cagrilirsa dongu o sure boyunca durur."""
    monkeypatch.setattr(collector.gamma, "discover", _StubDiscover([_market()]))
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    loop_thread = threading.get_ident()
    seen = {}

    real = archive.write_market

    def spy(m):
        seen["thread"] = threading.get_ident()
        return real(m)

    archive.write_market = spy
    await c.run_discovery_once()

    assert seen["thread"] != loop_thread
    archive.close()


def test_a_change_at_the_same_millisecond_is_still_archived(tmp_path):
    """`OrderBook._accept_delta` ayni milisaniyeli guncellemeyi UYGULAR ama
    `last_ts_ms`'i ilerletmez (canlida ~900 mesaj/sn akiyor, esitlikte atmak
    gercek veri kaybettirirdi). Dedup yalnizca `seq`'e bakarsa bu gercek
    degisiklik sessizce arsivlenmez - kaydi bozmanin oteki yonu."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    c.handle_book_message(_book_msg("tok", 1789079401066, price="0.76"))
    assert c.sample_books_once() == 1

    # Ayni ms, gercek bir seviye degisikligi.
    c.handle_book_message({
        "event_type": "price_change", "timestamp": "1789079401066",
        "price_changes": [{"asset_id": "tok", "price": "0.80",
                           "size": "500", "side": "BUY"}],
    })
    assert c.book_store.book("tok").bids[0.80] == 500.0     # gercekten uygulandi

    assert c.sample_books_once() == 1, "degisen defter arsivlenmeli"
    archive.flush()
    assert archive.query("SELECT count(DISTINCT ts) FROM books")[0][0] == 2
    archive.close()


def test_identical_content_is_not_rewritten_even_if_seq_advanced(tmp_path):
    """Kaynak yeni bir damgayla ayni defteri tekrar bildirebiliyor (canli
    kosumda 3.271 ardisik ciftin 260'i birebir ayni icerikteydi). Arsivin isi
    defterin DURUMUNU tutmak; degismeyen durumu yeniden yazmak satir sisirir."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    c.handle_book_message(_book_msg("tok", 1789079401066, price="0.76"))
    assert c.sample_books_once() == 1

    # Ayni icerik, ileri damga (snapshot yeniden gonderimi).
    c.handle_book_message(_book_msg("tok", 1789079402000, price="0.76"))
    assert c.sample_books_once() == 0

    archive.flush()
    assert archive.query("SELECT count(DISTINCT ts) FROM books")[0][0] == 1
    archive.close()


# --- son tur inceleme: tampon sinirinda dusen satirlar --------------------

def test_dropped_rows_invalidate_the_book_dedup_state(tmp_path, monkeypatch):
    """KRITIK: `_write` True donmesi "arsivlendi" DEGIL "tamponlandi" demek.

    Sink coktugunde tampon MAX_BUFFERED_ROWS'a dayanir ve `_trim` en eski
    satirlari KALICI olarak siler. `_sampled_state` hala o satirlarin
    arsivlendigini soyledigi icin bir sonraki ornekleme "defter degismedi"
    diye atlanir: defter A'dan B'ye gecer, B'nin satirlari dusurulur, defter
    on dakika B'de kalir ve arsivdeki son satir A olur - ustelik `schema.py`
    Faz 2 okuyucusuna o bosluk boyunca A'yi forward-fill etmesini soyler.
    Bayat veri, tam da bayat veriyi onlemek icin var olan mekanizma
    tarafindan canli veri diye kaydedilir.
    """
    # Tek seviyeli defter = tur basina 1 satir; sinir 1 olunca ikinci tur
    # birinciyi dusurur.
    monkeypatch.setattr(writer, "MAX_BUFFERED_ROWS", 1)
    archive = Archive(tmp_path, flush_every=0)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})

    c.handle_book_message(_book_msg("tok", 1789079401066, price="0.76"))   # A
    assert c.sample_books_once() == 1

    c.handle_book_message(_book_msg("tok", 1789079402000, price="0.77"))   # B
    assert c.sample_books_once() == 1
    assert archive.dropped_rows(), "test kurulumu: satir gercekten dusmeli"

    # Defter B'de duruyor ve degismiyor. Dusen satirlardan sonra "degismedi"
    # denemez: arsivde B'nin bir satiri olana kadar yeniden yazilmali.
    assert c.sample_books_once() == 1, \
        "dusurulen satir 'defter degismedi' diye okunamaz"

    archive.flush()
    assert archive.query(
        "SELECT count(*) FROM books WHERE price = 0.77")[0][0] > 0, \
        "defterin son hali arsive hic girmedi"
    archive.close()


def test_dedup_state_survives_when_nothing_is_dropped(tmp_path):
    """Sifirlama yalnizca gercek kayipta olmali; her turda sifirlamak
    degismeyen defteri yeniden yazan eski arizanin ta kendisi olurdu."""
    archive = Archive(tmp_path, flush_every=0)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    c.handle_book_message(_book_msg("tok", 1789079401066))

    assert c.sample_books_once() == 1
    assert c.sample_books_once() == 0
    assert c.sample_books_once() == 0
    assert not archive.dropped_rows()
    archive.close()


def test_any_book_drop_invalidates_the_dedup_state(
        tmp_path, monkeypatch, caplog):
    """Kayip loglanmakla kalmaz; sonucunu ustlenen taraf da bagirir."""
    monkeypatch.setattr(writer, "MAX_BUFFERED_ROWS", 2)
    archive = Archive(tmp_path, flush_every=0)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    c.handle_book_message(_book_msg("tok", 1789079401066))
    assert c.sample_books_once() == 1

    with caplog.at_level(logging.ERROR, logger="polybot.collector"):
        # Defter degismedi ama tampon baska satirlar yuzunden dusurdu.
        for i in range(4):
            archive.write_book(BookSnapshot(
                collector.utc_now(), "baska", [BookLevel(0.1, 1.0 + i)], [], 1))
        assert c.sample_books_once() == 1

    assert any("dusur" in r.getMessage() for r in caplog.records), \
        "kayip sonucu adiyla loglanmali"
    archive.close()


# --- son tur inceleme: olu parca gorunur olmali ---------------------------

def test_feed_status_separates_live_tokens_from_silent_ones(tmp_path):
    """`last_book_ts` butun token'larin MAX'i: 48 token'in 8'i sussa bile
    baslik yesil kalir ve Pulse sifirdan buyuk durur. Sessiz token'lar ayrica
    sayilmali, yoksa kismi toplama tam toplamadan ayirt edilemez."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok", "sessiz"})
    # Abonelik esik suresinden once acildi: sessizlik artik anlamli.
    c._clob_started_at = time.monotonic() - 10 * collector.TOKEN_SILENCE_S
    c.handle_book_message(_book_msg("tok", 1789079401066))

    st = c.feed_status()
    assert st["tokens_tracked"] == 2
    assert st["tokens_live"] == 1
    assert st["tokens_silent"] == 1
    assert st["silent_tokens"] == ["sessiz"]
    archive.close()


def test_feed_status_is_quiet_before_the_subscription_opens(tmp_path):
    """CLOB akisi henuz baslamadiysa hicbir token olmus sayilmaz."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    assert c.feed_status()["tokens_silent"] == 0
    archive.close()


def test_feed_status_reports_permanently_dropped_rows(tmp_path, monkeypatch):
    """`Archive.dropped_rows()` KALICI kaybi raporlayan tek yuzey ve insanin
    baktigi tek yer /api/health. Toplayici durumu oraya tasimali."""
    monkeypatch.setattr(writer, "MAX_BUFFERED_ROWS", 2)
    archive = Archive(tmp_path, flush_every=0)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    for i in range(4):
        c.handle_book_message(_book_msg("tok", 1789079401066 + i,
                                        price=f"0.{70 + i}"))
        c.sample_books_once()

    st = c.feed_status()
    assert st["dropped_total"] > 0
    assert st["dropped_rows"]["books"] == st["dropped_total"]
    archive.close()


async def test_supervisor_restarts_a_stream_whose_tokens_went_silent(
        monkeypatch, tmp_path, caplog):
    """`gather` yalnizca BUTUN parcalar donunce doner, yani alti parcanin
    biri olmusken ya da 30 saniyelik 1013 geri cekilmesinde parkedilmisken
    `task.done()` False kalir. Sessizlik supervizorun tek isareti."""
    starts = []
    restarted = asyncio.Event()

    async def fake_stream(config, token_ids, on_message, *args, **kwargs):
        starts.append(list(token_ids))
        if len(starts) > 1:
            restarted.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(collector.clob_ws, "stream", fake_stream)
    monkeypatch.setattr(collector, "SUPERVISOR_RECHECK_S", 0.01)
    monkeypatch.setattr(collector, "TOKEN_SILENCE_RESTART_S", 0.0)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"a"})

    with caplog.at_level(logging.ERROR, logger="polybot.collector"):
        task = asyncio.create_task(c._clob_supervisor())
        await asyncio.wait_for(restarted.wait(), timeout=2)
        await _cancel(task)

    assert starts == [["a"], ["a"]]
    assert any("sessiz" in r.getMessage() for r in caplog.records), \
        "sessiz token'lar loglanmali"
    archive.close()


async def test_supervisor_leaves_a_flowing_stream_alone(monkeypatch, tmp_path):
    """Akan bir akisi yeniden baslatmak 48 token'i bosuna kopartir."""
    starts = []

    async def fake_stream(config, token_ids, on_message, *args, **kwargs):
        starts.append(list(token_ids))
        await asyncio.Event().wait()

    monkeypatch.setattr(collector.clob_ws, "stream", fake_stream)
    monkeypatch.setattr(collector, "SUPERVISOR_RECHECK_S", 0.01)
    monkeypatch.setattr(collector, "TOKEN_SILENCE_RESTART_S", 0.05)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})

    task = asyncio.create_task(c._clob_supervisor())
    for _ in range(10):
        c.handle_book_message(_book_msg("tok", 1789079401066))
        await asyncio.sleep(0.01)
    await _cancel(task)

    assert starts == [["tok"]], "akan akis yeniden baslatilmamali"
    archive.close()


# --- son tur inceleme: yeniden baglanmada defter sifirlama ---------------

async def test_clob_stream_gets_a_reset_hook(monkeypatch, tmp_path):
    """Yeniden baglanmada defterler sifirlanmazsa, yeni snapshot'tan ONCE
    gelen delta'lar KOPUS ONCESI defterin uzerine uygulanir ve taze bir
    degisiklik gibi arsivlenir."""
    seen = {}

    async def fake_stream(config, token_ids, on_message, *args, **kwargs):
        seen["on_reset"] = kwargs.get("on_reset")
        await asyncio.Event().wait()

    monkeypatch.setattr(collector.clob_ws, "stream", fake_stream)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    c.handle_book_message(_book_msg("tok", 1789079401066))
    assert c.sample_books_once() == 1

    task = await c._restart_clob(None, frozenset({"tok"}))
    await asyncio.sleep(0)
    assert callable(seen.get("on_reset")), "stream'e sifirlama kancasi verilmeli"

    seen["on_reset"](["tok"])
    assert "tok" not in c.book_store.books, "kopus sonrasi defter sifirlanmali"
    assert "tok" not in c._sampled_state
    await _cancel(task)
    archive.close()


# --- son tur inceleme: kapanista oksuz gorevler --------------------------

async def test_run_stops_sibling_loops_when_one_layer_raises(
        monkeypatch, tmp_path):
    """`gather`in `return_exceptions`i yok: rtds.stream patlarsa dort kardes
    dongu kosmaya devam eder, `_amain`in `finally`si arsivi kapatir ve
    `_flush_loop` kapali baglantiya yazmaya calisip "arsive yazilamadi"
    traceback'i basar - kapanis kendini sink arizasi gibi loglar."""
    monkeypatch.setattr(collector.gamma, "discover", _StubDiscover([_market()]))
    monkeypatch.setattr(collector, "FLUSH_INTERVAL_S", 0.001)
    monkeypatch.setattr(collector, "DISCOVERY_INTERVAL_S", 0.001)

    async def hanging_clob(*args, **kwargs):
        await asyncio.Event().wait()

    async def dying_rtds(*args, **kwargs):
        await asyncio.sleep(0.02)
        raise RuntimeError("rtds oldu")

    monkeypatch.setattr(collector.clob_ws, "stream", hanging_clob)
    monkeypatch.setattr(collector.rtds, "stream", dying_rtds)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path, book_sample_hz=500.0), archive)
    flushes = []
    archive.flush = lambda: flushes.append(1)

    with pytest.raises(RuntimeError):
        await c.run()

    after = len(flushes)
    await asyncio.sleep(0.05)      # kardesler yasiyorsa onlarca tur atardi
    assert len(flushes) == after, "run() bittikten sonra kardes dongu kosuyor"
    archive.close()


def test_feed_status_counts_dead_shards_not_just_quiet_tokens(tmp_path):
    """Tek bir token'in susmasi ariza DEGIL: henuz islem gormeyen bir market
    (gelecek pencere) abonelikte bir snapshot gonderip susar, defteri
    gercekten degismez. Ariza olcutu, bir baglanti parcasinin TAMAMEN
    susmasidir."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"a", "b"})
    c._clob_tokens = ["a", "b"]                   # tek parca
    c._clob_started_at = time.monotonic() - 10 * collector.TOKEN_SILENCE_S
    c.handle_book_message(_book_msg("a", 1789079401066))

    st = c.feed_status()
    assert st["tokens_silent"] == 1               # b susuyor
    assert st["shards_tracked"] == 1
    assert st["shards_silent"] == 0, "kardesi akan parca olu degildir"

    # Parcanin tamami sussun.
    c._token_seen.clear()
    assert c.feed_status()["shards_silent"] == 1
    archive.close()


async def test_supervisor_does_not_restart_a_shard_with_one_quiet_token(
        monkeypatch, tmp_path):
    """2026-09-11 canli kosumunda olculdu: 48 token'in 8'i 90 saniye boyunca
    tek mesaj uretmedi ama ayni parcadaki kardesleri akiyordu (islem gormeyen
    marketler). Token bazli bir kural 90 saniyede bir, sonsuza kadar yeniden
    baglanma uretirdi - her yenileme ~10 saniyelik veriyi bosuna kopariyor."""
    starts = []

    async def fake_stream(config, token_ids, on_message, *args, **kwargs):
        starts.append(list(token_ids))
        await asyncio.Event().wait()

    monkeypatch.setattr(collector.clob_ws, "stream", fake_stream)
    monkeypatch.setattr(collector, "SUPERVISOR_RECHECK_S", 0.01)
    monkeypatch.setattr(collector, "TOKEN_SILENCE_RESTART_S", 0.02)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"akan", "sessiz"})     # ikisi de ayni parcada

    task = asyncio.create_task(c._clob_supervisor())
    for _ in range(10):
        c.handle_book_message(_book_msg("akan", 1789079401066))
        await asyncio.sleep(0.01)
    await _cancel(task)

    assert starts == [["akan", "sessiz"]], "parca yasiyorken yenilenmemeli"
    archive.close()


# --------------------------------- FIYAT beslemesinin sessizligi AYRI olculur

def test_feed_status_reports_price_feed_silence_separately_from_books(tmp_path):
    """Defterler akarken spot beslemesi susabilir - ve sustu.

    2026-09-12 arsivinde olculdu: RTDS soketi ACIK kaldi (sunucu ping'lere
    cevap veriyordu) ama veri yollamayi birakti; en uzun sessizlik 6.990
    saniye ve kosumun %30,4'u boyleydi. Defterler o sirada 0,8-2,7 saniye
    tazeydi, yani `last_book_ts`e bakan her yuzey YESIL kaldi. Kapsamanin
    en buyuk kalemi (316 marketin 94'u) bu sessizlikten dustu.

    Bu yuzden fiyat beslemesinin canliligi defterinkinden AYRI bir
    alandir: ikisi tek bir "besleme taze mi" sorusuna indirgendiginde
    cevap her zaman DEFTERIN cevabi olur - yani sakin olan.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._set_tracked_tokens({"tok"})
    c._clob_started_at = time.monotonic() - 10 * collector.TOKEN_SILENCE_S
    c.handle_book_message(_book_msg("tok", 1789079401066))
    # Spot beslemesi bir kez konustu, sonra sustu.
    c.handle_price(PriceTick(collector.utc_now(), "polymarket_rtds",
                             "btcusdt", 65536.0))
    c._price_seen["btcusdt"] = (
        time.monotonic() - 10 * collector.PRICE_SILENCE_S)

    st = c.feed_status()
    assert st["tokens_silent"] == 0          # defter tarafi SAGLIKLI
    assert st["price_symbols_silent"] == len(c.config.assets)
    assert "btcusdt" in st["silent_price_symbols"]
    assert st["price_silent_s"] >= 10 * collector.PRICE_SILENCE_S
    archive.close()


def test_price_feed_silence_is_unknown_before_the_first_tick(tmp_path):
    """Hic tick gelmemis bir besleme "10 saniyedir sessiz" DEMEZ.

    Toplayici yeni ayaga kalktiginda ilk tick'e kadar gecen sure bir
    ariza degildir; `None` "olculmedi" demektir ve sifir ("az once
    konustu") ile karistirilmamalidir.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    st = c.feed_status()
    assert st["price_silent_s"] is None
    assert st["price_symbols_silent"] == 0
    archive.close()


def test_a_single_silent_symbol_is_visible_while_others_flow(tmp_path):
    """Dort sembolden biri sussa toplam sayac TAZE kalir; sembol bazli
    olcu tam bunun icin var."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    now = time.monotonic()
    for symbol in ("btcusdt", "ethusdt", "solusdt", "xrpusdt"):
        c._price_seen[symbol] = now
    c._price_seen["xrpusdt"] = now - 10 * collector.PRICE_SILENCE_S

    st = c.feed_status()
    assert st["silent_price_symbols"] == ["xrpusdt"]
    assert st["price_symbols_silent"] == 1
    # En son KONUSAN sembolun yasi; toplam sayac hala taze.
    assert st["price_silent_s"] < collector.PRICE_SILENCE_S
    archive.close()


# ------------------- RTDS yeniden baglanmalari SAYILIR (sessizlik ayri)

def test_feed_status_counts_rtds_silence_restarts_apart_from_errors(tmp_path):
    """Watchdog'un hafiflettigi ariza panoda GORUNMELI.

    Senaryo: sunucu akisi her 61 saniyede bir kesiyor. Watchdog her
    seferinde yeniden baglaniyor, yani `price_silent_s` asla ~60
    saniyeyi asmiyor, `price_symbols_silent` 0 kaliyor ve butun yuzeyler
    "akiyor" diyor - arsiv tick'lerin buyuk kismini kaybederken. Bu
    sayac, o arizanin TEK insan-okunur belirtisi.

    Sessizlik ile baglanti hatasi AYRI sayilir: ilki "soket acik, yayin
    kesildi", ikincisi "ag/sunucu dustu" ve ikisi ayni sayiya
    indirgenirse pano hangisini gordugunu soyleyemez.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    assert c.feed_status()["rtds_restarts_silence"] == 0
    assert c.feed_status()["rtds_restarts_error"] == 0

    c.handle_rtds_restart(collector.rtds.RESTART_SILENCE)
    c.handle_rtds_restart(collector.rtds.RESTART_SILENCE)
    c.handle_rtds_restart(collector.rtds.RESTART_ERROR)

    st = c.feed_status()
    assert st["rtds_restarts_silence"] == 2
    assert st["rtds_restarts_error"] == 1
    # CLOB sayaci ayri kalmali: ucuncu bir besleme ikisine karismaz.
    assert st["clob_restarts"] == 0
    archive.close()


# ------------- "henuz tick yok" SONSUZA KADAR surmez: acilis payi biter

def test_a_feed_that_never_ticked_becomes_loud_after_the_startup_grace(tmp_path):
    """Hic tick getirmemis bir besleme, bir dakika sonra "henuz" degildir.

    Senaryo: RTDS URL'i yanlis yapilandirilmis ya da DNS ile engellenmis.
    Toplayici butun gun kosar, arsiv kilidini tutar, `_price_seen` bos
    kaldigi icin `price_symbols_silent` 0 doner, `/api/health` "0 sessiz"
    der - ve HER MARKET `no_ticks` ile duser. "Olculmedi" ile "saglikli"
    tek duruma cokmustu ve gorunen sakin olandi.

    Acilis payindan sonra bu durum ARIZADIR: butun beklenen semboller
    sessiz sayilir.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._started_at = time.monotonic() - 10 * collector.PRICE_STARTUP_GRACE_S

    st = c.feed_status()
    assert st["price_symbols_silent"] == len(symbols_for(c.config.assets))
    assert "btcusdt" in st["silent_price_symbols"]
    # `price_silent_s` HALA None: "olculmedi" ile "0 saniye once konustu"
    # ayni sayiya cokmemeli. Ayrimi tasiyan alan ayri.
    assert st["price_silent_s"] is None
    assert st["price_never_ticked"] is True
    assert st["price_startup_grace_s"] == collector.PRICE_STARTUP_GRACE_S
    archive.close()


def test_the_startup_grace_keeps_a_fresh_collector_quiet(tmp_path):
    """Yeni ayaga kalkmis bir toplayici, olmus bir feed gibi gorunmemeli."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    st = c.feed_status()
    assert st["price_symbols_silent"] == 0
    assert st["price_never_ticked"] is True
    archive.close()


def test_a_feed_that_has_ticked_is_not_called_never_ticked(tmp_path):
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c.handle_price(PriceTick(collector.utc_now(), "polymarket_rtds",
                             "btcusdt", 65536.0))
    st = c.feed_status()
    assert st["price_never_ticked"] is False
    archive.close()


# --------------- iki dildeki ayni esik: yorum degil TEST zorluyor

def test_the_dashboard_price_threshold_matches_the_collectors(tmp_path):
    """`feed.js`teki PRICE_STALE_S ile `PRICE_SILENCE_S` AYNI sayi olmali.

    Ikisi iki ayri dilde kopyalanmis durumda ve yanlarinda "bunlar
    eslesir" diyen bir yorum var - ama hicbir sey bunu ZORLAMIYORDU.
    Biri degistirildiginde pano ile toplayici ayni olayi farkli anlarda
    "sessiz" ilan eder; yani `/api/health` "4 sembol sessiz" derken serit
    "akiyor" diye cizer ve hangisinin dogru oldugunu soyleyen hicbir sey
    olmaz. Bu dosyanin kovaladigi kusurun tam sekli.
    """
    src = (Path(__file__).resolve().parents[1]
           / "web" / "src" / "lib" / "feed.js").read_text(encoding="utf-8")
    match = re.search(r"export const PRICE_STALE_S = ([0-9.]+);", src)
    assert match, "feed.js icinde PRICE_STALE_S bulunamadi"
    assert float(match.group(1)) == collector.PRICE_SILENCE_S


def test_a_token_whose_snapshot_never_arrived_still_counts_as_alive(tmp_path):
    """CANLILIK olcutu "mesaj geldi mi", "defter kuruldu mu" DEGIL.

    `_apply_price_change` snapshot'i gelmemis token icin `touched`a
    satir eklemiyordu, yani o token `_token_seen`de canlilik isareti
    almiyordu. `_clob_started_at` payi bunu bir sure ortuyor, ama pay
    bitince mesajlari AKAN bir token "sessiz" sayilir ve parcasi olu
    ilan edilir - olmayan bir ariza icin yeniden abonelik.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    token = _CAPTURE["clobTokenIds"][0]
    c.tracked_tokens = {token}
    c._clob_tokens = [token]
    c._clob_started_at = time.monotonic() - 600.0

    price_change = next(m for m in _CAPTURE["messages"]
                        if m.get("event_type") == "price_change")
    # Snapshot HIC gelmedi; yalnizca delta geldi.
    c.handle_book_message(price_change, {token})

    assert token not in c._silent_tokens(30.0)
    st = c.feed_status()
    archive.close()
    # ...ve "mesaj geliyor ama defter kurulmadi" hali GORUNUR kalir:
    # canlilik isareti tek basina arsivlendigini soylemez.
    assert st["books_open"] == 0
    assert st["tokens_tracked"] == 1
    # ...ve ALARM da atesler: canlilik isareti "arsivleniyor" demek
    # DEGIL. Bu olcu olmasaydi M6 duzeltmesi, yanlis sebeple bagiran
    # bir alarmi hicbir alarm olmayan bir sessizlikle degistirirdi.
    assert st["tokens_without_book"] == 1


def test_a_frozen_book_is_published_not_only_logged(tmp_path):
    """`OrderBook.stale_drops` hicbir yerden yayinlanmiyordu.

    Yalnizca 1. ve her 100. olayda loglaniyordu. Reddedilen bir delta
    defteri DONDURUR: dedup "degismedi" der, `sample_books_once` yeni
    satir yazmaz ve arsivde `schema.py`'nin listeledigi UC sebebe
    eklenen, LISTELENMEMIS BIR DORDUNCU bosluk sebebi olusur. Arsivi
    okuyan bunu veriden anlayamaz.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    assert c.feed_status()["book_stale_drops"] == 0

    c.book_store.handle(_CAPTURE["messages"][0])
    token = _CAPTURE["messages"][0]["asset_id"]
    ts_ms = int(_CAPTURE["messages"][0]["timestamp"])
    c.book_store.book(token).apply_price_change_entry(
        {"asset_id": token, "price": "0.5", "size": "1", "side": "BUY"},
        ts_ms - 1)

    assert c.feed_status()["book_stale_drops"] == 1
    # ...ve yeniden abonelik sayaci SIFIRLAMAZ: bellekten dusen defterin
    # sayaci mağazada birikir.
    c.reset_books([token])
    assert c.feed_status()["book_stale_drops"] == 1
    archive.close()


def test_an_assumed_twap_window_is_counted_and_published(tmp_path):
    """VARSAYILMIS pencere GORUNUR olmali - bugun tamamen gorunmez.

    SENARYO: Polymarket bazi event'lerde `cryptoMarketConfig` yayinlamayi
    birakir ya da alani yeniden adlandirir. Her market SESSIZCE W=60 ile
    fiyatlanir. Gercek pencere 120 sn ise `decided_at = range_end - 90`
    artik pencerenin ICINDEDIR, `settlement_moments` pencere-ONCESI
    dalini kullanir, `observed_mean_log` hic hesaplanmaz ve varyans
    YANLIS olur. Kapsama %100 kalir, hicbir sayac artmaz, hicbir log
    satiri dusmez - kapinin Brier'i sistematik olarak YANLIS FIYATLAR
    uzerinde olculur.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    start = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)

    def mkt(slug, lookback, reason):
        return Market(slug, slug, "btc", 900, start,
                      start + timedelta(seconds=900),
                      lookback if lookback is not None else 60,
                      f"{slug}_up", f"{slug}_down",
                      twap_lookback_s=lookback, twap_window_reason=reason)

    c.markets["a"] = mkt("a", 120, gamma.TWAP_MEASURED)
    c.markets["b"] = mkt("b", None, gamma.TWAP_NO_CONFIG)
    c.markets["c"] = mkt("c", None, gamma.TWAP_NO_FIELD)

    st = c.feed_status()
    archive.close()
    assert st["twap_window_measured"] == 1
    assert st["twap_window_assumed"] == 2
    # ...ve HANGI sebeple varsayildigi: toplam tek basina "konfig hic
    # gelmiyor" ile "alan yeniden adlandirilmis"i ayirt edemez.
    assert st["twap_window_assumed_by_reason"] == {
        gamma.TWAP_NO_CONFIG: 1, gamma.TWAP_NO_FIELD: 1}


# `feed_status`in YAYINLADIGI anahtar kumesi, SEMA SURUMUNE baglidir.
#
# Bu tablo, bu dalganin kendi duzeltmesinin actigi bir boslugu kapatir:
# `STATUS_SCHEMA` panonun "bu toplayici benim okudugum alanlari
# yayinliyor mu" sorusunun TEK cevabi, ama alan eklerken numarayi
# artirmayi hicbir sey ZORLAMIYORDU. Zorlamasaydi yeni bir alan
# eklenir, pano onu `undefined` okur, hucre "—" basar ve baslik
# "sema uyusuyor" diye SAKIN kalirdi - yani surum alani, tam da
# gorunurluk IZLENIMI yaratan seye donusurdu.
_STATUS_SCHEMA_KEYS = {
    7: (
        'book_stale_drops', 'books_open', 'clob_restarts',
        'clob_streaming', 'dropped_rows', 'dropped_total',
        'empty_discovery_cycles', 'last_rtds_connect_fail_age_s',
        'last_rtds_cut_age_s', 'price_never_ticked',
        'price_silence_threshold_s', 'price_silent_max_s',
        'price_silent_s', 'price_startup_grace_s',
        'price_symbols_silent', 'price_symbols_tracked',
        'resolve_conflicts_total', 'resolve_interval_s',
        'resolve_last_age_s', 'resolve_last_alarms',
        'resolve_last_conflicts', 'resolve_last_failed_batches',
        'resolve_last_failed_writes', 'resolve_last_ok_age_s',
        'resolve_last_requested', 'resolve_last_unchanged',
        'resolve_last_written', 'resolve_pending_markets',
        'resolve_runs_failed', 'resolve_runs_ok',
        'resolve_runs_partial', 'resolve_runs_skipped_guard',
        'rtds_connect_timeout_s', 'rtds_restarts_connect_error',
        'rtds_restarts_connect_timeout', 'rtds_restarts_error',
        'rtds_restarts_other', 'rtds_restarts_other_by_reason',
        'rtds_restarts_silence', 'rtds_silence_threshold_s',
        'shards_silent', 'shards_tracked', 'silence_threshold_s',
        'silent_price_symbols', 'silent_tokens', 'sink_failures',
        'skipped_discovery_cycles', 'status_schema', 'tokens_live',
        'tokens_silent', 'tokens_tracked', 'tokens_without_book',
        'twap_window_assumed', 'twap_window_assumed_by_reason',
        'twap_window_measured', 'uptime_s',
    ),
}


def test_changing_the_published_fields_forces_a_schema_bump(tmp_path):
    """Alan eklemek/silmek SEMA SURUMUNU artirmaya mecbur birakir.

    Aksi halde pano yeni alani `undefined` okur, hucre "—" basar ve
    `surum_uyusmazligi` durumu SUSAR: surum alani, gorunurluk saglamak
    yerine gorunurluk IZLENIMI yaratirdi.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    keys = tuple(sorted(c.feed_status()))
    archive.close()
    expected = _STATUS_SCHEMA_KEYS.get(collector.STATUS_SCHEMA)
    assert expected is not None, (
        f"STATUS_SCHEMA {collector.STATUS_SCHEMA} icin anahtar kumesi "
        f"kaydedilmemis; _STATUS_SCHEMA_KEYS'e ekleyin.")
    assert keys == expected, (
        "yayinlanan alanlar degisti: STATUS_SCHEMA'yi ARTIRIN, "
        "feed.js'teki EXPECTED_STATUS_SCHEMA'yi esitleyin ve yeni "
        "kumeyi _STATUS_SCHEMA_KEYS'e yazin.")
    # Eski surumlerin kumesi TASINMAZ: tek gecerli kume yasayan surumunki.
    assert set(_STATUS_SCHEMA_KEYS) == {collector.STATUS_SCHEMA}


def test_the_dashboard_status_schema_matches_the_collectors(tmp_path):
    """`feed.js`teki EXPECTED_STATUS_SCHEMA ile `STATUS_SCHEMA` esit olmali.

    Pano, KOSAN toplayicidan daha yeni olabilir - canlida oyleydi: surec
    bu commit'lerden once baslatilmisti ve panonun okudugu anahtarlarin
    yarisini hic yayinlamiyordu. Pano o alanlari `?? 0` ile okudugu icin
    "0 sessizlik · 0 hata" diye SAKIN GRI bir satir ciziyor, "spot akisi
    kesiliyor" dali hic atesleyemiyordu.

    Sema numarasi bu ayrimi tasiyan TEK alan; iki dilde kopyalandigi
    icin esitligini yorum degil bu test zorlar.
    """
    src = (Path(__file__).resolve().parents[1]
           / "web" / "src" / "lib" / "feed.js").read_text(encoding="utf-8")
    match = re.search(r"export const EXPECTED_STATUS_SCHEMA = (\d+);", src)
    assert match, "feed.js icinde EXPECTED_STATUS_SCHEMA bulunamadi"
    assert int(match.group(1)) == collector.STATUS_SCHEMA


def test_the_dashboard_knows_the_conflict_reason_code_by_its_real_name():
    """`resolve.ALARM_CONFLICT` iki dilde kopyalanmis bir sabit.

    Pano, catismayi sema alarmlari listesinden AYIRMAK icin bu kodu
    ADIYLA suzuyor. Python tarafinda kod degistirilip JS unutulursa
    catisma, `sonuc_alarmi` durumunun icinde SIRADAN bir sebep kodu
    gibi gorunur - kendi (daha ciddi) durumu hala atesler ama cumlesi
    iki kez, ikincisi yanlis yerde kurulur. Esitligi yorum degil bu
    test zorlar (bkz. `PRICE_STALE_S` icin ayni desen).
    """
    src = (Path(__file__).resolve().parents[1]
           / "web" / "src" / "lib" / "feed.js").read_text(encoding="utf-8")
    assert f'"{collector.resolve.ALARM_CONFLICT}"' in src, (
        f"feed.js catisma sebep kodunu "
        f"({collector.resolve.ALARM_CONFLICT!r}) adiyla taniyamiyor")


def test_the_status_schema_is_published_first_and_is_read_by_the_dashboard(tmp_path):
    """Sema surumu `feed_status`ta OLMALI ve panoda OKUNMALI.

    Bu alan olmadan pano, eksik bir alani "olculmus sifir"dan ayirt
    edebilir ama NEDENINI soyleyemez: "toplayici bu sayaci hic
    yayinlamiyor" ile "sayac gercekten sifir" ayri gercekler.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    st = c.feed_status()
    archive.close()
    assert st["status_schema"] == collector.STATUS_SCHEMA
    assert "status_schema" in _dashboard_sources()


def test_a_connection_that_never_opened_is_not_counted_as_a_cut(tmp_path):
    """HIC KURULAMAMIS baglanti KESINTI degildir - kesilmek icin once akmak
    gerekir.

    `_rtds_last_cut` panonun SIMDIKI ZAMAN cumlesini ("spot akisi
    kesiliyor") kuran alan. Acilis arizalari da oraya yazilsaydi, DPI ile
    engellenmis ve hic baglanamamis bir toplayici panoda "yayin
    kesiliyor" diye anlatilirdi: tam da `rtds.stream`de duzeltilen
    yanlis teshisin panodaki hali.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    c.handle_rtds_restart(collector.rtds.RESTART_CONNECT_TIMEOUT)
    c.handle_rtds_restart(collector.rtds.RESTART_CONNECT_ERROR)

    st = c.feed_status()
    archive.close()
    assert st["rtds_restarts_connect_timeout"] == 1
    assert st["rtds_restarts_connect_error"] == 1
    # Sessizlik sayaci ve KESINTI tazeligi HIC dokunulmadan kalir.
    assert st["rtds_restarts_silence"] == 0
    assert st["last_rtds_cut_age_s"] is None
    # ...ama olayin kendi tazeligi OLCULUR: kumulatif sayac tek basina
    # simdiki zaman cumlesi kuramaz.
    assert st["last_rtds_connect_fail_age_s"] is not None
    # Taninmayan kovaya da DUSMEZ: iki sebep de artik biliniyor.
    assert st["rtds_restarts_other"] == 0


def test_an_unknown_restart_reason_reaches_the_dashboard_too(tmp_path, caplog):
    """Taninmayan bir yeniden baglanma sebebi SAYILIR ve GORUNUR.

    Bu dalganin kendi kusuru: sayaci sebebe gore ayirmak, taninmayan bir
    sebebi `feed_status`'un disinda birakmisti. Yani `rtds.stream`e yeni
    bir yeniden baglanma sebebi eklenip burasi guncellenmezse akis
    kesilirken pano iki sifir gosterecekti - tam da duzeltilen kusurun
    sekli.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    with caplog.at_level(logging.ERROR):
        c.handle_rtds_restart("izgarada-olmayan-sebep")

    st = c.feed_status()
    assert st["rtds_restarts_other"] == 1
    assert st["rtds_restarts_silence"] == 0
    assert st["rtds_restarts_error"] == 0
    assert any("izgarada-olmayan-sebep" in r.getMessage()
               for r in caplog.records)
    archive.close()


def test_unrecognised_restart_reasons_are_published_one_by_one(tmp_path):
    """`rtds_restarts_other` birden fazla sebebi TEK sayida topluyordu.

    Kirilim `self.rtds_restarts` sozlugunde DURUYOR ama yayinlanmiyordu:
    "3 bilinmeyen" yazan bir pano, tek bir sebebin uc kez mi yoksa uc
    ayri arizanin birer kez mi oldugunu SOYLEYEMEZ. Bir onceki dalga ayni
    sekli bir seviye yukarida kapatip bir seviye asagida yeniden yaratti.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c.handle_rtds_restart("sunucu-kapatti")
    c.handle_rtds_restart("sunucu-kapatti")
    c.handle_rtds_restart("proxy-reset")
    c.handle_rtds_restart(collector.rtds.RESTART_SILENCE)

    st = c.feed_status()
    assert st["rtds_restarts_other_by_reason"] == {
        "proxy-reset": 1, "sunucu-kapatti": 2}
    # Bilinen ikisi kendi alanlarinda kalir: adlarini panoya gecirmek,
    # iki dilde kopyalanmis yeni bir sabit demek olurdu.
    assert st["rtds_restarts_silence"] == 1
    # Toplam da DURUYOR: kirilim eklendi diye ozet sayi kaybolmamali.
    assert st["rtds_restarts_other"] == 3
    archive.close()


def test_every_unrecognised_restart_is_logged_not_just_the_first(tmp_path, caplog):
    """Sebep basina OMUR BOYU BIR KEZ loglamak, 40 kesintiyi 1 satira indirir.

    Onceki hali `if reason not in self.rtds_restarts` dalinin icindeydi:
    ikinci kesintiden itibaren sebep artik sozlukte oldugu icin log
    susuyordu. Log satiri sayisi ile ariza sayisi arasindaki bag kopuyordu.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    with caplog.at_level(logging.ERROR):
        c.handle_rtds_restart("proxy-reset")
        c.handle_rtds_restart("proxy-reset")
        c.handle_rtds_restart("proxy-reset")

    hits = [r for r in caplog.records if "proxy-reset" in r.getMessage()]
    assert len(hits) == 3
    # Kacinci oldugu da yazilmali: "yine oldu" ile "3. kez oldu" ayri.
    assert "3" in hits[-1].getMessage()
    archive.close()


def test_the_most_silent_symbol_has_its_own_number(tmp_path):
    """"1/4 sembol · 0 sn sessiz" yazilabiliyordu.

    `price_silent_s` EN TAZE sembolun yasidir; serit ise onu sessizlik
    SURESI diye okutuyordu. Uc sembol akarken dorduncusu bir saattir olu
    olsa bile sayi 0 kalir - yani sayi, etiketinin sordugu sorudan BASKA
    bir soruyu cevapliyordu.

    Ikisi AYRI SORU ve ikisi de yayinlanir: "en son ne zaman tick geldi"
    ile "en sessiz sembol kac saniyedir susuyor".
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    now = time.monotonic()
    for symbol in ("btcusdt", "ethusdt", "solusdt", "xrpusdt"):
        c._price_seen[symbol] = now
    c._price_seen["xrpusdt"] = now - 3600.0

    st = c.feed_status()
    assert st["price_silent_s"] < collector.PRICE_SILENCE_S
    assert st["price_silent_max_s"] >= 3600.0
    archive.close()


def test_a_symbol_that_never_ticked_counts_from_process_start(tmp_path):
    """Hic konusmamis bir sembolun sessizligi OLCULEBILIR: sureci ayaga
    kalktigindan beri. `_price_seen`te olmadigi icin sifir gostermek,
    olu bir sembolu akiyor gibi okuturdu."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    c._started_at = time.monotonic() - 900.0
    c._price_seen["btcusdt"] = time.monotonic()

    st = c.feed_status()
    assert st["price_silent_s"] < 1.0
    assert st["price_silent_max_s"] >= 900.0
    archive.close()


def test_an_unmeasured_feed_has_no_silence_number_at_all(tmp_path):
    """Hic tick gelmemisken iki sayi da `None`: "olculmedi" ile "0 saniye"
    tek sayiya cokmemeli."""
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    st = c.feed_status()
    assert st["price_silent_s"] is None
    assert st["price_silent_max_s"] is None
    archive.close()


# ------------- `feed_status`a eklenen alan OKUNUR ya da SILINIR

# Panoda KASITLI OLARAK okunmayan alanlar ve SEBEPLERI. Bir alani buraya
# yazmak bir karardir: "bu sayi bir insanin gordugu hicbir yuzeyde
# gorunmuyor" cumlesini imzalamak demektir.
_UNREAD_BY_DESIGN = {
    "silent_tokens":
        "ORNEK liste (en fazla SILENT_TOKEN_SAMPLE tane). Panoda sayisi "
        "(`tokens_silent`) gorunuyor; adlar /api/health'i elle okuyan "
        "insan icin - hangi marketin sustugunu ancak token id'si soyler.",
    "silent_price_symbols":
        "ORNEK liste. Sayisi (`price_symbols_silent`) ve en sessizinin "
        "yasi (`price_silent_max_s`) panoda; adlar elle teshis icin.",
    "price_silence_threshold_s":
        "Panonun kendi sabiti var (feed.js PRICE_STALE_S) ve ESITLIGI "
        "`test_the_dashboard_price_threshold_matches_the_collectors` "
        "zorluyor. Ikinci bir kaynak okumak, iki esik degeri olmasi "
        "riskini geri getirirdi.",
    "empty_discovery_cycles":
        "Kesif hicbir market dondurmediginde panonun GORDUGU sey bos "
        "market listesidir - sayinin kendisi degil, sonucu goruntuye "
        "cikiyor. Ayrica her turda log.error atiliyor.",
    "skipped_discovery_cycles":
        "Ayni gerekce: baglanti bozukken kesif atlanir, market listesi "
        "yenilenmez ve baslik zaten 'veri durdu' / 'baglanti yok' der.",
}


def test_a_field_name_that_only_appears_in_a_comment_is_not_a_read():
    """Tarama YORUMLARI ayiklar, DIZELERI birakir.

    Ayiklamasaydi bir alani SILMEK testi yesil birakirdi: adi bir
    yorumda geciyorsa "okunuyor" sayilirdi."""
    src = (
        '// status_schema burada yalnizca YORUMDA geciyor\n'
        '/* price_silent_s blok yorumda */\n'
        'const v = measured(collector, "uptime_s");\n'
        'const u = "http://example.com/x";\n'
        'const w = API.replace(/^http["\']/, "ws");\n'
        'const q = total / count;\n'
    )
    stripped = _strip_js_comments(src)
    assert "status_schema" not in stripped
    assert "price_silent_s" not in stripped
    # Gercek okuma bir DIZE anahtari: kalmak ZORUNDA.
    assert '"uptime_s"' in stripped
    # Dize icindeki `//` bir yorum DEGIL.
    assert "http://example.com/x" in stripped
    # Regex literali dize durumunu bozmadi, bolme de yanlis okunmadi.
    assert "total / count" in stripped


def test_a_comment_after_a_JSX_CLOSING_TAG_is_still_stripped():
    """OLCULEN KUSUR: `</` tarayiciyi REGEX KIPINE sokuyordu.

    `_JS_REGEX_PRECEDING` icinde `<` vardi, yani `</div>`teki `/` bir
    regex literali baslangici sayiliyor ve kip bir sonraki `/` ya da
    satir sonuna kadar suruyordu - o araliktaki yorumlar AYIKLANMIYORDU.
    Olculen:

        '  </div>{/* uptime_s burada YORUMDA */}'    -> DEGISMEDEN GECTI
        '  return <div>{x}</div>; // uptime_s yorum' -> DEGISMEDEN GECTI

    Tarama 11 `.jsx` dosyasi okuyor, yani bu delik tam da M4'un kapattigi
    kusuru geri aciyordu: bir alanin gercek okumasini silip kapanis
    etiketinden sonra aciklayici bir yorum birakan
    (`</Row>  {/* uptime_s artik burada okunmuyor */}`) bir degisiklik
    `test_every_published_feed_status_field_is_read_by_a_surface`i YESIL
    birakirdi.
    """
    # JSX kapanis etiketi + blok yorum: yorum AYIKLANMALI.
    assert "uptime_s" not in _strip_js_comments(
        '  </div>{/* uptime_s burada YORUMDA */}')
    # JSX kapanis etiketi + satir yorumu: ayni.
    assert "uptime_s" not in _strip_js_comments(
        '  return <div>{x}</div>; // uptime_s yorum')
    # VE KARSI YON: `<` gercekten KUCUKTUR olarak kullanildiginda
    # sonraki `/` bir BOLMEDIR ve satirin yorumu yine ayiklanir.
    small = _strip_js_comments('const a = x < y / 2; // uptime_s')
    assert "uptime_s" not in small
    assert "x < y / 2" in small
    # Etiketin KENDISI kaybolmaz: fazla ayiklamak, okunan bir alani
    # "okunmuyor" diye suclamak olurdu.
    assert "</div>" in _strip_js_comments('  </div>{/* x */}')


def test_a_regex_literal_after_an_ARROW_is_still_a_regex():
    """`=>` sonrasi bir regex literali, icindeki tirnakla dize durumunu
    BOZMAMALI.

    `>` tek basina artik regex kipi acmiyor (JSX kapanis etiketleri
    yuzunden); ama `=>` ACIYOR - yoksa `() => /'/` icindeki tek tirnak,
    dosyanin geri kalanini DIZE sanip butun yorumlari sessizce
    gecirirdi."""
    src = "const f = () => /a['\"]b/;\n// uptime_s yorum\n"
    stripped = _strip_js_comments(src)
    assert "uptime_s" not in stripped
    # Regex ICINDEKI tirnak dize acmadi: sonraki satirin yorumu ayiklandi
    # VE kodun kendisi yerinde kaldi.
    assert "const f = () =>" in stripped


def test_the_dashboard_scan_really_strips_something():
    """Ayiklayici gercek kaynakta CALISIYOR: hicbir sey ayiklamayan bir
    ayiklayici, testin iddiasini sessizce eski haline dondururdu."""
    raw = _dashboard_sources(strip_comments=False)
    assert len(_dashboard_sources()) < len(raw)


def test_no_comment_text_SURVIVES_the_scan_of_the_real_sources():
    """GERCEK kaynakta hicbir yorum metni ayiklanmadan KALMAMALI.

    KENDI DIFFIMDE BULUNAN SESSIZLIK. `<` ve `>` regex listesinden
    cikarilinca JSX deligi kapandi, ama yeni bir risk acildi: `<`/`>`
    ONUNDE duran GERCEK bir regex literali artik BOLME sayilir, ve
    icindeki bir tirnak tarayicinin dize durumunu bozarsa ayiklama
    KACIRIR. Kacirma SESSIZ yondur - `test_the_dashboard_scan_really_
    strips_something` "bir sey ayiklandi" der ve gecer, alan-kapsama
    testi de fazla metin gorunce SUSAR.

    Bugun kaynakta oyle bir literal YOK (tarandi: tek regex literali
    `api.js`teki `.replace(/^http/, "ws")` ve onunde `(` var), ama
    "bugun yok" bir onlem degil. Bu test o kacirmayi GURULTULU yapiyor:
    `DEGIL` sozcugu bu kod tabaninda YALNIZCA yorumlarda geciyor
    (olculdu: ham kaynakta 18, ayiklanmis kaynakta 0), yani bir tanesi
    bile hayatta kalirsa tarayici kacirmis demektir.

    Isaret sozcugu KAYBOLURSA da bu test duser (alt sinir) - o da
    gurultuludur ve isaretin guncellenmesini ister; sessizce hicbir sey
    olcmeyen bir teste donmez.
    """
    raw = _dashboard_sources(strip_comments=False)
    stripped = _dashboard_sources()
    marker = "DEGIL"
    assert raw.count(marker) >= 10, (
        f"isaret sozcugu {marker!r} kaynakta neredeyse kalmamis "
        f"({raw.count(marker)}); bu testin olcecegi bir sey kalmadi - "
        f"yorumlarda GECEN ve kodda GECMEYEN baska bir isaret secin.")
    assert stripped.count(marker) == 0, (
        f"{stripped.count(marker)} yorum metni ayiklanmadan GECTI: "
        f"tarayici bir dize ya da regex literalinde kilitlenmis olmali.")


def test_every_published_feed_status_field_is_read_by_a_surface(tmp_path):
    """`feed_status`a eklenen her alan ya OKUNACAK ya SILINECEK.

    Olculen kusur: ayrimi TASISIN diye eklenen uc alan
    (`price_never_ticked`, `price_startup_grace_s`, `uptime_s`) panoda
    hic okunmuyordu; pano ayrimi hala `price_silent_s == null`'dan
    turetiyordu - yani `feed_status`'un KENDI yorumunun "null'in kendisi
    tasiyamaz" dedigi sinyalden. Alan eklemek, bir seyin gorunur oldugu
    IZLENIMINI yaratip hicbir sey gostermemenin en ucuz yoluydu.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    keys = set(c.feed_status())
    archive.close()

    # YORUMSUZ kaynak: bir alanin adi yalnizca yorumda geciyorsa o alan
    # OKUNMUYOR demektir (bkz. `_strip_js_comments`).
    src = _dashboard_sources()
    unread = {k for k in keys if k not in src} - set(_UNREAD_BY_DESIGN)
    assert not unread, (
        f"panoda okunmayan alan(lar): {sorted(unread)}. Ya bir yuzeyde "
        f"okuyun ya silin; kasitliysa _UNREAD_BY_DESIGN'a GEREKCESIYLE "
        f"yazin.")
    # Izin listesi de CURUMEZ: silinmis bir alan icin gerekce tasimak,
    # okunmayan alan tasimak kadar yaniltici.
    stale = set(_UNREAD_BY_DESIGN) - keys
    assert not stale, f"artik yayinlanmayan alanlar icin gerekce var: {sorted(stale)}"
    # Ve gerekce BOS OLAMAZ.
    assert all(len(reason) > 40 for reason in _UNREAD_BY_DESIGN.values())


def test_the_cut_counter_carries_its_own_freshness(tmp_path):
    """Kumulatif bir sayac SIMDIKI ZAMAN cumlesi kuramaz.

    "Son bir saatte 40 kez kesildi" ile "9 saat once bir kez kesildi"
    ayni sayaci uretiyor; baslik ikisine de "spot akisi kesiliyor" -
    SIMDIKI ZAMAN - diyordu. Cumlenin kurulabilmesi icin sayacin yaninda
    SIMDIKI ZAMANA ait bir olcu durmali.

    Olcu KESINTILERIN yasi: baglanti hatasi ("ag dustu") olagan bir ag
    olayidir ve akisin kesildigini soylemez.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)
    assert c.feed_status()["last_rtds_cut_age_s"] is None

    c.handle_rtds_restart(collector.rtds.RESTART_ERROR)
    assert c.feed_status()["last_rtds_cut_age_s"] is None

    c.handle_rtds_restart(collector.rtds.RESTART_SILENCE)
    assert c.feed_status()["last_rtds_cut_age_s"] < 1.0

    # Taninmayan bir sebep de kesintidir: sessizce "eski" sayilamaz.
    c._rtds_last_cut = time.monotonic() - 9 * 3600
    assert c.feed_status()["last_rtds_cut_age_s"] >= 9 * 3600
    c.handle_rtds_restart("proxy-reset")
    assert c.feed_status()["last_rtds_cut_age_s"] < 1.0
    archive.close()


# ------------- periyodik sonuc toplama
#
# `polybot.resolve` ELLE kosturuluyordu ve kapsamanin en buyuk kalemini
# kapatiyordu: bir kosumdan ONCE arsivde 1548 markete karsilik 76 sonuc
# vardi ve kanit kapisinin kapsamasi 296 markette `no_resolution`
# yuzunden dusuyordu. Kimse hatirlamazsa kapsama SESSIZCE cokuyor.

def _resolve_result(**kw):
    """`CollectResult` - varsayilani TEMIZ ve BOSTA bir tur."""
    fields = dict(requested=0, written=0, unchanged=0, conflicts=0,
                  failed_batches=0, failed_writes=0, unparseable=0,
                  not_resolved_yet=0, missing=0, unprocessed=0)
    fields.update(kw)
    return collector.resolve.CollectResult(**fields)


def test_the_resolve_period_is_derived_not_invented():
    """Periyot SIHIRLI SABIT degil: marketlerin ufkundan turer.

    En uzun ufuk (900 sn) kadar beklemek, bir periyotta en fazla BIR
    market penceresi dolusu marketin sorulmadan birikmesi demektir. Ust
    sinir `resolve.DEFAULT_BACKFILL_DELAY_S`: `resolve` zaten market
    bitiminden o kadar sonra soruyor, yani daha uzun bir periyot
    tazeligi ufkun degil periyodun belirlemesi olurdu.
    """
    base = Config()
    assert collector.resolve_interval_for(base) == max(base.horizons)
    assert collector.resolve_interval_for(
        replace(base, horizons=[86400])) == collector.resolve.DEFAULT_BACKFILL_DELAY_S
    # Ufuk listesi bosalirsa periyot KAYBOLMAZ: sonuc toplama, kesif
    # bozuldu diye durmamali.
    assert collector.resolve_interval_for(
        replace(base, horizons=[])) == collector.resolve.DEFAULT_BACKFILL_DELAY_S
    # ...ve CLI'dan ezilebilir.
    assert collector.resolve_interval_for(
        replace(base, resolve_interval_s=120.0)) == 120.0


def test_the_resolve_period_is_settable_from_the_cli():
    args = collector._parse_args(["--resolve-interval", "120"])
    assert collector.resolve_interval_for(
        collector._apply_args(Config(), args)) == 120.0


def test_a_nonpositive_resolve_period_is_refused_not_silently_ignored():
    """0 "kapali" DEMEZ; kapali olmak da sessizce olmaz.

    Sessizce kabul edilseydi periyot 0 ile dongu ya sonsuz hizda kosar ya
    da (negatifte) hic kosmazdi - ve hic kosmamak tam da bu isin ortadan
    kaldirmak icin var oldugu durum.
    """
    for bad in ("0", "-5"):
        with pytest.raises(SystemExit):
            collector._parse_args(["--resolve-interval", bad])


async def test_the_periodic_round_uses_the_collectors_own_archive(
        monkeypatch, tmp_path):
    """Arsiv YENIDEN ACILMAZ ve arsiv cagrilari dongude KOSMAZ.

    DuckDB yazma kolu surec disi ve tekelci: ikinci bir `Archive` zaten
    acilamazdi. Yazimin BLOKLAMASI ise acilabilir olsa bile ariza
    olurdu - bu yuzden `call` olarak `asyncio.to_thread` gecilir.
    """
    seen = {}

    async def fake_backfill(archive_, config_, *a, **kw):
        seen["archive"] = archive_
        seen["call"] = kw.get("call")
        seen["client"] = kw.get("client")
        return _resolve_result(requested=3, written=3)

    monkeypatch.setattr(collector.resolve, "backfill", fake_backfill)
    archive = Archive(tmp_path)
    client = object()
    c = Collector(_config(tmp_path), archive, client=client)

    result = await c.run_resolve_once()

    archive.close()
    assert result.written == 3
    assert seen["archive"] is archive
    assert seen["call"] is asyncio.to_thread
    # Toplayicinin KENDI istemcisi: tarayici UA'si ve DPI ayarlari onda.
    assert seen["client"] is client


async def test_resolve_is_skipped_while_the_connection_is_unhealthy(
        monkeypatch, tmp_path, caplog):
    """Olu link uzerinden Gamma dovulmez - ama ATLAMA SAYILIR ve BAGIRIR.

    Sayilmasaydi "kostu, yeni sonuc yok" ile "hic kosmadi" tek duruma
    coker ve insanin gordugu sakin olani olurdu."""
    calls = []

    async def fake_backfill(*a, **kw):
        calls.append(1)
        return _resolve_result(requested=2, written=2)

    monkeypatch.setattr(collector.resolve, "backfill", fake_backfill)
    monkeypatch.setattr(collector, "RESOLVE_SKIP_ALERT_EVERY", 2)
    archive = Archive(tmp_path)
    guard = _FakeGuard(healthy=False, checks_needed=5)
    c = Collector(_config(tmp_path), archive, guard, client=object())
    c.resolve_interval_s = 0.001

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        task = asyncio.create_task(c._resolve_loop())
        await asyncio.wait_for(guard.checked.wait(), timeout=2)
        assert calls == [], "bozuk baglantida sonuc istegi yapilmamali"
        st = c.feed_status()
        assert st["resolve_runs_skipped_guard"] >= 1
        assert st["resolve_runs_ok"] == 0
        # HIC KOSMADI: yasi 0 degil, OLCULMEDI.
        assert st["resolve_last_ok_age_s"] is None
        assert st["resolve_last_requested"] is None
        guard.healthy = True
        for _ in range(400):
            if calls:
                break
            await asyncio.sleep(0.005)
        await _cancel(task)

    archive.close()
    assert calls, "baglanti duzelince tur kosmali"
    escalations = [r for r in caplog.records if r.levelno >= logging.ERROR
                   and "SONUC TOPLANMIYOR" in r.getMessage()]
    assert escalations, "atlamalar birikince sonucu adiyla anan bir ERROR"


async def test_a_failing_resolve_round_is_counted_and_the_task_survives(
        monkeypatch, tmp_path, caplog):
    """Ag hatasi gorevi OLDURMEMELI - olen bir gorev sessizce kapsama kaybi."""
    attempts = []

    async def flaky(*a, **kw):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("baglanti koptu")
        return _resolve_result(requested=4, written=4)

    monkeypatch.setattr(collector.resolve, "backfill", flaky)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive, client=object())
    c.resolve_interval_s = 0.001

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        task = asyncio.create_task(c._resolve_loop())
        for _ in range(600):
            if c.resolve_runs_ok:
                break
            await asyncio.sleep(0.005)
        await _cancel(task)

    st = c.feed_status()
    archive.close()
    assert len(attempts) >= 2, "gorev ilk hatada olmus"
    assert st["resolve_runs_failed"] == 1
    assert st["resolve_runs_ok"] >= 1
    assert st["resolve_last_written"] == 4


async def test_a_partial_round_is_neither_ok_nor_a_failure(
        monkeypatch, tmp_path):
    """UC AYRI KOVA: atlandi / TAM kosdu / KISMEN basarisiz / patladi.

    Butun parcalari patlamis bir tur da `written == 0` doner; `runs_ok`
    onu saysaydi pano "az once basariyla kosdu" derdi ve arsiv hicbir
    satir kazanmamis olurdu. `runs_failed`e yazilsaydi bu kez "tur hic
    kosamadi" denirdi - oysa tur kosdu, sonucun bir kismini aldi ve
    kalani bir sonraki turda tekrar soracak."""
    async def all_batches_failed(*a, **kw):
        return _resolve_result(requested=50, failed_batches=1, unprocessed=50)

    monkeypatch.setattr(collector.resolve, "backfill", all_batches_failed)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive, client=object())

    await c.run_resolve_once()

    st = c.feed_status()
    archive.close()
    assert st["resolve_runs_ok"] == 0
    assert st["resolve_runs_partial"] == 1
    assert st["resolve_runs_failed"] == 0
    # ...ama TUR TAMAMLANDI: son turun yasi olculur, "TAM kosan"inki degil.
    assert st["resolve_last_age_s"] is not None
    assert st["resolve_last_ok_age_s"] is None
    assert st["resolve_last_failed_batches"] == 1


def test_never_ran_and_ran_with_nothing_new_look_different(tmp_path):
    """UC AYRI GERCEKLIK, UC AYRI CIKTI.

    Olculen iki elle kosum: 1. turda 1416 YENI sonuc, 2. turda 48 yeni +
    1456 DOGRULANMIS. "Hic kosmadi", "kostu, yeni yok" ve "kostu, hepsi
    dogrulandi" ayni sayilarla anlatilamaz.
    """
    archive = Archive(tmp_path)
    never = Collector(_config(tmp_path), archive).feed_status()

    idle = Collector(_config(tmp_path), archive)
    idle._note_resolve_result(_resolve_result(requested=0))
    idle_st = idle.feed_status()

    busy = Collector(_config(tmp_path), archive)
    busy._note_resolve_result(_resolve_result(
        requested=1504, written=48, unchanged=1456, pending_markets=12))
    busy_st = busy.feed_status()
    archive.close()

    assert never["resolve_last_requested"] is None
    assert never["resolve_last_ok_age_s"] is None
    assert never["resolve_pending_markets"] is None

    assert idle_st["resolve_last_requested"] == 0
    assert idle_st["resolve_last_ok_age_s"] is not None

    assert busy_st["resolve_last_requested"] == 1504
    assert busy_st["resolve_last_written"] == 48
    assert busy_st["resolve_last_unchanged"] == 1456
    assert busy_st["resolve_pending_markets"] == 12

    keys = [k for k in never if k.startswith("resolve_")]
    assert {k: never[k] for k in keys} != {k: idle_st[k] for k in keys}
    assert {k: idle_st[k] for k in keys} != {k: busy_st[k] for k in keys}


def test_a_conflict_is_loud_and_does_not_vanish_next_round(tmp_path, caplog):
    """CATISMA insanin harekete gecmesi gereken TEK durum.

    Tur basina sayac bir sonraki temiz turda 0'a doner; yeniden kontrol
    penceresi (24 saat) dolduktan sonra catisan market bir daha hic
    sorulmaz ve pano sessizce sakinlesirdi - oysa arsivdeki satir hala
    upstream ile CELISIYOR olur.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        c._note_resolve_result(_resolve_result(
            requested=10, unchanged=8, conflicts=2))

    st = c.feed_status()
    assert st["resolve_last_conflicts"] == 2
    assert st["resolve_conflicts_total"] == 2
    assert collector.resolve.ALARM_CONFLICT in st["resolve_last_alarms"]
    shouted = [r for r in caplog.records if r.levelno >= logging.ERROR
               and "CELISIYOR" in r.getMessage()]
    assert shouted, "catisma yalnizca sayilmis, bagirilmamis"

    c._note_resolve_result(_resolve_result(requested=10, unchanged=10))
    st = c.feed_status()
    archive.close()
    assert st["resolve_last_conflicts"] == 0
    assert st["resolve_conflicts_total"] == 2, "catisma sessizce kayboldu"
    assert st["resolve_last_alarms"] == []


def test_the_periodic_round_shouts_the_same_alarms_the_cli_prints(tmp_path, caplog):
    """Elle kosan insan ekranda gorur; arka planda kosani kimse gormez.

    `alarm_reasons` TEK KOPYA: CLI'in okunamayan sonuc icin bastigi
    kosul, periyodik turda da alarm uretmeli - yoksa otomasyon, elle
    kosumdan DAHA SESSIZ olurdu.
    """
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive)

    with caplog.at_level(logging.INFO, logger="polybot.collector"):
        c._note_resolve_result(_resolve_result(
            requested=100, written=90, unparseable=10))

    st = c.feed_status()
    archive.close()
    assert st["resolve_last_alarms"] == [collector.resolve.ALARM_UNPARSEABLE]
    assert [r for r in caplog.records if r.levelno >= logging.ERROR
            and collector.resolve.ALARM_UNPARSEABLE in r.getMessage()]


async def test_a_slow_resolve_round_does_not_stall_book_sampling(
        monkeypatch, tmp_path):
    """1500 market soran bir tur, 1 Hz defter ornekleyi DURDURMAMALI.

    Arsiv cagrilari `asyncio.to_thread` ile ayri is parcaciginda kosar;
    dongude kossalardi bu testteki ornekleme sayaci turun suresi boyunca
    hic artmazdi.
    """
    started = asyncio.Event()
    finished = asyncio.Event()

    async def slow_backfill(archive_, config_, *a, **kw):
        started.set()
        await kw["call"](time.sleep, 0.25)
        finished.set()
        return _resolve_result(requested=1, written=1)

    monkeypatch.setattr(collector.resolve, "backfill", slow_backfill)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path, book_sample_hz=200.0), archive,
                  client=object())
    c.resolve_interval_s = 0.001
    ticks = []
    original = c.sample_books_once
    c.sample_books_once = lambda: (ticks.append(1), original())[1]

    sampler = asyncio.create_task(c._sample_books_loop())
    resolver = asyncio.create_task(c._resolve_loop())
    await asyncio.wait_for(started.wait(), timeout=2)
    before = len(ticks)
    await asyncio.wait_for(finished.wait(), timeout=5)
    after = len(ticks)
    await _cancel(sampler)
    await _cancel(resolver)
    archive.close()

    # 200 Hz x 0,25 sn = ~50 tur. Bloklayan bir tur bunu sifira indirirdi.
    assert after - before >= 10, (
        f"tur boyunca yalnizca {after - before} defter ornegi alindi")


async def test_run_starts_the_resolve_loop(monkeypatch, tmp_path):
    """Dongu `run()`a BAGLI olmali: baglanmazsa sayaclar sonsuza kadar 0
    kalir ve "hic kosmadi" hicbir zaman degismez."""
    monkeypatch.setattr(collector.gamma, "discover", _StubDiscover([]))
    started = asyncio.Event()

    async def fake_stream(*a, **kw):
        await asyncio.Event().wait()

    async def fake_backfill(*a, **kw):
        started.set()
        return _resolve_result()

    monkeypatch.setattr(collector.clob_ws, "stream", fake_stream)
    monkeypatch.setattr(collector.rtds, "stream", fake_stream)
    monkeypatch.setattr(collector.resolve, "backfill", fake_backfill)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path, resolve_interval_s=0.001), archive,
                  client=object())

    task = asyncio.create_task(c.run())
    await asyncio.wait_for(started.wait(), timeout=3)
    await _cancel(task)
    archive.close()


async def test_a_round_whose_bookkeeping_explodes_still_lands_in_a_bucket(
        monkeypatch, tmp_path):
    """OZ-INCELEMEDE BULUNAN SESSIZLIK (bu diffin kendi actigi).

    `_note_resolve_result` once `try`in DISINDAYDI. Oradan kacan bir
    istisna turu HICBIR kovaya dusurmezdi: ne `runs_ok` ne
    `runs_failed` artar, dongunun disardaki `except`i yalnizca loglar
    ve pano "hic tur tamamlanmadi" derdi - oysa tur kosdu, ag istegi
    yapildi ve belki arsive satir da yazildi.
    """
    async def fake_backfill(*a, **kw):
        return _resolve_result(requested=3, written=3)

    monkeypatch.setattr(collector.resolve, "backfill", fake_backfill)
    archive = Archive(tmp_path)
    c = Collector(_config(tmp_path), archive, client=object())

    def boom(_result):
        raise RuntimeError("sayac guncellenemedi")
    c._note_resolve_result = boom

    assert await c.run_resolve_once() is None

    st = c.feed_status()
    archive.close()
    assert st["resolve_runs_failed"] == 1
    assert st["resolve_runs_ok"] == 0
