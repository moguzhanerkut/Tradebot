"""TWAP ile kapanan dijital opsiyonun kapali form fiyatlamasi.

Polymarket'in 5 ve 15 dakikalik kripto marketleri, aralik sonunda okunan
Chainlink TWAP degerini aralik basindaki fiyatla karsilastirarak kapanir.
Yani elimizdeki, odemesi ikili ve dayanagi bir ORTALAMA olan bir opsiyondur.

X_t = ln(S_t), suruklenmesiz rastgele yuruyus, sigma birim zaman volatilitesi.
Aralik [T0, T1], TWAP penceresi [a, b], a = T1 - W, b = T1.
Kapanis degeri V = (1/W) * integral_a^b X_s ds.

Pencere acilmadan once (t < a), c = a - t:
    E[V]   = X_t
    Var[V] = sigma^2 * (c + W/3)

Pencere icindeyken (a <= t < b), d = b - t:
    E[V]   = (A_obs*(t-a) + X_t*d) / W
    Var[V] = sigma^2 * d^3 / (3*W^2)

Pencere kapandiktan sonra (t >= b): Var = 0, deger kesindir.

Varyansin kalan sureye KUBIK bagimliligi bu modelin tasiyici ozelligidir:
son saniyelerde belirsizlik cok hizli cokerken grafige bakan insan hala
"her sey olabilir" gorur. Iki dal pencere acilisinda (d = W) sureklidir;
ikisi de sigma^2*W/3 verir.

sigma HER ZAMAN saniye^-0.5 birimindedir (Gorev 4 ayni birimde uretir).
Birim uyusmazligi sessizdir ve tum fiyatlari bozar.

BILINCLI YAKLASIM: Chainlink TWAP'i FIYATLARIN ortalamasidir, log-fiyatlarin
degil. Ikisi ikinci mertebede farklidir; 15 dakikalik BTC hareketlerinde
(~%0.1-0.3) fark ihmal edilebilir. Gorev 7 bunu olcer; anlamli cikarsa
Jensen duzeltmesi eklenir.
"""
from collections.abc import Sequence
from datetime import datetime
from math import log, sqrt

from scipy.stats import norm

from polybot.core.types import PriceTick
from polybot.pricing._guards import require_aware, require_finite


def settlement_moments(
    now: datetime,
    range_end: datetime,
    window_s: float,
    log_spot: float,
    observed_mean_log: float | None,
    sigma: float,
) -> tuple[float, float]:
    """Kapanis degerinin beklenen degeri ve varyansi.

    `sigma` saniye^-0.5 biriminde olmalidir.

    `observed_mean_log`, TWAP penceresi basladiysa ZORUNLUDUR; None ile
    cagrilirsa ValueError firlatir. Eksik gozlemle devam etmek sessizce
    yanlis bir fiyat uretirdi.

    Bozuk girdi her zaman ValueError'dir - naive datetime ve NaN dahil.
    """
    require_aware(now, "now")
    require_aware(range_end, "range_end")
    # NaN once elenmeli: `NaN < 0` False'tur, yani NaN bir sigma asagidaki
    # kontrolden gecip sessizce NaN fiyat uretirdi.
    require_finite(sigma, "sigma")
    require_finite(window_s, "window_s")
    require_finite(log_spot, "log_spot")
    if observed_mean_log is not None:
        require_finite(observed_mean_log, "observed_mean_log")
    if sigma < 0:
        raise ValueError(f"sigma negatif olamaz: {sigma}")
    if window_s <= 0:
        raise ValueError(f"TWAP penceresi pozitif olmali: {window_s}")

    d = (range_end - now).total_seconds()        # bitise kalan
    if d <= 0:
        # Pencere kapandi: deger tamamen gozlendi
        if observed_mean_log is None:
            raise ValueError("pencere kapali ama gozlenen ortalama yok")
        return observed_mean_log, 0.0

    if d >= window_s:
        # Pencere henuz acilmadi
        c = d - window_s
        return log_spot, sigma * sigma * (c + window_s / 3.0)

    # Pencere kismen gecti
    if observed_mean_log is None:
        raise ValueError(
            "TWAP penceresi basladi ama gozlenen ortalama verilmedi"
        )
    elapsed = window_s - d
    mean = (observed_mean_log * elapsed + log_spot * d) / window_s
    var = sigma * sigma * d ** 3 / (3.0 * window_s * window_s)
    return mean, var


