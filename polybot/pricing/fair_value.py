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


SIGMA'NIN MUTLAK BIR TABANI VAR (bkz. MIN_SIGMA_PER_SQRT_S) ve bu taban
bir ORAN DEGIL: hicbir dis referansa bagli olmadigi icin referansin kendi
arizasi bir marketi dusuremez, ve referansin olculemedigi yerde sigma
sinirsiz kalmaz.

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
araliklari dogrudan ve sure-agirlikli tuketen `EwmaVolModel`'dir.

Bu yasak BELGELENDIRME DEGIL, KOD ile tutuluyor: model `estimate`
cagrilmadan once `_accepts_irregular_ticks`'ten gecer ve yetenegini
BEYAN ETMEYEN model reddedilir (`reason=vol_model_unmarked`). Gerekce,
bu modulun ana kuralinin kendisi: GARCH'in ham tick uzerindeki sapmasi
sigma'yi DUSUK gosterir, fiyat 0/1'e yaklasir ve model "bozuk" degil
"daha emin" okunur - yani ariza sessizlesir. Sessizlesen her sey burada
kapatilir.


KAPSAMA OLCULUR VE RAPORLANIR. Bayatlik esigi yalnizca SON tick'e bakar;
TWAP penceresinin ortasinda ya da sonunda kalan bir bosluk ondan gorunmez.
Orneklenmemis bir pencereden hesaplanan "gozlenen ortalama" sessizce KESIN
bir 0.0/1.0 uretir - C1'in sigma icin kapattigi "en az bilgiden en yuksek
guven" seklinin aynisi. Bu yuzden:

  - gozlenen kismin EN BUYUK KESINTISIZ boslugu olculur (uclar dahil),
  - kendi esigiyle karsilastirilir (`max_observed_gap_s`, varsayilani
    pencerenin ceyregi) - bayatlik esigiyle DEGIL, cunku o tek knob strike
    tazeligi, spot tazeligi ve kapsama politikasini ayni anda baglardi,
  - ve esik gecilse bile `FairValue.observed_ticks` /
    `observed_max_gap_s` ile DISARI VERILIR. Gorev 7 kapsamayi gormeli,
    bir esigin gectigine guvenmek zorunda kalmamali.


PENCERE MARKET'IN ALANINDAN OKUNUR - AMA O ALAN HER ZAMAN BIR OLCUM
DEGILDIR (C5). Bu modul `market.twap_window_s`i kullanir ve
`clock.twap_window_for(horizon_s)` sabit tablosunu KENDISI CAGIRMAZ.
Ama `gamma.market_from_event` alani soyle doldurur:

    twap_window_s = lookback if lookback is not None else twap_window_for(horizon_s)

yani market `cryptoMarketConfig` yayinlamadiysa buraya gelen sayi TAM DA
O TABLODAN gelir. "Bu pencere olculmustur" GUVENCESI VERILEMEZ; verilseydi
varsayilan pencereyle fiyatlanan bir market, olculmus pencereyle
fiyatlanan bir marketten ayirt edilemezdi - ve varyans pencereye
bolundugu icin fark her fiyata sessizce girerdi.

AYRIM `Market.twap_lookback_s` ALANINDA DURUR: `None` ise pencere
VARSAYILDI (konfig yoktu), degilse market kendi penceresini yayinladi.
Varsayimin SEBEBI `Market.twap_window_reason` (bkz. `gamma.TWAP_*`), ve
kosum basina sayimlari `feed_status.twap_window_measured` /
`twap_window_assumed` verir - canli olcumde 24 olculmus / 0 varsayilmis.
Ufuk tablosu bir varsayimdir, market alani bir olcumdur ve ikisi bu
alanda AYIRT EDILEBILIR durur; ayirt edilemeselerdi tablo sessizce
kazanirdi.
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
from polybot.pricing.vol import VolModel, realized_sigma
from polybot.store.writer import Archive

log = logging.getLogger(__name__)

# Volatilite tahmini icin geriye bakilan sure. EWMA agirliklari yari omurle
# uste duser; anlamli bir tahmin icin birkac yari omurluk veri gerekir.
# 1800 saniye, 15 dakikalik bir marketin TUM araligini ve oncesindeki bir o
# kadarini kapsar - yani market acilir acilmaz da tahmin yapilabilir.
# Sonsuz gecmis okumak DuckDB'den her fiyatlama icin on binlerce satir
# cekerdi; sinir acik ve parametredir, gomulu degil.
DEFAULT_VOL_LOOKBACK_S = 1800.0

