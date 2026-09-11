"""Fair value servisinin testleri - arsivden fiyata giden koprunun sozlesmesi.

Bu dosyanin iki isi var:

1. MUTLAK DOGRULUK. Beklenen olasilik testin ICINDE, brief'teki kapali
   formdan bagimsiz olarak turetilir - ilk kosumun ciktisindan DEGIL.
   Bir onceki turun dersi: olcek-bagimsiz bir test 60 kat hatadan gecti.

2. EKSIK GIRDININ GORULMESI. `compute_fair_value` eksik girdide `None`
   dondurmek ZORUNDA ve sebebini loglamak zorunda. Sessizce uydurulmus bir
   fiyat bu projenin en kotu hata sinifidir: kalibrasyon onu gercek bir
   gozlem sanar. Bu yuzden her `None` dalinin ayri bir testi ve her testin
   `reason=` etiketi uzerinde bir iddiasi var.
"""
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pytest
from scipy.stats import norm

from polybot.core.clock import twap_progress
from polybot.core.types import Market, PriceTick
from polybot.pricing.conventions import StrikeConvention, strike_from_ticks
from polybot.pricing.fair_value import (
    FairValue,
    FairValueInputs,
    compute_fair_value,
    observed_mean_log_from_ticks,
)
from polybot.pricing.vol import EwmaVolModel
from polybot.store.writer import Archive

T0 = datetime(2026, 9, 11, 12, 0, 0, tzinfo=timezone.utc)
HORIZON_S = 900
WINDOW_S = 60
SYMBOL = "btcusdt"
SOURCE = "polymarket_rtds"

LOGGER = "polybot.pricing.fair_value"


# ----------------------------------------------------------------- kurulum

def _market(twap_window_s: int = WINDOW_S, horizon_s: int = HORIZON_S,
            asset: str = "btc") -> Market:
    return Market(
        market_id="m1",
        slug="btc-updown-15m-1789152300",
        asset=asset,
        horizon_s=horizon_s,
        range_start=T0,
        range_end=T0 + timedelta(seconds=horizon_s),
        twap_window_s=twap_window_s,
        token_up="tok_up",
        token_down="tok_down",
        twap_lookback_s=twap_window_s,
        resolution_source="https://data.chain.link/streams/btc-usd-twap-60s-streams",
    )


def _ticks(pairs, symbol: str = SYMBOL) -> list[PriceTick]:
    """(T0'a gore saniye, fiyat) ciftlerinden tick listesi."""
    return [PriceTick(T0 + timedelta(seconds=s), SOURCE, symbol, float(p))
            for s, p in pairs]


def _archive(tmp_path, ticks, market: Market | None = None) -> Archive:
    """tmp_path uzerinde kendi arsivimiz - calisan toplayicinin dosyasina
    DOKUNULMAZ."""
    archive = Archive(tmp_path)
    for tick in ticks:
        archive.write_price(tick)
    if market is not None:
        archive.write_market(market)
    archive.flush()
    return archive


@dataclass
class FakeVol:
    """Sabit sigma donduren vol modeli - olasiligin elle turetilebilmesi icin.

    Gercek bir tahminciyle kurulan bir test, dogru cevabi yeniden
    uygulamadan bilemezdi; sabit sigma testi `settlement_moments`'tan
    BAGIMSIZ kilar.
    """
    sigma: float
    calls: list = field(default_factory=list)

    def estimate(self, ticks, now):
        self.calls.append((tuple(ticks), now))
        return self.sigma


@dataclass
class RaisingVol:
    """Veri yetersizliginde ValueError firlatan model (VolModel sozlesmesi)."""
    message: str = "yetersiz veri"

    def estimate(self, ticks, now):
        raise ValueError(self.message)


# ------------------------------------------------- 1. bilinen girdi, elle hesap

