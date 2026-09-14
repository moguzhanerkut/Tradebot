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

HER "GECMEDI" KENDI SEBEBINI DONDURUR (tam kume: `GateFailure`). Prosaya
bir SAYI yazilmaz: bu satir bir donem sebep sayisini ELLE yaziyordu ve o
sayi, kodun urettigi ad sayisinin UCTE BIRIYDI. `passed=False` tek basina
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
from dataclasses import MISSING, dataclass, field, fields, replace
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

from polybot.core.types import Market
from polybot.pricing import fair_value
from polybot.research import calibration, coverage_audit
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
from polybot.shadow import engine as shadow_engine
from polybot.shadow import fees as shadow_fees
from polybot.shadow.engine import (
    FILL_CHANCES,
    FillChance,
    MakerOrder,
    OrderFillChance,
    ShadowEngine,
    ShadowFill,
    ShadowResult,
    fill_chance_counts,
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
#
# BU SAYI 3. SARTA IKI BAR KOYUYOR, BIR DEGIL - ve bir donem bu yorum
# yalnizca birincisini "bar" diye sunuyordu.
#
#   (a)  t = pnl / sigma_0  >=  2.0
#   (b)  kuyruk <= normal_tail(2.0)   (esik ayri bir knob DEGIL, bkz.
#        `tail_alpha`; `run_proof_gate` ikisini birden arar)
#
# `EXACT_TAIL_MAX_MARKETS`in USTUNDE (b) `normal_tail(edge/sigma_0)`
# olarak hesaplanir, yani tam olarak `edge/sigma_0 >= 2.0` demektir.
# VE `edge` ILE `pnl` AYNI SAYI DEGILDIR:
#
#   edge = sum_m E_m (x_m - p_m)          <- yalnizca maruziyet
#   pnl  = edge + sum_m E_m (p_m - dolum fiyati) + rebate - ucret
#
# `p_m` KARAR ANINDAKI DEFTER MID'I (`Observation.market_prob`). Iki
# sayi, marketin KENDI fiyatina gore yakalanan marj + rebate - ucret
# kadar ayrisir ve HANGISININ BAGLADIGI O FARKIN ISARETINE, yani
# KOSUMA baglidir:
#
#   fark > 0 (pnl > edge): dolum mid'in IYI tarafinda. (b) (a)dan SIKI,
#                          fiili bariyer `edge/sigma_0 >= 2.0`.
#   fark < 0 (pnl < edge): dolum mid'in KOTU tarafinda. (a) baglar,
#                          kuyruk bari GEVSEKTIR.
#
# IKINCISI ISTISNA DEGIL, OLAGAN HAL - VE BU OLCULDU. `quote_for`
# modelin fiyatindan `margin` kadar geride durup defteri IYILESTIREN bir
# fiyat koyuyor; marketin fiyatina karsi kenari olan bir model mid'in
# ICINDEN kote eder ve mid'in OTE tarafinda dolar. Sentetik kosumda 600
# emrin 600'U mid'in `pnl < edge` tarafindaydi, ve olculen kosum:
#
#   pnl = 15.0
#   t (pnl/sigma_0)                  = 7.73821725552934
#   kuyruk                           = 4.742868785536874e-15  [normal]
#   kuyrugun ima ettigi t            = 7.7459666924148...
#   -> BAGLAYAN: t-stat; kuyruk bari daha GEVSEK.
#
# ISARET YINE DE GARANTI DEGIL (rebate ters yone iter), bu yuzden iki
# sayi da HER ZAMAN basiliyor ve kapi IKISINI birden ariyor. "2.0 tek
# bir bardir" cumlesi eksikti; "pnl > edge oldugu icin kuyruk kesinlikle
# daha siki" cumlesi ise YANLISTI.
#
# KUYRUK ESIGI AYRI BIR KNOB DEGIL - DOGRULANDI:
#   normal_tail(2.0) == 0.022750131948179216 == report.shadow_pnl_tail_alpha
#
# Bkz. tests/research/test_proof_gate.py,
# `test_at_scale_the_tail_bar_is_measured_on_the_EDGE_not_the_pnl` ve
# `test_the_two_bars_of_condition_three_are_not_the_same_number`.
MIN_PNL_T_STAT = 2.0

# Sart 3'un IKINCI bari: kac AYRI MARKET net pozisyon tasidi.
#
# `MIN_PNL_T_STAT`in yukaridaki savunmasi ("adet degil, oran") TEK
# BASINA TUTMUYOR ve bunun aritmetigi olculdu: `t` bir NORMAL
# YAKLASIMDIR, altindaki odeme ise Bernoulli'dir ve katki veren market
# sayisina alt sinir yoksa dagilim ayrik ve carpik kalir. TEK marketle
#
#     t = (1 - fiyat + rebate) / sqrt(p(1-p))  ~  sqrt((1 - p) / p)
#
# yani p <= 0.20 olan HERHANGI bir uzun-atis dolumu tuttugunda t >= 2
# olur; gercek bos-hipotez kuyrugu ise p'nin KENDISIDIR, yani 0.20'ye
# kadar cikar. Dolum kaybederse pnl <= 0 ile durustce duser - dolayisiyla
# bu bir YAZI-TURA ve kapi %20'ye varan olasilikla "GECTI" derdi. Uc
# marketle p=0.35'te gercek kuyruk 0.043 (olculdu).
#
# BU ESIK MEVCUDU GEVSETMEZ, EKLER. t sarti oldugu gibi duruyor.
#
# NEDEN 20:
#   - Esit maruziyette tek bir marketin sacilimdaki payi sigma_0/sqrt(M).
#     M=20'de bir kapanis olcumun ~%22'si; altinda tek bir 15 dakikalik
#     olay olculen kenarin CEYREGINDEN fazlasini tasir ve olculen sey
#     strateji degil o market olur.
#   - Yakin-para marketlerde bos hipotezin EN KABA atomu (hepsinin ayni
#     yone kapanmasi) 2^-M. M=20'de ~1e-6, esigin ima ettigi ~0.023'luk
#     kuyrugun bes mertebe altinda: tam kuyruk bir SINAMA olabiliyor,
#     kendi granulerliginin yuvarlamasi degil.
# Sayi asagi cekilirse bu iki cumlenin ikisi de bozulur.
MIN_PNL_MARKETS = 20

# Bos hipotez kuyrugunun TAM hesaplandigi en buyuk market sayisi.
#
# SINIR ISTATISTIKSEL DEGIL, MALIYET SINIRI - ve boyle yazildigi icin
# yanlis okunamaz. Her market iki atomludur (Up/Down) ve marketler
# bagimsizdir, yani dagilim sonlu; `null_tail_probability` onu dal-sinir
# ile tarar. 40 marketin ustunde aramanin maliyeti ongorulemez olur, bu
# yuzden orada normal yaklasima donulur VE rapor `yontem=normal` yazar.
# Iki yontem ayni alanda ayirt edilemeden DURMAZ: "0.0228 saydim" ile
# "0.0228 tahmin ettim" ayni sayidir ama ayni cumle degildir.
EXACT_TAIL_MAX_MARKETS = 40

# Dal-sinir aramasinin ikinci freni. Budanamayan bir kurgu 2^40 yaprak
# uretebilirdi; butce asilirsa kuyruk TAM hesaplanamamis demektir ve
# yontem yine ADIYLA raporlanir - sessizce normal yaklasima dusulmez.
EXACT_TAIL_NODE_BUDGET = 2_000_000

# KUYRUGUN NASIL BULUNDUGU - HER CEVAP AYRI BIR AD (tam kume:
# `TAIL_METHODS`).
#
# Ilk yazimda uc ayri gerceklik tek bir "normal" etiketine cokuyordu:
# (a) market sayisi sinirin ustunde, normal yaklasim BILEREK kullanildi;
# (b) tam kuyruk denendi ve BUTCE ASILDI, normal yaklasima DUSULDU;
# (c) hicbir markette net pozisyon yok, kuyruk HIC hesaplanmadi ama alan
# yine "yontem=normal" yaziyordu. Ucu de raporda ayni cumleyi
# uretiyordu ve insanin okudugu surum en sakin olandi.
TAIL_EXACT = "tam"
TAIL_NORMAL = "normal"
TAIL_NORMAL_BUDGET = "normal (tam kuyruk butceyi asti)"
TAIL_UNMEASURED = "olculemedi (net pozisyonlu market yok)"

# KUYRUK YONTEMLERININ TAM KUMESI - prosaya bir SAYI yerine bu AD
# yazilir. Bir `TAIL_*` sabiti eklenip buraya yazilmazsa test duser.
TAIL_METHODS = (
    TAIL_EXACT, TAIL_NORMAL, TAIL_NORMAL_BUDGET, TAIL_UNMEASURED,
)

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

# Model piyasadan KAC KAT daha emin olunca rapor GURULTU CIKARIR.
#
# BU BIR KAPI SARTI DEGIL, BIR GORUNURLUK ALETIDIR. Sigma'nin dis
# tabani `fair_value`da (bkz. `MIN_SIGMA_PER_SQRT_S`); buradaki
# sayi baska bir soruyu sorar: uretilen OLASILIK, piyasanin fiyatina
# gore ne kadar uc? Olculen bir ornekte model 0.000042, piyasa 0.035
# diyordu - 800 KAT daha emin - ve bu hicbir yerde isaretlenmiyordu.
#
# NEDEN 10: modelin olculen Brier ustunlugu 0.01 mertebesinde. 10 katlik
# bir kuyruk orani, piyasanin %3.5 dedigi bir olaya model %0.35 diyor
# demektir - yani piyasa bir BUYUKLUK MERTEBESI yaniliyor. Boyle bir
# iddia dogru olsaydi Brier farki 0.01'in cok ustunde olurdu; olmadigina
# gore o kendinden eminlik BILGI DEGIL. 10, "bir buyukluk mertebesi"nin
# kendisi; olculen canli ornek onun iki mertebe otesindeydi.
MODEL_CONFIDENCE_RATIO_ALARM = 10.0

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


def confidence_ratio(obs: Observation) -> float:
    """Model, piyasadan KAC KAT daha emin - kuyruk olasiliklarinin orani.

        oran = min(piyasa, 1-piyasa) / min(model, 1-model)

    KESINLIGI OLCER, ANLASMAYI DEGIL. Model 0.99 ve piyasa 0.01 derken
    oran 1.0'dir: ikisi de ayni derecede emin, yalnizca ZIT yonde. "Ayni
    seyi mi soyluyorlar" sorusunu Brier cevapliyor; bu sayi ona
    karismamali, yoksa tek sayi iki soruya cevap verirdi.

    Model tam 0.0/1.0 derken piyasa hala belirsizse oran SONSUZDUR ve
    oyle doner. Sonlu bir sayiya yuvarlamak, olcegin en ucundaki vakayi
    en sakin satira cevirirdi.
    """
    model_tail = min(obs.model_prob, 1.0 - obs.model_prob)
    market_tail = min(obs.market_prob, 1.0 - obs.market_prob)
    if model_tail <= 0.0:
        # Ikisi de kesinse oran 1: "esit derecede emin".
        return math.inf if market_tail > 0.0 else 1.0
    return market_tail / model_tail


# --- KAPININ SAYMADIGI UFUKLAR ------------------------------------------
#
# Kapi TEK bir ufku sayar (`ResearchConfig.horizon_s`); disindaki her
# market `wrong_horizon` ile FILTRELENIR. Filtre dogru - ama filtrelenen
# ufuk hakkinda HICBIR SEY SOYLEMEMEK, o ufkun OLCULEMEDIGI izlenimini
# verir.
#
# OLCULEN KUSUR: kapi 2948 adet 5 dakikalik marketi `wrong_horizon` diye
# atiyordu ve tam orada raporun en guclu sayisi duruyordu -
#
#     5 dakika   model +0.00946 kaybediyor   t=+5.66   n=2519
#     15 dakika  model +0.00184 kaybediyor   t=+0.61   n= 779
#
# yani kapinin HIC BAKMADIGI ufukta sonuc tartismasiz, baktigi ufukta
# gurultu. Kapi "yetersiz veri" diye kapandi ve okuyan, modelin
# olculebilir bicimde piyasadan kotu oldugunu hicbir yerden goremedi.
#
# BU BIR KAPI SARTI DEGIL VE OLMAMALI - ve gerekce iki katli:
#   (a) Spec Bolum 8'in 2. sarti 15 dakikalik marketi ADLANDIRIYOR ve
#       `REQUIRED_MARKETS` o ufkun buyuklugune gore secildi;
#   (b) iki ufkun gozlemleri TEK bir Brier'de TOPLANAMAZ - farkli
#       ufuklarda hem modelin hem piyasanin belirsizligi farklidir ve
#       birlesik sayi iki soruya birden cevap verirdi.
# Bu yuzden teshis AYRI SATIRDA durur ve hicbir yerde toplanmaz.
DIAGNOSTIC_HORIZONS_S = (300,)


@dataclass(frozen=True)
class PairedBrier:
    """Gozlem basina ESLESMIS Brier farki ve onun KENDI sacilimi.

        d_i  = (model_i - y_i)^2 - (piyasa_i - y_i)^2
        edge = ortalama(d_i),   se = sd(d_i) / sqrt(n)

    `edge`, iki Brier'in farkiyla AYNI SAYIDIR - ayri bir soru degil,
    ayni sorunun yaninda duran sacilimdir. ESLESMIS olmasi zorunlu: iki
    Brier ayri ayri hesaplanip cikarilsaydi fark yine ayni cikardi ama
    sacilimi olcmenin yolu kalmazdi, cunku iki skor AYNI sonuclar
    uzerinde duruyor.

    `se` `n < 2`de `None` - 0.0 DEGIL (bkz. `ConfidenceGap.se`).
    """
    n: int
    edge: float
    se: float | None

    @property
    def t(self) -> float | None:
        if self.se is None or self.se <= 0.0:
            return None
        return self.edge / self.se


def paired_brier(
    observations: Sequence[Observation]
) -> PairedBrier | None:
    """Gozlemlerden eslesmis Brier farki. Gozlem yoksa None.

    ISARET: POZITIF = model piyasaya KAYBEDIYOR.
    """
    if not observations:
        return None
    diffs = [(o.model_prob - o.outcome) ** 2
             - (o.market_prob - o.outcome) ** 2
             for o in observations]
    n = len(diffs)
    mean = sum(diffs) / n
    se = (None if n < 2 else
          math.sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1) / n))
    return PairedBrier(n=n, edge=mean, se=se)


