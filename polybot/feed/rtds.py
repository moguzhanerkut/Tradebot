"""Polymarket RTDS fiyat akisi.

KRITIK - kaynak etiketi: bu akisin degerleri Binance 1 dakikalik mum
kapanislariyla birebir esiyor ve canli Binance spot fiyatinin ~4 dolar
gerisinden geliyor, yani Binance turevi. Marketlerin kendisi ise Chainlink
TWAP ile kapaniyor. Bu yuzden tick'ler "chainlink" degil "polymarket_rtds"
olarak arsivlenir; yanlis etiket sonraki fazdaki kalibrasyonu sessizce
bozardi.

Canli olcumden gelen digerleri:
  - Abonelikte `filters` alani kullanilirsa akis pratikte susuyor
    (16sn'de 1 bozuk mesaj). Filtresiz abonelikte 91sn'de 535 mesaj geldi.
    Bu yuzden filtresiz abone olunur, suzme istemci tarafinda yapilir.
  - Alanlar `payload` altinda yuvalidir, sembol `btcusdt` bicimindedir ve
    fiyatin kendi zaman damgasi `payload.timestamp` (milisaniye).
  - `full_accuracy_value` tam hassasiyetli string, `value` yuvarlanmis
    sayidir. Fiyatlama fazi strike karsilastirmasi yapacagi icin hassasiyet
    onemli: once `full_accuracy_value` kullanilir.
"""
import asyncio
import json
import logging
from datetime import datetime, timezone

import websockets

from polybot.core.types import PriceTick

log = logging.getLogger(__name__)

# Arsive yazilan kaynak etiketi. Modul docstring'indeki gerekceye bak.
SOURCE = "polymarket_rtds"

# crypto_prices topic'inde yalnizca bu alti sembol yayinlaniyor (canli olcum).
RTDS_SYMBOLS = {
    "btc": "btcusdt",
    "eth": "ethusdt",
    "sol": "solusdt",
    "xrp": "xrpusdt",
    "bnb": "bnbusdt",
    "doge": "dogeusdt",
}
_KNOWN_SYMBOLS = set(RTDS_SYMBOLS.values())

_MIN_BACKOFF_S = 1.0
_MAX_BACKOFF_S = 30.0

# `recv` bu kadar sure hicbir mesaj getirmezse baglanti OLU sayilir ve
# kopmus gibi yeniden kurulur.
#
# NEDEN `ping_interval` YETMIYOR (olculdu, 2026-09-12): sunucu ping'lere
# cevap vermeye devam ederken veri yollamayi birakti. Soket saglikli,
# akis olu. Kutuphanenin canlilik denetimi TASIMA katmanina bakiyor;
# bizim umursadigimiz sey VERI. Arsivde bunun bedeli olculdu: dort
# sembol birden 6.990 saniyeye varan sessizliklere girdi, kosumun %30,4'u
# boyle gecti ve akis ancak sunucu iki saatte bir baglantiyi kapatinca
# geri geldi. O sure boyunca hicbir sey hata vermedi - "baglantim var"
# ile "veri aliyorum" tek duruma cokmustu ve gorunen sakin olandi.
#
# 60 saniye: canlida sembol basina ~1 Hz, dort sembolde saniyede birkac
# mesaj demek. 60 saniye normal kadansin ~60 kati; jitter ya da kisa bir
# sunucu duraklamasi bu esige dokunmaz, gercek bir olum ilk dakikasinda
# yakalanir. Yanlis pozitifin bedeli tek bir yeniden baglanmadir
# (~1 saniye), kacirmanin bedeli saatlerce sessiz arsiv.
SILENCE_TIMEOUT_S = 60.0