def test_known_inputs_match_independently_derived_probability(tmp_path, caplog):
    """Pencere acilmadan once: E[V] = X_t, Var = sigma^2 * (c + W/3).

    Beklenen deger burada, brief'teki kapali formdan dogrudan yazildi;
    implementasyonun ciktisi kopyalanmadi.
    """
    market = _market()
    at = T0 + timedelta(seconds=600)
    ticks = _ticks([(-40, 99.0), (-10, 100.0), (590, 101.0), (600, 101.0)])
    archive = _archive(tmp_path, ticks, market)
    sigma = 0.001

    fv = compute_fair_value(
        archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(sigma)
    )
    archive.close()

    assert isinstance(fv, FairValue)
    # c = (range_end - at) - W = 300 - 60 = 240 saniye
    var = sigma * sigma * (240.0 + WINDOW_S / 3.0)
    expected = float(norm.cdf((math.log(101.0) - math.log(100.0)) / math.sqrt(var)))

    assert fv.prob_up == pytest.approx(expected, rel=1e-12)
    assert fv.market_id == "m1"
    assert fv.ts == at
    assert fv.strike == pytest.approx(100.0)
    assert fv.spot == pytest.approx(101.0)
    assert fv.sigma == pytest.approx(sigma)
    assert fv.window_progress == 0.0


def test_partial_window_probability_matches_hand_derivation(tmp_path):
    """Pencere kismen gecmis: E[V] = (A_obs*(t-a) + X_t*d)/W, Var = s^2 d^3/(3W^2)."""
    market = _market()
    at = T0 + timedelta(seconds=870)          # pencere [840, 900], d = 30
    ticks = _ticks([
        (-10, 100.0),                          # strike: SPOT_AT_OPEN -> 100
        (850, 200.0), (860, 204.0), (870, 208.0),
    ])
    archive = _archive(tmp_path, ticks, market)
    sigma = 0.002

    fv = compute_fair_value(
        archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(sigma)
    )
    archive.close()

    assert fv is not None
    # Gozlenen kisim: [840, 870] araligindaki tick'lerin duz aritmetik
    # ortalamasinin logu - strike tarafiyla AYNI ortalama tanimi.
    observed = math.log((200.0 + 204.0 + 208.0) / 3.0)
    d = 30.0
    elapsed = WINDOW_S - d
    mean = (observed * elapsed + math.log(208.0) * d) / WINDOW_S
    var = sigma * sigma * d ** 3 / (3.0 * WINDOW_S * WINDOW_S)
    expected = float(norm.cdf((mean - math.log(100.0)) / math.sqrt(var)))

    assert fv.prob_up == pytest.approx(expected, rel=1e-12)
    assert fv.window_progress == pytest.approx(0.5)


# ------------------------------------------- 2. C2: ortalama tanimi ortak mi

def test_observed_mean_uses_the_same_averaging_as_the_strike():
    """C2 - iki taraf da 'pencere tick'lerinin duz aritmetik ortalamasi'.

    Zaman agirlikli bir gozlenen ortalama, karsilastirmanin iki tarafini
    farkli tanimlara oturturdu ve her fiyati ayni yonde kaydirirdi.
    """
    window_start = T0 + timedelta(seconds=840)
    at = T0 + timedelta(seconds=870)
    # Kasten DUZENSIZ araliklar: zaman agirlikli bir ortalama burada
    # duz ortalamadan belirgin sekilde ayrilir.
    ticks = _ticks([(841, 100.0), (842, 100.0), (869, 130.0)])

    got = observed_mean_log_from_ticks(ticks, window_start, at)

    # strike_from_ticks ile BIREBIR ayni cagri: [at - 30, at] penceresi
    twin = strike_from_ticks(
        ticks, at, 30.0, StrikeConvention.TWAP_AT_OPEN, min_ticks=1
    )
    assert got == pytest.approx(math.log(twin))
    assert got == pytest.approx(math.log((100.0 + 100.0 + 130.0) / 3.0))
    # Zaman agirlikli olsaydi ~log(100.9) cikardi; ayrim gercekten olculuyor.
    assert got != pytest.approx(math.log(101.0), rel=1e-3)


def test_observed_mean_is_none_before_the_window_opens():
    window_start = T0 + timedelta(seconds=840)
    at = T0 + timedelta(seconds=800)
    assert observed_mean_log_from_ticks(_ticks([(700, 100.0)]), window_start, at) is None


def test_window_not_open_takes_the_pre_window_branch(tmp_path):
    """Pencere acilmadan once gozlenen ortalama yok; Var = s^2*(c + W/3)."""
    market = _market()
    at = T0 + timedelta(seconds=300)
    # Pencerede (840-900) hic tick YOK; yine de fiyat uretilmeli.
    ticks = _ticks([(-5, 100.0), (295, 100.0), (300, 100.0)])
    archive = _archive(tmp_path, ticks, market)
    sigma = 0.0005

    fv = compute_fair_value(
        archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(sigma)
    )
    archive.close()

    assert fv is not None
    var = sigma * sigma * ((600.0 - WINDOW_S) + WINDOW_S / 3.0)
    expected = float(norm.cdf((math.log(100.0) - math.log(100.0)) / math.sqrt(var)))
    assert expected == pytest.approx(0.5)
    assert fv.prob_up == pytest.approx(expected, rel=1e-12)
    assert fv.window_progress == 0.0


