"""Gorev 7'nin sahiplendigi uc kararin OLCUM sozlesmesi.

Her uc olcum icin de en onemli test ayni: **veri cevabi vermeye
yetmiyorsa olcum bunu SOYLER, sifir dondurmez.** "Fark olculemedi" ile
"fark yok" ayni sayiyla gosterilseydi, en az bilginin oldugu durum en
temiz sonuc gibi okunurdu - bu projede on bir kez bulunan defektin tam
sekli.
"""
import math
from datetime import timedelta

import pytest

from polybot.research.calibration import (
    Candidate,
    ResearchConfig,
    load_research_data,
    observations_for,
)
from polybot.research.proof_gate import GateConfig, run_proof_gate
from polybot.research.diagnostics import (
    MIN_APPROXIMATION_MARKETS,
    STRIKE_DIFFERENCE_TOL,
    MIN_DENSITY_OBSERVATIONS,
    MIN_DENSITY_RANGE,
    MIN_DIFFERING_MARKETS,
    compare_conventions,
    log_price_approximation,
    sigma_vs_density,
    strikes_differ,
)
from tests.research.synthetic import (
    BASE_PRICE,
    MarketPlan,
    build_archive,
    last_range_end,
)


def _config(n, **kwargs) -> ResearchConfig:
    kwargs.setdefault("now", last_range_end(n) + timedelta(seconds=60))
    return ResearchConfig(**kwargs)


def _coin(n, **plan_kwargs):
    return [MarketPlan("coin", "Up" if i % 2 == 0 else "Down", 0.5,
                       **plan_kwargs)
            for i in range(n)]


# =============================== Karar 1: strike konvansiyonu

def test_identical_strikes_are_reported_as_indistinguishable(tmp_path):
    """Iki konvansiyon ayni sayiyi uretiyorsa "ikisi de ayni derecede
    iyi" DENMEZ; veri ayrim yapacak yogunlukta degildir."""
    archive = build_archive(tmp_path, _coin(8))
    try:
        result = compare_conventions(
            load_research_data(archive, _config(8)), _config(8))
    finally:
        archive.close()
    assert result.common_markets == 8
    assert result.differing_markets == 0
    assert "AYIRT EDILEMEZ" in result.verdict
    assert result.max_relative_strike_gap == pytest.approx(0.0)


def test_a_tiny_differing_subset_does_not_crown_a_winner(tmp_path):
    """Acilis penceresi ayrisiyor ama alt kume kucuk: sonuc yine
    "ayirt edilemez" - kucuk bir Brier farki gurultudur."""
    n = 6
    assert n < MIN_DIFFERING_MARKETS
    archive = build_archive(tmp_path, _coin(n))
    # Acilis penceresindeki ILK tick'i kaydir: TWAP ortalamasi degisir,
    # spot (son tick) degismez -> iki konvansiyon ayrisir.
    archive.query(
        "UPDATE prices SET price = price * 1.001 "
        "WHERE CAST(date_part('second', ts) AS INT) = 15 "
        "AND CAST(date_part('minute', ts) AS INT) % 15 = 14")
    try:
        result = compare_conventions(
            load_research_data(archive, _config(n)), _config(n))
    finally:
        archive.close()
    assert result.differing_markets > 0
    assert result.max_relative_strike_gap > 0.0
    assert "AYIRT EDILEMEZ" in result.verdict


