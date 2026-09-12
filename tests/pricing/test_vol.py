"""Volatilite modellerinin testleri.

Bu dosyanin en onemli isi BIRIM kontrolu. `sigma` saniye^-0.5 disinda bir
birimde donerse `settlement_moments` sessizce yanlis fiyat uretir; hicbir
sey hata firlatmaz. Bu yuzden her model icin iki tur test var:

1. Sekil testleri (pozitif mi, sonlu mu, yakin veriye daha cok agirlik
   veriyor mu) - bunlar tek basina bir OLCEK hatasini yakalamaz.
2. MUTLAK BUYUKLUK testleri - dogru cevabi elle turetilmis kurgular.
   Bir onceki turun dersi: `v(5) == v(10)/8` her varyansi 60 kat bozan bir
   mutasyondan gecmisti; yalnizca bagimsiz turetilmis mutlak deger yakaladi.
"""
import math
import pathlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from polybot.core.types import PriceTick
from polybot.pricing.vol import (
    EwmaVolModel,
    IntradayProfile,
    VolModel,
    ewma_sigma,
    garch11_sigma,
    realized_sigma,
)

# ---------------------------------------------------------------- EWMA


def test_ewma_of_constant_prices_is_zero():
    assert ewma_sigma([10.0] * 50, halflife_s=60.0, dt_s=1.0) == pytest.approx(0.0)


def test_ewma_recovers_known_volatility():
    """Bilinen sigma ile uretilen seriden yaklasik ayni sigma cikmali."""
    rng = np.random.default_rng(0)
    true_sigma = 0.0003                      # saniye^-0.5
    steps = rng.normal(0.0, true_sigma, 20_000)
    logs = 11.0 + np.cumsum(steps)
    got = ewma_sigma(logs.tolist(), halflife_s=3600.0, dt_s=1.0)
    assert got == pytest.approx(true_sigma, rel=0.15)


def test_ewma_unit_is_per_sqrt_second():
    """dt 4 kat buyurse sigma yariya inmeli - ayni fiyat serisi, farkli ornekleme."""
    rng = np.random.default_rng(1)
    logs = (11.0 + np.cumsum(rng.normal(0, 0.001, 5000))).tolist()
    s1 = ewma_sigma(logs, halflife_s=3600.0, dt_s=1.0)
    s4 = ewma_sigma(logs, halflife_s=3600.0, dt_s=4.0)
    assert s4 == pytest.approx(s1 / 2.0, rel=0.01)


def test_ewma_weights_recent_data_more():
    calm_then_wild = [11.0] * 200 + [11.0 + 0.01 * i for i in range(50)]
    wild_then_calm = [11.0 + 0.01 * i for i in range(50)] + [11.5] * 200
    assert ewma_sigma(calm_then_wild, 60.0, 1.0) > ewma_sigma(wild_then_calm, 60.0, 1.0)


def test_ewma_needs_two_points():
    with pytest.raises(ValueError):
        ewma_sigma([11.0], 60.0, 1.0)


def test_ewma_absolute_value_matches_hand_computed_weights():
    """Elle hesaplanmis tek bir deger: hem agirliklandirmayi hem olcegi pinler.

    Log fiyatlar [0, 0.01, 0.03] -> farklar [0.01, 0.02].
    halflife_s = dt_s = 1 -> adim basina lambda = 0.5.
    Agirliklar (eskiden yeniye) [0.5, 1.0]:
        var = (0.5*1e-4 + 1.0*4e-4) / 1.5 = 3.0e-4
        sigma = sqrt(3.0e-4 / 1.0) = 0.017320508075688773
    """
    got = ewma_sigma([0.0, 0.01, 0.03], halflife_s=1.0, dt_s=1.0)
    assert got == pytest.approx(math.sqrt(3.0e-4), rel=1e-12)


def test_ewma_constant_step_series_pins_scale_without_weights():
    """Her adim ayni buyuklukteyse agirliklar sadeleser; cevap tam bilinir.

    Farklarin hepsi 0.002 ise agirlikli ortalama karesi tam 0.002^2'dir,
    yani sigma = 0.002 / sqrt(dt_s). Herhangi bir olcek hatasi (60 kat da
    olsa) burada dogrudan gorunur.
    """
    logs = [5.0 + 0.002 * i for i in range(120)]
    assert ewma_sigma(logs, halflife_s=30.0, dt_s=1.0) == pytest.approx(0.002, rel=1e-12)
    assert ewma_sigma(logs, halflife_s=30.0, dt_s=4.0) == pytest.approx(0.001, rel=1e-12)
    assert ewma_sigma(logs, halflife_s=30.0, dt_s=0.25) == pytest.approx(0.004, rel=1e-12)