@dataclass(frozen=True)
class HorizonDiagnostic:
    """Tek bir ufkun olculmus hali - KAPI SARTINA GIRIP GIRMEDIGIYLE.

    `counted_by_gate` bu satirin dort sartin icinde mi disinda mi
    oldugunu soyler ve ayni tabloda iki tur satir bulunmasinin TEK
    guvencesi odur: etiketsiz durduklarinda okuyan ikisini de "kapi
    olctu" diye okur.
    """
    horizon_s: int
    counted_by_gate: bool
    markets_seen: int
    n: int
    coverage: float | None
    model_brier: float | None
    market_brier: float | None
    paired: PairedBrier | None
    # DUSEN MARKETLER SEBEBIYLE. Kapinin kendi ufkunun dusenleri raporda
    # ZATEN ayri bir blokta duruyor; teshis ufuklarinda ayni bilgi tek
    # bir KAPSAMA oranina cokerdi ve okuyan "%85 neden %85" diye
    # soramazdi.
    excluded: Mapping[str, int] = MappingProxyType({})


def horizon_diagnostic(
    horizon_s: int, counted_by_gate: bool, obs_set: ObservationSet
) -> HorizonDiagnostic:
    """Bir gozlem kumesini tek bir ufuk satirina indirger."""
    rows = obs_set.observations
    return HorizonDiagnostic(
        horizon_s=horizon_s,
        counted_by_gate=counted_by_gate,
        markets_seen=obs_set.markets_seen,
        n=len(rows),
        coverage=obs_set.coverage,
        model_brier=obs_set.model_brier(),
        market_brier=obs_set.market_brier(),
        paired=paired_brier(rows),
        excluded=obs_set.excluded,
    )


# --- KAPININ VARSAYDIGI EKSENLER ----------------------------------------
#
# BIR SARTIN "OLCULDUGUNU" SOYLEMEK, OLCUMUN DAYANDIGI EKSENIN VERIDE
# GERCEKTEN DEGISTIGINI SOYLEMEZ.
#
# OLCULEN KUSUR: arsivdeki 3956 marketin 3956'sinda `twap_window_s = 60`
# ve karar ani HER ZAMAN `range_end - 90 s` idi. Bu kapinin fiyatlama
# tezinin TAMAMI uzlasma varyansinin kubik cokmesidir:
#
#     pencere ONCESI   Var = sigma^2 (c + W/3)
#     pencere ICINDE   Var = sigma^2 d^3 / (3 W^2)
#
# yani kenarin gelmesi beklenen yer `c`nin (karar aninin pencere
# ACILISINA uzakligi) degistigi yerdir. O eksen orneklemde HIC VARYE
# ETMEDI - ve rapor bunu SOYLEMEDEN "dort sart olculdu" yaziyordu. Dort
# sart gercekten olculmustu; yaniltici olan, olculmeyen seyin
# olculmusler gibi SESSIZ durmasiydi.
#
# BU BIR KAPI SARTI DEGIL ve olmamali: tek degerli bir eksen bir ARIZA
# degil, arsivin sekli. Kapi bundan dolayi GECMEZLIK etmez; yalnizca
# sinamadigi seyi ADIYLA soyler.
#
# HANGI EKSENLER KAPSAMDA - `THESIS_AXES`. Kapsam disinda kalanlar
# `AXES_OUT_OF_SCOPE`ta ADIYLA ve GEREKCESIYLE duruyor: neyi kapsadigini
# soyleyip neyi kapsamadigini susan bir blok, kapsamadigi sey hakkinda
# yine yanlis guvence verirdi.

# Raporda tek tek yazilan EN FAZLA ayri deger. Ustunde kalanlar "... (+N
# deger daha)" diye ozetlenir; aralik (`lo`, `hi`) HER ZAMAN yazilir,
# yani kisaltma bir bilgiyi yok etmez.
AXIS_VALUE_SAMPLE = 8


@dataclass(frozen=True)
class AxisSpec:
    """Kapinin bir varsayim tasidigi TEK bir eksen.

    `source` EKSENIN KIMIN ELINDE OLDUGUNU soyler ve bu ayrim raporun
    anlamini degistirir: arsivden gelen bir eksenin tek degerli olmasi
    VERININ sekli, kapinin kendi knob'undan gelen bir eksenin tek
    degerli olmasi ise KAPININ KOSUM SEKLIDIR - ikincisi ancak kapi
    birden cok degerle kosulursa sinanabilir.
    """
    name: str
    unit: str
    source: str
    assumption: str


AXIS_TWAP_WINDOW = AxisSpec(
    name="W = TWAP uzlasma penceresi",
    unit="s",
    source="ARSIV (markets.twap_window_s)",
    assumption=(
        "pencere ICINDE varyans sigma^2 d^3/(3 W^2) ile coker; W tek "
        "degerliyse bu cokusun W bagimliligi hic sinanmamistir"),
)
AXIS_DECISION_GAP = AxisSpec(
    name="c = karar aninin pencere ACILISINA uzakligi",
    unit="s",
    source=("KAPININ KENDI KNOB'U (ResearchConfig.decision_lead_s) - arsiv "
            "bu ekseni varye ETTIREMEZ"),
    assumption=(
        "pencere ONCESI varyans sigma^2 (c + W/3); tezin TASIYICI "
        "OZELLIGI budur, yani kenarin gelmesi beklenen eksen. Tek "
        "degerliyse tezin kalbi hic sinanmamistir"),
)
AXIS_HORIZON = AxisSpec(
    name="ufuk = range_end - range_start",
    unit="s",
    source=("KAPININ FILTRESI (ResearchConfig.horizon_s) - disindaki her "
            "market `wrong_horizon` ile DUSER"),
    assumption=(
        "dort sart TEK bir ufkun uzerinde duruyor; sayilmayan ufuk icin "
        "ayri bir TESHIS satiri var ve o satir KAPI SARTINA GIRMEZ"),
)

# KAPSAMDAKI EKSENLERIN TAM KUMESI. Yeni bir varsayim ekseni eklendiginde
# buraya yazilmazsa rapor onun hakkinda hicbir sey soylemez - yani tam
# olarak bu blogun onlemek icin var oldugu sessizlik geri gelir.
THESIS_AXES = (AXIS_TWAP_WINDOW, AXIS_DECISION_GAP, AXIS_HORIZON)

# KAPSAM DISI EKSENLER - ADIYLA VE GEREKCESIYLE.
#
# Liste CURUMESIN diye bir test her adin `THESIS_AXES` icinde OLMADIGINI
# zorluyor: kapsama alinmis bir eksen hala "kapsam disi" diye yazilirsa
# okuyan olculen bir seyi olculmemis sanar.
AXES_OUT_OF_SCOPE = (
    ("strike konvansiyonu",
     "KENDI satiri var: 'konvansiyonlarin GERCEKTEN ayristigi market' "
     "sayisi ve konvansiyon basina Brier tablosu. Buraya da yazilsaydi "
     "ayni soru raporda iki yerden cevaplanirdi."),
    ("vol yari omru (candidate.vol_halflife_s)",
     "kosum basina TEK aday secilir, yani gozlemler arasinda zaten "
     "sabittir. Izgaranin varye edip etmedigi 'secim penceresinde "
     "adaylar' satirlarinda aday aday duruyor."),
    ("varlik / sembol",
     "fiyatlama formulu varliga gore DEGISMEZ; varligin etkisi sigma'ya "
     "girer ve sigma zaten market basina olculur. Varlik kirilimi bir "
     "ARASTIRMA sorusudur, kapinin bir varsayimi degil."),
)


@dataclass(frozen=True)
class AxisCoverage:
    """Bir eksenin ORNEKTE gercekten varye edip etmedigi.

    HER HALIN KENDI CEVABI VAR ve hicbiri otekinin yerine okunamaz:
      - `distinct == 0`: eksen HIC OKUNAMADI (veri eksigi)
      - `distinct == 1`: eksen okundu ve TEK DEGERLI (sinama eksigi)
      - `distinct >= 2`: eksen varye etti
    Sayi yazilmaz, kume adlandirilir: `THESIS_AXES`.
    """
    spec: AxisSpec
    n: int                       # ekseni okunabilen gozlem
    unmeasured: int              # okunamayan gozlem
    distinct: int
    values: tuple[float, ...]    # en fazla `AXIS_VALUE_SAMPLE` ayri deger
    lo: float | None
    hi: float | None

    @property
    def varied(self) -> bool:
        return self.distinct > 1


def _axis_value(
    spec: AxisSpec, obs: Observation, window_s: float | None
) -> float | None:
    """Tek bir gozlemin eksen degeri; okunamazsa None."""
    if spec is AXIS_HORIZON:
        return (obs.range_end - obs.range_start).total_seconds()
    if window_s is None:
        # W bilinmeden ne W ne de c okunabilir. 0 varsaymak, olculmemis
        # bir degeri olculmus gibi gosterirdi.
        return None
    if spec is AXIS_TWAP_WINDOW:
        return window_s
    if spec is AXIS_DECISION_GAP:
        return (obs.range_end - obs.decided_at).total_seconds() - window_s
    raise ValueError(f"eksen icin deger cikarilamiyor: {spec.name!r}")


def axis_coverage(
    observations: Sequence[Observation],
    twap_windows: Mapping[str, float],
) -> tuple[AxisCoverage, ...]:
    """`THESIS_AXES`in her biri icin: bu eksen ornekte varye etti mi.

    `twap_windows` market_id -> TWAP penceresi (saniye). Gozlemin
    kendisi bu alani tasimiyor; kapi onu ayni okumadaki `markets`
    satirlarindan verir. Eksik bir market "olculemedi" sayilir, sifir
    DEGIL.
    """
    out: list[AxisCoverage] = []
    for spec in THESIS_AXES:
        values: list[float] = []
        unmeasured = 0
        for obs in observations:
            value = _axis_value(spec, obs, twap_windows.get(obs.market_id))
            if value is None:
                unmeasured += 1
            else:
                values.append(value)
        distinct = sorted(set(values))
        out.append(AxisCoverage(
            spec=spec,
            n=len(values),
            unmeasured=unmeasured,
            distinct=len(distinct),
            values=tuple(distinct[:AXIS_VALUE_SAMPLE]),
            lo=distinct[0] if distinct else None,
            hi=distinct[-1] if distinct else None,
        ))
    return tuple(out)


def overconfident_count(
    observations: Sequence[Observation],
    threshold: float = MODEL_CONFIDENCE_RATIO_ALARM,
) -> int:
    """Modelin piyasadan `threshold` kattan fazla emin oldugu gozlem sayisi."""
    return sum(1 for o in observations
               if confidence_ratio(o) > threshold)


# `guven - dogruluk` boslugunun GURULTULU sayilmasi icin gereken buyukluk.
#
# BU BIR KAPI SARTI DEGIL. Bosluk, kapinin hicbir kosuluna girmez;
# yalnizca satirin basina "DIKKAT" koyar.
#
# NEDEN 0.05: Brier ayrisiminda guvenilirlik terimi yaklasik olarak
# boslugun KARESIDIR. 0.10'luk bir bosluk Brier'e ~0.01 ekler - modelin
# olculen tum ustunlugu (1. sartin farki 0.01 mertebesinde, bkz.
# `BUCKET_BRIER_GAP`) kadar. 0.05 onun yarisi, katkisi ise ceyregi
# (~0.0025): henuz kapinin kararini cevirmeyen ama gorulmesi gereken
# buyukluk.
#
# ISARET IKI YONLU OKUNUR: pozitif bosluk model fazla EMIN (sigma fazla
# kucuk), negatif bosluk fazla CEKINGEN (sigma fazla buyuk) demektir. Bu
# yuzden esik MUTLAK degere uygulanir; tek yonlu bir alarm ters yondeki
# arizayi raporda gorunmez kilardi.
CONFIDENCE_GAP_ALARM = 0.05


