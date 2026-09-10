import asyncio
import contextlib

import pytest

from polybot.net.guard import ConnectionGuard


class FakeDPI:
    def __init__(self, ok=True):
        self.ok = ok
        self.ensure_calls = 0

    def ensure_running(self):
        self.ensure_calls += 1
        return self.ok


async def test_starts_unhealthy_before_first_probe():
    g = ConnectionGuard(FakeDPI(), probe=lambda: asyncio.sleep(0, True), interval_s=0.01)
    assert g.is_healthy() is False
    assert g.trading_allowed is False


async def test_becomes_healthy_after_successful_probe():
    g = ConnectionGuard(FakeDPI(), probe=lambda: asyncio.sleep(0, True), interval_s=0.01)
    await g.check_once()
    assert g.is_healthy() is True
    assert g.trading_allowed is True


async def test_probe_failure_blocks_trading():
    g = ConnectionGuard(FakeDPI(), probe=lambda: asyncio.sleep(0, False), interval_s=0.01)
    await g.check_once()
    assert g.trading_allowed is False


async def test_probe_exception_blocks_trading():
    async def boom():
        raise ConnectionError("reset")

    g = ConnectionGuard(FakeDPI(), probe=boom, interval_s=0.01)
    await g.check_once()
    assert g.trading_allowed is False


async def test_restarts_dpi_when_probe_fails():
    dpi = FakeDPI()
    g = ConnectionGuard(dpi, probe=lambda: asyncio.sleep(0, False), interval_s=0.01)
    await g.check_once()
    assert dpi.ensure_calls == 1


async def test_wait_healthy_returns_once_healthy():
    state = {"ok": False}

    async def probe():
        return state["ok"]

    g = ConnectionGuard(FakeDPI(), probe=probe, interval_s=0.01)

    async def flip():
        await asyncio.sleep(0.05)
        state["ok"] = True

    task = asyncio.create_task(g.run())
    asyncio.create_task(flip())
    await asyncio.wait_for(g.wait_healthy(), timeout=2.0)
    task.cancel()
    assert g.is_healthy() is True
    # Supervizor iptal edildi: ham mandal True kalir ama bayatlik kapisi
    # islemi kapatir. Yoklayan kimse yokken trading_allowed True olamaz.
    await asyncio.sleep(0.05)
    assert g.is_healthy() is True
    assert g.trading_allowed is False


class RaisingDPI:
    """ensure_running() patlarsa saglik dongusu olmemeli.

    `reached` olayi N'inci cagrida set edilir; testler sabit bir sleep yerine
    bu sinyali bekler. ensure_running() artik `asyncio.to_thread` uzerinden
    calistigi icin olay dongusune `call_soon_threadsafe` ile dokunulur.
    """

    def __init__(self, signal_after: int = 2):
        self.ensure_calls = 0
        self._signal_after = signal_after
        self.reached = asyncio.Event()
        self._loop = asyncio.get_running_loop()

    def ensure_running(self):
        self.ensure_calls += 1
        if self.ensure_calls >= self._signal_after:
            self._loop.call_soon_threadsafe(self.reached.set)
        raise OSError("tasklist cozulemedi")


async def test_stale_health_blocks_trading_without_probes():
    g = ConnectionGuard(FakeDPI(), probe=lambda: asyncio.sleep(0, True), interval_s=0.01)
    await g.check_once()
    assert g.trading_allowed is True
    # 2 * interval_s gecti, yeni yoklama yok -> belirsizlik -> islem yasak
    await asyncio.sleep(0.05)
    assert g.trading_allowed is False
    assert g.is_healthy() is True


async def test_fresh_probe_restores_trading_after_staleness():
    g = ConnectionGuard(FakeDPI(), probe=lambda: asyncio.sleep(0, True), interval_s=0.01)
    await g.check_once()
    await asyncio.sleep(0.05)
    assert g.trading_allowed is False
    await g.check_once()
    assert g.trading_allowed is True


async def test_dpi_exception_does_not_escape_check_once():
    dpi = RaisingDPI()
    g = ConnectionGuard(dpi, probe=lambda: asyncio.sleep(0, False), interval_s=0.01)
    assert await g.check_once() is False
    assert dpi.ensure_calls == 1
    assert g.trading_allowed is False