# Yeniden baglanmanin SEBEBI. Iki ayri ariza, iki ayri sayac:
#   RESTART_SILENCE : soket ACIK kaldi, sunucu yayini kesti. Hicbir hata
#                     ortaya cikmaz; watchdog baglantiyi kendi kopartir.
#                     Bu sayac, o arizanin TEK insan-okunur belirtisidir:
#                     sunucu her 61 saniyede bir yayini kesse `price_silent_s`
#                     asla 60 saniyeyi asmaz, `price_symbols_silent` 0 kalir,
#                     butun yuzeyler "akiyor" der ve arsiv tick kaybeder.
#   RESTART_ERROR   : baglanti gercekten koptu (ag, TLS, sunucu kapandi).
# Tek sayaca indirgenselerdi pano hangisini gordugunu soyleyemezdi - ve bu
# proje tam da "iki sey tek sayiya cokuyor" kusurunu kovaliyor.
RESTART_SILENCE = "silence"
RESTART_ERROR = "error"


def symbols_for(assets) -> list[str]:
    """Varlik kodlarini ("btc") RTDS sembollerine ("btcusdt") cevirir.

    Zaten RTDS sembolu olan girdiler oldugu gibi kabul edilir. Topic'te
    karsiligi olmayanlar (ornegin "matic") sessizce degil, uyariyla dusurulur.
    """
    out: list[str] = []
    for raw in assets or []:
        key = str(raw).lower()
        symbol = RTDS_SYMBOLS.get(key) or (key if key in _KNOWN_SYMBOLS else None)
        if symbol is None:
            log.warning("RTDS crypto_prices topic'inde olmayan varlik: %s", raw)
            continue
        if symbol not in out:
            out.append(symbol)
    return out


def build_subscription() -> dict:
    """crypto_prices topic'ine (filtresiz) abonelik mesaji.

    Sembol parametresi almaz. Sunucu tarafi `filters` akisi susturdugu icin
    (modul docstring'i) suzme yalnizca `stream()` icinde, istemci tarafinda
    yapilabiliyor. Hicbir sey yapmayan bir `symbols` parametresi birakmak,
    sonraki bir yazarin `build_subscription(["btcusdt"])` yazip suzuldugunu
    sanmasina ve alti sembolun tamamini arsivlemesine davetiye olurdu.
    """
    return {
        "action": "subscribe",
        "subscriptions": [{"topic": "crypto_prices", "type": "update"}],
    }


def _to_ts(raw) -> datetime:
    """Milisaniye epoch'unu UTC datetime'a cevirir."""
    return datetime.fromtimestamp(float(raw) / 1000.0, tz=timezone.utc)


def _tick_from_payload(payload: dict) -> PriceTick | None:
    symbol = payload.get("symbol")
    stamp = payload.get("timestamp")
    # full_accuracy_value tam hassasiyetli string; value yuvarlanmis.
    value = payload.get("full_accuracy_value")
    if value is None:
        value = payload.get("value")
    if not isinstance(symbol, str) or stamp is None or value is None:
        return None
    try:
        return PriceTick(_to_ts(stamp), SOURCE, symbol, float(value))
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def parse_price_message(raw: str) -> list[PriceTick]:
    """Ham WS mesajindan fiyat tick'lerini cikarir.

    Bozuk ya da ilgisiz mesajlarda bos liste doner, asla hata firlatmaz:
    sunucu abonelikten hemen once bos bir frame yolluyor ve tek bozuk mesaj
    arsiv dongusunu durdurmamali.
    """
    try:
        message = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    items = message if isinstance(message, list) else [message]
    ticks: list[PriceTick] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        # type de kontrol edilir: abonelik yalnizca `update` istiyor, ama
        # sunucu ayni topic'te snapshot/replay yollarsa bayat fiyatlar
        # canlilardan ayirt edilemez sekilde arsive girerdi.
        if item.get("topic") != "crypto_prices" or item.get("type") != "update":
            continue
        payload = item.get("payload")
        if not isinstance(payload, dict):
            continue
        tick = _tick_from_payload(payload)
        if tick is not None:
            ticks.append(tick)
    return ticks


