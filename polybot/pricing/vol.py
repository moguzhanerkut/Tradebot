"""Volatilite tahmincileri - uc aday model, HEPSI AYNI BIRIMDE.

BIRIM SOZLESMESI: bu modulun sigma donduren her fonksiyonu ve metodu
degeri **saniye^-0.5** biriminde dondurur. Yani `sigma**2 * saniye` bir
log-fiyat varyansidir. `twap_digital.settlement_moments` tam olarak bunu
yapar: `sigma^2`'yi dogrudan saniye ile carpar.

Bu sozlesme sessizdir ve bozuldugunda HICBIR SEY hata firlatmaz. Gun^-0.5
biriminde bir sigma varyansi 86400 kat, tick^-0.5 biriminde bir sigma ise
orneklemeye bagli belirsiz bir kat kadar bozar; fiyat yine 0 ile 1 arasinda
makul gorunen bir sayi olarak doner. Bu yuzden birim hem burada hem her
fonksiyonun docstring'inde yazilidir ve her model icin ayri test edilir.

sigma bu fiyatlama zincirinin TEK tahmin edilen girdisidir - strike, spot,
gecen pencere orani ve kalan sure gozlemdir. Modelin dogrulugu bu dosyanin
dogrulugudur; sigma'daki sistematik sapmayi asagida yakalayacak bir kademe
yoktur.

Dejenere girdi HER ZAMAN ValueError'dir (bkz. `_guards`): NaN bir sigma
`prob_up`'tan NaN olasilik olarak doner ve "atlanmasi gereken market"
atlanmamis gorunur.

Uc model:

    ewma_sigma      - log-fiyat farklarinin ustel agirlikli kare ortalamasi
    garch11_sigma   - GARCH(1,1) filtresi, duraganlik sarti zorunlu
    IntradayProfile - saat-ici mevsimsellik; sigma degil, CARPAN uretir

Ayrica `VolModel` protokolu ve duzensiz araliklarla gelen ham `PriceTick`
akisini dogrudan tuketen `EwmaVolModel` uygulamasi. Orada her aralik
SURESI kadar oy kullanir, tick SAYISI kadar degil - yoksa akis hizlaninca
sigma piyasa degil FEED yuzunden buyurdu.

BILINEN SINIR - bu uc model de mikroyapi gurultusune karsi korunmasizdir.
Saniye alti orneklemede `r^2` alis-satis sicramasiyla dolar ve her uc
tahminci de sigma'yi YUKARI saptirir. Dogru cozum bir ornekleme tabani
(ornegin ~1 saniye altini onceden birlestirmek) ve karar CAGIRANINDIR;
bu modul verilen orneklemi oldugu gibi kullanir.
"""
import operator
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite, log, sqrt
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from polybot.core.types import PriceTick
from polybot.pricing._guards import require_aware, require_finite, require_positive

HOURS_PER_DAY = 24


def _validate_hour(hour: object) -> int:
    """Saat 0-23 araliginda bir tam sayi olmali.

    `operator.index` numpy tam sayilarini da kabul eder (kalibrasyon verisi
    cogunlukla numpy'dan gelir) ama float'i reddeder: 14.7 gibi bir degerin
    sessizce 14'e yuvarlanmasi yanlis kovaya yazardi. `bool` acikca dislanir;
    `True` bir tam sayi olarak 1. saat anlamina gelirdi.
    """
    if isinstance(hour, bool):
        raise ValueError(f"saat bool olamaz: {hour!r}")
    try:
        value = operator.index(hour)
    except TypeError:
        raise ValueError(f"saat tam sayi olmali: {hour!r}") from None
    if not 0 <= value < HOURS_PER_DAY:
        raise ValueError(f"saat 0-23 araliginda olmali: {value}")
    return value