@dataclass(frozen=True)
class ConfidenceGap:
    """`ortalama(max(p, 1-p)) - dogruluk` ve onu ureten iki sayi.

    HICBIR VOL REFERANSI GEREKTIRMEZ. Rapordaki oteki iki sigma olcusu
    (GERIYE donuk bant, ILERIYE donuk etkin sigma) bir dis referansa
    dayaniyor; bu olcu YALNIZCA modelin kendi tahminlerine ve gerceklesen
    sonuclara bakar, yani referansin kendi arizasi bu sayiyi bozamaz.

        > 0  model fazla EMIN     (sigma fazla KUCUK)
        < 0  model fazla CEKINGEN (sigma fazla BUYUK)

    `Brier(c) = a(1-c)^2 + (1-a)c^2` ozdesliginin dogrudan olcusudur:
    minimum `c = a`dadir, yani kalibre bir modelde bosluk 0'dir. Olculen
    sentetik kosumda gercek sigma'da ortalama guven 0.9224 ve dogruluk
    0.9224 cikti - fark -0.0000 (docs/ARASTIRMA_SECIM_YANLILIGI.md, D1).

    UC SAYI DA TASINIR, tek bir "bosluk" degil: ayni bosluk (0.05) hem
    "guven 0.95 / dogruluk 0.90" hem "guven 0.55 / dogruluk 0.50"
    olabilir ve ikisi bambaska modellerdir.

    `se` BOSLUGUN KENDI SACILIMIDIR VE TASINMASI ZORUNLUDUR. OLCULEN
    KUSUR: bir kosumda TEK BIR DILIMIN boslugu (+0.0000) "model kusursuz
    kalibre" diye okundu; ayni kosumun TUM ornegindeki bosluk +0.0206
    (t=+1.92), kesif dilimindekiyse +0.0296 (t=+2.17) idi. Uc sayinin
    ucu de dogruydu; yanlis olan, BIRININ otekilerin yerine
    okunabilmesiydi. `n` tek basina bunu engellemiyor - bir bosluk ancak
    KENDI gurultusune gore buyukse bir sey soyler.

    Bosluk gozlem basina bir farkin ORTALAMASIDIR:

        d_i = max(p_i, 1-p_i) - 1{tahmin dogru}
        bosluk = ortalama(d_i),  se = sd(d_i) / sqrt(n)

    `se` IKI AYRI SEBEPLE SAYI OLMAYABILIR ve ikisi AYNI DEGILDIR:
      - `n < 2`: ornek sacilimi TANIMSIZ            -> `se is None`
      - her `d_i` ayni: sacilim OLCULDU ve TAM SIFIR -> `se == 0.0`
    Ikisi de `t` uretmez; `_confidence_gap_line` hangisi oldugunu YAZAR.
    """
    n: int
    confidence: float
    accuracy: float
    # `None` = olculemedi (n<2). `0.0` = olculdu ve tam sifir. Varsayilan
    # YOK: bu alani vermeyen bir cagiran, sacilimi olcmedigini SOYLEMEK
    # zorunda - sessizce "olculemedi"ye dusmemeli.
    se: float | None

    @property
    def gap(self) -> float:
        return self.confidence - self.accuracy

    @property
    def t(self) -> float | None:
        """`bosluk / se`. Sacilim yoksa ya da TAM SIFIRSA `None`.

        Sifir sacilimda oran sonsuzdur; sonlu bir sayi dondurmek ya da
        buyuk bir sayi uydurmak, olculmemis bir anlamlilik iddiasi
        olurdu.
        """
        if self.se is None or self.se <= 0.0:
            return None
        return self.gap / self.se


def confidence_gap(
    observations: Sequence[Observation]
) -> ConfidenceGap | None:
    """Gozlemlerden `guven - dogruluk`. Gozlem yoksa None.

    None, 0.0 DEGIL: sifir bosluk "olculdu ve model kalibre" demektir,
    gozlemsizlik ise hicbir sey bilinmedigi.

    `p == 0.5` tam ortada kalir: tahmin "Down" sayilir ve guven 0.5'tir -
    yani sansla beklenen dogruluk ile guven birbirine esittir ve bosluga
    sistematik bir katki YAPMAZ.
    """
    if not observations:
        return None
    n = len(observations)
    # GOZLEM BASINA FARK. Bosluk bunun ORTALAMASI, `se` de bunun
    # sacilimidir - yani ikisi AYNI diziden cikar ve ayrisamaz.
    diffs = [max(o.model_prob, 1.0 - o.model_prob)
             - (1.0 if (o.model_prob > 0.5) == (o.outcome == 1) else 0.0)
             for o in observations]
    confidence = sum(max(o.model_prob, 1.0 - o.model_prob)
                     for o in observations) / n
    accuracy = sum(1 for o in observations
                   if (o.model_prob > 0.5) == (o.outcome == 1)) / n
    mean = sum(diffs) / n
    # n<2'de ORNEK sacilimi tanimsiz -> None. 0.0 donseydi "olculdu ve
    # sifir" ile ayni gorunur ve tek gozlemlik bir bosluk sonsuz bir `t`
    # uretirdi.
    se = (None if n < 2 else
          math.sqrt(sum((d - mean) ** 2 for d in diffs) / (n - 1) / n))
    return ConfidenceGap(n=n, confidence=confidence, accuracy=accuracy,
                         se=se)