def test_one_question_one_tolerance(tmp_path):
    """"Bu iki strike ayri mi?" sorusu TEK yerde cevaplaniyor.

    Kapi raporunun "konvansiyonlarin GERCEKTEN ayristigi market" satiri
    ile Karar 1'in alt kumesi bir zamanlar iki FARKLI tolerans
    kullaniyordu (1e-12 ve 1e-9). BTC fiyatlarinda aradaki bin kat, ayni
    raporun bir yerde "8", baska yerde "0" basmasina yeterdi.
    """
    base = 65536.0
    # Toleransin hemen ALTINDA bir fark: iki tarafta da "ayni".
    assert strikes_differ([base, base * (1.0 + STRIKE_DIFFERENCE_TOL / 10)]) is False
    # Hemen USTUNDE: iki tarafta da "ayri".
    assert strikes_differ([base, base * (1.0 + STRIKE_DIFFERENCE_TOL * 10)]) is True
    assert strikes_differ([base]) is False

    n = 6
    archive = build_archive(tmp_path, _coin(n))
    archive.query(
        "UPDATE prices SET price = price * 1.001 "
        "WHERE CAST(date_part('second', ts) AS INT) = 15 "
        "AND CAST(date_part('minute', ts) AS INT) % 15 = 14")
    config = _config(n)
    try:
        data = load_research_data(archive, config)
        decision = compare_conventions(data, config)
        report = run_proof_gate(archive, GateConfig(research=config), data=data)
    finally:
        archive.close()
    assert report.conventions_differ_on == decision.differing_markets


# =============================== Karar 2: log-fiyat yaklasimi

def test_missing_settlement_window_is_unmeasured_not_zero(tmp_path):
    """Kapanis penceresinde tick yoksa fark SIFIR degil OLCULEMEZDIR.

    TEK MARKET, bilerek: fixture'in marketleri ARDISIKTIR ve bir marketin
    kapanis penceresi bir SONRAKININ acilis tick'lerini icerir (gercekte
    de oyle - feed sureklidir). Burada olculmek istenen sey o degil,
    "hic tick yok" dali.
    """
    archive = build_archive(tmp_path, _coin(1))
    config = _config(1)
    try:
        result = log_price_approximation(
            archive, load_research_data(archive, config), config)
    finally:
        archive.close()
    assert result.measured == 0
    assert result.median_abs_rel_diff is None
    assert result.skipped["window_too_sparse"] == 1
    assert "OLCULEMEDI" in result.verdict


def test_log_price_gap_is_measured_against_the_arithmetic_mean(tmp_path):
    """Fark TURETILIR: iki fiyat icin geometrik/aritmetik ortalama orani."""
    lo, hi = BASE_PRICE * 1.02, BASE_PRICE * 1.03
    expected = math.sqrt(lo * hi) / ((lo + hi) / 2.0) - 1.0
    archive = build_archive(tmp_path, _coin(1, settlement_prices=(lo, hi)))
    config = _config(1)
    try:
        result = log_price_approximation(
            archive, load_research_data(archive, config), config)
    finally:
        archive.close()
    assert result.measured == 1
    assert result.median_abs_rel_diff == pytest.approx(abs(expected), rel=1e-9)
    # Iki tanim da strike'in AYNI tarafinda: yon degismiyor. Ama TEK
    # market "yaklasim ihmal edilebilir" demeye yetmez - fark OLCULUR,
    # hukum VERILMEZ.
    assert result.flips == 0
    assert "OLCULEMEDI" in result.verdict
    assert "n=1" in result.verdict


def test_float_ties_do_not_count_toward_the_reassuring_threshold(tmp_path):
    """OTUZ market, hepsi kayan nokta beraberligi: HUKUM YOK.

    Ilk duzeltme hatayi YANLIS YONE tasimisti: `measured` esigi
    sagladigi icin SIFIR bilgi veren gozlem uzerinde "IHMAL EDILEBILIR"
    basiliyordu. Ayni veri duzeltmeden once yanlis bir ANLAMLI
    bagiriyordu - yanlis alarm arastirilir, yanlis guvence arastirilmaz.
    """
    n = MIN_APPROXIMATION_MARKETS + 2
    archive = build_archive(tmp_path, _coin(n))
    config = _config(n)
    try:
        result = log_price_approximation(
            archive, load_research_data(archive, config), config)
    finally:
        archive.close()
    assert result.measured >= MIN_APPROXIMATION_MARKETS
    assert result.numerically_tied == result.measured
    assert result.informative == 0
    assert result.flips == 0
    # Hukum OLCULEMEDI ile BASLAR; "IHMAL EDILEBILIR" sozu yalnizca
    # "...oldugunu soylemeye yetmez" cumlesinin icinde gecer.
    assert result.verdict.startswith("OLCULEMEDI")
    assert "BILGI VEREN ornek yetersiz" in result.verdict