# Gozlenen TWAP penceresinde kabul edilen EN BUYUK KESINTISIZ bosluk,
# pencere suresinin orani olarak.
#
# NEDEN ORAN, SABIT SANIYE DEGIL: pencere market turune gore degisiyor
# (15dk -> 60s, 5dk -> 30s). Sabit bir saniye esigi 60'lik pencerede gevsek,
# 30'lukta siki olurdu; oran ikisinde de ayni ANLAMI tasir - "ortalamanin
# hicbir kesintisiz ceyregi orneklenmemis olamaz".
#
# NEDEN 1/4: RTDS canli olcumde sembol basina ~1 Hz yayin yapiyor
# (docs: 91 saniyede 535 mesaj / 6 sembol). 60 saniyelik bir pencerede 15
# saniyelik bosluk ~15 ardisik kayip tick demek - bu jitter degil, kesinti.
# Daha sikisi (ornegin 1/10) jitter'a takilir ve saglam marketleri atardi;
# daha gevsegi bu esigi yeniden islevsiz kilardi.
#
# BU ESIK BAYATLIK ESIGINDEN AYRIDIR VE AYRI OLMAK ZORUNDADIR.
# `max_staleness_s` ayni anda UC politikayi belirliyor: strike tazeligi,
# spot tazeligi ve (eskiden) pencere kapsamasi. 10 saniyelik kapsama isteyen
# bir cagiran, ayni knob'la `range_start`'tan 10 saniye icinde tick de talep
# etmis olurdu ve niyetinden cok daha fazla marketi atardi.
DEFAULT_MAX_OBSERVED_GAP_RATIO = 0.25

