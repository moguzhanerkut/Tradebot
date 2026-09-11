"""Kalibrasyon olculerinin sozlesmesi.

Uc is:

1. BRIER SKORU BILINEN SINIR DEGERLERINDE DOGRU. Mukemmel tahmin 0, tam
   ters tahmin 1, her seye 0.5 demek 0.25. Bu uc sayi testin ICINDE
   turetilir; bir kosumun ciktisindan okunmaz.

2. BOS KOVA DUSURULMEZ. Guvenilirlik egrisinde veri OLMAYAN bir aralik,
   modelin oraya hic tahmin uretmedigini soyleyen tek isarettir. Kovayi
   listeden atmak o bilgiyi yok eder ve egri "her yerde iyi" gorunur.

3. OLCULEMEYEN SEY SAYI DONDURMEZ. Bos kovanin gozlenen orani 0.0 DEGIL
   None'dir; 0.0 "orada hic Up cikmadi" demek olurdu.
"""
import math

import pytest

from polybot.research.calibration import brier_score, reliability_curve


# ----------------------------------------------------------------- brier

def test_perfect_prediction_scores_zero():
    assert brier_score([1.0, 0.0, 1.0], [1, 0, 1]) == pytest.approx(0.0)


def test_worst_prediction_scores_one():
    assert brier_score([0.0, 1.0], [1, 0]) == pytest.approx(1.0)


def test_always_half_scores_quarter():
    assert brier_score([0.5] * 8, [1, 0, 1, 0, 1, 0, 1, 0]) == pytest.approx(0.25)


def test_empty_input_raises():
    with pytest.raises(ValueError):
        brier_score([], [])


def test_length_mismatch_raises():
    with pytest.raises(ValueError):
        brier_score([0.5], [1, 0])


def test_probability_outside_unit_interval_raises():
    """1.2'lik bir "olasilik" Brier'i kucultmez, BUYUTUR - yani sessizce
    kotu gorunur ve kimse girdinin bozuk oldugunu anlamaz."""
    with pytest.raises(ValueError):
        brier_score([1.2], [1])


def test_nan_probability_raises():
    """NaN her karsilastirmada False dondugu icin araligi gecerdi ve
    skor NaN olurdu; NaN < market_brier de False'tur, yani kapi
    "model kaybetti" der - dogru sebep degil."""
    with pytest.raises(ValueError):
        brier_score([math.nan], [1])


def test_outcome_must_be_zero_or_one():
    with pytest.raises(ValueError):
        brier_score([0.5], [2])


# ------------------------------------------------------------ guvenilirlik

def test_reliability_bins_a_well_calibrated_model():
    probs = [0.1] * 100 + [0.9] * 100
    outcomes = [1] * 10 + [0] * 90 + [1] * 90 + [0] * 10
    bins = reliability_curve(probs, outcomes, bins=10)
    low = next(b for b in bins if b.lower <= 0.1 < b.upper)
    assert low.observed_rate == pytest.approx(0.10, abs=0.01)
    high = next(b for b in bins if b.lower <= 0.9 < b.upper)
    assert high.observed_rate == pytest.approx(0.90, abs=0.01)


def test_empty_bins_are_reported_not_dropped():
    bins = reliability_curve([0.5] * 10, [1] * 5 + [0] * 5, bins=10)
    assert len(bins) == 10
    assert any(b.count == 0 for b in bins)


def test_empty_bin_has_no_rate_rather_than_zero():
    bins = reliability_curve([0.5] * 10, [1] * 5 + [0] * 5, bins=10)
    empty = [b for b in bins if b.count == 0]
    assert empty
    assert all(b.observed_rate is None and b.mean_prob is None for b in empty)


def test_bins_cover_the_unit_interval_without_gaps():
    bins = reliability_curve([0.5] * 2, [1, 0], bins=4)
    assert [b.lower for b in bins] == [0.0, 0.25, 0.5, 0.75]
    assert [b.upper for b in bins] == [0.25, 0.5, 0.75, 1.0]


def test_probability_of_exactly_one_lands_in_the_last_bin():
    """1.0 son kovanin USTUNDE degil ICINDE olmali; disarida kalsaydi
    kesin tahminler egriden sessizce dusurdu."""
    bins = reliability_curve([1.0], [1], bins=10)
    assert sum(b.count for b in bins) == 1
    assert bins[-1].count == 1


def test_reliability_rejects_non_positive_bin_count():
    with pytest.raises(ValueError):
        reliability_curve([0.5], [1], bins=0)
