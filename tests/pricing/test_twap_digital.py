import math
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from polybot.core.types import PriceTick
from polybot.pricing.twap_digital import settlement_moments, prob_up

T1 = datetime(2026, 9, 11, 12, 0, 0, tzinfo=timezone.utc)
W = 60.0
SIG = 0.0002          # saniye^-0.5 cinsinden; ~%1.5 gunluk vol


def _at(seconds_before_end):
    return T1 - timedelta(seconds=seconds_before_end)


def test_before_window_mean_is_spot():
    e, v = settlement_moments(_at(300), T1, W, log_spot=11.0,
                              observed_mean_log=None, sigma=SIG)
    assert e == pytest.approx(11.0)


def test_before_window_variance_matches_closed_form():
    """t < a icin Var = sigma^2 * (c + W/3), c = (T1-W) - t."""
    t = _at(300)
    c = 300.0 - W                      # pencere acilisina kalan
    _, v = settlement_moments(t, T1, W, 11.0, None, SIG)
    assert v == pytest.approx(SIG**2 * (c + W / 3.0))


def test_variance_shrinks_as_expiry_approaches():
    _, far = settlement_moments(_at(300), T1, W, 11.0, None, SIG)
    _, near = settlement_moments(_at(90), T1, W, 11.0, None, SIG)
    assert near < far


def test_inside_window_blends_observed_and_expected():
    """Pencerenin yarisi gecmis: E[V] gozlenen ile spot'un ortalamasi."""
    t = _at(30)                        # 60sn pencerenin 30sn'si gecti
    e, _ = settlement_moments(t, T1, W, log_spot=11.0,
                              observed_mean_log=10.0, sigma=SIG)
    assert e == pytest.approx((10.0 * 30.0 + 11.0 * 30.0) / 60.0)


def test_inside_window_variance_is_cubic_in_remaining():
    t = _at(30)
    d = 30.0
    _, v = settlement_moments(t, T1, W, 11.0, 10.0, SIG)
    assert v == pytest.approx(SIG**2 * d**3 / (3.0 * W**2))


def test_at_expiry_variance_is_zero():
    e, v = settlement_moments(T1, T1, W, 11.0, 10.5, SIG)
    assert v == 0.0
    assert e == pytest.approx(10.5)    # tamamen gozlenen


def test_prob_is_one_when_settled_above_strike():
    p = prob_up(T1, T1, W, log_spot=11.0, observed_mean_log=10.5,
                sigma=SIG, log_strike=10.0)
    assert p == 1.0


def test_prob_is_zero_when_settled_below_strike():
    p = prob_up(T1, T1, W, 11.0, 10.5, SIG, log_strike=11.0)
    assert p == 0.0


def test_prob_is_half_at_the_money_before_window():
    p = prob_up(_at(300), T1, W, log_spot=11.0, observed_mean_log=None,
                sigma=SIG, log_strike=11.0)
    assert p == pytest.approx(0.5)


def test_prob_rises_with_spot():
    args = dict(now=_at(300), range_end=T1, window_s=W,
                observed_mean_log=None, sigma=SIG, log_strike=11.0)
    assert prob_up(log_spot=11.01, **args) > prob_up(log_spot=11.0, **args)


def test_prob_is_bounded():
    for spot in (5.0, 11.0, 20.0):
        p = prob_up(_at(120), T1, W, spot, None, SIG, 11.0)
        assert 0.0 <= p <= 1.0


def test_zero_sigma_is_deterministic():
    """Volatilite sifirsa sonuc spot'un strike'a gore konumudur."""
    assert prob_up(_at(120), T1, W, 11.5, None, 0.0, 11.0) == 1.0
    assert prob_up(_at(120), T1, W, 10.5, None, 0.0, 11.0) == 0.0


def test_negative_sigma_raises():
    with pytest.raises(ValueError):
        settlement_moments(_at(120), T1, W, 11.0, None, -1.0)


def test_window_longer_than_range_raises():
    with pytest.raises(ValueError):
        settlement_moments(_at(30), T1, window_s=0.0,
                           log_spot=11.0, observed_mean_log=None, sigma=SIG)


def test_missing_observed_mean_inside_window_raises():
    """Pencere basladiysa gozlenen ortalama ZORUNLU - None ile devam etmek
    sessizce yanlis fiyat uretir."""
    with pytest.raises(ValueError):
        settlement_moments(_at(30), T1, W, 11.0, observed_mean_log=None, sigma=SIG)


# --- Brief'in otesinde eklenen sinir testleri -------------------------------