def _note_restart(on_restart, reason: str) -> None:
    """Yeniden baglanmayi sayan geri cagirma - ARIZASI AKISI DURDURMAZ.

    `on_tick` icin gecerli olan gerekcenin aynisi: olcu aracinin patlamasi
    akisin arizasi degildir ve disaridaki `except`e birakilsaydi bir sayac
    hatasi "RTDS koptu" diye loglanip geri cekilmeyi tirmandiridi.
    """
    if on_restart is None:
        return
    try:
        on_restart(reason)
    except Exception:
        log.exception("RTDS yeniden baglanma sayaci hata verdi: %s", reason)


async def stream(config, symbols, on_tick, should_run=lambda: True,
                 on_restart=None) -> None:
    """RTDS'e baglanir ve istenen sembollerin her tick'i icin on_tick cagirir.

    Baglanti koptugunda ustel geri cekilmeyle yeniden baglanir. Geri cekilme
    yalnizca gercek bir tick geldiginde sifirlanir: baglanti kurulup veri
    gelmeden dusuyorsa sifirlamak sicak yeniden baglanma dongusu yaratirdi.

    `on_restart(reason)` her yeniden baglanmada SEBEBIYLE cagrilir
    (`RESTART_SILENCE` / `RESTART_ERROR`). Bu geri cagirma olmadan
    sessizlik-yeniden-baglanmasi hicbir sayacta gorunmez: watchdog arizayi
    hafifletirken onun tek belirtisini de siler.
    """
    wanted = set(symbols_for(symbols))
    if not wanted:
        log.error("RTDS icin taninan sembol yok, akis baslatilmadi: %s", symbols)
        return
    subscription = json.dumps(build_subscription())
    backoff = _MIN_BACKOFF_S
    while should_run():
        try:
            async with websockets.connect(
                config.rtds_ws_url, open_timeout=20, ping_interval=20
            ) as ws:
                await ws.send(subscription)
                log.info("RTDS baglandi: %s", sorted(wanted))
                while should_run():
                    # SESSIZLIK DE BIR KOPUSTUR. Bkz. SILENCE_TIMEOUT_S:
                    # acik ama veri yollamayan bir soket, bekleyen bir
                    # `recv` ile sonsuza kadar saglikli gorunur.
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=SILENCE_TIMEOUT_S)
                    for tick in parse_price_message(raw):
                        if tick.symbol not in wanted:
                            continue
                        # Tick geldiyse baglanti canli; sink patlasa da bu
                        # bilgi degismez.
                        backoff = _MIN_BACKOFF_S
                        try:
                            on_tick(tick)
                        except Exception:
                            # Sink arizasi (dolu disk, kapali DB kolu, bozuk
                            # satir) soket arizasi DEGIL. Disaridaki except'e
                            # birakilsaydi "RTDS koptu" diye loglanip yeniden
                            # baglanilir, geri cekilme 30sn'ye tirmanir ve bu
                            # arada her tick kaybolurdu; log da agi suclardi.
                            # Tek bozuk satir akisi durdurmamali.
                            log.exception(
                                "tick tuketici hata verdi, tick atlandi: %s",
                                tick.symbol,
                            )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            # IKI ARIZA, IKI AYRI SATIR. "Soket koptu" ile "soket acikti
            # ama sustu" ayni cumleye dusseydi, log agi suclar ve gercek
            # ariza (sunucu yayini durdurdu, baglanti saglikli) hic
            # adlandirilmazdi. Traceback yok: burada yigin bilgisi
            # tasimiyor, sure tasiyor.
            log.warning(
                "RTDS %.0f saniyedir tek mesaj getirmedi: soket ACIK ama "
                "akis OLU. Baglanti kapatilip %.1fs sonra yeniden "
                "kurulacak.", SILENCE_TIMEOUT_S, backoff,
            )
            _note_restart(on_restart, RESTART_SILENCE)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF_S)
        except Exception:
            log.warning(
                "RTDS koptu, %.1fs sonra yeniden denenecek", backoff, exc_info=True
            )
            _note_restart(on_restart, RESTART_ERROR)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF_S)
