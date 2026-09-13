"""Kapsama tavaninin SORGUSU: dusen her market, NEDEN dustu?

BU DOSYA BIR IDDIAYI DUZYAZIDAN CIKARIP KODA KOYUYOR. "113 marketin
113'u feed boslugu ile aciklandi" cumlesi %57,3'luk kapsama tavaninin
dayanagiydi ve commit edilmis hicbir script'i, sorgusu ya da testi
yoktu. Bir tavan iddiasi, onu ureten kosum kaybolduktan sonra yalnizca
bir cumledir; burada YENIDEN URETILEBILIR hale geliyor.

HER AILE AYRI SAYILIR (tam kume: `FAMILIES`). "Feed boslugu" tek bir
sey degil:

    fiyat_feed   : spot akisindaki bosluk (RTDS). `no_ticks`,
                   `stale_spot`, `no_strike`, `sparse_window`, ...
    defter_feed  : CLOB defter akisindaki bosluk. `no_book`,
                   `stale_book`.
    defter_icerik: defter VAR ama kullanilamaz - `one_sided_book`,
                   `bad_book_price`. Bu bir BOSLUK DEGIL; akis
                   calisiyordu ve gonderdigi sey yetmedi.
    feed_disi    : akisla ILGISIZ. `no_resolution` (sonuc toplayici),
                   `bad_outcome`, `duplicate_market_id` (sema/Gamma).

Hepsi tek "feed boslugu" kovasinda toplansaydi, sonuc toplayicinin
gecikmesi bir ag arizasi gibi okunur ve tavan iddiasi yanlis SEBEBE
baglanirdi.

HER AILE KENDI AKISINDA OLCULUR. Bu dosyanin ilk yazimi, DEFTER
akisindan dusen bir marketi SPOT boslugu ile "aciklanmis" sayiyordu -
yani tek bir olcum iki ayri soruya cevap veriyordu ve cevap her zaman
"evet" cikiyordu. Artik fiyat ailesi spot boslugu ile, defter ailesi
defter boslugu ile olculuyor. HER MARKETTE TEK BIR OLCU BASILIR ve o
olcu, hukmu VEREN olcudur; yaninda hangi AKISTA ve hangi ARALIKTA
olculdugu yazar. (Bir donem iki olcu birden basiliyordu - okuyan "dogru
akista mi olculdu" diye sorabilsin diye - ama ikisinin de etiketi yoktu
ve hangisinin karari verdigi satirdan okunamiyordu.) Kendi akisinda
OLCULEBILIR bir bosluk bulunmayan market, iddianin TUTMADIGI yerdir ve
gurultulu yazilir.

HER SEBEP KENDI ARALIGINDA OLCULUR. Bunun ikinci yarisi daha inceydi
ve canli arsivde olculerek bulundu: akisi dogru sectikten sonra da arac
TEK bir spot araligini - [karar - vol_lookback_s, karar] - her sebep
icin kullaniyordu. Ama `no_strike` o araliga BAKMAZ; strike yalnizca
`range_start` ONCESINDEKI tick'lerden cikar ve 15 dakikalik bir
markette karar ani acilistan bes dakika sonradir. Besleme tam acilis
aninda dirilen dort market (epoch 1789158600) karar penceresinde 601
tick ve 1,0 s bosluk gosterdi; arac "ACIKLANAMADI" yazdi ve tavan
iddiasini olmadigi kadar kotu gosterdi. Artik sebep -> (aile, aralik)
ESLEMESI tabloda (`REASON_WINDOWS`): yeni bir sebep eklenirken aralik
SECILMEK zorunda, tabloda olmayan sebep gurultulu duser, ve olculen
aralik her rapor satirinda adiyla yazilir.

SURUKLENME KORUMASI. Bu modul sebepleri kapinin kendi yollarindan alir
(`calibration._book_top`, `fair_value_from_inputs`), ama market
dongusunu kendi yurutur. Ikisi ayrilabilir; bu yuzden audit KENDI
sayimini kapinin `ObservationSet.excluded` sayimiyla KARSILASTIRIR ve
uyusmazligi rapora yazar. Sessizce ayrilan iki sayim, bu projenin imza
defektidir.

ARSIV SALT OKUNUR ACILIR. Yazma kolu toplayicinindir; bu bir olcum
aracidir.

    python -m polybot.research.coverage_audit --data-dir data
"""
import argparse
import logging
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

from polybot.core.clock import utc_now
from polybot.feed.rtds import symbols_for
from polybot.pricing.fair_value import FairValueInputs, fair_value_from_inputs
from polybot.pricing.vol import EwmaVolModel
from polybot.research.calibration import (
    _MARKETS_SQL,
    Candidate,
    ExcludeReason,
    ResearchConfig,
    _book_top,
    _FairValueReasons,
    _fair_value_reason,
    load_research_data,
    observations_for,
    ticks_between,
)
from polybot.store.schema import MARKET_SELECT, market_from_row
from polybot.store.writer import Archive

log = logging.getLogger(__name__)

# Spot akisinda "bosluk" sayilan en kisa sessizlik.
#
# RTDS canli olcumde sembol basina ~1 Hz yayin yapiyor (docs: 91
# saniyede 535 mesaj / 6 sembol). 5 saniye, BES ardisik kayip tick
# demektir: jitter bunu uretemez. Daha kisasi (ornegin 2 sn) normal
# zamanlama dalgalanmasini "bosluk" diye sayar ve iddiayi HER ZAMAN
# dogrularmis gibi gosterirdi - yani araci islevsiz kilardi.
FEED_GAP_S = 5.0

FAMILY_PRICE = "fiyat_feed"
FAMILY_BOOK = "defter_feed"
FAMILY_BOOK_CONTENT = "defter_icerik"
FAMILY_OTHER = "feed_disi"

# Bir BOSLUK ile aciklanabilecek aileler. Otekiler (defter icerigi,
# feed disi) bir kesintiden gelmez ve "feed boslugu ile aciklandi"
# diyemezler - ne kadar buyuk bir bosluk olcersek olcelim.
GAP_FAMILIES = frozenset({FAMILY_PRICE, FAMILY_BOOK})

# AILELERIN TAM KUMESI - rapor bu sirayla basiyor ve modul basligi bu
# ada atif yapiyor. Baslik bir donem aile SAYISINI ELLE yaziyordu ve o
# sayi, hemen altindaki listeden AZDI.
FAMILIES = (FAMILY_PRICE, FAMILY_BOOK, FAMILY_BOOK_CONTENT, FAMILY_OTHER)

# --- HANGI AKIS
FEED_SPOT = "spot"
FEED_BOOK = "defter"
FEED_NONE = "-"

