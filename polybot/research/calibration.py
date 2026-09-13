"""Olasilik tahminlerinin olculmesi: Brier, guvenilirlik egrisi, walk-forward.

BU MODUL TEK BASINA BIR SAYI URETMEZ, KARSILASTIRMA URETIR. Modelin Brier
skoru tek basina anlamsizdir: 0.18 iyi mi kotu mu, ancak AYNI marketlerde
piyasa fiyatinin Brier skoru yaninda gorulunce belli olur. Bu yuzden her
gozlem ikisini birden tasir (`Observation.model_prob`, `.market_prob`) ve
biri uretilemediginde gozlem HIC uretilmez - modelin fiyatladigi ama
piyasanin fiyatlanamadigi bir alt kume, kiyasi sessizce modelin lehine
carpitirdi.

ATLANAN MARKET SAYILIR. `collect_observations` her marketi ya bir gozleme
cevirir ya da bir SEBEPLE dusurur; sebepler `ObservationSet.excluded`
icinde sayilir. Dusen marketler gorunmezse "500 marketin 480'i uygun"
ile "500 marketin 480'i veri eksikligiyle atildi" ayni raporu uretirdi.
"""
import bisect
import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType

from polybot.core.clock import utc_now
from polybot.core.types import Market, PriceTick
from polybot.feed.rtds import symbols_for
from polybot.pricing.conventions import StrikeConvention
from polybot.pricing.fair_value import FairValueInputs, fair_value_from_inputs
from polybot.pricing.twap_digital import forward_effective_sigma
from polybot.pricing.vol import EwmaVolModel
from polybot.store.schema import MARKET_SELECT, market_from_row
from polybot.store.writer import Archive

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReliabilityBin:
    """Guvenilirlik egrisinin tek bir olasilik araligi.

    `mean_prob` ve `observed_rate` KOVA BOSKEN None'dir, 0.0 DEGIL.
    0.0 "bu aralikta hic Up cikmadi" demektir - yani olculmus bir sonuc;
    bos kova ise "bu aralikta hic tahmin yok", yani olculmemis. Ikisini
    ayni sayiyla gostermek, modelin hic girmedigi bolgeyi mukemmel
    kalibre edilmis gibi gosterirdi.
    """

    lower: float
    upper: float
    count: int
    mean_prob: float | None
    observed_rate: float | None


def _validate_pairs(
    probs: Sequence[float], outcomes: Sequence[int]
) -> list[tuple[float, int]]:
    """Olasilik/sonuc ciftlerini dogrular.

    BOZUK GIRDI SESSIZCE GECMEZ. NaN bir olasilik her karsilastirmada
    False doner: aralik kontrolunu gecer, skoru NaN yapar ve `NaN <
    market_brier` de False oldugu icin kanit kapisi "model piyasayi
    yenemedi" der. Dogru sebep degil - ve yanlis sebep, sebepsizlikten
    daha kotudur.
    """
    if len(probs) != len(outcomes):
        raise ValueError(
            f"olasilik ve sonuc sayisi esit olmali: {len(probs)} != {len(outcomes)}"
        )
    if not probs:
        raise ValueError("bos girdi uzerinde skor hesaplanamaz")
    pairs: list[tuple[float, int]] = []
    for i, (p, y) in enumerate(zip(probs, outcomes, strict=True)):
        value = float(p)
        if not math.isfinite(value):
            raise ValueError(f"probs[{i}] sonlu olmali: {p!r}")
        if not 0.0 <= value <= 1.0:
            raise ValueError(f"probs[{i}] 0 ile 1 arasinda olmali: {p!r}")
        # `y not in (0, 1)` bool ve 1.0'i da kabul eder (True == 1).
        if y not in (0, 1):
            raise ValueError(f"outcomes[{i}] 0 ya da 1 olmali: {y!r}")
        pairs.append((value, int(y)))
    return pairs


def brier_score(probs: Sequence[float], outcomes: Sequence[int]) -> float:
    """Ortalama kare hata: (1/N) * sum (p_i - y_i)^2.

    0 mukemmel, 1 tam ters, 0.25 her seye 0.5 demek. Bos girdide
    ValueError - sifir donmek "mukemmel tahmin" demek olurdu ve bir kanit
    kapisinda bu, veri yoklugunu en iyi haber gibi gosterirdi.
    """
    pairs = _validate_pairs(probs, outcomes)
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs)


def reliability_curve(
    probs: Sequence[float], outcomes: Sequence[int], bins: int = 10
) -> list[ReliabilityBin]:
    """Olasiligi esit genislikte kovalara ayirip gozlenen orani olcer.

    BOS KOVALAR DA DONER. Modelin hic tahmin uretmedigi bolge, egriyi
    okuyan icin en degerli bilgidir: orada model hakkinda HICBIR SEY
    bilmiyoruz. Kovayi listeden dusurmek o bilgiyi silerdi ve egri
    "her yerde iyi" gorunurdu.

    Kovalar [lower, upper) yarim aciktir; SON kova 1.0'i ICERIR - yoksa
    kesin (1.0) tahminler egriden sessizce duserdi.
    """
    if bins < 1:
        raise ValueError(f"kova sayisi en az 1 olmali: {bins}")
    pairs = _validate_pairs(probs, outcomes)

    width = 1.0 / bins
    sums = [0.0] * bins
    hits = [0] * bins
    counts = [0] * bins
    for p, y in pairs:
        # min(): p == 1.0 icin index bins olurdu; son kova kapalidir.
        idx = min(int(p / width), bins - 1)
        sums[idx] += p
        hits[idx] += y
        counts[idx] += 1

    curve: list[ReliabilityBin] = []
    for i in range(bins):
        n = counts[i]
        curve.append(ReliabilityBin(
            lower=i * width,
            # Son kovanin ust ucu TAM 1.0: i*width aritmetigi 0.9999...
            # verebilir ve "1.0 hangi kovada" sorusu kayan noktaya kalirdi.
            upper=1.0 if i == bins - 1 else (i + 1) * width,
            count=n,
            mean_prob=None if n == 0 else sums[i] / n,
            observed_rate=None if n == 0 else hits[i] / n,
        ))
    return curve


# =====================================================================
#  Arsivden gozleme: hangi marketler olculebilir, hangileri NEDEN degil
# =====================================================================

DEFAULT_HORIZON_S = 900
DEFAULT_DECISION_LEAD_S = 30.0
DEFAULT_VOL_HALFLIFE_S = 60.0
DEFAULT_VOL_LOOKBACK_S = 600.0
DEFAULT_MAX_BOOK_STALENESS_S = 30.0
DEFAULT_FOLDS = 4
DEFAULT_MIN_TRAIN = 100
DEFAULT_MIN_TEST = 50

# --- ILERIYE donuk sigma referansinin OLCULEBILIR sayilma sartlari ------
#
# Referans, karar ani ile `range_end` arasindaki (15dk marketlerde 90 s)
# kuadratik varyasyondan cikar. O aralik SEYREK orneklendiginde tahmin
# sistematik olarak KUCUK cikar - gorulmeyen hareket varyansa girmez -
# ve boyle bir sayi "model fazla emin" gibi okunurdu. Yani eksik
# ornekleme, bu referansi HER ZAMAN modelin aleyhine degil, okuyani
# YANILTACAK yonde bozar.
#
# NEDEN 30 GETIRI: gerceklesmis varyansin goreli standart hatasi
# ~sqrt(2/n); n=30'da %26. `fair_value.MIN_REALIZED_REFERENCE_RETURNS`
# ile AYNI sayi ve AYNI gerekce, ama AYRI SABIT: biri geriye donuk
# 600 s'lik pencereyi, oteki ileriye donuk 90 s'lik pencereyi baglar ve
# tek sabit olsalardi birini degistiren otekini sessizce degistirirdi.
FORWARD_SIGMA_MIN_RETURNS = 30

# Karar ani ile `range_end` arasinda kabul edilen EN BUYUK KESINTISIZ
# bosluk, o araligin orani olarak. Uclar DAHIL (karar anindan ilk
# tick'e ve son tick'ten `range_end`e olan bosluklar da orneklenmemis
# suredir).
#
# `fair_value.DEFAULT_MAX_OBSERVED_GAP_RATIO` ile ayni sayi ve ayni
# gerekce ("ortalamanin hicbir kesintisiz ceyregi orneklenmemis
# olamaz"), yine AYRI SABIT: o esik FIYAT URETIMINI baglar, bu esik bir
# OLCUMUN yayinlanmasini. Tek sabit olsalardi bir kapsama karari sessizce
# bir fiyatlama karari olurdu.
FORWARD_SIGMA_MAX_GAP_RATIO = 0.25

# Polymarket CLOB'un fiyat izgarasi. Gecerli emir fiyatlari 0.001 ile
# 0.999 arasindadir; 1.0 (ve 0.0) izgara DISIDIR.
#
# BU SABIT BIR ESIK DEGIL, BIR OLCUM: `_book_top` tek tarafli bir
# defterin eksik tarafinin GELMEDIGINI mi yoksa OLAMAYACAGINI mi
# ayirmak icin kullaniyor. Alis 0.999'daysa uzerinde gecerli fiyat
# kalmamistir - o defterin satis tarafi eksik degildir, imkansizdir.
CLOB_PRICE_TICK = 0.001