def _decay_per_step(halflife_s: float, dt_s: float) -> float:
    """Adim basina agirlik carpani.

    `halflife_s` saniye cinsindendir: `halflife_s` saniye onceki gozlemin
    agirligi tam 0.5 olur. Ornekleme araligi `dt_s` ise bu, adim basina
    `0.5 ** (dt_s / halflife_s)` demektir. Yari omru "adim" gibi okumak
    dt_s degistiginde sessizce farkli bir pencere kullanirdi.
    """
    return 0.5 ** (dt_s / halflife_s)


def ewma_sigma(
    log_prices: Sequence[float],
    halflife_s: float,
    dt_s: float,
) -> float:
    """Ustel agirlikli hareketli ortalama volatilite, **saniye^-0.5**.

    `log_prices` esit araliklarla (`dt_s` saniye) orneklenmis log fiyatlardir.
    Ardisik farklarin karesi, yari omru `halflife_s` saniye olan ustel
    agirliklarla ortalanir; sonuc `sqrt(dt_s)`'e bolunerek saniye birimine
    cevrilir:

        sigma = sqrt( ( sum_i w_i * r_i^2 / sum_i w_i ) / dt_s )

    Agirliklar NORMALIZE edilir (bolum `sum w_i`). Normalize edilmemis bir
    rekursiyon kisa serilerde baslangic degerine bagli kalir ve seri uzunlugu
    degistikce sigma'yi sessizce kaydirirdi.

    Sabit fiyat serisi tam 0.0 dondurur - bu gecerli bir cevaptir (hareket
    yok), hata degil.
    """
    require_positive(halflife_s, "halflife_s")
    require_positive(dt_s, "dt_s")
    if len(log_prices) < 2:
        raise ValueError(
            f"ewma_sigma en az iki log fiyat ister, {len(log_prices)} verildi"
        )
    for i, x in enumerate(log_prices):
        require_finite(x, f"log_prices[{i}]")

    lam = _decay_per_step(halflife_s, dt_s)
    weighted_sq = 0.0
    weight_sum = 0.0
    weight = 1.0                       # en yeni farkin agirligi
    # Yeniden eskiye: agirlik her adimda lam ile carpilir.
    for i in range(len(log_prices) - 1, 0, -1):
        r = log_prices[i] - log_prices[i - 1]
        weighted_sq += weight * r * r
        weight_sum += weight
        weight *= lam
        if weight == 0.0:
            break                      # kalan agirliklar taban-altinda kaldi
    var_per_step = weighted_sq / weight_sum
    return sqrt(var_per_step / dt_s)