class GateFailure(StrEnum):
    """`passed=False`in SEBEBI - HER BIRI ayri ayri sayilir.

    Sayi yazilmaz: bu docstring bir donem "dordu birden" diyordu ve o
    sirada asagida ON IKI kod duruyordu. Kume buyudugunde prosa
    bayatliyor ve yeni kod ekleyecek olan ilk buraya bakiyor.
    """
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
    # POZITIF, ANLAMLI GORUNUYOR ama CIKTIGI MARKET SAYISI COK AZ. Ayri
    # kod, cunku ayri gerceklik ve ayri is: "kar kendi gurultusunden
    # ayirt edilemiyor" ile "strateji topu topu birkac markette pozisyon
    # aldi" farkli seylerdir ve ikincisini duzeltmenin yolu daha uzun
    # kosmaktir, daha iyi bir modele gecmek degil. Tek koda cokerlerse
    # raporu okuyan hangisini duzeltmesi gerektigini bilemez.
    SHADOW_PNL_TOO_FEW_MARKETS = "shadow_pnl_too_few_markets"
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
    min_pnl_markets: int = MIN_PNL_MARKETS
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
        if self.min_pnl_markets < 1:
            # 0 olsaydi taban hic yoktur ve 3. sart yine tek bir sansli
            # dolumla gecilebilirdi - yani sifir, tabanin YOKLUGUNU bir
            # esik gibi gosterirdi.
            raise ValueError(
                f"min_pnl_markets en az 1 olmali: {self.min_pnl_markets}")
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
    # IKI AYRI SORU, IKI AYRI ALAN. Eski tek alan
    # (`convention_selected_out_of_sample`) SECIMI anlatiyordu ama
    # basildigi yerde 1. sartin SAYISI hakkinda bir sey iddia ediyor gibi
    # okunuyordu. Ornek-disi SECILMIS olmak, uzerinde durdugu sayiyi
    # ornek-disi YAPMAZ.
    convention_selection: str      # konvansiyon NASIL secildi
    brier_scope: str               # 1. sartin Brier'i HANGI kume uzerinde
    # Secim penceresinden SONRAKI gozlemlerde, gercekten ornek-disi
    # Brier. KAPI SARTINA GIRMEZ - yalnizca yaninda durur.
    out_of_sample_n: int
    out_of_sample_model_brier: float | None
    out_of_sample_market_brier: float | None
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
    # DOLUM VEREN ile NET POZISYON TASIYAN market AYRI SAYILIR: alis ve
    # satis birbirini tam goturen bir market dolum verir ama bos hipotez
    # dagilimina hicbir sey katmaz. Tek sayida toplansalardi taban,
    # olcume katkisi olmayan marketlerle saglanabilirdi.
    shadow_markets_with_exposure: int
    shadow_pnl_sigma: float | None
    shadow_pnl_t: float | None
    min_pnl_t_stat: float
    min_pnl_markets: int
    # `t`nin CEVAPLAMADIGI soru: gerceklesen kapanislar bu kadar iyisini
    # sansla verebilir miydi. `shadow_pnl_tail_method` hangi yoldan
    # hesaplandigini soyler (bkz. `null_tail_probability`).
    shadow_pnl_tail: float | None
    shadow_pnl_tail_method: str
    shadow_pnl_tail_alpha: float

    walk_forward: WalkForwardResult
    reliability: tuple[ReliabilityBin, ...]
    observations: tuple[Observation, ...]
    # Modul sabitlerinden FARKLI her esik: ad -> "deger (varsayilan: X)".
    # Bos degilse rapor basligina damga basilir.
    non_default_thresholds: Mapping[str, str]
    elapsed_s: float
    book_queries: int
    # `guven - dogruluk` IKI KAPSAMDA. `Brier model` / `ornek disi
    # Brier` ciftiyle AYNI gerekce: biri secim penceresini DE iceren tum
    # gozlemler, oteki gercekten ornek-disi TEST dilimi. Tek alan
    # olsaydi okuyan hangi kume uzerinde durdugunu bilemezdi.
    # Olculemezse None - 0.0 DEGIL.
    confidence_gap: "ConfidenceGap | None" = None
    out_of_sample_confidence_gap: "ConfidenceGap | None" = None
    # KAPININ VARSAYDIGI HER EKSEN: ornekte gercekten varye etti mi.
    # KAPI SARTINA GIRMEZ (bkz. `THESIS_AXES`). Bos demet "hic eksen
    # tanimlanmadi" demektir ve `describe` bunu da ADIYLA yazar.
    axis_coverage: tuple[AxisCoverage, ...] = ()
    # EMIR BASINA DOLUM SANSI (bkz. `shadow.engine.FillChance`).
    # `dolum orani` tek basina "kimse gelmedi" ile "herkes ustumuzden
    # gecti"yi ayni gosterir; bu alan sifirin HANGI sifir oldugunu
    # tasir. KAPI SARTINA GIRMEZ ve dolum modelini DEGISTIRMEZ.
    shadow_fill_chances: tuple[OrderFillChance, ...] = ()
    # UFUK TESHISI: kapinin SAYDIGI ufuk ve `DIAGNOSTIC_HORIZONS_S`teki
    # her ufuk, AYRI satirlar halinde. Yalnizca `counted_by_gate=True`
    # olan satir dort sarta girer; otekiler hicbir yerde TOPLANMAZ.
    horizon_diagnostics: tuple[HorizonDiagnostic, ...] = ()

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

    def _bucket_spread(self) -> float | None:
        """Kovalar arasindaki EN BUYUK piyasa Brier farki; olculemezse None."""
        if not self.observations:
            return None
        measured = [b.market_brier for b in
                    brier_by_bucket(self.observations).values()
                    if b.market_brier is not None]
        if len(measured) < 2:
            return None
        return max(measured) - min(measured)

    def _freshness_handicap_line(self) -> str | None:
        """1. sartin FARKI, kovalar arasi farktan KUCUKSE - EN USTE.

        `calibration._book_top` bilerek 30 saniyelik bir pencere tariyor
        ve o kurtarmanin olculmus medyan yasi 12,8 saniye; kurtardigi alt
        kume tam olarak defteri tek tarafli olan, yani ince ve belirsiz
        marketler. Yani handikap RASTGELE DEGIL, SECIME KORELE: modelin
        en kolay kazandigi yerde piyasaya en bayat teklif veriliyor.
        `model_prob` ise tick'leri `at` anina kadar goruyor.

        Gercek bir kosumda 1. sart 0.12326 ile 0.11312 arasinda, yani
        0.0101'lik bir farkla karara baglanmisti - `BUCKET_BRIER_GAP`
        esiginin tam ustunde.

        KAPININ GECME KOSULU DEGISMIYOR (kovalar ayrismasi bir "gecmedi"
        sebebi DEGIL); bu satir yalnizca raporu okuyanin farki hangi
        buyuklukle karsilastirmasi gerektigini soyler - ve en sakin
        okuma bile (ilk birkac satir) onu gormeli.
        """
        spread = self._bucket_spread()
        if (spread is None or spread < BUCKET_BRIER_GAP
                or self.model_brier is None or self.market_brier is None):
            return None
        edge = self.market_brier - self.model_brier
        if abs(edge) >= spread:
            return None
        return (
            f"[TAZELIK HANDIKABI: 1. sartin farki {edge:+.5f}, kovalar "
            f"arasi piyasa Brier farkindan ({spread:.5f}) KUCUK - modelin "
            f"ustunlugu, piyasa tarafinin bayatligindan geliyor OLABILIR. "
            f"Kapinin kosulu bundan etkilenmiyor; bu satir bir OLCU "
            f"karsilastirmasidir.]")

    def _confidence_line(self) -> str:
        """Modelin piyasadan KAC KAT daha emin oldugu - gorunurluk aleti.

        HER ZAMAN BASILIR. Satirin YOKLUGU ile "hicbiri esigi asmadi"
        ayni goruntuyu uretirdi ve okuyan sakin olani gorurdu; bu
        dosyadaki her sayacin kurali ayni.
        """
        label = "model piyasadan daha emin"
        if not self.observations:
            return (f"{label}: gozlem yok "
                    f"(esik {MODEL_CONFIDENCE_RATIO_ALARM:g}x)")
        ratios = [confidence_ratio(o) for o in self.observations]
        over = sum(1 for r in ratios if r > MODEL_CONFIDENCE_RATIO_ALARM)
        biggest = max(ratios)
        biggest_text = ("sonsuz" if math.isinf(biggest)
                        else f"{biggest:.1f}x")
        tail = (f"esik {MODEL_CONFIDENCE_RATIO_ALARM:g}x, "
                f"{len(ratios)} gozlem, en buyuk oran {biggest_text}")
        if over:
            return (f"DIKKAT - {label}: {over} gozlem esigi ASIYOR ({tail}). "
                    f"Bu bir kapi sarti DEGIL; modelin en kendinden emin "
                    f"oldugu yerlerin nerede oldugunu soyler.")
        return f"{label}: esigi asan yok - 0 gozlem ({tail})"

    def _sigma_reference_line(self) -> str:
        """sigma'nin DIS REFERANSI kac gozlemde olculebildi.

        HER ZAMAN BASILIR. `fair_value.MIN_REALIZED_REFERENCE_RETURNS`
        altinda referans URETILMEZ, guard HUKUM VERMEZ ve market
        DUSMEZ - yani "guard bakti ve temiz buldu" ile "guard hic
        bakamadi" ayni sessiz goruntuyu uretirdi. Satirin YOKLUGU ile
        "hicbiri guard'siz gecmedi" de ayni sey degildir; bu dosyadaki
        her sayacin kurali ayni.

        Ayni sayi `calibration.CandidateScore.sigma_realized_n`in
        dayanagi: secim yanliligi hukmu bu alt kumenin medyanina
        dayaniyor.
        """
        total = len(self.observations)
        measured = sum(1 for o in self.observations
                       if o.sigma_realized_ratio is not None)
        unjudged = total - measured
        tail = (f"referans en az "
                f"{fair_value.MIN_REALIZED_REFERENCE_RETURNS} getiri ister; "
                f"guard olcemedigi yerde HUKUM VERMEZ ve market DUSMEZ")
        head = (f"sigma dis referansi (GERIYE donuk, agirliksiz): "
                f"{measured}/{total} gozlemde OLCULEBILDI, {unjudged} gozlem "
                f"GUARD'SIZ gecti ({tail}). BU SATIR 'sigma fazla kucuk mu' "
                f"SORUSUNU CEVAPLAMAZ - olctugu sey agirliklandirma secimi, "
                f"yani tahmincinin vol kumelenmesinin ne kadarini "
                f"yakaladigidir; o soru icin asagidaki ILERIYE donuk satira "
                f"bakin")
        if total and unjudged > measured:
            return ("DIKKAT - " + head
                    + ". Gozlemlerin COGUNLUGUNU bu guard hic sinamadi.")
        return head

    def _confidence_gap_line(self) -> str:
        """`guven - dogruluk` - HICBIR VOL REFERANSI GEREKTIRMEYEN SINAV.

        HER ZAMAN BASILIR. Raporun sigma hakkindaki oteki iki satiri
        (GERIYE donuk bant, ILERIYE donuk etkin sigma) birer DIS
        REFERANSA dayaniyor; bu satir yalnizca modelin kendi
        tahminlerine ve gerceklesen sonuclara bakar - yani referansin
        kendi arizasi bu sayiyi bozamaz.

        IKI KAPSAM AYRI AYRI: tum gozlemler (secim penceresi DAHIL, yani
        ORNEK ICI) ve gercekten ornek-disi TEST dilimi. `Brier model` /
        `ornek disi Brier` ciftiyle ayni gerekce - tek sayi, hangi kume
        uzerinde durdugunu gizlerdi.

        KAPI SARTI DEGIL ve olmamali: bu bir kalibrasyon olcusudur,
        kapinin dort sartindan biri degil. Yalnizca `CONFIDENCE_GAP_ALARM`
        asildiginda satirin basina "DIKKAT" gelir.
        """

        def part(gap: "ConfidenceGap | None", scope: str) -> str:
            if gap is None:
                return f"{scope}: olculemedi (gozlem yok)"
            # SACILIM VE `t` BOSLUGUN YANINDA. Bosluk tek basina
            # alintilanabilir bir sayidir ve tam bu yuzden bir kez TEK
            # DILIMIN boslugu tum ornegin sayisi gibi okundu; `n` bunu
            # engellemedi. `t` yoksa NEDEN olmadigi yazilir - "n<2" ile
            # "sacilim TAM SIFIR" ayni cumleye cokemez.
            if gap.se is None:
                spread = "s.h.=olculemedi (n<2), t=olculemedi (n<2)"
            elif gap.t is None:
                spread = (f"s.h.={gap.se:.4f}, t=olculemedi "
                          f"(sacilim TAM SIFIR: her gozlemde ayni fark)")
            else:
                spread = f"s.h.={gap.se:.4f}, t={gap.t:+.2f}"
            return (f"{scope}: {gap.gap:+.4f} "
                    f"({spread}; guven {gap.confidence:.4f} - dogruluk "
                    f"{gap.accuracy:.4f}, n={gap.n})")

        head = ("guven - dogruluk (asiri-eminlik, vol referansi "
                "GEREKTIRMEZ): ")
        body = (part(self.confidence_gap, "tum gozlemler [ORNEK ICI]")
                + "  |  "
                + part(self.out_of_sample_confidence_gap, "TEST dilimi"))
        tail = (f"POZITIF = model fazla EMIN (sigma fazla kucuk), NEGATIF = "
                f"fazla CEKINGEN. Esik {CONFIDENCE_GAP_ALARM:.2f} (mutlak). "
                f"KAPI SARTI DEGIL - kapinin hicbir kosuluna girmez.")
        loud = any(g is not None and abs(g.gap) > CONFIDENCE_GAP_ALARM
                   for g in (self.out_of_sample_confidence_gap,
                             self.confidence_gap))
        if loud:
            return f"DIKKAT - {head}{body}. {tail}"
        return f"{head}{body}. {tail}"

    def _realized_band_line(self) -> str:
        """GERIYE donuk oranin BANDI - IKI TARAF AYRI AYRI. DUSURMEZ.

        Bu bant bir donem marketi DUSURUYORDU (`sigma_far_from_realized`)
        ve yanlis eksendeydi: kumelenme varken geriye donuk referans,
        fiyatlamanin ihtiyaci olani 1.13-1.78 kat sisirir, yani guard tam
        da SICRAMA SONRASI SAKINLESMIS marketleri dusurmeye egilimliydi
        (bkz. `fair_value.MIN_SIGMA_PER_SQRT_S`).

        DUSURME GITTI, SAYIM GITMEDI - ve artik iki taraf AYRI. Canli
        kosumda 5 market o tek sayacla dusmustu ve hangi taraftan
        dustukleri SONRADAN OGRENILEMEDI; tek sayac "donmus akis" ile
        "mikroyapi gurultusuyle sisirilmis sigma"yi topluyordu.
        """
        total = len(self.observations)
        measured = [o.sigma_realized_ratio for o in self.observations
                    if o.sigma_realized_ratio is not None]
        below = sum(1 for r in measured
                    if r < fair_value.SIGMA_REALIZED_BAND_LOW)
        above = sum(1 for r in measured
                    if r > fair_value.SIGMA_REALIZED_BAND_HIGH)
        return (
            f"sigma GERIYE donuk bant [{fair_value.SIGMA_REALIZED_BAND_LOW:g}, "
            f"{fair_value.SIGMA_REALIZED_BAND_HIGH:g}]: ALTINDA {below}, "
            f"USTUNDE {above} gozlem (oran {len(measured)}/{total} gozlemde "
            f"olculebildi). BU BANT ARTIK MARKET DUSURMEZ - yanlis eksende "
            f"olcuyordu; sigma'nin tek dusurme siniri MUTLAK tabandir "
            f"(yillik %{fair_value.MIN_SIGMA_ANNUAL * 100:.1f}, sebep "
            f"sigma_below_floor). Iki taraf AYRI sayilir: alt taraf donmus "
            f"akisin, ust taraf mikroyapi gurultusunun imzasidir.")

    def _saturated_price_line(self) -> str:
        """Varyans POZITIFKEN modelin TAM 0.0/1.0 dedigi gozlem sayisi.

        BU BIR OLASILIK DEGIL, KAYAN NOKTA DOYGUNLUGUDUR: `norm.cdf`
        z ~ 8.29'da tam 1.0, z ~ -37.68'de tam 0.0 doner. Gauss modeli
        pozitif varyansta hicbir sonuca tam 0 ya da 1 atamaz; bu sayilar
        modelin kendi dagiliminin DISINDADIR ve Brier'de tek bir yanlis
        sonuc 1.0 ceza demektir.

        CANLI OLCUM: 212 olculebilen gozlemin 11'inde (%5.2) oluyordu ve
        HICBIR YERDE sayilmiyordu. `_confidence_line` bunu KISMEN
        goruyor (model kesin, piyasa degilse oran sonsuz) ama iki taraf
        da kesinse oran 1.0 cikar ve gozlem sessizce gecer.

        KAPI SARTI DEGIL VE OLMAMALI: "sonucu 90 saniye kala gercekten
        belirlenmis market" ile "donmus akis" AYNI z'yi uretir ve bu
        olcunun ikisini ayiran bir tarafi yok. Sigma tabani (mutlak,
        `sigma_below_floor`) ikincisini yakalar; bu satir yalnizca
        birincisinin ne siklikta olduguna ISIK TUTAR.
        """
        total = len(self.observations)
        hit = sum(1 for o in self.observations
                  if o.model_prob <= 0.0 or o.model_prob >= 1.0)
        tail = ("varyans POZITIFKEN tam 0.0/1.0 bir olasilik degil kayan "
                "nokta doygunlugudur (norm.cdf z~8.29'da 1.0, z~-37.68'de "
                "0.0 doner). Bu bir KAPI SARTI DEGIL: belirlenmis sonuc ile "
                "donmus akis ayni z'yi uretir ve bu olcu ikisini AYIRMAZ - "
                "ikincisi icin sigma tabanina (sigma_below_floor) bakin")
        head = f"doygun fiyat: {hit}/{total} gozlemde model TAM 0.0/1.0 dedi"
        if hit:
            return f"DIKKAT - {head} ({tail})."
        return f"{head} ({tail})"

    def _forward_sigma_line(self) -> str:
        """sigma / ILERIYE donuk ETKIN sigma - "sigma fazla kucuk mu"nun EKSENI.

        HER ZAMAN BASILIR. Satirin YOKLUGU ile "olculdu ve temiz cikti"
        ayni goruntuyu uretirdi; bu dosyadaki her sayacin kurali ayni.

        USTTEKI GERIYE DONUK SATIRLA AYNI SORUYU CEVAPLAMAZ ve iki
        satirin tek sayiya cokmesi bu olcum hattinin imza kusurudur:

            GERIYE (agirliksiz, 600 s, karar aninin GECMISI)
                "tahminci kumelenmenin ne kadarini yakaladi"
            ILERIYE (TWAP agirlikli, karar ani -> kapanis)
                "sigma, fiyatlamanin ihtiyaci olana gore fazla kucuk mu"

        Olculen sentetik kosumda ayni tahminci geriye gore 0.917,
        ileriye gore 1.038 uretti (docs/ARASTIRMA_SECIM_YANLILIGI.md,
        D4) - yani iki eksen isareti bile ters cevirebiliyor.

        MEDYAN, MARKET BASINA HUKUM DEGIL. Tek market icin bu tahmin 90
        saniyelik bir kuadratik varyasyondur ve cok gurultuludur.
        """
        total = len(self.observations)
        ratios = sorted(o.sigma_forward_ratio for o in self.observations
                        if o.sigma_forward_ratio is not None)
        head = ("sigma ILERIYE donuk referans (sigma / etkin sigma, "
                "TWAP agirlikli): ")
        tail = ("Bu, 'sigma fazla kucuk mu' sorusunun DOGRU EKSENIDIR; "
                "1'in ALTI model fazla EMIN (sigma fazla kucuk), USTU "
                "fazla CEKINGEN demektir. GERIYE donuk referans bu soruyu "
                "CEVAPLAMAZ. Tek market icin cok gurultulu (90 s'lik "
                "kuadratik varyasyon): yalnizca MEDYAN raporlanir, market "
                "basina hukum verilmez.")
        if not ratios:
            return (head + f"olculemedi - {len(ratios)}/{total} gozlemde "
                    f"olculebildi (karar ani ile kapanis arasi en az "
                    f"{calibration.FORWARD_SIGMA_MIN_RETURNS} getiri ve en "
                    f"buyuk bosluk araligin "
                    f"{calibration.FORWARD_SIGMA_MAX_GAP_RATIO:.0%}'ini "
                    f"asmamali). " + tail)
        mid = len(ratios) // 2
        median = (ratios[mid] if len(ratios) % 2
                  else (ratios[mid - 1] + ratios[mid]) / 2.0)
        return (head + f"medyan {median:.3f} "
                f"(oran n={len(ratios)}/{total}, en dusuk {ratios[0]:.3f}, "
                f"en yuksek {ratios[-1]:.3f}). " + tail)

    def _horizon_lines(self) -> list[str]:
        """Kapinin SAYDIGI ve SAYMADIGI ufuklar YAN YANA, etiketleriyle.

        HER ZAMAN BASILIR. Saymadigi ufuk hakkinda hicbir sey
        soylemeyen bir rapor, o ufkun OLCULEMEDIGI izlenimini verir -
        oysa olculebiliyordu ve olculdugunde raporun EN GUCLU sayisi
        oradan cikti.

        IKI SATIR HICBIR YERDE TOPLANMAZ (bkz. `DIAGNOSTIC_HORIZONS_S`):
        farkli ufuklarda hem modelin hem piyasanin belirsizligi
        farklidir ve birlesik bir Brier iki soruya birden cevap verirdi.
        """
        lines = ["ufuk teshisi - kapinin SAYDIGI ve SAYMADIGI ufuklar "
                 "YAN YANA:"]
        if not self.horizon_diagnostics:
            lines.append("    ufuk olculmedi")
        for row in self.horizon_diagnostics:
            tag = ("[KAPI SARTI]" if row.counted_by_gate
                   else "[TESHIS - KAPI SARTINA GIRMEZ]")
            if row.n == 0:
                lines.append(
                    f"    {row.horizon_s} s {tag}: bu ufukta olculebilir "
                    f"market yok (tamamlanmis {row.markets_seen})")
                continue
            coverage = ("olculemedi" if row.coverage is None
                        else f"{row.coverage:.1%}")
            model = ("yok" if row.model_brier is None
                     else f"{row.model_brier:.5f}")
            market = ("yok" if row.market_brier is None
                      else f"{row.market_brier:.5f}")
            if row.paired is None:
                paired = "eslesmis fark olculemedi"
            elif row.paired.se is None:
                paired = (f"eslesmis fark={row.paired.edge:+.5f} "
                          f"s.h.=olculemedi (n<2) t=olculemedi (n<2)")
            elif row.paired.t is None:
                paired = (f"eslesmis fark={row.paired.edge:+.5f} "
                          f"s.h.={row.paired.se:.5f} t=olculemedi "
                          f"(sacilim TAM SIFIR)")
            else:
                paired = (f"eslesmis fark={row.paired.edge:+.5f} "
                          f"s.h.={row.paired.se:.5f} "
                          f"t={row.paired.t:+.2f}")
            # DUSENLER YALNIZCA TESHIS SATIRLARINDA. Sayilan ufkun
            # dusenleri raporun kendi "dusen marketler" blogunda duruyor;
            # burada ikinci kez basilsaydi ayni sayi iki yerden okunur ve
            # ayrisabilirdi. Satir bunun yerine NEREYE bakilacagini
            # soyler.
            drops = ("  (dusenleri yukaridaki 'dusen marketler' blogunda)"
                     if row.counted_by_gate else
                     "  dusenler: " + (", ".join(
                         f"{k}={v}" for k, v in sorted(
                             row.excluded.items(),
                             key=lambda kv: (-kv[1], kv[0]))) or "yok"))
            lines.append(
                f"    {row.horizon_s} s {tag}: tamamlanmis "
                f"{row.markets_seen}, n={row.n}, kapsama {coverage}, "
                f"model={model} piyasa={market}, {paired}{drops}")
        lines.append(
            "    POZITIF eslesmis fark = model piyasaya KAYBEDIYOR. "
            "Satirlar AYRI SORULARDIR ve TEK bir Brier'de TOPLANMAZ: "
            "farkli ufukta hem modelin hem piyasanin belirsizligi "
            "farklidir.")
        lines.append(
            "    SART NEDEN TEK UFKU SAYIYOR: spec Bolum 8'in 2. sarti 15 "
            "dakikalik marketi ADLANDIRIYOR ve REQUIRED_MARKETS o ufkun "
            "buyuklugune gore secildi. TESHIS satirlarinda aday "
            "(konvansiyon + vol yari omru) SAYILAN ufkun walk-forward'undan "
            "gelir; ayri bir secim YAPILMAZ - yapilsaydi satir bir teshis "
            "degil ikinci bir model secimi olurdu.")
        return lines

    def _fill_chance_lines(self) -> list[str]:
        """`dolum orani`nin SIFIRI HANGI SIFIR - kova kova.

        HER ZAMAN BASILIR VE HER KOVA BASILIR, BOS OLANLAR DA. Olculen
        kosumda motorun dolum icin aradigi TEK durum
        (`tam_seviyemizde_baski`) 455 emrin SIFIRINDA olustu ve o sifir,
        kuralin fiilen BAGLAYICI oldugunun kanitiydi; kova atlansaydi
        kanit gorunmezdi.

        DOLUM MODELI DEGISMIYOR (bkz. `shadow.engine.FillChance`):
        motorun karamsarligi bilincli. Bu satirlar yalnizca
        karamsarligin HANGI durumdan geldigini soyler ve kapinin hicbir
        kosuluna girmez.
        """
        counts = fill_chance_counts(self.shadow_fill_chances)
        total = sum(counts.values())
        lines = [f"    dolum sansi - SIFIRIN HANGI SIFIR OLDUGU "
                 f"(emir={total}; KAPI SARTI DEGIL, dolum modelini "
                 f"DEGISTIRMEZ):"]
        # KOVA TABLOSU YALNIZCA SAYAR. Buyuklukler asagida, kovadan
        # BAGIMSIZ olculer olarak duruyor: kova onceligi (`AT_LEVEL`
        # once) bir emri baska kovaya koyabilir ve buyuklugu kovaya
        # baglamak, olculmus bir hacmi sessizce dusururdu.
        for name in FILL_CHANCES:
            lines.append(f"        {str(name):<24} n={counts.get(str(name), 0)}")
        if total == 0:
            lines.append("        emir siniflanmadi: simule edilen "
                         "markette hic emir yok (bu bir KARAR, veri "
                         "eksigi DEGIL - bkz. emirsiz market)")
            return lines
        swept = [c for c in self.shadow_fill_chances
                 if c.crossed_shares > 0.0]
        shares = sum(c.crossed_shares for c in swept)
        # ASILMA TUM EMIRLER UZERINDEN: kova onceligi `AT_LEVEL`i once
        # aldigi icin, tam seviyede de baski goren bir emir
        # `seviyemiz_asildi` kovasina DUSMEZ ama seviyesi yine de
        # asilmistir. Bu satirin sorusu "kac emirde gercekte dolardik" ve
        # cevabi kovadan bagimsiz; `n`i ustteki kova sayisindan BUYUK
        # cikabilir ve etiket bunun neden oldugunu soyler.
        lines.append(
            f"        seviyemizin ICINDEN gecen baski [TUM emirler, kova "
            f"onceliginden BAGIMSIZ]: {len(swept)}/{total} emir, toplam "
            f"{shares:g} hisse"
            + ("  - bu emirlerde GERCEKTE DOLARDIK; motor TAM seviyede "
               "basilmayan baskiyi BILEREK saymaz (kotumser yon)"
               if swept else ""))
        # MESAFE `rekabetci_degildik` KOVASININ KENDI SORUSU: "gercekten
        # rekabetci degildik" tek basina bir buyukluk tasimiyor - bir
        # tick mi, altmis tick mi? Olcu TUM emirlerde ham tasiniyor (bkz.
        # `OrderFillChance`) ama bu satirin cevapladigi soru o KOVAYA
        # ait; tum emirler uzerinden alinan bir medyan baska bir soruya
        # cevap verirdi ve iki soru tek sayiya cokerdi.
        gaps = sorted(c.nearest_gap for c in self.shadow_fill_chances
                      if c.chance == FillChance.NOT_COMPETITIVE
                      and c.nearest_gap is not None)
        if not gaps:
            lines.append(
                "        en yakin YANLIS TARAF baskisi "
                "[rekabetci_degildik kovasi]: o kovada emir yok - mesafe "
                "OLCULEMEDI (sifir DEGIL)")
            return lines
        mid = len(gaps) // 2
        median = (gaps[mid] if len(gaps) % 2
                  else (gaps[mid - 1] + gaps[mid]) / 2.0)
        lines.append(
            f"        en yakin YANLIS TARAF baskisi "
            f"[rekabetci_degildik kovasi]: n={len(gaps)}, medyan "
            f"{median:.4f} $, en yakini {gaps[0]:.4f} $, en uzagi "
            f"{gaps[-1]:.4f} $")
        return lines

    def _axis_lines(self) -> list[str]:
        """Kapinin VARSAYDIGI eksenler ornekte varye etti mi.

        HER ZAMAN BASILIR - blogun YOKLUGU ile "her eksen varye etti"
        ayni goruntuyu uretirdi ve bu dosyadaki her sayacin kurali ayni.

        KAPI SARTI DEGIL: tek degerli bir eksen bir ARIZA degil,
        arsivin (ya da kosumun) sekli. Rapor yalnizca SINAMADIGI seyi
        adiyla soyler.
        """
        lines = ["kapinin VARSAYDIGI eksenler - veride GERCEKTEN varye "
                 "etti mi (KAPI SARTI DEGIL):"]
        if not self.axis_coverage:
            lines.append("    eksen kumesi BOS - hicbir eksen olculmedi "
                         "(bkz. proof_gate.THESIS_AXES)")
        for axis in self.axis_coverage:
            total = axis.n + axis.unmeasured
            if axis.distinct == 0:
                verdict = ("OLCULEMEDI (eksen hicbir gozlemde okunamadi) "
                           "- bu bir VERI eksigi, sinama eksigi DEGIL")
                shown = "deger yok"
            else:
                sample = ", ".join(f"{v:g}" for v in axis.values)
                more = axis.distinct - len(axis.values)
                shown = ("{" + sample + "}"
                         + (f" (+{more} deger daha)" if more > 0 else "")
                         + f", aralik [{axis.lo:g}, {axis.hi:g}]")
                verdict = ("BU EKSEN SINANMADI" if not axis.varied
                           else "varye etti")
            lines.append(
                f"    {axis.spec.name} [{axis.spec.unit}]: "
                f"n={axis.n}/{total}, AYRI DEGER={axis.distinct}, "
                f"{shown} -> {verdict}")
            lines.append(
                f"        kaynak: {axis.spec.source}; "
                f"varsayim: {axis.spec.assumption}")
        lines.append(
            "    KAPSAM DISI EKSENLER (bu satirlar onlari SAYMAZ): "
            + "; ".join(f"{name} ({reason})"
                        for name, reason in AXES_OUT_OF_SCOPE))
        return lines

    @property
    def untested_axes(self) -> tuple[AxisCoverage, ...]:
        """Okundugu halde TEK DEGERLI kalan eksenler.

        Okunamayanlar (distinct == 0) BURAYA GIRMEZ: "sinanmadi" ile
        "olculemedi" ayni kovaya dusseydi bir veri eksigi bir sinama
        eksigi gibi okunurdu.
        """
        return tuple(a for a in self.axis_coverage if a.distinct == 1)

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
        # KAPSAM CUMLESI DAMGADAN BAGIMSIZ VE HER ZAMAN BASILIR.
        #
        # OLCULEN KUSUR: bu satir yukaridaki `if` blogunun ICINDEYDI.
        # Kendi gerekcesi ("baslikta damga yoksa okuyan 'butun esikler
        # varsayilan' diye okur") tam da DAMGASIZ kosumu tarif ediyor -
        # ama o kosumda satir HIC BASILMIYORDU. Yani cumle yalnizca
        # baska bir esik ZATEN bozulmusken gorunuyordu: en cok
        # gerektigi yerde susan bir uyari.
        lines.append(f"[{STAMP_COVERAGE}]")
        handicap = self._freshness_handicap_line()
        if handicap is not None:
            # DAMGANIN HEMEN ALTINDA. Asagida, kova tablosunun icinde
            # dursaydi "GECTI" basligini okuyup birakmis biri onu hic
            # gormezdi - ve gormesi gereken tam olarak o kisi.
            lines.append(handicap)
        # EKSEN BLOGU EN USTE, ornek buyuklugunden de ONCE. Asagida,
        # olcum satirlarinin arasinda dursaydi "GECTI"yi okuyup birakmis
        # biri kapinin NEYI SINAMADIGINI hic gormezdi - ve gormesi
        # gereken tam olarak o kisi.
        lines += self._axis_lines()
        # UFUK TESHISI EKSEN BLOGUNUN HEMEN ALTINDA: ikisi de "kapi neyi
        # SINAMADI" sorusunu cevapliyor ve ufuk, eksen listesindeki
        # `AXIS_HORIZON`in olculmus karsiligi.
        lines += self._horizon_lines()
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
            f"konvansiyon     : {self.convention} (hl={self.vol_halflife_s:g}s)",
            # SECIM ile OLCUM AYRI SATIRLARDA. Tek satirda
            # "[ORNEK ICI]" damgasi yalnizca walk-forward hic
            # secemediginde basiliyordu; yani secim ornek-disi
            # yapildiginda rapor sessizce "bu sayi da ornek-disi" gibi
            # okunuyordu.
            f"    secim        : {self.convention_selection}",
            f"    Brier kapsami: {self.brier_scope}",
            "    ornek disi Brier: "
            + ("olculemedi (secim penceresi yok)"
               if self.out_of_sample_model_brier is None
               else f"model={self.out_of_sample_model_brier:.5f} piyasa="
                    + ("yok" if self.out_of_sample_market_brier is None
                       else f"{self.out_of_sample_market_brier:.5f}"))
            + f"  (n={self.out_of_sample_n})  [kapi sartina GIRMEZ]",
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
        lines.append(self._confidence_line())
        # IKI SIGMA REFERANSI, IKI AYRI SATIR, PES PESE VE ADLARIYLA.
        # Yan yana durmalari bilincli: okuyan hangisinin hangi soruyu
        # cevapladigini karsilastirarak gorsun.
        lines.append(self._sigma_reference_line())
        lines.append(self._realized_band_line())
        lines.append(self._forward_sigma_line())
        lines.append(self._saturated_price_line())
        # VOL REFERANSI GEREKTIRMEYEN SINAV EN SONDA VE AYRI: ustteki uc
        # satir birer dis referansa dayaniyor, bu satir dayanmiyor.
        lines.append(self._confidence_gap_line())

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
            *self._fill_chance_lines(),
            # KUYRUK AYRI SATIRDA VE ADIYLA. `t` "kar sifirdan uzak mi"
            # diye sorar ve bir NORMAL YAKLASIMDIR; bu satir "bu kadar
            # iyisi sansla cikar miydi" diye sorar ve az markette TAM
            # sayilir. Tek sayida toplansalardi t=3.17 gibi bir deger
            # kuyrugun 0.10 oldugunu gizlerdi.
            "    bos hipotez kuyrugu="
            + ("olculemedi" if self.shadow_pnl_tail is None
               else f"{self.shadow_pnl_tail:.6f}")
            + f"  [yontem={self.shadow_pnl_tail_method}, "
            f"esik {self.shadow_pnl_tail_alpha:.6f}]",
            f"    net pozisyonlu market={self.shadow_markets_with_exposure}"
            f" (dolumlu {self.shadow_markets_with_fills}), en az "
            f"{self.min_pnl_markets}",
        ]
        if self.shadow_skipped:
            lines.append("    shadow atlamalari: " + ", ".join(
                f"{k}={v}" for k, v in sorted(self.shadow_skipped.items())))

        wf = self.walk_forward
        # ISTENEN ve KOSAN dilim sayisi AYRI BASILIR. Tek sayi
        # basildiginda "4 dilim istendi, 3'u kostu" ile "3 dilim
        # yapilandirildi" ayni satiri uretiyordu - ve birincisi sessiz
        # bir veri eksigi, ikincisi bir yapilandirma karari.
        lines.append(
            f"walk-forward    : {len(wf.folds)} dilim KOSTU / "
            f"{wf.folds_requested} istendi, {wf.observations} gozlem"
            f" (karsilastirilabilirlik icin dusen: "
            f"{wf.dropped_for_comparability})"
        )
        if wf.folds_dropped:
            detail = ", ".join(f"{k}={v}" for k, v
                               in sorted(wf.folds_dropped.items()))
            lines.append(
                f"    DIKKAT - {wf.folds_dropped_total} dilim KURULAMADI: "
                f"{detail}. Kismen kosmus bir walk-forward, tam kosmus biri "
                f"gibi OKUNMAMALI.")
        elif not wf.folds:
            # "Dilim dongusune HIC girilmedi" ile "her dilim kuruldu"
            # ayni satiri uretmemeli: ikisi de sifir dusen dilim sayar.
            lines.append("    dilim dongusune HIC girilmedi "
                         "(on kontrol gecilemedi) - dusen dilim de yok")
        else:
            lines.append("    dusen dilim yok, istenen her dilim kuruldu")
        # ADAYLARIN BRIER'I VE URETTIKLERI SIGMA'NIN OLCEGI YAN YANA.
        # Brier, adaylarin URETTIGI SIGMA OLCEGI hakkinda hicbir sey
        # soylemez ve o olcek ayri bir sorudur (bkz.
        # `calibration.CandidateScore`). Bir donem buradaki gerekce
        # "secim kuralinin sigma'yi kucultmeye verdigi odul" idi; o
        # iddia olculdu ve curutuldu.
        if wf.selection_scores:
            # HER SAYI KENDI `n`I ILE. `n=` Brier'in egitim boyudur;
            # `sigma n=` oranin KENDI dayanagi - referansi olculebilen
            # gozlem sayisi. Ikisi tek sayiya cokturulmustu ve satir
            # `n=400 ... sigma orani=0.61` basiyordu: 20 marketin
            # medyani, 400 marketin ozelligi gibi okunuyordu (referansi
            # olculemeyen gozlem DUSMEZ, sessizce oranin disinda kalir -
            # bkz. `fair_value.MIN_REALIZED_REFERENCE_RETURNS`).
            lines.append("    secim penceresinde adaylar (egitim Brier | "
                         "sigma orani IKI EKSENDE: geri=kumelenme yakalama, "
                         "ileri='sigma fazla kucuk mu'; her oran KENDI `n`i "
                         "ile):")
            for score in wf.selection_scores:
                ratio = ("olculemedi" if score.sigma_realized_ratio is None
                         else f"{score.sigma_realized_ratio:.3f}")
                forward = ("olculemedi" if score.sigma_forward_ratio is None
                           else f"{score.sigma_forward_ratio:.3f}")
                share = score.reference_share
                share_text = ("" if share is None else f" ({share:.0%})")
                mark = " <- SECILEN" if score.candidate == wf.selected else ""
                lines.append(
                    f"        {score.candidate.label():<28} "
                    f"n={score.observations:<6} Brier="
                    f"{score.train_model_brier:.5f}  sigma orani "
                    f"geri={ratio} ileri={forward}"
                    f"  sigma n={score.sigma_realized_n}/"
                    f"{score.observations}{share_text}"
                    f"  ileri n={score.sigma_forward_n}/{score.observations}"
                    f"{mark}")
        # ADI BIR IDDIA TASIMAZ. Bir donem "secim yanliligi" yaziyordu ve
        # olculen veride o hukum DOGRU CEVABI isaretliyordu; bkz.
        # `calibration.sigma_scale_spread`.
        lines.append(f"    sigma olcek yayilimi: {wf.sigma_scale_spread}")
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
            # "Dort sartin dordu de saglandi" TEK BASINA yaniltir: tek
            # degerli bir eksen uzerinde saglanmis bir sart, o eksen
            # hakkinda HICBIR SEY soylemez. Cumle SINANMAMIS eksenleri
            # yanina ALMAK zorunda.
            untested = self.untested_axes
            if untested:
                lines.append(
                    "dort sartin dordu de saglandi - AMA "
                    f"{len(untested)}/{len(self.axis_coverage)} EKSEN "
                    "SINANMAMIS DURUMDA ("
                    + ", ".join(a.spec.name for a in untested)
                    + "): saglanan sartlar o eksenler hakkinda hicbir sey "
                    "SOYLEMIYOR (bkz. eksen satirlari).")
            else:
                lines.append("dort sartin dordu de saglandi.")
        lines.append(
            f"(sure {self.elapsed_s:.2f}s, defter sorgusu {self.book_queries})")
        return "\n".join(lines)


