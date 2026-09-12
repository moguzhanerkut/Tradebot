"""Kanit kapisi: bu model hic para riskine deger mi?

Spec Bolum 8'in DORT sarti burada kodlanir:

  1. Modelin Brier skoru PIYASA FIYATININ Brier skorunu yenmeli
  2. En az 500 tamamlanmis 15 dakikalik market
  3. Ucret ve slippage sonrasi shadow PnL pozitif
  4. Walk-forward'da tutmali - egitim penceresinin DISINDA da

BU MODULUN EN ONEMLI DAVRANISI GECIRMEMEKTIR. Arsivde bugun birkac
saatlik veri var; durust cikti "GECMEDI - YETERSIZ VERI: N / 500"dir.
"Elimizdeki 24 marketle iyi gorunuyor" DEMEZ. Kendi projesini pohpohlayan
bir kapi, hic kapi olmamasindan kotudur: ondan sonraki adim gercek para.

DORT AYRI "GECMEDI" DORT AYRI SEBEP DONDURUR. `passed=False` tek basina
"veri yetersiz" ile "model piyasaya yenildi" ile "maliyetten sonra
zarar" ile "walk-forward tutmadi" arasindaki farki silerdi; ve bu proje
boyunca ON BIR kez bulunan defektin sekli tam olarak budur - beklenmedik
bir sebeple saglanan bir sart sistemi SESSIZLESTIRIR.

DUSEN MARKETLER SAYILIR VE RAPORLANIR. Bir kapinin uretebilecegi en kotu
cikti, sessizce atilmis marketlerin uzerinde duran bir `passed=True`'dur:
veri eksikligi o zaman kendini KANIT olarak gosterir. Bu yuzden burada
BESINCI bir sart var (spec'te yok, bilerek eklendi): tamamlanmis
marketlerin `min_coverage`'indan azi gozleme donusuyorsa kapi GECMEZ ve
dusen her market sebebiyle yazilir.

`python -m polybot.research.proof_gate` arsive karsi kosar ve raporu
basar.
"""
import argparse
import logging
import math
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import MISSING, dataclass, field, fields
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

from polybot.core.types import Market
from polybot.research.calibration import (
    CLOB_PRICE_TICK,
    Candidate,
    Observation,
    ObservationSet,
    ReliabilityBin,
    ResearchConfig,
    ResearchData,
    WalkForwardResult,
    brier_score,
    load_research_data,
    observations_for,
    reliability_curve,
    walk_forward_from_data,
)
from polybot.research.diagnostics import (
    compare_conventions,
    log_price_approximation,
    sigma_vs_density,
    strikes_differ,
)
from polybot.shadow.engine import (
    MakerOrder,
    ShadowEngine,
    ShadowFill,
    ShadowResult,
)
from polybot.store.writer import Archive

log = logging.getLogger(__name__)

# Spec Bolum 8, sart 2. Sayinin kendisi pazarlik konusu DEGIL: 500
# tamamlanmis 15 dakikalik market, model ile piyasa arasindaki 0.02'lik
# bir Brier farkinin gurultuden ayirt edilebilmesi icin gereken buyukluk.
REQUIRED_MARKETS = 500

# Kotasyon politikasi. Marj, modelin kendi fiyatindan ne kadar geride
# durdugumuz: sifir marjla "adil" fiyattan kotasyon vermek, model
# haklıyken bile beklenen kari sifirlar ve her hatada zarar ettirir.
DEFAULT_QUOTE_MARGIN = 0.02
DEFAULT_QUOTE_SIZE = 10.0
# CLOB fiyat adimi (0.001 $). Kotasyon izgaraya OTURTULUR; izgara disi bir
# fiyat gercekte kabul edilmez ve simulasyonda dolan bir emir gercekte hic
# var olmazdi.
#
# TEK KAYNAKTAN: `calibration` ayni izgarayi tek tarafli bir defterin
# eksik tarafinin IMKANSIZ olup olmadigini sormak icin kullaniyor. Iki
# modulde iki ayri 0.001 dursaydi biri degistiginde oteki sessizce eski
# izgaraya gore karar vermeye devam ederdi.
PRICE_TICK = CLOB_PRICE_TICK

# Tamamlanmis marketlerin en az bu orani gozleme donusmeli.
DEFAULT_MIN_COVERAGE = 0.80

# Sart 3'un ANLAMLILIK BARI: PnL, sifir kenar varsayimi altindaki kendi
# saciliminin kac katinda olmali.
#
# NEDEN ASGARI DOLUM SAYISI DEGIL. "En az 200 dolum" gibi bir sayi
# keyfidir ve YANLIS SEYI olcer: 0.5 fiyatindan 500 kucuk dolum, 0.02
# fiyatindan 3 buyuk dolumdan daha fazlasini kanitlamaz. Onemli olan
# adet degil, olculen karin kendi gurultusune orani. Bu yuzden esik
# MIKTARIN kendisinden turetiliyor:
#
#   Bos hipotez: maker kenari SIFIR, yani her pozisyon marketin KENDI
#   fiyatiyla adil fiyatlanmis. O halde bir markette net `E` hisselik
#   pozisyonun odemesi p olasilikla E, (1-p) olasilikla 0'dir ve
#   standart sapmasi  |E| * sqrt(p*(1-p))  olur. Marketler bagimsiz
#   (ayri 15 dakikalik olaylar), ayni market icindeki dolumlar DEGIL -
#   bu yuzden sacilim MARKET basina toplanir:
#
#       sigma_0 = sqrt( sum_m  E_m^2 * p_m * (1 - p_m) )
#       t       = pnl / sigma_0
#
#   `E_m` o marketteki net yon farki (Up pozisyonu eksi Down pozisyonu),
#   `p_m` marketin kendi ima ettigi olasilik - yani bos hipotezin
#   kendisi, bizim modelimiz DEGIL.
#
# Geriye tek bir secilmis sayi kaliyor: kac sigma. 2.0, tek yanli ~%97.5
# olan alisildik iki-standart-hata cubugu. Daha yuksegi Faz 2'nin veri
# hacminde hicbir seyin gecmemesi demek olurdu; daha dusugu "pozitif" ile
# "sifirdan ayirt edilebilir sekilde pozitif" arasindaki farki silerdi.
MIN_PNL_T_STAT = 2.0

