"""Arayuz icin FastAPI backend.

Bu faz ARSIVLEME fazidir: emir gonderen kod yoktur, bu sunucu da arsivi
yalnizca OKUR. Tek yazma kolu toplayicinindir.

Kullanicidan gelen her deger (`symbol`, `token_id`, `limit`) parametreli
sorguyla baglanir; SQL metnine string olarak gomulmez. Sunucu localhost'a
bagli olsa bile enjeksiyona acik sorgu kod tabaninda birakilmaz.
"""
import asyncio
import bisect
import json
import logging
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from polybot.api.readonly import ArchiveUnavailable, ReadOnlyArchive
from polybot.core.clock import utc_now
from polybot.core.config import load_config
from polybot.core.types import Market
from polybot.pricing.conventions import StrikeConvention
from polybot.pricing.fair_value import (
    DEFAULT_MAX_OBSERVED_GAP_RATIO,
    fair_value_from_inputs,
    load_inputs,
)
from polybot.pricing.vol import EwmaVolModel
from polybot.research.calibration import (
    DEFAULT_MAX_BOOK_STALENESS_S,
    DEFAULT_VOL_HALFLIFE_S,
    DEFAULT_VOL_LOOKBACK_S,
    ExcludeReason,
    ResearchConfig,
    brier_score,
    collect_observations,
    quote_from_snapshot,
    reliability_curve,
)
from polybot.research.proof_gate import REQUIRED_MARKETS

log = logging.getLogger(__name__)

# Vite gelistirme sunucusu (5173) ve `vite preview` (4173).
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173",
               "http://localhost:4173", "http://127.0.0.1:4173"]
# Canli durumun WS'ten itilme araligi. Sayaclar 1 Hz kadansla artiyor;
# daha sik itmek arsivi bosuna tarar.
LIVE_PUSH_INTERVAL_S = 2.0
MARKET_LIMIT = 200

# Fair value izgarasi. 60 nokta 15 dakikalik bir marketi ~16 saniyede bir
# ornekler; daha siki bir izgara ayni tick'leri tekrar tekrar okur ve
# grafikte gorunur bir sey degistirmez.
DEFAULT_POINTS = 60
MAX_POINTS = 240
# Guvenilirlik egrisinin kova sayisi.
DEFAULT_BINS = 10

# `twap_lookback_s` LISTEDE, cunku `twap_window_s` IKI bambaska
# gercekligi tek alanda tasiyor: marketin KENDI yayinladigi pencere ile
# `clock.twap_window_for` sabit tablosundan gelen VARSAYIM. Ayrimi
# yalnizca `twap_lookback_s` (None => varsayim) tasiyor ve panoya hic
# cikmiyordu - yani kullanici bir marketin fiyatinin varsayima
# dayandigini goremiyordu.
_MARKET_COLS = ["market_id", "slug", "asset", "horizon_s", "range_start",
                "range_end", "twap_window_s", "twap_lookback_s",
                "token_up", "token_down"]
_TRADE_COLS = ["ts", "token_id", "price", "size", "side", "fee_rate_bps"]

# `Market` kurmak icin gereken AMA disari verilmeyen sutunlar.
_MARKET_EXTRA_COLS = ["resolution_source"]

# `markets` tablosunun TAM satiri. SELECT LISTESI SUTUN ADI LISTESINDEN
# URETILIR, elle yazilmaz.
#
# OLCULEN KUSUR: iki liste elle senkronlaniyordu ve AYRISTILAR - adlar
# `twap_lookback_s`i token'lardan ONCE, SELECT onu token'lardan SONRA
# sayiyordu. `zip(adlar, satir)` iki farkli sirayi esledi ve uc alan
# kaydi: `/api/fairvalue` yanitinin `market` blogunda `twap_lookback_s`
# bir token id'si tasidi - yani HER ZAMAN truthy, ASLA null.
#
# ZARARIN GERCEGI - bir donem burada YANLIS yaziliydi. Kayma
# `/api/markets`i ETKILEMEDI: o ucun SELECT'i bu dosyada her zaman
# `_MARKET_COLS`tan turuyordu (bkz. `markets()`), yani hic kaymadi.
# Panonun "pencere VARSAYIM" uyarisi da (`App.jsx` `twapNote`,
# `MarketList.jsx`) o uctan gelen satiri okuyor - yani uyari hep
# calisti ve "bastirilmis bir uyari" ANLATISI YANLISTI.
#
# Kayan sey, HICBIR YUZEYIN OKUMADIGI yayinlanmis bir blogdu: kusur
# uzun sure fark edilmedi cunku yanlis degeri kimse gormuyordu. Alan
# kapsama kurali (`feed_status` alanlari icin zorlanan "ya oku ya
# silme") API yanit alanlari icin YOKTU; bu yuzden blok simdi
# `FairValue.jsx`te GERCEKTEN OKUNUYOR ve kural
# `tests/api/test_fairvalue.py`te bir testle kuruldu.
#
# ELLE SENKRON TUTMAK COZUM DEGIL: ayni kusuru davet eder. Tek kaynak
# `_MARKET_ROW_COLS`tur; SQL ondan turer ve satir ADLARIYLA cozulur
# (`_market_row`), yani sira DEGISSE BILE iki uc ayni alani ayni ada
# baglar.
_MARKET_ROW_COLS = [*_MARKET_COLS, *_MARKET_EXTRA_COLS]
_MARKET_ROW_SQL = (
    f"SELECT {', '.join(_MARKET_ROW_COLS)} "
    "FROM markets WHERE market_id = ?"
)