class ExcludeReason(StrEnum):
    """Bir marketin gozleme DONUSMEME sebepleri.

    HER SEBEP AYRI SAYILIR. Tek bir "atlandi" sayaci, "sonuc gelmemis"
    ile "defter bayat" ile "sigma sifir" arasindaki farki silerdi; ucu
    de bambaska isler (birincisi sonuc toplayicinin, ikincisi
    toplayicinin, ucuncusu feed'in sorunu).

    `FAIR_VALUE_*` sebepleri `polybot.pricing.fair_value`'nun kendi
    `reason=` etiketlerinden gelir; bkz. `_FairValueReasons`.
    """
    DUPLICATE_MARKET_ID = "duplicate_market_id"
    NO_RESOLUTION = "no_resolution"          # sonuc arsivde yok
    BAD_OUTCOME = "bad_outcome"              # "Up"/"Down" disi deger
    NO_FAIR_VALUE = "no_fair_value"          # sebebi okunamadi (asagiya bkz.)
    NO_BOOK = "no_book"                      # token icin hic defter satiri yok
    STALE_BOOK = "stale_book"                # en yeni goruntu esikten eski
    # Bayatlik penceresinin TAMAMINDA iki tarafli goruntu yok VE en yeni
    # goruntunun var olan tarafi izgara kenarinda degil: piyasanin fiyati
    # bir aralikta, ama o aralik bir kotasyon sayilamayacak kadar genis.
    # Bkz. `_book_top`.
    ONE_SIDED_BOOK = "one_sided_book"
    BAD_BOOK_PRICE = "bad_book_price"        # 0-1 disi ya da capraz defter
    # Marketin varliginin RTDS'te karsiligi YOK (`rtds.symbols_for` bos
    # liste dondurur). BU BIR YAPILANDIRMA HATASIDIR, bir besleme
    # kesintisi DEGIL - ve ikisi ayni sayacta duramaz.
    #
    # OLCULEN KUSUR: bu market sessizce `no_ticks` sayiliyordu. "Akis
    # sustu" ile "bu varligin sembolu hic yok" tek sebebe cokuyordu ve
    # denetim araci, pencerenin TAMAMINI bosluk olcup marketi "feed
    # boslugu ile ACIKLANDI" sayiyordu: besleme KUSURSUZ akarken tavan
    # iddiasi oldugundan IYI gorunuyordu.
    SYMBOL_UNMAPPED = "sembol_eslenmemis"


# `_fair_value_reason` icin; bkz. oradaki cakisma korumasi.
_EXCLUDE_VALUES = frozenset(str(r) for r in ExcludeReason)


class FilterReason(StrEnum):
    """Bir satirin ADAY BILE OLMAMA sebepleri - `ExcludeReason` DEGIL.

    IKI SAYAC, IKI AYRI SORU. "Henuz bitmemis market" ya da "15dk olmayan
    market" eksik veri DEGILDIR; biri beklemektedir, oteki bu kapinin
    sorusu disindadir. Ayni kovaya atilsalardi `sample_size + dusen =
    tamamlanmis` esitligi bozulur ve "kapsama" orani sessizce yanlis
    cikardi - ustelik her zaman IYI yonde, cunku payda sisirilirdi.

    BURAYA `@dataclass` KOYMAYIN. Bir kez konuldu (bir yama, alttaki
    `Observation`in dekoratorunu bu sinifa kaydirdi) ve sonucu tam olarak
    bu sinifin onlemek icin var oldugu seydi: dataclass BOS bir alan
    demetinden `__eq__`/`__hash__` uretir, yani IKI UYE AYNI ANAHTAR olur
    ve `filtered` sozlugu iki sayimi tek satirda toplar. Ustelik `str`
    kendi `__ne__`'sini getirdigi icin ayni iki uye icin `a == b` de
    `a != b` de True donuyordu - yani tutarsizlik, esitligi hangi yonden
    sorduguna gore gizleniyordu. Canli arsivde (5 dakikalik marketler VE
    bitmemis bir 15 dakikalik market) rapor tek satir basti ve okuyan
    insan o sayiyi saf `wrong_horizon` sandi. Hicbir sey hata vermedi:
    toplamlar dogru kaldi, yalnizca AYRIM kayboldu.
    """
    NOT_ENDED = "not_ended"            # aralik henuz bitmemis
    WRONG_HORIZON = "wrong_horizon"    # bu kapinin ufku disinda


@dataclass(frozen=True)
class Observation:
    """Tek bir marketin tek bir karar anindaki olculebilir hali.

    MODEL VE PIYASA AYNI SATIRDA. Biri uretilemediyse satir HIC uretilmez:
    modelin fiyatlayabildigi ama piyasanin okunamadigi marketlerden olusan
    bir alt kume, kiyasi sessizce modelin lehine carpitirdi.

    `vol_ticks` ve `vol_span_s` DENETIM icindir (Gorev 5'in R1'i): sigma'nin
    besleme yogunlugundan kirlenip kirlenmedigi ancak sigma ile tick
    yogunlugu YAN YANA durursa gorulebilir.

    `book_sides` ve `book_age_s` de DENETIM icindir ve AYNI sebeple:
    `market_prob` uc ayri yoldan gelebiliyor (karar anindaki iki tarafli
    defter; ayni pencerede daha eski bir iki tarafli defter; izgara
    kenarindaki tek tarafli defter). Ucu de gecerli ama AYNI DEGIL, ve
    tek bir `market_prob` sayisi ucunu de ayni sekle sokardi. `book_ask`
    1.0 ya da `book_bid` 0.0 ise o taraf GOZLENMIS bir emir degil izgara
    sinriridir - `book_sides` bunu soyleyen tek alandir.
    """

    market_id: str
    slug: str
    token_up: str
    token_down: str
    range_start: datetime
    range_end: datetime
    decided_at: datetime
    outcome: int                 # 1 = Up, 0 = Down
    model_prob: float
    market_prob: float
    convention: str
    sigma: float
    spot: float
    strike: float
    book_bid: float
    book_ask: float
    vol_ticks: int
    vol_span_s: float
    # "two_sided" | "bid_only" | "ask_only"
    book_sides: str = "two_sided"
    book_age_s: float = 0.0
    # sigma / AYNI PENCEREDEKI agirliksiz GERIYE donuk gerceklesmis
    # sigma. BU ALAN "SIGMA FAZLA KUCUK MU" SORUSUNU CEVAPLAMAZ.
    #
    # Olctugu sey AGIRLIKLANDIRMA SECIMIDIR: EWMA ile ayni penceredeki
    # agirliksiz tahminciyi karsilastirir, yani kisa yari omurlu
    # tahmincinin VOL KUMELENMESININ ne kadarini yakaladigini. Sabit
    # volda oran 0.999, kuvvetli kumelenmede 0.71 cikiyor - ve ayni
    # rejimde geriye donuk referansin KENDISI, fiyatlamanin ihtiyaci
    # olan ileriye donuk sigma'yi 1.13-1.78 kat SISIRIYOR
    # (docs/ARASTIRMA_SECIM_YANLILIGI.md, D4).
    #
    # "Sigma fazla kucuk mu" sorusunun referansi ILERIYE donuk etkin
    # sigma'dir; bkz. `sigma_forward_ratio`. Ikisi AYRI SORULARDIR ve
    # tek sayiya cokturulemezler.
    #
    # Referans olculemediyse `None` - 1.0 DEGIL, cunku 1.0 "olculdu ve
    # tam uyuyor" demektir.
    sigma_realized_ratio: float | None = None
    # sigma / ILERIYE donuk ETKIN sigma (bkz.
    # `twap_digital.forward_effective_sigma`). "SIGMA FAZLA KUCUK MU"
    # SORUSUNUN CEVAPLANABILECEGI TEK EKSEN BUDUR:
    #
    #     > 1  model piyasayi oldugundan OYNAK gordu (sigma fazla BUYUK)
    #     < 1  model oldugundan SAKIN gordu (sigma fazla KUCUK)
    #
    # `sigma_realized_ratio` ILE AYNI SORUYU CEVAPLAMAZ ve ondan
    # sistematik olarak FARKLIDIR: sentetik olcumde ayni tahminci geriye
    # gore 0.917, ileriye gore 1.038 uretti (D4). Iki alanin tek sayiya
    # cokmesi ya da hangisinin hangi soruyu cevapladiginin
    # belirsizlesmesi bu olcum hattinin imza kusurudur.
    #
    # BAKIS-ILERISI DEGIL, CUNKU FIYATA GIRMEZ: karar anindan SONRAKI
    # tick'lerden hesaplanir ve yalnizca KAPANMIS marketlerin sonradan
    # olculmesinde kullanilir. Fiyatlama yoluna hicbir sekilde baglanmaz.
    #
    # TEK MARKET ICIN COK GURULTULU (90 s'lik bir kuadratik varyasyon):
    # yalnizca MEDYANI raporlanir, market basina hukum verilmez.
    #
    # Olculemediyse `None` - ve market DUSMEZ.
    sigma_forward_ratio: float | None = None


@dataclass(frozen=True)
class ObservationSet:
    """Gozlemler + NEDEN dusen marketlerin sayimi.

    `excluded` her zaman raporlanir. Bir kanit kapisinin uretebilecegi en
    kotu "gecti", sessizce atilmis marketlerin uzerinde duranidir.
    """

    observations: tuple[Observation, ...]
    excluded: Mapping[str, int]
    filtered: Mapping[str, int]
    markets_seen: int

    @property
    def excluded_total(self) -> int:
        return sum(self.excluded.values())

    @property
    def coverage(self) -> float | None:
        """Tamamlanmis marketlerin kaci gozleme donustu. Payda 0 ise None."""
        if self.markets_seen <= 0:
            return None
        return len(self.observations) / self.markets_seen

    def model_brier(self) -> float | None:
        if not self.observations:
            return None
        return brier_score([o.model_prob for o in self.observations],
                           [o.outcome for o in self.observations])

    def market_brier(self) -> float | None:
        if not self.observations:
            return None
        return brier_score([o.market_prob for o in self.observations],
                           [o.outcome for o in self.observations])