def test_ewma_halflife_really_halves_weight_after_halflife_seconds():
    """halflife_s saniye onceki gozlem tam yari agirlikta olmali.

    dt_s = 2, halflife_s = 10 -> 10 saniye = 5 adim geride olan gozlemin
    agirligi 0.5 olmali, yani adim basina lambda = 0.5**(2/10).
    Iki gozlem: agirliklar [lam, 1]; farklar [0, x] ve [x, 0] kurgulariyla
    oran dogrudan olculur.
    """
    lam = 0.5 ** (2.0 / 10.0)
    x = 0.01
    recent = ewma_sigma([0.0, 0.0, x], halflife_s=10.0, dt_s=2.0)
    old = ewma_sigma([0.0, x, x], halflife_s=10.0, dt_s=2.0)
    # var_recent = x^2 / (1+lam), var_old = lam*x^2 / (1+lam)
    assert (old / recent) ** 2 == pytest.approx(lam, rel=1e-12)
    assert recent == pytest.approx(math.sqrt(x * x / (1.0 + lam) / 2.0), rel=1e-12)


@pytest.mark.parametrize(
    "logs, halflife_s, dt_s",
    [
        ([0.0, float("nan")], 60.0, 1.0),
        ([0.0, float("inf")], 60.0, 1.0),
        ([0.0, 0.01], 0.0, 1.0),
        ([0.0, 0.01], -60.0, 1.0),
        ([0.0, 0.01], float("nan"), 1.0),
        ([0.0, 0.01], 60.0, 0.0),
        ([0.0, 0.01], 60.0, -1.0),
        ([0.0, 0.01], 60.0, float("nan")),
        ([], 60.0, 1.0),
    ],
)
def test_ewma_rejects_degenerate_input(logs, halflife_s, dt_s):
    """Dejenere girdi ValueError olmali - NaN sigma sessizce NaN fiyat yapar."""
    with pytest.raises(ValueError):
        ewma_sigma(logs, halflife_s, dt_s)


# --------------------------------------------------------------- GARCH


def test_garch_is_positive_and_finite():
    rng = np.random.default_rng(2)
    rets = rng.normal(0, 0.0005, 2000).tolist()
    s = garch11_sigma(rets, omega=1e-10, alpha=0.1, beta=0.85)
    assert s > 0 and math.isfinite(s)


def test_garch_rejects_nonstationary_parameters():
    """alpha + beta >= 1 ise varyans patlar; sessizce devam etmek yanlis."""
    with pytest.raises(ValueError):
        garch11_sigma([0.001] * 10, omega=1e-10, alpha=0.5, beta=0.6)


def test_garch_absolute_value_matches_fixed_point():
    """Sabit getiri serisinde filtre bilinen sabit noktaya yakinsar.

    r_t = r sabitse h_t = omega + alpha*r^2 + beta*h_{t-1} rekursiyonunun
    sabit noktasi h* = (omega + alpha*r^2) / (1 - beta)'dir. 500 adimda
    beta^500 ~ 1e-35, yani cevap makine hassasiyetinde bilinir - tohumdan
    ve baslangic degerinden bagimsiz bir MUTLAK buyukluk pini.
    """
    r, omega, alpha, beta = 0.001, 1e-8, 0.1, 0.85
    expected = math.sqrt((omega + alpha * r * r) / (1.0 - beta))
    got = garch11_sigma([r] * 500, omega=omega, alpha=alpha, beta=beta)
    assert got == pytest.approx(expected, rel=1e-12)
    assert got == pytest.approx(8.563488385776752e-4, rel=1e-12)


def test_garch_unit_is_per_sqrt_second():
    """dt_s 4 kat buyurse sigma yariya inmeli; getiriler ayni."""
    rets = [0.001, -0.002, 0.0015, -0.0005] * 50
    s1 = garch11_sigma(rets, omega=1e-9, alpha=0.1, beta=0.85, dt_s=1.0)
    s4 = garch11_sigma(rets, omega=1e-9, alpha=0.1, beta=0.85, dt_s=4.0)
    assert s4 == pytest.approx(s1 / 2.0, rel=1e-12)