# `fair_value._skip`in log satirinin ON EKI. Bagimlilik uzak ve bilerek
# test ediliyor (bkz. tests/api/test_fairvalue.py): bicim degisirse sebep
# yakalanamaz ve her atlama adsiz kalirdi.
_SKIP_PREFIX = "fair value uretilmedi"
# Sebep YAKALANAMADIGINDA kullanilan etiket. `calibration` ayni durumda
# ayni adi kullaniyor: "atlandi ama nedenini okuyamadik" ayri bir haldir
# ve sessizce bir baska sebebin uzerine yazilmamali.
_UNNAMED_SKIP = str(ExcludeReason.NO_FAIR_VALUE)

# YALNIZCA kalibrasyon olcumleri sirayla kosar. `calibration`in kendi
# sebep yakalayicisi is parcacigina bakmiyor, yani iki es zamanli olcum
# birbirinin sebebini sayardi. Fair value bu kilidi ALMAZ: o yol kendi
# kayitlarini `_ReasonCapture` ile kaynaginda durduruyor, ve kilidi
# paylassaydi 5 saniyelik her yoklama, butun arsivi tarayan bir olcumun
# arkasinda kuyruga girerdi - pano donmus gorunurken toplayici gayet
# saglikli olurdu.
_CALIBRATION_LOCK = threading.Lock()


def _iso(value):
    """TIMESTAMPTZ degerini tarayicinin `Date` ile dogrudan okuyabildigi
    UTC bicimine cevirir. `+00:00` yerine `Z`: ikisi de gecerli, ama `Z`
    her yerde UTC olarak okunur."""
    if not isinstance(value, datetime):
        return value
    return value.isoformat().replace("+00:00", "Z")


class _ReasonCapture(logging.Filter):
    """`fair_value`'nun `reason=` etiketini bu is parcacigindan yakalar.

    HANDLER DEGIL FILTRE, VE BU FARK ONEMLI. Logger'a takilan bir filtre
    `callHandlers`tan ONCE kosar ve `False` dondurerek kaydi BUTUN
    handler'lardan geri cevirebilir. Ikisi birden gerekiyordu:

    1. IS PARCACIGI SUZGECI - endpoint'ler senkron `def`, yani her istek
       havuzda AYRI bir is parcacigindadir. Suzgec olmasa iki es zamanli
       istek birbirinin sebebini okurdu ve bir marketin "sparse_window"u
       otekinin grafiginde gorunurdu.
    2. KENDI KAYITLARINI GERI CEVIRMEK - `calibration.observations_for`
       kendi yakalayicisini AYNI logger'a takiyor ve o yakalayici is
       parcacigina BAKMIYOR. Bu endpoint'in urettigi bir "sparse_window",
       es zamanli kosan bir kalibrasyon olcumunun `excluded` sayacina
       duserdi: iki bambaska ariza tek satirda toplanir, toplamlar dogru
       kalir, AYRIM kaybolur. Kaydi burada durdurmak bu sizintiyi
       kaynaginda keser - ve kilit gerekmez.

       ALTERNATIF DAHA TEMIZDI ama baska bir ajanin dosyasinda:
       `calibration._FairValueReasons` da `record.thread` suzgecini
       kullansaydi kimsenin kimseden bir sey calmasi mumkun olmazdi.
       Bkz. rapor.

    Kaydin bastirilmasi ayrica istenen bir sey: pano bu endpoint'i 5
    saniyede bir cagiriyor ve her cagri 60 ani fiyatliyor; atlanan her an
    icin bir WARNING satiri, toplayicinin gunlugunu bogardi. `calibration`
    ayni sebeple `propagate`i kapatiyor.
    """

    def __init__(self) -> None:
        super().__init__()
        self._thread = threading.get_ident()
        self._log = logging.getLogger("polybot.pricing.fair_value")
        self._previous_level: int | None = None
        self.reason: str | None = None

    def __enter__(self) -> "_ReasonCapture":
        # Kuresel log ayarindan bagimsiz: kok logger ERROR'a alinmissa
        # `_skip` kaydi HIC olusmaz ve her atlama tek bir adsiz kovaya
        # duserdi - gurultuyu kismak icin yazilmis bir satir, sebepleri
        # yok ederdi. Seviye YALNIZCA gerekiyorsa oynaniyor: iki es
        # zamanli `_ReasonCapture` arasinda bu kosul dogru davraniyor -
        # ikincisi etkin seviyeyi zaten WARNING gorup hic dokunmaz, geri
        # koyma yalnizca birincinin isi olur.
        #
        # AMA KAPSAMADIGI BIR HAL VAR, adiyla: `calibration`
        # (`_observations_for`) ayni logger'i KOSULSUZ set/restore
        # ediyor. Su sira mumkundur ve seviyeyi dusurur:
        #   1. kok logger WARNING'in USTUNDE (tek kosul; bu olmadan
        #      asagidaki `if` zaten calismaz),
        #   2. bir fairvalue istegi girer  -> _previous_level=NOTSET,
        #      seviye WARNING,
        #   3. `calibration` baslar        -> previous_level=WARNING,
        #      seviye WARNING,
        #   4. istek CIKAR                 -> seviye NOTSET'e doner,
        #   5. olcumun kalan marketlerinde `_skip` kaydi hic olusmaz;
        #      butun sebepler adsiz `no_fair_value` kovasina coker.
        # Bu `if`i kosulsuz yapmak bunu COZMEZ (4. adim yine ayni yere
        # doner); cozum, docstring'in isaret ettigi gibi `calibration`in
        # da `record.thread` suzgecine gecmesidir. Bugun sevk edilen
        # hicbir giris noktasi 1. kosulu saglamiyor: `proof_gate.main`
        # ERROR ama API sunmuyor, toplayici INFO, ayrik fabrika WARNING.
        if self._log.getEffectiveLevel() > logging.WARNING:
            self._previous_level = self._log.level
            self._log.setLevel(logging.WARNING)
        self._log.addFilter(self)
        return self

    def __exit__(self, *exc) -> None:
        self._log.removeFilter(self)
        if self._previous_level is not None:
            self._log.setLevel(self._previous_level)

    def filter(self, record: logging.LogRecord) -> bool:
        if record.thread != self._thread:
            return True
        if str(record.msg).startswith(_SKIP_PREFIX) and record.args:
            self.reason = str(record.args[0])
        return False

    def take(self) -> str | None:
        reason, self.reason = self.reason, None
        return reason