def garch11_sigma(
    log_returns: Sequence[float],
    omega: float,
    alpha: float,
    beta: float,
    dt_s: float = 1.0,
) -> float:
    """GARCH(1,1) ile filtrelenmis anlik volatilite, **saniye^-0.5**.

        h_t = omega + alpha * r_{t-1}^2 + beta * h_{t-1}
        sigma = sqrt( h_T / dt_s )

    `log_returns` `dt_s` saniye araliklarla olculmus log getirilerdir;
    varsayilan `dt_s = 1.0` saniyelik ornekleme demektir. Bu parametre
    olmadan birim sozlesmesi ifade edilemezdi: omega/h adim biriminde,
    donen deger ise saniye biriminde olmak zorunda.

    ESIT ARALIK ZORUNLU - ve bu fonksiyon bunu DOGRULAYAMAZ. Zaman damgasi
    almadigi icin `dt_s`'in dogru oldugunu varsayar. Ham RTDS getirileri
    dogrudan verilirse sapma sistematiktir ve yonu belli: yogun anlarda
    (kisa bosluklar) r^2 kucuk olur, h omega/(1-beta) seviyesine duser ve
    sigma DUSUK cikar; seyrek anlarda r^2 buyur ve sigma YUKSEK cikar -
    yani tam ihtiyac duyulan anda ters yone sapar. Cagiran seriyi once
    sabit `dt_s` izgarasina yeniden orneklemelidir.

    DURAGANLIK ZORUNLU. `alpha + beta >= 1` ise kosulsuz varyans tanimsizdir
    ve rekursiyon buyur. Bunun tehlikesi patlamasi degil, patlamasinin
    ZARARSIZ gorunmesidir: devasa sigma her olasiligi 0.5'e iter, yani model
    bozuk degil "kararsiz" gibi okunur. Bu yuzden ValueError.

    Baslangic h_0 orneklem kare ortalamasidir (yaygin "backcast"). Kosulsuz
    varyans omega/(1-alpha-beta) ile baslamak, parametreler bu veriye
    uydurulmamissa serinin gercek seviyesinden kopuk baslar; her iki secim de
    beta^n kadar sonra unutulur, backcast kisa serilerde daha az saptirir.
    """
    require_positive(omega, "omega")
    require_positive(dt_s, "dt_s")
    require_finite(alpha, "alpha")
    require_finite(beta, "beta")
    if alpha < 0.0:
        raise ValueError(f"alpha negatif olamaz: {alpha}")
    if beta < 0.0:
        raise ValueError(f"beta negatif olamaz: {beta}")
    if alpha + beta >= 1.0:
        raise ValueError(
            "GARCH(1,1) duragan degil: alpha + beta = "
            f"{alpha + beta} >= 1 (alpha={alpha}, beta={beta})"
        )
    if len(log_returns) < 1:
        raise ValueError("garch11_sigma en az bir log getiri ister")
    for i, r in enumerate(log_returns):
        require_finite(r, f"log_returns[{i}]")

    h = sum(r * r for r in log_returns) / len(log_returns)
    for r in log_returns:
        h = omega + alpha * r * r + beta * h
    # h pozitif omega ve negatif olmayan katsayilarla daima pozitiftir;
    # yine de tasma/alt tasma sessiz gecmesin.
    require_finite(h, "garch h_T")
    return sqrt(h / dt_s)