# --- HANGI ARALIK
#
# HER SEBEP KENDI ARALIGINDA OLCULUR. Bu dosyanin ikinci yazimi TEK bir
# spot araligi kullaniyordu - [karar - vol_lookback_s, karar] - ve bu
# aralikta olculen boslukla STRIKE hakkinda hukum veriyordu. Oysa
# `conventions.strike_from_ticks` yalnizca `range_start`'tan ONCEKI
# tick'lere bakar; 15 dakikalik bir markette karar ani acilistan bes
# dakika SONRADIR. Canli arsivde bunun tam olarak ne yaptigi olculdu:
# dort sembolde birden (epoch 1789158600) besleme tam acilis aninda
# dirildi, karar penceresinde 601 tick ve 1,0 s bosluk vardi - yani
# "acilis oncesi bombos" gercegi "karar penceresi capacik" olcusuyle
# sinandi ve dort market de ACIKLANAMADI yazildi.
#
# Her aralik ayri bir ISIMDIR ve rapor satirinda basilir: iki farkli
# aralik ayni etiketle basilirsa okuyan hangisinin olculdugunu
# soyleyemez - kusurun kendisi budur.
WINDOW_STRIKE = "acilis"        # [range_start - W, range_start]
WINDOW_SPOT = "karar_spot"      # [karar - W, karar]
WINDOW_VOL = "vol"              # [karar - vol_lookback_s, karar]
WINDOW_SETTLEMENT = "kapanis"   # [range_end - W, min(karar, range_end)]
WINDOW_SPAN = "tum_okuma"       # fiyatlamanin okudugu ARALIGIN TAMAMI
WINDOW_BOOK = "defter_karar"    # [karar - max_book_staleness_s, karar]
WINDOW_NONE = "yok"             # bir akis araligina BAGLI DEGIL
# ...ve "bu varligin RTDS sembolu YOK". `yok` ile ayni sey DEGIL:
# birincisi bir SECIMDIR (bu sebep bir sessizlikten gelmiyor), bu ise bir
# YAPILANDIRMA HATASIDIR. Ayri durmak zorundalar, cunku olculecek aralik
# ikisinde de yoktur ama YAPILACAK IS bambaskadir: biri hicbir sey,
# oteki `config.assets`i duzeltmek.
WINDOW_SYMBOL_UNMAPPED = "sembol_yok"
# ...ve "tabloda HIC YOK". `yok` ile ayni sey DEGIL: birincisi bir
# SECIMDIR (bu sebep bir sessizlikten gelmiyor), ikincisi bir
# EKSIKLIKTIR (kimse secmemis). Tek etikete cokerlerse yeni bir sebep
# eklenip eslenmedigi zaman rapor, bilincle eslenmis bir sebeple ayni
# satiri basardi.
WINDOW_UNMAPPED = "eslenmemis"

_WINDOW_FEEDS = MappingProxyType({
    WINDOW_STRIKE: FEED_SPOT,
    WINDOW_SPOT: FEED_SPOT,
    WINDOW_VOL: FEED_SPOT,
    WINDOW_SETTLEMENT: FEED_SPOT,
    WINDOW_SPAN: FEED_SPOT,
    WINDOW_BOOK: FEED_BOOK,
    WINDOW_NONE: FEED_NONE,
    WINDOW_SYMBOL_UNMAPPED: FEED_NONE,
    WINDOW_UNMAPPED: FEED_NONE,
})

# SEBEP -> (AILE, ARALIK). Tek tablo, cunku ikisi ayri sozluklerde
# dursaydi yeni bir sebep AILESINI secip ARALIGINI secmeden eklenebilir
# ve sessizce bir varsayilana duserdi. Burada aralik, sebebi ureten
# KORUMANIN gercekten baktigi araliktir; bir sebep eklerken sorulacak
# soru "bu koruma hangi tick'lere bakiyor" sorusudur.
#
# Tabloda OLMAYAN bir sebep `feed_disi` + `eslenmemis` duser: hicbir
# zaman aciklanmaz, hukmu `olculemedi` olur (kesinti disi DEGIL - o bir
# secimdir, bu bir eksikliktir) ve raporda kendi adiyla gurultulu
# durur. Sessiz bir varsayilan aralik, olculmemis bir seyi olculmus
# gibi gosterirdi.
REASON_WINDOWS: Mapping[str, tuple[str, str]] = MappingProxyType({
    # Strike `range_start`'tan ONCEKI tick'lerden cikar (bkz.
    # `conventions.strike_from_ticks`): karar ani bu aralikta DEGILDIR.
    "no_strike": (FAMILY_PRICE, WINDOW_STRIKE),
    "bad_strike": (FAMILY_PRICE, WINDOW_STRIKE),
    "stale_strike": (FAMILY_PRICE, WINDOW_STRIKE),
    # Spot KARAR aninda okunur ve tazeligi `window_s` ile sinanir
    # (`fair_value_from_inputs`: spot_age_s > staleness_s).
    "stale_spot": (FAMILY_PRICE, WINDOW_SPOT),
    "no_spot": (FAMILY_PRICE, WINDOW_SPOT),
    "bad_spot_price": (FAMILY_PRICE, WINDOW_SPOT),
    # Sigma yalnizca [karar - vol_lookback_s, karar] tick'lerinden.
    "zero_sigma": (FAMILY_PRICE, WINDOW_VOL),
    "bad_sigma": (FAMILY_PRICE, WINDOW_VOL),
    "vol_unavailable": (FAMILY_PRICE, WINDOW_VOL),
    # Sigma MUTLAK tabanin altinda (bkz.
    # `fair_value.MIN_SIGMA_PER_SQRT_S`). Ailesi ve araligi eskisiyle
    # AYNI - sigma yine yalnizca vol penceresinden cikiyor - degisen tek
    # sey, sinirin bir ORAN degil MUTLAK bir taban olmasi.
    "sigma_below_floor": (FAMILY_PRICE, WINDOW_VOL),
    # ARTIK URETILMEYEN SEBEP, ESLEMESI BILEREK DURUYOR: canli arsivde
    # bu adla dusmus 5 market var ve eski bir kosumun ciktisi bu araca
    # verildiginde sebep "eslenmemis" diye gurultu cikarmamali. Yeni
    # sebep (`sigma_below_floor`) ustte, KENDI satirinda duruyor.
    "sigma_far_from_realized": (FAMILY_PRICE, WINDOW_VOL),
    # Gozlenen TWAP penceresi: `range_end` ONCESI, karar aninda genelde
    # HENUZ ACILMAMISTIR - o zaman aralik olculemez ve bu ayri bir
    # hukumdur (bkz. VERDICT_UNMEASURABLE).
    "sparse_window": (FAMILY_PRICE, WINDOW_SETTLEMENT),
    "no_observed_ticks": (FAMILY_PRICE, WINDOW_SETTLEMENT),
    "bad_observed_price": (FAMILY_PRICE, WINDOW_SETTLEMENT),
    # Fiyatlamaya HIC tick gitmedi: okunan araligin TAMAMI bos.
    "no_ticks": (FAMILY_PRICE, WINDOW_SPAN),
    # Fiyat ailesinden ama bir SESSIZLIKLE ilgisi yok: akis calisiyordu,
    # gonderdigi tick baska bir varligindi. Olculecek aralik YOKTUR ve
    # bu marketler bir feed boslugu ile aciklanamaz.
    "mixed_symbols": (FAMILY_PRICE, WINDOW_NONE),
    "symbol_mismatch": (FAMILY_PRICE, WINDOW_NONE),
    "unknown_symbol": (FAMILY_PRICE, WINDOW_NONE),
    # Varligin RTDS karsiligi YOK: olculecek bir spot akisi da yok.
    # OLCUM YAPILMAZ ve hukum "aciklandi" OLAMAZ - bkz.
    # `WINDOW_SYMBOL_UNMAPPED`.
    str(ExcludeReason.SYMBOL_UNMAPPED): (FAMILY_PRICE,
                                         WINDOW_SYMBOL_UNMAPPED),
    # Defter akisi kendi araliginda olculur (`_book_top` bayatlik esigi).
    str(ExcludeReason.NO_BOOK): (FAMILY_BOOK, WINDOW_BOOK),
    str(ExcludeReason.STALE_BOOK): (FAMILY_BOOK, WINDOW_BOOK),
    # Defter VARDI, kullanilamadi: bu bir bosluk degil.
    str(ExcludeReason.ONE_SIDED_BOOK): (FAMILY_BOOK_CONTENT, WINDOW_NONE),
    str(ExcludeReason.BAD_BOOK_PRICE): (FAMILY_BOOK_CONTENT, WINDOW_NONE),
    # Akisla ILGISIZ: sonuc toplayici ve sema.
    str(ExcludeReason.NO_RESOLUTION): (FAMILY_OTHER, WINDOW_NONE),
    str(ExcludeReason.BAD_OUTCOME): (FAMILY_OTHER, WINDOW_NONE),
    str(ExcludeReason.DUPLICATE_MARKET_ID): (FAMILY_OTHER, WINDOW_NONE),
    str(ExcludeReason.NO_FAIR_VALUE): (FAMILY_OTHER, WINDOW_NONE),
})