def _market_row(row) -> dict:
    """`_MARKET_ROW_SQL` satirini ADLARLA cozer.

    Konum yerine ad: sutun sirasi degistiginde sessizce baska bir alani
    okumak yerine, tek kaynak olan `_MARKET_ROW_COLS` her iki ucu de
    ayni ada baglar.
    """
    if len(row) != len(_MARKET_ROW_COLS):
        # Sessiz kalmaz: kisa bir satir `zip` ile sessizce KIRPILIR ve
        # eksik alan "yok" degil "hic sorulmamis" gibi gorunurdu.
        raise ValueError(
            f"markets satiri {len(_MARKET_ROW_COLS)} sutun bekliyordu, "
            f"{len(row)} geldi")
    return dict(zip(_MARKET_ROW_COLS, row))


def _market_from_row(row) -> Market:
    values = _market_row(row)
    return Market(
        market_id=values["market_id"], slug=values["slug"],
        asset=values["asset"], horizon_s=values["horizon_s"],
        range_start=values["range_start"], range_end=values["range_end"],
        twap_window_s=values["twap_window_s"],
        token_up=values["token_up"], token_down=values["token_down"],
        twap_lookback_s=values["twap_lookback_s"],
        resolution_source=values["resolution_source"] or "",
    )


def _grid(start: datetime, end: datetime, points: int) -> list[datetime]:
    """`[start, end]` araliginda esit aralikli `points` an.

    Esit aralik bilincli: arayuz noktalari bir serit halinde yan yana
    diziyor ve esit genislikteki her hucre esit SUREYI temsil ediyor.
    Duzensiz bir izgarada o serit sessizce yaniltici olurdu.
    """
    span = (end - start).total_seconds()
    if points < 2 or span <= 0.0:
        return [start]
    step = span / (points - 1)
    return [start + timedelta(seconds=step * i) for i in range(points)]


def _book_series(archive, token_id: str, lo: datetime, hi: datetime):
    """Token'in [lo, hi] araligindaki defter ustleri + ilk goruntu ani.

    `first_ts` "bu token'i hic gorduk mu" sorusunun cevabidir ve
    `no_book` ile `stale_book`u ayirmak icin gerekli: defter HIC yoktu
    ile defter vardi ve AKIS DURDU bambaska arizalardir (birincisi
    kesiften, ikincisi baglantidan gelir).
    """
    rows = archive.query_params(
        "SELECT ts, side, price, size FROM books "
        "WHERE token_id = ? AND ts >= ? AND ts <= ? ORDER BY ts",
        [token_id, lo, hi],
    )
    snapshots: dict[datetime, tuple[list[float], list[float]]] = {}
    for ts, side, price, size in rows:
        bids, asks = snapshots.setdefault(ts, ([], []))
        if float(size) <= 0.0:
            continue
        (bids if side == "bid" else asks).append(float(price))
    first = archive.query_params(
        "SELECT min(ts) FROM books WHERE token_id = ?", [token_id])
    first_ts = first[0][0] if first else None
    stamps = sorted(snapshots)
    return stamps, snapshots, first_ts