@dataclass(frozen=True)
class MarketExposure:
    """Tek bir marketin bos hipotez altindaki IKI atomu.

    `exposure` net yon farki (Up pozisyonu eksi Down pozisyonu),
    `market_prob` bos hipotezin kendisi (marketin ima ettigi olasilik,
    bizim modelimiz DEGIL) ve `outcome` gerceklesen kapanis.

    `outcome` BURADA DURUYOR cunku kuyruk hesabi onsuz kurulamaz: olculen
    PnL, gerceklesen kapanislarin PnL'idir ve "bu kadar iyisine ulasma
    olasiligi" ancak o noktadan sapmalar uzerinden sorulabilir.
    """
    exposure: float
    market_prob: float
    outcome: int


def market_exposures(
    fills: Sequence[ShadowFill], observations: Sequence[Observation]
) -> dict[str, MarketExposure]:
    """Dolumlari MARKET basina net pozisyona indirger.

    Ayni marketteki iki dolum ayni kapanisa baglidir, yani BAGIMSIZ
    DEGILDIR; onlari ayri gozlem saymak sacilimi kucuk, kari anlamli
    gosterirdi - tam ters yonde hata.
    """
    by_market: dict[str, dict[str, float]] = {}
    for fill in fills:
        net = by_market.setdefault(fill.market_id, {})
        signed = fill.shares if fill.side == "buy" else -fill.shares
        net[fill.token_id] = net.get(fill.token_id, 0.0) + signed
    index = {o.market_id: o for o in observations}

    out: dict[str, MarketExposure] = {}
    for market_id, net in by_market.items():
        obs = index.get(market_id)
        if obs is None:
            # GOZLEMI OLMAYAN BIR MARKETTE DOLUM: strateji fiyatlamadigi
            # bir markete kotasyon koymus demektir, yani KOD hatasi -
            # veri eksigi degil. Sessizce atlanirsa o marketin sacilimi
            # toplama girmez, sigma KUCUK cikar ve t BUYUR: tam ters
            # yonde, yani kapiyi kolaylastiran yonde bir hata.
            raise ValueError(
                f"dolumu olan market gozlemler arasinda yok: {market_id!r}")
        out[market_id] = MarketExposure(
            exposure=(net.get(obs.token_up, 0.0)
                      - net.get(obs.token_down, 0.0)),
            market_prob=obs.market_prob,
            outcome=obs.outcome,
        )
    return out