async def test_run_loop_survives_dpi_exception():
    dpi = RaisingDPI(signal_after=2)
    g = ConnectionGuard(dpi, probe=lambda: asyncio.sleep(0, False), interval_s=0)
    task = asyncio.create_task(g.run())
    try:
        # Sabit bir sleep yerine acik sinyal: ikinci kurtarma denemesi
        # gerceklestiyse dongu ilk istisnayi atlatmis demektir. (Eski hali
        # 50ms'e 4 tur sigmasini umuyordu ve geri cekilme + traceback
        # bicimlendirmesi yuzunden ara sira 1 denemede kaliyordu.)
        await asyncio.wait_for(dpi.reached.wait(), timeout=5.0)
        assert task.done() is False, "saglik dongusu DPI istisnasiyla olmemeli"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert dpi.ensure_calls >= 2


async def test_failed_restarts_back_off():
    # Reddedilen UAC istemi: her turda yeniden denemek sonsuz istem yagmuru olur.
    dpi = FakeDPI(ok=False)
    g = ConnectionGuard(dpi, probe=lambda: asyncio.sleep(0, False), interval_s=0.01)
    for _ in range(6):
        await g.check_once()
    assert dpi.ensure_calls < 6, "ardisik basarisiz restart'larda geri cekilme yok"
    assert dpi.ensure_calls >= 1


async def test_successful_restart_resets_backoff():
    dpi = FakeDPI(ok=False)
    g = ConnectionGuard(dpi, probe=lambda: asyncio.sleep(0, False), interval_s=0.01)
    await g.check_once()
    await g.check_once()
    dpi.ok = True
    # Geri cekilme suresi bitince tekrar denenir ve basarili sonuc sayaci sifirlar.
    for _ in range(10):
        await g.check_once()
    before = dpi.ensure_calls
    await g.check_once()
    assert dpi.ensure_calls == before + 1, "basarili restart sonrasi geri cekilme sifirlanmali"


async def test_successful_probe_clears_pending_backoff():
    # DPI olur, UAC birkac kez reddedilir, sonra operator elle duzeltir.
    # Bekleyen geri cekilme kotasi bir sonraki ILGISIZ arizaya tasinmamali.
    dpi = FakeDPI(ok=False)
    state = {"ok": False}

    async def probe():
        return state["ok"]

    g = ConnectionGuard(dpi, probe=probe, interval_s=0.01)
    for _ in range(4):
        await g.check_once()
    assert dpi.ensure_calls >= 1

    state["ok"] = True
    await g.check_once()
    calls_before = dpi.ensure_calls

    state["ok"] = False
    await g.check_once()
    assert dpi.ensure_calls == calls_before + 1, (
        "basarili yoklama bekleyen geri cekilmeyi temizlemeli"
    )


async def test_wait_healthy_does_not_return_on_stale_latch():
    state = {"ok": True}

    async def probe():
        return state["ok"]

    g = ConnectionGuard(FakeDPI(), probe=probe, interval_s=0.01)
    await g.check_once()
    assert g.trading_allowed is True

    # Supervizor durdu: mandal set kalir ama bilgi bayatlar.
    await asyncio.sleep(0.05)
    assert g.is_healthy() is True
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(g.wait_healthy(), timeout=0.1)

    # Taze bir basarili yoklama geldiginde cozulur.
    await g.check_once()
    await asyncio.wait_for(g.wait_healthy(), timeout=1.0)
    assert g.trading_allowed is True


async def test_recovery_does_not_block_the_event_loop():
    # ensure_running() UAC istemi ekranda durdugu surece bloke olur. Ayni
    # dongudeki WS okuyuculari bu sure boyunca durmamali, yoksa arsivde
    # bosluk olusur.
    import threading
    import time

    release = threading.Event()

    class BlockingDPI:
        def __init__(self):
            self.ensure_calls = 0

        def ensure_running(self):
            self.ensure_calls += 1
            release.wait(timeout=10.0)
            return False

    # Serbest birakmayi olay dongusune bagli olmayan bir zamanlayici yapar:
    # dongu bloke olsaydi testin kendisi de bunu yapamazdi.
    timer = threading.Timer(1.0, release.set)
    timer.start()
    g = ConnectionGuard(BlockingDPI(), probe=lambda: asyncio.sleep(0, False), interval_s=0.01)
    check = asyncio.create_task(g.check_once())
    started = time.perf_counter()
    # Dongu bloke olursa bu 50ms'lik uyku ancak ~1sn sonra donebilir.
    await asyncio.sleep(0.05)
    elapsed = time.perf_counter() - started
    try:
        assert elapsed < 0.5, (
            f"olay dongusu engelleyici DPI cagrisi boyunca durdu ({elapsed:.2f}s)"
        )
    finally:
        release.set()
        timer.cancel()
        await check