# --- piyasa Brier'inin KOVALARI -----------------------------------------
#
# "Piyasa Brier'i" tek bir sayi ama TEK BIR SORUYA cevap vermiyor:
# icindeki kotasyonlarin bir kismi karar aninin kendi defterinden, bir
# kismi ayni pencerede 29,5 saniyeye kadar bayat bir goruntuden, bir
# kismi izgara kenarindaki tek tarafli bir defterden geliyor
# (bkz. `calibration._book_top`). Bayat bir teklif daha az bilgilidir;
# karistiklarinda 1. sart modele YAPAY bir ustunluk verebilir ve raporu
# okuyan hicbir sey bunu goremez. Kapinin GECME KOSULU bundan
# etkilenmiyor - ayrisan yalnizca RAPOR.
#
# TAZELIK SINIRI defter ornekleme kadansindan turer: defterler 1 Hz
# arsivleniyor (`config.book_sample_hz`), yani karar aninin kendi
# goruntusu en fazla bir periyot + jitter kadar eski olabilir. Bunun
# ustu, "o anin defteri" degil "o pencerede bulunabilen en yeni defter"
# demektir.
#
# BU BAGI BIR TEST ZORLUYOR, YORUM DEGIL: 2,0 = iki periyot / 1 Hz. Bir
# denetim sabiti 2,0'dan 20,0'a tasidi ve butun kova testleri gecti -
# yani "tazelik" tanimi bir defter periyodundan yirmi periyoda
# tasinabiliyordu ve tek bag buradaki yorumdu. Bkz.
# tests/research/test_proof_gate.py,
# `test_the_fresh_bucket_boundary_is_derived_from_the_sampling_cadence`.
FRESH_BOOK_AGE_S = 2.0

# Kovalar arasindaki piyasa Brier farki bunu asarsa rapor ACIKCA
# "AYRISIYOR" yazar. Sayi keyfi degil: 2026-09-12 kosumunda kapinin 1.
# kosulu 0.12326 ile 0.11312 arasinda karara bagliydi, yani 0.0101'lik
# bir fark. Bu buyuklukteki bir kova farki tek basina o kosulun isaretini
# cevirebilir - dolayisiyla gorunmeden gecmemeli.
BUCKET_BRIER_GAP = 0.01

BUCKET_FRESH = "cift_tarafli_taze"
BUCKET_STALE = "cift_tarafli_bayat"
# TEK TARAFLI DA YASA GORE AYRILIR. Onceki hali tek tarafli defterleri
# tek bir sayida topluyordu: 0,2 saniyelik bir defterle 29,5 saniyelik
# bir defter ayni kovaya giriyordu - yani ayrimin var olma sebebi olan
# karisim, bir kova asagida oldugu gibi duruyordu.
BUCKET_ONE_SIDED_FRESH = "tek_tarafli_taze"
BUCKET_ONE_SIDED_STALE = "tek_tarafli_bayat"
# Rapordaki SIRA: en bilgili kotasyondan en az bilgiliye.
BUCKET_ORDER = (BUCKET_FRESH, BUCKET_STALE,
                BUCKET_ONE_SIDED_FRESH, BUCKET_ONE_SIDED_STALE)


@dataclass(frozen=True)
class BucketBrier:
    """Tek bir kotasyon kovasinin sayilari. `n` HER ZAMAN yaninda durur.

    Bir kovanin Brier'i tek basina alintilanabilir bir satir; 6 gozlemlik
    bir kova ile 400 gozlemlik bir kova ayni cumleye benzer.
    """
    n: int
    market_brier: float | None
    model_brier: float | None

    @property
    def edge(self) -> float | None:
        """model - piyasa. Negatif = model o kovada piyasayi yeniyor."""
        if self.market_brier is None or self.model_brier is None:
            return None
        return self.model_brier - self.market_brier


def quote_bucket(obs: Observation) -> str:
    """Gozlemin piyasa kotasyonunun NEREDEN geldigi.

    IKI SORU, IKI EKSEN: defterin kac tarafi var (bilgi genisligi) ve
    kotasyon kac saniye eski (bilgi tazeligi). Ikisi tek eksene
    indirgenirse -tek taraflilarin tamami tek kovada- yas karisimi tam
    da olculmek istenen yerde gorunmez olur.
    """
    fresh = obs.book_age_s <= FRESH_BOOK_AGE_S
    if obs.book_sides != "two_sided":
        return BUCKET_ONE_SIDED_FRESH if fresh else BUCKET_ONE_SIDED_STALE
    return BUCKET_FRESH if fresh else BUCKET_STALE


def brier_by_bucket(
    observations: Sequence[Observation]
) -> dict[str, BucketBrier]:
    """Piyasa (ve model) Brier'i kotasyonun KAYNAGINA gore ayrilmis.

    Kovalar gozlemleri BOLER, secmez: her gozlem tam olarak bir kovaya
    duser ve `n`lerin toplami ornegin tamamidir. Bir alt kume secimi
    olsaydi bu fonksiyonun kendisi, olcmek icin var oldugu carpitmanin
    kaynagi olurdu.
    """
    groups: dict[str, list[Observation]] = {}
    for obs in observations:
        groups.setdefault(quote_bucket(obs), []).append(obs)
    out: dict[str, BucketBrier] = {}
    for name in BUCKET_ORDER:
        rows = groups.pop(name, [])
        # BOS KOVA DA DONER - `reliability_curve` ile ayni gerekce:
        # kotasyonun HIC bulunmadigi bolge, raporu okuyan icin en
        # degerli bilgidir. Atlanirsa, kotasyonlarin %100'unun bayat
        # oldugu bir kosum (olculen medyan defter yasi 12,8 sn, taze
        # esigi 2,0 sn) "tek kova" diye EN SAKIN satiri yazdirir.
        if not rows:
            out[name] = BucketBrier(0, None, None)
            continue
        outcomes = [o.outcome for o in rows]
        out[name] = BucketBrier(
            len(rows),
            brier_score([o.market_prob for o in rows], outcomes),
            brier_score([o.model_prob for o in rows], outcomes))
    for name, rows in sorted(groups.items()):
        # Taninmayan bir kova SESSIZCE dusmez: `book_sides`e yeni bir
        # deger eklenip burasi guncellenmezse o gozlemler raporda hic
        # gorunmezdi ve `n`lerin toplami ornegi tutmazdi.
        outcomes = [o.outcome for o in rows]
        out[name] = BucketBrier(
            len(rows),
            brier_score([o.market_prob for o in rows], outcomes),
            brier_score([o.model_prob for o in rows], outcomes))
    return out