@dataclass(frozen=True)
class ResearchConfig:
    """Kalibrasyonun TUM knob'lari - hicbiri koda gomulu degil.

    KARAR ANI. Her market tek bir anda fiyatlanir: TWAP penceresi
    ACILMADAN `decision_lead_s` saniye once. Neden orasi:
      - Sonuc hala gercekten belirsiz (pencere acilmamis, Var > 0).
      - Bir maker kotasyonunun hala dolma sansi var.
      - "Market basina tek gozlem" kurali sayesinde `sample_size` ile
        "500 tamamlanmis market" ayni seyi sayar. Market basina birden
        cok an alinsaydi 500 gozlem 40 marketten gelebilirdi ve sartin
        anlami sessizce degisirdi.

    `conventions` ve `vol_halflives_s` ADAY IZGARASIDIR; walk-forward
    hangisinin kullanilacagini EGITIM penceresinde secer. Tam ornek
    uzerinde secmek, secimin kendisini bir in-sample uydurmaya cevirirdi.

    `now` yalnizca test icindir: "tamamlanmis market" tanimi duvar saatine
    baglidir ve testin bunu sabitlemesi gerekir.
    """

    horizon_s: int = DEFAULT_HORIZON_S
    decision_lead_s: float = DEFAULT_DECISION_LEAD_S
    vol_halflife_s: float = DEFAULT_VOL_HALFLIFE_S
    vol_lookback_s: float = DEFAULT_VOL_LOOKBACK_S
    max_book_staleness_s: float = DEFAULT_MAX_BOOK_STALENESS_S
    conventions: tuple[StrikeConvention, ...] = (
        StrikeConvention.SPOT_AT_OPEN, StrikeConvention.TWAP_AT_OPEN)
    vol_halflives_s: tuple[float, ...] = (30.0, 60.0, 120.0)
    folds: int = DEFAULT_FOLDS
    min_train: int = DEFAULT_MIN_TRAIN
    min_test: int = DEFAULT_MIN_TEST
    now: datetime | None = None

    def __post_init__(self) -> None:
        """Bozuk knob KOD hatasidir - veri eksigi degil, yani ValueError.

        Ornegin negatif bir `decision_lead_s`, karar anini `range_end`in
        OTESINE iter: fiyatlama pencereyi kapali gorur, varyans sifira
        duser ve model her markette KESIN bir 0/1 uretir. Sessizce
        "mukemmel model" cikardi.
        """
        if self.horizon_s <= 0:
            raise ValueError(f"horizon_s pozitif olmali: {self.horizon_s}")
        for name in ("decision_lead_s", "vol_halflife_s", "vol_lookback_s",
                     "max_book_staleness_s"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} pozitif ve sonlu olmali: {value}")
        if not self.conventions:
            raise ValueError("en az bir strike konvansiyonu gerekli")
        if not self.vol_halflives_s:
            raise ValueError("en az bir vol yari omru gerekli")
        # TEKRAR EDEN ADAY SESSIZCE KAYBOLUR: `per_candidate` sozluk
        # anahtari olarak `Candidate` kullaniyor, yani ayni (konvansiyon,
        # yari omur) cifti ikinci kez verildiginde izgara sessizce
        # kuculur ve "6 aday denendi" raporu yanlis olur.
        if len(set(self.conventions)) != len(self.conventions):
            raise ValueError(f"konvansiyon tekrar ediyor: {self.conventions}")
        if len(set(self.vol_halflives_s)) != len(self.vol_halflives_s):
            raise ValueError(
                f"vol yari omru tekrar ediyor: {self.vol_halflives_s}")
        for halflife in self.vol_halflives_s:
            if not math.isfinite(halflife) or halflife <= 0.0:
                raise ValueError(f"vol yari omru pozitif olmali: {halflife}")
        if self.folds < 1:
            raise ValueError(f"folds en az 1 olmali: {self.folds}")
        if self.min_train < 1 or self.min_test < 1:
            raise ValueError(
                f"min_train/min_test en az 1 olmali: "
                f"{self.min_train}/{self.min_test}")
        if self.now is not None and (
                self.now.tzinfo is None
                or self.now.tzinfo.utcoffset(self.now) is None):
            raise ValueError("now timezone-aware olmali")

    def candidates(self) -> tuple["Candidate", ...]:
        return tuple(
            Candidate(convention=c, vol_halflife_s=h)
            for c in self.conventions for h in self.vol_halflives_s
        )


@dataclass(frozen=True)
class Candidate:
    """Walk-forward'in EGITIMDE sectigi model secenegi."""
    convention: StrikeConvention
    vol_halflife_s: float

    def label(self) -> str:
        return f"{self.convention.value}/hl={self.vol_halflife_s:g}s"


class _FairValueReasons(logging.Handler):
    """`fair_value`'nun `reason=` etiketini YAKALAR.

    `compute_fair_value` uydurma fiyat uretmek yerine `None` doner ve
    sebebini WARNING olarak loglar. Kanit kapisinin "her dusen marketi
    SEBEBIYLE say" kurali icin o sebep gerekli; tek bir
    `no_fair_value` kovasi, "sigma sifir" (donmus feed) ile "strike yok"
    (eksik tarih) arasindaki farki silerdi.

    BAGIMLILIK UZAK VE BILEREK TEST EDILIYOR: `_skip` mesaji
    "fair value uretilmedi [reason=%s ..." bicimindedir ve sebep ilk
    args'tir. Bicim degisirse buradaki yakalama sessizce bosa duserdi -
    bu yuzden `tests/research/test_calibration.py` sebebin GERCEKTEN
    yakalandigini sinar.
    """

    _PREFIX = "fair value uretilmedi"

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.reason: str | None = None

    def emit(self, record: logging.LogRecord) -> None:
        if not str(record.msg).startswith(self._PREFIX):
            return
        if record.args:
            self.reason = str(record.args[0])

    def take(self) -> str | None:
        reason, self.reason = self.reason, None
        return reason


@dataclass(frozen=True)
class BookQuote:
    """Piyasanin `at` anindaki kotasyonu - ve o kotasyonun NEREDEN geldigi.

    `sides`:
        "two_sided" : gozlenmis alis VE satis. `age_s` kullanilan
                      goruntunun yasi; 0 degilse kotasyon karar aninin
                      kendisinden degil, ayni bayatlik penceresindeki daha
                      eski bir goruntuden geliyor.
        "bid_only"  : satis tarafi IZGARADA YOK (alis izgaranin son
                      basamaginda). `ask` 1.0'dir ve gozlenmis bir emir
                      DEGILDIR, izgara sinridir.
        "ask_only"  : ayni sey ters yonde; `bid` 0.0'dir.

    `mid` uc durumda da ayni bicimde hesaplanir, ama uc durum AYNI DEGIL
    ve `sides` olmadan ayirt edilemezlerdi.
    """

    bid: float
    ask: float
    age_s: float
    sides: str

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0

    @property
    def width(self) -> float:
        """Piyasa fiyatinin icinde bulundugu araligin genisligi."""
        return self.ask - self.bid


@dataclass(frozen=True)
class ResearchData:
    """Arsivden BIR KEZ okunan her sey.

    Aday izgarasi (konvansiyon x yari omur) ayni marketleri tekrar tekrar
    fiyatlar; her aday icin DuckDB'ye donmek ayni satirlari onlarca kez
    okumak olurdu. Okuma burada biter, hesap `observations_for`'da baslar.
    """

    markets: tuple[Market, ...]
    outcomes: Mapping[str, int]
    decisions: Mapping[str, datetime]
    ticks: Mapping[str, tuple[PriceTick, ...]]
    book_top: Mapping[str, BookQuote]
    excluded: Mapping[str, int]
    filtered: Mapping[str, int]
    markets_seen: int
    book_queries: int = 0
    # market_id -> ILERIYE donuk ETKIN sigma (saniye^-0.5). Olculemeyen
    # market ANAHTAR TASIMAZ.
    #
    # BURADA TICK DEGIL SKALER DURUYOR VE BU BILINCLI: karar anindan
    # SONRAKI tick'ler `ticks` icine konsaydi `observations_for`in
    # dilimleme korumasi tek bir hatayla delinebilir ve backtest
    # sessizce iyilesirdi. Skaler bir sayi fiyatlama yoluna girecek bir
    # sekle sahip DEGILDIR.
    forward_sigma: Mapping[str, float] = MappingProxyType({})


def _count(counter: dict[str, int], reason: str) -> None:
    counter[reason] = counter.get(reason, 0) + 1


# SUTUN LISTESI TEK KAYNAKTAN (`store.schema.MARKET_SELECT`). Elle
# yazilmis dort kopya siralari AYRISMISTI; bkz. `MARKET_COLUMNS` yorumu.
_MARKETS_SQL = f"{MARKET_SELECT} ORDER BY range_end, slug"


def quote_from_snapshot(
    bids: Sequence[float], asks: Sequence[float]
) -> tuple[float, float, str] | str:
    """TEK bir defter goruntusunden kotasyon: `(bid, ask, sides)` ya da sebep.

    IKI YUZEY, TEK KURAL. Ayni karar hem kanit kapisinda
    (`_book_top`) hem panonun fair value grafiginde
    (`api/server.py::_top_at`) veriliyor. Iki yerde iki kopya dursaydi
    biri degistiginde oteki sessizce eski kurala gore cizmeye devam
    ederdi - ve grafik, kapinin olctugu marketi "kotasyon yok" diye
    gosterirdi.

    Donusler:
        (bid, ask, "two_sided")  gozlenmis iki taraf
        (bid, 1.0, "bid_only")   satis izgarada YOK (alis son basamakta)
        (0.0, ask, "ask_only")   alis izgarada YOK (satis ilk basamakta)
        ExcludeReason            olculemez; sebebiyle
    """
    if bids and asks:
        bid, ask = max(bids), min(asks)
        if not (0.0 < bid < 1.0 and 0.0 < ask < 1.0) or ask <= bid:
            return str(ExcludeReason.BAD_BOOK_PRICE)
        return bid, ask, "two_sided"
    if bids and not asks:
        bid = max(bids)
        # Alis izgaranin son basamagindaysa uzerinde gecerli bir satis
        # fiyati KALMAMISTIR: eksik taraf gelmemis degil, imkansiz.
        if 1.0 - CLOB_PRICE_TICK <= bid < 1.0:
            return bid, 1.0, "bid_only"
        return str(ExcludeReason.ONE_SIDED_BOOK)
    if asks and not bids:
        ask = min(asks)
        if 0.0 < ask <= CLOB_PRICE_TICK:
            return 0.0, ask, "ask_only"
        return str(ExcludeReason.ONE_SIDED_BOOK)
    return str(ExcludeReason.ONE_SIDED_BOOK)