def test_garch_recovers_known_volatility():
    """Uzun vadeli seviyesi dogru ayarlanmis filtre gercek sigma'yi bulmali.

    Tek bir yol filtrelenmis anlik varyanstir ve dalgalanir; 200 bagimsiz
    seriden medyan alinarak tohum sansi ortadan kaldirilir.
    """
    true_sigma = 0.0005
    alpha, beta = 0.05, 0.90
    omega = (1.0 - alpha - beta) * true_sigma ** 2
    rng = np.random.default_rng(7)
    got = [
        garch11_sigma(
            rng.normal(0.0, true_sigma, 250).tolist(),
            omega=omega,
            alpha=alpha,
            beta=beta,
        )
        for _ in range(200)
    ]
    assert float(np.median(got)) == pytest.approx(true_sigma, rel=0.10)


@pytest.mark.parametrize(
    "rets, omega, alpha, beta",
    [
        ([], 1e-10, 0.1, 0.85),                      # bos seri
        ([0.001, float("nan")], 1e-10, 0.1, 0.85),   # NaN getiri
        ([0.001], 0.0, 0.1, 0.85),                   # omega pozitif olmali
        ([0.001], -1e-10, 0.1, 0.85),
        ([0.001], float("nan"), 0.1, 0.85),
        ([0.001], 1e-10, -0.1, 0.85),                # negatif alpha
        ([0.001], 1e-10, 0.1, -0.85),                # negatif beta
        ([0.001], 1e-10, 0.1, float("nan")),
        ([0.001], 1e-10, 1.0, 0.0),                  # alpha + beta == 1
    ],
)
def test_garch_rejects_degenerate_input(rets, omega, alpha, beta):
    with pytest.raises(ValueError):
        garch11_sigma(rets, omega=omega, alpha=alpha, beta=beta)


# ---------------------------------------------------------- Intraday


def test_intraday_profile_flat_when_all_hours_equal():
    p = IntradayProfile.fit([(h, 0.001) for h in range(24) for _ in range(5)])
    assert p.multiplier_at(3) == pytest.approx(1.0)
    assert p.multiplier_at(15) == pytest.approx(1.0)


def test_intraday_profile_detects_a_busy_hour():
    samples = [(h, 0.001) for h in range(24) for _ in range(5)]
    samples += [(14, 0.004)] * 5
    p = IntradayProfile.fit(samples)
    assert p.multiplier_at(14) > 1.0
    assert p.multiplier_at(2) < p.multiplier_at(14)


def test_intraday_profile_unseen_hour_is_neutral():
    p = IntradayProfile.fit([(9, 0.001)] * 5)
    assert p.multiplier_at(23) == pytest.approx(1.0)


def test_intraday_multiplier_absolute_value_is_hand_computable():
    """Carpan = saatin ortalamasi / gorulen saatlerin ortalamalarinin ortalamasi.

    Saat 14: (0.001*5 + 0.004*5)/10 = 0.0025, diger 23 saat 0.001.
    Genel taban = (23*0.001 + 0.0025)/24 = 0.00106250
    -> carpan(14) = 0.0025/0.0010625 = 2.352941176470588
    -> carpan(2)  = 0.001/0.0010625 = 0.9411764705882353
    """
    samples = [(h, 0.001) for h in range(24) for _ in range(5)]
    samples += [(14, 0.004)] * 5
    p = IntradayProfile.fit(samples)
    assert p.multiplier_at(14) == pytest.approx(0.0025 / 0.0010625, rel=1e-12)
    assert p.multiplier_at(2) == pytest.approx(0.001 / 0.0010625, rel=1e-12)


def test_intraday_baseline_is_not_biased_by_sample_counts():
    """Bir saatte cok gozlem olmasi tabani kaydirmamali.

    Saatlerin ortalamalarinin ortalamasi alinir; havuzlanmis ortalama
    alinsaydi 1000 gozlemli sakin saat tabani asagi ceker ve butun
    carpanlar sisirdi.
    """
    samples = [(0, 0.001)] * 1000 + [(1, 0.003)] * 2
    p = IntradayProfile.fit(samples)
    base = (0.001 + 0.003) / 2.0
    assert p.multiplier_at(0) == pytest.approx(0.001 / base, rel=1e-12)
    assert p.multiplier_at(1) == pytest.approx(0.003 / base, rel=1e-12)


def test_intraday_sigma_at_scales_base_sigma_and_keeps_unit():
    """sigma_at carpan uygular; birim base_sigma'nin birimidir (saniye^-0.5)."""
    samples = [(h, 0.001) for h in range(24) for _ in range(5)]
    samples += [(14, 0.004)] * 5
    p = IntradayProfile.fit(samples)
    ts = datetime(2026, 9, 11, 14, 30, tzinfo=timezone.utc)
    base = 3e-4
    assert p.sigma_at(ts, base) == pytest.approx(base * p.multiplier_at(14), rel=1e-12)
    quiet = datetime(2026, 9, 11, 2, 30, tzinfo=timezone.utc)
    assert p.sigma_at(quiet, base) < p.sigma_at(ts, base)


