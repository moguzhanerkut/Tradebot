"""Baglanti muhafizi.

Prensip: belirsizlik = islem yok. Yoklama basarisiz oldugu anda
trading_allowed duser ve GoodbyeDPI yeniden baslatilir. Saglik bir mandal
degil, taze bir olcumdur: yoklayan kimse kalmadiysa da islem yasaktir.
"""

import asyncio
import logging
from datetime import datetime
from typing import Awaitable, Callable

from polybot.core.clock import utc_now

log = logging.getLogger(__name__)

# Ardisik basarisiz restart'ta beklenecek en fazla denetim turu. UAC istemi
# reddedildiginde her turda yeniden denemek sonsuz istem yagmuru olurdu.
_MAX_RESTART_BACKOFF = 32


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
        self._last_ok_ts: datetime | None = None
        self._healthy_event = asyncio.Event()
        self._restart_failures = 0
        self._restart_skips_left = 0

    def is_healthy(self) -> bool:
        """Son yoklamanin ham sonucu. Tazelik kontrolu icermez."""
        return self._healthy

    @property
    def trading_allowed(self) -> bool:
        """Islem yapmaya izin var mi.

        Saglik bozuksa asla True olmaz. Ayrica bayat olamaz: `run()` dongusu
        iptal edilir ya da hic baslatilmazsa mandal True'da donar kalirdi;
        bu yuzden son basarili yoklamanin uzerinden 2 denetim araligindan
        fazla gectiyse izin geri cekilir.
        """
        if not self._healthy or self._last_ok_ts is None:
            return False
        age_s = (utc_now() - self._last_ok_ts).total_seconds()
        return age_s < 2 * self._interval_s

    def _reset_backoff(self) -> None:
        """Geri cekilme kotasini sifirlar.

        Basarili bir yoklamadan sonra da cagrilir: DPI elle duzeltildiyse
        bekleyen atlama kotasi bir sonraki ILGISIZ arizaya tasinmamalidir.
        """
        self._restart_failures = 0
        self._restart_skips_left = 0

    async def _attempt_recovery(self) -> None:
        """DPI'i geri getirmeyi dener. Saglik dongusune istisna sizdirmaz."""
        if self._restart_skips_left > 0:
            self._restart_skips_left -= 1
            return
        try:
            # ensure_running() tasklist calistirir ve UAC istemi acar; istem
            # ekranda durdugu surece bloke olur. Dogrudan cagrilirsa ayni olay
            # dongusundeki WS okuyuculari da durur ve arsivde bosluk olusur.
            recovered = bool(await asyncio.to_thread(self._dpi.ensure_running))
        except Exception:
            # DPI katmani (tasklist/PowerShell) patlarsa muhafiz olmemeli:
            # olen bir supervizor trading_allowed'i sessizce dondurur.
            log.exception("GoodbyeDPI kurtarma denemesi hata verdi")
            recovered = False
        if recovered:
            self._reset_backoff()
            return
        self._restart_failures += 1
        self._restart_skips_left = min(2**self._restart_failures, _MAX_RESTART_BACKOFF)
        log.error(
            "GoodbyeDPI kurtarilamadi (%d ardisik basarisiz deneme); "
            "sonraki deneme %d tur sonra. Elle mudahale gerekebilir: "
            "yonetici yetkisi reddedilmis olabilir.",
            self._restart_failures,
            self._restart_skips_left,
        )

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
            self._last_ok_ts = utc_now()
            self._reset_backoff()
            self._healthy_event.set()
        else:
            if self._healthy:
                log.error("baglanti bozuldu - islem yasak")
            # Once saglik dusurulur, sonra kurtarma denenir: basarili ya da
            # basarisiz bir yeniden baslatma saglik durumunu asla True'ya
            # cevirmez, saglik yalnizca basarili bir yoklamayla geri gelir.
            self._healthy = False
            self._last_ok_ts = None
            self._healthy_event.clear()
            await self._attempt_recovery()
        return self._healthy

    async def wait_healthy(self) -> None:
        """`trading_allowed` gercekten True olana kadar bekler.

        Mandalin bir zamanlar set edilmis olmasi yetmez: supervizor olduyse
        mandal bayat olarak set kalir ve bu metot hemen donerdi. Cagiran her
        yerde `trading_allowed`'i yeniden kontrol etmek zorunda birakmamak
        icin bayatlik burada da kapatilir.
        """
        while not self.trading_allowed:
            # Bayat mandal artik uyandirmasin; yalnizca taze bir basarili
            # yoklama yeniden set eder.
            self._healthy_event.clear()
            await self._healthy_event.wait()

    async def run(self) -> None:
        """Suresiz saglik denetim dongusu."""
        while True:
            await self.check_once()
            await asyncio.sleep(self._interval_s)
