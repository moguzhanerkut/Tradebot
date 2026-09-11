"""Ucret modelinin testleri.

Ucret formulu CANLI DOGRULANDI, tahmin degil:

    fee = shares * feeRate * p * (1 - p)

50 sentte tepe yapar, uclarda sifira yaklasir, 0.5 etrafinda simetriktir.
Kripto kategorisinde olculen tavan 100 hisse basina 1.75 dolardir; bundan
`feeRate = 1.75 / (100 * 0.25) = 0.07` cikar. Maker sifir oder.

Beklenen degerler bu dosyada FORMULDEN turetilir, ilk kosumun ciktisindan
degil: yakalanmis bir sabit, kodun ne yaptigini - hatasi dahil - kilitler.
"""
import math

import pytest

from polybot.shadow.fees import (
    FEE_RATES,
    MAKER_REBATE_RATES,
    fee_rate_for,
    maker_fee,
    maker_rebate,
    rebate_rate_for,
    taker_fee,
)


# --------------------------------------------------------- brief'in testleri

def test_fee_peaks_at_fifty_cents():
    r = FEE_RATES["crypto"]
    assert taker_fee(100, 0.50, r) > taker_fee(100, 0.30, r)
    assert taker_fee(100, 0.50, r) > taker_fee(100, 0.70, r)


def test_fee_is_symmetric_around_fifty():
    r = FEE_RATES["crypto"]
    assert taker_fee(100, 0.30, r) == pytest.approx(taker_fee(100, 0.70, r))


def test_crypto_max_is_one_seventy_five_per_hundred_shares():
    """Olculen: kripto kategorisinde 100 hisse basina en fazla 1.75 dolar."""
    assert taker_fee(100, 0.50, FEE_RATES["crypto"]) == pytest.approx(1.75)


def test_fee_approaches_zero_at_extremes():
    """BRIEF'TEKI MUTLAK 0.05 ESIGI OLCUMLE CELISIYOR - esik duzeltildi.

    Brief bu testi `taker_fee(100, 0.01, r) < 0.05` diye yaziyor. Ayni
    brief'in bir ustundeki test tavani 1.75 $ / 100 hisse olarak OLCUYOR ve
    bundan `rate = 1.75 / (100 * 0.25) = 0.07` cikiyor. O oranla p=0.01'deki
    ucret 100 * 0.07 * 0.01 * 0.99 = 0.0693 $ - yani iki test ayni anda
    saglanamaz. `< 0.05` esigini saglayan oran ~0.0505 olurdu ve tavani
    1.26 $'a indirirdi, yani OLCUMU bozardi. Olcum kazanir; brief'in
    0.05'i turetilmemis bir sayidir.

    Yerine konan iddia olcekten bagimsizdir ve "uclarda sifira yaklasir"
    ifadesinin kendisidir: uctaki ucret, tepedekinin yuzde birkaci olmali.
    Tam oran p(1-p) ile verilir: 0.0099 / 0.25 = %3.96.
    """
    r = FEE_RATES["crypto"]
    peak = taker_fee(100, 0.50, r)
    assert taker_fee(100, 0.01, r) == pytest.approx(peak * (0.01 * 0.99) / 0.25)
    assert taker_fee(100, 0.01, r) < 0.05 * peak
    assert taker_fee(100, 0.99, r) < 0.05 * peak


def test_fee_scales_linearly_with_shares():
    r = FEE_RATES["crypto"]
    assert taker_fee(200, 0.5, r) == pytest.approx(2 * taker_fee(100, 0.5, r))


def test_maker_pays_nothing():
    assert maker_fee(1000, 0.5) == 0.0


# ------------------------------------------- mutlak buyukluk (olcek kontrolu)

@pytest.mark.parametrize("shares,price", [
    (100, 0.5), (250, 0.13), (37.5, 0.91), (1, 0.5), (100, 0.0), (100, 1.0),
])
def test_taker_fee_matches_the_closed_form_exactly(shares, price):
    """Sekil testleri bir OLCEK hatasindan gecer; mutlak deger gecmez.

    Beklenen deger burada formulden yeniden kuruluyor - fonksiyonu
    cagirarak degil.
    """
    rate = FEE_RATES["crypto"]
    expected = shares * rate * price * (1.0 - price)
    assert taker_fee(shares, price, rate) == pytest.approx(expected)


