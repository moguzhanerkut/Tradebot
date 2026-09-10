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