class GateFailure(StrEnum):
    """`passed=False`in SEBEBI - dordu birden ayri ayri sayilir."""
    INSUFFICIENT_DATA = "insufficient_data"
    LOW_COVERAGE = "low_coverage"
    # Gozlem tarafinin degil SIMULASYON tarafinin kapsamasi. Ayri kod:
    # "market fiyatlanamadi" ile "market simule edilemedi" farkli
    # arizalar ve farkli insanlarin isi.
    LOW_SHADOW_COVERAGE = "low_shadow_coverage"
    NO_SCORE = "no_score"
    MODEL_LOST_TO_MARKET = "model_lost_to_market"
    SHADOW_NO_TRADES = "shadow_no_trades"
    SHADOW_PNL_NOT_POSITIVE = "shadow_pnl_not_positive"
    # POZITIF ama SIFIRDAN AYIRT EDILEMEZ. Ayri kod: "zarar ettik" ile
    # "kar ettik ama uc dolumluk" bambaska seylerdir ve ikincisi tek
    # basina en tehlikelisidir - sart 3 paranin yerine gecen sarttir.
    SHADOW_PNL_NOT_SIGNIFICANT = "shadow_pnl_not_significant"
    # IKI AYRI WALK-FORWARD ARIZASI (bkz. `WalkForwardFailure`): model
    # ornek disinda SINANMADI ile model ornek disinda YENILDI ayni sey
    # degil. `walk_forward_failed` ikisini de karsilardi.
    WALK_FORWARD_NOT_RUN = "walk_forward_not_run"
    WALK_FORWARD_FOLD_LOST = "walk_forward_fold_lost"
    CONVENTION_DISAGREEMENT = "convention_disagreement"


@dataclass(frozen=True)
class GateConfig:
    """Kapinin knob'lari. Hicbir esik koda gomulu degil."""
    research: ResearchConfig = field(default_factory=ResearchConfig)
    required_markets: int = REQUIRED_MARKETS
    min_coverage: float = DEFAULT_MIN_COVERAGE
    quote_margin: float = DEFAULT_QUOTE_MARGIN
    quote_size: float = DEFAULT_QUOTE_SIZE
    price_tick: float = PRICE_TICK
    min_pnl_t_stat: float = MIN_PNL_T_STAT
    category: str = "crypto"

    def __post_init__(self) -> None:
        """Bozuk esik SESSIZCE gecmez.

        En tehlikelisi `required_markets=0`: kapi o zaman sifir gozlemle
        de "yeterli veri" der ve ilk sart bir kosula degil bir yazim
        hatasina baglanir.
        """
        if self.required_markets < 1:
            raise ValueError(
                f"required_markets en az 1 olmali: {self.required_markets}")
        if not 0.0 < self.min_coverage <= 1.0:
            raise ValueError(
                f"min_coverage 0 ile 1 arasinda olmali: {self.min_coverage}")
        for name in ("quote_margin", "quote_size", "price_tick",
                     "min_pnl_t_stat"):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} pozitif ve sonlu olmali: {value}")
        if self.quote_margin >= 0.5:
            # Marj 0.5'i asarsa hicbir olasilik kotasyon uretemez ve
            # "kenar yok" ile "marj yanlis ayarlanmis" ayni gorunurdu.
            raise ValueError(f"quote_margin 0.5'ten kucuk olmali: "
                             f"{self.quote_margin}")


def _floor_tick(value: float, tick: float) -> float:
    """Fiyati izgaraya ASAGI yuvarlar (alis tarafi icin kotumser yon)."""
    return round(math.floor(value / tick + 1e-9) * tick, 9)


def _ceil_tick(value: float, tick: float) -> float:
    """Fiyati izgaraya YUKARI yuvarlar (satis tarafi icin kotumser yon)."""
    return round(math.ceil(value / tick - 1e-9) * tick, 9)


@dataclass(frozen=True)
class Quote:
    side: str
    price: float
    size: float


def quote_for(
    prob: float, bid: float, ask: float, *,
    margin: float, tick: float, size: float,
) -> Quote | None:
    """Modelin olasiligindan ve defter ustunden tek bir maker kotasyonu.

    KURAL, IKI YONDE DE AYNI: modelin fiyatindan `margin` kadar GERIDE
    dur, defteri gec ama ASLA carpma, ve yalnizca defteri IYILESTIREBILIYORSAN
    kotasyon ver.

      alis  : p = floor(min(prob - margin, ask - tick)); p > bid ise koy
      satis : p = ceil (max(prob + margin, bid + tick)); p < ask ise koy

    Defteri iyilestirmeyen (mevcut seviyeye katilan) bir kotasyon
    kuyrugun arkasina girer ve bu simulatorde dolma sansi seviyedeki tum
    hacim tukenmesine baglidir. Onu da kotasyon saymak, gercekte olmayan
    bir dolum olasiligini modele sokardi.

    Iki taraf da uymuyorsa `None` - "kenar yok" bir karardir, sifir
    boyutlu bir emir DEGIL.
    """
    if not (math.isfinite(prob) and math.isfinite(bid) and math.isfinite(ask)):
        raise ValueError(f"kotasyon girdisi sonlu olmali: {prob=} {bid=} {ask=}")
    if not 0.0 <= prob <= 1.0:
        raise ValueError(f"prob 0 ile 1 arasinda olmali: {prob}")
    if not 0.0 < bid < ask < 1.0:
        raise ValueError(f"defter ustu bozuk: {bid=} {ask=}")

    buy = _floor_tick(min(prob - margin, ask - tick), tick)
    if buy > bid and tick <= buy < prob:
        return Quote("buy", buy, size)
    sell = _ceil_tick(max(prob + margin, bid + tick), tick)
    if sell < ask and prob < sell <= 1.0 - tick:
        return Quote("sell", sell, size)
    return None


@dataclass(frozen=True)
class QuoteStrategy:
    """Onceden hesaplanmis kotasyonlari sunan strateji.

    Kotasyonlar BURADA hesaplanmaz: `Strategy.orders_for` arsive erisemez
    ve erismemeli. Gozlemler zaten modelin olasiligini ve defter ustunu
    tasiyor; kapi onlardan emirleri kurar, motor yalnizca doldurur.
    """
    orders: Mapping[str, tuple[MakerOrder, ...]]

    def orders_for(self, market: Market) -> Sequence[MakerOrder]:
        return self.orders.get(market.market_id, ())