def pnl_null_sigma(
    fills: Sequence[ShadowFill], observations: Sequence[Observation]
) -> tuple[float, int]:
    """Sifir kenar varsayimi altinda toplam PnL'in standart sapmasi.

    Bkz. `MIN_PNL_T_STAT`. Sacilim MARKET basina toplanir (bkz.
    `market_exposures`).

    (sigma, dolumu olan market sayisi) doner. Hicbir markette net
    pozisyon yoksa (ornegin alis ve satis birbirini tam goturmusse)
    sigma 0.0'dir ve cagiran bunu "olculemedi" saymalidir - sifira
    bolmek yerine.
    """
    exposures = market_exposures(fills, observations)
    variance = 0.0
    for e in exposures.values():
        # Iki sonuclu markette odeme net_up*1{Up} + net_down*1{Down};
        # varyansi (net_up - net_down)^2 * p(1-p).
        variance += (e.exposure * e.exposure * e.market_prob
                     * (1.0 - e.market_prob))
    return math.sqrt(variance), len(exposures)


def normal_tail(t: float) -> float:
    """Tek yanli normal kuyruk olasiligi.

    `scipy.stats.norm.sf` ile 1.1e-16 hassasiyetinde ayni; yeni bir
    bagimlilik eklememek icin `erfc` ile yazildi.
    """
    return 0.5 * math.erfc(t / math.sqrt(2.0))


class _TailBudgetExceeded(Exception):
    """Dal-sinir aramasi butceyi asti; kuyruk TAM hesaplanamadi."""


def null_tail_probability(
    exposures: Mapping[str, MarketExposure],
    *,
    max_exact_markets: int = EXACT_TAIL_MAX_MARKETS,
    node_budget: int = EXACT_TAIL_NODE_BUDGET,
) -> tuple[float | None, str]:
    """Olculen PnL'e EN AZ bu kadar iyisine ulasma olasiligi, bos hipotez altinda.

    NEDEN `t` YETMIYOR: `t = pnl / sigma_0` bir NORMAL YAKLASIMDIR ve
    altindaki dagilim market basina IKI atomludur. Az sayida markette
    dagilim ayrik ve carpiktir; t=2 "kuyruk ~0.023" diye okunur ama
    gercek kuyruk bir uzun-atis dolumunda 0.20'ye kadar cikabilir.

    HESAP. Market m'nin kapanisi X_m ~ Bernoulli(p_m) ve marketler
    bagimsiz (ayri 15 dakikalik olaylar). Gerceklesen kapanis x_m iken
    baska bir dunyada PnL su kadar degisirdi:

        PnL(X) - PnL(x) = sum_m E_m * (X_m - x_m)

    Ucret ve rebate bu farka GIRMEZ (maker ucreti tam sifir, rebate
    kapanistan bagimsiz), yani fark yalnizca maruziyetten gelir ve
    yeniden muhasebe gerektirmez. Aranan kuyruk:

        P( sum_m E_m * (X_m - x_m) >= 0 )

    Bu her zaman pozitiftir (gerceklesen dunyanin kendisi toplami tam
    sifir yapar), yani "imkansiz" diye bir cevap uretmez.

    Toplam sonlu sayida atomdan olusur ve dal-sinir ile TAM taranir.
    `max_exact_markets`in ustunde ya da butce asildiginda normal
    yaklasima donulur; DONEN IKINCI DEGER hangisinin kullanildigini
    soyler. Iki yontem tek bir sayiya cokerse "saydim" ile "tahmin
    ettim" ayirt edilemez olurdu.

    Olculemezse (net pozisyon yok) `(None, TAIL_NORMAL)` doner - sigma da
    o durumda sifirdir ve cagiran zaten "olculemedi" der.
    """
    terms: list[tuple[float, float, float, float]] = []
    variance = 0.0
    for e in exposures.values():
        p = e.market_prob
        variance += e.exposure * e.exposure * p * (1.0 - p)
        # X=1 dunyasinda sapma E*(1-x), X=0 dunyasinda E*(0-x).
        v_up = e.exposure * (1 - e.outcome)
        v_down = e.exposure * (0 - e.outcome)
        if v_up == v_down:
            # Sifir maruziyet: her iki dunyada da ayni PnL. Dagilima
            # hicbir sey katmaz.
            continue
        if v_up >= v_down:
            terms.append((v_up, p, v_down, 1.0 - p))
        else:
            terms.append((v_down, 1.0 - p, v_up, p))

    if not terms or variance <= 0.0:
        return None, TAIL_UNMEASURED
    method = TAIL_NORMAL
    if len(terms) <= max_exact_markets:
        try:
            return _exact_tail(terms, node_budget), TAIL_EXACT
        except _TailBudgetExceeded:
            # DENENDI VE BASARILAMADI - "sinirin ustundeydi, bilerek
            # normal kullandik" ile ayni etiketi TASIMAZ.
            method = TAIL_NORMAL_BUDGET
    # NORMAL YAKLASIM, AYNI SORUNUN. D = sum E_m (X_m - x_m) toplaminin
    # ortalamasi -G, standart sapmasi sigma_0; aranan P(D >= 0).
    #
    #     G = sum_m E_m * (x_m - p_m)     ve     P(D >= 0) ~ Phi(G/sigma_0)
    #
    # Bu, raporun `t`siyle AYNI SAYI DEGILDIR ve olmamalidir: `t`
    # olculen PnL'i sacilimina bolerek "kar sifirdan uzak mi" diye
    # sorar, buradaki oran ise "gerceklesen kapanislar bu kadar iyisini
    # sansla verebilir miydi" diye. Ikisi rapora AYRI alanlarda girer.
    edge = sum(e.exposure * (e.outcome - e.market_prob)
               for e in exposures.values())
    return normal_tail(edge / math.sqrt(variance)), method