def _top_at(stamps, snapshots, first_ts, at: datetime, staleness_s: float):
    """`at` anindaki kotasyon: `((bid, ask), yas, sides)` ya da `(None, yas, SEBEP)`.

    KURAL KANIT KAPISININKININ AYNISI ve ayni fonksiyondan geliyor
    (`calibration.quote_from_snapshot`): bayatlik penceresi ARANIR,
    penceredeki en yeni IKI TARAFLI goruntu kullanilir, o da yoksa en
    yeni goruntunun eksik tarafi izgarada IMKANSIZ mi diye bakilir. Iki
    yuzeyin ayni veriye farkli cevap vermesi - kapinin olctugu bir market
    icin panonun "kotasyon yok" demesi - bu projenin tekrar tekrar
    bulunan defekt seklinin ta kendisi olurdu.
    """
    idx = bisect.bisect_right(stamps, at) - 1
    if idx < 0:
        # Cekilen pencerede bu andan once goruntu yok. IKI AYRI ARIZA:
        # token'in daha ESKI defterleri varsa akis durmustur (stale_book),
        # hic yoksa toplayici o token'i hic gormemistir (no_book). Ayni
        # kovaya atilsalardi "kesif calismiyor" ile "baglanti oldu" tek
        # satirda toplanirdi - ve ikisi farkli insanlarin isi.
        if first_ts is not None and first_ts <= at:
            return None, None, None, str(ExcludeReason.STALE_BOOK)
        return None, None, None, str(ExcludeReason.NO_BOOK)
    newest_age_s = (at - stamps[idx]).total_seconds()
    if newest_age_s > staleness_s:
        return None, newest_age_s, None, str(ExcludeReason.STALE_BOOK)
    # Pencereyi YENIDEN ESKIYE ara; ilk iki tarafli goruntu kazanir.
    for i in range(idx, -1, -1):
        ts = stamps[i]
        age_s = (at - ts).total_seconds()
        if age_s > staleness_s:
            break
        bids, asks = snapshots[ts]
        if not bids or not asks:
            continue
        quote = quote_from_snapshot(bids, asks)
        if isinstance(quote, str):
            # Capraz defter ARAMAYI BITIRIR: daha eskisine gecmek bir
            # sema/feed arizasini sessizce atlamak olurdu.
            return None, age_s, None, quote
        bid, ask, sides = quote
        return (bid, ask), age_s, sides, None
    # Iki tarafli goruntu yok: eksik taraf GELMEDI mi, IMKANSIZ mi?
    # Kapiyla ayni ASIMETRI ve ayni sebeple: izgara kenari cikarimi
    # yokluktan hukum verdigi icin yalnizca EN YENI goruntude gecerlidir.
    # Gerekcenin tamami `calibration._book_top` icinde.
    bids, asks = snapshots[stamps[idx]]
    quote = quote_from_snapshot(bids, asks)
    if isinstance(quote, str):
        return None, newest_age_s, None, quote
    bid, ask, sides = quote
    return (bid, ask), newest_age_s, sides, None


def _implied_prob_up(top: tuple[float, float], side: str) -> tuple[float, float]:
    """Defter ustunu MODELIN EKSENINE, yani ima edilen P(yukari)'ya cevirir.

    MODEL YALNIZCA P(YUKARI) URETIYOR. Asagi token'in kotasyonu ham
    haliyle o sayinin yaninda duramaz: adil fiyatlanmis bir markette
    P(up)=0.60 iken asagi tarafin ortasi 0.40'tir ve `0.60 - 0.40`
    OLMAYAN yirmi puanlik bir avantaj bildirir - hem de tam olarak bu
    projenin olcmek icin var oldugu sayinin yerinde. Sorgu parametresiyle
    uydurulabilen bir "iddia", hic iddia olmamasindan kotudur.

    Cevrim ALIS ILE SATISI YER DEGISTIRIR - ve bu yuzden `ask` donusun
    `bid` ucuna gider: asagi token'ini SATIS'indan (0.40) ALABILMEK,
    yukariyi 0.60'tan SATABILMEK demektir; yani asaginin ask'i
    yukarinin bid'idir. Donus `(1 - ask, 1 - bid)` tam olarak budur.
    Sadece ortayi tumlemek, bir satiri kendi icinde tutarsiz birakirdi
    (orta yukari olceginde, uclar asagi olceginde).
    """
    bid, ask = top
    if side == "up":
        return bid, ask
    return 1.0 - ask, 1.0 - bid