def _check_reason_windows() -> None:
    """Tablo, aile ile AKIS arasindaki sozu tutuyor mu? (import aninda)

    Bir defter sebebine spot araligi verilirse arac, dususu YANLIS
    akista olcer - bu dosyanin ilk yaziminin defektiydi ve o zaman
    testle yakalanmisti. Simdi eslemenin kendisi, tek tek sebepler
    yerine burada sinaniyor: yeni bir satir yanlis akisa baglanirsa
    modul IMPORT EDILEMEZ.
    """
    allowed = {
        FAMILY_PRICE: (FEED_SPOT, FEED_NONE),
        FAMILY_BOOK: (FEED_BOOK,),
        FAMILY_BOOK_CONTENT: (FEED_NONE,),
        FAMILY_OTHER: (FEED_NONE,),
    }
    for reason, (family, window) in REASON_WINDOWS.items():
        if window not in _WINDOW_FEEDS:
            raise ValueError(f"{reason!r}: tanimsiz aralik {window!r}")
        if family not in allowed:
            raise ValueError(f"{reason!r}: tanimsiz aile {family!r}")
        feed = _WINDOW_FEEDS[window]
        if feed not in allowed[family]:
            raise ValueError(
                f"{reason!r}: {family} ailesi {allowed[family]} akisinda "
                f"olculur, {window!r} araligi {feed!r} akisindadir")


_check_reason_windows()


_UNMAPPED = (FAMILY_OTHER, WINDOW_UNMAPPED)


def reason_family(reason: str) -> str:
    return REASON_WINDOWS.get(reason, _UNMAPPED)[0]


def reason_window(reason: str) -> str:
    """Bu sebep HANGI aralikta olculur? Tabloda yoksa: `eslenmemis`.

    "Eslenmemis" ile "bir araliga bagli degil" AYRI etiketlerdir; bkz.
    `WINDOW_UNMAPPED`.
    """
    return REASON_WINDOWS.get(reason, _UNMAPPED)[1]


def window_feed(window: str) -> str:
    return _WINDOW_FEEDS[window]


# OLCULEMEME SEBEPLERI - hepsi ayri bir gercek ve rapor satirinda
# ayri ayri yazilir. Tek bir "olculemedi" metni hepsini ayni cumleye
# cokertirdi: eslenmemis bir sebep (insan isi), bir akis araligina hic
# bagli olmayan sebep, penceresi bilinmeyen bir market (Gamma/sema
# isi), daha acilmamis bir pencere (hicbir isi yok, bu normaldir) ve
# RTDS sembolu olmayan bir varlik (yapilandirma hatasi) ayni satiri
# basardi.
#
# SAYI YAZILMAZ, LISTE ADLANDIRILIR: tam kume `UNMEASURABLE_REASONS`
# ve rapor metinleri o ada atif yapar. Bu blok bir donem "uc ayri
# ariza" diyordu, altinda DORDU vardi; sonra besincisi eklendi ve
# "DORDUNCU AD" diye etiketlendi. Elle tutulan bir sayi, bu dosyanin
# var olus sebebi olan kusurun ta kendisini uretiyordu.
UNMEASURABLE_UNMAPPED = "sebep_eslenmemis"
UNMEASURABLE_NO_WINDOW = "sebep_bir_araliga_bagli_degil"
UNMEASURABLE_NO_TWAP_WINDOW = "twap_penceresi_bilinmiyor"
UNMEASURABLE_WINDOW_NOT_OPEN = "pencere_acilmamis"
# ...ve varligin RTDS sembolu yok. Bu bir YAPILANDIRMA HATASIDIR ve
# otekilerle ayni satiri basamaz.
#
# OLCULEN KUSUR: `rtds.symbols_for` tanimadigi varlik icin BOS LISTE
# dondurur; market `no_ticks` ile duser, `(fiyat_feed, tum_okuma)`
# eslenir ve `_max_gap_s((), lo, hi)` pencerenin TAMAMINI bosluk sayar.
# Sonuc: besleme KUSURSUZ akarken o varligin butun marketleri "feed
# boslugu ile ACIKLANDI" sayilir, `main()` sifirla doner ve tavan
# iddiasi oldugundan IYI gorunur - aracin var olus amacinin TERSI.
UNMEASURABLE_SYMBOL_UNMAPPED = "sembol_eslenmemis"

# OLCULEMEME SEBEPLERININ TAM KUMESI - prosaya bir SAYI yerine bu AD
# yazilir. Bir `UNMEASURABLE_*` sabiti eklenip buraya yazilmazsa test
# duser (`test_every_UNMEASURABLE_name_is_in_the_canonical_tuple`),
# yani kume sessizce eksik kalamaz.
UNMEASURABLE_REASONS = (
    UNMEASURABLE_UNMAPPED,
    UNMEASURABLE_NO_WINDOW,
    UNMEASURABLE_NO_TWAP_WINDOW,
    UNMEASURABLE_WINDOW_NOT_OPEN,
    UNMEASURABLE_SYMBOL_UNMAPPED,
)