# ----------------------------------------------------- 3. window_progress

@pytest.mark.parametrize("offset_s", [0, 300, 840, 855, 900, 1200])
def test_window_progress_agrees_with_clock(tmp_path, offset_s):
    market = _market()
    at = T0 + timedelta(seconds=offset_s)
    ticks = _ticks([(s, 100.0 + s * 0.01) for s in range(-60, 1201, 10)])
    archive = _archive(tmp_path, ticks, market)

    fv = compute_fair_value(
        archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001)
    )
    archive.close()

    assert fv is not None
    assert fv.window_progress == pytest.approx(
        twap_progress(at, market.range_end, market.twap_window_s)
    )


def test_market_window_wins_over_the_fixed_horizon_table(tmp_path):
    """C5 - `clock.twap_window_for(900)` 60 der; market 30 diyorsa 30 gecerlidir.

    Ufuk tablosu bir VARSAYIM, market alani bir OLCUMDUR. Tabloya dusulseydi
    hicbir sey hata firlatmaz, yalnizca pencere iki kat genis olurdu.
    """
    market = _market(twap_window_s=30)
    assert market.horizon_s == 900          # tablo bu ufuk icin 60 derdi
    at = T0 + timedelta(seconds=880)        # pencere [870, 900]
    ticks = _ticks([(-10, 100.0), (860, 100.05), (875, 100.10), (880, 100.15)])
    archive = _archive(tmp_path, ticks, market)
    sigma = 0.001

    fv = compute_fair_value(
        archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(sigma))
    archive.close()

    assert fv is not None
    assert fv.window_progress == pytest.approx(10.0 / 30.0)
    # 60'lik pencereyle ilerleme 40/60 = 2/3 olurdu.
    assert fv.window_progress != pytest.approx(40.0 / 60.0)
    # Gozlenen ortalama yalnizca [870, 880] tick'lerinden: 875 ve 880.
    d = 20.0
    w = 30.0
    observed = math.log((100.10 + 100.15) / 2.0)
    mean = (observed * (w - d) + math.log(100.15) * d) / w
    var = sigma * sigma * d ** 3 / (3.0 * w * w)
    expected = float(norm.cdf((mean - math.log(100.0)) / math.sqrt(var)))
    assert fv.prob_up == pytest.approx(expected, rel=1e-12)

    # 60'lik pencereye dusulseydi hem gozlenen kume (861'den itibaren) hem
    # varyans degisirdi; o deger BASKA bir sayidir.
    wrong_observed = math.log((100.05 + 100.10 + 100.15) / 3.0)
    wrong_mean = (wrong_observed * (60.0 - d) + math.log(100.15) * d) / 60.0
    wrong_var = sigma * sigma * d ** 3 / (3.0 * 60.0 * 60.0)
    wrong = float(norm.cdf((wrong_mean - math.log(100.0)) / math.sqrt(wrong_var)))
    assert fv.prob_up != pytest.approx(wrong, rel=1e-6)


# --------------------------------------------------- 4. iki konvansiyon