def create_app(archive, status=None, *,
               required_markets: int = REQUIRED_MARKETS) -> FastAPI:
    """`archive`: `query` ve `query_params` sunan salt-okunur bir arsiv.

    `required_markets`: kalibrasyon egrisinin cizilmesi icin gereken en az
    tamamlanmis market sayisi (kanit kapisinin 2. sarti). HTTP'den
    DEGISTIRILEMEZ ve bilerek oyle: esigi istemcinin indirebilmesi, kapiyi
    "gecir" dugmesi olan bir kapi yapardi. Testler dusuk bir esikle uygulama
    kurup egri yolunu sinar.

    `status`: toplayicinin canli durumunu donduren cagrilabilir (bkz.
    `Collector.feed_status`). Arsiv sayaclari tek basina yaniltici: bir token
    tamamen sussa bile `last_book_ts` butun token'larin MAX'i oldugu icin taze
    kalir, ve tampon sinirinda KALICI olarak dusurulen satirlar arsivde hicbir
    iz birakmaz. Ikisi de yalnizca toplayici surecinde bilinir; API ayri bir
    surecte kosuyorsa (`app_factory`) bu alan `null` doner.
    """
    if required_markets < 1:
        # Sifir esik, sifir gozlemle "gecti" diyen bir kapidir.
        raise ValueError(f"required_markets en az 1 olmali: {required_markets}")
    app = FastAPI(title="Polybot", description="Arsiv gorunumu (salt okunur)")
    app.state.archive = archive
    app.add_middleware(
        CORSMiddleware, allow_origins=DEV_ORIGINS,
        allow_methods=["GET"], allow_headers=["*"],
    )

    def _rows(sql: str, params: list | None = None) -> list[tuple]:
        """Arsiv kilitliyse 503; BOS LISTE DONMEZ.

        Eski hal `ArchiveUnavailable`i yutup `[]` donuyordu ve
        `/api/markets` bos kaliyordu. Panonun cumlesi o bosluga
        bakarak "Henuz market arsivlenmedi. Toplayici ilk kesif turunu
        tamamlayinca buraya duser." oluyordu: arsiv kilitliyken
        SPESIFIK, SAKIN ve YANLIS. Ustelik baslik ayni anda "arsiv
        kilitli" diyordu - IKI PANEL BIRBIRINI YALANLIYORDU.

        `/api/health` bu ayrimi (`ok:false` + `detail`) bastan beri
        yapiyordu; tekil uclar yapmiyordu. 503, ayni dosyayi okuyan
        diger uclarin (`/api/fairvalue`, `/api/calibration`) zaten
        kullandigi kod - dort ucun ayni olaya ayni cevabi vermesi, iki
        panelin celismemesinin on kosulu.
        """
        try:
            if params is None:
                return archive.query(sql)
            return archive.query_params(sql, params)
        except ArchiveUnavailable as exc:
            raise HTTPException(503, detail=str(exc)) from exc

    def _collector_status():
        """Toplayici durumu; yoksa ya da patlarsa None - saglik yaniti hep doner."""
        if status is None:
            return None
        try:
            return status()
        except Exception:
            log.exception("toplayici durumu okunamadi")
            return None

    def _health() -> dict:
        try:
            counts = archive.query(
                "SELECT (SELECT count(*) FROM markets), "
                "(SELECT count(*) FROM prices), "
                "(SELECT count(*) FROM books), "
                "(SELECT count(*) FROM trades), "
                "(SELECT max(ts) FROM prices), "
                "(SELECT max(ts) FROM books), "
                "(SELECT max(ts) FROM trades)"
            )[0]
        except ArchiveUnavailable as exc:
            # Toplayici dosyayi yazarak tutuyor olabilir. Sifir satir
            # gostermek "toplayici olmus" gibi okunurdu; durumu acikca soyle.
            return {"ok": False, "detail": str(exc), "markets": None,
                    "prices": None, "books": None, "trades": None,
                    "last_price_ts": None, "last_book_ts": None,
                    "last_trade_ts": None,
                    # Arsiv okunamiyorken bile toplayici durumu bilinir - ve
                    # dusen satirlarin tam da o sirada onemi vardir.
                    "collector": _collector_status()}
        return {
            "ok": True,
            "markets": counts[0], "prices": counts[1],
            "books": counts[2], "trades": counts[3],
            "last_price_ts": _iso(counts[4]),
            "last_book_ts": _iso(counts[5]),
            "last_trade_ts": _iso(counts[6]),
            "collector": _collector_status(),
        }

    @app.get("/api/health")
    def health():
        """Toplayici hala arsivliyor mu? Sayaclar ve son kayit zamanlari."""
        return _health()

    @app.get("/api/markets")
    def markets(limit: int = Query(MARKET_LIMIT, ge=1, le=1000)):
        rows = _rows(
            f"SELECT {', '.join(_MARKET_COLS)} FROM markets "
            "ORDER BY range_end DESC LIMIT ?", [limit],
        )
        return [
            {c: _iso(v) for c, v in zip(_MARKET_COLS, r)}
            for r in rows
        ]

    @app.get("/api/prices")
    def prices(symbol: str = "btcusdt", limit: int = Query(300, ge=1, le=5000)):
        """Grafik icin fiyat serisi. En yeni `limit` tick secilir, artan
        zamanda dondurulur - grafik kutuphaneleri sirali seri bekler."""
        rows = _rows(
            "SELECT ts, price FROM prices WHERE symbol = ? "
            "ORDER BY ts DESC LIMIT ?", [symbol, limit],
        )
        return [{"ts": _iso(r[0]), "price": r[1]} for r in reversed(rows)]

    @app.get("/api/book/{token_id}")
    def book(token_id: str):
        """Token'in EN SON defter anligi.

        `seq` bu arsivde kaynagin milisaniye zaman damgasini tasir, artan bir
        sira numarasini degil. Defter degismeden 1 Hz ile iki kez orneklenirse
        iki farkli `ts` ayni `seq` ile yazilir; `seq = max(seq)` o zaman birden
        cok ornekleme anini birden dondurup defteri ikiye katlar. Secim bu
        yuzden `ts` uzerinden yapilir.
        """
        rows = _rows(
            "SELECT side, price, size, ts FROM books WHERE token_id = ? "
            "AND ts = (SELECT max(ts) FROM books WHERE token_id = ?)",
            [token_id, token_id],
        )
        out: dict = {"bids": [], "asks": [], "ts": None}
        for side, price, size, ts in rows:
            out["bids" if side == "bid" else "asks"].append(
                {"price": price, "size": size})
            out["ts"] = _iso(ts)
        out["bids"].sort(key=lambda x: -x["price"])   # en iyi alis once
        out["asks"].sort(key=lambda x: x["price"])    # en iyi satis once
        return out

    @app.get("/api/trades")
    def trades(token_id: str | None = None,
               limit: int = Query(100, ge=1, le=2000)):
        if token_id is None:
            rows = _rows(
                f"SELECT {', '.join(_TRADE_COLS)} FROM trades "
                "ORDER BY ts DESC LIMIT ?", [limit])
        else:
            rows = _rows(
                f"SELECT {', '.join(_TRADE_COLS)} FROM trades "
                "WHERE token_id = ? ORDER BY ts DESC LIMIT ?", [token_id, limit])
        return [{c: _iso(v) for c, v in zip(_TRADE_COLS, r)} for r in rows]

    @app.get("/api/fairvalue/{market_id}")
    def fairvalue(
        market_id: str,
        convention: StrikeConvention = Query(...),
        side: Literal["up", "down"] = "up",
        points: int = Query(DEFAULT_POINTS, ge=2, le=MAX_POINTS),
    ):
        """Modelin `prob_up`'i ile piyasanin orta fiyati AYNI zaman izgarasinda.

        ARADAKI FARK BU PROJENIN TUM IDDIASIDIR, bu yuzden ikisi tek
        yanitta ve tek eksende doner; ayri cagrilarda gelseydi arayuz
        onlari hizalamak zorunda kalir ve hizalama hatasi "fark" gibi
        gorunurdu.

        FIYATLANAMAYAN AN, FIYATLANMIS BIR AN GIBI GORUNMEZ. Her nokta ya
        bir `prob_up` ya da bir `model_skipped` sebebi tasir; ucuncu bir
        hal yok. Sebepsiz bir bosluk grafikte "degisim olmadi" ile ayni
        sekle burunurdu.

        `convention` ZORUNLU: iki okuma iki AYRI strike ve iki AYRI fiyat
        uretir (bkz. `pricing.conventions`). Sessiz bir varsayilan,
        hangisinin cizildigi sorusuna kodda gizli bir cevap verirdi - ve
        grafigi okuyan insan hangisine baktigini bilemezdi.
        """
        try:
            rows = archive.query_params(_MARKET_ROW_SQL, [market_id])
        except ArchiveUnavailable as exc:
            raise HTTPException(503, detail=str(exc)) from exc
        if not rows:
            raise HTTPException(404, detail=f"market yok: {market_id}")
        if len(rows) > 1:
            # Ayni market_id iki satirda: hangi araligin dogru oldugunu
            # SECMEK, secim yanlissa o marketin butun fiyatlarini bozar.
            raise HTTPException(
                409, detail=f"duplicate_market_id: {market_id}")
        row_values = _market_row(rows[0])
        market = _market_from_row(rows[0])
        token_id = market.token_up if side == "up" else market.token_down
        window_s = float(market.twap_window_s or 0)

        # Izgara, TWAP penceresi kadar ONCE baslar: strike tam orada
        # olusur (TWAP_AT_OPEN o araligin ortalamasidir) ve model henuz
        # fiyat veremezken piyasanin kotasyonu coktan vardir. O fark
        # gizlenecek bir eksiklik degil, gosterilecek bir olgu.
        grid_start = market.range_start - timedelta(seconds=window_s)
        grid_end = min(utc_now(), market.range_end)
        head = {
            # ADLARLA, konumla DEGIL - ve yalnizca YAYINLANAN sutunlar.
            # `/api/markets` ile AYNI alan kumesi, AYNI adlarla.
            "market": {c: _iso(row_values[c]) for c in _MARKET_COLS},
            "convention": convention.value,
            "side": side,
            "token_id": token_id,
            "vol_halflife_s": DEFAULT_VOL_HALFLIFE_S,
            "vol_lookback_s": DEFAULT_VOL_LOOKBACK_S,
            "book_staleness_s": DEFAULT_MAX_BOOK_STALENESS_S,
            "twap_window_s": market.twap_window_s,
            # Kapsama esigi: bir noktanin `observed_max_gap_s`i bunu
            # asarsa fiyat URETILMEZ. Arayuz "kil payi gecmis" bir
            # noktayi ancak esigi gorurse boyle gosterebilir.
            "gap_limit_s": window_s * DEFAULT_MAX_OBSERVED_GAP_RATIO,
            # `bid`/`ask`/`mid` HANGI OLCEKTE: model P(yukari) uretiyor ve
            # asagi token'in kotasyonu o eksene `1 - fiyat` ile cevriliyor
            # (bkz. `_implied_prob_up`). Cevrimin yapildigi yanitta
            # YAZILI olmasi sart - okuyan, ham defteri gordugunu saniyorsa
            # ayni sayiyi iki kez sayar.
            "quote_basis": "token_up" if side == "up" else "1 - token_down",
        }
        if grid_end <= grid_start:
            # Aralik daha strike penceresine bile girmemis. Bos bir seri
            # dondurmek "bu markette hicbir sey olmadi" gibi okunurdu.
            return {**head, "points": [], "sampled": 0, "priced": 0,
                    "quoted": 0, "model_skipped": {}, "market_skipped": {},
                    "detail": "aralik henuz acilmadi"}

        # SANIYEDEN SIK ORNEKLEME YOK. Grafik saniye cozunurlugunde
        # calisiyor ve ayni saniyeye dusen iki nokta orada BIRLESIR; birinin
        # atlanmis otekinin fiyatlanmis oldugu bir cift, sessizce tek bir
        # noktaya inerdi. Izgara kisa oldugunda (henuz acilmamis market)
        # nokta sayisi bu yuzden asagi cekilir - seride gorunmeyen bir
        # ornek uretmektense az ornek uretmek dogru.
        span_s = (grid_end - grid_start).total_seconds()
        grid = _grid(grid_start, grid_end, min(points, int(span_s) + 1))
        try:
            stamps, snapshots, first_book_ts = _book_series(
                archive, token_id,
                grid_start - timedelta(seconds=DEFAULT_MAX_BOOK_STALENESS_S),
                grid_end)
        except ArchiveUnavailable as exc:
            raise HTTPException(503, detail=str(exc)) from exc

        vol_model = EwmaVolModel(halflife_s=DEFAULT_VOL_HALFLIFE_S)
        model_skipped: dict[str, int] = {}
        market_skipped: dict[str, int] = {}
        out: list[dict] = []
        with _ReasonCapture() as capture:
            # YAKALAYICI `load_inputs`TAN ONCE TAKILI. O da kendi
            # sebebini logluyor (`before_open`, `bad_window`) ve donguden
            # once kosuyor; sonradan takilsaydi sebebin BILINDIGI durumda
            # butun noktalar adsiz bir "atlandi"ya duserdi.
            #
            # TICK'LER TEK SORGUDA. `vol_lookback_s` burada izgara suresi
            # kadar GENISLETILIYOR: `load_inputs` alt siniri `at`e gore
            # kurar ve izgaranin ILK noktasinin vol penceresi son noktanin
            # penceresinden tam o kadar geride baslar. Genisletme yalnizca
            # SORGUNUN alt sinirini etkiler; hesap asagida gercek
            # `vol_lookback_s` ile yapilir. (Bakis-ilerisi yok: ust sinir
            # yine `at`, ve `fair_value_from_inputs` strike disindaki her
            # dali `t.ts <= at` ile suzuyor.)
            try:
                inputs = load_inputs(
                    archive, market, grid_end, convention,
                    vol_lookback_s=DEFAULT_VOL_LOOKBACK_S + span_s)
            except ArchiveUnavailable as exc:
                raise HTTPException(503, detail=str(exc)) from exc
            load_reason = None if inputs is not None else (
                capture.take() or _UNNAMED_SKIP)

            for at in grid:
                capture.take()
                fair = None
                if inputs is not None:
                    fair = fair_value_from_inputs(
                        replace(inputs, at=at,
                                vol_lookback_s=DEFAULT_VOL_LOOKBACK_S),
                        vol_model)
                if fair is not None:
                    reason = None
                elif inputs is None:
                    # Girdi HIC toplanamadi: sebep market duzeyinde ve
                    # her nokta icin ayni. Noktalari adsiz birakmak,
                    # bilinen tek sebebi silmek olurdu.
                    reason = load_reason
                else:
                    reason = capture.take() or _UNNAMED_SKIP
                top, age_s, book_sides, book_reason = _top_at(
                    stamps, snapshots, first_book_ts, at,
                    DEFAULT_MAX_BOOK_STALENESS_S)
                if reason:
                    model_skipped[reason] = model_skipped.get(reason, 0) + 1
                if book_reason:
                    market_skipped[book_reason] = (
                        market_skipped.get(book_reason, 0) + 1)
                # MODELIN EKSENINE CEVRILMIS kotasyon. Ham asagi token'i
                # `prob_up`in yaninda durursa olmayan bir avantaj bildirir.
                quote = None if top is None else _implied_prob_up(top, side)
                mid = None if quote is None else (quote[0] + quote[1]) / 2.0
                out.append({
                    "ts": _iso(at),
                    "prob_up": None if fair is None else fair.prob_up,
                    "model_skipped": reason,
                    "sigma": None if fair is None else fair.sigma,
                    "spot": None if fair is None else fair.spot,
                    "strike": None if fair is None else fair.strike,
                    "window_progress":
                        None if fair is None else fair.window_progress,
                    # KAPSAMA. Pencere acilmadiysa ikisi de None -
                    # "uygulanamaz", "sifir kapsama" DEGIL: 0 bir
                    # bosluk mukemmel kapsama gibi okunurdu.
                    "observed_ticks":
                        None if fair is None else fair.observed_ticks,
                    "observed_max_gap_s":
                        None if fair is None else fair.observed_max_gap_s,
                    "observed_span_s": (
                        None if fair is None or fair.observed_ticks is None
                        else (min(at, market.range_end)
                              - (market.range_end
                                 - timedelta(seconds=window_s))
                              ).total_seconds()),
                    # Ucu de `quote_basis` olceginde, yani ima edilen
                    # P(yukari). Biri ham biri cevrilmis olsaydi satir kendi
                    # icinde tutarsiz olurdu.
                    "bid": None if quote is None else quote[0],
                    "ask": None if quote is None else quote[1],
                    "mid": mid,
                    "book_age_s": age_s,
                    # KOTASYON NEREDEN GELDI. "two_sided" gozlenmis iki
                    # taraf; "bid_only"/"ask_only" eksik tarafin izgara
                    # siniri oldugu (yani gozlenmis bir emir OLMADIGI)
                    # anlamina gelir. Alan olmasaydi 1.0'lik bir "satis"
                    # gercek bir emir gibi okunurdu.
                    "book_sides": book_sides,
                    "market_skipped": book_reason,
                    # Fark yalnizca IKISI DE olcuduyse vardir.
                    # Eksik tarafi son bilinen degerle doldurmak,
                    # olculmemis bir farki olculmus gibi gosterirdi.
                    "gap": (None if fair is None or mid is None
                            else fair.prob_up - mid),
                })

        return {
            **head,
            "points": out,
            "sampled": len(out),
            "priced": sum(1 for p in out if p["prob_up"] is not None),
            "quoted": sum(1 for p in out if p["mid"] is not None),
            "model_skipped": model_skipped,
            "market_skipped": market_skipped,
            "detail": None,
        }

    @app.get("/api/calibration")
    def calibration(
        convention: StrikeConvention = Query(...),
        bins: int = Query(DEFAULT_BINS, ge=2, le=50),
    ):
        """Guvenilirlik egrisi ve Brier skorlari - ORNEK YETERLIYSE.

        ESIGIN ALTINDA EGRI DONMEZ. `bins` ve iki Brier skoru `null`
        gelir, `detail` "yetersiz veri: N / 500" der. Arsivde bugun
        birkac saatlik veri var; yirmi gozlemden cizilmis bir egri
        seyrek gorunur ama YINE DE bir egridir ve bakan insan onu kanit
        sayar. Sayilari hic uretmemek, arayuzun onlari yanlislikla
        cizmesini de imkansiz kilar.

        Brier skoru TEK BASINA anlamsizdir: 0.18 iyi mi kotu mu ancak
        AYNI marketlerde piyasa fiyatinin skoru yaninda belli olur. Bu
        yuzden ikisi birden doner.
        """
        config = ResearchConfig()
        try:
            with _CALIBRATION_LOCK:
                observations = collect_observations(archive, config, convention)
        except ArchiveUnavailable as exc:
            raise HTTPException(503, detail=str(exc)) from exc
        sample_size = len(observations.observations)
        sufficient = sample_size >= required_markets
        body = {
            "convention": convention.value,
            "horizon_s": config.horizon_s,
            "vol_halflife_s": config.vol_halflife_s,
            "decision_lead_s": config.decision_lead_s,
            "required_markets": required_markets,
            "sample_size": sample_size,
            "markets_seen": observations.markets_seen,
            "coverage": observations.coverage,
            "sufficient": sufficient,
            # DUSEN MARKETLER SEBEBIYLE SAYILIR. Sessizce atilmis
            # marketlerin uzerinde duran bir egri, veri eksikligini
            # kanit olarak gosterirdi.
            "excluded": dict(observations.excluded),
            "filtered": dict(observations.filtered),
            "excluded_total": observations.excluded_total,
            "measured_at": _iso(utc_now()),
            "bins": None,
            "model_brier": None,
            "market_brier": None,
            "detail": f"yetersiz veri: {sample_size} / {required_markets}",
        }
        if not sufficient:
            return body

        probs = [o.model_prob for o in observations.observations]
        market_probs = [o.market_prob for o in observations.observations]
        outcomes = [o.outcome for o in observations.observations]
        curve = reliability_curve(probs, outcomes, bins)
        body["bins"] = [
            {"lower": b.lower, "upper": b.upper, "count": b.count,
             # BOS KOVA `null` DONER, 0.0 DEGIL. 0.0 "bu aralikta hic Up
             # cikmadi" demektir - olculmus bir sonuc; bos kova ise hic
             # olculmemistir. Ikisi ayni sayiya duserse egri, modelin hic
             # girmedigi bolgeyi mukemmel kalibre gibi gosterir.
             "mean_prob": b.mean_prob, "observed_rate": b.observed_rate}
            for b in curve
        ]
        body["model_brier"] = brier_score(probs, outcomes)
        body["market_brier"] = brier_score(market_probs, outcomes)
        body["detail"] = None
        return body

    @app.websocket("/ws/live")
    async def live(ws: WebSocket):
        await ws.accept()
        try:
            while True:
                # Sorgu ASLA olay dongusunde kosmaz. Senkron endpoint'leri
                # FastAPI zaten havuza atiyor; burasi tek async yol ve
                # atlanirsa, API toplayici sureci icinde barinirken (embed.py)
                # her istemci icin iki saniyede bir 4 count(*) + 3 max(ts)
                # dongude kosar, CLOB callback'i bekler ve sunucu baglantiyi
                # `1013 slow consumer` ile kapatir. Ustelik havuzdaki bir
                # istek kilidi tutuyorken cursor beklemesi de dongude olurdu.
                payload = await run_in_threadpool(_health)
                await ws.send_text(json.dumps(payload))
                await asyncio.sleep(LIVE_PUSH_INTERVAL_S)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except RuntimeError:
            # Istemci uyku sirasinda kapandi; soket zaten kapali.
            pass

    return app


def app_factory() -> FastAPI:
    """`uvicorn polybot.api.server:app_factory --factory` icin.

    `--factory` fabrikayi ARGUMANSIZ cagirir, bu yuzden `create_app(archive)`
    dogrudan verilemez. Arsiv ayarlardan kurulur ve salt-okunur acilir.
    """
    return create_app(ReadOnlyArchive(load_config().data_dir))