def test_intraday_sigma_at_rejects_naive_datetime():
    """Naive datetime'in 'saati' yerel saattir; profil yanlis saate bakar."""
    p = IntradayProfile.fit([(h, 0.001) for h in range(24)])
    with pytest.raises(ValueError):
        p.sigma_at(datetime(2026, 9, 11, 14, 30), 3e-4)


@pytest.mark.parametrize(
    "samples",
    [
        [],                          # hic gozlem yok
        [(24, 0.001)],               # gecersiz saat
        [(-1, 0.001)],
        [(9, float("nan"))],
        [(9, float("inf"))],
        [(9, -0.001)],               # negatif volatilite
        [(9, 0.0)] * 5,              # taban sifir -> carpan tanimsiz
    ],
)
def test_intraday_fit_rejects_degenerate_input(samples):
    with pytest.raises(ValueError):
        IntradayProfile.fit(samples)


@pytest.mark.parametrize("base", [float("nan"), float("inf"), -1e-4])
def test_intraday_sigma_at_rejects_bad_base_sigma(base):
    p = IntradayProfile.fit([(h, 0.001) for h in range(24)])
    with pytest.raises(ValueError):
        p.sigma_at(datetime(2026, 9, 11, 14, 30, tzinfo=timezone.utc), base)


# --------------------------------------------------------- VolModel


def _ticks(gaps_s, log_steps, start_log=11.0):
    """Verilen bosluk ve log-adim dizisinden PriceTick listesi uretir."""
    t = datetime(2026, 9, 11, 12, 0, tzinfo=timezone.utc)
    x = start_log
    out = [PriceTick(ts=t, source="test", symbol="btcusdt", price=math.exp(x))]
    for gap, step in zip(gaps_s, log_steps, strict=True):
        t = t + timedelta(seconds=gap)
        x += step
        out.append(PriceTick(ts=t, source="test", symbol="btcusdt", price=math.exp(x)))
    return out


def test_ewma_vol_model_satisfies_protocol():
    assert isinstance(EwmaVolModel(halflife_s=300.0), VolModel)


def test_vol_model_absolute_value_on_uniform_ticks():
    """Esit araliklarda esit adim: cevap agirliklardan bagimsiz ve tam bilinir.

    Her 2 saniyede log fiyat 0.002 artiyorsa saniye basi varyans katkisi
    her adimda 0.002^2/2, yani sigma = 0.002/sqrt(2).
    """
    ticks = _ticks([2.0] * 60, [0.002] * 60)
    model = EwmaVolModel(halflife_s=60.0)
    now = ticks[-1].ts
    assert model.estimate(ticks, now) == pytest.approx(0.002 / math.sqrt(2.0), rel=1e-9)


def test_vol_model_normalises_by_actual_gap_not_tick_count():
    """Duzensiz tick'lerde her adim saniyeye bolunmeli.

    Bosluklar 1s/4s, adimlar 0.001/0.002: iki adimin da saniye basi katkisi
    tam 1e-6'dir, yani agirliklar ne olursa olsun sigma = 0.001 cikmali.
    Gap'e bolmeyi unutan bir uygulama sqrt(agirlikli ort{1e-6, 4e-6}) verir.

    NE PINLEMEZ: katkilar esit kuruldugu icin bu test sure agirliklandirmasi
    ile tick-sayisi agirliklandirmasini AYIRT EDEMEZ - ikisi de ayni sayiyi
    verir. Onu asagidaki patlama testi yapar.
    """
    gaps = [1.0, 4.0] * 40
    steps = [0.001, 0.002] * 40
    ticks = _ticks(gaps, steps)
    model = EwmaVolModel(halflife_s=120.0)
    assert model.estimate(ticks, ticks[-1].ts) == pytest.approx(0.001, rel=1e-9)