def window_bounds(
    window: str,
    *,
    range_start: datetime,
    range_end: datetime,
    decided: datetime,
    window_s: float | None,
    vol_lookback_s: float,
    book_staleness_s: float,
) -> tuple[datetime, datetime] | str:
    """Araligin [lo, hi] sinirlari; OLCULEMIYORSA SEBEBI (str).

    Sebep bir sifir DEGILDIR ve tek bir `None` de degildir: olculememek
    `UNMEASURABLE_REASONS` kadar ayri gercektir ve hepsi rapora kendi
    adiyla girer. Sifir dondurulseydi olculemeyen bir market
    "bosluksuz", yani iddianin tutmadigi yer gibi okunurdu; tek bir
    `None` dondurulseydi hepsi tek cumleye cokerdi.
    """
    if window == WINDOW_UNMAPPED:
        return UNMEASURABLE_UNMAPPED
    if window == WINDOW_SYMBOL_UNMAPPED:
        return UNMEASURABLE_SYMBOL_UNMAPPED
    if window == WINDOW_NONE:
        return UNMEASURABLE_NO_WINDOW
    if window == WINDOW_VOL:
        return decided - timedelta(seconds=vol_lookback_s), decided
    if window == WINDOW_BOOK:
        return decided - timedelta(seconds=book_staleness_s), decided
    # Kalan araliklarin hepsi TWAP penceresine bagli; pencere yoksa
    # (bad_window) olculemezler.
    if not window_s or window_s <= 0:
        return UNMEASURABLE_NO_TWAP_WINDOW
    if window == WINDOW_STRIKE:
        return range_start - timedelta(seconds=window_s), range_start
    if window == WINDOW_SPOT:
        return decided - timedelta(seconds=window_s), decided
    if window == WINDOW_SETTLEMENT:
        lo = range_end - timedelta(seconds=window_s)
        hi = min(decided, range_end)
        # Karar ani kapanis penceresinden ONCEDIR: pencere bu markette
        # hic acilmadi, yani olculecek bir sey yok - bir bosluk degil.
        return (lo, hi) if hi > lo else UNMEASURABLE_WINDOW_NOT_OPEN
    if window == WINDOW_SPAN:
        return min(range_start - timedelta(seconds=window_s),
                   decided - timedelta(seconds=vol_lookback_s)), decided
    raise ValueError(f"aralik sinirlari tanimsiz: {window!r}")


# Bir dususun halleri - TAM KUMESI `VERDICTS`, "aciklanamadi" olanlar
# `UNEXPLAINED_VERDICTS`. Prosaya bir SAYI yazilmaz: bu blok bir donem
# hallerin sayisini ELLE yaziyordu ve o sayi, altindaki listeden AZDI.
VERDICT_EXPLAINED = "aciklandi"
VERDICT_OFF_FEED = "kesinti_disi"      # sebep bir kesintiden gelmiyor
VERDICT_NO_GAP = "bosluksuz"           # olculdu, bosluk yok
VERDICT_UNMEASURABLE = "olculemedi"    # olculebilir aralik yok
# ...ve BIR YAPILANDIRMA HATASI. "Olculemedi" ile ayni sayacta
# duramaz: birincisinde yapilacak is YOKTUR (pencere acilmamis),
# burada bir INSAN `config.assets`i duzeltmek zorundadir. Tek sayaca
# cokselerdi, sessizce bozuk bir yapilandirma "olagan" gorunurdu.
VERDICT_MISCONFIGURED = "yapilandirma_hatasi"
# ...ve ARACIN KENDISI SURUKLENIYOR. Sebep esleme tablosunda YOK: ya
# audit kapinin yolundan baska bir cevap aldi (`audit_ile_kapi_ayristi`),
# ya da defter sebebi adlandirilamadi (`bilinmeyen_defter`).
#
# OLCULEN KUSUR: bu hal `olculemedi` sayacinda, "pencere daha acilmamis"
# ile AYNI SATIRDA duruyordu ve ozet DIKKAT cumlesi yalnizca ikincisini
# adlandiriyordu. Ikisi bambaska ISLERDIR: biri hicbir sey yapmayi
# gerektirmez (olagan), oteki bir INSANIN eslemeyi tamamlamasini ya da
# audit ile kapinin neden ayristigini bulmasini gerektirir.
VERDICT_DRIFT = "surukleniyor"

# HUKUMLERIN TAM KUMESI ve "aciklanamadi" olanlar - ikisi de KODDAN
# turer, prosadan degil. Bir `VERDICT_*` sabiti eklenip buraya
# yazilmazsa test duser.
VERDICTS = (
    VERDICT_EXPLAINED,
    VERDICT_OFF_FEED,
    VERDICT_NO_GAP,
    VERDICT_UNMEASURABLE,
    VERDICT_MISCONFIGURED,
    VERDICT_DRIFT,
)
UNEXPLAINED_VERDICTS = tuple(v for v in VERDICTS if v != VERDICT_EXPLAINED)


def verdict_for(
    family: str, window: str, max_gap_s: float | None,
    threshold: float = FEED_GAP_S, *, unmeasurable: str | None = None,
) -> str:
    """Bu dusus, sebebin KENDI araligindaki bir boslukla aciklaniyor mu?

    HER SEBEP KENDI AKISINDA VE KENDI ARALIGINDA OLCULUR. Ilk yazim
    defter ailesini SPOT boslugu ile sinayordu; ikinci yazim spot
    ailesinin TAMAMINI karar penceresiyle sinayordu. Ikisi de ayni
    kusurdu: tek bir olcum iki ayri soruya cevap veriyordu.
    """
    if (window == WINDOW_SYMBOL_UNMAPPED
            or unmeasurable == UNMEASURABLE_SYMBOL_UNMAPPED):
        # OLCUM YAPILMADI VE YAPILAMAZ: olculecek bir spot akisi yok.
        # Bir boslugun BUYUKLUGU burada hicbir sey soylemez - bos bir
        # tick listesinde pencerenin TAMAMI "bosluk" cikar ve iddia
        # kendi kendini dogrularrdi.
        return VERDICT_MISCONFIGURED
    if window == WINDOW_UNMAPPED:
        # ESLENMEMIS SEBEP "kesinti disi" DEGILDIR. Kimse bu sebebin
        # hangi araliga bagli oldugunu secmedi, yani ailesi de bir
        # varsayimdir; "bir kesintiden gelmiyor" demek, yapilmamis bir
        # secimi yapilmis gibi gostermek olurdu.
        #
        # "Olculemedi" de DEGILDIR: orada yapilacak is yoktur (pencere
        # acilmamis), burada bir INSAN ISI vardir.
        return VERDICT_DRIFT
    if family not in GAP_FAMILIES:
        return VERDICT_OFF_FEED
    if window == WINDOW_NONE or max_gap_s is None:
        return VERDICT_UNMEASURABLE
    return VERDICT_EXPLAINED if max_gap_s >= threshold else VERDICT_NO_GAP