def _exact_tail(
    terms: Sequence[tuple[float, float, float, float]], node_budget: int
) -> float:
    """`P(sum_m term_m >= 0)`, dal-sinir ile TAM.

    `terms` her market icin (yuksek deger, olasiligi, dusuk deger,
    olasiligi). Buyukten kucuge siralanir ki budama erken vursun.
    """
    ordered = sorted(terms, key=lambda t: t[0] - t[2], reverse=True)
    n = len(ordered)
    suffix_hi = [0.0] * (n + 1)
    suffix_lo = [0.0] * (n + 1)
    for i in range(n - 1, -1, -1):
        suffix_hi[i] = suffix_hi[i + 1] + ordered[i][0]
        suffix_lo[i] = suffix_lo[i + 1] + ordered[i][2]
    scale = sum(abs(t[0]) + abs(t[2]) for t in ordered) or 1.0
    # Toplamlar ayni float'larin toplami; esitlik kenarinda kayan nokta
    # gurultusu "ulasilabilir" ile "ulasilamaz"i ayirmamali.
    tol = 1e-12 * scale
    nodes = 0

    def walk(i: int, acc: float) -> float:
        nonlocal nodes
        if acc + suffix_lo[i] >= -tol:
            return 1.0            # kalan her dunya sarti sagliyor
        if acc + suffix_hi[i] < -tol:
            return 0.0            # kalan hicbir dunya sarti saglayamaz
        nodes += 1
        if nodes > node_budget:
            raise _TailBudgetExceeded
        hi, p_hi, lo, p_lo = ordered[i]
        return p_hi * walk(i + 1, acc + hi) + p_lo * walk(i + 1, acc + lo)

    return walk(0, 0.0)


def _live_module_thresholds() -> dict[str, object]:
    """Damganin KAPSADIGI modul sabitleri: tam ad -> CANLI deger.

    Nitelik okumasi CAGRI ANINDA yapilir; bir sabiti disaridan
    degistiren (ya da diskte duzenleyen) her sey buradan gorunur.
    """
    return {
        "proof_gate.REQUIRED_MARKETS": REQUIRED_MARKETS,
        "proof_gate.DEFAULT_MIN_COVERAGE": DEFAULT_MIN_COVERAGE,
        "proof_gate.DEFAULT_QUOTE_MARGIN": DEFAULT_QUOTE_MARGIN,
        "proof_gate.DEFAULT_QUOTE_SIZE": DEFAULT_QUOTE_SIZE,
        "proof_gate.MIN_PNL_T_STAT": MIN_PNL_T_STAT,
        "proof_gate.MIN_PNL_MARKETS": MIN_PNL_MARKETS,
        "proof_gate.EXACT_TAIL_MAX_MARKETS": EXACT_TAIL_MAX_MARKETS,
        "proof_gate.FRESH_BOOK_AGE_S": FRESH_BOOK_AGE_S,
        "proof_gate.BUCKET_BRIER_GAP": BUCKET_BRIER_GAP,
        "proof_gate.MODEL_CONFIDENCE_RATIO_ALARM":
            MODEL_CONFIDENCE_RATIO_ALARM,
        "proof_gate.CONFIDENCE_GAP_ALARM": CONFIDENCE_GAP_ALARM,
    "proof_gate.AXIS_VALUE_SAMPLE": AXIS_VALUE_SAMPLE,
    "proof_gate.DIAGNOSTIC_HORIZONS_S": DIAGNOSTIC_HORIZONS_S,
        "calibration.CLOB_PRICE_TICK": calibration.CLOB_PRICE_TICK,
        "calibration.DEFAULT_HORIZON_S": calibration.DEFAULT_HORIZON_S,
        "calibration.DEFAULT_DECISION_LEAD_S":
            calibration.DEFAULT_DECISION_LEAD_S,
        "calibration.DEFAULT_VOL_HALFLIFE_S":
            calibration.DEFAULT_VOL_HALFLIFE_S,
        "calibration.DEFAULT_VOL_LOOKBACK_S":
            calibration.DEFAULT_VOL_LOOKBACK_S,
        "calibration.DEFAULT_MAX_BOOK_STALENESS_S":
            calibration.DEFAULT_MAX_BOOK_STALENESS_S,
        "calibration.DEFAULT_FOLDS": calibration.DEFAULT_FOLDS,
        "calibration.DEFAULT_MIN_TRAIN": calibration.DEFAULT_MIN_TRAIN,
        "calibration.DEFAULT_MIN_TEST": calibration.DEFAULT_MIN_TEST,
        "calibration.FORWARD_SIGMA_MIN_RETURNS":
            calibration.FORWARD_SIGMA_MIN_RETURNS,
        "calibration.FORWARD_SIGMA_MAX_GAP_RATIO":
            calibration.FORWARD_SIGMA_MAX_GAP_RATIO,
        "calibration.SIGMA_SCALE_SPREAD_TOL":
            calibration.SIGMA_SCALE_SPREAD_TOL,
        "calibration.SIGMA_SCALE_MIN_REFERENCE_SHARE":
            calibration.SIGMA_SCALE_MIN_REFERENCE_SHARE,
        "shadow.engine.DEFAULT_MAX_BOOK_BLACKOUT_S":
            shadow_engine.DEFAULT_MAX_BOOK_BLACKOUT_S,
        "shadow.engine.DEFAULT_MAX_BOOK_STALENESS_S":
            shadow_engine.DEFAULT_MAX_BOOK_STALENESS_S,
        "shadow.engine.DEFAULT_ADVERSE_HORIZON_S":
            shadow_engine.DEFAULT_ADVERSE_HORIZON_S,
        # OZEL (`_`) AMA YINE DE BIR ESIK. Ilk yazimda tarama yalnizca
        # ACIK sabitlere bakiyordu ve bu, "hicbir sayisal modul sabiti
        # kapsam disi kalamaz" cumlesini YANLIS GUVENCEYE cevirmisti:
        # alt cizgi bir knob'u knob olmaktan cikarmaz.
        "shadow.engine._PRICE_TOL": shadow_engine._PRICE_TOL,
        "shadow.fees.FEE_RATES[crypto]": shadow_fees.FEE_RATES.get("crypto"),
        "shadow.fees.MAKER_REBATE_RATES[crypto]":
            shadow_fees.MAKER_REBATE_RATES.get("crypto"),
        "fair_value.DEFAULT_MAX_OBSERVED_GAP_RATIO":
            fair_value.DEFAULT_MAX_OBSERVED_GAP_RATIO,
        "fair_value.MIN_SIGMA_ANNUAL": fair_value.MIN_SIGMA_ANNUAL,
        "fair_value.SIGMA_REALIZED_BAND_LOW":
            fair_value.SIGMA_REALIZED_BAND_LOW,
        "fair_value.SIGMA_REALIZED_BAND_HIGH":
            fair_value.SIGMA_REALIZED_BAND_HIGH,
        "fair_value.MIN_REALIZED_REFERENCE_RETURNS":
            fair_value.MIN_REALIZED_REFERENCE_RETURNS,
    }


# Yukaridaki sabitlerin ONAYLANMIS degerleri - ELLE ve AYRI yazili.
#
# NEDEN IKINCI BIR LISTE. Dataclass alanlari icin karsilastirma
# `fields(obj)`den gelir: alanin varsayilani kodda, verilen deger
# nesnede, ve ikisi ayrildiginda damga basilir. MODUL SABITINDE boyle
# bir ikilik YOKTUR - `FRESH_BOOK_AGE_S` diskte 2.0'dan 20.0'a
# cekildiginde hem "deger" hem "varsayilan" 20.0 olur ve damga
# BASILMAZDI. Inceleme sirasinda diskte gercekten `FRESH_BOOK_AGE_S =
# 20.0` duzenlemesi goruldugu icin bu somut bir acik, teorik degil.
#
# Bu yuzden onaylanmis degerler bagimsiz bir yerde duruyor: bir sabiti
# degistiren, degisikligi GORUNUR kilmak icin burayi da degistirmek
# zorunda - ve o ikinci duzenleme, degisikligin bilincli oldugunun
# kaydidir.
_CERTIFIED_MODULE_THRESHOLDS: Mapping[str, object] = MappingProxyType({
    "proof_gate.REQUIRED_MARKETS": 500,
    "proof_gate.DEFAULT_MIN_COVERAGE": 0.80,
    "proof_gate.DEFAULT_QUOTE_MARGIN": 0.02,
    "proof_gate.DEFAULT_QUOTE_SIZE": 10.0,
    "proof_gate.MIN_PNL_T_STAT": 2.0,
    "proof_gate.MIN_PNL_MARKETS": 20,
    "proof_gate.EXACT_TAIL_MAX_MARKETS": 40,
    "proof_gate.FRESH_BOOK_AGE_S": 2.0,
    "proof_gate.BUCKET_BRIER_GAP": 0.01,
    "proof_gate.MODEL_CONFIDENCE_RATIO_ALARM": 10.0,
    # `guven - dogruluk` satirinin "DIKKAT" esigi. Buyutulurse gercek bir
    # kalibrasyon sapmasi sakin bir satirda gecer.
    "proof_gate.CONFIDENCE_GAP_ALARM": 0.05,
    # Eksen satirinda tek tek yazilan en fazla ayri deger. Kucultulurse
    # gercekten varye etmis bir eksenin degerleri raporda gorunmez olur;
    # aralik yine yazilir ama dagilim kaybolur.
    "proof_gate.AXIS_VALUE_SAMPLE": 8,
    # Kapinin SAYMADIGI ama OLCTUGU ufuklar. Bosaltilirsa rapor yeniden
    # yalnizca kendi ufkunu gorur ve `wrong_horizon` ile atilan her sey
    # sessizlesir - bu satirin var olma sebebinin tam tersi.
    "proof_gate.DIAGNOSTIC_HORIZONS_S": (300,),
    "calibration.CLOB_PRICE_TICK": 0.001,
    "calibration.DEFAULT_HORIZON_S": 900,
    "calibration.DEFAULT_DECISION_LEAD_S": 30.0,
    "calibration.DEFAULT_VOL_HALFLIFE_S": 60.0,
    "calibration.DEFAULT_VOL_LOOKBACK_S": 600.0,
    "calibration.DEFAULT_MAX_BOOK_STALENESS_S": 30.0,
    "calibration.DEFAULT_FOLDS": 4,
    "calibration.DEFAULT_MIN_TRAIN": 100,
    "calibration.DEFAULT_MIN_TEST": 50,
    # ILERIYE donuk referansin OLCULEBILIR sayilma sartlari. Gevsetilirse
    # seyrek orneklenmis bir pencere sistematik olarak KUCUK bir sigma_eff
    # uretir ve oran "model fazla emin" diye okunur - yani bu iki sabit
    # raporun en dogrudan hukum cumlesini sessizce cevirebilir.
    "calibration.FORWARD_SIGMA_MIN_RETURNS": 30,
    "calibration.FORWARD_SIGMA_MAX_GAP_RATIO": 0.25,
    "calibration.SIGMA_SCALE_SPREAD_TOL": 0.05,
    # Sigma olcek yayilimi satirina "DAYANAK ZAYIF" notunun eklenip
    # eklenmedigini belirler. Buyutulurse not HER kosumda basilir,
    # kucultulurse bir azinlik medyani uzerine kurulmus bir yayilim
    # sessizce tam pencerenin ozelligi gibi okunur - damgasiz
    # birakilamaz.
    "calibration.SIGMA_SCALE_MIN_REFERENCE_SHARE": 0.5,
    "shadow.engine.DEFAULT_MAX_BOOK_BLACKOUT_S": 5.0,
    "shadow.engine.DEFAULT_MAX_BOOK_STALENESS_S": 30.0,
    "shadow.engine.DEFAULT_ADVERSE_HORIZON_S": 60.0,
    # Defter seviyelerinin ESIT sayildigi fiyat toleransi. Buyutulurse
    # ayri seviyeler tek seviyeye coker ve dolumlar sessizce degisir.
    "shadow.engine._PRICE_TOL": 1e-09,
    "shadow.fees.FEE_RATES[crypto]": 0.07,
    "shadow.fees.MAKER_REBATE_RATES[crypto]": 0.20,
    "fair_value.DEFAULT_MAX_OBSERVED_GAP_RATIO": 0.25,
    # SIGMA'NIN TEK DUSURME SINIRI - mutlak, dis referanssiz. Olculen
    # canli dagilimda %1.0/yil 212 marketin 1'ini dusurur; %4.3/yil
    # 19'unu dusururdu (bkz. `fair_value.MIN_SIGMA_PER_SQRT_S`).
    "fair_value.MIN_SIGMA_ANNUAL": 0.01,
    # ARTIK DUSURMEYEN ama RAPORLANAN bant. Degistirilirse raporun
    # saydigi "bant disi gozlem" sayisi degisir, dusen market DEGISMEZ.
    "fair_value.SIGMA_REALIZED_BAND_LOW": 0.25,
    "fair_value.SIGMA_REALIZED_BAND_HIGH": 4.0,
    "fair_value.MIN_REALIZED_REFERENCE_RETURNS": 30,
})