def test_vol_model_weights_each_gap_by_its_duration_not_by_tick_count():
    """Patlama sirasinda sigma piyasa degil FEED hizlandigi icin buyumemeli.

    Kurgu: once tek bir sakin 20 saniyelik bosluk (r = 4e-4), sonra 400
    tick'lik bir patlama (bosluk 0.01 s, r = 5e-5). Patlama tick'lerinin
    saniye basi katkisi 2.5e-7, sakin boslugunkinden (8e-9) otuz kat
    buyuktur - cunku o kisa araliklarda r^2 gercek hareketi degil alis-satis
    sicramasini olcer.

    DOGRU CEVAP (bagimsiz turetim, Fraction aritmetigiyle dogrulandi):
    zaman agirlikli gerceklesmis varyansin gecen sureye bolumu,

        sum r^2 = 400*(5e-5)^2 + (4e-4)^2 = 1.0e-6 + 1.6e-7 = 1.16e-6
        sum gap = 400*0.01 + 20            = 4 + 20          = 24 s
        sigma   = sqrt(1.16e-6 / 24)       = 2.1984843263788e-4

    YANLIS CEVAP: her cifti yalnizca yasiyla agirliklamak (tick sayisi kadar
    oy) 401 terimin ortalamasini alir ve 4.99396e-4 verir - 2.27 KAT yuksek.
    Yari omur (86400 s) toplam acikligin (24 s) cok uzerinde secildi ki yas
    agirliklari 1'e cok yakin kalsin; boylece beklenen deger yukaridaki
    kapali formdan okunur, uygulamanin agirliklari tekrarlanmadan.
    """
    n_burst = 400
    gaps = [20.0] + [0.01] * n_burst
    steps = [4e-4] + [5e-5] * n_burst
    ticks = _ticks(gaps, steps)
    got = EwmaVolModel(halflife_s=86400.0).estimate(ticks, ticks[-1].ts)

    time_weighted = math.sqrt(1.16e-6 / 24.0)      # dogru
    count_weighted = math.sqrt((n_burst * 2.5e-7 + 8e-9) / (n_burst + 1))
    assert count_weighted == pytest.approx(4.9939614408621e-4, rel=1e-9)
    assert count_weighted / time_weighted > 2.2    # iki sema gercekten ayrisiyor

    assert got == pytest.approx(time_weighted, rel=1e-4)
    assert got == pytest.approx(2.1984843263788e-4, rel=1e-4)


def test_vol_model_is_invariant_to_consistent_subdivision():
    """Ayni sureyi daha ince ornekleme tahmini degistirmemeli.

    8 saniyelik tek bir 0.0016'lik hareket, difuzyonla tutarli bicimde 8
    esit parcaya bolundugunde her adim 0.0016/sqrt(8) olur; gerceklesmis
    varyans (2.56e-6) ve gecen sure (8 s) korunur, yani sigma degismez.
    Olcugu sey budur: tahmin AKISIN ne siklikta ornek verdigine degil,
    piyasanin ne kadar oynadigina baglidir.

    Not: bu kurguda iki agirliklandirma semasi da ayni cevabi verir - burada
    pinlenen sey difuzyon olceklemesi (sqrt(n)), agirliklandirma degil.
    Semalari ayiran test yukaridaki patlama testidir.
    """
    move = 0.0016
    coarse_ticks = _ticks([8.0], [move])
    fine_ticks = _ticks([1.0] * 8, [move / math.sqrt(8.0)] * 8)
    model = EwmaVolModel(halflife_s=86400.0)
    expected = math.sqrt(move * move / 8.0)          # sum r^2 / sum gap
    coarse = model.estimate(coarse_ticks, coarse_ticks[-1].ts)
    fine = model.estimate(fine_ticks, fine_ticks[-1].ts)
    assert coarse == pytest.approx(expected, rel=1e-9)
    assert fine == pytest.approx(expected, rel=1e-6)


def test_vol_model_recovers_known_sigma_from_random_walk():
    rng = np.random.default_rng(11)
    true_sigma = 4e-4
    n = 6000
    gaps = [1.0] * n
    steps = rng.normal(0.0, true_sigma, n).tolist()   # dt = 1 s
    ticks = _ticks(gaps, steps)
    model = EwmaVolModel(halflife_s=3600.0)
    assert model.estimate(ticks, ticks[-1].ts) == pytest.approx(true_sigma, rel=0.15)


def test_vol_model_output_is_per_sqrt_second_under_time_rescaling():
    """Ayni log-adimlar 4 kat genis bosluklara yayilirsa sigma yariya inmeli."""
    steps = [0.001, -0.002, 0.0015, -0.0005] * 30
    fast = _ticks([1.0] * len(steps), steps)
    slow = _ticks([4.0] * len(steps), steps)
    # Yari omur de ayni oranda olceklenir ki agirliklar birebir ayni kalsin.
    s_fast = EwmaVolModel(halflife_s=60.0).estimate(fast, fast[-1].ts)
    s_slow = EwmaVolModel(halflife_s=240.0).estimate(slow, slow[-1].ts)
    assert s_slow == pytest.approx(s_fast / 2.0, rel=1e-9)