@dataclass(frozen=True)
class DroppedMarket:
    """Dusen tek bir market: sebebi, SEBEBIN ARALIGI ve o aralikta olculen
    bosluk."""
    market_id: str
    slug: str
    decided_at: datetime
    reason: str
    family: str
    feed: str
    window: str
    # Olculemeyen aralikta ikisi de `None` - SIFIR DEGIL - ve NEDEN
    # olculemedigi `unmeasurable` alaninda ADIYLA durur.
    observations: int | None
    max_gap_s: float | None
    unmeasurable: str | None
    verdict: str

    @property
    def explained(self) -> bool:
        return self.verdict == VERDICT_EXPLAINED

    def line(self) -> str:
        # HANGI ARALIGIN olculdugu HER SATIRDA yazilir. Onceki bicim
        # "bosluk=1.0s" yaziyor ve hangi araligi olctugunu soylemiyordu;
        # iki farkli aralik ayni etiketle basiliyordu.
        if self.max_gap_s is None:
            measure = f"OLCULEMEDI: {self.unmeasurable}".ljust(41)
        else:
            measure = (f"gozlem={self.observations:<5} "
                       f"bosluk={self.max_gap_s:7.1f}s").ljust(41)
        verdict = ("aciklandi" if self.explained
                   else f"ACIKLANAMADI({self.verdict})")
        return (f"    {self.slug:<34} {self.reason:<26} "
                f"{self.family:<14} "
                f"olcum={self.feed:>6}/{self.window:<13} "
                f"{measure}  {verdict}")