# Damganin BAKTIGI MODULLER - on ek -> modul nesnesi. TEK KAYNAK.
#
# Uc yer bu haritadan turer: kapsam cumlesinin saydigi modul adlari,
# "kapsam disi" listesinin dogrulanmasi, ve "hicbir sayisal modul sabiti
# iki listenin de disinda kalamaz" testi (bkz.
# `test_no_numeric_module_constant_escapes_BOTH_lists`). Uc yer elle
# senkron tutulsaydi yeni bir modul on eki listelere girip taramaya
# girmez, o modulun BUTUN sabitleri sessizce damgasiz kalirdi - kapsam
# cumlesi ise onu saymaya devam ederdi.
_THRESHOLD_MODULES: Mapping[str, object] = MappingProxyType({
    "proof_gate": sys.modules[__name__],
    "calibration": calibration,
    "shadow.engine": shadow_engine,
    "shadow.fees": shadow_fees,
    "fair_value": fair_value,
    "coverage_audit": coverage_audit,
})

# Damganin KAPSAMADIGI ama kararlari ETKILEYEN sabitler - ADIYLA.
#
# Neyi kapsadigini soyleyip neyi KAPSAMADIGINI sessiz birakan bir kapsam
# cumlesi, kapsamadigi sey hakkinda yine yanlis guvence verir: okuyan
# "modul sabitleri damgalaniyor" cumlesinden "bu modullerdeki HER sabit"
# anlamini cikarir. Bu uc sabit degistirilirse damga BASILMAZ.
#
# Liste CURUMESIN diye bir test her adin (a) gercekten var oldugunu ve
# (b) onay listesinde OLMADIGINI zorluyor; biri onaylanirsa test duser.
UNCERTIFIED_MODULE_THRESHOLDS = (
    "proof_gate.EXACT_TAIL_NODE_BUDGET",
    "fair_value.DEFAULT_VOL_LOOKBACK_S",
    # TUREV VE BIRIM CEVRIMI, KNOB DEGIL: `MIN_SIGMA_PER_SQRT_S`
    # tamamen `MIN_SIGMA_ANNUAL`den (onayli) ve yil uzunlugundan cikar.
    # Ikisini de onaylamak ayni esigi IKI KEZ onaylamak olurdu ve biri
    # elle degistirildiginde oteki sessizce onunla celisirdi.
    "fair_value.MIN_SIGMA_PER_SQRT_S",
    "fair_value.SECONDS_PER_YEAR",
    "coverage_audit.FEED_GAP_S",
)

# Damganin KENDI metni, neyi kapsadigini SOYLER. Kapsamini soylemeyen
# bir damga, kapsamadigi sey hakkinda YANLIS GUVENCE verir: baslikta
# damga yoksa okuyan "butun esikler varsayilan" diye okur.
STAMP_COVERAGE = (
    "damga kapsami: GateConfig ve ResearchConfig alanlari + "
    f"{len(_CERTIFIED_MODULE_THRESHOLDS)} modul sabiti "
    # MODUL ADLARI HARITADAN TURER, elle yazilmaz: elle yazildiginda
    # cumle, taranan modul kumesinden AYRISABILIR ve okuyan taranmayan
    # bir modulu taraniyor sanardi.
    f"({', '.join(_THRESHOLD_MODULES)}); "
    "KAPSAM DISI: " + ", ".join(UNCERTIFIED_MODULE_THRESHOLDS))


def _non_default_thresholds(config: GateConfig) -> dict[str, str]:
    """Onaylanmis degerden SAPAN her esigi adiyla dondurur.

    NEDEN GEREKLI: butun esikler parametredir (dogru), ama gevsetilmis
    esiklerle alinan bir "GECTI" ve sifir cikis kodu, varsayilan
    esiklerle alinanla AYNI gorunurdu. Cikis koduna bakan bir CI adimi
    ikisini ayirt edemezdi. `main()` yalnizca `--required-markets`i
    disari aciyor (o da damgalaniyor); geri kalan knob'lar kutuphane
    yolundan verilir - yani bu yanlis kullanim riski, canli bir acik
    degil, ama "iki durum tek goruntuye cokuyor ve insanin okudugu surum
    daha SAKIN olan" seklinin ta kendisi.

    IKI KAYNAK, IKI YONTEM:
      - dataclass ALANLARI icin karsilastirma `fields(obj)`den gelir;
        yeni bir alan eklendiginde burayi guncellemeyi unutmak o alani
        damgasiz birakmaz.
      - MODUL SABITLERI icin `_CERTIFIED_MODULE_THRESHOLDS` ile
        karsilastirilir; orada bir ikilik olmadigi icin (bkz. o tablonun
        yorumu) tek yol ayri bir onay listesidir. Listede OLMAYAN bir
        canli sabit de damgalanir: yeni bir sabitin sessizce kapsam
        disinda kalmasi, tam olarak bu damganin onlemek icin var oldugu
        sey.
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

    for name, value in sorted(_live_module_thresholds().items()):
        if name not in _CERTIFIED_MODULE_THRESHOLDS:
            stamped[name] = f"{value!r} (ONAY LISTESINDE YOK)"
            continue
        certified = _CERTIFIED_MODULE_THRESHOLDS[name]
        if value != certified:
            stamped[name] = f"{value!r} (onaylanmis: {certified!r})"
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
    if selected is None:
        # Walk-forward aday SECEMEDI (dilim kurulamadi). Izgaranin ilk
        # adayiyla olculur ve bu ACIKCA raporlanir: ornek ici bir secim,
        # ornek disi bir secim gibi gorunmemeli.
        selected = rc.candidates()[0]
        selection_text = (
            "ORNEK ICI - walk-forward hicbir dilim kuramadi, izgaranin "
            "ILK adayi kullanildi")
        selection_end = None
    else:
        last = wf.folds[-1]
        selection_text = (
            f"walk-forward son diliminin EGITIM penceresi "
            f"(dilim {last.index}, n={last.train_size}, "
            f"son gozlem {last.train_end.isoformat()})")
        selection_end = last.train_end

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

    # GERCEKTEN ORNEK DISI BRIER. 1. sartin sayisi TUM gozlemler
    # uzerinde hesaplaniyor - yani secimde kullanilan pencere DAHIL.
    # Etiket bunu soylemek zorunda; ustelik secim penceresinden
    # SONRAKI gozlemler ayri ayri puanlanabiliyor ve o sayi, kapi
    # sartini degistirmeden YANINDA durabiliyor.
    oos = ([o for o in observations if o.decided_at > selection_end]
           if selection_end is not None else [])
    oos_model = (brier_score([o.model_prob for o in oos],
                             [o.outcome for o in oos]) if oos else None)
    oos_market = (brier_score([o.market_prob for o in oos],
                              [o.outcome for o in oos]) if oos else None)
    brier_scope = (
        "TUM gozlemler - secim penceresi DAHIL, yani 1. sartin sayisi "
        "ORNEK ICIDIR" if selection_end is not None else
        "TUM gozlemler - secim zaten ornek ici yapildi")
    curve = (reliability_curve([o.model_prob for o in observations],
                               [o.outcome for o in observations], bins=10)
             if observations else ())

    twap_windows = {m.market_id: float(m.twap_window_s or 0)
                    for m in data.markets}

    # UFUK TESHISI. Ilk satir kapinin KENDI ufku (dort sarta giren
    # sayilarla BIREBIR ayni gozlem kumesi); geri kalanlar kapinin
    # `wrong_horizon` ile attigi ufuklar.
    #
    # ADAY YENIDEN SECILMEZ: `selected` sayilan ufkun walk-forward'undan
    # gelir ve teshis ufuklarinda AYNEN kullanilir. Her ufuk icin ayri
    # bir secim yapilsaydi satir bir TESHIS olmaktan cikar, ikinci bir
    # model secimi olurdu - ve iki satir artik ayni modeli
    # karsilastirmazdi.
    horizons = [horizon_diagnostic(rc.horizon_s, True, obs_set)]
    for other in DIAGNOSTIC_HORIZONS_S:
        if other == rc.horizon_s:
            # Kapinin ufku teshis listesinde de duruyorsa IKI KEZ
            # basilmaz: ayni sayi iki satirda, biri "[KAPI SARTI]"
            # oteki "[TESHIS]" etiketiyle gorunurdu.
            continue
        other_rc = replace(rc, horizon_s=other)
        other_data = load_research_data(archive, other_rc)
        horizons.append(horizon_diagnostic(
            other, False,
            observations_for(other_data, selected, other_rc)))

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
    exposures = market_exposures(shadow.trades, observations)
    pnl_sigma, markets_with_fills = pnl_null_sigma(
        shadow.trades, observations)
    markets_with_exposure = sum(
        1 for e in exposures.values() if e.exposure != 0.0)
    pnl_t = (None if not pnl_sigma or shadow.pnl is None
             else shadow.pnl / pnl_sigma)
    pnl_tail, tail_method = null_tail_probability(exposures)
    # Kuyrugun esigi, `min_pnl_t_stat`in ZATEN IMA ETTIGI sayidir: t=2
    # "tek yanli ~%2.3" demektir. Ayri bir knob eklemek ayni bari iki
    # yerden ayarlanabilir yapardi ve ikisi ayrildiginda hangisinin
    # karari verdigi gorunmezdi.
    tail_alpha = normal_tail(config.min_pnl_t_stat)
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
    elif pnl_t < config.min_pnl_t_stat or (
            pnl_tail is not None and pnl_tail > tail_alpha):
        fail(GateFailure.SHADOW_PNL_NOT_SIGNIFICANT,
             f"shadow PnL {shadow.pnl:+.4f} POZITIF AMA SIFIRDAN AYIRT "
             f"EDILEMEZ: t={pnl_t:.2f} (esik {config.min_pnl_t_stat:.2f}), "
             f"bos hipotez kuyrugu="
             + ("olculemedi" if pnl_tail is None else f"{pnl_tail:.6f}")
             + f" (yontem {tail_method}, esik {tail_alpha:.6f}); "
             f"sifir kenar altinda sacilim {pnl_sigma:.4f}; "
             f"{len(shadow.trades)} dolum, {markets_with_fills} markette. "
             f"Bir avuc dolumla saglanan 3. sart karliligi sinamaz.")

    # --- Ek sart: 3. sart KAC AYRI MARKETIN uzerinde duruyor. `t`nin
    # YANINDA, onun yerine DEGIL: bkz. `MIN_PNL_MARKETS`. Tek bir sansli
    # uzun-atis dolumu t esigini gecirebilir ve o kosum "GECTI" derdi.
    if (shadow.pnl is not None and shadow.pnl > 0.0
            and markets_with_exposure < config.min_pnl_markets):
        fail(GateFailure.SHADOW_PNL_TOO_FEW_MARKETS,
             f"shadow PnL {shadow.pnl:+.4f} COK AZ MARKETTEN geliyor: "
             f"{markets_with_exposure} markette net pozisyon var "
             f"({markets_with_fills} markette dolum), en az "
             f"{config.min_pnl_markets} gerekiyor. Bu, karin kucuk oldugu "
             f"anlamina GELMEZ - olculen seyin strateji degil bir avuc "
             f"kapanis oldugu anlamina gelir.")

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
        convention_selection=selection_text,
        brier_scope=brier_scope,
        out_of_sample_n=len(oos),
        out_of_sample_model_brier=oos_model,
        out_of_sample_market_brier=oos_market,
        confidence_gap=confidence_gap(observations),
        out_of_sample_confidence_gap=confidence_gap(oos),
        # EKSEN KAPSAMASI. `twap_window_s` gozlemin uzerinde DURMUYOR
        # (bkz. `calibration.Observation`); ayni okumadaki `markets`
        # satirlarindan verilir - ikinci bir arsiv okumasi DEGIL.
        axis_coverage=axis_coverage(observations, twap_windows),
        horizon_diagnostics=tuple(horizons),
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
        shadow_fill_chances=shadow.fill_chances,
        shadow_adverse_bps=shadow.adverse_selection_bps,
        shadow_skipped=shadow.skipped,
        shadow_markets_without_orders=shadow.markets_without_orders,
        shadow_markets_requested=shadow.markets_requested,
        shadow_markets_simulated=shadow.markets_simulated,
        shadow_coverage=shadow_coverage,
        shadow_fills=len(shadow.trades),
        shadow_markets_with_fills=markets_with_fills,
        shadow_markets_with_exposure=markets_with_exposure,
        shadow_pnl_sigma=pnl_sigma,
        shadow_pnl_t=pnl_t,
        min_pnl_t_stat=config.min_pnl_t_stat,
        min_pnl_markets=config.min_pnl_markets,
        shadow_pnl_tail=pnl_tail,
        shadow_pnl_tail_method=tail_method,
        shadow_pnl_tail_alpha=tail_alpha,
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