def test_vol_model_weights_recent_ticks_more():
    calm_then_wild = _ticks([1.0] * 200, [0.0] * 150 + [0.002] * 50)
    wild_then_calm = _ticks([1.0] * 200, [0.002] * 50 + [0.0] * 150)
    model = EwmaVolModel(halflife_s=30.0)
    hot = model.estimate(calm_then_wild, calm_then_wild[-1].ts)
    cold = model.estimate(wild_then_calm, wild_then_calm[-1].ts)
    assert hot > cold


def test_vol_model_decays_with_staleness():
    """`now` tick'lerden uzaklastikca tahmin degismez ama eskilik gorunur.

    Ayni tick'ler icin `now` ileri alindiginda agirliklar topluca olceklenir;
    normalize edildigi icin sonuc AYNI kalmalidir - yoksa sadece beklemek
    sigma'yi degistirirdi.
    """
    ticks = _ticks([1.0] * 100, [0.001] * 100)
    model = EwmaVolModel(halflife_s=30.0)
    a = model.estimate(ticks, ticks[-1].ts)
    b = model.estimate(ticks, ticks[-1].ts + timedelta(seconds=600))
    assert b == pytest.approx(a, rel=1e-12)


def test_vol_model_needs_two_ticks():
    ticks = _ticks([1.0], [0.001])
    model = EwmaVolModel(halflife_s=30.0)
    with pytest.raises(ValueError):
        model.estimate(ticks[:1], ticks[0].ts)


def test_vol_model_rejects_naive_now():
    ticks = _ticks([1.0] * 3, [0.001] * 3)
    with pytest.raises(ValueError):
        EwmaVolModel(halflife_s=30.0).estimate(ticks, datetime(2026, 9, 11, 12, 1))


def test_vol_model_rejects_out_of_order_or_duplicate_timestamps():
    ticks = _ticks([1.0, 1.0], [0.001, 0.001])
    dup = [ticks[0], ticks[0], ticks[1]]
    with pytest.raises(ValueError):
        EwmaVolModel(halflife_s=30.0).estimate(dup, ticks[-1].ts)
    reversed_ticks = [ticks[2], ticks[1], ticks[0]]
    with pytest.raises(ValueError):
        EwmaVolModel(halflife_s=30.0).estimate(reversed_ticks, ticks[-1].ts)


def test_vol_model_rejects_nonpositive_price():
    ticks = _ticks([1.0], [0.001])
    bad = [PriceTick(ts=ticks[0].ts, source="t", symbol="s", price=0.0), ticks[1]]
    with pytest.raises(ValueError):
        EwmaVolModel(halflife_s=30.0).estimate(bad, ticks[-1].ts)


def test_vol_model_rejects_now_before_last_tick():
    """Saat geriye giderse agirliklar 1'i asar; sessiz devam etmek yanlis."""
    ticks = _ticks([1.0] * 3, [0.001] * 3)
    with pytest.raises(ValueError):
        EwmaVolModel(halflife_s=30.0).estimate(ticks, ticks[0].ts)


@pytest.mark.parametrize("halflife_s", [0.0, -1.0, float("nan"), float("inf")])
def test_vol_model_rejects_bad_halflife(halflife_s):
    with pytest.raises(ValueError):
        EwmaVolModel(halflife_s=halflife_s)


# ------------------------------------------------- birim entegrasyonu