def settlement_weight(remaining_s: float, window_s: float) -> float:
    """Bir getirinin kapanis degerine KATKI AGIRLIGI, `g(u)`.

    V = (1/W) * integral_a^b X_s ds ve X driftsiz yuruyus. `u` anindaki
    bir sok, V'yi `g(u)` carpaniyla hareket ettirir:

        g(u) = 1                (u < a: pencere henuz acilmamis, sok
                                 pencerenin TAMAMINI ayni kadar tasir)
        g(u) = (b - u) / W      (a <= u <= b: sokun tasiyabildigi pay,
                                 ortalamanin KALAN kismi kadar)
        g(u) = 0                (u > b)

    `remaining_s = b - u`, yani kapanisa kalan sure.

    BU FONKSIYON YUKARIDAKI KAPALI FORMUN KENDISIDIR, ONUN BIR TAKLIDI
    DEGIL. Sabit sigma'da:

        integral_t^b g(u)^2 du = c + W/3,     c = a - t   (t < a icin)

    yani `settlement_moments`in pencere oncesi dalindaki `sigma^2 *
    (c + W/3)` ifadesi. Bag testle zorlanir
    (`test_the_settlement_weight_integrates_to_the_closed_form_variance`):
    agirlik ile kapali form ayrisirsa, bu agirligi kullanan ILERIYE
    donuk sigma referansi kapali formun olcmedigi bir seyi olcer ve
    "sigma fazla kucuk mu" sorusuna baska bir sorunun cevabini verirdi.
    """
    require_finite(remaining_s, "remaining_s")
    require_finite(window_s, "window_s")
    if window_s <= 0:
        raise ValueError(f"TWAP penceresi pozitif olmali: {window_s}")
    if remaining_s <= 0.0:
        return 0.0
    if remaining_s >= window_s:
        return 1.0
    return remaining_s / window_s


def prob_up(
    now: datetime,
    range_end: datetime,
    window_s: float,
    log_spot: float,
    observed_mean_log: float | None,
    sigma: float,
    log_strike: float,
) -> float:
    """Marketin "Up" kapanma olasiligi, 0 ile 1 arasinda.

    Varyans sifirsa sonuc kesindir; esitlik durumu resolution kuralina uyar
    ("greater than or equal" -> Up).
    """
    require_finite(log_strike, "log_strike")
    mean, var = settlement_moments(
        now, range_end, window_s, log_spot, observed_mean_log, sigma
    )
    if var <= 0.0:
        return 1.0 if mean >= log_strike else 0.0
    return float(norm.cdf((mean - log_strike) / sqrt(var)))