def build_orders(
    observations: Sequence[Observation], config: GateConfig
) -> dict[str, tuple[MakerOrder, ...]]:
    """Gozlemlerden maker emirleri. Kenar yoksa emir YOK."""
    orders: dict[str, tuple[MakerOrder, ...]] = {}
    for obs in observations:
        if obs.book_sides != "two_sided":
            # TEK TARAFLI DEFTERDE KOTASYON VERILEMEZ - ve bu bir veri
            # eksigi degil, izgaranin kendisidir: alis 0.999'daysa onu
            # iyilestiren bir alis fiyati yoktur, satis tarafi da o
            # seviyede carpma olurdu. Gozlem GECERLIDIR (piyasanin fiyati
            # tek tick genisliginde biliniyor, bkz. `_book_top`) ve Brier
            # kiyasina girer; yalnizca emri yoktur - `quote_for`a 1.0'lik
            # bir "satis" gondermek orada `ValueError` uretirdi, yani kapi
            # olctugu markette carpardi.
            continue
        quote = quote_for(
            obs.model_prob, obs.book_bid, obs.book_ask,
            margin=config.quote_margin, tick=config.price_tick,
            size=config.quote_size,
        )
        if quote is None:
            continue
        orders[obs.market_id] = (MakerOrder(
            market_id=obs.market_id,
            token_id=obs.token_up,
            side=quote.side,
            price=quote.price,
            size=quote.size,
            placed_at=obs.decided_at,
        ),)
    return orders