# --- sigma'nin MUTLAK ALT SINIRI ---------------------------------------
#
# C1 guard'i yalnizca `sigma <= 0`i kesiyordu. Ama tarif ettigi ariza
# ("en az bilginin oldugu yerde en kendinden emin cikti") SUREKLIDIR:
# sigma yeterince kucukse `prob_up` tam 0.0/1.0 doner ve hicbir sey hata
# firlatmaz. Sigma'nin bir alt siniri OLMALI.
#
# ONCEKI COZUM YANLIS EKSENDEYDI VE OLCULDU. Sinir goreliydi: ayni
# penceredeki GERIYE donuk gerceklesmis sigma'ya oran, bant [0.25, 4.0].
# O referans, vol KUMELENMESI varken fiyatlamanin ihtiyaci olan ILERIYE
# donuk sigma'yi 1.13 - 1.78 kat SISIRIYOR
# (docs/ARASTIRMA_SECIM_YANLILIGI.md, D4) - yani guard tam da SICRAMA
# SONRASI SAKINLESMIS marketleri, modelin DOGRU davrandigi marketleri
# dusurmeye egilimliydi. Canli arsivde 5 market bu sebeple dusmustu.
#
# ILERIYE DONUK REFERANSA BAGLANAMAZ: o referans karar anindan SONRAKI
# tick'leri okur, yani bir FIYATLAMA girdisi olamaz. Bakis-ilerisi
# olurdu. (Rapor onu KAPANMIS marketler icin ayrica olcer; bkz.
# `twap_digital.forward_effective_sigma`.)
#
# GERIYE KALAN TEK DOGRU EKSEN SIGMA'NIN KENDISIDIR - mutlak, dis
# referanssiz, varliktan bagimsiz olarak savunulabilir bir taban.
#
# TABANIN OLCULMUS GEREKCESI. Canli arsivden (API uzerinden; arsiv
# toplayicinin yazma kilidi altinda) 244 tamamlanmis 15dk marketin karar
# anindaki sigma'si okundu, 212'sinde olculebildi:
#
#     varlik  medyan               en dusuk
#     btc     1.35e-05 (%7.6/yil)  3.84e-07 (%0.22/yil)
#     eth     2.45e-05 (%13.7)     3.77e-06 (%2.1)
#     sol     5.55e-05 (%31.2)     2.95e-05 (%16.6)
#     xrp     4.53e-05 (%25.5)     2.46e-05 (%13.8)
#     TUMU    3.74e-05 (%21.0)  p1 3.47e-06  p5 5.12e-06
#
# Bir tabanin KAC MARKETI dusurecegi ayni olcumden:
#
#     yillik %0.5 -> 1/212   %1.0 -> 1/212   %2.0 -> 3/212 (%1.4)
#     yillik %3.0 -> 11/212  %4.3 -> 19/212 (%9.0)  %10 -> 51/212 (%24)
#
# BU OLCUM BRIEF'IN VARSAYIMINI CURUTUYOR: "yillik %4,3 savunulamazdi"
# denmisti, ama %4,3'luk bir taban canli marketlerin %9'unu dusururdu -
# yani dagilimda BOSLUK YOK ve baglayan her taban, sakin ama SAGLIKLI
# marketleri de keser.
#
# SECILEN TABAN %1,0/YIL. Gerekce iki tarafli:
#   - BAGLAMASI GEREKEN YERI BAGLIYOR: BTC'nin gerceklesmis yillik volu
#     hicbir ufukta %20'nin altina inmedi; 60 saniyelik bir EWMA'nin
#     yillik %1 okumasi piyasanin degil AKISIN duz oldugunu soyler.
#   - BAGLAMAMASI GEREKEN YERI BAGLAMIYOR: olculen 212 marketin
#     1'ini (%0.5) dusurur - eski goreli guard'in dusurdugu 5/328
#     (%1.5) marketten DAHA AZ.
#
# SEBEP ADI "sigma_below_floor": guard artik TEK bir seyi yakaliyor ve
# adi onu soyluyor. Eski ad ("sigma_far_from_realized") bir OLCUMU
# adlandiriyordu cunku guard iki ayri gercegi (veri bozuklugu / rejim
# degisimi) ayirt edemiyordu; bu taban oyle bir ikilik tasimiyor.
#
# BU TABAN SATURASYONU ENGELLEMEZ VE ENGELLEDIGINI IDDIA ETMEZ. Tabanin
# tam ustundeki bir sigma ile bile `prob_up` TAM 1.0 donebilir (canli
# olcumde 212 gozlemin 11'inde donuyor). O AYRI bir olcumdur ve kapi
# raporunda AYRI bir satirda, GURULTULU olarak sayilir - bir dusurme
# sebebi DEGILDIR, cunku "sonucu gercekten belirlenmis market" ile
# "donmus akis" ayni z'yi uretir ve sigma tabanindan farkli olarak burada
# ikisini ayiran bir olcu YOK.
SECONDS_PER_YEAR = 365.25 * 24 * 3600.0
MIN_SIGMA_ANNUAL = 0.01
MIN_SIGMA_PER_SQRT_S = MIN_SIGMA_ANNUAL / math.sqrt(SECONDS_PER_YEAR)

# --- sigma'nin GERIYE donuk referansi: ARTIK BIR GUARD DEGIL, BIR OLCU -
#
# Bu bant bir donem marketi DUSURUYORDU; yukarida anlatilan eksen hatasi
# yuzunden dusurmuyor. Sayilar KALDI cunku bandin disina dusen gozlem
# sayisi hala raporlanan bir OLCUMDUR - ve artik IKI TARAF AYRI AYRI
# sayiliyor (bkz. `proof_gate`). Tek sayacta toplandiklarinda "sigma
# gerceklesmisin dortte birinden kucuk" ile "dort katindan buyuk" ayni
# satirda duruyordu ve canli kosumdaki 5 dusen marketin hangi taraftan
# geldigi SONRADAN OGRENILEMEDI.
#
# Bant logaritmik olarak simetrik (0.25 = 1/4, 4.0 = 4) ve bilerek: tek
# yanli bir olcu, ters yondeki arizayi (mikroyapi gurultusuyle sisirilmis
# sigma) raporda gorunmez kilardi.
#
# Bandin normal calisma noktasi OLCULDU: EwmaVolModel(hl=30)/gerceklesmis
# medyan 0.604, hl=60 icin 0.803 (BTC, 5011 s). Yani 0.25'in disina
# dusmek olagan calismanin 2.4 kat otesidir.
SIGMA_REALIZED_BAND_LOW = 0.25
SIGMA_REALIZED_BAND_HIGH = 4.0

MIN_REALIZED_REFERENCE_RETURNS = 30