def test_all_three_models_feed_prob_up_in_the_same_unit():
    """Ucu de ayni birimde: fiyatlama cekirdegine verildiginde makul cikmali.

    Gunluk ~%2 oynaklik -> saniye basi sigma ~ 0.02/sqrt(86400) ~ 6.8e-5.
    Uc modelin de bu buyukluk mertebesinde kalmasi, birim hatasinin (gun^-0.5
    ya da tick^-0.5) sessizce gecmedigini gosterir.
    """
    from polybot.pricing.twap_digital import prob_up

    rng = np.random.default_rng(3)
    true_sigma = 6.8e-5
    n = 4000
    steps = rng.normal(0.0, true_sigma, n)
    logs = (11.0 + np.cumsum(steps)).tolist()

    s_ewma = ewma_sigma(logs, halflife_s=1800.0, dt_s=1.0)
    s_garch = garch11_sigma(
        np.diff(logs).tolist(),
        omega=(1 - 0.05 - 0.9) * true_sigma ** 2,
        alpha=0.05,
        beta=0.90,
    )
    ticks = _ticks([1.0] * (n - 1), np.diff(logs).tolist(), start_log=logs[0])
    s_model = EwmaVolModel(halflife_s=1800.0).estimate(ticks, ticks[-1].ts)

    for name, s in (("ewma", s_ewma), ("garch", s_garch), ("model", s_model)):
        assert s == pytest.approx(true_sigma, rel=0.30), name

    # ATM fiyat POZITIF HER sigma icin tam 0.5'tir (simetri), yani bu
    # kontrol OLCEK hakkinda hicbir sey pinlemez - sifir olmayan bir sigma'nin
    # ucuncu dala (var <= 0 -> sert 0/1) dusmedigini gosterir, o kadar.
    now = datetime(2026, 9, 11, 12, 0, tzinfo=timezone.utc)
    for s in (s_ewma, s_garch, s_model):
        p = prob_up(
            now=now,
            range_end=now + timedelta(seconds=900),
            window_s=60.0,
            log_spot=11.0,
            observed_mean_log=None,
            sigma=s,
            log_strike=11.0,
        )
        assert p == pytest.approx(0.5, abs=1e-12)

    # OLCEGI PINLEYEN YARI BU. Strike spot'un %0.1 uzerinde; beklenen
    # olasilik `math.erfc` ile bagimsiz hesaplanir (scipy'den ve
    # uygulamadan bagimsiz), gercek sigma ile:
    #     Var = sigma^2 * (c + W/3) = sigma^2 * (840 + 20)
    #     P   = Phi(-0.001/sqrt(Var)) = 0.5*erfc(0.001/(sqrt(Var)*sqrt(2)))
    # Tahmin edilen sigma gercekten %0.24 sapar, yani olasilik 4.2e-4 kayar.
    # abs=0.005 esigi bunun 12 katidir ama sigma'da +-%3.4'ten buyuk bir
    # olcek hatasini reddeder - onceki 0.15..0.45 bandi 3.5 KATA kadar
    # hataya izin veriyordu.
    sd_true = true_sigma * math.sqrt(840.0 + 20.0)
    expected_otm = 0.5 * math.erfc(0.001 / (sd_true * math.sqrt(2.0)))
    assert expected_otm == pytest.approx(0.3080214503580049, rel=1e-12)
    p_otm = prob_up(
        now=now,
        range_end=now + timedelta(seconds=900),
        window_s=60.0,
        log_spot=11.0,
        observed_mean_log=None,
        sigma=s_ewma,
        log_strike=11.0 + 0.001,
    )
    assert p_otm == pytest.approx(expected_otm, abs=0.005)


def test_intraday_accepts_numpy_hours_but_rejects_float_and_bool():
    """Kalibrasyon verisi numpy'dan gelir; float saat sessizce yuvarlanmamali."""
    p = IntradayProfile.fit([(np.int64(9), 0.002), (np.int64(10), 0.001)])
    assert p.multiplier_at(np.int64(9)) == pytest.approx(p.multiplier_at(9), rel=1e-12)
    with pytest.raises(ValueError):
        p.multiplier_at(9.7)
    with pytest.raises(ValueError):
        p.multiplier_at(True)
    with pytest.raises(ValueError):
        IntradayProfile.fit([(9.0, 0.001)])


def test_intraday_sigma_at_allows_zero_base_sigma():
    """sigma = 0 hareketsiz seride gecerli cevaptir; settlement_moments de kabul eder."""
    p = IntradayProfile.fit([(h, 0.001) for h in range(24)])
    ts = datetime(2026, 9, 11, 14, 30, tzinfo=timezone.utc)
    assert p.sigma_at(ts, 0.0) == 0.0


def test_intraday_sigma_at_uses_utc_hour_not_local_offset():
    """Ayni an, farkli zaman diliminde ayni kovaya dusmeli."""
    samples = [(h, 0.001) for h in range(24) for _ in range(5)]
    samples += [(14, 0.004)] * 5
    p = IntradayProfile.fit(samples)
    utc_ts = datetime(2026, 9, 11, 14, 30, tzinfo=timezone.utc)
    shifted = utc_ts.astimezone(timezone(timedelta(hours=3)))   # yerel saat 17:30
    assert shifted.hour == 17
    assert p.sigma_at(shifted, 3e-4) == pytest.approx(p.sigma_at(utc_ts, 3e-4), rel=1e-12)


def test_vol_module_does_not_depend_on_scipy():
    """Tek scipy kullanicisi twap_digital.norm.cdf; bu modul saf math/stdlib.

    Kaynak metninde "scipy" aramak iki yonden yanlisti: gecerken gecen bir
    Turkce yorum testi sebepsiz kirardi, ve DOLAYLI bir import (scipy'yi
    kendisi cekiyor olan bir modulu import etmek) hic gorulmezdi. Bunun
    yerine temiz bir yorumlayicida GERCEK modul uzayina bakiliyor; bu
    dosyayi ayni oturumda import eden twap_digital scipy'yi zaten yukledigi
    icin alt surec sart.
    """
    probe = (
        "import sys; import polybot.pricing.vol; "
        "print(sorted(m for m in sys.modules "
        "if m == 'scipy' or m.startswith('scipy.')))"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        cwd=str(pathlib.Path(__file__).resolve().parents[2]),
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]", done.stdout


