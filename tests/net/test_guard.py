import asyncio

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
    """ensure_running() patlarsa saglik dongusu olmemeli."""

    def __init__(self):
        self.ensure_calls = 0

    def ensure_running(self):
        self.ensure_calls += 1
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
    dpi = RaisingDPI()
    g = ConnectionGuard(dpi, probe=lambda: asyncio.sleep(0, False), interval_s=0.001)
    task = asyncio.create_task(g.run())
    await asyncio.sleep(0.05)
    assert task.done() is False, "saglik dongusu DPI istisnasiyla olmemeli"
    task.cancel()
    assert dpi.ensure_calls > 1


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
