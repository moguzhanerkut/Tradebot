"""Arsivden fiyata giden kopru: tick'leri okur, tek bir olasilik uretir.

Bu modulun tek isi `Archive`'daki ham fiyat tick'lerini `prob_up`'in
bekledigi girdilere cevirmektir: strike, spot, sigma, gozlenen TWAP
ortalamasi ve kalan sure. Matematik burada DEGIL (`twap_digital`), ortalama
tanimi burada DEGIL (`conventions`), volatilite burada DEGIL (`vol`).

EKSIK GIRDIDE FIYAT URETILMEZ. Her basarisiz dal `None` doner ve sebebini
`reason=<etiket>` iceren bir WARNING ile loglar. Bu, modulun en onemli
ozelligi: kalibrasyon atlanmis marketleri SAYABILMELI. Uydurulmus tek bir
fiyat, gercek bir gozlem gibi gorunerek butun kanit kapisini sessizce bozar
ve hicbir sey hata firlatmaz.

`None` ile `ValueError` ayrimi bilerek keskindir:
    None       -> VERI eksik ya da yetersiz (atlanacak market)
    ValueError -> CAGRI bozuk (naive datetime, negatif esik: kod hatasi)
Ikisi tek kanaldan donseydi cagiran "veri yok"u "kodum yanlis"tan ayiramaz
ve ikisini de ayni sekilde yutardi.


SIGMA = 0 FIYATLANAMAZ (C1). Duz bir fiyat serisi mesru olarak tam 0.0
sigma verir - `ewma_sigma` de `EwmaVolModel` de bunu belgeler. Ama
`prob_up` sifir varyansta `var <= 0` dalina duser ve KESIN 1.0 ya da 0.0
doner. Yani donmus bir feed - ustelik TAZE zaman damgalariyla, yani
bayatlik kontrolunun goremeyecegi bicimde - sistemin EN KENDINDEN EMIN
fiyatini uretir, tam da en az bilginin oldugu anda. Bu yuzden sigma <= 0
burada acik bir `None` dalidir. Iki giris noktasi da (ewma_sigma ve
EwmaVolModel) ayni yoldan sifira ulasir; guard model turune degil DEGERE
bakar.


GARCH BU SERVISTE SUNULMAZ (C3). `garch11_sigma` esit aralikli getiri
ister ve bunu DOGRULAYAMAZ (zaman damgasi almaz). RTDS tick'leri esit
aralikli degildir; ham verildiginde sapma sistematiktir ve yonu terstir:
yogun anlarda sigma DUSUK, seyrek anlarda YUKSEK cikar. Duzeltmek icin
sabit izgaraya yeniden ornekleme gerekir; forward-fill ile ornekleme ise
`ewma_sigma`'yi yaklasik sqrt(dolu oran) kadar ASAGI saptirir (C4) - yani
bir yanliligi otekiyle degismis oluruz. Bu yuzden bu modul HIC yeniden
ornekleme yapmaz ve GARCH icin adapter TASIMAZ; desteklenen yol, duzensiz
araliklari dogrudan ve sure-agirlikli tuketen `EwmaVolModel`'dir. GARCH'i
kullanmak isteyen cagiran once kendi izgarasini kurmali ve fill oranini
kendi hesaba katmalidir - bu modul onu sessizce ustlenmez.


PENCERE MARKET'IN KENDISINDENDIR (C5). `market.twap_window_s`
Polymarket'in `cryptoMarketConfig` alanindan gelir ve otoriterdir.
`clock.twap_window_for(horizon_s)` sabit tablosu BURADA KULLANILMAZ: ufuk
tablosu bir varsayimdir, market alani bir olcumdur, ve ikisi ayrildiginda
tablo sessizce kazanirdi.
"""
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from polybot.core.clock import twap_progress
from polybot.core.types import Market, PriceTick
from polybot.feed.rtds import symbols_for
from polybot.pricing._guards import require_aware, require_positive
from polybot.pricing.conventions import (
    DEFAULT_MIN_TICKS,
    StrikeConvention,
    strike_from_ticks,
)
from polybot.pricing.twap_digital import prob_up
from polybot.pricing.vol import VolModel
from polybot.store.writer import Archive

