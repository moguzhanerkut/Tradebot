"""Arayuz sunucusunu toplayici surecinin ICINDE calistirir.

Neden ayri bir surec degil: DuckDB dosya kilidi surec disi ve tekelcidir.
Toplayici arsivi yazarak tuttugu surece baska hicbir surec o dosyayi acamaz -
salt-okunur olarak bile, hatta kopyalamak icin bile. Yani CANLI arsivi
okumanin tek yolu, onu tutan surecin icinde olmaktir. Arsiv nesnesi
paylasilir: `create_app(archive)` tam olarak bunun icin oldugu gibi durur.

Bunu guvenli kilan iki sart:

1. Yalitim. `Archive.query` okuma basina ayri bir DuckDB cursor'u acar, yani
   olay dongusu YAZARKEN havuz is parcaciklari okuyabilir. Kilit yalnizca
   cursor dogurma ve yazma anlarini korur.
2. Olay dongusu bos kalir. Endpoint'ler senkron `def`; FastAPI onlari is
   parcacigi havuzuna atar. Tek async yol olan `/ws/live` de sorgusunu
   `run_in_threadpool` ile atiyor. Bu sart pazarlik disi: dongu ayni zamanda
   CLOB callback'ini tasiyor ve olculen trafik TEK marketin iki token'inden
   ~252 mesaj/saniye; dongu bir sorgu boyunca dursa sunucu baglantiyi
   `1013 slow consumer` ile kapatir.
"""
import asyncio
import contextlib
import logging

import uvicorn

from polybot.api.server import create_app

log = logging.getLogger(__name__)


class _EmbeddedServer(uvicorn.Server):
    """Sinyal kancasi kurmayan uvicorn sunucusu.

    uvicorn ana is parcaciginda SIGINT/SIGTERM'i kendi uzerine alir ve yalnizca
    `should_exit` isaretler. Toplayici surecinde bu, Ctrl+C'nin arsivi diske
    yazip kapatan yolunu (KeyboardInterrupt) tamamen devre disi birakirdi:
    pano yuzunden tampondaki kayitlar kaybolurdu. Kapanis iptal ile gelir.
    """

    @contextlib.contextmanager
    def capture_signals(self):
        yield


async def serve(archive, host: str, port: int, status=None) -> None:
    """API'yi cagiranin olay dongusunde calistirir; iptal edilene kadar surer.

    `status`: toplayicinin canli durumu (bkz. `Collector.feed_status`).
    Sessiz token'lar ve kalici satir kaybi arsivden okunamaz; yalnizca bu
    surecte bilinir ve panoya ancak buradan gecer.
    """
    server = _EmbeddedServer(uvicorn.Config(
        create_app(archive, status),
        host=host, port=port,
        log_level="warning", access_log=False, lifespan="off",
    ))
    log.info("arayuz sunucusu: http://%s:%d (salt okunur)", host, port)
    try:
        await server.serve()
    except asyncio.CancelledError:
        server.should_exit = True
        raise


async def serve_guarded(archive, host: str, port: int, status=None) -> None:
    """`serve` ama arizasi toplayiciyi ASLA dusurmez.

    Pano bir kolayliktir, arsiv ise isin kendisi. Port doluysa ya da sunucu
    coktuyse toplama devam etmeli; sessizce degil, yuksek sesle.
    """
    try:
        await serve(archive, host, port, status)
    except asyncio.CancelledError:
        raise
    # SystemExit ozellikle yakalanir: uvicorn baglanamayinca `sys.exit` cagirir
    # ve SystemExit bir BaseException'dir - `except Exception` onu gecirmez,
    # yani port doluysa toplayici pano yuzunden olurdu.
    except (Exception, SystemExit):
        log.exception(
            "arayuz sunucusu basarisiz oldu; TOPLAMA DEVAM EDIYOR ama pano "
            "kapali. Port %d baska bir surec tarafindan kullaniliyor olabilir.",
            port,
        )
