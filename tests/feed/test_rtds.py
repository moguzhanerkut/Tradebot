# tests/feed/test_rtds.py
"""RTDS fiyat akisi testleri.

Mesajlar canli yakalamadan birebir alinmistir (2026-09-10). Gorev brief'indeki
varsayilan format (duz alanlar, BTC/USD sembolu, chainlink kaynagi) yanlisti.
"""
import asyncio
import json
from datetime import timezone

import polybot.feed.rtds as rtds
from polybot.feed.rtds import build_subscription, parse_price_message, stream, symbols_for

# Canli yakalamadan birebir kopyalandi.
BTC_MSG = (
    '{"connection_id":"gaCeF06CnWeIKEhqqA==",'
    '"payload":{"full_accuracy_value":"77216.00000000","symbol":"btcusdt",'
    '"timestamp":1789068358000,"value":77216},'
    '"timestamp":1789068359141,"topic":"crypto_prices","type":"update"}'
)
XRP_MSG = (
    '{"connection_id":"gaCvPc_FUWeIKEhB6A==",'
    '"payload":{"full_accuracy_value":"1.35650000","symbol":"xrpusdt",'
    '"timestamp":1789071871000,"value":1.3565},'
    '"timestamp":1789071871161,"topic":"crypto_prices","type":"update"}'
)
DOGE_MSG = (
    '{"connection_id":"gaCvPc_FUWeIKEhB6A==",'
    '"payload":{"full_accuracy_value":"0.09876000","symbol":"dogeusdt",'
    '"timestamp":1789071871000,"value":0.09876},'
    '"timestamp":1789071871161,"topic":"crypto_prices","type":"update"}'
)


# --- abonelik -----------------------------------------------------------

def test_build_subscription_is_unfiltered():
    """filters alani ile akis pratikte susuyor (16sn'de 1 bozuk mesaj);
    filtresiz 91sn'de 535 mesaj geldi. Suzme istemci tarafinda yapilir.

    Sembol parametresi almaz: alan bir sembol listesi verip suzuldugunu
    saniyor olmak, alti sembolun tamamini arsivlemekle sonuclanirdi."""
    sub = build_subscription()
    assert sub == {
        "action": "subscribe",
        "subscriptions": [{"topic": "crypto_prices", "type": "update"}],
    }


# --- sembol eslemesi ----------------------------------------------------

def test_symbols_for_maps_asset_codes():
    assert symbols_for(["btc", "eth", "sol", "xrp"]) == [
        "btcusdt", "ethusdt", "solusdt", "xrpusdt"
    ]


def test_symbols_for_accepts_feed_symbols_and_drops_unknown():
    """Topic'te yalnizca alti sembol var; disindakiler abone edilmez."""
    assert symbols_for(["BTC", "dogeusdt", "matic", "ada"]) == ["btcusdt", "dogeusdt"]


# --- parse --------------------------------------------------------------

def test_parse_real_captured_message():
    ticks = parse_price_message(BTC_MSG)
    assert len(ticks) == 1
    t = ticks[0]
    assert t.symbol == "btcusdt"
    assert t.price == 77216.0
    # Bu akis Binance 1dk kapanislariyla birebir esiyor; marketler Chainlink
    # ile kapaniyor. "chainlink" yazmak arsivi yanlis etiketlerdi.
    assert t.source == "polymarket_rtds"
    # Fiyatin kendi zaman damgasi payload.timestamp (ms), zarfinki degil.
    assert t.ts.timestamp() == 1789068358.0
    assert t.ts.tzinfo is timezone.utc


def test_parse_prefers_full_accuracy_value_over_lossy_value():
    """value JSON'da yuvarlanmis geliyor; strike karsilastirmasi icin
    tam hassasiyetli string kullanilmali."""
    raw = json.dumps({"topic": "crypto_prices", "type": "update",
                      "payload": {"symbol": "btcusdt", "timestamp": 1789068358000,
                                  "full_accuracy_value": "77216.12345678",
                                  "value": 77216.12}})
    assert parse_price_message(raw)[0].price == 77216.12345678