log = logging.getLogger(__name__)

# Volatilite tahmini icin geriye bakilan sure. EWMA agirliklari yari omurle
# uste duser; anlamli bir tahmin icin birkac yari omurluk veri gerekir.
# 1800 saniye, 15 dakikalik bir marketin TUM araligini ve oncesindeki bir o
# kadarini kapsar - yani market acilir acilmaz da tahmin yapilabilir.
# Sonsuz gecmis okumak DuckDB'den her fiyatlama icin on binlerce satir
# cekerdi; sinir acik ve parametredir, gomulu degil.
DEFAULT_VOL_LOOKBACK_S = 1800.0


@dataclass(frozen=True)
class FairValue:
    """Tek bir an icin hesaplanmis teorik fiyat ve onu ureten gozlemler.

    `prob_up` disindaki alanlar DENETIM icindir: bir fiyat sasirtici
    geldiginde strike mi, spot mu, sigma mi sorumlu, tekrar hesaplamadan
    gorulebilmeli.
    """

    market_id: str
    ts: datetime
    prob_up: float
    strike: float
    sigma: float                 # saniye^-0.5
    spot: float
    window_progress: float       # 0.0 - 1.0


@dataclass(frozen=True)
class FairValueInputs:
    """Fiyatlamanin arsivden BAGIMSIZ girdileri.

    Arsiv okumasi (`load_inputs`) ile hesap (`fair_value_from_inputs`)
    arasindaki dikis. Ayri tutulmalari sayesinde fiyatlama mantigi DuckDB
    olmadan test edilebilir ve ayni girdi kumesi farkli vol modelleriyle
    tekrar tekrar fiyatlanabilir.

    `ticks` bu market'in SEMBOLUNE ait, zamana gore artan sirada ve
    `at`'ten sonrasini ICERMEYEN tick'lerdir.
    """

    market: Market
    at: datetime
    convention: StrikeConvention
    ticks: tuple[PriceTick, ...] = field(default_factory=tuple)
    vol_lookback_s: float = DEFAULT_VOL_LOOKBACK_S
    # None -> `strike_from_ticks`'in varsayilani, yani pencere kadar.
    max_staleness_s: float | None = None
    min_ticks: int = DEFAULT_MIN_TICKS


def _skip(market: Market, at: datetime, reason: str, detail: str = "") -> None:
    """Atlanan marketi GORULUR bicimde loglar.

    WARNING seviyesi bilincli: bu satirlar "atlanan market" sayacinin ham
    kaynagidir. INFO'ya dusurulmeleri, veri eksigini varsayilan
    yapilandirmada gorunmez kilardi - yani sessiz eksik veri, tam da bu
    modulun onlemek icin var oldugu sey.
    """
    log.warning(
        "fair value uretilmedi [reason=%s] market=%s at=%s%s",
        reason, market.slug, at.isoformat(), f" {detail}" if detail else "",
    )


def observed_mean_log_from_ticks(
    ticks: Sequence[PriceTick],
    window_start: datetime,
    until: datetime,
) -> float | None:
    """TWAP penceresinin GOZLENEN kisminin log seviyesi.

    [window_start, until] KAPALI araligindaki tick fiyatlarinin DUZ
    ARITMETIK ortalamasinin logaritmasi.

    ORTALAMA TANIMI STRIKE TARAFIYLA BILINCLI OLARAK ESLENMISTIR (C2).
    `conventions.strike_from_ticks` TWAP dalinda tam olarak bunu yapar:
    kapali araliktaki tick'lerin agirliksiz aritmetik ortalamasi, sonra
    log. Burada zaman agirlikli bir ortalama kullanmak - kendi basina daha
    "dogru" gorunse de - karsilastirmanin iki tarafini FARKLI tanimlara
    oturtur; fark sabit bir yanlilik olarak her fiyata girer ve hicbir yerde
    hata vermez. Bu iki fonksiyon birlikte degistirilmelidir.

    NEDEN log(ortalama), ortalama(log) DEGIL: kapanis kurali fiyatlarin
    TWAP'ini strike ile karsilastirir. Bu bicimde, pencere tamamen gectiginde
    (d -> 0) karsilastirma kuralin kendisine BIREBIR indirgenir. Modelin
    V'yi log-fiyatlarin ortalamasi sayan yaklasimi ikinci mertebeden bir
    farktir ve iki tarafta da ayni yonde durur (bkz. twap_digital
    docstring'indeki bilincli yaklasim).

    Pencere henuz acilmamissa (until <= window_start) `None` doner - bu
    "veri yok" degil, "gozlenecek bir sey yok" demektir ve
    `settlement_moments`'in pencere oncesi dali tam olarak bunu bekler.
    Pencere acilmis ama icinde hic tick yoksa da `None` doner; iki durumu
    cagiran ayirt eder (bkz. `fair_value_from_inputs`).
    """
    require_aware(window_start, "window_start")
    require_aware(until, "until")
    if until <= window_start:
        return None
    inside = [t.price for t in ticks if window_start <= t.ts <= until]
    if not inside:
        return None
    if any(p <= 0.0 or not math.isfinite(p) for p in inside):
        raise ValueError("pencere icinde pozitif olmayan ya da sonsuz fiyat var")
    return math.log(sum(inside) / len(inside))


