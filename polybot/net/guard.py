"""Baglanti muhafizi.

Prensip: belirsizlik = islem yok. Yoklama basarisiz oldugu anda
trading_allowed duser ve GoodbyeDPI yeniden baslatilir.
"""

import asyncio
import logging
from typing import Awaitable, Callable

log = logging.getLogger(__name__)


class ConnectionGuard:
    def __init__(
        self,
        dpi,
        probe: Callable[[], Awaitable[bool]],
        interval_s: float = 15.0,
    ) -> None:
        self._dpi = dpi
        self._probe = probe
        self._interval_s = interval_s
        self._healthy = False
        self._healthy_event = asyncio.Event()

    def is_healthy(self) -> bool:
        return self._healthy

    @property
    def trading_allowed(self) -> bool:
        """Islem yapmaya izin var mi. Saglik bozuksa asla True olmaz."""
        return self._healthy

    async def check_once(self) -> bool:
        """Tek bir saglik yoklamasi yapar ve durumu gunceller."""
        try:
            ok = bool(await self._probe())
        except Exception:
            log.warning("saglik yoklamasi hata verdi", exc_info=True)
            ok = False
        if ok:
            if not self._healthy:
                log.info("baglanti saglikli")
            self._healthy = True
            self._healthy_event.set()
        else:
            if self._healthy:
                log.error("baglanti bozuldu - islem yasak")
            # Once saglik dusurulur, sonra kurtarma denenir: basarisiz bir
            # yeniden baslatma saglik durumunu asla True'ya cevirmez.
            self._healthy = False
            self._healthy_event.clear()
            self._dpi.ensure_running()
        return self._healthy

    async def wait_healthy(self) -> None:
        """Baglanti saglikli olana kadar bekler."""
        await self._healthy_event.wait()

    async def run(self) -> None:
        """Suresiz saglik denetim dongusu."""
        while True:
            await self.check_once()
            await asyncio.sleep(self._interval_s)