def forward_effective_sigma(
    ticks: Sequence[PriceTick],
    at: datetime,
    range_end: datetime,
    window_s: float,
) -> float:
    """ILERIYE donuk ETKIN sigma, **saniye^-0.5** - fiyatlamanin GERCEKTEN
    ihtiyac duydugu sigma.

        sigma_eff^2 = ( sum_i g(u_i)^2 * r_i^2 ) / (c + W/3)

    `g` `twap_digital.settlement_weight` (o modulun varyans yapisinin ta
    kendisi), `u_i` getirinin orta noktasi, `c = (b - at) - W`.

    `realized_sigma` ILE AYNI SORUYU CEVAPLAMAZ VE ONUN YERINI ALMAZ:

        realized_sigma          GERIYE bakar, AGIRLIKSIZ, toplam sureye
                                boler. "Tahminci kendi girdisine ne kadar
                                sadik" sorusunu cevaplar.
        forward_effective_sigma ILERIYE bakar, TWAP AGIRLIGIYLA olcer,
                                `c + W/3`e boler. "Sigma fazla kucuk mu"
                                sorusunun TEK dogru referansi budur.

    Ikisi vol KUMELENMESI varken ayrisir: olculen sentetik kosumda geriye
    donuk referans, ihtiyac duyulani 1.13 - 1.78 kat SISIRIYOR
    (docs/ARASTIRMA_SECIM_YANLILIGI.md, D4). Bu yuzden bu iki sayi tek
    bir alana cokturulemez ve rapor ikisini AYRI satirlarda basar.

    BAKIS-ILERISI: `at`ten SONRAKI tick'leri okur, yani bir FIYATLAMA
    girdisi DEGILDIR ve asla oyle kullanilamaz. Yalnizca KAPANMIS
    marketlerin sonradan olculmesi icindir.

    TEK MARKET ICIN COK GURULTULUDUR (90 saniyelik bir kuadratik
    varyasyon). Yalnizca coklu market MEDYANI/dagilimi raporlanmali;
    market basina hukum verilmemeli.

    Dejenere girdi ValueError'dir: `at`te pencere ZATEN acilmissa (bolen
    baska bir formulden gelir), iki tick'ten az, ters/tekrarli zaman
    damgasi ya da pozitif olmayan fiyat.
    """
    require_aware(at, "at")
    require_aware(range_end, "range_end")
    require_finite(window_s, "window_s")
    # DOGRULAMA SUZMEDEN ONCE. Naive bir zaman damgasi once suzguce
    # girseydi aware/naive karsilastirmasi TypeError firlatirdi ve
    # cagiran "bozuk veri" dalini (`except ValueError`) hic gormezdi.
    for i, tick in enumerate(ticks):
        require_aware(tick.ts, f"ticks[{i}].ts")
        require_finite(tick.price, f"ticks[{i}].price")
        if tick.price <= 0.0:
            raise ValueError(f"ticks[{i}].price pozitif olmali: {tick.price}")
    if window_s <= 0:
        raise ValueError(f"TWAP penceresi pozitif olmali: {window_s}")
    total_s = (range_end - at).total_seconds()
    c_s = total_s - window_s
    if c_s < 0.0:
        # Pencere `at`te ZATEN acik: varyans yapisi d^3/(3W^2)'dir ve
        # asagidaki bolen (c + W/3) YANLIS olurdu. Sessizce yanlis
        # bolmektense durmak dogru - bu referans KARAR ANI icindir.
        raise ValueError(
            f"ileriye donuk referans pencere ACILMADAN once olculur: "
            f"kalan {total_s:.3f}s < pencere {window_s:g}s")
    inside = [t for t in ticks if at <= t.ts <= range_end]
    if len(inside) < 2:
        raise ValueError(
            f"forward_effective_sigma en az iki tick ister, "
            f"{len(inside)} verildi")
    total = 0.0
    for prev, cur in zip(inside, inside[1:], strict=False):
        gap = (cur.ts - prev.ts).total_seconds()
        if gap <= 0.0:
            raise ValueError(
                "tick'ler artan zaman sirasinda ve tekrarsiz olmali: "
                f"{prev.ts} -> {cur.ts}")
        # AGIRLIK ARALIGIN ORTA NOKTASINDA. Uc noktalarindan biri
        # secilseydi tahmin, `g` monoton dustugu icin sistematik olarak
        # bir yone saperdi; orta nokta kurali ikinci mertebeden dogru ve
        # agirligin integralini de bu kural yeniden uretiyor (bkz.
        # `test_the_settlement_weight_integrates_to_the_closed_form_variance`).
        mid_left_s = (range_end - (prev.ts + (cur.ts - prev.ts) / 2)
                      ).total_seconds()
        weight = settlement_weight(mid_left_s, window_s)
        r = log(cur.price) - log(prev.price)
        total += weight * weight * r * r
    tau_s = c_s + window_s / 3.0
    if tau_s <= 0.0:
        raise ValueError(f"bolen pozitif olmali: c + W/3 = {tau_s}")
    return sqrt(total / tau_s)