@dataclass(frozen=True)
class IntradayProfile:
    """Saat-ici mevsimsellik CARPANI - sigma degil, sigma'nin katsayisi.

    Carpan boyutsuzdur; `sigma_at` onu saniye^-0.5 birimindeki bir taban
    sigma ile carptigi icin sonuc da saniye^-0.5'tir. Profil ayri bir birim
    tasimadigi icin birim hatasi bu modelden gecemez.

    GORULMEMIS SAAT TAM 1.0 DONER. Komsu saatlerden interpolasyon yapmak ya
    da genel egilimi uzatmak, veri olmayan yere guven uydurmaktir; notr
    kalmak arsiv buyudukce kendiliginden duzelir.
    """

    # saat -> carpan; yalnizca gozlenen saatler bulunur.
    # `fit` bunu MappingProxyType olarak verir: `frozen=True` yalnizca ALANI
    # kilitler, altindaki dict'i degil - salt okunur gorunum olmadan profil
    # "dondurulmus" gorunup icerigi disaridan degistirilebilirdi.
    multipliers: Mapping[int, float]
    base: float                      # gorulen saat ortalamalarinin ortalamasi

    def __hash__(self) -> int:
        """Uretilen __hash__ dict alani yuzunden TypeError firlatirdi.

        Profil degismez bir degerdir; onbellek anahtari ya da kume uyesi
        olabilmesi icin icerigine gore hash'lenir.
        """
        return hash((tuple(sorted(self.multipliers.items())), self.base))

    @staticmethod
    def fit(samples: Iterable[tuple[int, float]]) -> "IntradayProfile":
        """(saat, volatilite) ciftlerinden carpan profili cikarir.

        Taban, HAVUZLANMIS ortalama degil, GORULEN SAAT ORTALAMALARININ
        ortalamasidir. Havuzlanmis ortalama gozlem sayisina gore kayar:
        bin gozlemli sakin bir saat tabani asagi ceker ve butun carpanlari
        sisirir. Saatlerin esit agirlikli ortalamasi bu yanliligi keser.
        """
        by_hour: dict[int, list[float]] = {}
        for raw_hour, value in samples:
            hour = _validate_hour(raw_hour)
            require_finite(value, f"saat {hour} volatilite ornegi")
            if value < 0.0:
                raise ValueError(f"volatilite negatif olamaz: {value}")
            by_hour.setdefault(hour, []).append(float(value))

        if not by_hour:
            # Bos profil her saatte 1.0 dondururdu; bu, "veri yok"u "mevsimsellik
            # yok" gibi gosterir. Veri eksikligi cagirana bildirilmeli.
            raise ValueError("IntradayProfile.fit en az bir ornek ister")

        hourly_mean = {h: sum(v) / len(v) for h, v in by_hour.items()}
        base = sum(hourly_mean.values()) / len(hourly_mean)
        if base <= 0.0:
            raise ValueError(
                f"profil tabani pozitif olmali, hesaplanan: {base}"
            )
        return IntradayProfile(
            multipliers=MappingProxyType(
                {h: m / base for h, m in hourly_mean.items()}
            ),
            base=base,
        )

    def multiplier_at(self, hour: int) -> float:
        """Saat icin boyutsuz carpan; gorulmemis saat tam 1.0."""
        return self.multipliers.get(_validate_hour(hour), 1.0)

    def sigma_at(self, ts: datetime, base_sigma: float) -> float:
        """Taban sigma'nin o saate gore olceklenmisi, **saniye^-0.5**.

        SAATLER UTC'DIR. `ts` once UTC'ye cevrilir, sonra saati okunur; boylece
        profil hangi zaman diliminde gelen damgayla cagrilirsa cagrilsin ayni
        kovaya duser. `ts` timezone-aware olmali: naive bir datetime'in `.hour`
        degeri yerel saattir ve profil sessizce yanlis saate bakar - UTC farki
        kadar kaymis bir mevsimsellik duzeltmesi, duzeltmenin tersi kadar
        zararlidir.
        """
        require_aware(ts, "ts")
        # sigma = 0 gecerlidir (hareketsiz seri) ve `settlement_moments` de
        # kabul eder; burada daha siki davranmak iki katmani ayristirirdi.
        require_finite(base_sigma, "base_sigma")
        if base_sigma < 0.0:
            raise ValueError(f"base_sigma negatif olamaz: {base_sigma}")
        return base_sigma * self.multiplier_at(ts.astimezone(timezone.utc).hour)


def realized_sigma(ticks: Sequence[PriceTick]) -> float:
    """Gerceklesmis volatilite, AGIRLIKSIZ, **saniye^-0.5**.

        sigma = sqrt( sum_i r_i^2 / (t_son - t_ilk) )

    BU BIR ADAY MODEL DEGIL, BIR REFERANSTIR. `EwmaVolModel`in yari omru
    sonsuza giderken ulastigi sinirin ta kendisi: ayni getiriler, ayni
    birim, yalnizca yas agirligi yok. Bu yuzden `EwmaVolModel.estimate`
    ile bunun ORANI tam olarak AGIRLIKLANDIRMA SECIMININ etkisini olcer -
    baska bir tahminci secilseydi oran, olcmek istenen sey yerine iki
    modelin farkini gosterirdi.

    NEDEN GEREKLI: sigma'nin bu zincirde ne alt siniri ne dis referansi
    vardi. Yeterince kucuk bir sigma `prob_up`i tam 0.0/1.0 yapar, yani
    en az bilginin oldugu yerde en kendinden emin cikti - ve hicbir sey
    hata firlatmaz. Bir olcum olmadan "bu sigma savunulabilir mi" sorusu
    sorulamaz.

    Dejenere girdi ValueError'dir (bkz. modul docstring'i): iki tick'ten
    az, ters/tekrarli zaman damgasi ya da pozitif olmayan fiyat. Sifir
    donmek, olculmemis bir pencereyi "hareket yok" diye gosterirdi.

    Sabit fiyat serisi tam 0.0 dondurur - bu gecerli bir cevaptir.

    BU FONKSIYON "SIGMA FAZLA KUCUK MU" SORUSUNU CEVAPLAMAZ. Fiyatlamanin
    ihtiyaci olan sigma ILERIYE donuktur ve TWAP agirligiyla olculur;
    kumelenme varken bu geriye donuk referans onu 1.13-1.78 kat SISIRIR
    (docs/ARASTIRMA_SECIM_YANLILIGI.md, D4). O soru icin bkz.
    `twap_digital.forward_effective_sigma`. Iki sayi AYRI SORULARIN
    cevabidir ve tek alana cokturulemezler.
    """
    if len(ticks) < 2:
        raise ValueError(
            f"realized_sigma en az iki tick ister, {len(ticks)} verildi")
    for i, tick in enumerate(ticks):
        require_aware(tick.ts, f"ticks[{i}].ts")
        require_finite(tick.price, f"ticks[{i}].price")
        if tick.price <= 0.0:
            raise ValueError(f"ticks[{i}].price pozitif olmali: {tick.price}")
    total = 0.0
    for prev, cur in zip(ticks, ticks[1:], strict=False):
        gap = (cur.ts - prev.ts).total_seconds()
        if gap <= 0.0:
            raise ValueError(
                "tick'ler artan zaman sirasinda ve tekrarsiz olmali: "
                f"{prev.ts} -> {cur.ts}"
            )
        r = log(cur.price) - log(prev.price)
        total += r * r
    span = (ticks[-1].ts - ticks[0].ts).total_seconds()
    if span <= 0.0:
        raise ValueError("tick penceresinin suresi pozitif olmali")
    return sqrt(total / span)