def test_parse_falls_back_to_value_when_full_accuracy_missing():
    raw = json.dumps({"topic": "crypto_prices", "type": "update",
                      "payload": {"symbol": "ethusdt", "timestamp": 1789068358000,
                                  "value": 2500.5}})
    assert parse_price_message(raw)[0].price == 2500.5


def test_parse_accepts_top_level_list():
    raw = "[" + BTC_MSG + "," + XRP_MSG + "]"
    assert [t.symbol for t in parse_price_message(raw)] == ["btcusdt", "xrpusdt"]


def test_parse_ignores_non_update_type():
    """Abonelik yalnizca `update` istiyor; olasi snapshot/replay frame'leri
    bayat fiyatlari canliymis gibi arsive sokardi."""
    raw = json.dumps({"topic": "crypto_prices", "type": "snapshot",
                      "payload": {"symbol": "btcusdt", "timestamp": 1789068358000,
                                  "full_accuracy_value": "77216.00000000"}})
    assert parse_price_message(raw) == []


def test_parse_ignores_unrelated_topic():
    raw = json.dumps({"topic": "comments", "payload": {"body": "selam"}})
    assert parse_price_message(raw) == []


def test_parse_ignores_empty_first_frame():
    """Sunucu abonelikten hemen once bos bir frame yolluyor (canli gozlem)."""
    assert parse_price_message("") == []


def test_parse_never_raises_on_malformed():
    up = {"topic": "crypto_prices", "type": "update"}
    cases = [
        "bu json degil",
        json.dumps(up),
        json.dumps(up | {"payload": {"symbol": "btcusdt"}}),
        json.dumps(up | {"payload": {"symbol": "btcusdt",
                                     "timestamp": 1789068358000,
                                     "full_accuracy_value": "yok"}}),
        json.dumps(up | {"payload": ["liste"]}),
        json.dumps(up | {"payload": {"symbol": "btcusdt", "timestamp": "cok gec",
                                     "value": 1}}),
    ]
    for raw in cases:
        assert parse_price_message(raw) == [], raw


# --- stream -------------------------------------------------------------

class _FakeWS:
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


class _FakeConnect:
    """Sirayla verilen sonuclari uretir: _FakeWS ya da firlatilacak istisna."""

    def __init__(self, *results):
        self._results = list(results)
        self.urls = []

    def __call__(self, url, **kwargs):
        self.urls.append(url)
        result = self._results.pop(0) if self._results else OSError("bitti")
        if isinstance(result, Exception):
            raise result
        return result


def _install(monkeypatch, connect, delays=None):
    monkeypatch.setattr(rtds.websockets, "connect", connect)
    if delays is not None:
        async def fake_sleep(seconds):
            delays.append(seconds)
        monkeypatch.setattr(rtds.asyncio, "sleep", fake_sleep)


def _config():
    from polybot.core.config import load_config
    return load_config()


def _bounded(predicate, limit=20):
    """should_run'a ust sinir koyar: sonsuz donguye giren kod testi asmasin."""
    calls = []

    def should_run():
        calls.append(None)
        return len(calls) <= limit and predicate()

    return should_run


async def test_stream_sends_subscription_and_dispatches_wanted_symbols(monkeypatch):
    ws = _FakeWS([BTC_MSG, DOGE_MSG, XRP_MSG])
    _install(monkeypatch, _FakeConnect(ws))
    ticks = []

    await stream(_config(), ["btc", "xrp"], ticks.append,
                 should_run=lambda: bool(ws.messages))

    assert json.loads(ws.sent[0]) == build_subscription()
    # dogeusdt config disinda: arsive girmemeli
    assert [t.symbol for t in ticks] == ["btcusdt", "xrpusdt"]


async def test_stream_does_not_connect_without_known_symbols(monkeypatch):
    connect = _FakeConnect()
    _install(monkeypatch, connect)

    await stream(_config(), ["matic"], lambda t: None)

    assert connect.urls == []