def _window_seconds(market: Market, at: datetime) -> float | None:
    """Market'in otoriter TWAP penceresi; kullanilamazsa `None` (C5)."""
    window_s = market.twap_window_s
    if window_s is None:
        _skip(market, at, "bad_window", "twap_window_s yok")
        return None
    try:
        value = float(window_s)
    except (TypeError, ValueError):
        _skip(market, at, "bad_window", f"twap_window_s={window_s!r}")
        return None
    if not math.isfinite(value) or value <= 0.0:
        _skip(market, at, "bad_window", f"twap_window_s={window_s!r}")
        return None
    return value


def load_inputs(
    archive: Archive,
    market: Market,
    at: datetime,
    convention: StrikeConvention,
    *,
    vol_lookback_s: float = DEFAULT_VOL_LOOKBACK_S,
    max_staleness_s: float | None = None,
    min_ticks: int = DEFAULT_MIN_TICKS,
) -> FairValueInputs | None:
    """Arsivden bu fiyatlama icin gereken tick'leri okur.

    Okunan aralik UCUNUN de ihtiyacini kapsar: strike (aralik acilisi ve
    onundeki TWAP penceresi), volatilite (`vol_lookback_s`) ve gozlenen
    kapanis penceresi. Ust sinir HER ZAMAN `at`'tir - `at`'ten sonraki bir
    tick sigma'ya ya da spot'a sizarsa bu bir bakis-ilerisi hatasidir ve
    backtest'i sessizce iyilestirir.
    """
    require_aware(at, "at")
    require_aware(market.range_start, "market.range_start")
    require_aware(market.range_end, "market.range_end")
    require_positive(vol_lookback_s, "vol_lookback_s")
    if max_staleness_s is not None:
        require_positive(max_staleness_s, "max_staleness_s", allow_inf=True)

    window_s = _window_seconds(market, at)
    if window_s is None:
        return None

    symbols = symbols_for([market.asset])
    if not symbols:
        _skip(market, at, "unknown_symbol", f"asset={market.asset!r}")
        return None
    symbol = symbols[0]

    # Strike tarafinin gerektirdigi gecmis: TWAP penceresi kadar, ama
    # bayatlik esigi daha genisse o kadar. Esik `math.inf` ise sinirsiz
    # gecmis okunamaz; pencere kadariyla yetinilir ve daha eski bir strike
    # "acilis oncesi tick yok" olarak okunur - yani yine `None`, yine
    # loglanmis. Sessizce yanlis bir strike uretmekten iyidir.
    staleness_s = window_s if max_staleness_s is None else max_staleness_s
    pad_s = window_s if not math.isfinite(staleness_s) else max(window_s, staleness_s)
    floor = min(
        market.range_start - timedelta(seconds=pad_s),
        market.range_end - timedelta(seconds=window_s),
        at - timedelta(seconds=vol_lookback_s),
    )

    rows = archive.query_params(
        "SELECT ts, source, symbol, price FROM prices "
        "WHERE symbol = ? AND ts >= ? AND ts <= ? ORDER BY ts",
        [symbol, floor, at],
    )
    return FairValueInputs(
        market=market,
        at=at,
        convention=convention,
        ticks=tuple(PriceTick(ts, source, sym, price)
                    for ts, source, sym, price in rows),
        vol_lookback_s=vol_lookback_s,
        max_staleness_s=max_staleness_s,
        min_ticks=min_ticks,
    )