@runtime_checkable
class VolModel(Protocol):
    """Ham tick akisindan sigma ureten model.

    `estimate` daima **saniye^-0.5** dondurur; veri yetersizse ValueError
    firlatir - sessiz bir varsayilan sigma, olmayan bir bilgiyi varmis gibi
    gosterirdi.
    """

    def estimate(self, ticks: Sequence[PriceTick], now: datetime) -> float:
        ...


@dataclass(frozen=True)
class EwmaVolModel:
    """Duzensiz araliklarla gelen tick'ler icin zamana gore EWMA.

    RTDS tick'leri esit aralikli DEGILDIR; `ewma_sigma`'nin sabit `dt_s`
    varsayimi burada gecerli olmaz. Tahmin, ZAMAN AGIRLIKLI gerceklesmis
    varyansin yine zaman agirlikli gecen sureye bolumudur:

        w_i   = 0.5 ** ((now - t_i) / halflife_s)      (yas agirligi)
        sigma = sqrt( (sum_i w_i * r_i^2) / (sum_i w_i * gap_i) )

    Bu, cift basina `r_i^2 / gap_i` katkilarinin `w_i * gap_i` ile agirlikli
    ortalamasiyla ayni seydir: her aralik SURESI kadar oy kullanir, tick
    SAYISI kadar degil.

    NEDEN SURE ILE, SAYI ILE DEGIL. Her cifti yalnizca yasiyla agirliklamak
    (yani `w_i` ile, `w_i * gap_i` ile degil) saf GBM altinda yansizdir, bu
    yuzden sentetik testlerde fark etmez. Gercek akista fark eder: bir
    patlama sirasinda bosluklar ~50 ms'ye duser, o terimlerde `r_i^2`
    gercek volatiliteyi degil alis-satis sicramasini olcer, ve YUZLERCE
    boyle terim tek bir sakin 10 saniyelik bosluga karsi oy kullanir.
    Sonuc, piyasa degil AKIS hizlandigi icin buyuyen bir sigma olurdu -
    ustelik tam hizli piyasalarda, yani her olasiligi 0.5'e iterek kenari
    en keskin olmasi gereken anda korellestirirdi.

    KALAN SINIR - mikroyapi gurultusu. Sure agirliklandirmasi "tick sayisi
    kadar oy" sapmasini kaldirir ama gurultu tabanini kaldirmaz: her gozlem
    `r_i^2`'ye ~2*eps^2 ekler, yani `sum r^2 / T` icinde `n * 2*eps^2 / T`
    terimi kalir ve akis sikligiyla dogru orantili buyur. Bunun dogru
    cozumu alt bir ornekleme esigidir (ornegin ~1 saniyenin altindaki
    bosluklari onceden birlestirmek) ve KARAR CAGIRANINDIR; bu sinif,
    verilen tick'leri oldugu gibi kullanir.

    Agirliklar `now`'a gore olculur. `now` ilerledikce hepsi ayni carpanla
    kuculur ve carpan bolumde sadelesir; yani yalnizca beklemek (yeni tick
    gelmeden) sigma'yi DEGISTIRMEZ. Bunun oteki yuzu su: tamamen durmus bir
    akis da kendinden emin gorunen bir sigma verir - bayatligi olcmek bu
    sinifin degil cagiranin isidir (bkz. conventions.max_staleness_s).
    """

    # YETENEK BEYANI, `fair_value._accepts_irregular_ticks` icin. Bu sinif
    # duzensiz araliklari sure-agirlikli olarak tuketir (yukaridaki
    # aciklama), yani beyan bir sozden ibaret degil davranisin adidir.
    # ANNOTASYONSUZ, bilerek: annote edilseydi dataclass ALANI olurdu ve
    # `EwmaVolModel(60.0, False)` yetenegi disaridan geri alabilirdi -
    # yetenek o zaman sinifin degil CAGIRANIN beyani olurdu.
    handles_irregular_ticks = True

    halflife_s: float

    def __post_init__(self) -> None:
        require_positive(self.halflife_s, "halflife_s")

    def estimate(self, ticks: Sequence[PriceTick], now: datetime) -> float:
        """Tick akisindan volatilite, **saniye^-0.5**."""
        require_aware(now, "now")
        if len(ticks) < 2:
            raise ValueError(
                f"EwmaVolModel en az iki tick ister, {len(ticks)} verildi"
            )
        for i, tick in enumerate(ticks):
            require_aware(tick.ts, f"ticks[{i}].ts")
            require_finite(tick.price, f"ticks[{i}].price")
            if tick.price <= 0.0:
                raise ValueError(
                    f"ticks[{i}].price pozitif olmali: {tick.price}"
                )
        last_ts = ticks[-1].ts
        if now < last_ts:
            # Saat geriye giderse agirliklar 1'i asar ve en eski gozlem en
            # agir olur. Bu bir veri/saat hatasidir, tahmin edilecek sey degil.
            raise ValueError(
                f"now son tick'ten once olamaz: now={now}, son tick={last_ts}"
            )

        realised_var = 0.0      # sum w_i * r_i^2       (log-fiyat varyansi)
        elapsed = 0.0           # sum w_i * gap_i       (saniye)
        for prev, cur in zip(ticks, ticks[1:], strict=False):
            gap = (cur.ts - prev.ts).total_seconds()
            if gap <= 0.0:
                raise ValueError(
                    "tick'ler artan zaman sirasinda ve tekrarsiz olmali: "
                    f"{prev.ts} -> {cur.ts}"
                )
            r = log(cur.price) - log(prev.price)
            age = (now - cur.ts).total_seconds()
            w = 0.5 ** (age / self.halflife_s)
            realised_var += w * r * r
            elapsed += w * gap

        if elapsed <= 0.0 or not isfinite(elapsed):
            # Tum agirliklar taban-altina inmisse (asiri bayat veri) ortalama
            # tanimsizdir; 0'a bolup NaN dondurmek yerine acikca soyle.
            raise ValueError(
                "tick'ler yari omre gore cok eski: agirlikli sure sifir"
            )
        # Bolum zaten saniye basina varyanstir; ayrica dt'ye bolmek YANLIS
        # olurdu - birim donusumu paydadaki sure toplaminda zaten yapildi.
        return sqrt(realised_var / elapsed)