async def test_stream_reconnects_with_exponential_backoff(monkeypatch):
    delays = []
    _install(monkeypatch, _FakeConnect(
        OSError("reddedildi"), OSError("reddedildi"), _FakeWS([BTC_MSG])), delays)
    ticks = []

    await stream(_config(), ["btc"], ticks.append, should_run=lambda: not ticks)

    assert delays == [1.0, 2.0]
    assert len(ticks) == 1


async def test_stream_backoff_resets_only_after_real_data(monkeypatch):
    """Baglanti kurulup veri gelmeden dusuyorsa geri cekilme buyumeye devam
    etmeli; aksi halde surekli kopan bir baglanti sicak dongude doner."""
    delays = []
    _install(monkeypatch, _FakeConnect(
        OSError("reddedildi"), _FakeWS([]), _FakeWS([BTC_MSG])), delays)
    ticks = []

    await stream(_config(), ["btc"], ticks.append, should_run=lambda: not ticks)

    assert delays == [1.0, 2.0]


async def test_stream_backoff_resets_after_a_tick(monkeypatch):
    delays = []
    _install(monkeypatch, _FakeConnect(
        OSError("reddedildi"), _FakeWS([BTC_MSG]), _FakeWS([XRP_MSG])), delays)
    ticks = []

    await stream(_config(), ["btc", "xrp"], ticks.append,
                 should_run=lambda: len(ticks) < 2)

    assert delays == [1.0, 1.0]


async def test_stream_propagates_cancellation(monkeypatch):
    """Gorev 10 gorevi iptal ettiginde stream yeniden baglanma dongusune
    dusmeden cikmali."""
    class _Hanging(_FakeWS):
        async def recv(self):
            await asyncio.Event().wait()

    _install(monkeypatch, _FakeConnect(_Hanging([])))
    task = asyncio.create_task(stream(_config(), ["btc"], lambda t: None))
    for _ in range(5):
        await asyncio.sleep(0)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert task.cancelled()


async def test_stream_survives_a_failing_sink_without_reconnecting(monkeypatch):
    """on_tick patlamasi (dolu disk, kapali DB) soket arizasi DEGIL.

    Yeniden baglanmak veriyi kurtarmaz; yalnizca "RTDS koptu" diye yaniltir
    ve geri cekilme 30sn'ye tirmanirken her tick kaybolur.
    """
    delays = []
    ws = _FakeWS([BTC_MSG, XRP_MSG])
    connect = _FakeConnect(ws)
    _install(monkeypatch, connect, delays)
    seen = []

    def sink(tick):
        seen.append(tick.symbol)
        if len(seen) == 1:
            raise RuntimeError("disk dolu")

    # Sinirli: hatali kod sonsuz yeniden baglanma dongusune giriyor, test
    # asilmak yerine duserek bunu gostermeli.
    await stream(_config(), ["btc", "xrp"], sink,
                 should_run=_bounded(lambda: bool(ws.messages)))

    assert seen == ["btcusdt", "xrpusdt"]   # ilki patladi, akis devam etti
    assert len(connect.urls) == 1           # yeniden baglanma yok
    assert delays == []                     # geri cekilme yok