@dataclass(frozen=True)
class FairValue:
    """Tek bir an icin hesaplanmis teorik fiyat ve onu ureten gozlemler.

    `prob_up` disindaki alanlar DENETIM icindir: bir fiyat sasirtici
    geldiginde strike mi, spot mu, sigma mi sorumlu, tekrar hesaplamadan
    gorulebilmeli.

    `observed_ticks` ve `observed_max_gap_s` KAPSAMA alanlaridir: kapanis
    degerinin gerceklesmis kismi NE KADAR orneklenmisti. Bir esik testi
    gecti/kaldi bilgisi yeterli degil - Gorev 7 kapsamayi GORMELI, guvenmek
    zorunda kalmamali: esik neyi elediyse, elemedigi seyin ne kadar zayif
    oldugu da sayiyla durmali. Pencere henuz acilmadiysa ikisi de `None`'dir
    ("uygulanamaz", "sifir kapsama" degil - 0.0 bir bosluk mukemmel kapsama
    gibi okunurdu).
    """

    market_id: str
    ts: datetime
    prob_up: float
    strike: float
    sigma: float                 # saniye^-0.5
    spot: float
    window_progress: float       # 0.0 - 1.0
    observed_ticks: int | None = None
    observed_max_gap_s: float | None = None
    # AYNI PENCEREDEKI agirliksiz gerceklesmis sigma, saniye^-0.5. Esik
    # gecmis olsa bile DISARI VERILIR: bir esigin gectigine guvenmek,
    # olcumu gormekle ayni sey degil (kapsama alanlariyla ayni gerekce).
    # Referans olculebilir degilse `None` - "olculemedi" ile "olculdu,
    # bantta" ayni sayiyla gosterilmez.
    realized_sigma: float | None = None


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
    # YALNIZCA strike ve spot TAZELIGINI baglar; pencere KAPSAMASI icin
    # asagidaki ayri esik vardir.
    max_staleness_s: float | None = None
    min_ticks: int = DEFAULT_MIN_TICKS
    # None -> pencere * DEFAULT_MAX_OBSERVED_GAP_RATIO.
    max_observed_gap_s: float | None = None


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


def _accepts_irregular_ticks(vol_model: VolModel) -> bool:
    """Model, ESIT ARALIKLI OLMAYAN ham tick akisini tuketebiliyor mu?

    POZITIF YETENEK BEYANI. Bir modelin ic tahmincisi disaridan gozlenemez,
    ama modelin KENDISI ne tukettigini beyan edebilir. Beyan yoksa cevap
    "hayir"dir - yani bilinmeyen bir model sessizce kullanilmaz, GURULTULU
    bicimde reddedilir.

    Neden gerekli: `garch11_sigma` esit aralik ister ve bunu dogrulayamaz.
    Ham RTDS getirileriyle sarilmis bir GARCH modeli buraya verilse, sapma
    yogun anlarda sigma'yi DUSUK gosterir; fiyatlar 0/1'e yaklasir ve model
    "bozuk" degil "daha emin" okunur. Tam da sessizlesen ariza sekli. Bu
    yuzden kod ile kapatilir, belgelendirme ile degil.

    Beyan yontemi: sinifta `handles_irregular_ticks = True`.
    `EwmaVolModel` bu beyani ARTIK TASIYOR (commit e5de54f, bkz.
    `vol.py`), yani ad ile taniyan bir yedege gerek yok.

    ISIM-TABANLI YEDEK KALDIRILDI ve sebebi olu kod olmasi DEGIL:
    `isinstance(vol_model, EwmaVolModel)` yedegi, `handles_irregular_
    ticks = False` diyen bir ALT SINIFI da kabul ederdi - yani
    pozitif-beyan kuralini TAM TERSINE cevirirdi. Yetenegini acikca GERI
    ALAN bir model, beyani hic olmayandan daha net bir "hayir"dir.
    """
    return bool(getattr(vol_model, "handles_irregular_ticks", False))