def _book_top(
    archive: Archive, token_id: str, at: datetime, max_staleness_s: float
) -> tuple[BookQuote | None, str | None, int]:
    """`at` anindaki piyasa kotasyonu; yoksa (None, sebep, sorgu sayisi).

    IKI AYRI SORU, IKI AYRI SEBEP. "Bu token icin hic defter satiri yok"
    (toplayici o token'i hic gormedi) ile "en yeni goruntu cok eski"
    (akis oldu) bambaska arizalardir. Tek bir alt sinirli sorgu ikisini de
    bos donerdi; bu yuzden bos donerse sinirsiz bir `max(ts)` sorgusu
    ayrimi yapar - ve YALNIZCA o zaman kosar, saglikli yolda maliyeti yok.

    PENCERE ARANIR, PENCERENIN SON SATIRINA BAKILMAZ. `max_staleness_s`
    zaten "bu kadar eski bir defter piyasanin o andaki halini temsil eder"
    demektir. Onceki hali pencerenin YALNIZCA en yeni goruntusune bakiyor,
    o goruntu tek tarafliysa vazgeciyordu - yani politikanin kabul ettigi
    bir veri, uygulama ayrintisi yuzunden kullanilmiyordu. Canli arsivde
    olculdu (2026-09-12, 316 tamamlanmis market): karar aninda tek tarafli
    gorunen 59 marketin 32'sinde ayni 30 saniyelik pencerede iki tarafli
    bir goruntu duruyordu (medyan yas 12,8 sn). Esik GEVSEMEDI; aranan
    aralik onun ta kendisi.

    TEK TARAFLI DEFTER HER ZAMAN OLCULEMEZ DEMEK DEGILDIR. Alis
    `1 - CLOB_PRICE_TICK` (0.999) ise, uzerinde gecerli bir satis fiyati
    KALMAMISTIR: o defterin satis tarafi eksik degil IMKANSIZDIR ve
    piyasanin fiyati [0.999, 1.0] araligindadir - genisligi tek tick, yani
    iki tarafli yolun kabul ettigi EN DAR spread kadar. Boyle marketleri
    dusurmek, piyasanin en emin oldugu marketleri ornekten silmek ve kalan
    ornegi belirsiz marketlere kaydirmak olurdu; %80 kapsama sarti tam da
    bu tur bir alt kume secimine karsi var.

    Alis 0.99'da ve satis yoksa durum BASKADIR: 0.991..0.999 arasi
    fiyatlar mumkundu ve gelmedi, yani piyasanin fiyati [0.99, 1.0]
    araligindadir. Bu bir kotasyon degil bir belirsizliktir ve
    `one_sided_book` olarak DUSER.
    """
    floor = at - timedelta(seconds=max_staleness_s)
    rows = archive.query_params(
        "SELECT ts, side, price, size FROM books "
        "WHERE token_id = ? AND ts >= ? AND ts <= ? ORDER BY ts DESC",
        [token_id, floor, at],
    )
    queries = 1
    if not rows:
        queries += 1
        newest = archive.query_params(
            "SELECT max(ts) FROM books WHERE token_id = ? AND ts <= ?",
            [token_id, at],
        )
        exists = bool(newest) and newest[0][0] is not None
        return None, (ExcludeReason.STALE_BOOK if exists
                      else ExcludeReason.NO_BOOK), queries

    # Goruntuye gore grupla, YENIDEN ESKIYE. Sorgu zaten `ts DESC`
    # sirali; sozluk ekleme sirasini korudugu icin ayrica siralanmaz.
    bids: dict[datetime, list[float]] = {}
    asks: dict[datetime, list[float]] = {}
    for ts, side, price, size in rows:
        if ts not in bids:
            bids[ts], asks[ts] = [], []
        if float(size) <= 0.0:
            continue
        if side == "bid":
            bids[ts].append(float(price))
        elif side == "ask":
            asks[ts].append(float(price))

    for ts in bids:
        if not bids[ts] or not asks[ts]:
            continue
        quote = quote_from_snapshot(bids[ts], asks[ts])
        if isinstance(quote, str):
            # CAPRAZ DEFTER ARAMAYI BITIRIR. Devam edip daha eski saglam
            # bir goruntu bulmak, bir sema/feed arizasini sessizce
            # atlamak olurdu - bu modul tam da onu yapmamak icin var.
            return None, quote, queries
        bid, ask, sides = quote
        return (BookQuote(bid, ask, (at - ts).total_seconds(), sides),
                None, queries)

    # Pencerenin tamaminda iki tarafli goruntu yok. Geriye tek soru
    # kaliyor: en yeni goruntunun eksik tarafi GELMEMIS mi, yoksa
    # izgarada OLAMAZ mi?
    #
    # ASIMETRI BILINCLI: iki tarafli arama butun pencereyi tarar, izgara
    # kenari cikarimi YALNIZCA en yeni goruntuye bakar. Sebep, iki
    # cikarimin dayandigi kanitin farkli olmasi. Eski bir TAM kotasyon,
    # yeni bir goruntunun eksik tarafiyla CELISMEZ: eksik taraf gelmemistir,
    # aksini soylememistir. Izgara kenari ise YOKLUKTAN hukum verir
    # ("0.999'un ustunde fiyat kalmadi"). O yokluk yalnizca en yeni
    # goruntude gecerlidir: piyasa 0.99'a inmisse, 20 saniye onceki
    # "ustunde fiyat yok" okumasi artik dogru degildir ve kabul etmek,
    # piyasa oradan ayrildiktan sonra onun en emin halini raporlamak
    # olurdu. Muhafazakar yon de budur - supheli defter ORNEKTEN duser.
    # Sinayan test: tests/research/test_observations.py,
    # `test_the_grid_edge_reading_uses_the_NEWEST_snapshot_only`.
    newest_ts = next(iter(bids))
    quote = quote_from_snapshot(bids[newest_ts], asks[newest_ts])
    if isinstance(quote, str):
        return None, quote, queries
    bid, ask, sides = quote
    return (BookQuote(bid, ask, (at - newest_ts).total_seconds(), sides),
            None, queries)


def load_research_data(
    archive: Archive, config: "ResearchConfig | None" = None
) -> ResearchData:
    """Arsivden tamamlanmis marketleri, tick'leri ve defter ustlerini okur.

    Her dusen market bir SEBEPLE sayilir; hicbiri sessizce kaybolmaz.
    """
    config = config or ResearchConfig()
    now = config.now or utc_now()
    excluded: dict[str, int] = {}
    filtered: dict[str, int] = {}

    rows = archive.query(_MARKETS_SQL)
    resolutions = {
        market_id: outcome for market_id, outcome
        in archive.query("SELECT market_id, outcome FROM resolutions")
    }

    seen_ids: dict[str, int] = {}
    for row in rows:
        seen_ids[row[0]] = seen_ids.get(row[0], 0) + 1

    markets: list[Market] = []
    outcomes: dict[str, int] = {}
    decisions: dict[str, datetime] = {}
    markets_seen = 0
    for row in rows:
        # SATIR ADLARLA COZULUR, konumla DEGIL.
        market = market_from_row(row)
        if market.horizon_s != config.horizon_s:
            _count(filtered, FilterReason.WRONG_HORIZON)
            continue
        if market.range_end > now:
            # HENUZ BITMEMIS market "tamamlanmis" sayilmaz; sayilsaydi
            # sonucu olmadigi icin zaten dusecek ve "sonuc yok" diye
            # raporlanacakti - yani bekleyen market, eksik veri gibi
            # gorunurdu.
            _count(filtered, FilterReason.NOT_ENDED)
            continue
        markets_seen += 1
        if seen_ids.get(market.market_id, 0) > 1:
            # Ayni market_id iki slug altinda: hangi araligin dogru
            # oldugunu SECMEK, yanlis secilirse butun fiyatlari bozar.
            _count(excluded, ExcludeReason.DUPLICATE_MARKET_ID)
            continue
        outcome = resolutions.get(market.market_id)
        if outcome is None:
            _count(excluded, ExcludeReason.NO_RESOLUTION)
            continue
        if outcome not in ("Up", "Down"):
            # "Up degilse Down'dur" yazmak, taninmayan bir degeri sessizce
            # bir bahse cevirirdi.
            _count(excluded, ExcludeReason.BAD_OUTCOME)
            continue
        window_s = market.twap_window_s or 0
        decided_at = market.range_end - timedelta(
            seconds=float(window_s) + config.decision_lead_s)
        markets.append(market)
        outcomes[market.market_id] = 1 if outcome == "Up" else 0
        decisions[market.market_id] = decided_at

    ticks = _load_ticks(archive, markets, decisions, config)
    forward_sigma = _load_forward_sigma(archive, markets, decisions)

    book_top: dict[str, BookQuote] = {}
    book_queries = 0
    kept: list[Market] = []
    for market in markets:
        top, reason, queries = _book_top(
            archive, market.token_up, decisions[market.market_id],
            config.max_book_staleness_s)
        book_queries += queries
        if top is None:
            _count(excluded, str(reason))
            continue
        book_top[market.market_id] = top
        kept.append(market)

    return ResearchData(
        markets=tuple(kept),
        outcomes=MappingProxyType(dict(outcomes)),
        decisions=MappingProxyType(dict(decisions)),
        ticks=MappingProxyType(dict(ticks)),
        book_top=MappingProxyType(dict(book_top)),
        excluded=MappingProxyType(dict(excluded)),
        filtered=MappingProxyType(dict(filtered)),
        markets_seen=markets_seen,
        book_queries=book_queries,
        forward_sigma=MappingProxyType(dict(forward_sigma)),
    )