def test_variance_branches_agree_at_window_open():
    """d = W aninda iki dal da sigma^2*W/3 vermeli.

    Pencere acilis aninda "henuz acilmadi" dali c = 0 ile sigma^2*W/3 verir;
    "icerideyim" dali d = W ile sigma^2*W^3/(3W^2) = sigma^2*W/3 verir. Bu
    surekliligin bozulmasi kubik terimde cebir hatasi demektir.
    """
    _, at_open = settlement_moments(_at(W), T1, W, 11.0, None, SIG)
    assert at_open == pytest.approx(SIG**2 * W / 3.0)

    # Pencerenin ic tarafindan epsilon kadar icerde: ayni degere yakinsamali
    _, just_inside = settlement_moments(_at(W - 1e-6), T1, W, 11.0, 11.0, SIG)
    assert just_inside == pytest.approx(SIG**2 * W / 3.0, rel=1e-5)
    assert just_inside < at_open          # varyans monoton azaliyor


def test_mean_is_continuous_at_window_open():
    """Pencere acilirken gozlenen kismin agirligi sifirdir; E[V] = spot."""
    e_open, _ = settlement_moments(_at(W), T1, W, 11.0, None, SIG)
    e_inside, _ = settlement_moments(_at(W - 1e-6), T1, W, 11.0,
                                     observed_mean_log=10.0, sigma=SIG)
    assert e_open == pytest.approx(11.0)
    assert e_inside == pytest.approx(11.0, abs=1e-6)


def test_variance_is_exactly_zero_at_expiry_no_epsilon():
    """d = 0'da varyans tam sifir, olasilik tam 0 ya da 1 - clamp yok."""
    _, v = settlement_moments(T1, T1, W, 11.0, 10.5, SIG)
    assert v == 0.0
    assert prob_up(T1, T1, W, 11.0, 10.5, SIG, 10.5) == 1.0   # esitlik "Up"
    assert prob_up(T1, T1, W, 11.0, 10.5, SIG, 10.5000001) == 0.0


def test_after_expiry_is_settled():
    """Pencere kapandiktan sonra da deger tamamen gozlenendir."""
    e, v = settlement_moments(T1 + timedelta(seconds=5), T1, W, 11.0, 10.5, SIG)
    assert (e, v) == (10.5, 0.0)


def test_settled_without_observed_mean_raises():
    """Kapanmis pencerede gozlem yoksa spot'a dusmek yerine hata."""
    with pytest.raises(ValueError):
        settlement_moments(T1, T1, W, 11.0, observed_mean_log=None, sigma=SIG)


def test_variance_collapses_cubically_in_final_seconds():
    """Kalan sure yariya inince varyans sekizde bire iner - tezin ta kendisi."""
    _, v10 = settlement_moments(_at(10), T1, W, 11.0, 10.0, SIG)
    _, v5 = settlement_moments(_at(5), T1, W, 11.0, 10.0, SIG)
    assert v5 == pytest.approx(v10 / 8.0)


def test_prob_moves_toward_certainty_as_window_drains():
    """Ayni sapmada, kalan sure azaldikca olasilik 1'e yaklasir."""
    # Gozlenen kisim strike'in uzerinde; spot da uzerinde.
    p_far = prob_up(_at(50), T1, W, 11.001, 11.001, SIG, log_strike=11.0)
    p_near = prob_up(_at(5), T1, W, 11.001, 11.001, SIG, log_strike=11.0)
    assert p_near > p_far
    assert p_near > 0.99


def test_sigma_scales_uncertainty_not_direction():
    """Sigma buyudukce at-the-money olasilik 0.5'te kalir, yayilim artar."""
    p_lo = prob_up(_at(120), T1, W, 11.001, None, SIG, 11.0)
    p_hi = prob_up(_at(120), T1, W, 11.001, None, 10.0 * SIG, 11.0)
    assert p_lo > p_hi > 0.5
    assert prob_up(_at(120), T1, W, 11.0, None, 10.0 * SIG, 11.0) == pytest.approx(0.5)


def test_negative_window_raises():
    with pytest.raises(ValueError):
        settlement_moments(_at(30), T1, -60.0, 11.0, None, SIG)


def test_zero_sigma_before_window_gives_zero_variance():
    e, v = settlement_moments(_at(300), T1, W, 11.0, None, 0.0)
    assert (e, v) == (11.0, 0.0)