def test_reassuring_verdict_needs_enough_informative_markets(tmp_path):
    """"Yon hicbirinde degismedi" ancak YETERINCE BILGI VEREN markette
    bakildiysa bir seydir."""
    n = MIN_APPROXIMATION_MARKETS + 2
    lo, hi = BASE_PRICE * 1.02, BASE_PRICE * 1.03
    archive = build_archive(tmp_path, _coin(n, settlement_prices=(lo, hi)))
    config = _config(n)
    try:
        result = log_price_approximation(
            archive, load_research_data(archive, config), config)
    finally:
        archive.close()
    assert result.numerically_tied == 0
    assert result.informative >= MIN_APPROXIMATION_MARKETS
    assert result.flips == 0
    assert "IHMAL EDILEBILIR" in result.verdict
    assert f"n={result.measured}" in result.verdict


def test_float_noise_is_not_reported_as_a_direction_flip(tmp_path):
    """`exp(mean(ln p))` ile `mean(p)` arasindaki ULP farki YON DEGISIMI
    DEGILDIR ve ayri sayilir."""
    n = 4
    archive = build_archive(tmp_path, _coin(n))
    config = _config(n)
    try:
        result = log_price_approximation(
            archive, load_research_data(archive, config), config)
    finally:
        archive.close()
    assert result.flips == 0
    assert result.numerically_tied == result.measured > 0
    assert result.informative == 0
    assert "sayisal olarak ayni" in result.verdict


def test_a_direction_flip_is_reported_as_significant(tmp_path):
    """Strike TAM iki ortalamanin arasindaysa yaklasim kapanis yonunu
    degistirir - ve o zaman "ihmal edilebilir" demek yanlistir."""
    lo, hi = BASE_PRICE * 0.99, BASE_PRICE * 1.01
    assert math.sqrt(lo * hi) < BASE_PRICE <= (lo + hi) / 2.0
    archive = build_archive(tmp_path, _coin(1, settlement_prices=(lo, hi)))
    config = _config(1)
    try:
        result = log_price_approximation(
            archive, load_research_data(archive, config), config)
    finally:
        archive.close()
    # Tek market bile olsa "ANLAMLI" SUSTURULMAZ: bir gercek yon
    # degisimi, yaklasimin bir marketi ters cevirebildiginin kanitidir.
    assert result.flips == 1
    assert result.numerically_tied == 0
    assert "ANLAMLI" in result.verdict
    assert "n=1" in result.verdict


# =============================== Karar 3: sigma vs besleme yogunlugu

def _observations(archive, config):
    data = load_research_data(archive, config)
    obs = observations_for(
        data, Candidate(config.conventions[0], config.vol_halflife_s), config)
    return data, obs.observations


def test_constant_density_reports_undefined_not_zero_correlation(tmp_path):
    """Sabit bir seride sira korelasyonu TANIMSIZDIR. 0.0 yazmak
    "iliski yok" demek olurdu - olculmemis bir iyi haber."""
    assert MIN_DENSITY_OBSERVATIONS >= 30
    config = _config(8)
    archive = build_archive(tmp_path, _coin(8))
    try:
        data, observations = _observations(archive, config)
        result = sigma_vs_density(data, observations, config)
    finally:
        archive.close()
    assert result.spearman_ewma is None
    assert "OLCULEMEDI" in result.verdict


def _density_plans(count, steps):
    return [MarketPlan("coin", "Up" if i % 2 == 0 else "Down", 0.5,
                       vol_tick_step_s=steps[i % len(steps)])
            for i in range(count)]