def fair_value_from_inputs(
    inputs: FairValueInputs,
    vol_model: VolModel,
) -> FairValue | None:
    """Toplanmis girdilerden olasilik. Arsiv bagimliligi yoktur."""
    market = inputs.market
    at = inputs.at
    require_aware(at, "at")
    require_aware(market.range_start, "market.range_start")
    require_aware(market.range_end, "market.range_end")
    require_positive(inputs.vol_lookback_s, "vol_lookback_s")

    window_s = _window_seconds(market, at)
    if window_s is None:
        return None

    ticks = sorted(inputs.ticks, key=lambda t: t.ts)
    for i, tick in enumerate(ticks):
        require_aware(tick.ts, f"ticks[{i}].ts")
    if not ticks:
        _skip(market, at, "no_ticks")
        return None

    # Tek bir fiyatlama TEK bir varligin tick'leriyle yapilir. Karisik sembol
    # `load_inputs` yolundan gelemez (SQL suzuyor) ama girdiyi baska yerden
    # kuran bir cagiran farkinda olmadan iki varligi harmanlayabilir: sonuc
    # hic hata vermeden, kimsenin fiyati olmayan bir sayi olurdu.
    symbols = {tick.symbol for tick in ticks}
    if len(symbols) > 1:
        _skip(market, at, "mixed_symbols", f"semboller={sorted(symbols)}")
        return None

    staleness_s = window_s if inputs.max_staleness_s is None else inputs.max_staleness_s

    # --- strike: aralik acilisindaki fiyat, secilen konvansiyona gore
    strike = strike_from_ticks(
        ticks, market.range_start, window_s, inputs.convention,
        max_staleness_s=inputs.max_staleness_s, min_ticks=inputs.min_ticks,
    )
    if strike is None:
        _skip(market, at, "no_strike", f"convention={inputs.convention.value}")
        return None
    if not math.isfinite(strike) or strike <= 0.0:
        # Log alinamayan bir strike; bozuk tick'ten gelir.
        _skip(market, at, "bad_strike", f"strike={strike}")
        return None

    # --- spot: `at` anindaki (ya da oncesindeki son) fiyat
    before_at = [t for t in ticks if t.ts <= at]
    if not before_at:
        _skip(market, at, "no_spot")
        return None
    spot_tick = before_at[-1]
    spot_age_s = (at - spot_tick.ts).total_seconds()
    if spot_age_s > staleness_s:
        # Bayat spot sessizce "hala 40 dakika onceki fiyat" demektir ve o
        # marketin TUM fiyatlarini ayni yonde bozar.
        _skip(market, at, "stale_spot", f"yas={spot_age_s:.1f}s>{staleness_s}s")
        return None
    if not math.isfinite(spot_tick.price) or spot_tick.price <= 0.0:
        _skip(market, at, "bad_spot_price", f"price={spot_tick.price}")
        return None
    log_spot = math.log(spot_tick.price)

    # --- sigma: fiyatlama zincirinin TEK tahmin edilen girdisi
    vol_floor = at - timedelta(seconds=inputs.vol_lookback_s)
    vol_ticks = [t for t in ticks if vol_floor <= t.ts <= at]
    try:
        sigma = vol_model.estimate(vol_ticks, at)
    except ValueError as exc:
        _skip(market, at, "vol_unavailable", f"{exc}")
        return None
    if not math.isfinite(sigma):
        _skip(market, at, "bad_sigma", f"sigma={sigma}")
        return None
    if sigma <= 0.0:
        # C1. Bkz. modul docstring'i: sifir sigma `prob_up`'i kesin 1.0/0.0
        # yapar, yani en az bilginin oldugu yerde en kendinden emin cikti.
        _skip(market, at, "zero_sigma", f"sigma={sigma} ({len(vol_ticks)} tick)")
        return None

    # --- gozlenen TWAP penceresi (yalnizca pencere acildiysa)
    window_start = market.range_end - timedelta(seconds=window_s)
    observed_mean_log = None
    if at > window_start:
        # Ust sinir `range_end`: aralik bittikten sonraki tick'ler kapanis
        # degerinin parcasi DEGILDIR.
        until = min(at, market.range_end)
        try:
            observed_mean_log = observed_mean_log_from_ticks(
                ticks, window_start, until)
        except ValueError as exc:
            _skip(market, at, "bad_observed_price", f"{exc}")
            return None
        if observed_mean_log is None:
            # Pencere acik ama icinde tek gozlem yok: kapanis degerinin
            # gerceklesmis kismi bilinmiyor. Spot ile doldurmak, olmayan
            # bir gozlemi varmis gibi gosterirdi.
            _skip(market, at, "no_observed_ticks",
                  f"pencere={window_start.isoformat()}..{until.isoformat()}")
            return None

        # KAPSAMA. Bayatlik kontrolu yalnizca SON tick'e bakar; pencerenin
        # ortasindaki 50 saniyelik bir bosluk ondan gorunmez. Tek bir tick,
        # %90'i gecmis bir pencerenin "gozlenen ortalamasi" olarak gecebilir
        # ve hicbir sey bunu soylemez - ortalama yine bir sayidir.
        # Bu yuzden gozlenen kismin EN BUYUK boslugu (pencere basindan ilk
        # tick'e ve son tick'ten `until`'a olan uclar dahil) esikle
        # karsilastirilir.
        # VARSAYILAN ESIKTE BU KONTROL TANIMI GEREGI HIC TETIKLENMEZ: bosluk
        # gecen sureden buyuk olamaz, gecen sure de pencereden. Yani yanlis
        # atlama uretmez; kapsama isteyen cagiran `max_staleness_s`'i
        # pencereden KUCUK secerek onu satin alir. Boylece o parametre
        # yalnizca "son tick taze mi" degil, "pencere gercekten orneklendi
        # mi" sorusunu da baglar.
        inside = [t for t in ticks if window_start <= t.ts <= until]
        edges = [window_start, *(t.ts for t in inside), until]
        max_gap_s = max((b - a).total_seconds() for a, b in zip(edges, edges[1:]))
        if max_gap_s > staleness_s:
            _skip(market, at, "sparse_window",
                  f"en buyuk bosluk {max_gap_s:.1f}s>{staleness_s}s "
                  f"({len(inside)} tick)")
            return None

    probability = prob_up(
        at, market.range_end, window_s, log_spot, observed_mean_log,
        sigma, math.log(strike),
    )
    return FairValue(
        market_id=market.market_id,
        ts=at,
        prob_up=probability,
        strike=strike,
        sigma=sigma,
        spot=spot_tick.price,
        # DOGRULANMIS `window_s` ile: ham alan ikinci kez okunsaydi iki
        # hesap (varyans ve ilerleme) farkli pencerelere dayanabilirdi.
        window_progress=twap_progress(at, market.range_end, window_s),
    )


def compute_fair_value(
    archive: Archive,
    market: Market,
    at: datetime,
    convention: StrikeConvention,
    vol_model: VolModel,
    *,
    vol_lookback_s: float = DEFAULT_VOL_LOOKBACK_S,
    max_staleness_s: float | None = None,
    min_ticks: int = DEFAULT_MIN_TICKS,
) -> FairValue | None:
    """`at` anindaki teorik "Up" olasiligi; girdi eksikse `None`.

    `convention` ZORUNLU ve pozisyoneldir - `conventions` modulunun
    gerekcesi burada da gecerli: sessiz bir varsayilan, hangi okumanin
    dogru oldugu sorusuna kodda gizli bir cevap verirdi.

    Atlama sebepleri `reason=` etiketiyle WARNING olarak loglanir.
    """
    inputs = load_inputs(
        archive, market, at, convention,
        vol_lookback_s=vol_lookback_s,
        max_staleness_s=max_staleness_s,
        min_ticks=min_ticks,
    )
    if inputs is None:
        return None
    return fair_value_from_inputs(inputs, vol_model)
