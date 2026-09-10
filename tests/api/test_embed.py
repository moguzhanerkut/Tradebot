"""Arayuz sunucusunun toplayici surecinde barinmasi.

Ag yok: yalnizca 127.0.0.1 uzerinde, surec icinde acilan bir soket. Canli
arsivi okumanin baska yolu yok - DuckDB dosya kilidi surec disi ve tekelci.
"""
import asyncio
import socket
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from polybot.api import embed
from polybot.core.types import BookLevel, BookSnapshot, Market, PriceTick
from polybot.store.writer import Archive

S = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)


def _market():
    return Market("m1", "btc-updown-15m-1789152300", "btc", 900,
                  S, S + timedelta(seconds=900), 60, "tok_up", "tok_down")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _wait_until_up(port: int, timeout_s: float = 15.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout_s
    async with httpx.AsyncClient() as client:
        while asyncio.get_running_loop().time() < deadline:
            try:
                await client.get(f"http://127.0.0.1:{port}/api/health")
                return
            except httpx.HTTPError:
                await asyncio.sleep(0.05)
    raise AssertionError("sunucu acilmadi")


async def _stop(task) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_embedded_api_reads_the_archive_while_the_collector_writes(tmp_path):
    """Co-hosting'in tum amaci: arsiv YAZILIRKEN okunabilsin. Ayri surec bunu
    yapamaz, cunku yazma kolu dosyayi tekeline alir."""
    archive = Archive(tmp_path, flush_every=1)
    archive.write_market(_market())
    archive.flush()
    port = _free_port()
    task = asyncio.create_task(embed.serve(archive, "127.0.0.1", port))
    try:
        await _wait_until_up(port)
        base = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient() as client:
            assert (await client.get(f"{base}/api/health")).json()["markets"] == 1

            # Toplayicinin yaptigi sey: olay dongusunde yazmak.
            archive.write_price(PriceTick(S, "polymarket_rtds", "btcusdt", 60000.0))
            archive.write_book(BookSnapshot(S, "tok_up", [BookLevel(0.48, 840.0)],
                                            [BookLevel(0.52, 100.0)], 1))
            archive.flush()

            prices = (await client.get(f"{base}/api/prices?symbol=btcusdt")).json()
            assert [p["price"] for p in prices] == [60000.0]
            book = (await client.get(f"{base}/api/book/tok_up")).json()
            assert book["bids"] == [{"price": 0.48, "size": 840.0}]
            # Zaman damgasi UTC kalmali: okuma basina acilan cursor ayarini
            # miras almaz, sunucu her seferinde yeniden kurmali.
            assert book["ts"] == "2026-09-10T12:00:00Z"
    finally:
        await _stop(task)
        archive.close()


async def test_embedded_api_does_not_scramble_results_under_write_load(tmp_path):
    """Dongu yazarken havuz is parcaciklari okuyor. Yalitim olmazsa sonuc
    kumeleri karisir ve /api/trades defter satirlarini trade sutunlariyla
    dondururdu."""
    archive = Archive(tmp_path, flush_every=1)
    archive.write_market(_market())
    archive.write_trade(S, "tok_up", 0.51, 10.0, "BUY", 0.0)
    archive.write_book(BookSnapshot(
        S, "tok_up", [BookLevel(0.40 + i / 100, 10.0 + i) for i in range(20)],
        [BookLevel(0.70 + i / 100, 10.0 + i) for i in range(20)], 1))
    archive.flush()
    port = _free_port()
    task = asyncio.create_task(embed.serve(archive, "127.0.0.1", port))
    writing = True

    async def writer():
        i = 0
        while writing:
            archive.write_price(PriceTick(S + timedelta(seconds=i),
                                          "polymarket_rtds", "ethusdt", float(i)))
            archive.write_market(_market())
            i += 1
            await asyncio.sleep(0)

    try:
        await _wait_until_up(port)
        base = f"http://127.0.0.1:{port}"
        pump = asyncio.create_task(writer())
        async with httpx.AsyncClient() as client:
            for _ in range(12):
                got = await asyncio.gather(
                    client.get(f"{base}/api/trades"),
                    client.get(f"{base}/api/book/tok_up"),
                    client.get(f"{base}/api/markets"),
                )
                trades, book, markets = (r.json() for r in got)
                for row in trades:
                    assert row["token_id"] == "tok_up"
                    assert isinstance(row["size"], (int, float))
                for lvl in book["bids"] + book["asks"]:
                    assert isinstance(lvl["price"], (int, float))
                for m in markets:
                    assert m["twap_window_s"] == 60
        writing = False
        await pump
    finally:
        writing = False
        await _stop(task)
        archive.close()


async def test_a_busy_port_does_not_take_the_collector_down(tmp_path):
    """Pano bir kolaylik, arsiv isin kendisi. uvicorn baglanamayinca
    `sys.exit` cagirir - SystemExit bir BaseException'dir ve `except Exception`
    onu YAKALAMAZ; yakalanmazsa toplayici panonun portu doluydu diye olurdu."""
    archive = Archive(tmp_path)
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    try:
        # Donmeli; hicbir istisna disari sizmamali.
        await asyncio.wait_for(
            embed.serve_guarded(archive, "127.0.0.1", port), timeout=30)
    finally:
        blocker.close()
        archive.close()


async def test_embedded_server_does_not_touch_signal_handlers(tmp_path):
    """uvicorn ana is parcaciginda SIGINT'i uzerine alip yalnizca should_exit
    isaretler; toplayici surecinde bu Ctrl+C'nin arsivi diske yazan yolunu
    devre disi birakirdi."""
    import signal

    archive = Archive(tmp_path)
    port = _free_port()
    before = signal.getsignal(signal.SIGINT)
    task = asyncio.create_task(embed.serve(archive, "127.0.0.1", port))
    try:
        await _wait_until_up(port)
        assert signal.getsignal(signal.SIGINT) is before
    finally:
        await _stop(task)
        archive.close()


@pytest.mark.parametrize("enabled", [True, False])
async def test_collector_runs_the_api_only_when_enabled(tmp_path, monkeypatch,
                                                        enabled):
    """API kapaliyken toplayici hicbir sey degismeden calismali."""
    from dataclasses import replace as dc_replace

    from polybot.collector import _run_collector
    from polybot.core.config import load_config

    started: list[tuple] = []

    async def fake_serve(archive, host, port, status=None):
        started.append((host, port, status))
        await asyncio.Event().wait()          # iptal edilene kadar surer

    monkeypatch.setattr(embed, "serve_guarded", fake_serve)

    config = dc_replace(load_config(), api_enabled=enabled,
                        api_port=_free_port())
    archive = Archive(tmp_path)

    class _Ran(RuntimeError):
        pass

    class _FakeGuard:
        async def run(self):
            await asyncio.Event().wait()

    class _FakeCollector:
        def feed_status(self):
            return {"tokens_tracked": 0}

        async def run(self):
            await asyncio.sleep(0.05)
            raise _Ran

    monkeypatch.setattr("polybot.collector.ConnectionGuard",
                        lambda *a, **k: _FakeGuard())
    monkeypatch.setattr("polybot.collector.Collector",
                        lambda *a, **k: _FakeCollector())

    with pytest.raises(_Ran):
        await _run_collector(config, archive, client=None, dpi=None)

    assert bool(started) is enabled
    # Pano toplayici durumunu da gormeli: sessiz token'lar ve KALICI satir
    # kaybi arsivden okunamaz, yalnizca bu surecte bilinir.
    if enabled:
        assert callable(started[0][2]), "sunucuya toplayici durumu verilmeli"
    archive.close()