def _window_seconds(market: Market, at: datetime) -> float | None:
    """Market'in TWAP penceresi; kullanilamazsa `None` (C5).

    "Otoriter" DEMEK DEGIL: alan olculmus de olabilir varsayilmis da
    (bkz. modul docstring'i C5 ve `Market.twap_lookback_s`). Burada
    yalnizca KULLANILABILIR olup olmadigi sinanir.
    """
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
    max_observed_gap_s: float | None = None,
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
    if max_observed_gap_s is not None:
        require_positive(max_observed_gap_s, "max_observed_gap_s", allow_inf=True)

    window_s = _window_seconds(market, at)
    if window_s is None:
        return None
    if at < market.range_start:
        # Aralik acilmadan once strike HENUZ YOKTUR. Bkz.
        # `fair_value_from_inputs`; burada da kesiliyor ki bosa sorgu
        # atilmasin.
        _skip(market, at, "before_open",
              f"range_start={market.range_start.isoformat()}")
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
        max_observed_gap_s=max_observed_gap_s,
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

    if at < market.range_start:
        # ARALIK ACILMADAN ONCE FIYAT YOK. `strike_from_ticks` bu durumda
        # sessizce YANLIS cevap verir: `at` acilisa `window_s`'ten yakinsa
        # bayatlik kontrolu gecer ve fonksiyon GUNCEL spot'u "acilis fiyati"
        # diye dondurur. Ustelik `load_inputs` tick'leri `at`'te kestigi
        # icin gercek acilis fiyatinin gorulmesi IMKANSIZDIR - yani bu, veri
        # gelince duzelecek bir eksiklik degil, tanimi geregi uydurma bir
        # strike. Aralik acilmadan once fiyatlanacak bir sey yoktur.
        _skip(market, at, "before_open",
              f"range_start={market.range_start.isoformat()}")
        return None

    if not _accepts_irregular_ticks(vol_model):
        # Bkz. `_accepts_irregular_ticks`. Beyansiz model REDDEDILIR;
        # sessizce kullanilip yanlis sigma uretmesinden iyidir.
        _skip(market, at, "vol_model_unmarked",
              f"{type(vol_model).__name__} `handles_irregular_ticks` beyan "
              "etmiyor; ham RTDS tick'leri esit aralikli DEGILDIR")
        return None

    ticks = sorted(inputs.ticks, key=lambda t: t.ts)
    for i, tick in enumerate(ticks):
        require_aware(tick.ts, f"ticks[{i}].ts")
    if not ticks:
        _skip(market, at, "no_ticks")
        return None

    # Tek bir fiyatlama TEK bir varligin tick'leriyle yapilir. `load_inputs`
    # yolundan bozuk sembol gelemez (SQL suzuyor) ama dikis tam da
    # cagiranlarin girdiyi kendilerinin kurmasi icin var: Gorev 7'de bir
    # market/tick eslestirme hatasi aynen boyle dogar.
    #
    # IKI AYRI ARIZA, IKI AYRI ETIKET - ve ikincisi daha tehlikeli olani:
    #   mixed_symbols  : birden fazla sembol harmanlanmis (gurultulu ariza)
    #   symbol_mismatch: TEK ama YANLIS sembol - hicbir tutarsizlik yok,
    #                    sayilar makul, fiyat tamamen baska bir varligin.
    # Yalnizca `len(symbols) > 1`'e bakmak ikinciyi tamamen gecirirdi.
    symbols = {tick.symbol for tick in ticks}
    if len(symbols) > 1:
        _skip(market, at, "mixed_symbols", f"semboller={sorted(symbols)}")
        return None
    expected_symbols = symbols_for([market.asset])
    if not expected_symbols:
        _skip(market, at, "unknown_symbol", f"asset={market.asset!r}")
        return None
    if symbols != {expected_symbols[0]}:
        _skip(market, at, "symbol_mismatch",
              f"beklenen={expected_symbols[0]!r} gelen={sorted(symbols)}")
        return None

    staleness_s = window_s if inputs.max_staleness_s is None else inputs.max_staleness_s
    gap_limit_s = (
        window_s * DEFAULT_MAX_OBSERVED_GAP_RATIO
        if inputs.max_observed_gap_s is None
        else inputs.max_observed_gap_s
    )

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
        # SAVUNMA DALI - `before_open` guard'i eklendikten sonra normal
        # akista ERISILEMEZ: strike uretilebildiyse `range_start`'ta ya da
        # oncesinde bir tick vardir, ve `at >= range_start` oldugu icin o
        # tick `at`'ten de oncedir. Yine de silinmedi; `strike_from_ticks`
        # bir gun baska bir kaynaktan strike uretirse burasi IndexError
        # yerine sayilabilir bir atlama verir. (Testi, o ihtimali taklit
        # etmek icin strike fonksiyonunu monkeypatch ediyor.)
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

    # --- sigma'nin MUTLAK ALT SINIRI. Bkz. MIN_SIGMA_PER_SQRT_S.
    # AYRI BIR SEBEP ADI: "sigma <= 0" ile "sigma yillik %1'in altinda"
    # iki farkli gercekliktir ve ikisi `bad_sigma`/`zero_sigma`
    # kovasinda toplansaydi en tehlikeli ariza bir NaN ile ayni satirda
    # dururdu.
    #
    # DIS REFERANSA IHTIYAC YOK VE BU BILINCLI: eski goreli guard,
    # referansi olculemeyen her markette sigma'yi TAMAMEN sinirsiz
    # birakiyordu.
    if sigma < MIN_SIGMA_PER_SQRT_S:
        _skip(market, at, "sigma_below_floor",
              f"sigma={sigma:.6g} < taban {MIN_SIGMA_PER_SQRT_S:.6g} "
              f"(yillik %{MIN_SIGMA_ANNUAL * 100:.1f}; olculen sigma "
              f"~yillik %{sigma * math.sqrt(SECONDS_PER_YEAR) * 100:.2f}) "
              f"({len(vol_ticks)} tick)")
        return None

    # --- GERIYE donuk gerceklesmis sigma: OLCULUR, DUSURMEZ.
    # Oran `FairValue.realized_sigma` ile disari verilir ve kapi raporu
    # bandin disina dusen gozlemleri IKI TARAF ICIN AYRI AYRI sayar.
    realized: float | None = None
    if len(vol_ticks) - 1 >= MIN_REALIZED_REFERENCE_RETURNS:
        try:
            realized = realized_sigma(vol_ticks)
        except ValueError as exc:
            # Referans URETILEMEDI. Market DUSMEZ - referansin kendi
            # arizasi sigma hakkinda hicbir sey soylemez - ama sessiz de
            # kalmaz: alan `None` durur ve sebep loglanir.
            log.warning("gerceklesmis sigma referansi uretilemedi "
                        "market=%s at=%s: %s", market.slug, at.isoformat(), exc)
            realized = None
    # --- gozlenen TWAP penceresi (yalnizca pencere acildiysa)
    window_start = market.range_end - timedelta(seconds=window_s)
    observed_mean_log = None
    observed_ticks: int | None = None
    observed_max_gap_s: float | None = None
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
        # ortasindaki bosluk ondan gorunmez. Tek bir tick, %97'si gecmis bir
        # pencerenin "gozlenen ortalamasi" olarak gecebilir ve sonuc KESIN
        # 0.0/1.0 cikar - hicbir sey bunu soylemeden. Ortalama yine bir
        # sayidir; iste bu yuzden olculmesi gerekiyor.
        #
        # Olcu: gozlenen kismin EN BUYUK KESINTISIZ boslugu. Uclar DAHIL -
        # pencere basindan ilk tick'e ve son tick'ten `until`'a olan
        # bosluklar da orneklenmemis suredir. Uclar sayilmazsa yukaridaki
        # tek-tick epizodu (bosluk tamamen SON ucta) yine gorunmez kalirdi.
        #
        # Esik `max_staleness_s` DEGIL, kendi parametresi: bkz.
        # DEFAULT_MAX_OBSERVED_GAP_RATIO. Varsayilani pencerenin ceyregidir
        # ve VARSAYILANDA GERCEKTEN TETIKLENIR.
        inside = [t for t in ticks if window_start <= t.ts <= until]
        edges = [window_start, *(t.ts for t in inside), until]
        observed_ticks = len(inside)
        observed_max_gap_s = max(
            (b - a).total_seconds() for a, b in zip(edges, edges[1:]))
        if observed_max_gap_s > gap_limit_s:
            _skip(market, at, "sparse_window",
                  f"en buyuk bosluk {observed_max_gap_s:.1f}s>{gap_limit_s:.1f}s "
                  f"({observed_ticks} tick, pencere {window_s:.0f}s)")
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
        observed_ticks=observed_ticks,
        observed_max_gap_s=observed_max_gap_s,
        realized_sigma=realized,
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
    max_observed_gap_s: float | None = None,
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
        max_observed_gap_s=max_observed_gap_s,
    )
    if inputs is None:
        return None
    return fair_value_from_inputs(inputs, vol_model)