def test_small_sample_is_unmeasured_even_with_a_wide_density_range(tmp_path):
    """9 katlik bir yogunluk araligi bile 12 gozlemle HUKUM VERMEZ.

    Karar 1 ayni dosyada 30 marketin altinda kazanan ilan etmiyor; Karar
    3'un daha gevsek olmasi icin bir sebep yok. rho tanimli cikar ama 12
    noktada isareti gurultudur.
    """
    config = _config(12)
    archive = build_archive(tmp_path, _density_plans(12, (2, 4, 10, 20)))
    try:
        data, observations = _observations(archive, config)
        result = sigma_vs_density(data, observations, config)
    finally:
        archive.close()
    assert "OLCULEMEDI" in result.verdict
    assert "12" in result.verdict


def test_narrow_density_range_is_unmeasured_not_a_warning(tmp_path):
    """Ornek yeterli ama YOGUNLUK ARALIGI dar: hukum yok.

    `SIGMA_SPREAD_TOL = 1.05` 9 katlik bir aralikta kalibre edildi. %18'lik
    bir aralikta "kovalar arasi 2.7x" dort adet iki-noktali ortancanin
    orani demektir - gurultu. Canli kosumda tam bu oldu ve DIKKAT hukmu
    ornegini tasimadan rapordan disari cikti.
    """
    config = _config(32)
    archive = build_archive(tmp_path, _density_plans(32, (10, 12)))
    try:
        data, observations = _observations(archive, config)
        result = sigma_vs_density(data, observations, config)
    finally:
        archive.close()
    assert result.density_range is not None
    assert result.density_range < MIN_DENSITY_RANGE
    assert "OLCULEMEDI" in result.verdict
    assert "yogunluk araligi cok dar" in result.verdict


def test_every_verdict_carries_its_sample_size_and_density_range(tmp_path):
    """Hukum ALINTILANABILIR bir cumledir; kayitsiz seyahat etmemeli.

    Canli kosumda DIKKAT hukmu bir ozete oldugu gibi kopyalandi ve
    yaninda ne n ne aralik vardi. Her dalin metni ikisini de tasimali.
    """
    for count, steps in ((12, (2, 4, 10, 20)), (32, (10, 12)),
                         (32, (2, 4, 10, 20))):
        config = _config(count)
        archive = build_archive(tmp_path / f"a{count}_{len(steps)}",
                                _density_plans(count, steps))
        try:
            data, observations = _observations(archive, config)
            result = sigma_vs_density(data, observations, config)
        finally:
            archive.close()
        assert f"n={count}" in result.verdict, result.verdict
        assert "tick/s" in result.verdict, result.verdict
        assert "x aralik" in result.verdict, result.verdict


def test_raw_tick_garch_bends_with_feed_density_but_ewma_does_not(tmp_path):
    """Gorev 5'in R1'i olculur.

    Fixture GERCEK volatiliteyi sabit tutar (salinim genligi adimin kare
    koku ile olceklenir) ve yalnizca AKIS HIZINI degistirir. Bu kurguda:
      - `EwmaVolModel` (sure agirlikli) sigma'yi degistirmemeli,
      - ham duzensiz tick'lerle `garch11_sigma` ise yogunlukla TERS
        iliskili cikmali - yani akis hizlandikca "daha emin" gorunmeli.

    Ornek, hukum esiklerinin (>= 30 gozlem, >= 2x aralik) UZERINDE.
    """
    plans = _density_plans(32, (2, 4, 10, 20))
    config = _config(len(plans))
    archive = build_archive(tmp_path, plans)
    try:
        data, observations = _observations(archive, config)
        result = sigma_vs_density(data, observations, config)
    finally:
        archive.close()
    assert result.observations == len(plans)
    assert result.spearman_garch_raw is not None
    assert result.spearman_garch_raw < -0.9, result.describe()
    assert result.sigma_spread_garch_raw > 2.0, result.describe()
    # EWMA'nin SIRALAMASI yogunlukla degisebilir; onemli olan BUYUKLUK.
    # Sira korelasyonu tek basina raporlansaydi ihmal edilebilir bir
    # sapma "sigma tamamen yogunluga bagli" diye okunurdu.
    assert result.sigma_spread_ewma == pytest.approx(1.0, abs=0.01), \
        result.describe()
    assert "TUZAK GERCEK VE KAPALI" in result.verdict