@dataclass(frozen=True)
class ProofGateReport:
    """Kapinin tam ciktisi. Sayilar AYRI SORULARI cevaplar.

    `reasons` bostur ANCAK VE ANCAK `passed` True'dur. Her sebep
    `failures` icinde makine-okunur bir kodla da durur: bir cagiranin
    "hangi sart dustu" sorusunu string arayarak cevaplamasi, sebep metni
    degistiginde sessizce bozulurdu.
    """

    passed: bool
    sample_size: int
    reasons: tuple[str, ...]
    failures: tuple[str, ...]

    required_markets: int
    markets_completed: int
    excluded: Mapping[str, int]
    filtered: Mapping[str, int]
    coverage: float | None

    model_brier: float | None
    market_brier: float | None
    convention: str
    vol_halflife_s: float
    convention_selected_out_of_sample: bool
    per_convention: Mapping[str, tuple[float | None, float | None]]
    per_convention_n: Mapping[str, int]
    conventions_differ_on: int

    shadow_pnl: float | None
    shadow_status: str
    shadow_gross_pnl: float
    shadow_fees: float
    shadow_rebates: float
    shadow_fill_rate: float | None
    shadow_adverse_bps: float | None
    shadow_skipped: Mapping[str, int]
    shadow_markets_without_orders: int
    shadow_markets_requested: int
    shadow_markets_simulated: int
    shadow_coverage: float | None
    shadow_fills: int
    shadow_markets_with_fills: int
    shadow_pnl_sigma: float | None
    shadow_pnl_t: float | None
    min_pnl_t_stat: float

    walk_forward: WalkForwardResult
    reliability: tuple[ReliabilityBin, ...]
    observations: tuple[Observation, ...]
    # Modul sabitlerinden FARKLI her esik: ad -> "deger (varsayilan: X)".
    # Bos degilse rapor basligina damga basilir.
    non_default_thresholds: Mapping[str, str]
    elapsed_s: float
    book_queries: int

    @property
    def excluded_total(self) -> int:
        return sum(self.excluded.values())

    def _quote_line(self) -> str:
        """Piyasa kotasyonlarinin BILESIMI: kaci iki tarafli, kaci degil."""
        if not self.observations:
            return "piyasa kotasyonu: gozlem yok"
        sides: dict[str, int] = {}
        for obs in self.observations:
            sides[obs.book_sides] = sides.get(obs.book_sides, 0) + 1
        ages = sorted(o.book_age_s for o in self.observations)
        median = ages[len(ages) // 2]
        parts = [f"{name}={count}" for name, count in sorted(sides.items())]
        return ("piyasa kotasyonu: " + ", ".join(parts)
                + f"  (defter yasi medyan {median:.1f}s, "
                f"en buyuk {ages[-1]:.1f}s)")

    def _bucket_lines(self) -> list[str]:
        """Piyasa Brier'ini TEKLIFIN KAYNAGINA gore ayiran rapor satirlari.

        `Brier piyasa` satiri uc ayri kotasyon turunu tek sayida
        topluyor (anlik iki tarafli defter, ayni penceredeki bayat
        goruntu, izgara kenarindaki tek tarafli defter). Bayat teklif
        daha az bilgilidir; karisim 1. sarti modelin lehine egebilir.
        Kapinin kosullari DEGISMEZ, yalnizca okuyan kisi hangi kovadan
        ne ciktigini gorur.
        """
        if not self.observations:
            return ["piyasa Brier'i kovaya gore: gozlem yok"]
        buckets = brier_by_bucket(self.observations)
        lines = [f"piyasa Brier'i kovaya gore (taze = defter yasi <= "
                 f"{FRESH_BOOK_AGE_S:g}s):"]
        for name, stat in buckets.items():
            market = ("yok" if stat.market_brier is None
                      else f"{stat.market_brier:.5f}")
            model = ("yok" if stat.model_brier is None
                     else f"{stat.model_brier:.5f}")
            edge = ("yok" if stat.edge is None else f"{stat.edge:+.5f}")
            lines.append(f"    {name:<20} n={stat.n:<6} piyasa={market}"
                         f"  model={model}  model-piyasa={edge}")
        filled = [name for name, b in buckets.items()
                  if b.market_brier is not None]
        if len(filled) < 2:
            # TEK KOVA SESSIZ BIR SONUC DEGIL. Butun kotasyonlarin ayni
            # kovadan gelmesi, 1. sartin piyasa tarafinin tek bir
            # yastan/genislikten olculdugu anlamina gelir; hangi kovalarin
            # BOS oldugu da yazilir, cunku esas bilgi odur.
            empty = ", ".join(name for name in BUCKET_ORDER
                              if name not in filled)
            where = filled[0] if filled else "hicbir kova"
            lines.append(f"    TEK KOVA: gozlemlerin tamami {where} "
                         f"kovasinda; {empty} BOS - kovalar arasi fark "
                         "olculemedi.")
            return lines
        measured = [buckets[name].market_brier for name in filled]
        spread = max(measured) - min(measured)
        verdict = ("KOVALAR AYRISIYOR: piyasa tarafi tek bir sayiyla "
                   "ozetlenemez" if spread >= BUCKET_BRIER_GAP
                   else "kovalar arasi fark esigin altinda")
        lines.append(f"    kovalar arasi piyasa Brier farki {spread:.5f} "
                     f"(esik {BUCKET_BRIER_GAP:.5f}) -> {verdict}")
        return lines

    def describe(self) -> str:
        """Insanin okuyacagi rapor. Gecmeyen bir kapi SEBEBINI yazar."""
        head = "GECTI" if self.passed else "GECMEDI"
        lines = [f"=== KANIT KAPISI: {head} ==="]
        if self.non_default_thresholds:
            # DAMGA BASLIKTA. `[ORNEK ICI]` ile ayni deyim: gevsetilmis
            # bir esikle alinan "GECTI", varsayilan esiklerle alinan
            # "GECTI" gibi OKUNMAMALI. En sakin okuma bile (ilk uc satir)
            # bunu gormeli.
            lines.append(
                "[VARSAYILAN DISI ESIKLER: "
                + ", ".join(f"{k}={v}" for k, v in
                            sorted(self.non_default_thresholds.items()))
                + "]")
        lines += [
            f"ornek buyuklugu : {self.sample_size} / {self.required_markets} market",
            f"tamamlanmis     : {self.markets_completed} market"
            + (f", kapsama {self.coverage:.1%}" if self.coverage is not None
               else ", kapsama olculemedi"),
        ]
        if self.excluded:
            lines.append("dusen marketler (sebep -> adet):")
            for reason, count in sorted(self.excluded.items(),
                                        key=lambda kv: (-kv[1], kv[0])):
                lines.append(f"    {reason:<24} {count}")
        else:
            lines.append("dusen market yok")
        if self.filtered:
            # AYRI SAYAC: bunlar eksik veri DEGIL, kapinin sorusu disinda
            # kalan satirlar. Ustteki kovaya karissalardi kapsama orani
            # her zaman IYI yonde yanilirdi.
            lines.append("kapinin sorusu disinda kalanlar (aday olmayan):")
            for reason, count in sorted(self.filtered.items()):
                lines.append(f"    {reason:<24} {count}")

        model = "yok" if self.model_brier is None else f"{self.model_brier:.5f}"
        market = "yok" if self.market_brier is None else f"{self.market_brier:.5f}"
        # Her Brier satiri KENDI n'ini tasir: bu satirlar rapordan
        # kopariliip tek basina alintilanan satirlardir ve 24 marketlik
        # bir Brier farki ile 600 marketlik bir Brier farki ayni
        # cumleye benzer.
        lines += [
            f"Brier model     : {model}  (n={self.sample_size})",
            f"Brier piyasa    : {market}  (n={self.sample_size})",
            f"konvansiyon     : {self.convention} (hl={self.vol_halflife_s:g}s)"
            + ("" if self.convention_selected_out_of_sample
               else "  [ORNEK ICI - walk-forward secemedi]"),
            f"konvansiyonlarin GERCEKTEN ayristigi market: "
            f"{self.conventions_differ_on}",
            # PIYASA KOTASYONU NEREDEN GELDI. Brier'in piyasa tarafi uc
            # ayri yoldan gelebiliyor (bkz. `calibration._book_top`) ve
            # ucu ayni sayiya dusuyor. Kotasyonlarin kacinin karar aninin
            # kendi goruntusunden, kacinin ayni penceredeki daha eski bir
            # goruntuden, kacinin izgara kenarindaki tek tarafli bir
            # defterden geldigi RAPORDA durmali: aksi halde "piyasa
            # Brier'i" satiri, nasil olculdugu gorunmeden okunur.
            self._quote_line(),
            *self._bucket_lines(),
        ]
        for name, (m_brier, k_brier) in sorted(self.per_convention.items()):
            lines.append(
                f"    {name:<14} n={self.per_convention_n[name]:<6} model="
                + ("yok" if m_brier is None else f"{m_brier:.5f}")
                + "  piyasa="
                + ("yok" if k_brier is None else f"{k_brier:.5f}")
            )

        pnl = "yok (islem olmadi)" if self.shadow_pnl is None else f"{self.shadow_pnl:+.4f}"
        lines += [
            # DOLUM SAYISI VE t HER ZAMAN BASILIR, gecse de gecmese de:
            # 3. sart paranin yerine gecen sart ve kimse bir "GECTI"yi
            # kac dolum uzerinde durdugunu bilmeden okumamali.
            f"shadow PnL      : {pnl}   [status={self.shadow_status}]"
            + f"  ({self.shadow_fills} dolum / "
            + f"{self.shadow_markets_with_fills} market, t="
            + ("olculemedi" if self.shadow_pnl_t is None
               else f"{self.shadow_pnl_t:.2f}")
            + f", esik {self.min_pnl_t_stat:.2f})"
            + (f"  (simule {self.shadow_markets_simulated}/"
               f"{self.shadow_markets_requested} market"
               + ("" if self.shadow_coverage is None
                  else f", kapsama {self.shadow_coverage:.1%}") + ")"),
            f"    brut={self.shadow_gross_pnl:+.4f} ucret={self.shadow_fees:.4f} "
            f"rebate={self.shadow_rebates:.4f}",
            "    dolum orani="
            + ("yok" if self.shadow_fill_rate is None
               else f"{self.shadow_fill_rate:.3f}")
            + "  ters secim="
            + ("olculemedi" if self.shadow_adverse_bps is None
               else f"{self.shadow_adverse_bps:+.1f} bps"),
            f"    emirsiz market={self.shadow_markets_without_orders}",
        ]
        if self.shadow_skipped:
            lines.append("    shadow atlamalari: " + ", ".join(
                f"{k}={v}" for k, v in sorted(self.shadow_skipped.items())))

        wf = self.walk_forward
        lines.append(
            f"walk-forward    : {len(wf.folds)} dilim / {wf.observations} gozlem"
            f" (karsilastirilabilirlik icin dusen: "
            f"{wf.dropped_for_comparability})"
        )
        for fold in wf.folds:
            mark = "gecti" if fold.passed else "KALDI"
            lines.append(
                f"    dilim {fold.index}: egitim {fold.train_size} -> test "
                f"{fold.test_size}, secilen {fold.chosen.label()}, "
                f"model {fold.model_brier:.5f} vs piyasa "
                f"{fold.market_brier:.5f} [{mark}]"
            )

        lines.append("guvenilirlik egrisi (kova -> adet, gozlenen oran):")
        for i, b in enumerate(self.reliability):
            # "veri yok" ile 0.000 AYRI: ikincisi "bu araliktaki her
            # tahmin yanlis cikti" demektir, birincisi "bu aralikta hic
            # tahmin yok". Ayni hucrede ayni sayiyla gosterilselerdi
            # modelin hic girmedigi bolge mukemmel kalibre gorunurdu.
            rate = "veri yok" if b.observed_rate is None else f"{b.observed_rate:.3f}"
            close = "]" if i == len(self.reliability) - 1 else ")"
            lines.append(
                f"    [{b.lower:.1f}, {b.upper:.1f}{close}  n={b.count:<6} {rate}")

        if self.reasons:
            lines.append("SEBEPLER:")
            lines.extend(f"  - {r}" for r in self.reasons)
        else:
            lines.append("dort sartin dordu de saglandi.")
        lines.append(
            f"(sure {self.elapsed_s:.2f}s, defter sorgusu {self.book_queries})")
        return "\n".join(lines)


def pnl_null_sigma(
    fills: Sequence[ShadowFill], observations: Sequence[Observation]
) -> tuple[float, int]:
    """Sifir kenar varsayimi altinda toplam PnL'in standart sapmasi.

    Bkz. `MIN_PNL_T_STAT`. Sacilim MARKET basina toplanir: ayni
    marketteki iki dolum ayni kapanisa bagli oldugu icin BAGIMSIZ
    DEGILDIR, ve onlari ayri gozlem saymak sacilimi kucuk gosterir -
    yani kari oldugundan anlamli gosterir. Tam ters yonde hata.

    (sigma, dolumu olan market sayisi) doner. Hicbir markette net
    pozisyon yoksa (ornegin alis ve satis birbirini tam goturmusse)
    sigma 0.0'dir ve cagiran bunu "olculemedi" saymalidir - sifira
    bolmek yerine.
    """
    by_market: dict[str, dict[str, float]] = {}
    for fill in fills:
        net = by_market.setdefault(fill.market_id, {})
        signed = fill.shares if fill.side == "buy" else -fill.shares
        net[fill.token_id] = net.get(fill.token_id, 0.0) + signed
    probs = {o.market_id: o.market_prob for o in observations}
    tokens = {o.market_id: (o.token_up, o.token_down) for o in observations}

    variance = 0.0
    for market_id, net in by_market.items():
        p = probs.get(market_id)
        if p is None:
            # GOZLEMI OLMAYAN BIR MARKETTE DOLUM: strateji fiyatlamadigi
            # bir markete kotasyon koymus demektir, yani KOD hatasi -
            # veri eksigi degil. Sessizce atlanirsa o marketin sacilimi
            # toplama girmez, sigma KUCUK cikar ve t BUYUR: tam ters
            # yonde, yani kapiyi kolaylastiran yonde bir hata.
            raise ValueError(
                f"dolumu olan market gozlemler arasinda yok: {market_id!r}")
        up, down = tokens[market_id]
        # Iki sonuclu markette odeme net_up*1{Up} + net_down*1{Down};
        # varyansi (net_up - net_down)^2 * p(1-p).
        exposure = net.get(up, 0.0) - net.get(down, 0.0)
        variance += exposure * exposure * p * (1.0 - p)
    return math.sqrt(variance), len(by_market)


def _non_default_thresholds(config: GateConfig) -> dict[str, str]:
    """Modul varsayilanindan SAPAN her esigi adiyla dondurur.

    NEDEN GEREKLI: butun esikler parametredir (dogru), ama gevsetilmis
    esiklerle alinan bir "GECTI" ve sifir cikis kodu, varsayilan
    esiklerle alinanla AYNI gorunurdu. Cikis koduna bakan bir CI adimi
    ikisini ayirt edemezdi. Hicbir knob CLI'dan erisilebilir degil - yani
    bu kutuphane yanlis kullanimi, canli bir acik degil - ama "iki durum
    tek goruntuye cokuyor ve insanin okudugu surum daha SAKIN olan"
    seklinin ta kendisi.

    Karsilastirma dataclass ALAN VARSAYILANLARINA gore yapilir, elle
    tutulan bir listeye gore degil: yeni bir esik eklendiginde burayi
    guncellemeyi unutmak, o esigi sessizce damgasiz birakirdi.
    """
    stamped: dict[str, str] = {}

    def walk(obj, skip: frozenset[str]) -> None:
        for field_info in fields(obj):
            if field_info.name in skip:
                continue
            default = field_info.default
            if default is MISSING:
                continue
            value = getattr(obj, field_info.name)
            if value != default:
                stamped[field_info.name] = f"{value!r} (varsayilan: {default!r})"

    # `research` ic config; `now` bir esik degil, testlerin duvar saatini
    # sabitleme knob'u - damgalanirsa damga her testte gorunur ve okuyan
    # onu gormemeyi ogrenir.
    walk(config, frozenset({"research"}))
    walk(config.research, frozenset({"now"}))
    return stamped


def _conventions_differ_on(
    by_convention: Mapping[str, ObservationSet]
) -> int:
    """Iki konvansiyonun GERCEKTEN farkli strike urettigi market sayisi.

    Bu sayi olmadan konvansiyon karsilastirmasi anlamsizdir: 60 saniyelik
    pencerede tek tick varsa uretilen "TWAP" spot ile SAYISAL OLARAK
    AYNIDIR ve iki konvansiyon ayni Brier'i verir. O durumda "ikisi de
    ayni derecede iyi" degil, "veri ayrimi yapacak kadar yogun degil"
    dogru cumledir.
    """
    sets = list(by_convention.values())
    if len(sets) < 2:
        return 0
    strikes: dict[str, list[float]] = {}
    for obs_set in sets:
        for obs in obs_set.observations:
            strikes.setdefault(obs.market_id, []).append(obs.strike)
    differ = 0
    for values in strikes.values():
        if len(values) < len(sets):
            continue
        # TEK TANIM. Bu satir bir zamanlar kendi toleransini (1e-12)
        # tasiyordu ve Karar 1 baskasini (1e-9); ayni rapor ayni soruya
        # iki farkli sayi veriyordu.
        if strikes_differ(values):
            differ += 1
    return differ


def run_proof_gate(
    archive: Archive, config: GateConfig | None = None,
    *, data: ResearchData | None = None,
) -> ProofGateReport:
    """Dort sarti olcer ve GECIP GECMEDIGINI sebepleriyle doner.

    `data` verilirse arsiv TEKRAR okunmaz; teshisler ayni okumayi
    paylasabilsin diye var (bkz. `main`). Verilmezse burada okunur.
    """
    config = config or GateConfig()
    started = time.perf_counter()
    rc = config.research

    if data is None:
        data = load_research_data(archive, rc)
    wf = walk_forward_from_data(data, rc)
    selected = wf.selected
    out_of_sample = selected is not None
    if selected is None:
        # Walk-forward aday SECEMEDI (dilim kurulamadi). Izgaranin ilk
        # adayiyla olculur ve bu ACIKCA raporlanir: ornek ici bir secim,
        # ornek disi bir secim gibi gorunmemeli.
        selected = rc.candidates()[0]

    by_convention = {
        conv.value: observations_for(
            data, Candidate(conv, selected.vol_halflife_s), rc)
        for conv in rc.conventions
    }
    obs_set = by_convention[selected.convention.value]
    observations = obs_set.observations
    sample_size = len(observations)

    model_brier = obs_set.model_brier()
    market_brier = obs_set.market_brier()
    curve = (reliability_curve([o.model_prob for o in observations],
                               [o.outcome for o in observations], bins=10)
             if observations else ())

    orders = build_orders(observations, config)
    engine = ShadowEngine(archive, category=config.category)
    shadow: ShadowResult = engine.replay(
        QuoteStrategy(MappingProxyType(dict(orders))),
        [o.market_id for o in observations],
    )

    reasons: list[str] = []
    failures: list[str] = []

    def fail(code: GateFailure, text: str) -> None:
        failures.append(str(code))
        reasons.append(text)

    # --- Sart 2: ornek buyuklugu. ILK sirada, cunku digerlerinin hepsi
    # bu sayinin uzerinde durur: 24 marketlik bir Brier farki gurultudur
    # ve "model piyasayi yendi" diye okunmamalidir.
    if sample_size < config.required_markets:
        fail(GateFailure.INSUFFICIENT_DATA,
             f"GECMEDI - YETERSIZ VERI: {sample_size} / "
             f"{config.required_markets} market")

    # --- Ek sart: dusen marketler. Sessizce atilmis marketlerin uzerinde
    # duran bir "gecti", bu kapinin uretebilecegi en kotu ciktidir.
    coverage = obs_set.coverage
    if coverage is not None and coverage < config.min_coverage:
        detail = ", ".join(f"{k}={v}" for k, v in sorted(
            obs_set.excluded.items(), key=lambda kv: (-kv[1], kv[0])))
        fail(GateFailure.LOW_COVERAGE,
             f"KAPSAMA DUSUK: tamamlanmis {obs_set.markets_seen} marketin "
             f"yalnizca {sample_size}'i olculebildi ({coverage:.1%} < "
             f"{config.min_coverage:.0%}); dusenler: {detail or 'yok'}")

    # --- Sart 1: model piyasayi yenmeli
    if model_brier is None or market_brier is None:
        fail(GateFailure.NO_SCORE,
             "Brier skoru hesaplanamadi: tek bir gozlem bile uretilemedi")
    elif not model_brier < market_brier:
        fail(GateFailure.MODEL_LOST_TO_MARKET,
             f"Brier: model {model_brier:.5f} piyasayi "
             f"{market_brier:.5f} YENEMEDI")

    # --- Ek sart: SIMULASYON kapsamasi. Gozlem kapsamasinin
    # (LOW_COVERAGE) shadow tarafindaki ikizi ve AYNI sebeple var:
    # 500 marketin 400'u defter kararmasindan atlanmisken kalan 100'un
    # PnL'i "ucret ve slippage sonrasi pozitif" diye raporlanirsa, veri
    # eksikligi yine kendini KANIT olarak gosterir. `ShadowResult`
    # atlamalari zaten sayiyor; sayilmasi yetmez, KARARA girmesi
    # gerekir.
    #
    # EMIRSIZ MARKETLER PAYDADAN DUSULMEZ AMA ATLAMA SAYILMAZ: kenar
    # gormedigi icin kotasyon vermemek bir KARARDIR, veri eksigi degil.
    shadow_coverage = (
        None if shadow.markets_requested == 0
        else 1.0 - shadow.skipped_total / shadow.markets_requested)
    if shadow_coverage is not None and shadow_coverage < config.min_coverage:
        detail = ", ".join(f"{k}={v}" for k, v in sorted(
            shadow.skipped.items(), key=lambda kv: (-kv[1], kv[0])))
        fail(GateFailure.LOW_SHADOW_COVERAGE,
             f"SHADOW KAPSAMASI DUSUK: istenen {shadow.markets_requested} "
             f"marketin {shadow.skipped_total}'i simule EDILEMEDI "
             f"({shadow_coverage:.1%} < {config.min_coverage:.0%}); "
             f"atlamalar: {detail or 'yok'}")

    # --- Sart 3: ucret ve rebate sonrasi PnL pozitif VE sifirdan
    # ayirt edilebilir. Ikinci yari olmadan sart, uc dolumluk +0.01 ile
    # saglanabilirdi - ve sart 3 bu kapida PARANIN yerine gecen sarttir.
    pnl_sigma, markets_with_fills = pnl_null_sigma(
        shadow.trades, observations)
    pnl_t = (None if not pnl_sigma or shadow.pnl is None
             else shadow.pnl / pnl_sigma)
    if shadow.pnl is None:
        fail(GateFailure.SHADOW_NO_TRADES,
             f"shadow PnL yok: hicbir emir dolmadi "
             f"(status={shadow.status.value}, emir={shadow.orders_placed})")
    elif shadow.pnl <= 0.0:
        fail(GateFailure.SHADOW_PNL_NOT_POSITIVE,
             f"shadow PnL ucret ve rebate sonrasi pozitif DEGIL: "
             f"{shadow.pnl:+.4f} ({len(shadow.trades)} dolum, "
             f"{markets_with_fills} markette)")
    elif pnl_t is None:
        fail(GateFailure.SHADOW_PNL_NOT_SIGNIFICANT,
             f"shadow PnL {shadow.pnl:+.4f} ama SACILIMI OLCULEMEDI "
             f"({len(shadow.trades)} dolum, {markets_with_fills} markette; "
             f"net pozisyon sifir). Sifirdan ayirt edilemeyen bir kar "
             f"karliligin kaniti degildir.")
    elif pnl_t < config.min_pnl_t_stat:
        fail(GateFailure.SHADOW_PNL_NOT_SIGNIFICANT,
             f"shadow PnL {shadow.pnl:+.4f} POZITIF AMA SIFIRDAN AYIRT "
             f"EDILEMEZ: t={pnl_t:.2f} < {config.min_pnl_t_stat:.2f} "
             f"(sifir kenar altinda sacilim {pnl_sigma:.4f}; "
             f"{len(shadow.trades)} dolum, {markets_with_fills} markette). "
             f"Bir avuc dolumla saglanan 3. sart karliligi sinamaz.")

    # --- Sart 4: walk-forward. Kodu KAYNAKTAN gelir; burada tek bir
    # koda indirgenseydi "sinanmadi" ile "yenildi" ayni gorunurdu.
    for code, text in wf.failures:
        failures.append(code)
        reasons.append(text)

    # --- Ek sart: konvansiyonlar sart 1 uzerinde ANLASMALI
    differ_on = _conventions_differ_on(by_convention)
    verdicts = {}
    for name, other in by_convention.items():
        m_brier, k_brier = other.model_brier(), other.market_brier()
        verdicts[name] = (
            None if m_brier is None or k_brier is None else m_brier < k_brier)
    decided = {v for v in verdicts.values() if v is not None}
    if differ_on > 0 and len(decided) > 1:
        # Iki okuma AYRISIYOR ve sart 1 hakkinda ZIT sey soyluyor. Hangi
        # strike konvansiyonunun gercek oldugu hala acik demektir; acik
        # bir soru uzerinde "gecti" demek, tahmini kanit yerine koymaktir.
        fail(GateFailure.CONVENTION_DISAGREEMENT,
             "strike konvansiyonlari sart 1'de ANLASMIYOR: "
             + ", ".join(f"{k}={'yener' if v else 'yenemez'}"
                         for k, v in sorted(verdicts.items()) if v is not None)
             + f" ({differ_on} markette strike gercekten farkli)")

    return ProofGateReport(
        passed=not reasons,
        sample_size=sample_size,
        reasons=tuple(reasons),
        failures=tuple(failures),
        required_markets=config.required_markets,
        markets_completed=obs_set.markets_seen,
        excluded=obs_set.excluded,
        filtered=obs_set.filtered,
        coverage=coverage,
        model_brier=model_brier,
        market_brier=market_brier,
        convention=selected.convention.value,
        vol_halflife_s=selected.vol_halflife_s,
        convention_selected_out_of_sample=out_of_sample,
        per_convention=MappingProxyType({
            name: (s.model_brier(), s.market_brier())
            for name, s in by_convention.items()
        }),
        per_convention_n=MappingProxyType({
            name: len(s.observations) for name, s in by_convention.items()
        }),
        conventions_differ_on=differ_on,
        shadow_pnl=shadow.pnl,
        shadow_status=shadow.status.value,
        shadow_gross_pnl=shadow.gross_pnl,
        shadow_fees=shadow.fees_paid,
        shadow_rebates=shadow.rebates,
        shadow_fill_rate=shadow.fill_rate,
        shadow_adverse_bps=shadow.adverse_selection_bps,
        shadow_skipped=shadow.skipped,
        shadow_markets_without_orders=shadow.markets_without_orders,
        shadow_markets_requested=shadow.markets_requested,
        shadow_markets_simulated=shadow.markets_simulated,
        shadow_coverage=shadow_coverage,
        shadow_fills=len(shadow.trades),
        shadow_markets_with_fills=markets_with_fills,
        shadow_pnl_sigma=pnl_sigma,
        shadow_pnl_t=pnl_t,
        min_pnl_t_stat=config.min_pnl_t_stat,
        walk_forward=wf,
        reliability=tuple(curve),
        observations=observations,
        non_default_thresholds=_non_default_thresholds(config),
        elapsed_s=time.perf_counter() - started,
        book_queries=data.book_queries,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m polybot.research.proof_gate`.

    Arsivi SALT-OKUNUR acar: kapinin isi olcmek, yazmak degil. Yazma kolu
    toplayicinindir ve o kol baskasindayken bu surec hic acamaz - o
    durumda sessizce bos bir arsiv uydurmak yerine hata verir.
    """
    parser = argparse.ArgumentParser(
        description="Kanit kapisi: dort sarti arsive karsi olcer.")
    parser.add_argument("--data-dir", default="data", type=Path)
    parser.add_argument("--required-markets", default=REQUIRED_MARKETS, type=int)
    parser.add_argument("--no-diagnostics", action="store_true",
                        help="uc karar olcumunu atla (yalnizca kapi raporu)")
    args = parser.parse_args(argv)

    # Windows konsolu cp1254/cp437 olabilir; rapor Turkce ve sayilarla
    # dolu, bir UnicodeEncodeError yuzunden hic basilmamasindansa
    # degistirilmis karakterle basilsin.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    logging.basicConfig(level=logging.ERROR)
    config = GateConfig(required_markets=args.required_markets)
    archive = Archive(args.data_dir, read_only=True)
    try:
        data = load_research_data(archive, config.research)
        report = run_proof_gate(archive, config, data=data)
        print(report.describe())
        if not args.no_diagnostics:
            # UC KARAR. Kapinin gecip gecmemesinden BAGIMSIZ basilir:
            # "yetersiz veri" cikan bir kosumda bile hangi sorularin hala
            # acik oldugu gorunmeli - kapanan bir kapi, acik sorulari
            # gizlemek icin bir sebep degil.
            print()
            print(compare_conventions(data, config.research).describe())
            print()
            print(log_price_approximation(
                archive, data, config.research).describe())
            print()
            print(sigma_vs_density(
                data, report.observations, config.research).describe())
    finally:
        archive.close()
    # Gecmeyen kapi SIFIR DISI doner: bir CI adimi "kapi gecti mi" sorusunu
    # ciktiyi ayristirarak degil cikis koduyla cevaplayabilmeli.
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