def _load_ticks(
    archive: Archive,
    markets: Sequence[Market],
    decisions: Mapping[str, datetime],
    config: ResearchConfig,
) -> dict[str, tuple[PriceTick, ...]]:
    """Gereken TUM fiyat tick'lerini sembol basina TEK sorguda okur."""
    if not markets:
        return {}
    symbols: set[str] = set()
    for market in markets:
        symbols.update(symbols_for([market.asset]))
    if not symbols:
        return {}
    # Alt sinir: en erken strike penceresi ile en erken vol penceresinin
    # oncesi. Ust sinir: en gec karar ani. `at`'ten SONRAKI hicbir tick
    # okunmaz - bir tanesi bile sizarsa bu bakis-ilerisi hatasidir ve
    # backtest'i sessizce iyilestirir.
    lo = min(min(m.range_start - timedelta(seconds=float(m.twap_window_s or 0))
                 for m in markets),
             min(decisions[m.market_id] for m in markets)
             - timedelta(seconds=config.vol_lookback_s))
    hi = max(decisions[m.market_id] for m in markets)
    out: dict[str, tuple[PriceTick, ...]] = {}
    for symbol in sorted(symbols):
        rows = archive.query_params(
            "SELECT ts, source, symbol, price FROM prices "
            "WHERE symbol = ? AND ts >= ? AND ts <= ? ORDER BY ts",
            [symbol, lo, hi],
        )
        out[symbol] = tuple(PriceTick(ts, src, sym, price)
                            for ts, src, sym, price in rows)
    return out


def _load_forward_sigma(
    archive: Archive,
    markets: Sequence[Market],
    decisions: Mapping[str, datetime],
) -> dict[str, float]:
    """Her market icin ILERIYE donuk ETKIN sigma - karar aniyla kapanis arasi.

    AYRI SORGU, AYRI HARITA, BILEREK. `_load_ticks`in ust siniri
    `max(karar ani)`dir ve bu bir BAKIS-ILERISI korumasidir. Buradaki
    tick'ler o sinirin OTESINDEDIR; ayni haritaya konsalardi fiyatlama
    yolunun tek dilimleme hatasi backtest'i sessizce iyilestirirdi. Bu
    fonksiyon disariya yalnizca market basina TEK SKALER verir.

    OLCULEMEYEN MARKET ANAHTAR TASIMAZ. Seyrek orneklenmis bir ileriye
    donuk pencere sistematik olarak KUCUK sigma uretir (gorulmeyen
    hareket varyansa girmez) ve o sayi raporda "model fazla emin" diye
    okunurdu - yani eksik ornekleme burada sessiz degil YANILTICI olurdu.
    Bu yuzden iki sart aranir ve ikisi de ADIYLA sabit:
    `FORWARD_SIGMA_MIN_RETURNS` ve `FORWARD_SIGMA_MAX_GAP_RATIO`.
    """
    if not markets:
        return {}
    symbols: set[str] = set()
    for market in markets:
        symbols.update(symbols_for([market.asset]))
    if not symbols:
        return {}
    lo = min(decisions[m.market_id] for m in markets)
    hi = max(m.range_end for m in markets)
    by_symbol: dict[str, tuple[PriceTick, ...]] = {}
    for symbol in sorted(symbols):
        rows = archive.query_params(
            "SELECT ts, source, symbol, price FROM prices "
            "WHERE symbol = ? AND ts >= ? AND ts <= ? ORDER BY ts",
            [symbol, lo, hi],
        )
        by_symbol[symbol] = tuple(PriceTick(ts, src, sym, price)
                                  for ts, src, sym, price in rows)
    out: dict[str, float] = {}
    for market in markets:
        window_s = float(market.twap_window_s or 0)
        if window_s <= 0.0:
            continue
        at = decisions[market.market_id]
        span_s = (market.range_end - at).total_seconds()
        if span_s <= window_s:
            # Karar ani penceredeyse bolen baska bir formuldendir; bu
            # referans yalnizca pencere ACILMADAN once tanimlidir.
            continue
        names = symbols_for([market.asset])
        if not names:
            continue
        inside = ticks_between(by_symbol.get(names[0], ()), at, market.range_end)
        if len(inside) - 1 < FORWARD_SIGMA_MIN_RETURNS:
            continue
        # KAPSAMA: uclar DAHIL en buyuk kesintisiz bosluk.
        edges = [at, *(t.ts for t in inside), market.range_end]
        max_gap_s = max((b - a).total_seconds()
                        for a, b in zip(edges, edges[1:]))
        if max_gap_s > span_s * FORWARD_SIGMA_MAX_GAP_RATIO:
            continue
        try:
            sigma_eff = forward_effective_sigma(
                inside, at, market.range_end, window_s)
        except ValueError as exc:
            # Referansin KENDI arizasi sigma hakkinda bir sey soylemez -
            # market DUSMEZ, anahtar YAZILMAZ, sebep loglanir.
            log.warning("ileriye donuk sigma referansi uretilemedi "
                        "market=%s: %s", market.slug, exc)
            continue
        if sigma_eff > 0.0:
            out[market.market_id] = sigma_eff
    return out


def ticks_between(
    ticks: Sequence[PriceTick], lo: datetime, hi: datetime
) -> tuple[PriceTick, ...]:
    """[lo, hi] araligindaki tick'ler. Girdi ts'e gore SIRALI olmali."""
    stamps = [t.ts for t in ticks]
    start = bisect.bisect_left(stamps, lo)
    end = bisect.bisect_right(stamps, hi)
    return tuple(ticks[start:end])


def observations_for(
    data: ResearchData, candidate: Candidate, config: ResearchConfig
) -> ObservationSet:
    """Bir aday icin gozlemleri uretir. ARSIVE DOKUNMAZ."""
    vol_model = EwmaVolModel(halflife_s=candidate.vol_halflife_s)
    capture = _FairValueReasons()
    fv_log = logging.getLogger("polybot.pricing.fair_value")
    fv_log.addHandler(capture)
    excluded = dict(data.excluded)
    observations: list[Observation] = []
    # KURESEL LOG AYARINDAN BAGIMSIZ. `_skip` WARNING uretir; kok
    # logger ERROR'a alinmissa (bkz. `proof_gate.main`) kayit HIC
    # olusmaz ve her atlama tek bir `no_fair_value` kovasina duserdi -
    # gurultuyu kismak icin yazilmis bir satir, sebepleri yok ederdi.
    # `propagate` de kapatiliyor: sebepler burada SAYILIP toplu
    # raporlaniyor, ayrica market basina bir satir basmasi gerekmiyor.
    previous_level = fv_log.level
    previous_propagate = fv_log.propagate
    fv_log.setLevel(logging.WARNING)
    fv_log.propagate = False
    try:
        for market in data.markets:
            at = data.decisions[market.market_id]
            symbols = symbols_for([market.asset])
            if not symbols:
                # SEBEP ADIYLA SAYILIR. Bos tick listesiyle fiyatlamaya
                # devam etmek marketi `no_ticks` kovasina atardi - yani
                # bir YAPILANDIRMA hatasi, bir besleme KESINTISI gibi
                # sayilirdi ve denetim araci onu "feed boslugu ile
                # aciklandi" diye yazardi.
                _count(excluded, str(ExcludeReason.SYMBOL_UNMAPPED))
                continue
            ticks = data.ticks.get(symbols[0], ())
            window_s = float(market.twap_window_s or 0)
            lo = min(market.range_start - timedelta(seconds=window_s),
                     at - timedelta(seconds=config.vol_lookback_s))
            slice_ = ticks_between(ticks, lo, at)
            capture.take()
            fair = fair_value_from_inputs(
                FairValueInputs(
                    market=market, at=at, convention=candidate.convention,
                    ticks=slice_, vol_lookback_s=config.vol_lookback_s,
                ),
                vol_model,
            )
            if fair is None:
                reason = _fair_value_reason(capture.take())
                _count(excluded, reason)
                continue
            quote = data.book_top[market.market_id]
            forward_eff = data.forward_sigma.get(market.market_id)
            vol_floor = at - timedelta(seconds=config.vol_lookback_s)
            vol_ticks = ticks_between(slice_, vol_floor, at)
            span = ((vol_ticks[-1].ts - vol_ticks[0].ts).total_seconds()
                    if len(vol_ticks) >= 2 else 0.0)
            observations.append(Observation(
                market_id=market.market_id,
                slug=market.slug,
                token_up=market.token_up,
                token_down=market.token_down,
                range_start=market.range_start,
                range_end=market.range_end,
                decided_at=at,
                outcome=data.outcomes[market.market_id],
                model_prob=fair.prob_up,
                market_prob=quote.mid,
                convention=candidate.convention.value,
                sigma=fair.sigma,
                spot=fair.spot,
                strike=fair.strike,
                book_bid=quote.bid,
                book_ask=quote.ask,
                vol_ticks=len(vol_ticks),
                vol_span_s=span,
                book_sides=quote.sides,
                book_age_s=quote.age_s,
                sigma_realized_ratio=(
                    None if not fair.realized_sigma
                    else fair.sigma / fair.realized_sigma),
                # AYRI EKSEN, AYRI ALAN. Bkz. `Observation`.
                sigma_forward_ratio=(
                    None if forward_eff is None or forward_eff <= 0.0
                    else fair.sigma / forward_eff),
            ))
    finally:
        fv_log.removeHandler(capture)
        fv_log.setLevel(previous_level)
        fv_log.propagate = previous_propagate

    observations.sort(key=lambda o: (o.decided_at, o.market_id))
    return ObservationSet(
        observations=tuple(observations),
        excluded=MappingProxyType(excluded),
        filtered=data.filtered,
        markets_seen=data.markets_seen,
    )