# --- Mutlak buyukluk: kapali formdan bagimsiz turetim (fix turu 1) ----------
#
# Oransal testler (v(5) == v(10)/8) OLCEKTEN BAGIMSIZDIR: d^3/(3W^2) icin de
# d^3/(3W^3) icin de gecerlidir. W ussu yanlis yazilirsa tum committed testler
# yesil kalir ama varyansin mutlak buyuklugu 60 kat sapar - ve bu projenin
# edge'i varyansin SEKLI degil, BUYUKLUGUDUR. Asagidaki testler beklenen degeri
# kovaryans cekirdeginden yeniden turetir; hicbir sabit disaridan yapistirilmaz.

def _variance_by_covariance_quadrature(sigma, window_s, tau_lo, tau_hi, n=800):
    """V = (1/W) * integral X_s ds icin Var, kovaryans integralinden.

    Cov(X_u, X_v) = sigma^2 * min(u - t, v - t) (suruklenmesiz rastgele yuruyus,
    t "simdi"). tau = s - t degiskeninde:

        Var[V] = (1/W^2) * integral integral Cov dtau_s dtau_u

    Iki katli orta-nokta kuadraturu; min() yalnizca kosegende kirildigi icin
    kosegen disi hucrelerde kural kesin, toplam bagil hata ~1e-6.
    Bu, twap_digital'in kapali formunu HIC KULLANMADAN hesaplanir.
    """
    edges = np.linspace(tau_lo, tau_hi, n + 1)
    tau = 0.5 * (edges[:-1] + edges[1:])
    step = (tau_hi - tau_lo) / n
    cov = sigma * sigma * np.minimum(tau[:, None], tau[None, :])
    return float(cov.sum() * step * step / (window_s * window_s))


def test_variance_magnitude_before_window_matches_covariance_integral():
    """Pencere acilmadan once: ortalama [t+c, t+c+W] araligi uzerinde alinir."""
    for seconds_before_end in (300.0, 90.0, 60.0):
        c = seconds_before_end - W
        _, got = settlement_moments(_at(seconds_before_end), T1, W, 11.0, None, SIG)
        want = _variance_by_covariance_quadrature(SIG, W, c, c + W)
        assert got == pytest.approx(want, rel=1e-5)


def test_variance_magnitude_inside_window_matches_covariance_integral():
    """Pencere icinde: yalnizca kalan [t, t+d] parcasi rastgeledir."""
    for d in (5.0, 30.0, 59.0):
        _, got = settlement_moments(_at(d), T1, W, 11.0, 10.0, SIG)
        want = _variance_by_covariance_quadrature(SIG, W, 0.0, d)
        assert got == pytest.approx(want, rel=1e-5)


def test_variance_magnitude_at_window_boundary_from_both_branches():
    """d = W'de iki dal da ayni MUTLAK sayiyi vermeli - kuadratur hakem."""
    want = _variance_by_covariance_quadrature(SIG, W, 0.0, W)
    _, from_pre = settlement_moments(_at(W), T1, W, 11.0, None, SIG)
    _, from_inside = settlement_moments(_at(W - 1e-6), T1, W, 11.0, 11.0, SIG)
    assert from_pre == pytest.approx(want, rel=1e-5)
    assert from_inside == pytest.approx(want, rel=1e-5)


def test_variance_scales_with_the_square_of_the_window():
    """W ussunu pinler: ayni d, iki farkli W - oran kapali formdan degil,
    kuadraturdan gelir."""
    d = 20.0
    for window in (30.0, 60.0):
        _, got = settlement_moments(_at(d), T1, window, 11.0, 10.0, SIG)
        want = _variance_by_covariance_quadrature(SIG, window, 0.0, d)
        assert got == pytest.approx(want, rel=1e-5)


# --- Bozuk girdi her zaman ValueError (fix turu 4 ve 5) ---------------------

def test_nan_sigma_raises():
    """`NaN < 0` False'tur; NaN sigma dogrulamadan gecip NaN fiyat uretirdi."""
    with pytest.raises(ValueError):
        settlement_moments(_at(120), T1, W, 11.0, None, float("nan"))
    with pytest.raises(ValueError):
        prob_up(_at(120), T1, W, 11.0, None, float("nan"), 11.0)


def test_nan_or_infinite_inputs_raise():
    nan = float("nan")
    with pytest.raises(ValueError):
        settlement_moments(_at(120), T1, nan, 11.0, None, SIG)
    with pytest.raises(ValueError):
        settlement_moments(_at(120), T1, W, nan, None, SIG)
    with pytest.raises(ValueError):
        settlement_moments(_at(30), T1, W, 11.0, nan, SIG)
    with pytest.raises(ValueError):
        prob_up(_at(120), T1, W, 11.0, None, SIG, nan)
    with pytest.raises(ValueError):
        settlement_moments(_at(120), T1, W, 11.0, None, float("inf"))