def test_crypto_rate_is_the_one_the_measured_cap_implies():
    """1.75 = 100 * rate * 0.25  ->  rate = 0.07. Sabit, olcumden TURETILIR."""
    assert FEE_RATES["crypto"] == pytest.approx(1.75 / (100 * 0.25))


def test_zero_shares_costs_nothing():
    assert taker_fee(0, 0.5, FEE_RATES["crypto"]) == 0.0


# ------------------------------------------------------------------- rebate

def test_maker_rebate_is_twenty_percent_of_collected_taker_fees():
    """Kripto rebate orani %20 - toplanan taker ucretlerinin payi."""
    assert MAKER_REBATE_RATES["crypto"] == pytest.approx(0.20)
    collected = taker_fee(100, 0.5, FEE_RATES["crypto"])   # 1.75
    assert maker_rebate(collected, MAKER_REBATE_RATES["crypto"]) == pytest.approx(0.35)


def test_rebate_of_zero_fees_is_zero():
    assert maker_rebate(0.0, 0.20) == 0.0


# --------------------------------------------------- bilinmeyen kategori LOUD

def test_unknown_category_raises_instead_of_defaulting_to_zero():
    """Bilinmeyen kategoriye sifir ucret vermek, ucretsiz bir piyasa UYDURUR.

    Sessiz sifir en karli gorunen cevaptir ve hicbir sey hata firlatmaz -
    tam olarak bu projenin kapatmak icin var oldugu sekil.
    """
    with pytest.raises(KeyError):
        fee_rate_for("sports")
    with pytest.raises(KeyError):
        rebate_rate_for("sports")
    assert fee_rate_for("crypto") == FEE_RATES["crypto"]
    assert rebate_rate_for("crypto") == MAKER_REBATE_RATES["crypto"]


def test_fee_tables_cannot_be_mutated_by_a_caller():
    """Tablo degistirilebilir olsaydi bir cagiran butun sonuclari sessizce
    yeniden fiyatlandirirdi."""
    with pytest.raises(TypeError):
        FEE_RATES["crypto"] = 0.0        # type: ignore[index]
    with pytest.raises(TypeError):
        MAKER_REBATE_RATES["crypto"] = 0.0   # type: ignore[index]


# ------------------------------------------------------- dejenere girdi LOUD

@pytest.mark.parametrize("price", [-0.01, 1.01, math.nan, math.inf])
def test_price_outside_zero_one_is_an_error(price):
    """Olasilik disi bir fiyat p*(1-p) uzerinden NEGATIF ya da NaN ucret
    uretir; negatif bir ucret PnL'e gelir gibi girer."""
    with pytest.raises(ValueError):
        taker_fee(100, price, FEE_RATES["crypto"])


@pytest.mark.parametrize("shares", [-1.0, math.nan, math.inf])
def test_degenerate_shares_is_an_error(shares):
    with pytest.raises(ValueError):
        taker_fee(shares, 0.5, FEE_RATES["crypto"])


@pytest.mark.parametrize("rate", [-0.01, math.nan, math.inf])
def test_degenerate_fee_rate_is_an_error(rate):
    with pytest.raises(ValueError):
        taker_fee(100, 0.5, rate)


def test_maker_fee_still_validates_its_inputs():
    """Sabit 0.0 dondurmek, girdinin sacma oldugunu GORMEMEK demek degil.

    `maker_fee(-5, 3.0)` sessizce 0.0 donseydi, ayni bozuk emir taker
    tarafinda hata verirken maker tarafinda temiz gorunurdu.
    """
    with pytest.raises(ValueError):
        maker_fee(-5, 0.5)
    with pytest.raises(ValueError):
        maker_fee(100, 3.0)


@pytest.mark.parametrize("rate", [-0.01, 1.01, math.nan])
def test_degenerate_rebate_rate_is_an_error(rate):
    with pytest.raises(ValueError):
        maker_rebate(1.75, rate)


def test_negative_collected_fees_is_an_error():
    """Toplanan ucret negatif olamaz; olsaydi rebate PnL'den DUSERDI."""
    with pytest.raises(ValueError):
        maker_rebate(-1.0, 0.20)