def _fair_value_reason(captured: str | None) -> str:
    """`fair_value`'nun sebep etiketini SAYILABILIR bir anahtara cevirir.

    CAKISMA KORUMASI. `fair_value._skip`in etiketleri (`zero_sigma`,
    `sparse_window`, ...) ile buradaki `ExcludeReason` degerleri AYRI
    sozluklerden gelir ama AYNI sayacta bulusur. Bugun cakismiyorlar;
    ama `fair_value` bir gun `no_book` adinda bir etiket eklerse iki
    BAMBASKA sebep (o modulun dali ve bizim defter okumamiz) tek satirda
    toplanir, toplamlar dogru kalir ve AYRIM sessizce kaybolur - bu
    projenin imza defekti. Cakisma olursa etiket isaretlenir: ayni
    satirda iki sey durmaktansa cirkin ama ayirt edilebilir bir ad
    dursun.
    """
    if captured is None:
        return str(ExcludeReason.NO_FAIR_VALUE)
    if captured in _EXCLUDE_VALUES:
        log.error(
            "fair_value sebep etiketi %r bu modulun kendi sebebiyle "
            "CAKISIYOR; %r olarak sayiliyor. Iki ayri ariza tek satirda "
            "toplanmasin diye ad degistirildi - dogru cozum etiketlerden "
            "birini yeniden adlandirmaktir.",
            captured, f"fair_value:{captured}")
        return f"fair_value:{captured}"
    return captured


def collect_observations(
    archive: Archive, config: ResearchConfig | None = None,
    convention: StrikeConvention | None = None,
) -> ObservationSet:
    """Tek bir konvansiyon icin gozlemler.

    `convention` verilmezse config'in ILK adayindan gelir; `conventions`
    zaten bir ADAY LISTESIDIR, tek dogru cevap degil - yani "varsayilan
    konvansiyon" diye bir sey yok, yalnizca "hangi adayi sordun" var.
    """
    config = config or ResearchConfig()
    data = load_research_data(archive, config)
    chosen = convention or config.conventions[0]
    return observations_for(
        data, Candidate(chosen, config.vol_halflife_s), config)


# =====================================================================
#  Walk-forward: secimin kendisi de ORNEK DISINDA sinanir
# =====================================================================

@dataclass(frozen=True)
class WalkForwardFold:
    """Tek bir egitim/test dilimi.

    `chosen` YALNIZCA egitim penceresine bakarak secilir; test penceresi
    secime hicbir sey katmaz. Aday secimi tam ornek uzerinde yapilsaydi
    "walk-forward" adi kalir, anlami giderdi: hangi konvansiyonun daha iyi
    oldugunu gelecege bakarak secmek de bir in-sample uydurmadir.
    """

    index: int
    train_size: int
    test_size: int
    train_end: datetime
    chosen: Candidate
    train_model_brier: float
    train_market_brier: float
    model_brier: float
    market_brier: float

    @property
    def passed(self) -> bool:
        return self.model_brier < self.market_brier


class FoldDropReason(StrEnum):
    """Bir dilimin KURULAMAMA sebepleri - AYRI AYRI sayilir.

    Dilimler sessizce atlaniyordu: `blocks = folds + 1` ve varsayilan
    `min_train = 100` ile n in [250, 499] araliginda `block in [50, 99]`
    cikar, yani DILIM 0 HER ZAMAN dusuyordu. Rapor yalnizca kosan dilim
    sayisini basiyordu; "4 dilim istendi, 3'u kostu" ile "3 dilim
    yapilandirildi" AYNI satiri uretiyordu.

    `NOT_ENOUGH_TEST` BIR DONEM ERISILEMEZDI ve bu, ayni ailenin sessiz
    bir uyesiydi: on kontrol `block >= min_test` istiyordu, her dilimin
    test boyu en az `block` oldugu icin dal hicbir girdiyle
    calismiyordu - yani sayac raporda "test boyu OLCULUYOR" diyor ama
    hicbir sey olcmuyordu. `min_test` ARTIK TEK YERDE, dilimin kendi
    test boyunda uygulaniyor (bkz. `walk_forward_from_data`); dal
    erisilebilir ve sayac gercek bir sayidir.
    """
    NOT_ENOUGH_TRAIN = "yetersiz_egitim"
    NOT_ENOUGH_TEST = "yetersiz_test"


class WalkForwardFailure(StrEnum):
    """Walk-forward'in IKI ayri arizasi.

    "Dilim kurulamadi" (veri yetersiz, model hakkinda HICBIR SEY
    bilmiyoruz) ile "bir dilimde model piyasaya yenildi" (model hakkinda
    kotu bir sey BILIYORUZ) ayni sey degil; tek bir koda cokerlerse
    cagiran ikisini ayirt edemez ve "walk-forward tutmadi" cumlesi
    ikisini de karsilar.
    """
    NOT_RUN = "walk_forward_not_run"
    FOLD_LOST = "walk_forward_fold_lost"


# Adaylarin URETTIGI SIGMA OLCEGININ birbirinden AYRISTIGINI soylemek
# icin gereken en kucuk goreli fark. Olculen izgarada hl=30 ile hl=60'in
# GERIYE donuk gerceklesmis sigma'ya oranlari 0.604 ve 0.803, yani %33
# ayriliyor; %5, bu ayrimin altinda kalan ama kayan nokta gurultusunun
# cok ustunde olan esiktir.
#
# BU ESIK BIR HUKUM ESIGI DEGIL, BIR AYIRT ETME ESIGIDIR. Bir donem
# "DIKKAT - SECIM YANLILIGI" basligini aciyordu; o hukum OLCULDU ve
# CURUTULDU (bkz. `sigma_scale_spread`). Simdi yalnizca "adaylar bu
# veride sigma olceginde ayrisiyor mu" sorusunu ikiye boler.
SIGMA_SCALE_SPREAD_TOL = 0.05

# Oranin medyani, egitim penceresinin EN AZ bu kadarini temsil etmeli;
# altinda satira "DAYANAK ZAYIF" notu EKLENIR - yani satir GURULTULENIR,
# sessizlesmez.
#
# BU ISTATISTIKSEL BIR GUC ESIGI DEGIL, TEMSIL ESIGIDIR - ve boyle
# yazildigi icin yanlis okunamaz. Satir `n=400 ... sigma orani=0.61`
# bicimindedir ve okuyan orani 400 marketin ozelligi sanar; oran 20
# marketin medyaniysa hukum o 400'un degil o 20'nin uzerinde duruyordur.
# 0.5, "pencerenin cogunlugu" ifadesinin isaret degistirdigi noktadir:
# ustunde medyan bir COGUNLUGU anlatir, altinda bir AZINLIGI.
#
# ESIK BIR SEYI GIZLEMEZ: her iki tarafta da oranin kendi `n`i ve payi
# satirda YAZILI durur; degisen yalnizca fazladan bir uyari notunun
# eklenip eklenmedigidir.
SIGMA_SCALE_MIN_REFERENCE_SHARE = 0.5


@dataclass(frozen=True)
class CandidateScore:
    """Bir adayin SECIM PENCERESINDEKI skoru ve URETTIGI SIGMA'nin olcegi.

    IKI SAYI YAN YANA DURMAK ZORUNDA - ama gerekce, bir donem burada
    yazili olan iddia DEGIL. "Daha kucuk sigma her zaman daha dusuk
    Brier verir" OLCULDU ve CURUTULDU: Brier strictly proper'dir,
    minimumu TAM gercek sigma'dadir ve sigma'yi yariya indirmek
    (dogruluk 0.9224 iken) Brier'i +0.004419 KOTULESTIRIYOR
    (docs/ARASTIRMA_SECIM_YANLILIGI.md, D1).

    Iki sayi yine de yan yana durur, cunku adaylarin URETTIGI SIGMA
    OLCEGI Brier'den okunamaz: oran, kisa yari omurlu tahmincinin vol
    KUMELENMESININ ne kadarini yakaladigini olcer ve bu, Brier'in
    cevaplamadigi ayri bir sorudur.
    """
    candidate: Candidate
    train_model_brier: float
    # EGITIM PENCERESININ TAM BOYU - Brier'in `n`i.
    observations: int
    # ORANIN KENDI `n`i: egitim gozlemlerinin KACINDA gerceklesmis sigma
    # referansi olculebildi.
    #
    # IKI SAYI AYRI DURMAK ZORUNDA. Rapor satiri
    # `n={observations} ... sigma orani={ratio}` basiyordu; `observations`
    # tum egitim gozlemi, oran ise yalnizca referansi olculebilen ALT
    # KUMENIN medyaniydi. `sigma_realized_ratio` ancak
    # `len(vol_ticks)-1 >= fair_value.MIN_REALIZED_REFERENCE_RETURNS`
    # iken uretiliyor ve altinda market DUSMUYOR - yani 400 gozlemin
    # 380'i seyrek bir sembolden gelse satir yine `n=400` basardi ve
    # okuyan 20 marketin medyanini 400 marketin ozelligi sanardi.
    # Bu dosyanin kendi kurali (`BucketBrier`: "`n` HER ZAMAN yaninda
    # durur") tam burada ihlal ediliyordu.
    sigma_realized_n: int
    # sigma / GERIYE donuk gerceklesmis sigma oraninin MEDYANI;
    # olculemezse None. `sigma_realized_n == 0` ile birebir ayni kosul -
    # biri varken otekinin olmadigi bir hal YOKTUR.
    sigma_realized_ratio: float | None
    # --- IKINCI REFERANS, IKINCI SORU -----------------------------------
    # sigma / ILERIYE donuk ETKIN sigma oraninin MEDYANI ve o oranin
    # KENDI `n`i. Ustteki ciftle AYNI SEYI OLCMEZLER:
    #   sigma_realized_ratio -> tahminci kumelenmenin ne kadarini yakaladi
    #   sigma_forward_ratio  -> sigma, fiyatlamanin ihtiyaci olana gore
    #                           fazla kucuk mu (1'in ALTI = fazla kucuk)
    # Dort alan da ayri durur; ucu basilip biri gizlenseydi okuyan kalan
    # sayiyi iki sorunun da cevabi sanardi.
    sigma_forward_n: int = 0
    sigma_forward_ratio: float | None = None

    @property
    def reference_share(self) -> float | None:
        """Egitim penceresinin kacinda GERIYE donuk referans olculebildi."""
        if self.observations <= 0:
            return None
        return self.sigma_realized_n / self.observations

    @property
    def forward_reference_share(self) -> float | None:
        """Egitim penceresinin kacinda ILERIYE donuk referans olculebildi."""
        if self.observations <= 0:
            return None
        return self.sigma_forward_n / self.observations