@dataclass(frozen=True)
class CoverageAudit:
    markets_completed: int
    measured: int
    dropped: tuple[DroppedMarket, ...]
    by_reason: Mapping[str, int]
    by_family: Mapping[str, int]
    # ACIKLANAMAMAK TEK BIR SEY DEGIL: tam kume `UNEXPLAINED_VERDICTS`
    # ve her biri AYRI SAYILIR. Ilk yazimda hepsi tek `unexplained`
    # sayacinda topluyordu ve o sayac, her birinin yanlis olabilecegi
    # TEK bir cumleyi besliyordu:
    #   kesinti disi        : sebep bir KESINTIDEN gelmiyor (sonuc
    #                         toplayici, sema, ya da defter vardi ama
    #                         kullanilamadi)
    #   bosluksuz           : sebep bir kesinti ailesinden, KENDI
    #                         araliginda OLCULDU ve bosluk cikmadi -
    #                         iddianin TUTMADIGI yer
    #   olculemedi          : sebep bir kesinti ailesinden AMA bagli
    #                         oldugu aralik olculemiyor - iddianin hic
    #                         SINANMADIGI yer. HANGI olculememe sebebi
    #                         oldugu `by_unmeasurable`da ve DIKKAT
    #                         satirinda ADIYLA durur; buraya sabit bir
    #                         parantez yazmak - bir donem "pencere hic
    #                         acilmamis, ya da sebep bir sessizlikle
    #                         ilgili degil" yaziliydi - o sayacin
    #                         TASIMADIGI bir iddiaydi ve ayni diff onu
    #                         YANILTICI oldugu icin RAPORDAN silmisti.
    #   yapilandirma_hatasi : varligin RTDS sembolu YOK - olculecek bir
    #                         akis da yok; bir INSAN `config.assets`i
    #                         duzeltmek zorunda.
    #   surukleniyor        : sebep esleme tablosunda YOK; audit ile
    #                         kapi ayrismis ya da bir sebep
    #                         adlandirilamamis - yine INSAN ISI.
    # Her birini duzeltmek AYRI istir: tavani baska bir sebeple
    # aciklamak, iddiayi geri almak, olcumu duzeltmek, yapilandirmayi
    # duzeltmek, eslemeyi tamamlamak.
    by_verdict: Mapping[str, int]
    # Hangi aralikta kac market olculdu. Iki farkli aralik ayni etiketle
    # basilmasin diye aralik adlari burada da gorunur.
    by_window: Mapping[str, int]
    # HANGI OLCULEMEME SEBEBI KAC KEZ. Tek bir "olculemedi" sayisi,
    # bir SURUKLENME isaretini olagan bir "pencere acilmamis" ile ayni
    # satira toplardi.
    by_unmeasurable: Mapping[str, int]
    # Kapinin KENDI sayimi (sebep -> adet) ve bu audit ile FARKI.
    gate_counts: Mapping[str, int]
    mismatch: Mapping[str, tuple[int, int]]
    feed_gap_s: float
    # RTDS sembolu bulunamayan varliklarin ADLARI (bos ise yok).
    unmapped_assets: tuple[str, ...] = ()

    @property
    def explained(self) -> int:
        return self.by_verdict.get(VERDICT_EXPLAINED, 0)

    @property
    def unexplained_off_feed(self) -> int:
        return self.by_verdict.get(VERDICT_OFF_FEED, 0)

    @property
    def unexplained_no_gap(self) -> int:
        return self.by_verdict.get(VERDICT_NO_GAP, 0)

    @property
    def unexplained_unmeasurable(self) -> int:
        return self.by_verdict.get(VERDICT_UNMEASURABLE, 0)

    @property
    def misconfigured(self) -> int:
        return self.by_verdict.get(VERDICT_MISCONFIGURED, 0)

    @property
    def drifted(self) -> int:
        return self.by_verdict.get(VERDICT_DRIFT, 0)

    def causes_of(self, verdict: str) -> list[tuple[str, int]]:
        """Bir hukmun altindaki OLCULEMEME sebepleri (cok -> az).

        "ARALIK NEDEN OLCULEMEDI" sorusunun ekseni budur:
        `pencere_acilmamis` (olagan) ile `twap_penceresi_bilinmiyor`
        (sema isi) ayni `reason`dan gelebilir, yani bu ayrimi `reason`
        TASIYAMAZ.

        Her DIKKAT satiri YALNIZCA kendi sebeplerini adlandirir: ozet
        cumlesi baska bir hukmun sebebini sayarsa, okuyan yanlis isi
        yapar.
        """
        return self._counts_of(verdict, lambda d: d.unmeasurable)

    def reasons_of(self, verdict: str) -> list[tuple[str, int]]:
        """Bir hukmun altindaki DUSUS SEBEPLERI (cok -> az).

        SURUKLENME satirinin ekseni budur ve `causes_of` ile AYNI SEY
        DEGIL - OLCULEN KUSUR: surukleme hukmune dusen her sebep
        (`audit_ile_kapi_ayristi`, `bilinmeyen_defter`) esleme
        tablosunda olmadigi icin `window_bounds`tan AYNI
        `sebep_eslenmemis` adini aliyor, yani `causes_of` o satirda HER
        ZAMAN `sebep_eslenmemis=N` basardi. Satirin kendi cumlesi "ya
        ... ya ..." diyor; sayinin hangisi oldugunu SOYLEMESI sart,
        cunku ikisi ayri INSAN ISIDIR.
        """
        return self._counts_of(verdict, lambda d: d.reason)

    def _counts_of(self, verdict: str, key) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        for d in self.dropped:
            if d.verdict != verdict:
                continue
            name = key(d)
            if name:
                counts[name] = counts.get(name, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

    @property
    def unexplained(self) -> int:
        return len(self.dropped) - self.explained

    @property
    def coverage(self) -> float | None:
        if self.markets_completed <= 0:
            return None
        return self.measured / self.markets_completed

    def describe(self) -> str:
        lines = ["=== KAPSAMA SORGUSU ==="]
        cover = ("olculemedi" if self.coverage is None
                 else f"{self.coverage:.1%}")
        lines.append(
            f"tamamlanmis {self.markets_completed} market: "
            f"{self.measured} olculdu, {len(self.dropped)} dustu "
            f"(kapsama {cover})")
        if self.mismatch:
            # SURUKLENME: audit ile kapi ayni soruya farkli cevap
            # veriyorsa en az biri yanlistir ve okuyan hangisi
            # olduguna karar veremez.
            lines.append("UYUSMAZLIK - audit sayimi kapinin sayimini "
                         "TUTMUYOR (sebep: audit / kapi):")
            for reason, (mine, theirs) in sorted(self.mismatch.items()):
                lines.append(f"    {reason:<26} {mine} / {theirs}")
        else:
            lines.append("audit sayimi kapinin sayimiyla birebir uyusuyor")
        lines.append(f"aile dagilimi (bosluk esigi {self.feed_gap_s:g}s):")
        for family in FAMILIES:
            lines.append(f"    {family:<12} {self.by_family.get(family, 0)}")
        # HANGI ARALIK KAC KEZ OLCULDU. Tek bir "spot boslugu" satiri,
        # acilis penceresinde olculen bir dususle karar penceresinde
        # olculen bir dususu ayni sayiya toplardi.
        lines.append("secilen aralik dagilimi (akis/aralik):")
        for window, count in sorted(self.by_window.items(),
                                    key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"    {window:<22} {count}")
        if self.by_unmeasurable:
            # OLCULEMEME SEBEPLERI AYRI AYRI. "olculemedi" tek sayisi
            # `UNMEASURABLE_REASONS` kadar ayri gercegi tasiyor ve
            # bunlarin her biri farkli bir is gerektiriyor.
            lines.append("olculemeyen aralik dagilimi (sebep -> adet):")
            for cause, count in sorted(self.by_unmeasurable.items(),
                                       key=lambda kv: (-kv[1], kv[0])):
                lines.append(f"    {cause:<32} {count}")
        elif self.dropped:
            # BOLUMUN YOKLUGU ile "hicbiri olculemedi degil" ayni sey
            # DEGIL. Ustteki tablolar (`aile`, `aralik`) kosulsuz
            # basiliyor; bu bolum sessizce atlansaydi okuyan "sayildi mi"
            # diye soramazdi.
            lines.append("olculemeyen aralik yok: dusen her market kendi "
                         "araliginda OLCULDU")
        else:
            # HIC DUSEN MARKET YOKKEN "dusen her market OLCULDU" demek,
            # BOS BIR KUME hakkinda olumlu bir cumle kurmaktir: sifir
            # olcum, tam kapsama gibi okunurdu. Ustelik rapor o kosumda
            # ayni anda "dusen market yok" da diyordu - birbirini
            # yalanlayan iki satir.
            lines.append("olculemeyen aralik yok: dusen market YOK, yani "
                         "olculecek bir aralik da yok")
        lines.append("sebep dagilimi:")
        for reason, count in sorted(self.by_reason.items(),
                                    key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"    {reason:<26} {count}")
        if self.dropped:
            lines.append("dusen marketler:")
            lines.extend(d.line() for d in self.dropped)
        lines.append(
            f"SONUC: {self.explained} / {len(self.dropped)} dusen market "
            f"feed boslugu ile ACIKLANDI")
        if self.unexplained_off_feed:
            lines.append(
                f"DIKKAT - {self.unexplained_off_feed} market BIR KESINTIDEN "
                f"GELMEYEN bir sebeple dustu (sonuc toplayici, sema, ya da "
                f"defter vardi ama kullanilamadi). Bu marketler icin kapsama "
                f"tavani feed boslugu ile GEREKCELENDIRILEMEZ; tavanin baska "
                f"bir aciklamasi olmali.")
        if self.unexplained_no_gap:
            lines.append(
                f"DIKKAT - {self.unexplained_no_gap} market bir kesinti "
                f"ailesinden dustu, SEBEBIN KENDI ARALIGINDA olculdu AMA "
                f"{self.feed_gap_s:g}s'lik bir bosluk BULUNMADI. Iddia tam "
                f"bu marketlerde TUTMUYOR: sebep akisin sessizliginde degil "
                f"baska yerde.")
        if self.drifted:
            # SEBEP ADIYLA, olculememe sebebiyle DEGIL: surukleme
            # hukmune dusen her sebep ayni `sebep_eslenmemis` adini
            # tasiyor ve o ad, satirin sordugu "HANGI insan isi"
            # sorusunu cevaplayamiyordu.
            detail = ", ".join(f"{reason}={count}" for reason, count
                               in self.reasons_of(VERDICT_DRIFT))
            lines.append(
                f"DIKKAT - SURUKLENME: {self.drifted} market, esleme "
                f"tablosunda KARSILIGI OLMAYAN bir sebeple dustu "
                f"({detail or 'sebep adi yok'}). Bu marketlerin hangi "
                f"aralikta olculecegini kimse SECMEDI; ailesi de bir "
                f"varsayimdir. Ya audit kapinin yolundan baska bir cevap "
                f"aliyor ya da bir sebep adlandirilamadi - ikisi de INSAN "
                f"ISIDIR ve 'pencere henuz acilmamis' ile ayni sey DEGIL.")
        if self.misconfigured:
            # BOS BIR VARLIK ADI, ADI OLMAYAN BIR VARLIKLA AYNI
            # GORUNMEZ. `", ".join(("",))` bos bir dize uretir ve
            # "(...)" parantezi ic ici sessizlesirdi: okuyan hangi
            # varligi duzeltecegini degil, adin okunamadigini bile
            # goremezdi.
            assets = ", ".join(a or "(bos varlik adi)"
                               for a in self.unmapped_assets)
            assets = assets or "varlik adi okunamadi"
            lines.append(
                f"DIKKAT - YAPILANDIRMA HATASI: {self.misconfigured} market, "
                f"RTDS karsiligi OLMAYAN bir varliktan geliyor ({assets}). "
                f"Bu marketlerde spot akisi OLCULMEDI - olculemez de: "
                f"sembol yok. Besleme kusursuz aksa bile bu marketler "
                f"aciklanamaz ve tavan iddiasina KATILMAZ. Yapilacak is "
                f"`config.assets`i (ya da `rtds.RTDS_SYMBOLS`i) "
                f"duzeltmektir; bir bosluk beklemek DEGIL.")
        if self.unexplained_unmeasurable:
            # SEBEPLER ADIYLA VE SAYISIYLA - ve YALNIZCA BU HUKMUN
            # sebepleri. Onceki bicimde cumle sabit bir parantez
            # tasiyordu ("pencere hic acilmamis, ya da...") ve o
            # parantez, ayni sayaca dusen SURUKLENME isaretini de
            # kapsiyormus gibi okunuyordu.
            detail = ", ".join(f"{cause}={count}" for cause, count
                               in self.causes_of(VERDICT_UNMEASURABLE))
            lines.append(
                f"DIKKAT - {self.unexplained_unmeasurable} market bir "
                f"kesinti ailesinden dustu AMA sebebinin bagli oldugu "
                f"aralik OLCULEMEDI ({detail or 'sebep adi yok'}). Bu "
                f"marketlerde iddia tutmuyor DEGIL - hic SINANMADI; ikisi "
                f"ayri islerdir.")
        if not self.dropped:
            lines.append("dusen market yok - iddia edilecek bir tavan da yok.")
        elif not self.unexplained:
            # SART `unexplained`E BAGLI. Onceki bicimde bu satir
            # `unexplained_no_gap`in `else` dalindaydi, yani YALNIZCA
            # kesinti disi dusen marketler oldugunda hem "DIKKAT ... BIR
            # KESINTIDEN GELMEYEN" hem de "aciklanamayan market yok"
            # basiliyordu - ayni kosumda birbirini yalanlayan iki satir.
            lines.append(
                "aciklanamayan market yok: tavan iddiasi bu kosumda TUTUYOR.")
        return "\n".join(lines)


def _max_gap_s(
    ticks: Sequence, lo: datetime, hi: datetime
) -> tuple[int, float]:
    """Pencerede EN BUYUK kesintisiz spot boslugu (uclar DAHIL).

    Uclar sayilmazsa, penceresinde tek tick olan bir market "bosluk yok"
    gorunurdu - yani tam da olcmek istedigimiz epizot gorunmez olurdu.
    """
    inside = ticks_between(ticks, lo, hi)
    edges = [lo, *(t.ts for t in inside), hi]
    biggest = max((b - a).total_seconds() for a, b in zip(edges, edges[1:]))
    return len(inside), biggest


def _book_gap_s(
    archive: Archive, token_id: str, lo: datetime, hi: datetime
) -> tuple[int, float]:
    """Defter akisindaki EN BUYUK kesintisiz bosluk (uclar DAHIL).

    Spot boslugunun ikizi ve AYRI OLMAK ZORUNDA: defterden dusen bir
    marketi spot boslugu ile aciklamak, cevabi bilinen bir soru sormaktir.
    """
    rows = archive.query_params(
        "SELECT DISTINCT ts FROM books WHERE token_id = ? "
        "AND ts >= ? AND ts <= ? ORDER BY ts", [token_id, lo, hi])
    stamps = [r[0] for r in rows]
    edges = [lo, *stamps, hi]
    return len(stamps), max(
        (b - a).total_seconds() for a, b in zip(edges, edges[1:]))


def audit_coverage(
    archive: Archive, config: ResearchConfig | None = None
) -> CoverageAudit:
    """Dusen her marketi SEBEBIYLE ve kendi spot boslugu ile listeler."""
    config = config or ResearchConfig()
    now = config.now or utc_now()
    data = load_research_data(archive, config)
    candidate = Candidate(config.conventions[0], config.vol_halflife_s)
    obs_set = observations_for(data, candidate, config)
    measured_ids = {o.market_id for o in obs_set.observations}

    rows = archive.query(_MARKETS_SQL)
    seen: dict[str, int] = {}
    for row in rows:
        seen[row[0]] = seen.get(row[0], 0) + 1
    resolutions = {
        market_id: outcome for market_id, outcome
        in archive.query("SELECT market_id, outcome FROM resolutions")
    }
    markets_by_id = {m.market_id: m for m in data.markets}

    capture = _FairValueReasons()
    fv_log = logging.getLogger("polybot.pricing.fair_value")
    fv_log.addHandler(capture)
    previous_level, previous_propagate = fv_log.level, fv_log.propagate
    fv_log.setLevel(logging.WARNING)
    fv_log.propagate = False

    vol_model = EwmaVolModel(halflife_s=candidate.vol_halflife_s)
    dropped: list[DroppedMarket] = []
    by_reason: dict[str, int] = {}
    # RTDS karsiligi olmayan varliklar ADIYLA raporlanir: "kac market"
    # bir yapilandirma hatasini duzeltmeye yetmez, HANGI VARLIK yeter.
    unmapped_assets: set[str] = set()
    completed = 0
    try:
        for row in rows:
            market_id, slug, asset, horizon_s, range_start, range_end = row[:6]
            if horizon_s != config.horizon_s:
                continue                       # kapinin ufku disinda
            if range_end > now:
                continue                       # henuz bitmemis
            completed += 1
            if market_id in measured_ids:
                continue

            reason = _reason_for(
                market_id, seen, resolutions, data, markets_by_id,
                archive, config, capture, vol_model,
                candidate.convention)
            decided = data.decisions.get(
                market_id,
                range_end - timedelta(seconds=config.decision_lead_s))
            family = reason_family(reason)
            window = reason_window(reason)
            feed = window_feed(window)
            # SEBEBIN KENDI ARALIGI. Onceki yazim her sebep icin TEK bir
            # araligi - karar penceresini - olcuyordu ve strike hakkinda
            # o aralikla hukum veriyordu; strike o araliga BAKMAZ.
            bounds = window_bounds(
                window,
                range_start=range_start, range_end=range_end,
                decided=decided, window_s=row[6],
                vol_lookback_s=config.vol_lookback_s,
                book_staleness_s=config.max_book_staleness_s,
            )
            count: int | None = None
            gap: float | None = None
            unmeasurable: str | None = None
            if isinstance(bounds, str):
                unmeasurable = bounds
                if bounds == UNMEASURABLE_SYMBOL_UNMAPPED:
                    unmapped_assets.add(str(asset))
            else:
                lo, hi = bounds
                if feed == FEED_BOOK:
                    count, gap = _book_gap_s(archive, row[7], lo, hi)
                else:
                    symbols = symbols_for([asset])
                    if not symbols:
                        # IKINCI SAVUNMA HATTI. Sebep eslemesi bu
                        # marketleri zaten `WINDOW_SYMBOL_UNMAPPED`e
                        # gonderiyor; buraya bir gun baska bir yoldan
                        # duserlerse yine OLCUM YAPILMAZ. Bos bir tick
                        # listesinde `_max_gap_s` pencerenin TAMAMINI
                        # bosluk sayar ve dususu "aciklanmis" gosterir -
                        # yani arac, sinamasi gereken iddiayi dogrular.
                        unmeasurable = UNMEASURABLE_SYMBOL_UNMAPPED
                        unmapped_assets.add(str(asset))
                    else:
                        ticks = data.ticks.get(symbols[0], ())
                        count, gap = _max_gap_s(ticks, lo, hi)
            verdict = verdict_for(family, window, gap,
                                  unmeasurable=unmeasurable)
            by_reason[reason] = by_reason.get(reason, 0) + 1
            dropped.append(DroppedMarket(
                market_id=market_id, slug=slug, decided_at=decided,
                reason=reason, family=family, feed=feed, window=window,
                observations=count, max_gap_s=gap,
                unmeasurable=unmeasurable, verdict=verdict))
    finally:
        fv_log.removeHandler(capture)
        fv_log.setLevel(previous_level)
        fv_log.propagate = previous_propagate

    by_family: dict[str, int] = {}
    by_verdict: dict[str, int] = {}
    by_window: dict[str, int] = {}
    by_unmeasurable: dict[str, int] = {}
    for d in dropped:
        by_family[d.family] = by_family.get(d.family, 0) + 1
        by_verdict[d.verdict] = by_verdict.get(d.verdict, 0) + 1
        key = f"{d.feed}/{d.window}"
        by_window[key] = by_window.get(key, 0) + 1
        if d.unmeasurable:
            by_unmeasurable[d.unmeasurable] = (
                by_unmeasurable.get(d.unmeasurable, 0) + 1)

    gate_counts = dict(obs_set.excluded)
    mismatch = {
        reason: (by_reason.get(reason, 0), gate_counts.get(reason, 0))
        for reason in set(by_reason) | set(gate_counts)
        if by_reason.get(reason, 0) != gate_counts.get(reason, 0)
    }
    return CoverageAudit(
        markets_completed=completed,
        measured=len(measured_ids),
        dropped=tuple(dropped),
        by_reason=MappingProxyType(by_reason),
        by_family=MappingProxyType(by_family),
        by_verdict=MappingProxyType(by_verdict),
        by_window=MappingProxyType(by_window),
        by_unmeasurable=MappingProxyType(by_unmeasurable),
        gate_counts=MappingProxyType(gate_counts),
        mismatch=MappingProxyType(mismatch),
        feed_gap_s=FEED_GAP_S,
        unmapped_assets=tuple(sorted(unmapped_assets)),
    )


def _reason_for(
    market_id, seen, resolutions, data, markets_by_id,
    archive, config, capture, vol_model, convention,
) -> str:
    """Tek bir marketin dusme sebebi - KAPININ KENDI yollarindan.

    Metadata kontrolleri burada tekrarlanir (ucu de tek satirlik), ama
    iki PAHALI ve ince karar - defter ustu ve fair value - kapinin
    kullandigi fonksiyonlarin ta kendisiyle verilir. Kopyalansalardi
    audit, kapinin olctugunden baska bir seyi olcmeye baslardi.
    """
    if seen.get(market_id, 0) > 1:
        return str(ExcludeReason.DUPLICATE_MARKET_ID)
    outcome = resolutions.get(market_id)
    if outcome is None:
        return str(ExcludeReason.NO_RESOLUTION)
    if outcome not in ("Up", "Down"):
        return str(ExcludeReason.BAD_OUTCOME)

    market = markets_by_id.get(market_id)
    at = data.decisions[market_id]
    if market is None:
        # Defter asamasinda dustu; sebebi kapinin kendi fonksiyonundan
        # yeniden sorulur (yalnizca DUSEN marketler icin, yani saglam
        # yolda maliyeti yok).
        full = _full_market(archive, market_id)
        if full is None:
            return str(ExcludeReason.DUPLICATE_MARKET_ID)
        _, reason, _ = _book_top(
            archive, full.token_up, at, config.max_book_staleness_s)
        return str(reason) if reason is not None else "bilinmeyen_defter"

    symbols = symbols_for([market.asset])
    if not symbols:
        # KAPIYLA AYNI SIRADA VE AYNI ADLA (bkz.
        # `calibration.observations_for`). Ikisi ayrisirsa `mismatch`
        # ateslerdi - ama asil kusur, ikisinin HEMFIKIR BICIMDE YANLIS
        # olmasiydi: her iki uc da bunu `no_ticks` sayiyordu.
        return str(ExcludeReason.SYMBOL_UNMAPPED)
    ticks = data.ticks.get(symbols[0], ())
    window_s = float(market.twap_window_s or 0)
    lo = min(market.range_start - timedelta(seconds=window_s),
             at - timedelta(seconds=config.vol_lookback_s))
    capture.take()
    fair = fair_value_from_inputs(
        FairValueInputs(market=market, at=at, convention=convention,
                        ticks=ticks_between(ticks, lo, at),
                        vol_lookback_s=config.vol_lookback_s),
        vol_model,
    )
    if fair is None:
        return _fair_value_reason(capture.take())
    # Fiyat URETILDI ama gozlem yok: kapi bu marketi baska bir asamada
    # dusurmus demektir ve bu bir SURUKLENME isareti - sessiz kalmaz.
    return "audit_ile_kapi_ayristi"


def _full_market(archive: Archive, market_id: str):
    # SUTUN LISTESI TEK KAYNAKTAN ve satir ADLARLA cozuluyor: elle
    # yazilmis dort kopya siralari AYRISMISTI (bkz. `MARKET_COLUMNS`).
    rows = archive.query_params(
        f"{MARKET_SELECT} WHERE market_id = ?", [market_id])
    if not rows:
        return None
    return market_from_row(rows[0])


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m polybot.research.coverage_audit`.

    Arsivi SALT-OKUNUR acar. Aciklanamayan market varsa SIFIR DISI doner:
    bir CI adimi tavan iddiasinin hala tuttugunu ciktiyi ayristirmadan
    gorebilmeli.
    """
    parser = argparse.ArgumentParser(
        description="Kapsama tavani iddiasini yeniden uretir.")
    parser.add_argument("--data-dir", default="data", type=Path)
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    logging.basicConfig(level=logging.ERROR)
    archive = Archive(args.data_dir, read_only=True)
    try:
        audit = audit_coverage(archive)
        print(audit.describe())
    finally:
        archive.close()
    return 1 if audit.unexplained else 0


if __name__ == "__main__":
    raise SystemExit(main())