def test_naive_datetime_raises_value_error_not_type_error():
    """Cagiran bozuk marketi `except ValueError` ile atlayabilmeli; naive
    datetime'in TypeError firlatmasi o yolu calismaz hale getirirdi."""
    naive_end = datetime(2026, 9, 11, 12, 0, 0)
    naive_now = datetime(2026, 9, 11, 11, 55, 0)
    with pytest.raises(ValueError):
        settlement_moments(naive_now, T1, W, 11.0, None, SIG)
    with pytest.raises(ValueError):
        settlement_moments(_at(300), naive_end, W, 11.0, None, SIG)
    with pytest.raises(ValueError):
        prob_up(naive_now, naive_end, W, 11.0, None, SIG, 11.0)


# --- ILERIYE donuk etkin sigma'nin AGIRLIK FONKSIYONU --------------------
#
# Agirlik bu modulun varyans yapisinin TA KENDISIDIR. Ayri bir dosyada
# elle yeniden yazilsaydi iki yer birbirinden sessizce ayrilabilir ve
# "ileriye donuk referans" kapali formun olcmedigi bir seyi olcerdi.

def test_the_settlement_weight_is_one_before_the_window_and_ramps_inside():
    from polybot.pricing.twap_digital import settlement_weight
    assert settlement_weight(W + 1.0, W) == 1.0     # pencere acilmamis
    assert settlement_weight(W, W) == 1.0           # tam acilis
    assert settlement_weight(W / 2.0, W) == pytest.approx(0.5)
    assert settlement_weight(0.0, W) == 0.0         # kapanis ani
    assert settlement_weight(-5.0, W) == 0.0        # kapanistan sonra


def test_the_settlement_weight_integrates_to_the_closed_form_variance():
    """int_t^b g(u)^2 du == c + W/3.

    BU BAG SINANMAK ZORUNDA. Ileriye donuk etkin sigma, gerceklesmis
    kareler toplamini bu integrale BOLEREK sigma'ya donuyor; agirlik
    fonksiyonu ile kapali form ayrisirsa oran, "sigma fazla kucuk mu"
    sorusunun cevabi gibi gorunen ama BASKA bir seyi olcen bir sayi
    olurdu.
    """
    from polybot.pricing.twap_digital import settlement_weight
    for c in (0.0, 30.0, 120.0, 840.0):
        steps = 400_000
        total_s = c + W
        acc = 0.0
        for i in range(steps):
            # Orta nokta kurali: ayni yaklasim `forward_effective_sigma`
            # icinde de kullaniliyor.
            u_left = total_s * (1.0 - (i + 0.5) / steps)
            acc += settlement_weight(u_left, W) ** 2 * (total_s / steps)
        assert acc == pytest.approx(c + W / 3.0, rel=1e-6)


def test_the_settlement_weight_rejects_a_nonpositive_window():
    from polybot.pricing.twap_digital import settlement_weight
    with pytest.raises(ValueError):
        settlement_weight(10.0, 0.0)
    with pytest.raises(ValueError):
        settlement_weight(float("nan"), W)


# =====================================================================
#  ILERIYE donuk ETKIN sigma - "sigma fazla kucuk mu"nun DOGRU REFERANSI
# =====================================================================
#
# `realized_sigma` GERIYE bakar ve AGIRLIKSIZDIR. Fiyatlamanin ihtiyaci
# olan sigma ise karar aniyla kapanis arasindaki, TWAP agirligiyla
# olculmus sigma'dir. Vol KUMELENMESI varken ikisi ayrisir: olculen
# sentetik kosumda geriye donuk referans, ihtiyac duyulani 1.13 - 1.78
# kat SISIRIYOR (docs/ARASTIRMA_SECIM_YANLILIGI.md, D4). Iki fonksiyon
# AYRI SORULARI cevaplar ve tek sayiya cokturulemezler.

_FWD_T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _walk_ticks(start, count, step_s, sigma, seed=7):
    """Sabit sigma'li (saniye^-0.5) driftsiz log-yuruyus tick'leri."""
    rng = np.random.default_rng(seed)
    price = 65536.0
    out = [PriceTick(start, "s", "btcusdt", price)]
    for i in range(1, count):
        price *= math.exp(sigma * math.sqrt(step_s) * rng.standard_normal())
        out.append(PriceTick(start + timedelta(seconds=i * step_s),
                             "s", "btcusdt", price))
    return out