async def test_an_open_but_silent_socket_is_dropped_and_reconnected(monkeypatch):
    """ACIK ama SUSMUS bir soket, kopmus bir soketten ayirt edilemezdi.

    2026-09-12 arsivinde olculdu: soket acik kaldi (sunucu ping'lere cevap
    veriyordu, `ping_interval` bu yuzden hic atesleyemedi) ama veri
    yollamayi birakti. Dort sembol birden sustu; en uzuni 6.990 saniye ve
    kosumun %30,4'u boyleydi. Akis ancak sunucu iki saatte bir baglantiyi
    kapattiginda geri geldi - yani "baglantim var" ile "veri aliyorum"
    tek duruma cokmustu ve kod SAKIN olani goruyordu.

    `recv` artik bir zaman asimiyla bekleniyor: sessizlik de bir kopus
    sayilir ve ayni yeniden baglanma yolundan gecer.
    """
    delays = []
    silent = _FakeWS([])

    async def hang():
        await asyncio.Event().wait()
    silent.recv = lambda: hang()
    fresh = _FakeWS([BTC_MSG])
    _install(monkeypatch, _FakeConnect(silent, fresh), delays)
    monkeypatch.setattr(rtds, "SILENCE_TIMEOUT_S", 0.01)
    ticks = []

    await stream(_config(), ["btc"], ticks.append,
                 should_run=_bounded(lambda: not ticks))

    assert [t.symbol for t in ticks] == ["btcusdt"]
    assert delays == [1.0]


async def test_silence_timeout_does_not_fire_while_data_flows(monkeypatch):
    """Zaman asimi HER mesajda yeniden baslar; akan bir soket kopmaz."""
    ws = _FakeWS([BTC_MSG, BTC_MSG, BTC_MSG])
    connect = _FakeConnect(ws)
    delays = []
    _install(monkeypatch, connect, delays)
    ticks = []

    await stream(_config(), ["btc"], ticks.append,
                 should_run=lambda: bool(ws.messages))

    assert len(ticks) == 3
    assert len(connect.urls) == 1
    assert delays == []


# --- yeniden baglanmalarin SAYILMASI ------------------------------------

async def test_silence_restart_is_counted_apart_from_a_connection_error(monkeypatch):
    """Watchdog'un hafiflettigi ariza SAYILMALI - ve kendi adiyla.

    Sessizlik yeniden baglanmasi, kopan bir baglantidan gelen yeniden
    baglanmadan BASKA bir arizadir: ilki "sunucu soketi acik tutup
    yayini kesti" (arsiv tick kaybeder, hicbir yerde hata gorunmez),
    ikincisi "ag/sunucu dustu". Tek sayaca indirilselerdi pano ikisini
    ayirt edemezdi - ve bu modulun butun mesele ettigi ayrim odur.
    """
    delays = []
    silent = _FakeWS([])

    async def hang():
        await asyncio.Event().wait()
    silent.recv = lambda: hang()
    _install(monkeypatch, _FakeConnect(
        OSError("reddedildi"), silent, _FakeWS([BTC_MSG])), delays)
    monkeypatch.setattr(rtds, "SILENCE_TIMEOUT_S", 0.01)
    ticks = []
    restarts = []

    await stream(_config(), ["btc"], ticks.append,
                 should_run=_bounded(lambda: not ticks),
                 on_restart=restarts.append)

    # Ilk sonuc `connect` asamasinda firlatiliyor: soket HIC acilmadi,
    # yani bu `RESTART_ERROR` ("kurulmus akis koptu") degil
    # `RESTART_CONNECT_ERROR`dur. Uc ayri ariza, uc ayri sayac.
    assert restarts == [rtds.RESTART_CONNECT_ERROR, rtds.RESTART_SILENCE]


async def test_a_failing_sink_is_not_counted_as_a_restart(monkeypatch):
    """`on_tick` patlamasi yeniden baglanma DEGILDIR; sayac da oyle demeli."""
    ws = _FakeWS([BTC_MSG, XRP_MSG])
    _install(monkeypatch, _FakeConnect(ws))
    restarts = []

    def sink(tick):
        raise RuntimeError("disk dolu")

    await stream(_config(), ["btc", "xrp"], sink,
                 should_run=_bounded(lambda: bool(ws.messages)),
                 on_restart=restarts.append)

    assert restarts == []