def _median_or_none(values: Sequence[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


# Satirin HER dalda tasidigi iki ASCII not. Ayri sabitler, cunku ikisi
# AYRI SEYI soyler ve biri silinirse otekinin varligi onu gizlemesin.
_SIGMA_SCALE_MEANING = (
    "BU BIR OLCUMDUR, HUKUM DEGIL: oran, kisa yari omurlu tahmincinin VOL "
    "KUMELENMESININ ne kadarini yakaladigini olcer; TEK BASINA 'sigma fazla "
    "kucuk' ANLAMINA GELMEZ. Sabit volda ayni oran 0.999 cikiyor, kumelenme "
    "siddetlendikce 0.71'e iniyor; ayni rejimde GERIYE donuk referansin "
    "KENDISI, fiyatlamanin ihtiyaci olan ileriye donuk sigma'yi 1.13-1.78 "
    "kat SISIRIYOR. Sentetik kosumda GERCEK ileriye donuk sigma bile "
    "izgaranin en dusuk adayindan DAHA DUSUK oran uretti (0.873 vs 0.917) ve "
    "Brier'i de EN IYI oydu - yani dusuk oran, dogru cevabin da imzasi. "
    "'Sigma fazla kucuk mu' sorusunun referansi ILERIYE donuk etkin sigma ve "
    "asiri-eminlik olcusudur, bu satir DEGIL. "
    "Bkz. docs/ARASTIRMA_SECIM_YANLILIGI.md")

# Iddianin OLCULUP DOGRULANAN kucuk kismi. Silinmedi: gercek bir etki,
# yalnizca buyuklugu olculdu.
_SIGMA_SCALE_FINITE_SAMPLE = (
    "[SONLU ORNEKLEM - OLCULDU: min(egitim Brier) secimi gercekten KUCUK "
    "sigma'ya sapiyor, ama n=500'de ortalama yalnizca %1.9 ve n=2000'de "
    "SIFIR (D2). Canli oranin gerektirdigi %40'in yirmide birinden az.]")


def sigma_scale_spread(
    scores: Sequence[CandidateScore], chosen: Candidate
) -> str:
    """Adaylarin URETTIGI sigma olceginin GERIYE donuk referansa gore yayilimi.

    ADI BIR IDDIA TASIMAZ. Bu fonksiyon bir donem `selection_bias_verdict`
    adindaydi ve "DIKKAT - SECIM YANLILIGI OLABILIR" basiyordu. Dayandigi
    iddia sinandi ve CURUTULDU (docs/ARASTIRMA_SECIM_YANLILIGI.md):

      - D1 (n=4.000.000, bilinen gercek sigma): model dogrulugu 0.9224 -
        yani iddianin kosulunu fazlasiyla saglayan bir rejim - ve sigma'yi
        YARIYA indirmek Brier'i +0.004419 KOTULESTIRIYOR. min(Brier) TAM
        gercek sigma'da. Brier strictly proper'dir.
      - D4b (8 tekrar x 1500 market): kasitli kucultulmus aday (oran 0.477)
        Brier'i 0.054293 -> 0.057861 bozuyor ve HICBIR tekrarda secilmiyor.
      - D4b ORAKUL: GERCEK ileriye donuk sigma'nin orani 0.8730, izgaranin
        en dusugunden bile DUSUK - yani eski uyari DOGRU CEVABI
        isaretliyordu.

    OLCUM KALDI, HUKUM GITTI. Yayilim, hangi adayin en dusuk orani
    urettigi, her oranin kendi `n`i ve sonlu orneklem sapmasinin OLCULMUS
    buyuklugu satirda durmaya devam ediyor; eksilen tek sey, bu
    sayilardan cikarilan yanlis sonuctur.
    """
    measurable = [s for s in scores if s.sigma_realized_ratio is not None]
    if len(measurable) < 2:
        # DAYANAK BURADA DA YAZILI: "hicbir adayda olculemedi" ile
        # "olculdu ama tek adayda" ayni cumleye cokmesin diye her adayin
        # kendi `oran n`i basiliyor.
        detail = ", ".join(f"{s.candidate.label()} {_reference_text(s)}"
                           for s in scores)
        return ("OLCULEMEDI: adaylarin sigma/gerceklesmis(GERIYE 600s) orani "
                f"{len(measurable)} adayda olculebildi; yayilim icin en az "
                f"iki olculebilir aday gerekiyor (oran n: "
                f"{detail or 'aday yok'}). " + _SIGMA_SCALE_MEANING)
    lowest = min(measurable, key=lambda s: s.sigma_realized_ratio)
    highest = max(measurable, key=lambda s: s.sigma_realized_ratio)
    spread = (highest.sigma_realized_ratio / lowest.sigma_realized_ratio - 1.0
              if lowest.sigma_realized_ratio > 0.0 else 0.0)
    # IKI AYRI OLCUM, IKI AYRI CUMLE PARCASI. "Adaylar ayrisiyor mu" ile
    # "secilen aday en dusugu mu" BASKA sorulardir; tek cumlede
    # birlestirilselerdi biri otekinin kosulu gibi okunurdu.
    separation = "AYRISIYOR" if spread > SIGMA_SCALE_SPREAD_TOL else "AYRISMIYOR"
    chosen_text = ("EN DUSUK orani URETIYOR" if lowest.candidate == chosen
                   else "EN DUSUK orani URETMIYOR")
    weak = _weak_reference_note(measurable)
    return (
        f"sigma olcek yayilimi (GERIYE donuk referans): adaylarin "
        f"sigma/gerceklesmis orani {lowest.sigma_realized_ratio:.3f} = "
        f"{lowest.candidate.label()} (oran n={_reference_text(lowest)}) ile "
        f"{highest.sigma_realized_ratio:.3f} = {highest.candidate.label()} "
        f"(oran n={_reference_text(highest)}) arasinda, aralik "
        f"{spread:.1%}, esik {SIGMA_SCALE_SPREAD_TOL:.0%} -> adaylar bu "
        f"veride sigma olceginde {separation}. Secilen aday "
        f"({chosen.label()}) izgaradaki {chosen_text}. "
        + _SIGMA_SCALE_MEANING + " " + _SIGMA_SCALE_FINITE_SAMPLE
        + ("" if weak is None else f" {weak}"))


def _reference_text(score: CandidateScore) -> str:
    """`oran n` metni: kac gozlemde olculdu / kac gozlem vardi."""
    return f"{score.sigma_realized_n}/{score.observations}"


def _weak_reference_note(scores: Sequence[CandidateScore]) -> str | None:
    """Medyanlar gozlemlerin bir AZINLIGINDAN geliyorsa gurultulu not.

    Referansi olculemeyen gozlem MARKETI DUSURMEZ (bkz.
    `fair_value.MIN_REALIZED_REFERENCE_RETURNS`), yani egitim
    penceresinin buyuk bolumu sessizce oranin DISINDA kalabilir.
    """
    thin = [(s, s.reference_share) for s in scores
            if s.reference_share is not None
            and s.reference_share < SIGMA_SCALE_MIN_REFERENCE_SHARE]
    if not thin:
        return None
    detail = ", ".join(
        f"{s.candidate.label()} {_reference_text(s)} ({share:.1%})"
        for s, share in thin)
    return (
        f"[DAYANAK ZAYIF: oran, egitim penceresinin bir AZINLIGINDA "
        f"olculebildi - {detail}; esik "
        f"{SIGMA_SCALE_MIN_REFERENCE_SHARE:.0%}. Bu satirdaki medyan, "
        f"`n` kadar marketin degil yalnizca o alt kumenin ozelligidir; "
        f"referans olculemeyen gozlem DUSMEZ, sessizce oranin disinda "
        f"kalir.]")


@dataclass(frozen=True)
class WalkForwardResult:
    """Walk-forward'in tam muhasebesi.

    `passed` UC AYRI SEBEPLE False olabilir ve ucu de `reasons`'ta
    ayri ayri durur: dilim kurulamadi (veri yetersiz), bir dilimde model
    piyasaya yenildi, adaylar farkli marketleri fiyatladi. Tek bir False
    ucunu de "tutmadi" diye gosterirdi.
    """

    folds: tuple[WalkForwardFold, ...]
    # (kod, metin) ciftleri - kod makine icin, metin insan icin.
    failures: tuple[tuple[str, str], ...]
    observations: int
    candidates: tuple[Candidate, ...]
    common_markets: int
    dropped_for_comparability: int
    # ISTENEN dilim sayisi. `len(folds)` KOSAN sayidir ve ikisi AYRI
    # SORUDUR: tek sayi basildiginda "4 istendi, 3 kostu" ile "3
    # yapilandirildi" ayni satiri uretiyordu.
    folds_requested: int = 0
    # Dusen dilimlerin SEBEP -> ADET sayimi (bkz. `FoldDropReason`).
    folds_dropped: Mapping[str, int] = MappingProxyType({})
    # SON dilimin secim penceresinde her adayin skoru; `selected` bu
    # kumeden cikti. Bkz. `CandidateScore`.
    selection_scores: tuple[CandidateScore, ...] = ()
    # ADAYLARIN URETTIGI SIGMA OLCEGININ yayilimi - GERIYE donuk
    # referansa gore. BIR HUKUM DEGIL (bkz. `sigma_scale_spread`).
    sigma_scale_spread: str = "OLCULEMEDI: secim yapilmadi"

    @property
    def folds_dropped_total(self) -> int:
        return sum(self.folds_dropped.values())

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(text for _, text in self.failures)

    @property
    def passed(self) -> bool:
        return not self.failures

    @property
    def selected(self) -> Candidate | None:
        """Son (en cok veriye sahip) dilimin egitimde sectigi aday."""
        return self.folds[-1].chosen if self.folds else None


def _brier_of(observations: Sequence[Observation], which: str) -> float:
    getter = (lambda o: o.model_prob) if which == "model" else (
        lambda o: o.market_prob)
    return brier_score([getter(o) for o in observations],
                       [o.outcome for o in observations])


def _candidate_score(
    candidate: Candidate, train: Sequence[Observation]
) -> CandidateScore:
    """Bir adayin egitim skoru - HER SAYI KENDI `n`I ILE.

    Oranin `n`i burada, oranin YANINDA hesaplaniyor: iki sayi ayri
    yerlerden gelseydi biri degistiginde oteki sessizce eski soruyu
    cevaplamaya devam ederdi - kusurun kendisi buydu.
    """
    ratios = [o.sigma_realized_ratio for o in train
              if o.sigma_realized_ratio is not None]
    forward = [o.sigma_forward_ratio for o in train
               if o.sigma_forward_ratio is not None]
    return CandidateScore(
        candidate=candidate,
        train_model_brier=_brier_of(train, "model"),
        observations=len(train),
        sigma_realized_n=len(ratios),
        sigma_realized_ratio=_median_or_none(ratios),
        sigma_forward_n=len(forward),
        sigma_forward_ratio=_median_or_none(forward),
    )


def walk_forward_from_data(
    data: ResearchData, config: ResearchConfig
) -> WalkForwardResult:
    """Adaylari egitimde secip ORNEK DISINDA olcer.

    ADAYLAR AYNI MARKETLERDE KARSILASTIRILIR. Bir aday digerinin
    fiyatlayamadigi marketleri fiyatlayabilir (ornegin TWAP strike'i
    kapsama esigine takilir, spot strike takilmaz). Kesisim disi
    marketler DUSURULUR ve `dropped_for_comparability` ile SAYILIR -
    yoksa bir aday, yalnizca kolay marketleri fiyatlayarak kazanirdi.
    """
    candidates = config.candidates()
    if not candidates:
        raise ValueError("aday izgarasi bos olamaz")
    per_candidate = {
        c: observations_for(data, c, config) for c in candidates
    }
    id_sets = [
        {o.market_id for o in per_candidate[c].observations} for c in candidates
    ]
    common = set.intersection(*id_sets) if id_sets else set()
    union = set().union(*id_sets) if id_sets else set()
    dropped = len(union - common)

    by_candidate: dict[Candidate, list[Observation]] = {}
    for c in candidates:
        rows = [o for o in per_candidate[c].observations if o.market_id in common]
        rows.sort(key=lambda o: (o.decided_at, o.market_id))
        by_candidate[c] = rows

    n = len(common)
    failures: list[tuple[str, str]] = []
    folds: list[WalkForwardFold] = []
    dropped_folds: dict[str, int] = {}
    selection_scores: tuple[CandidateScore, ...] = ()
    selection_chosen: Candidate | None = None
    blocks = config.folds + 1
    block = n // blocks if blocks else 0
    # ON KONTROL VERI YETERLILIGINI SORAR, DILIM GECERLILIGINI DEGIL.
    # Eskiden burada `block < max(1, min_test)` de vardi ve o kosul
    # `min_test`i IKINCI kez, dilim disinda uyguluyordu: dilim icindeki
    # `test_size < min_test` dali boylece hicbir girdiyle
    # calisamiyordu - `NOT_ENOUGH_TEST` sayaci "olculuyor" izlenimi
    # veren ama olcmeyen bir aletti. Ustelik kosul GEREGINDEN GENISTI:
    # son dilimin test dilimi `block`tan buyuktur, yani min_test'i
    # saglayabilen bir dilim, saglayamayan kardesleri yuzunden
    # kosturulmadan atiliyordu. Simdi `min_test` TEK YERDE, dilimin
    # kendi test boyunda uygulanir; dusen dilim SEBEBIYLE sayilir ve
    # hic dilim kalmazsa asagidaki NOT_RUN dali zaten konusur.
    if block < 1 or block * blocks < config.min_train + config.min_test:
        failures.append((
            str(WalkForwardFailure.NOT_RUN),
            f"walk-forward KURULAMADI: {n} gozlem, {config.folds} dilim icin "
            f"en az {config.min_train + config.min_test} gozlem gerekiyor "
            f"(min_train={config.min_train} + min_test={config.min_test}). "
            f"Bu, modelin ornek disinda tutmadigi anlamina GELMEZ - hic "
            f"sinanmadigi anlamina gelir."
        ))
    else:
        for i in range(config.folds):
            train_end_idx = block * (i + 1)
            test_end_idx = block * (i + 2) if i + 2 < blocks else n
            if train_end_idx < config.min_train:
                # SAYILIR, sessizce atlanmaz. Varsayilan izgarada bu dal
                # n in [250, 499] icin dilim 0'i HER ZAMAN yutuyordu.
                _count(dropped_folds, FoldDropReason.NOT_ENOUGH_TRAIN)
                continue
            test_size = test_end_idx - train_end_idx
            if test_size < config.min_test:
                # `min_test`IN TEK UYGULAMA YERI. Ornek disi olcum, test
                # dilimi kucuk oldugunda gurultuye bogulur; dilim
                # dusurulur ve SEBEBIYLE sayilir.
                _count(dropped_folds, FoldDropReason.NOT_ENOUGH_TEST)
                continue
            scored = []
            candidate_scores = []
            for order, c in enumerate(candidates):
                rows = by_candidate[c]
                train = rows[:train_end_idx]
                # BRIER'IN YANINDA SIGMA'NIN OLCEGI. Bkz.
                # `CandidateScore`: Brier tek basina basildiginda, secim
                # kuralinin sigma'yi kucultmeye verdigi odul gorunmez.
                score = _candidate_score(c, train)
                brier = score.train_model_brier
                scored.append((brier, order, c))
                candidate_scores.append(score)
            # BERABERLIK DETERMINISTIK COZULUR: esit egitim skorunda
            # izgaradaki ILK aday kazanir. Rastgele ya da sozluk sirasina
            # birakilsaydi ayni arsiv iki kosumda iki farkli konvansiyon
            # secebilir ve "hangisi gercek" sorusu sessizce kosuma
            # baglanirdi.
            train_brier, _, chosen = min(scored)
            # SON dilimin skorlari tutulur: `selected` ondan cikiyor.
            selection_scores = tuple(candidate_scores)
            selection_chosen = chosen
            rows = by_candidate[chosen]
            train = rows[:train_end_idx]
            test = rows[train_end_idx:test_end_idx]
            folds.append(WalkForwardFold(
                index=i,
                train_size=len(train),
                test_size=len(test),
                train_end=train[-1].decided_at,
                chosen=chosen,
                train_model_brier=train_brier,
                train_market_brier=_brier_of(train, "market"),
                model_brier=_brier_of(test, "model"),
                market_brier=_brier_of(test, "market"),
            ))
        if not folds:
            failures.append((
                str(WalkForwardFailure.NOT_RUN),
                f"walk-forward KURULAMADI: {n} gozlemden tek bir gecerli "
                f"dilim cikmadi (min_train={config.min_train}, "
                f"min_test={config.min_test}). Model ornek disinda hic "
                f"SINANMADI."
            ))
        failed = [f for f in folds if not f.passed]
        if failed:
            failures.append((
                str(WalkForwardFailure.FOLD_LOST),
                f"walk-forward TUTMADI ({len(folds)} dilim, {n} gozlem): "
                + ", ".join(
                    f"dilim {f.index} ({f.chosen.label()}) model "
                    f"{f.model_brier:.4f} >= piyasa {f.market_brier:.4f}"
                    for f in failed
                )
            ))

    return WalkForwardResult(
        folds=tuple(folds),
        failures=tuple(failures),
        observations=n,
        candidates=candidates,
        common_markets=len(common),
        dropped_for_comparability=dropped,
        folds_requested=config.folds,
        folds_dropped=MappingProxyType(dict(dropped_folds)),
        selection_scores=selection_scores,
        sigma_scale_spread=(
            sigma_scale_spread(selection_scores, selection_chosen)
            if selection_chosen is not None
            else "OLCULEMEDI: hicbir dilim kurulamadi, aday secilmedi"),
    )


def walk_forward(
    archive: Archive, config: ResearchConfig | None = None
) -> WalkForwardResult:
    """Arsivden okur ve walk-forward uygular."""
    config = config or ResearchConfig()
    return walk_forward_from_data(load_research_data(archive, config), config)