def test_forward_effective_sigma_recovers_a_constant_sigma():
    """SABIT volda ileriye donuk etkin sigma, gercek sigma'yi verir.

    MUTLAK BUYUKLUK TESTI: sekil testi bir olcek hatasini yakalamaz.
    Tek pencere gurultulu oldugu icin cok sayida bagimsiz pencerenin
    ORTALAMASI aliniyor - tek market icin bu tahmin ZATEN gurultuludur
    ve bu, referansin market basina degil MEDYAN olarak raporlanma
    sebebidir.
    """
    from polybot.pricing.twap_digital import forward_effective_sigma
    sigma = 1e-4
    window_s, lead_s, c_s = 60.0, 30.0, 30.0
    acc = []
    for seed in range(400):
        at = _FWD_T0
        range_end = at + timedelta(seconds=c_s + window_s)
        ticks = _walk_ticks(at, int(c_s + window_s) + 1, 1.0, sigma, seed)
        acc.append(forward_effective_sigma(ticks, at, range_end, window_s))
    # sigma_eff^2 tarafsiz; sigma_eff'in KARESININ ortalamasi sinanir.
    mean_var = sum(v * v for v in acc) / len(acc)
    assert math.sqrt(mean_var) == pytest.approx(sigma, rel=0.05)
    assert lead_s == 30.0   # karar ani pencereden 30 s once (belge)


def test_forward_effective_sigma_discounts_moves_inside_the_twap_window():
    """Pencere ICINDEKI bir hareket, pencere ONCESINDEKI ayni hareketten
    DAHA AZ sayar - agirlik (b-u)/W ile sifira iner.

    Bu, `realized_sigma` ile arasindaki TEK yapisal farktir ve olcumun
    tamami buna dayanir.
    """
    from polybot.pricing.twap_digital import forward_effective_sigma
    window_s = 60.0
    at = _FWD_T0
    range_end = at + timedelta(seconds=90)

    def series(jump_at_s):
        out = []
        for i in range(91):
            price = 65536.0 * (1.01 if i >= jump_at_s else 1.0)
            out.append(PriceTick(at + timedelta(seconds=i), "s", "btcusdt",
                                 price))
        return out

    early = forward_effective_sigma(series(10), at, range_end, window_s)
    late = forward_effective_sigma(series(85), at, range_end, window_s)
    assert early > late > 0.0


def test_forward_effective_sigma_refuses_a_window_that_already_opened():
    """Bu referans KARAR ANI icindir: pencere acildiktan sonra varyans
    yapisi degisir (d^3/(3W^2)) ve ayni bolen YANLIS olur. Sessizce
    yanlis bolmektense ValueError."""
    from polybot.pricing.twap_digital import forward_effective_sigma
    at = _FWD_T0
    range_end = at + timedelta(seconds=30)     # pencere (60 s) coktan acik
    ticks = _walk_ticks(at, 31, 1.0, 1e-4)
    with pytest.raises(ValueError):
        forward_effective_sigma(ticks, at, range_end, 60.0)


def test_forward_effective_sigma_refuses_degenerate_input():
    from polybot.pricing.twap_digital import forward_effective_sigma
    at = _FWD_T0
    range_end = at + timedelta(seconds=90)
    with pytest.raises(ValueError):
        forward_effective_sigma([], at, range_end, 60.0)
    one = [PriceTick(at, "s", "btcusdt", 65536.0)]
    with pytest.raises(ValueError):
        forward_effective_sigma(one, at, range_end, 60.0)
    naive = [PriceTick(datetime(2026, 1, 1), "s", "btcusdt", 65536.0),
             PriceTick(datetime(2026, 1, 1, 0, 0, 1), "s", "btcusdt", 65537.0)]
    with pytest.raises(ValueError):
        forward_effective_sigma(naive, at, range_end, 60.0)


def test_forward_effective_sigma_is_not_the_backward_realized_sigma():
    """IKI FONKSIYON, IKI SORU. Ayni tick'ler uzerinde bile ayni sayiyi
    VERMEZLER: biri agirliksiz ve toplam sureye boler, oteki TWAP
    agirligiyla `c + W/3`e boler."""
    from polybot.pricing.twap_digital import forward_effective_sigma
    from polybot.pricing.vol import realized_sigma
    at = _FWD_T0
    range_end = at + timedelta(seconds=90)
    ticks = _walk_ticks(at, 91, 1.0, 1e-4, seed=3)
    assert forward_effective_sigma(ticks, at, range_end, 60.0) \
        != realized_sigma(ticks)