async def test_a_failing_restart_counter_does_not_kill_the_stream(monkeypatch):
    """Sayac patlarsa akis durmamali: olcu aracinin arizasi akisin arizasi degil."""
    delays = []
    _install(monkeypatch, _FakeConnect(
        OSError("reddedildi"), _FakeWS([BTC_MSG])), delays)
    ticks = []

    def boom(reason):
        raise RuntimeError("sayac bozuk")

    await stream(_config(), ["btc"], ticks.append,
                 should_run=_bounded(lambda: not ticks), on_restart=boom)

    assert [t.symbol for t in ticks] == ["btcusdt"]


async def test_a_handshake_that_never_completed_is_not_counted_as_silence(
        monkeypatch):
    """HIC KURULAMAMIS bir baglanti, "soket ACIK ama akis OLU" DEGILDIR.

    `websockets` 17.1 `open_timeout` asiminda `TimeoutError("timed out
    during opening handshake")` firlatiyor (asyncio/client.py:561-563) ve
    bu, `ws.recv()` sessizlik zaman asimiyla AYNI `except TimeoutError`
    dalina dusuyordu. Sonuc: DPI/DNS/TLS ile engellenmis, hic kurulamamis
    bir baglanti `rtds_restarts_silence`i artiriyor ve pano "Soket acik
    kalip yayin kesildiginde tek belirti budur" diye YANLIS TESHIS
    basiyordu.

    Bu proje Turkiye'den DPI arkasindan kosuyor: "hic baglanamadim"
    burada YAYGIN bir durum, nadir degil - ve kok nedeni adlandiracak
    TEK alet kendisi iki nedeni karistiriyordu.
    """
    delays = []
    _install(monkeypatch, _FakeConnect(
        TimeoutError("timed out during opening handshake"),
        _FakeWS([BTC_MSG])), delays)
    ticks = []
    restarts = []

    await stream(_config(), ["btc"], ticks.append,
                 should_run=_bounded(lambda: not ticks),
                 on_restart=restarts.append)

    assert restarts == [rtds.RESTART_CONNECT_TIMEOUT]
    assert rtds.RESTART_SILENCE not in restarts
    assert rtds.RESTART_ERROR not in restarts


async def test_a_refused_connection_is_counted_apart_from_a_broken_stream(
        monkeypatch):
    """KURULAMAYAN baglanti ile KOPAN akis ayri sayaclar.

    Ilki "hic baglanamadim" (DNS, TLS, reddedildi), ikincisi "baglandim,
    veri aldim, sonra koptu". Tek kovaya atilsalardi acik kalem "RTDS
    sessizliginin KOK NEDENI bilinmiyor" hicbir zaman kapanamazdi.
    """
    delays = []
    _install(monkeypatch, _FakeConnect(
        OSError("reddedildi"),          # acilis: hic kurulamadi
        _FakeWS([BTC_MSG]),             # kuruldu, tick geldi, sonra koptu
        _FakeWS([XRP_MSG])), delays)
    ticks = []
    restarts = []

    await stream(_config(), ["btc", "xrp"], ticks.append,
                 should_run=_bounded(lambda: len(ticks) < 2),
                 on_restart=restarts.append)

    assert restarts == [rtds.RESTART_CONNECT_ERROR, rtds.RESTART_ERROR]


async def test_the_handshake_timeout_log_does_not_blame_the_stream(
        monkeypatch, caplog):
    """Insanin OKUDUGU surum de ayirmali, yalnizca sayac degil.

    Olculen hal: `RESTART REASONS: ['silence']` ve log satiri "RTDS 60
    saniyedir tek mesaj getirmedi: soket ACIK ama akis OLU". Ikisi de
    hic acilmamis bir soket icin yaziliyordu.
    """
    delays = []
    _install(monkeypatch, _FakeConnect(
        TimeoutError("timed out during opening handshake"),
        _FakeWS([BTC_MSG])), delays)
    ticks = []

    with caplog.at_level("WARNING", logger="polybot.feed.rtds"):
        await stream(_config(), ["btc"], ticks.append,
                     should_run=_bounded(lambda: not ticks))

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "akis OLU" not in text, "hic acilmamis soket icin akis suclanamaz"
    assert "el sikismasi" in text or "kurulamadi" in text
