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
from datetime import datetime
from math import sqrt

from scipy.stats import norm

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