def test_intraday_profile_is_really_immutable_and_hashable():
    """`frozen=True` yalnizca alani kilitler; altindaki dict'i kilitlemez.

    Salt okunur gorunum olmadan profil "dondurulmus" gorunup icerigi
    disaridan degistirilebilirdi. Uretilen __hash__ de dict alani yuzunden
    TypeError firlatirdi.
    """
    p = IntradayProfile.fit([(h, 0.001 * (h + 1)) for h in range(24)])
    with pytest.raises(TypeError):
        p.multipliers[3] = 99.0            # type: ignore[index]
    same = IntradayProfile.fit([(h, 0.001 * (h + 1)) for h in range(24)])
    assert p == same
    assert hash(p) == hash(same)
    assert len({p, same}) == 1


def test_ewma_model_declares_it_handles_irregular_ticks():
    """Yetenek BEYANI sinifin kendisinde olmali, taniyan tarafta degil.

    `fair_value._accepts_irregular_ticks` beyansiz modeli
    `reason=vol_model_unmarked` ile reddeder. `EwmaVolModel` duzensiz
    araliklari GERCEKTEN tuketir (sure-agirlikli), ama beyani sinifta
    olmadigi surece kontrol onu ADIYLA tanimak zorunda kalir - yani
    modelin yetenegi degil ISMI gecerli kilar. Beyan burada durursa
    isim-tabanli yedek dusurulebilir.

    Beyan bir dataclass ALANI OLMAMALI: alan olsaydi `EwmaVolModel(60.0)`
    ikinci bir konumsal argumana izin verir ve cagiran onu `False` yapip
    yetenegi sessizce geri alabilirdi.
    """
    assert EwmaVolModel.handles_irregular_ticks is True
    assert EwmaVolModel(halflife_s=60.0).handles_irregular_ticks is True
    assert "handles_irregular_ticks" not in EwmaVolModel.__dataclass_fields__


# ------------------------------------------- gerceklesmis sigma (referans)


def _tick(offset_s: float, price: float) -> PriceTick:
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return PriceTick(base + timedelta(seconds=offset_s), "rtds", "btcusdt",
                     price)


def test_realized_sigma_is_in_per_root_second_units():
    """Sabit adim ve sabit |r| ile sonuc TAM sqrt(r^2/dt).

    Birim sozlesmesi bu dosyanin her modelinde ayri ayri sinaniyor;
    referans tahminci de ayni sozlesmeye tabi, yoksa oran (sigma /
    gerceklesmis) bir birim hatasini gizlerdi.
    """
    r = 1e-4
    dt = 5.0
    prices = [100.0 * math.exp(r * (i % 2)) for i in range(41)]
    ticks = [_tick(i * dt, p) for i, p in enumerate(prices)]
    assert realized_sigma(ticks) == pytest.approx(math.sqrt(r * r / dt),
                                                 rel=1e-9)


def test_realized_sigma_is_the_infinite_halflife_limit_of_the_ewma_model():
    """Referans, EWMA'nin AGIRLIKSIZ hali - baska bir tahminci DEGIL.

    Ikisi arasindaki oran bu yuzden tam olarak AGIRLIKLANDIRMA SECIMINI
    olcer; farkli bir tahminci secilseydi oran, olcmek istedigimiz sey
    yerine iki modelin farkini gosterirdi.
    """
    rng = np.random.default_rng(7)
    price = 100.0
    ticks = [_tick(0.0, price)]
    t = 0.0
    for _ in range(200):
        t += float(rng.uniform(0.2, 4.0))
        price *= math.exp(float(rng.normal(0.0, 1e-4)))
        ticks.append(_tick(t, price))
    now = ticks[-1].ts
    limit = EwmaVolModel(halflife_s=1e12).estimate(ticks, now)
    assert realized_sigma(ticks) == pytest.approx(limit, rel=1e-9)


def test_realized_sigma_refuses_a_window_it_cannot_measure():
    """Tek tick'ten "gerceklesmis volatilite 0" demek, olculmemis bir seyi
    olculmus gibi gostermek olurdu."""
    with pytest.raises(ValueError):
        realized_sigma([_tick(0.0, 100.0)])