def test_both_conventions_produce_a_value_and_can_differ(tmp_path):
    market = _market()
    at = T0 + timedelta(seconds=300)
    # [T0-60, T0] penceresinde 100 ve 110; acilis anindaki nokta fiyat 110.
    ticks = _ticks([(-50, 100.0), (-2, 110.0), (295, 105.0), (300, 105.0)])
    archive = _archive(tmp_path, ticks, market)

    spot_fv = compute_fair_value(
        archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    twap_fv = compute_fair_value(
        archive, market, at, StrikeConvention.TWAP_AT_OPEN, FakeVol(0.001))
    archive.close()

    assert spot_fv is not None and twap_fv is not None
    assert spot_fv.strike == pytest.approx(110.0)
    assert twap_fv.strike == pytest.approx(105.0)
    assert spot_fv.prob_up != pytest.approx(twap_fv.prob_up)
    # Daha yuksek strike, daha dusuk Up olasiligi.
    assert spot_fv.prob_up < twap_fv.prob_up


# --------------------------------------------------------- 5. None dallari

def test_no_ticks_at_all_returns_none_with_reason(tmp_path, caplog):
    market = _market()
    archive = _archive(tmp_path, [], market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is None
    assert "reason=no_ticks" in caplog.text


def test_no_tick_before_range_start_returns_none(tmp_path, caplog):
    """Aralik basinda fiyat yoksa strike tanimsizdir - uydurulmaz."""
    market = _market()
    ticks = _ticks([(10, 100.0), (300, 100.0)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is None
    assert "reason=no_strike" in caplog.text


def test_stale_strike_returns_none(tmp_path, caplog):
    """Acilis oncesindeki son tick pencereden eskiyse strike uretilmez."""
    market = _market()
    ticks = _ticks([(-300, 100.0), (295, 100.0), (300, 100.0)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is None
    assert "reason=no_strike" in caplog.text


def test_twap_convention_below_min_ticks_returns_none(tmp_path, caplog):
    """Pencerede tek tick varsa uretilen 'TWAP' spot ile ayni sayidir."""
    market = _market()
    ticks = _ticks([(-10, 100.0), (295, 100.0), (300, 100.0)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.TWAP_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is None
    assert "reason=no_strike" in caplog.text


def test_stale_spot_returns_none(tmp_path, caplog):
    """Strike saglam ama `at` anindaki fiyat bayat: fiyat uretilmez."""
    market = _market()
    ticks = _ticks([(-30, 100.0), (-10, 100.0), (100, 100.0)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is None
    assert "reason=stale_spot" in caplog.text


def test_zero_sigma_returns_none(tmp_path, caplog):
    """C1 - sigma == 0 fiyatlanamaz; prob_up onu KESIN 1.0/0.0 yapardi."""
    market = _market()
    ticks = _ticks([(-10, 100.0), (295, 100.0), (300, 100.0)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, FakeVol(0.0))
    archive.close()
    assert fv is None
    assert "reason=zero_sigma" in caplog.text


def test_flat_feed_with_fresh_timestamps_returns_none(tmp_path, caplog):
    """C1'in gercek hali: donmus fiyat, TAZE zaman damgalari.

    Bayatlik kontrolu bunu yakalayamaz (damgalar guncel). EwmaVolModel tam
    0.0 dondurur ve guard olmasa fiyat 1.0 ya da 0.0 cikardi - yani en
    kendinden emin cikti, en az bilgi olan durumda.
    """
    market = _market()
    ticks = _ticks([(s, 100.0) for s in range(-60, 301, 5)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, EwmaVolModel(halflife_s=300.0))
    archive.close()
    assert fv is None
    assert "reason=zero_sigma" in caplog.text


def test_vol_model_failure_returns_none(tmp_path, caplog):
    market = _market()
    ticks = _ticks([(-10, 100.0), (295, 100.5), (300, 101.0)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, RaisingVol())
    archive.close()
    assert fv is None
    assert "reason=vol_unavailable" in caplog.text


@pytest.mark.parametrize("window_s", [0, -60])
def test_nonpositive_twap_window_returns_none(tmp_path, caplog, window_s):
    """C5 - pencere market'in kendi konfigindendir; ufuktan TURETILMEZ."""
    market = _market(twap_window_s=window_s)
    ticks = _ticks([(-10, 100.0), (295, 100.5), (300, 101.0)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is None
    assert "reason=bad_window" in caplog.text


def test_missing_twap_window_returns_none(tmp_path, caplog):
    market = _market()
    broken = Market(**{**market.__dict__, "twap_window_s": None})
    ticks = _ticks([(-10, 100.0), (295, 100.5), (300, 101.0)])
    archive = _archive(tmp_path, ticks, broken)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, broken, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is None
    assert "reason=bad_window" in caplog.text


def test_window_open_but_no_ticks_inside_returns_none(tmp_path, caplog):
    """Pencere basladi ama gozlem yok: gozlenen ortalama uydurulamaz."""
    market = _market()
    at = T0 + timedelta(seconds=880)
    # Son tick 830'da: spot HENUZ bayat degil (50s < 60s esik) ama pencere
    # [840, 900] tamamen bos. Yani tek basina bayatlik kontrolu bu bosluga
    # deger uydurulmasini engellemezdi.
    ticks = _ticks([(-10, 100.0), (820, 100.0), (830, 100.0)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is None
    assert "reason=no_observed_ticks" in caplog.text


def test_sparse_observed_window_returns_none_under_a_tight_threshold(tmp_path, caplog):
    """Pencerenin ORTASINDAKI bosluk, son tick taze olsa bile kapsama yoktur.

    Bayatlik kontrolu yalnizca son tick'e bakar; tek basina bu epizodu
    gecirirdi. Varsayilan esikte (pencere kadar) kontrol tetiklenmez -
    bu yuzden test esigi acikca sikilastiriyor.
    """
    market = _market()
    at = T0 + timedelta(seconds=895)          # pencere [840, 895] gozlendi
    # Pencerede yalnizca son anda iki tick var: [840, 890] arasi bombos.
    ticks = _ticks([(-10, 100.0), (835, 100.0), (893, 100.5), (895, 100.5)])
    archive = _archive(tmp_path, ticks, market)

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        tight = compute_fair_value(
            archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001),
            max_staleness_s=10.0)
    assert tight is None
    assert "reason=sparse_window" in caplog.text

    # Varsayilan esikte kapsama SATIN ALINMAMISTIR; kontrol yanlis atlama
    # uretmez ve fiyat cikar.
    loose = compute_fair_value(
        archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert loose is not None


def test_dense_observed_window_passes_the_tight_threshold(tmp_path):
    """Kapsama kontrolu yalnizca GERCEK bosluklarda tetiklenmeli."""
    market = _market()
    at = T0 + timedelta(seconds=895)
    ticks = _ticks([(-10, 100.0)] + [(s, 100.0 + 0.001 * s) for s in range(835, 896, 2)])
    archive = _archive(tmp_path, ticks, market)
    fv = compute_fair_value(
        archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001),
        max_staleness_s=10.0)
    archive.close()
    assert fv is not None


def test_mixed_symbols_in_the_pure_seam_return_none(tmp_path, caplog):
    """Iki varligin tick'i harmanlanirsa sonuc kimsenin fiyati degildir."""
    from polybot.pricing.fair_value import fair_value_from_inputs

    market = _market()
    at = T0 + timedelta(seconds=600)
    ticks = _ticks([(-10, 100.0), (600, 101.0)])
    ticks += _ticks([(590, 5000.0)], symbol="ethusdt")
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = fair_value_from_inputs(
            FairValueInputs(market=market, at=at,
                            convention=StrikeConvention.SPOT_AT_OPEN,
                            ticks=tuple(ticks)),
            FakeVol(0.001))
    assert fv is None
    assert "reason=mixed_symbols" in caplog.text


def test_unknown_asset_returns_none(tmp_path, caplog):
    market = _market(asset="matic")
    ticks = _ticks([(-10, 100.0), (300, 100.0)])
    archive = _archive(tmp_path, ticks, market)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        fv = compute_fair_value(
            archive, market, T0 + timedelta(seconds=300),
            StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is None
    assert "reason=unknown_symbol" in caplog.text


def test_other_symbols_do_not_leak_into_the_price(tmp_path, caplog):
    """Baska varligin tick'leri bu marketin fiyatina karismamali."""
    market = _market()
    ticks = _ticks([(-10, 100.0), (295, 101.0), (300, 101.0)])
    ticks += _ticks([(-10, 5000.0), (300, 5000.0)], symbol="ethusdt")
    archive = _archive(tmp_path, ticks, market)
    fv = compute_fair_value(
        archive, market, T0 + timedelta(seconds=300),
        StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()
    assert fv is not None
    assert fv.spot == pytest.approx(101.0)
    assert fv.strike == pytest.approx(100.0)


# ------------------------------------------------------- 6. girdi sozlesmesi

def test_naive_at_is_a_programmer_error_not_a_skip(tmp_path):
    """Bozuk cagri ValueError'dir; `None` yalnizca EKSIK VERI demektir.

    Ikisi ayni kanaldan donseydi cagiran "veri yok" ile "kodum yanlis"i
    ayirt edemezdi.
    """
    market = _market()
    archive = _archive(tmp_path, _ticks([(-10, 100.0), (300, 100.0)]), market)
    with pytest.raises(ValueError):
        compute_fair_value(
            archive, market, datetime(2026, 9, 11, 12, 5),
            StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()


def test_vol_model_only_sees_ticks_up_to_at(tmp_path):
    """Gelecekteki tick'ler sigma'ya sizmamali - bu bir bakis-ilerisi hatasi."""
    market = _market()
    at = T0 + timedelta(seconds=300)
    ticks = _ticks([(s, 100.0 + 0.01 * s) for s in range(-60, 601, 10)])
    archive = _archive(tmp_path, ticks, market)
    fake = FakeVol(0.001)
    compute_fair_value(archive, market, at, StrikeConvention.SPOT_AT_OPEN, fake)
    archive.close()
    seen, now = fake.calls[0]
    assert now == at
    assert max(t.ts for t in seen) <= at


def test_ticks_after_range_end_do_not_enter_the_settled_value(tmp_path):
    """Aralik bittikten SONRAKI tick'ler kapanis degerinin parcasi degildir.

    `at` aralik sonundan sonraysa deger kesindir (Var = 0) ve yalnizca
    [range_end - W, range_end] penceresine bakar. Sonraki tick'ler sizarsa
    fiyat sessizce ters cevrilebilir - burada 0.0 yerine 1.0 olurdu.
    """
    market = _market()
    at = T0 + timedelta(seconds=1200)
    ticks = _ticks([
        (-10, 100.0),                                  # strike = 100
        (850, 99.0), (870, 99.0), (890, 99.0),         # pencere ortalamasi 99
        (950, 500.0), (1100, 500.0), (1200, 500.0),    # aralik BITTIKTEN sonra
    ])
    archive = _archive(tmp_path, ticks, market)

    fv = compute_fair_value(
        archive, market, at, StrikeConvention.SPOT_AT_OPEN, FakeVol(0.001))
    archive.close()

    assert fv is not None
    assert fv.window_progress == 1.0
    # 99 < 100 -> "Down". Sonraki 500'ler sizsaydi 1.0 cikardi.
    assert fv.prob_up == 0.0


def test_pure_seam_ignores_ticks_after_at(tmp_path):
    """`fair_value_from_inputs` kendisine verilen gelecek tick'lere guvenmez.

    Arsiv yolu zaten SQL'de kirpiyor; bu ikinci savunma, girdiyi baska
    yerden kuran bir cagirani bakis-ilerisinden korur.
    """
    from polybot.pricing.fair_value import fair_value_from_inputs

    market = _market()
    at = T0 + timedelta(seconds=600)
    base = _ticks([(-10, 100.0), (590, 101.0), (600, 101.0)])
    future = _ticks([(700, 900.0), (880, 900.0), (895, 900.0)])
    fake = FakeVol(0.001)

    fv = fair_value_from_inputs(
        FairValueInputs(market=market, at=at,
                        convention=StrikeConvention.SPOT_AT_OPEN,
                        ticks=tuple(base + future)),
        fake,
    )
    assert fv is not None
    assert fv.spot == pytest.approx(101.0)
    seen, _ = fake.calls[0]
    assert max(t.ts for t in seen) <= at
    # Pencere (840-900) `at`'ten sonra; gelecek tick'ler gozlenen ortalamaya
    # girseydi pencere acilmis gibi davranilirdi.
    assert fv.window_progress == 0.0
    var = 0.001 ** 2 * (240.0 + WINDOW_S / 3.0)
    assert fv.prob_up == pytest.approx(
        float(norm.cdf((math.log(101.0) - math.log(100.0)) / math.sqrt(var))),
        rel=1e-12,
    )


def test_inputs_dataclass_is_the_pure_seam(tmp_path):
    """FairValueInputs arsivsiz fiyatlamayi mumkun kilar (DuckDB'siz test)."""
    from polybot.pricing.fair_value import fair_value_from_inputs

    market = _market()
    at = T0 + timedelta(seconds=600)
    inputs = FairValueInputs(
        market=market,
        at=at,
        convention=StrikeConvention.SPOT_AT_OPEN,
        ticks=tuple(_ticks([(-10, 100.0), (590, 101.0), (600, 101.0)])),
    )
    fv = fair_value_from_inputs(inputs, FakeVol(0.001))
    assert fv is not None
    var = 0.001 ** 2 * (240.0 + WINDOW_S / 3.0)
    assert fv.prob_up == pytest.approx(
        float(norm.cdf((math.log(101.0) - math.log(100.0)) / math.sqrt(var))),
        rel=1e-12,
    )
