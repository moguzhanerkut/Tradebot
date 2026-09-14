"""Kanit kapisinin sozlesmesi.

Bu dosyanin isi TEK BIR SORUYU cevaplamak: kapi, gecmemesi gereken yerde
geciyor mu? Yerine gectigi eski sistem bir backtest egrisine bakip canliya
cikmisti; buradaki dort sart tam olarak bunun tekrarlanmamasi icin var.

  1. Model Brier'i PIYASANIN Brier'ini yenmeli
  2. En az 500 tamamlanmis 15 dakikalik market
  3. Ucret ve rebate sonrasi shadow PnL pozitif
  4. Walk-forward'da tutmali

BEKLENEN DEGERLER TESTIN ICINDE TURETILIR. `_gate_with` istenen Brier ve
PnL degerlerine ULASAN bir arsiv INSA eder (bkz. `synthetic.py`) ve kapiyi
calistirdiktan sonra insanin gercekten tuttugunu DOGRULAR. Hicbir sayi
bir kosumun ciktisindan okunmamistir.
"""
import math
from dataclasses import replace

import pytest

from polybot.research.calibration import Observation, ResearchConfig
from polybot.research.proof_gate import (
    BUCKET_BRIER_GAP,
    DEFAULT_QUOTE_SIZE,
    EXACT_TAIL_MAX_MARKETS,
    FRESH_BOOK_AGE_S,
    MIN_PNL_T_STAT,
    TAIL_EXACT,
    TAIL_NORMAL,
    TAIL_NORMAL_BUDGET,
    TAIL_UNMEASURED,
    GateConfig,
    GateFailure,
    MODEL_CONFIDENCE_RATIO_ALARM,
    MarketExposure,
    brier_by_bucket,
    confidence_ratio,
    build_orders,
    main,
    normal_tail,
    null_tail_probability,
    overconfident_count,
    pnl_null_sigma,
    quote_for,
    run_proof_gate,
)
from polybot.shadow.fees import FEE_RATES, MAKER_REBATE_RATES, maker_rebate, taker_fee
from tests.research.synthetic import (
    HALF_SPREAD,
    MarketPlan,
    build_archive,
    last_range_end,
)
from datetime import datetime, timedelta, timezone


def _observation(**kwargs) -> Observation:
    """Tek bir gozlem; yalnizca sinanan alanlar verilir."""
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fields = dict(
        market_id="m0", slug="btc-updown-15m-0", token_up="up0",
        token_down="dn0", range_start=at, range_end=at + timedelta(seconds=900),
        decided_at=at + timedelta(seconds=810), outcome=1, model_prob=0.9,
        market_prob=0.9995, convention="spot_at_open", sigma=1e-4,
        spot=65536.0, strike=65000.0, book_bid=0.999, book_ask=1.0,
        vol_ticks=13, vol_span_s=120.0,
    )
    fields.update(kwargs)
    return Observation(**fields)

def _quote_price(mid: float) -> float:
    """Stratejinin `mid` ortali bir defterde koyacagi ALIS fiyati.

    `proof_gate.quote_for`dan BAGIMSIZ yazildi: kural degisirse islem
    bizim seviyemizde basilmaz, dolum olmaz ve `_gate_with`in PnL
    dogrulamasi patlar - sessizce degil, GURULTULU.
    """
    ask = mid + HALF_SPREAD
    # model olasiligi 1.0 ("up" plani), marj 0.02, tick 0.001.
    raw = min(1.0 - 0.02, ask - 0.001)
    return math.floor(raw * 1000.0 + 1e-9) / 1000.0


# mid=0.500 defterinde (alis 0.495 / satis 0.505) strateji satis tarafini
# 0.001 iyilestirerek 0.504'e alis koyar.
QUOTE_PRICE = 0.504
# ISLEM YAZILAN MARKET SAYISI. 4 degil 60, ve sebebi kapinin kendisi:
# 3. sart artik PnL'in SIFIRDAN AYIRT EDILEBILIR olmasini istiyor
# (bkz. `proof_gate.MIN_PNL_T_STAT`). Bu kurguda her islem kazandigi
# icin t tam olarak sqrt(market sayisi) cikar:
#
#     t = m*q*u / (sqrt(m)*q*sqrt(p(1-p))) = sqrt(m) * u / sqrt(p(1-p))
#     u = 1 - 0.504 + rebate = 0.49950,  sqrt(p(1-p)) = 0.49998
#     -> t ~ sqrt(m)
#
# yani 4 market t~2.00 ile TAM SINIRDA kalirdi ve testin gectigi/kaldigi
# kayan noktanin son bitine baglanirdi. 60 market t~7.7 verir: "gecmesi
# gereken kosum" ile "sinirdaki kosum" ayni fixture'a binmez. Sinirin
# KENDISI ayri bir testte, az marketle sinaniyor.
TRADED_MARKETS = 60
MID_TRADED = 0.5
_FEE_RATE = FEE_RATES["crypto"]
_REBATE_RATE = MAKER_REBATE_RATES["crypto"]

assert _quote_price(MID_TRADED) == QUOTE_PRICE


def _unit_pnl(win: bool, quote_price: float = QUOTE_PRICE) -> float:
    """Tek hisselik bir maker alisinin net PnL'i (ucret + rebate dahil)."""
    payout = 1.0 if win else 0.0
    rebate = maker_rebate(
        taker_fee(1.0, quote_price, _FEE_RATE), _REBATE_RATE)
    return (payout - quote_price) + rebate


def _interleave(groups):
    """Gruplari zamana ESIT DAGITIR.

    Walk-forward dilimleri zaman sirasina gore kesiliyor; kinds arka
    arkaya yazilsaydi bir dilim tamamen "model hep hakli", oteki tamamen
    "model hep 0.5" olur ve fixture, kapi yerine kendi siralamasini
    sinardi.
    """
    keyed = []
    for order, group in enumerate(groups):
        count = len(group)
        for j, item in enumerate(group):
            keyed.append(((j + 0.5) / count, order, item))
    keyed.sort(key=lambda kv: (kv[0], kv[1]))
    return [item for _, _, item in keyed]


def _plans(n, model_brier, market_brier, shadow_pnl, walk_forward_ok,
           traded_markets=None, traded_mid=MID_TRADED):
    """Istenen olculere ULASAN market planlari.

    Model tarafi uc turden olusur ve her turun Brier katkisi TAM bilinir:
        "dogru"  -> prob 1.0/0.0, sonuc ayni yonde   -> 0.00
        "coin"   -> prob 0.5                          -> 0.25
        "yanlis" -> prob 1.0, sonuc ters              -> 1.00
    Piyasa tarafi da iki turden: orta fiyat 0.5 (katki 0.25) ya da
    sonuctan `d` uzakta (katki d^2). Sayimlar hedeften COZULUR - sonradan
    duzeltilmez.
    """
    traded = 0 if shadow_pnl is None else (
        TRADED_MARKETS if traded_markets is None else traded_markets)
    if traded > n:
        raise ValueError(f"n={n} islem yazilacak kadar buyuk degil")
    win = bool(shadow_pnl and shadow_pnl > 0)
    quote_price = _quote_price(traded_mid)
    shares = 0.0
    if traded:
        shares = shadow_pnl / (traded * _unit_pnl(win, quote_price))
        if not 0.0 < shares <= DEFAULT_QUOTE_SIZE:
            raise ValueError(
                f"istenen PnL {shadow_pnl} tek kotasyona sigmiyor: "
                f"{shares} hisse > {DEFAULT_QUOTE_SIZE}")
    # Zarar eden islemler, modelin EMIN OLUP YANILDIGI marketlerdir.
    wrong = 0 if win else traded

    coin_exact = (model_brier * n - wrong) / 0.25
    coin = int(round(coin_exact))
    if abs(coin - coin_exact) > 1e-9:
        raise ValueError(
            f"model_brier={model_brier} n={n} icin tam sayim cikmiyor "
            f"({coin_exact})")
    right = n - traded - coin
    if right < 0:
        raise ValueError(f"model_brier={model_brier} n={n} icin ulasilamaz")

    # Islem yazilan marketlerin PIYASA Brier katkisi `traded_mid`ten gelir;
    # 0.25 yalnizca mid=0.5 icin dogruydu. Sabit yazilsaydi uzun-atis
    # kurgusunda fixture'in hedefledigi market Brier'i tutmaz ve
    # `_gate_with`in dogrulamasi patlardi.
    traded_contrib = traded * (
        (1.0 - traded_mid) ** 2 if win else traded_mid ** 2)
    if traded == n:
        d = 0.5
    else:
        d2 = (market_brier * n - traded_contrib) / (n - traded)
        if not 0.0 < d2 <= 0.25:
            raise ValueError(
                f"market_brier={market_brier} n={n} icin ulasilamaz ({d2})")
        d = math.sqrt(d2)
    if not HALF_SPREAD < d <= 0.5:
        raise ValueError(f"defter ustu 0-1 disina tasiyor: d={d}")

    def mid_for(outcome: str) -> float:
        return 1.0 - d if outcome == "Up" else d

    traded_plans = [
        MarketPlan("up", "Up" if win else "Down", traded_mid,
                   shares, quote_price)
        for _ in range(traded)
    ]
    right_plans = []
    for i in range(right):
        if i % 2 == 0:
            right_plans.append(MarketPlan("up", "Up", mid_for("Up")))
        else:
            right_plans.append(MarketPlan("down", "Down", mid_for("Down")))
    coin_plans = []
    for i in range(coin):
        outcome = "Up" if i % 2 == 0 else "Down"
        coin_plans.append(MarketPlan("coin", outcome, mid_for(outcome)))

    groups = [g for g in (right_plans, traded_plans, coin_plans) if g]
    if walk_forward_ok:
        return _interleave(groups)
    # "coin" marketleri SONA yiginlir: son dilim tamamen 0.25'lik
    # tahminlerden olusur ve model orada piyasaya yenilir.
    return right_plans + traded_plans + coin_plans


def _gate_with(tmp_path, *, n, model_brier=None, market_brier=None,
               shadow_pnl=None, walk_forward_ok=True, traded_markets=None,
               traded_mid=MID_TRADED):
    """Istenen olculere ULASAN sentetik bir arsiv kurar ve kapiyi kosar.

    Donmeden once INSANIN TUTTUGUNU dogrular: olculen Brier ve PnL
    istenenle eslesmiyorsa fixture'in kendisi patlar. Boylece bir test
    "kapi yanlis karar verdi" mi yoksa "fixture istedigi girdiyi
    kuramadi" mi ayirt edilebilir.
    """
    model_brier = 0.25 if model_brier is None else model_brier
    market_brier = 0.25 if market_brier is None else market_brier
    plans = _plans(n, model_brier, market_brier, shadow_pnl,
                   walk_forward_ok, traded_markets, traded_mid)
    assert len(plans) == n

    archive = build_archive(tmp_path, plans)
    try:
        report = run_proof_gate(archive, GateConfig(research=ResearchConfig(
            now=last_range_end(n) + timedelta(seconds=60))))
    finally:
        archive.close()

    assert report.sample_size == n, (
        f"fixture {n} market kurdu ama kapi {report.sample_size} olctu; "
        f"dusenler: {dict(report.excluded)}")
    assert report.model_brier == pytest.approx(model_brier, abs=1e-9)
    assert report.market_brier == pytest.approx(market_brier, abs=1e-9)
    if shadow_pnl is not None:
        assert report.shadow_pnl == pytest.approx(shadow_pnl, abs=1e-9)
    return report


def _gate_with_n_markets(tmp_path, *, n):
    return _gate_with(tmp_path, n=n)


# --------------------------------------------------------- brief'in testleri

def test_gate_fails_loudly_with_insufficient_data(tmp_path):
    """24 market ile "iyi gorunuyor" DEMEZ."""
    report = _gate_with_n_markets(tmp_path, n=24)
    assert report.passed is False
    assert report.sample_size == 24
    assert "500" in report.reasons[0]


def test_gate_fails_when_model_loses_to_market(tmp_path):
    report = _gate_with(tmp_path, n=600, model_brier=0.24, market_brier=0.20)
    assert report.passed is False
    assert any("Brier" in r for r in report.reasons)


def test_gate_fails_on_negative_shadow_pnl(tmp_path):
    report = _gate_with(tmp_path, n=600, model_brier=0.18,
                        market_brier=0.20, shadow_pnl=-12.0)
    assert report.passed is False


def test_gate_passes_only_when_all_four_conditions_hold(tmp_path):
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0, walk_forward_ok=True)
    assert report.passed is True
    assert report.reasons == ()


# ------------------------------- dort "gecmedi" birbirinden AYIRT EDILEBILIR

def test_insufficient_data_is_its_own_failure_code(tmp_path):
    report = _gate_with_n_markets(tmp_path, n=24)
    assert GateFailure.INSUFFICIENT_DATA in report.failures


def test_losing_to_the_market_is_its_own_failure_code(tmp_path):
    report = _gate_with(tmp_path, n=600, model_brier=0.24, market_brier=0.20)
    assert GateFailure.MODEL_LOST_TO_MARKET in report.failures
    assert GateFailure.INSUFFICIENT_DATA not in report.failures


def test_negative_pnl_is_its_own_failure_code(tmp_path):
    report = _gate_with(tmp_path, n=600, model_brier=0.18,
                        market_brier=0.20, shadow_pnl=-12.0)
    assert GateFailure.SHADOW_PNL_NOT_POSITIVE in report.failures


def test_walk_forward_failure_is_its_own_failure_code(tmp_path):
    """Model TOPLAMDA piyasayi yener ama SON dilimde yenilir."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0, walk_forward_ok=False)
    assert report.passed is False
    # Dilimler KURULDU ve model bir dilimde YENILDI: iki walk-forward
    # arizasindan ikincisi. Tek bir "walk_forward_failed" kodu, hic
    # sinanmamis bir modelle sinanip kaybetmis bir modeli ayni
    # gosterirdi.
    assert GateFailure.WALK_FORWARD_FOLD_LOST in report.failures
    assert GateFailure.WALK_FORWARD_NOT_RUN not in report.failures
    assert GateFailure.MODEL_LOST_TO_MARKET not in report.failures
    assert GateFailure.INSUFFICIENT_DATA not in report.failures
    assert any(not f.passed for f in report.walk_forward.folds)


def test_unrun_walk_forward_is_not_the_same_code_as_a_lost_fold(tmp_path):
    """24 markette dilim KURULAMAZ - bu, modelin ornek disinda
    yenildigi anlamina gelmez."""
    report = _gate_with_n_markets(tmp_path, n=24)
    assert GateFailure.WALK_FORWARD_NOT_RUN in report.failures
    assert GateFailure.WALK_FORWARD_FOLD_LOST not in report.failures


def test_no_trades_is_not_the_same_as_zero_pnl(tmp_path):
    """Hicbir emrin dolmadigi kosum, "islem oldu sifirda kapandi"
    DEGILDIR ve ayri kodla raporlanir."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20)
    assert report.shadow_pnl is None
    assert GateFailure.SHADOW_NO_TRADES in report.failures
    assert GateFailure.SHADOW_PNL_NOT_POSITIVE not in report.failures


# ---------------------------------------- dusen marketler SAYILIR, gizlenmez

def test_every_completed_market_is_either_measured_or_counted(tmp_path):
    report = _gate_with(tmp_path, n=24)
    assert report.sample_size + report.excluded_total == report.markets_completed


def test_missing_resolution_is_counted_not_silently_dropped(tmp_path):
    """Sonucu olmayan bir market kapiyi SESSIZCE kuculTMEZ."""
    plans = _plans(24, 0.25, 0.25, None, True)
    archive = build_archive(tmp_path, plans)
    archive.query("DELETE FROM resolutions WHERE market_id = 'm00003'")
    try:
        report = run_proof_gate(archive, GateConfig(research=ResearchConfig(
            now=last_range_end(24) + timedelta(seconds=60))))
    finally:
        archive.close()
    assert report.sample_size == 23
    assert report.excluded["no_resolution"] == 1
    assert report.markets_completed == 24


def test_low_coverage_blocks_a_pass(tmp_path):
    """Cogu market eksik veriden dusmusken "gecti" denemez."""
    plans = _plans(600, 0.18, 0.20, 15.0, True)
    archive = build_archive(tmp_path, plans)
    # Marketlerin yarisinin defteri yok: gozlem uretilemez.
    archive.query(
        "DELETE FROM books WHERE token_id IN "
        "(SELECT token_up FROM markets WHERE CAST(substr(slug, -5) AS INT) % 2 = 0)")
    try:
        report = run_proof_gate(archive, GateConfig(research=ResearchConfig(
            now=last_range_end(600) + timedelta(seconds=60))))
    finally:
        archive.close()
    assert report.passed is False
    assert GateFailure.LOW_COVERAGE in report.failures
    assert report.excluded_total > 0


def test_a_tiny_profit_on_a_few_fills_is_not_a_pass(tmp_path):
    """3. sart PARANIN yerine gecen sart; uc dolumla saglanamamali.

    Sart 1, 2 ve 4 saglaniyor; PnL POZITIF. Tek eksik, karin kendi
    sacilimindan ayirt edilebilir olmasi: uc kazanan market t=sqrt(3)=1.73
    verir. "Pozitif" ile "sifirdan ayirt edilebilir sekilde pozitif"
    ayni sey degildir ve kapi ikincisini ister.
    """
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=1.5, traded_markets=3)
    assert report.shadow_pnl is not None and report.shadow_pnl > 0.0
    assert report.shadow_markets_with_fills == 3
    assert report.shadow_pnl_t == pytest.approx(math.sqrt(3.0), rel=0.02)
    assert GateFailure.SHADOW_PNL_NOT_SIGNIFICANT in report.failures
    assert GateFailure.SHADOW_PNL_NOT_POSITIVE not in report.failures
    assert GateFailure.MODEL_LOST_TO_MARKET not in report.failures
    assert GateFailure.INSUFFICIENT_DATA not in report.failures
    assert report.passed is False


def test_the_fill_count_is_printed_whether_or_not_the_gate_passes(tmp_path):
    """Hicbir "GECTI" kac dolum uzerinde durdugu bilinmeden okunmamali."""
    passing = _gate_with(tmp_path / "a", n=600, model_brier=0.18,
                         market_brier=0.20, shadow_pnl=15.0)
    assert passing.passed is True
    line = next(x for x in passing.describe().splitlines()
                if x.startswith("shadow PnL"))
    assert f"{passing.shadow_fills} dolum" in line
    assert f"{passing.shadow_markets_with_fills} market" in line
    assert "t=" in line and "esik" in line


def test_scale_alone_does_not_buy_significance(tmp_path):
    """Ayni marketlerde hisse buyuklugunu artirmak t'yi DEGISTIRMEZ.

    Sacilim da hisseyle dogru orantili buyudugu icin t olcekten
    bagimsizdir - yani "daha buyuk bahis koy" 3. sarti gecmenin yolu
    degil. Esigin sayi degil ORAN olmasinin sebebi bu.
    """
    small = _gate_with(tmp_path / "s", n=600, model_brier=0.18,
                       market_brier=0.20, shadow_pnl=1.5, traded_markets=3)
    big = _gate_with(tmp_path / "b", n=600, model_brier=0.18,
                     market_brier=0.20, shadow_pnl=7.5, traded_markets=3)
    assert big.shadow_pnl == pytest.approx(5.0 * small.shadow_pnl, rel=1e-6)
    assert big.shadow_pnl_t == pytest.approx(small.shadow_pnl_t, rel=1e-6)
    assert GateFailure.SHADOW_PNL_NOT_SIGNIFICANT in big.failures


# ------- 3. sart TEK BIR SANSLI DOLUMLA gecilemez (t'nin YANINDA taban) ----

def test_one_lucky_longshot_fill_cannot_carry_condition_three(tmp_path):
    """Incelemenin aritmetigi, AYNEN: kapi DUSMELI.

    Tek market, uzun atis (piyasa 0.10), model emin, market Up kapaniyor.
    `t` eski bari GECIYOR - yani bu kosum duzeltmeden once "GECTI" derdi.
    Gercek bos-hipotez kuyrugu ise marketin KENDI olasiligidir: 0.10,
    t=2'nin ima ettigi ~0.023'un dort kati.
    """
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=5.0, traded_markets=1, traded_mid=0.10)
    assert report.shadow_markets_with_fills == 1
    assert report.shadow_markets_with_exposure == 1
    # ESKI BAR SAGLANIYOR - duzeltme esigi GEVSETMEDI, EKLEDI.
    assert report.shadow_pnl_t is not None
    assert report.shadow_pnl_t >= MIN_PNL_T_STAT
    assert report.shadow_pnl_tail == pytest.approx(0.10, rel=1e-6)
    assert report.shadow_pnl_tail_method == TAIL_EXACT
    assert GateFailure.SHADOW_PNL_TOO_FEW_MARKETS in report.failures
    assert GateFailure.SHADOW_PNL_NOT_SIGNIFICANT in report.failures
    assert GateFailure.SHADOW_PNL_NOT_POSITIVE not in report.failures
    assert report.passed is False


def test_too_few_markets_is_a_different_reality_than_a_weak_tail(tmp_path):
    """On kazanan market: kuyruk (0.5^10) esigin ALTINDA, taban yine de tutar.

    "Cok az market dolum verdi" ile "kar kendi gurultusunden ayirt
    edilemiyor" iki AYRI gerceklik; tek koda cokerlerse okuyan hangisini
    duzeltmesi gerektigini bilemez.
    """
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=5.0, traded_markets=10)
    assert report.shadow_pnl_t > MIN_PNL_T_STAT
    assert report.shadow_pnl_tail == pytest.approx(0.5 ** 10, rel=1e-6)
    assert GateFailure.SHADOW_PNL_TOO_FEW_MARKETS in report.failures
    assert GateFailure.SHADOW_PNL_NOT_SIGNIFICANT not in report.failures
    assert report.passed is False


def test_the_market_floor_does_not_block_a_legitimate_run(tmp_path):
    """Taban MESRU kosumu kesmemeli: 60 markette kapi gecmeye devam eder."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.shadow_markets_with_fills == TRADED_MARKETS
    assert report.shadow_markets_with_exposure >= report.min_pnl_markets
    assert GateFailure.SHADOW_PNL_TOO_FEW_MARKETS not in report.failures
    assert report.passed is True


def test_the_report_prints_the_true_tail_next_to_t(tmp_path):
    """t ile kuyruk AYRI SORULAR ve ikisi de basilir."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=5.0, traded_markets=1, traded_mid=0.10)
    text = report.describe()
    tail_line = next(x for x in text.splitlines()
                     if "bos hipotez kuyrugu" in x)
    assert f"yontem={TAIL_EXACT}" in tail_line
    assert "0.100000" in tail_line
    floor_line = next(x for x in text.splitlines()
                      if "net pozisyonlu market" in x)
    assert f"{report.min_pnl_markets}" in floor_line
    t_line = next(x for x in text.splitlines() if x.startswith("shadow PnL"))
    assert "t=" in t_line


def test_the_exact_tail_is_the_product_of_the_market_probabilities():
    """Bos hipotez kuyrugu, olculen sonucun MARKETLERIN KENDI fiyatiyla
    olasiligidir - normal yaklasim degil, sayim."""
    exposures = {
        f"m{i}": MarketExposure(exposure=10.0, market_prob=0.25, outcome=1)
        for i in range(3)
    }
    tail, method = null_tail_probability(exposures)
    assert method == TAIL_EXACT
    assert tail == pytest.approx(0.25 ** 3)


def test_a_losing_leg_widens_the_exact_tail():
    """Bir market ters kapandiysa kuyruk BUYUR: ayni sonuca ulasmanin
    daha cok yolu vardir."""
    exposures = {
        "a": MarketExposure(exposure=10.0, market_prob=0.5, outcome=1),
        "b": MarketExposure(exposure=1.0, market_prob=0.5, outcome=0),
    }
    tail, method = null_tail_probability(exposures)
    assert method == TAIL_EXACT
    # a Up kalmali (aksi halde -10); b'nin iki hali de sonucu dusurmez
    # (b Down kaldiysa sapma 0, Up olsaydi +1).
    assert tail == pytest.approx(0.5)


def test_the_normal_tail_takes_over_above_the_exact_limit_and_says_so():
    """Sinirin ustunde yontem DEGISIR ve rapor bunu ADIYLA yazar:
    iki yontem ayni alanda ayirt edilemeden durmaz."""
    exposures = {
        f"m{i}": MarketExposure(exposure=10.0, market_prob=0.5, outcome=1)
        for i in range(EXACT_TAIL_MAX_MARKETS + 1)
    }
    tail, method = null_tail_probability(exposures)
    assert method == TAIL_NORMAL
    assert tail is not None and 0.0 < tail < 1.0


def test_shadow_skips_block_a_pass_they_do_not_just_get_printed(tmp_path):
    """Marketlerin cogu simule EDILEMEMISKEN kalanin PnL'i kanit degildir.

    `ShadowResult.skipped` zaten sayiyordu; sayilmasi yetmez, KARARA
    girmesi gerekir - yoksa 600 marketin 500'u defter kararmasindan
    atlanmisken kalan 100'un kari "ucret ve slippage sonrasi pozitif"
    diye raporlanir ve veri eksikligi kendini kanit olarak gosterir.
    Gozlem tarafinin LOW_COVERAGE sartinin shadow tarafindaki ikizi.
    """
    plans = _plans(600, 0.18, 0.20, 15.0, True)
    archive = build_archive(tmp_path, plans)
    # Marketlerin yarisinin defteri karartiliyor: gozlem uretilebilsin
    # diye KARAR ANINDAKI goruntu duruyor, sonrasi siliniyor - yani
    # shadow motoru kuyrugu yeniden kuramiyor, kalibrasyon etkilenmiyor.
    archive.query(
        "DELETE FROM books WHERE CAST(substr(token_id, 3) AS INT) % 2 = 0 "
        "AND ts > (SELECT min(ts) FROM books b2 WHERE b2.token_id = books.token_id)")
    try:
        report = run_proof_gate(archive, GateConfig(research=ResearchConfig(
            now=last_range_end(600) + timedelta(seconds=60))))
    finally:
        archive.close()
    assert report.sample_size == 600, dict(report.excluded)
    assert report.shadow_coverage is not None
    assert report.shadow_coverage < 1.0
    assert GateFailure.LOW_SHADOW_COVERAGE in report.failures
    assert report.passed is False


def test_full_shadow_coverage_leaves_no_shadow_coverage_failure(tmp_path):
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.shadow_coverage == pytest.approx(1.0)
    assert GateFailure.LOW_SHADOW_COVERAGE not in report.failures


# ----------------------------------------------------------------- kotasyon

def test_quote_never_crosses_the_book():
    quote = quote_for(1.0, 0.495, 0.505, margin=0.02, tick=0.001, size=10.0)
    assert quote is not None
    assert quote.side == "buy"
    assert 0.495 < quote.price < 0.505


def test_quote_is_none_when_the_book_already_agrees():
    assert quote_for(0.5, 0.495, 0.505, margin=0.02, tick=0.001, size=10.0) is None


def test_empty_archive_reports_zero_and_still_refuses(tmp_path):
    """Bos bir arsiv "hata yok, her sey yolunda" DEMEZ.

    Hicbir gozlem yokken Brier hesaplanamaz; `0.0` donmek "mukemmel
    model" demek olurdu - yani en az bilginin oldugu durum en iyi haber
    gibi okunurdu.
    """
    archive = build_archive(tmp_path, [])
    try:
        report = run_proof_gate(archive, GateConfig(research=ResearchConfig(
            now=last_range_end(1))))
    finally:
        archive.close()
    assert report.passed is False
    assert report.sample_size == 0
    assert report.model_brier is None
    assert report.market_brier is None
    assert GateFailure.NO_SCORE in report.failures
    assert GateFailure.INSUFFICIENT_DATA in report.failures
    # Kapsama olculemez (payda sifir) - 0.0 ya da 1.0 uydurmaz.
    assert report.coverage is None
    assert GateFailure.LOW_COVERAGE not in report.failures
    assert report.describe()


def test_loosened_thresholds_are_stamped_on_the_report(tmp_path):
    """Esikler gevsetilmisse rapor bunu BASLIKTA soyler.

    Kutuphane yolundan `required_markets=1, min_coverage=0.01,
    folds=1, min_train=1, min_test=1` veren bir cagiran 8 marketle
    "GECTI" ve cikis kodu 0 alabilir. Hicbir knob CLI'dan erisilebilir
    degil, ama cikis koduna bakan bir CI adimi basariyi gorur. `[ORNEK
    ICI]` damgasinin ayni deyimi: gevsetilmis her esik ADIYLA basilir.
    """
    archive = build_archive(tmp_path, _plans(8, 0.25, 0.25, None, True))
    config = GateConfig(
        required_markets=1, min_coverage=0.01,
        research=ResearchConfig(
            now=last_range_end(8) + timedelta(seconds=60),
            folds=1, min_train=1, min_test=1),
    )
    try:
        report = run_proof_gate(archive, config)
    finally:
        archive.close()
    stamped = dict(report.non_default_thresholds)
    assert "required_markets" in stamped
    assert "min_coverage" in stamped
    assert "folds" in stamped
    assert "min_train" in stamped
    assert "min_test" in stamped
    head = report.describe().splitlines()[:3]
    assert any("VARSAYILAN DISI ESIKLER" in line for line in head), head
    assert any("required_markets" in line for line in head), head


def test_default_thresholds_leave_no_stamp(tmp_path):
    """Damga yalnizca gercekten gevsetildiginde basilmali; her raporda
    gorunseydi okuyan onu gormemeyi ogrenirdi."""
    report = _gate_with(tmp_path, n=24)
    assert "required_markets" not in report.non_default_thresholds
    assert "min_coverage" not in report.non_default_thresholds
    assert "folds" not in report.non_default_thresholds
    assert "VARSAYILAN DISI ESIKLER" not in report.describe()


def test_a_fill_without_an_observation_is_a_loud_error():
    """Sessizce atlanirsa o marketin sacilimi toplama girmez, sigma
    KUCUK cikar ve t BUYUR - yani kapiyi KOLAYLASTIRAN yonde bir hata."""
    from polybot.shadow.engine import ShadowFill
    from datetime import datetime, timezone

    fill = ShadowFill(
        ts=datetime(2026, 1, 1, tzinfo=timezone.utc), market_id="hayalet",
        token_id="up", side="buy", price=0.5, shares=10.0,
        queue_ahead_at_placement=0.0)
    with pytest.raises(ValueError):
        pnl_null_sigma([fill], [])


def test_the_printed_bar_is_the_bar_the_decision_used(tmp_path):
    """Rapor MODUL sabitini degil KARARIN kullandigi esigi basmali.

    `min_pnl_t_stat` gevsetilmisken modul sabitini basmak, raporu
    sessizce yalanci yapardi - ve damga olmasa fark edilmezdi.
    """
    archive = build_archive(tmp_path, _plans(600, 0.18, 0.20, 1.5, True, 3))
    config = GateConfig(
        min_pnl_t_stat=1.0,
        research=ResearchConfig(now=last_range_end(600) + timedelta(seconds=60)))
    try:
        report = run_proof_gate(archive, config)
    finally:
        archive.close()
    assert report.min_pnl_t_stat == 1.0
    line = next(x for x in report.describe().splitlines()
                if x.startswith("shadow PnL"))
    assert "esik 1.00" in line
    # t = sqrt(3) = 1.73 > 1.0 -> gevsetilmis baride anlamlilik saglanir,
    # ama damga bunu SOYLER.
    assert GateFailure.SHADOW_PNL_NOT_SIGNIFICANT not in report.failures
    assert "min_pnl_t_stat" in report.non_default_thresholds


def test_zero_required_markets_is_rejected_not_treated_as_enough():
    """`required_markets=0` olsaydi kapi sifir gozlemle de "yeterli veri"
    der ve ilk sart bir kosula degil bir yazim hatasina baglanirdi."""
    with pytest.raises(ValueError):
        GateConfig(required_markets=0)
    with pytest.raises(ValueError):
        GateConfig(min_coverage=0.0)
    with pytest.raises(ValueError):
        GateConfig(quote_margin=0.6)


def test_no_order_is_placed_against_a_grid_bounded_one_sided_book():
    """Izgara kenarindaki tek tarafli defterde KOTASYON VERILEMEZ.

    Alis 0.999'da ve satis tarafi izgarada yoksa, defteri iyilestiren bir
    maker emri de yoktur: alis icin 0.999'un ustu, satis icin 0.999'un
    kendisi gerekirdi ve ikisi de gecersiz. Bu bir VERI EKSIGI degil bir
    KARARDIR - market gozlem olarak sayilir (piyasanin kotasyonu tek tick
    genisliginde bilinir), ama emirsiz kalir.

    Alternatif - `quote_for`i 1.0'lik bir "satis" ile cagirmak - orada
    `ValueError` uretirdi; yani kapi, olctugu markette carpardi.
    """
    obs = _observation(book_bid=0.999, book_ask=1.0, book_sides="bid_only")
    assert build_orders([obs], GateConfig()) == {}


def test_quote_rejects_a_crossed_book():
    with pytest.raises(ValueError):
        quote_for(0.5, 0.6, 0.4, margin=0.02, tick=0.001, size=10.0)


# --------------------------------------------------------------------- CLI

def test_cli_prints_the_shortfall_and_exits_nonzero(tmp_path, capsys):
    """`python -m polybot.research.proof_gate` bugun "YETERSIZ VERI" der
    ve SIFIR DISI doner - bir CI adimi kapinin gectigini ciktiyi
    ayristirmadan, cikis koduyla anlayabilmeli."""
    archive = build_archive(tmp_path, _plans(12, 0.25, 0.25, None, True))
    archive.close()
    code = main(["--data-dir", str(tmp_path), "--no-diagnostics"])
    out = capsys.readouterr().out
    assert code == 1
    assert "GECMEDI" in out
    assert "12 / 500 market" in out


def test_cli_refuses_to_invent_an_archive(tmp_path):
    """Yanlis calisma dizininden calistirilan bir kapi, bos bir arsiv
    uydurup "0 market" dememeli - dosya yoksa GURULTULU patlamali."""
    with pytest.raises(FileNotFoundError):
        main(["--data-dir", str(tmp_path / "yok")])


# ------------- piyasa Brier'i TEKLIFIN KAYNAGINA gore ayrilir -------------

def _bucketed(n, *, sides, age_s, market_prob, model_prob=0.5, outcome=1):
    return [_observation(market_id=f"{sides}-{age_s}-{i}", book_sides=sides,
                         book_age_s=age_s, market_prob=market_prob,
                         model_prob=model_prob, outcome=outcome)
            for i in range(n)]


def test_market_brier_is_split_by_the_source_of_the_quote():
    """Anlik teklif ile 29,5 saniye bayat teklif AYNI SAYIYA girmemeli.

    Bayat bir piyasa teklifi daha az bilgilidir; ikisi karistiginda
    "piyasa Brier'i" satiri modele YAPAY bir ustunluk verebilir ve bunu
    okuyan hicbir sey goremez. Kapinin GECME KOSULU degismiyor - yalnizca
    rapor, hangi kovadan ne cikti diye soruyor.
    """
    obs = (_bucketed(4, sides="two_sided", age_s=0.5, market_prob=0.9)
           + _bucketed(4, sides="two_sided", age_s=25.0, market_prob=0.6)
           + _bucketed(2, sides="bid_only", age_s=0.5, market_prob=0.99))
    buckets = brier_by_bucket(obs)

    assert buckets["cift_tarafli_taze"].n == 4
    assert buckets["cift_tarafli_taze"].market_brier == pytest.approx(0.01)
    assert buckets["cift_tarafli_bayat"].n == 4
    assert buckets["cift_tarafli_bayat"].market_brier == pytest.approx(0.16)
    assert buckets["tek_tarafli_taze"].n == 2
    assert buckets["tek_tarafli_taze"].market_brier == pytest.approx(0.0001)


def test_the_fresh_bucket_boundary_is_inclusive():
    """Sinirin KENDISI taze sayilir; bir hucre otesi bayat.

    ADI ARTIK ZORLADIGI SEYI SOYLUYOR. Onceki adi ("... is the book
    sampling cadence") sinirin `book_sample_hz`ten turedigini IDDIA
    ediyordu ama yalnizca `FRESH_BOOK_AGE_S` ile `FRESH_BOOK_AGE_S+0.01`
    karsilastiriyordu: denetim sabiti 2,0'dan 20,0'a tasidi ve bu test
    gecmeye devam etti. Kadans baginin kendisini
    `test_the_fresh_bucket_boundary_is_derived_from_the_sampling_cadence`
    zorluyor.
    """
    obs = (_bucketed(1, sides="two_sided", age_s=FRESH_BOOK_AGE_S,
                     market_prob=0.9)
           + _bucketed(1, sides="two_sided", age_s=FRESH_BOOK_AGE_S + 0.01,
                       market_prob=0.9))
    buckets = brier_by_bucket(obs)
    assert buckets["cift_tarafli_taze"].n == 1
    assert buckets["cift_tarafli_bayat"].n == 1


def test_the_report_names_the_buckets_and_says_when_they_diverge(tmp_path):
    """Kovalar arasinda anlamli fark varsa rapor bunu ACIKCA yazar."""
    report = _gate_with_n_markets(tmp_path, n=24)
    mixed = tuple(_bucketed(30, sides="two_sided", age_s=0.5, market_prob=0.95)
                  + _bucketed(30, sides="two_sided", age_s=25.0,
                              market_prob=0.5))
    text = replace(report, observations=mixed).describe()

    assert "cift_tarafli_taze" in text
    assert "cift_tarafli_bayat" in text
    # 0.0025 ile 0.25 arasinda: kapinin 1. kosulunda olculen farkin
    # (0.12326 vs 0.11312) kat kat ustunde.
    assert "AYRISIYOR" in text


def test_close_buckets_are_not_announced_as_a_divergence(tmp_path):
    report = _gate_with_n_markets(tmp_path, n=24)
    same = tuple(_bucketed(30, sides="two_sided", age_s=0.5, market_prob=0.9)
                 + _bucketed(30, sides="two_sided", age_s=25.0,
                             market_prob=0.9))
    text = replace(report, observations=same).describe()
    assert "AYRISIYOR" not in text
    assert BUCKET_BRIER_GAP > 0.0


def test_bucketing_does_not_touch_the_gate_verdict(tmp_path):
    """Rapor ayristi, KAPI ayni kaldi: esikler ve sonuc degismez."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.passed is True
    assert report.market_brier == pytest.approx(0.20)
    # Kovalarin toplami gozlemlerin tamami: hicbir gozlem kova disinda
    # kalmaz, yani ayristirma bir alt kume secimi DEGILDIR.
    buckets = brier_by_bucket(report.observations)
    assert sum(b.n for b in buckets.values()) == report.sample_size


def test_one_sided_quotes_are_split_by_age_too(tmp_path):
    """Izgara kenarindaki tek tarafli defter de TAZE/BAYAT ayrilmali.

    Duzeltmenin hedefi tam bu karisimdi: 0,2 saniyelik bir defterle 29,5
    saniyelik bir defter ayni bilgiyi TASIMAZ. Iki tarafli kotasyonlarda
    ayrildi, tek taraflida ayrilmadi - yani ayni kusur bir kova asagida
    yasamaya devam ediyordu.
    """
    obs = (_bucketed(3, sides="bid_only", age_s=0.2, market_prob=0.9)
           + _bucketed(5, sides="ask_only", age_s=29.5, market_prob=0.6))
    buckets = brier_by_bucket(obs)

    assert buckets["tek_tarafli_taze"].n == 3
    assert buckets["tek_tarafli_taze"].market_brier == pytest.approx(0.01)
    assert buckets["tek_tarafli_bayat"].n == 5
    assert buckets["tek_tarafli_bayat"].market_brier == pytest.approx(0.16)
    assert "tek_tarafli" not in buckets


def test_the_one_sided_freshness_boundary_is_the_two_sided_one(tmp_path):
    """Tek sayi, iki kovada AYNI sinirla ayrilir: ikinci bir tazelik
    tanimi, raporu okuyanin hangi sinirdan bahsedildigini bilememesi
    demektir."""
    obs = (_bucketed(1, sides="bid_only", age_s=FRESH_BOOK_AGE_S,
                     market_prob=0.9)
           + _bucketed(1, sides="bid_only", age_s=FRESH_BOOK_AGE_S + 0.01,
                       market_prob=0.9))
    buckets = brier_by_bucket(obs)
    assert buckets["tek_tarafli_taze"].n == 1
    assert buckets["tek_tarafli_bayat"].n == 1


def test_known_buckets_are_reported_even_when_empty():
    """BOS kova da doner: modelin/piyasanin HIC kotasyon uretmedigi
    bolge, raporu okuyan icin en degerli bilgidir.

    Olculen kosumda medyan defter yasi 12,8 saniye, taze esigi 2,0
    saniye: taze kova HIC bulunmayabilir. Atlanirsa rapor "tek kova"
    diyip susuyordu - yani kotasyonlarin %100'unun BAYAT oldugu kosum,
    en sakin satiri yazdiriyordu.
    """
    buckets = brier_by_bucket(_bucketed(4, sides="two_sided", age_s=25.0,
                                        market_prob=0.6))
    assert set(buckets) == {"cift_tarafli_taze", "cift_tarafli_bayat",
                            "tek_tarafli_taze", "tek_tarafli_bayat"}
    assert buckets["cift_tarafli_taze"].n == 0
    assert buckets["cift_tarafli_taze"].market_brier is None
    assert buckets["cift_tarafli_taze"].edge is None
    assert buckets["cift_tarafli_bayat"].n == 4


def test_a_run_with_only_stale_quotes_says_so_loudly(tmp_path):
    """Butun kotasyonlar bayatken rapor bunu ACIKCA yazmali.

    Eski hali "(tek kova - karsilastirilacak fark yok)" idi: olculebilir
    bir carpitmanin EN SAKIN cumlesi. Taze kotasyonun HIC olmadigi bir
    kosumda 1. sartin piyasa tarafi tek bir yastan geliyor demektir.
    """
    report = _gate_with_n_markets(tmp_path, n=24)
    stale = tuple(_bucketed(40, sides="two_sided", age_s=25.0,
                            market_prob=0.6))
    text = replace(report, observations=stale).describe()

    assert "n=0" in text
    assert "TEK KOVA" in text
    assert "cift_tarafli_taze" in text


def test_the_fresh_bucket_boundary_is_derived_from_the_sampling_cadence():
    """Sinir bir YORUMLA degil bir SAYIYLA defter kadansina bagli olmali.

    Denetim olctu: `FRESH_BOOK_AGE_S` 2,0'dan 20,0'a cikarildiginda
    butun kova testleri geciyordu - yani "tazelik" tanimi bir defter
    periyodundan YIRMI periyoda tasinabiliyor ve hicbir sey kipirdamiyor.
    `book_sample_hz` ile tek bag `proof_gate.py`'de bir yorumdu.

    Iki periyot: karar aninin kendi goruntusu en fazla bir periyot +
    jitter kadar eski olabilir.
    """
    from polybot.core.config import Config

    assert FRESH_BOOK_AGE_S == pytest.approx(2.0 / Config().book_sample_hz)


# ---- model piyasadan KAC KAT daha emin (gorunurluk aleti, kapi sarti degil)

def test_the_confidence_ratio_measures_confidence_not_agreement():
    """Ters yonlerde ayni KESINLIK, oran 1.0 verir.

    Model 0.99 / piyasa 0.01 siddetle ANLASMIYOR ama ikisi de ayni
    derecede emin. Bu sayi "ne kadar emin" sorusunu cevaplar; "ayni seyi
    mi soyluyorlar"i Brier cevapliyor. Tek sayida toplansalardi rapor
    ikisini de kaybederdi.
    """
    assert confidence_ratio(_observation(model_prob=0.99, market_prob=0.01)) \
        == pytest.approx(1.0)


def test_a_model_far_more_confident_than_the_market_is_counted():
    """Olculen ornek: model 0.000042, piyasa 0.035 - 800 kat daha emin,
    ve hicbir yerde isaretlenmiyordu."""
    loud = _observation(model_prob=0.000042, market_prob=0.035)
    quiet = _observation(model_prob=0.40, market_prob=0.50)
    assert confidence_ratio(loud) > MODEL_CONFIDENCE_RATIO_ALARM
    assert confidence_ratio(quiet) < MODEL_CONFIDENCE_RATIO_ALARM
    assert overconfident_count([loud, quiet]) == 1


def test_a_certain_model_against_an_uncertain_market_is_not_silently_finite():
    """Model tam 0.0/1.0 derken piyasa hala belirsizse oran SONSUZDUR;
    sonlu bir sayiya yuvarlamak en uc vakayi en sakin satira cevirirdi."""
    obs = _observation(model_prob=1.0, market_prob=0.6)
    assert confidence_ratio(obs) == math.inf
    assert overconfident_count([obs]) == 1


def test_the_report_says_loudly_when_the_model_outconfides_the_market(tmp_path):
    report = _gate_with_n_markets(tmp_path, n=24)
    loud = tuple(_bucketed(5, sides="two_sided", age_s=0.5, market_prob=0.5,
                           model_prob=0.0001))
    text = replace(report, observations=loud).describe()
    line = next(x for x in text.splitlines() if "daha emin" in x)
    assert "5" in line
    assert str(MODEL_CONFIDENCE_RATIO_ALARM) in line or "10" in line


def test_the_confidence_line_is_printed_even_when_nothing_crosses(tmp_path):
    """Sifir da BASILIR: satirin YOKLUGU ile "hicbiri asmadi" ayni
    goruntuyu uretirdi ve okuyan sakin olani gorurdu."""
    report = _gate_with_n_markets(tmp_path, n=24)
    calm = tuple(_bucketed(5, sides="two_sided", age_s=0.5, market_prob=0.5,
                           model_prob=0.45))
    text = replace(report, observations=calm).describe()
    line = next(x for x in text.splitlines() if "daha emin" in x)
    assert "0 gozlem" in line


def test_the_report_separates_requested_folds_from_the_folds_that_ran(tmp_path):
    """"4 dilim istendi, 3'u kostu" ile "3 dilim yapilandirildi" ayni
    satiri uretmemeli; kismi dusus GURULTULU gorunmeli."""
    report = _gate_with_n_markets(tmp_path, n=24)
    line = next(x for x in report.describe().splitlines()
                if x.startswith("walk-forward"))
    assert "istendi" in line
    assert "KOSTU" in line
    assert str(report.walk_forward.folds_requested) in line


# --- "ornek disi SECILDI" ile "ornek disi OLCULDU" AYNI SEY DEGIL --------

def test_condition_one_brier_is_labelled_as_the_set_it_was_measured_on(tmp_path):
    """Etiket, uzerinde durdugu SAYIYI anlatmali.

    `convention_selected_out_of_sample = True` dogruydu (secim son
    dilimin EGITIM penceresinde yapildi) ama 1. sartin Brier'i TUM
    gozlemler uzerinde, yani secimde kullanilan 4/5 DAHIL hesaplaniyor.
    Ornek-disi SECILMIS olmak, uzerinde durdugu sayiyi ornek-disi
    YAPMAZ.
    """
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.convention_selection.startswith("walk-forward")
    assert "TUM gozlem" in report.brier_scope
    text = report.describe()
    assert any("secim" in x and "walk-forward" in x
               for x in text.splitlines())
    assert any("Brier kapsami" in x for x in text.splitlines())


def test_a_genuinely_out_of_sample_brier_is_printed_next_to_condition_one(tmp_path):
    """Secim penceresinden SONRAKI gozlemler ayri ayri puanlanir ve
    rapora YAZILIR - kapi sartini degistirmeden."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.out_of_sample_n > 0
    assert report.out_of_sample_n < report.sample_size
    assert report.out_of_sample_model_brier is not None
    assert report.out_of_sample_market_brier is not None
    line = next(x for x in report.describe().splitlines()
                if "ornek disi Brier" in x)
    assert "kapi sartina GIRMEZ" in line
    # Kapinin karari HALA tum ornek uzerindeki sayiyla veriliyor.
    assert report.passed is True


def test_an_unselectable_walk_forward_says_the_choice_was_in_sample(tmp_path):
    """Walk-forward hic secemediginde secim ORNEK ICIDIR ve ornek-disi
    Brier OLCULEMEZ - "olculemedi" ile "olculdu" ayni gorunmez."""
    report = _gate_with_n_markets(tmp_path, n=24)
    assert report.walk_forward.folds == ()
    assert "ORNEK ICI" in report.convention_selection
    assert report.out_of_sample_n == 0
    assert report.out_of_sample_model_brier is None
    line = next(x for x in report.describe().splitlines()
                if "ornek disi Brier" in x)
    assert "olculemedi" in line


def test_the_report_prints_each_candidate_sigma_ratio_next_to_its_brier(tmp_path):
    """Brier, adaylarin URETTIGI SIGMA OLCEGI hakkinda hicbir sey
    soylemez; o olcek ayri bir soru ve ayri bir sutundur."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    text = report.describe()
    assert any("sigma orani geri=" in x for x in text.splitlines())
    assert any("SECILEN" in x for x in text.splitlines())
    assert any("sigma olcek yayilimi:" in x for x in text.splitlines())


def test_the_report_passes_no_selection_bias_verdict(tmp_path):
    """OLCULEN KUSUR: rapor "DIKKAT - SECIM YANLILIGI" basiyordu ve
    olculen veride o hukum tam da DOGRU CEVABI isaretliyordu (D4b
    ORAKUL orani 0.8730, izgaranin en dusugunden bile dusuk). Olcum
    kalir, hukum GITMELI."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    line = next(x for x in report.describe().splitlines()
                if "sigma olcek yayilimi:" in x)
    assert "SECIM YANLILIGI:" not in line
    assert "yanlilik" not in line
    # OLCUM YERINDE DURUYOR: hangi eksende olculdugu satirin kendisinde.
    assert "GERIYE" in line and "ILERIYE" in line


def test_the_sigma_ratio_line_carries_the_ratios_own_n(tmp_path):
    """OLCULEN KUSUR: satir `n={observations} ... sigma orani={ratio}`
    basiyordu ve o `n` BASKA bir soruyu cevapliyordu - Brier'in egitim
    boyunu. Oran ise yalnizca gerceklesmis sigma referansi OLCULEBILEN
    alt kumenin medyani; referansi olculemeyen gozlem DUSMUYOR, sessizce
    oranin disinda kaliyor.

    Iki sayi AYRI AYRI basilmali: 400 gozlemin 20'sinde olculmus bir
    medyan, 400 marketin ozelligi gibi okunamaz."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    lines = [x for x in report.describe().splitlines()
             if "sigma orani geri=" in x]
    assert lines
    for line, score in zip(lines, report.walk_forward.selection_scores):
        assert f"n={score.observations}" in line
        # ORANIN KENDI `n`i, Brier'inkinden AYRI bir alanda.
        assert f"sigma n={score.sigma_realized_n}/{score.observations}" in line


# --- 1. sartin farki, kovalar arasi farktan KUCUKSE - EN USTE, GURULTULU --

def test_a_thin_condition_one_edge_against_diverging_buckets_is_flagged(tmp_path):
    """Gercek kosumda 1. sart 0.0101'lik bir farkla karara baglanmisti.

    Kovalar arasi piyasa Brier farki o buyuklugun ustundeyse, olculen
    ustunluk tazelik handikabindan geliyor OLABILIR - ve rapor bunu
    okuyanin ilk gordugu yerde soylemeli.
    """
    report = _gate_with_n_markets(tmp_path, n=24)
    mixed = tuple(_bucketed(30, sides="two_sided", age_s=0.5,
                            market_prob=0.95)
                  + _bucketed(30, sides="two_sided", age_s=25.0,
                              market_prob=0.5))
    text = replace(report, observations=mixed,
                   model_brier=0.11312, market_brier=0.12326).describe()
    head = text.splitlines()[:3]
    assert any("TAZELIK HANDIKABI" in x for x in head), head


def test_a_wide_condition_one_edge_is_not_flagged(tmp_path):
    """Fark kovalar arasi farktan BUYUKSE handikap aciklamasi yetmez;
    satir basilmaz, yoksa okuyan onu gormemeyi ogrenir."""
    report = _gate_with_n_markets(tmp_path, n=24)
    mixed = tuple(_bucketed(30, sides="two_sided", age_s=0.5,
                            market_prob=0.95)
                  + _bucketed(30, sides="two_sided", age_s=25.0,
                              market_prob=0.5))
    text = replace(report, observations=mixed,
                   model_brier=0.10, market_brier=0.80).describe()
    assert "TAZELIK HANDIKABI" not in text


def test_close_buckets_do_not_raise_the_handicap_flag(tmp_path):
    report = _gate_with_n_markets(tmp_path, n=24)
    same = tuple(_bucketed(30, sides="two_sided", age_s=0.5, market_prob=0.9)
                 + _bucketed(30, sides="two_sided", age_s=25.0,
                             market_prob=0.9))
    text = replace(same and report, observations=same,
                   model_brier=0.11312, market_brier=0.11313).describe()
    assert "TAZELIK HANDIKABI" not in text


# ---- damga MODUL SABITLERINI de kapsar ----------------------------------

def test_a_changed_module_constant_is_stamped_too(tmp_path, monkeypatch):
    """Damga yalnizca dataclass alanlarini kapsiyordu.

    Inceleme sirasinda diskte gercekten `FRESH_BOOK_AGE_S = 20.0`
    duzenlemesi gorundu ve DAMGASIZ geciyordu: modul sabitinde "deger"
    ile "varsayilan" ayni sey oldugu icin `fields(obj)` karsilastirmasi
    hicbir sey bulamaz.
    """
    import polybot.research.proof_gate as pg

    monkeypatch.setattr(pg, "FRESH_BOOK_AGE_S", 20.0)
    report = _gate_with_n_markets(tmp_path, n=24)
    stamped = dict(report.non_default_thresholds)
    assert "proof_gate.FRESH_BOOK_AGE_S" in stamped
    assert "2.0" in stamped["proof_gate.FRESH_BOOK_AGE_S"]
    assert "VARSAYILAN DISI ESIKLER" in report.describe()


def test_a_changed_shadow_engine_default_is_stamped(tmp_path, monkeypatch):
    """`ShadowEngine`in varsayilanlari da kapsama girer: kararma esigi
    gevsetilmis bir kosum, varsayilan esikli bir kosum gibi OKUNMAMALI."""
    import polybot.shadow.engine as engine

    monkeypatch.setattr(engine, "DEFAULT_MAX_BOOK_STALENESS_S", 300.0)
    report = _gate_with_n_markets(tmp_path, n=24)
    assert "shadow.engine.DEFAULT_MAX_BOOK_STALENESS_S" \
        in report.non_default_thresholds


def test_the_stamp_says_what_it_covers(tmp_path, monkeypatch):
    """Kapsamini soylemeyen bir damga, kapsamadigi sey hakkinda YANLIS
    GUVENCE verir."""
    import polybot.research.proof_gate as pg

    monkeypatch.setattr(pg, "BUCKET_BRIER_GAP", 0.5)
    report = _gate_with_n_markets(tmp_path, n=24)
    head = report.describe().splitlines()[:4]
    assert any("damga kapsami" in x for x in head), head
    assert any("modul sabiti" in x for x in head), head


def test_the_report_counts_the_markets_the_sigma_guard_NEVER_JUDGED(tmp_path):
    """sigma'nin dis referansi `len(vol_ticks)-1 >= 30` iken uretiliyor;
    altinda referans YOK, guard HUKUM VERMEZ ve MARKET DUSMEZ.

    Kac marketin guard'siz gectigi HICBIR YERDE sayilmiyordu - yani
    "guard bakti ve temiz buldu" ile "guard hic bakamadi" ayni sessiz
    goruntuyu uretiyordu. Satir HER ZAMAN basilir: yoklugu ile "hicbiri
    guard'siz gecmedi" ayni sey degildir."""
    import polybot.pricing.fair_value as fv

    report = _gate_with_n_markets(tmp_path, n=24)
    line = next(x for x in report.describe().splitlines()
                if "sigma dis referansi" in x)
    unjudged = sum(1 for o in report.observations
                   if o.sigma_realized_ratio is None)
    measured = len(report.observations) - unjudged
    assert f"{measured}/{len(report.observations)}" in line
    assert f"{unjudged}" in line
    # Esik ADIYLA/SAYISIYLA satirda: okuyan neden olculemedigini
    # sormak zorunda kalmasin.
    assert str(fv.MIN_REALIZED_REFERENCE_RETURNS) in line


def test_at_scale_the_tail_bar_is_measured_on_the_EDGE_not_the_pnl():
    """40'tan cok maruziyetli markette kuyruk `normal_tail(edge/sigma)`.

    `edge = sum E(x - p)` YALNIZCA maruziyetten gelir: marketin kendi
    fiyatina gore yakalanan marji, rebate'i ve ucreti ICERMEZ. `t =
    pnl/sigma` ucunu de icerir. Yani `MIN_PNL_T_STAT` 3. sarta TEK
    degil IKI bar koyuyor - `t >= 2` ve (kuyruk esigi uzerinden)
    `edge/sigma >= 2` - ve ikisi AYNI SAYI DEGILDIR."""
    exposures = {
        f"m{i}": MarketExposure(exposure=10.0, market_prob=0.4, outcome=1)
        for i in range(EXACT_TAIL_MAX_MARKETS + 5)
    }
    tail, method = null_tail_probability(exposures)
    assert method == TAIL_NORMAL
    edge = sum(e.exposure * (e.outcome - e.market_prob)
               for e in exposures.values())
    variance = sum(e.exposure * e.exposure * e.market_prob
                   * (1.0 - e.market_prob) for e in exposures.values())
    assert tail == pytest.approx(normal_tail(edge / math.sqrt(variance)))
    # `kuyruk <= alpha` ILE `edge/sigma >= MIN_PNL_T_STAT` AYNI SEY -
    # ve bu, `normal_tail`in KESIN AZALAN olmasina dayaniyor.
    #
    # OLCULEN KUSUR: bu satir bir donem `normal_tail(MIN_PNL_T_STAT) ==
    # approx(normal_tail(MIN_PNL_T_STAT))` yaziyordu, yani `x == x`.
    # Yorumun kilitledigini soyledigi sey HIC SINANMIYORDU: `normal_tail`
    # sabit dondurse de o satir yesil kalirdi. "Alan-kapsama testi hicbir
    # sey iddia etmiyordu" diye acilan commit serisinin ICINDE duruyordu.
    alpha = normal_tail(MIN_PNL_T_STAT)
    # SINIR: esitlik tarafi `<=` icine giriyor, yani tam `t = 2` GECER.
    assert alpha == pytest.approx(normal_tail(MIN_PNL_T_STAT))
    # KESIN AZALAN - sinirin iki yaninda.
    assert normal_tail(MIN_PNL_T_STAT + 1e-9) < alpha
    assert normal_tail(MIN_PNL_T_STAT - 1e-9) > alpha
    # ...ve bu yerel bir tesaduf degil: izgaradaki HER adim kuyrugu
    # kucultuyor.
    grid = [-1.0, 0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 6.0]
    tails = [normal_tail(t) for t in grid]
    assert all(a > b for a, b in zip(tails, tails[1:])), tails
    # ESDEGERLIGIN IKI YONU DE: esigin ustundeki bir `t` kuyrugu esigin
    # ALTINA, altindaki bir `t` USTUNE dusuruyor. Tek yon sinansaydi
    # "daha sıkı" ile "esdeger" ayni satira cokerdi.
    assert normal_tail(MIN_PNL_T_STAT + 0.5) < alpha
    assert normal_tail(MIN_PNL_T_STAT - 0.5) > alpha


def test_the_two_bars_of_condition_three_are_not_the_same_number(tmp_path):
    """Gercek bir kosumda `t` ile kuyrugun ima ettigi `t` AYRISIR - ve
    BU KOSUMDA BAGLAYAN `t`DIR.

    Aradaki fark tam olarak `sum E_m (p_m - dolum) + rebate - ucret`;
    isareti kosuma gore degisir ve SIKI OLANI baglar. `MIN_PNL_T_STAT`in
    gerekcesi bir donem 2.0'i tek bir "bar" diye sunuyordu, sonra da
    "`pnl > edge` oldugu icin kuyruk KESINLIKLE daha siki" diyordu -
    ikincisi de YANLISTI ve bu test o cumlenin gercegini kilitliyor:
    kotasyon modelin fiyatindan `margin` geride ama defteri IYILESTIREN
    bir fiyata konuyor, yani kenari olan bir model mid'in ICINDEN kote
    eder ve mid'in OTE tarafinda dolar. Bu kosumda 600 emrin 600'u mid'in
    `pnl < edge` tarafindaydi.

    Iki sayi da rapora AYRI alanlarda giriyor; bu test ikisinin ayni
    sayiya cokmedigini zorluyor."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.shadow_pnl_tail_method == TAIL_NORMAL
    assert report.shadow_pnl_t is not None
    assert report.shadow_pnl_tail is not None
    # Kuyrugun esigi `t` esiginin ZATEN IMA ETTIGI sayi - ayri bir knob
    # yok. Deger de ADIYLA kilitli: sessizce degisirse bu satir duser.
    assert report.shadow_pnl_tail_alpha == normal_tail(MIN_PNL_T_STAT)
    assert report.shadow_pnl_tail_alpha == 0.022750131948179216
    # Ama olculen iki sayi ayni degil: `t` ile kuyrugun `t`si ayrisir.
    implied = normal_tail(report.shadow_pnl_t)
    assert implied > 0.0
    assert abs(report.shadow_pnl_tail / implied - 1.0) > 1e-6
    # VE HANGISININ BAGLADIGI YAZILI - yon sinanmasaydi "ayrisiyorlar"
    # cumlesi iki ZIT gercegi de karsilardi.
    #
    # `normal_tail` kesin azalan, yani kuyruk KUCULDUKCE ima ettigi `t`
    # BUYUR. Olculen kuyruk `normal_tail(t)`den KUCUKSE `edge/sigma >
    # pnl/sigma`, yani (b) sarti (a)dan daha RAHAT saglaniyor ve
    # BAGLAYAN (a)dir - "pnl > edge oldugu icin kuyruk daha siki"
    # cumlesinin TERSI. Bu kosumda olan budur.
    assert report.shadow_pnl_tail < implied, (
        f"kuyruk={report.shadow_pnl_tail} >= t'nin ima ettigi {implied}: "
        f"bu kosumda `edge > pnl` ve kuyruk barinin GEVSEK oldugu iddiasi "
        f"tutmuyor")
    # Ve rapor IKISINI DE basar - tek sayi basilsaydi hangi barin
    # bagladigi gorunmezdi.
    text = report.describe()
    assert "bos hipotez kuyrugu=" in text
    assert f"esik {MIN_PNL_T_STAT:.2f}" in text


def test_the_stamp_scope_sentence_is_printed_WITHOUT_a_stamp_too(tmp_path):
    """OLCULEN KUSUR: kapsam cumlesi `if self.non_default_thresholds:`
    blogunun ICINDEYDI.

    Kendi yorumu ("baslikta damga yoksa okuyan 'butun esikler varsayilan'
    diye okur") tam da DAMGASIZ kosumu tarif ediyor - ama o kosumda satir
    HIC BASILMIYORDU. Yani cumle, yalnizca baska bir esik ZATEN
    bozulmusken gorunuyordu: en cok gerektigi yerde susuyordu.
    """
    import polybot.research.proof_gate as pg

    report = _gate_with_n_markets(tmp_path, n=24)
    assert dict(report.non_default_thresholds) == {}
    text = report.describe()
    assert "VARSAYILAN DISI ESIKLER" not in text
    head = text.splitlines()[:4]
    assert any("damga kapsami" in x for x in head), head
    # KAPSAM DISI kalanlar ADIYLA yazili: "kapsam" cumlesi neyi
    # kapsadigini soyleyip neyi KAPSAMADIGINI sessiz birakirsa,
    # kapsamadigi sey hakkinda yine yanlis guvence verir.
    for name in pg.UNCERTIFIED_MODULE_THRESHOLDS:
        assert name in text, name


def test_the_constants_the_stamp_calls_uncovered_are_really_uncovered():
    """Kapsam disi listesi CURUYEBILIR: bir sabit onay listesine
    alindiginda burada da durursa, damga kapsadigi seyi kapsamiyor diye
    yazar. Ikisi de yaniltici; bag testle zorlaniyor."""
    import polybot.research.proof_gate as pg

    assert pg.UNCERTIFIED_MODULE_THRESHOLDS
    for name in pg.UNCERTIFIED_MODULE_THRESHOLDS:
        assert name not in pg._CERTIFIED_MODULE_THRESHOLDS, name
        prefix, attr = name.rsplit(".", 1)
        # Modul haritasi TEK KAYNAKTAN: burada ikinci bir elle tutulan
        # kopya dursaydi, listeye giren yeni bir on ek burada KeyError
        # verene kadar iki yer ayrisirdi.
        module = pg._THRESHOLD_MODULES[prefix]
        # Sabit GERCEKTEN var: silinmis bir adi "kapsam disi" diye
        # saymak, olmayan bir riski varmis gibi gostermek olurdu.
        assert hasattr(module, attr), name


# Damga kapsaminin DISINDA kalmasi BILEREK kabul edilen sayisal modul
# sabitleri - ADIYLA ve GEREKCESIYLE.
#
# Bir sabitin iki listenin de disinda kalmasi, damganin var olus
# sebebinin tersidir: `_non_default_thresholds` yalnizca BILDIGI adlari
# karsilastirir, yani bilmedigi bir sabit gevsetildiginde rapor SAKIN
# kalir. Bu yuzden "ne onayli ne kapsam disi" hali bir TEST tarafindan
# yasaklandi; kasitli istisna burada, gerekcesiyle durur.
_STAMP_SCOPE_EXEMPT = {
    "proof_gate.PRICE_TICK":
        "`calibration.CLOB_PRICE_TICK`in TAKMA ADI (`PRICE_TICK = "
        "CLOB_PRICE_TICK`), ayri bir knob DEGIL. Kaynak sabit onay "
        "listesinde duruyor ve degistirildiginde damga ORADAN basilir; "
        "takma ad da damgalansaydi tek bir degisiklik iki satir uretir "
        "ve okuyan iki ayri esik degistigini sanardi.",
}


def _numeric_module_constants(module) -> dict[str, object]:
    """`module`un KENDI dosyasinda tanimlanan SAYISAL modul sabitleri.

    KAYNAKTAN taranir (`ast`), `vars()`tan DEGIL: `vars()` ice aktarilan
    adlari da dondurur ve baska bir modulun sabiti burada "tanimlanmis"
    gibi sayilirdi. Deger yine CANLI modulden okunur, yani takma adlar
    (`PRICE_TICK = CLOB_PRICE_TICK`) da gorunur.

    OZEL (`_` ile baslayan) SKALERLER DE SAYILIR - kendi diffimde
    bulunan sessizlik: ilk yazimda yalnizca acik adlar taraniyordu ve
    `shadow.engine._PRICE_TOL` (1e-9, defter seviyelerinin ESIT
    sayildigi tolerans) iki listenin de disinda kaliyordu. "Hicbir
    sayisal modul sabiti kapsam disi kalamaz" cumlesi o haliyle YANLIS
    GUVENCEYDI: alt cizgi bir knob'u knob olmaktan cikarmaz.

    Sayisal ESLEME yalnizca ACIK adlarda acilir (`FEE_RATES` ->
    `shadow.fees.FEE_RATES[crypto]`): onay listesi zaten bu adi
    kullaniyor ve yeni bir ucret kategorisi damgasiz kalmamali. Ozel
    esleme DISARIDA cunku damganin KENDI defterleri
    (`_CERTIFIED_MODULE_THRESHOLDS`) sayisal eslemedir ve kendi kendini
    otuz satir halinde sayardi - bu kasitli ve BILINEN bir sinir.
    """
    import ast
    from collections.abc import Mapping
    from pathlib import Path

    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target,
                                                           ast.Name):
            targets = [node.target.id]
        else:
            continue
        names.extend(t for t in targets if t.lstrip("_").isupper())

    def numeric(value) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    found: dict[str, object] = {}
    for name in names:
        value = getattr(module, name)
        if numeric(value):
            found[name] = value
        elif (not name.startswith("_") and isinstance(value, Mapping)
                and value and all(numeric(v) for v in value.values())):
            for key, item in value.items():
                found[f"{name}[{key}]"] = item
    return found


def test_the_weak_reference_knob_is_stamped(tmp_path, monkeypatch):
    """`SIGMA_SCALE_MIN_REFERENCE_SHARE` degistirilirse rapor DAMGA BASAR.

    OLCULEN KUSUR: sabit `1.01`e cekildiginde 400/400 gozlemli bir
    kosumda bile sigma olcek yayilimi satirina "DAYANAK ZAYIF" notu
    eklenir - ama rapor `[VARSAYILAN DISI ESIKLER]` BASMAZ, `damga
    kapsami` satiri onu SAYMAZ ve damganin dokuz testi yesil kalirdi.
    """
    import polybot.research.calibration as cal
    import polybot.research.proof_gate as pg

    monkeypatch.setattr(cal, "SIGMA_SCALE_MIN_REFERENCE_SHARE", 1.01)
    report = _gate_with_n_markets(tmp_path, n=24)
    stamped = dict(report.non_default_thresholds)
    key = "calibration.SIGMA_SCALE_MIN_REFERENCE_SHARE"
    assert key in stamped, stamped
    assert "1.01" in stamped[key]
    assert "0.5" in stamped[key]
    assert "VARSAYILAN DISI ESIKLER" in report.describe()
    assert key in pg._CERTIFIED_MODULE_THRESHOLDS


def test_no_numeric_module_constant_escapes_BOTH_lists():
    """Bir esik ne ONAYLI ne KAPSAM DISI olabilir - ucuncu hal YOK.

    OLCULEN KUSUR: `calibration.SIGMA_SCALE_MIN_REFERENCE_SHARE` (o
    zamanki adiyla `SELECTION_BIAS_MIN_REFERENCE_SHARE`) iki listenin de
    disindaydi. `1.01`e cekildiginde 400/400 gozlemli - yani mumkun olan
    EN GUCLU dayanakli - bir kosumun satirina bile "DAYANAK ZAYIF" notu
    eklenir, rapor damga BASMAZ ve damgaya ait testlerin HEPSI yesil
    kalir.

    ELLE SENKRON COZUM DEGIL - kusur zaten elle senkrondan dogdu. Bu test
    dort degil, iki listenin ADLADIGI HER modulu tarar ve her sayisal
    modul sabitini bir listede bulmak zorundadir.
    """
    import polybot.research.proof_gate as pg

    known = (set(pg._CERTIFIED_MODULE_THRESHOLDS)
             | set(pg.UNCERTIFIED_MODULE_THRESHOLDS)
             | set(_STAMP_SCOPE_EXEMPT))
    missing: list[str] = []
    for prefix, module in pg._THRESHOLD_MODULES.items():
        for name in _numeric_module_constants(module):
            full = f"{prefix}.{name}"
            if full not in known:
                missing.append(full)
    assert not missing, (
        f"hicbir listede olmayan sayisal modul sabit(ler)i: {sorted(missing)}. "
        f"Ya `_CERTIFIED_MODULE_THRESHOLDS`e (damgalansin) ya "
        f"`UNCERTIFIED_MODULE_THRESHOLDS`e (kapsam disi oldugu YAZILSIN) "
        f"ya da kasitliysa `_STAMP_SCOPE_EXEMPT`e GEREKCESIYLE yazin.")


def test_the_stamp_scope_exemption_list_cannot_rot():
    """Izin listesi de curur: silinmis ya da sonradan onaylanmis bir ad
    icin gerekce tasimak, kapsam disi bir sabiti sessiz birakmak kadar
    yaniltici - okuyan var olmayan bir istisnayi gercek sanar."""
    import polybot.research.proof_gate as pg

    live = {f"{prefix}.{name}"
            for prefix, module in pg._THRESHOLD_MODULES.items()
            for name in _numeric_module_constants(module)}
    for name, reason in _STAMP_SCOPE_EXEMPT.items():
        assert name in live, f"artik var olmayan sabit icin istisna: {name}"
        assert name not in pg._CERTIFIED_MODULE_THRESHOLDS, name
        assert name not in pg.UNCERTIFIED_MODULE_THRESHOLDS, name
        assert len(reason) > 40, name


def test_every_module_named_by_the_two_lists_is_actually_scanned():
    """Tarayicinin modul haritasi da ELLE tutulamaz: iki listeye yeni bir
    modul on eki girip haritaya girmezse, o modulun butun sabitleri
    taramanin DISINDA kalir ve ustteki test sessizce hicbir sey olcmez."""
    import polybot.research.proof_gate as pg

    # `shadow.fees.FEE_RATES[crypto]` -> `shadow.fees`: koseli parantez
    # icinde nokta YOK, yani son nokta her zaman on eki ayirir.
    prefixes = {name.rsplit(".", 1)[0]
                for name in (*pg._CERTIFIED_MODULE_THRESHOLDS,
                             *pg.UNCERTIFIED_MODULE_THRESHOLDS)}
    assert prefixes <= set(pg._THRESHOLD_MODULES), (
        f"haritada olmayan modul on ek(ler)i: "
        f"{sorted(prefixes - set(pg._THRESHOLD_MODULES))}")


def test_every_covered_module_constant_has_a_certified_value():
    """Onay listesinde OLMAYAN bir canli sabit sessizce kapsam disinda
    kalmaz - damgalanir. Bu test o kuralin kendisini kilitliyor."""
    import polybot.research.proof_gate as pg

    live = pg._live_module_thresholds()
    assert set(live) == set(pg._CERTIFIED_MODULE_THRESHOLDS)
    for name, value in live.items():
        assert value == pg._CERTIFIED_MODULE_THRESHOLDS[name], name


def test_an_uncertified_module_constant_is_stamped_as_such(monkeypatch):
    import polybot.research.proof_gate as pg

    monkeypatch.setattr(
        pg, "_live_module_thresholds",
        lambda: {**pg._CERTIFIED_MODULE_THRESHOLDS, "yeni.ESIK": 7})
    stamped = pg._non_default_thresholds(GateConfig())
    assert "ONAY LISTESINDE YOK" in stamped["yeni.ESIK"]


# ---- KENDI DIFFIMDE BULUNAN SESSIZLIKLER --------------------------------

def test_an_unmeasurable_tail_is_not_labelled_with_a_method_it_never_used():
    """Net pozisyonu olan market yokken kuyruk HIC hesaplanmaz.

    Ilk yazimda bu durum `yontem=normal` yaziyordu: "normal yaklasimi
    kullandim" ile "hicbir sey hesaplayamadim" ayni satiri uretiyordu ve
    insanin gordugu surum sakin olandi.
    """
    exposures = {
        "a": MarketExposure(exposure=0.0, market_prob=0.5, outcome=1),
    }
    tail, method = null_tail_probability(exposures)
    assert tail is None
    assert method == TAIL_UNMEASURED


def test_a_budget_exhausted_exact_tail_says_so_instead_of_saying_normal():
    """"Sinirin ustundeydi, bilerek normal kullandim" ile "tam kuyrugu
    denedim ve BASARAMADIM" ayni etiketi tasimamali."""
    exposures = {
        f"m{i}": MarketExposure(exposure=1.0 + i, market_prob=0.5,
                                outcome=i % 2)
        for i in range(30)
    }
    tail, method = null_tail_probability(exposures, node_budget=1)
    assert method == TAIL_NORMAL_BUDGET
    assert tail is not None


def test_a_walk_forward_that_never_entered_the_loop_is_not_called_clean(tmp_path):
    """0 dilim kostu, 0 dilim dustu - ama sebep "her sey yolunda" DEGIL."""
    report = _gate_with_n_markets(tmp_path, n=24)
    assert report.walk_forward.folds == ()
    assert dict(report.walk_forward.folds_dropped) == {}
    line = next(x for x in report.describe().splitlines()
                if "dilim" in x and ("HIC girilmedi" in x
                                     or "dusen dilim yok" in x))
    assert "HIC girilmedi" in line


def test_every_TAIL_name_is_in_the_canonical_tuple():
    """Yeni bir kuyruk yontemi `TAIL_METHODS`e GIRMEK ZORUNDA.

    Kendi diffimde bulunan sessizlik: `coverage_audit`in bayat
    sayimlarini duzeltip yapisal onlem koyarken, AYNI KUSURUN
    `proof_gate`teki ornekleri kapsam disinda kalmisti - yani onlem,
    kapsamadigi dosya hakkinda yanlis guvence veriyordu. Olculen:
    `GateFailure` docstring'i "dordu birden" diyordu ve ON IKI kod
    vardi; modul basligi "DORT AYRI SEBEP" diyordu; kuyruk yontemleri
    blogu "DORT AYRI AD" diyordu (bu sonuncusu O AN dogruydu, ama elle
    tutuldugu icin ayni sekilde bayatlayabilirdi).
    """
    import ast
    from pathlib import Path

    import polybot.research.proof_gate as pg

    tree = ast.parse(Path(pg.__file__).read_text(encoding="utf-8"))
    declared = {t.id for node in tree.body if isinstance(node, ast.Assign)
                for t in node.targets
                if isinstance(t, ast.Name) and t.id.startswith("TAIL_")
                and t.id != "TAIL_METHODS"}
    values = {getattr(pg, name) for name in declared}
    assert values == set(pg.TAIL_METHODS), (
        f"yalnizca sabitte {sorted(values - set(pg.TAIL_METHODS))}, "
        f"yalnizca tuple'da {sorted(set(pg.TAIL_METHODS) - values)}")
    assert len(set(pg.TAIL_METHODS)) == len(pg.TAIL_METHODS)


# --- ILERIYE donuk sigma referansi: "sigma fazla kucuk mu"nun EKSENI ------
#
# Rapor bir donem bu soruyu GERIYE donuk referansla cevapliyormus gibi
# okunuyordu. Iki eksen AYRI SATIRLARDA durmali ve HER BIRI hangi
# soruyu cevapladigini KENDISI soylemeli; aksi halde okuyan birini
# otekinin cevabi sanar (bkz. docs/ARASTIRMA_SECIM_YANLILIGI.md).

def test_the_forward_sigma_line_is_always_printed(tmp_path):
    """Satirin YOKLUGU ile "olculdu ve temiz" ayni goruntuyu uretirdi."""
    report = _gate_with_n_markets(tmp_path, n=24)
    line = next(x for x in report.describe().splitlines()
                if "sigma ILERIYE donuk referans" in x)
    assert "olculemedi" in line or "medyan" in line


def test_the_forward_sigma_line_carries_its_own_n(tmp_path):
    """Medyan yalnizca referansi OLCULEBILEN alt kumeden gelir; o alt
    kumenin boyu satirin KENDISINDE durmali."""
    report = _gate_with_n_markets(tmp_path, n=24)
    line = next(x for x in report.describe().splitlines()
                if "sigma ILERIYE donuk referans" in x)
    measured = sum(1 for o in report.observations
                   if o.sigma_forward_ratio is not None)
    assert f"{measured}/{len(report.observations)}" in line


def test_the_two_sigma_reference_lines_say_which_question_they_answer(
        tmp_path):
    """BIR SAYI IKI SORUYA CEVAP VERMEZ. Geriye donuk satir
    "kumelenmenin ne kadari yakalandi", ileriye donuk satir "sigma fazla
    kucuk mu" sorusunu cevaplar - ve ikisi de bunu YAZILI soyler."""
    text = _gate_with_n_markets(tmp_path, n=24).describe().splitlines()
    backward = next(x for x in text if x.startswith("sigma dis referansi")
                    or "sigma dis referansi" in x)
    forward = next(x for x in text if "sigma ILERIYE donuk referans" in x)
    assert backward is not forward
    assert "GERIYE" in backward
    assert "fazla kucuk" in forward
    # Ileriye donuk satir, okuyani geriye donuk satira YANLISLIKLA
    # gondermez: iki satir birbirinin yerine gecmez.
    assert "GERIYE donuk referans bu soruyu CEVAPLAMAZ" in forward


def test_each_candidate_row_carries_both_sigma_references(tmp_path):
    """Adaylar iki eksende de karsilastirilabilmeli; biri basilip oteki
    gizlenseydi okuyan tek orani iki sorunun da cevabi sanardi."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    lines = [x for x in report.describe().splitlines()
             if "sigma orani geri=" in x]
    assert lines
    for line, score in zip(lines, report.walk_forward.selection_scores):
        assert "geri=" in line and "ileri=" in line
        assert f"ileri n={score.sigma_forward_n}/{score.observations}" in line


# --- eski guard'in yerine gecen IKI OLCUM -------------------------------
#
# `sigma_far_from_realized` bir DUSURME sebebiydi ve yanlis eksendeydi
# (bkz. `fair_value.MIN_SIGMA_PER_SQRT_S`). Dusurme gitti; onun tasidigi
# BILGI gitmedi ve iki AYRI satira bolundu - biri bandin hangi tarafinin
# asildigini, oteki fiyatin kayan noktada doygunlasip doygunlasmadigini
# sayar. Ikisi tek satirda toplansaydi, eski guard'in ayirt edemedigi
# ikilik raporun icine tasinirdi.

def test_the_report_counts_each_side_of_the_realized_band_separately(tmp_path):
    """OLCULEN KUSUR: canli kosumda 5 market `sigma_far_from_realized`
    ile dusmustu ve hangi TARAFTAN dustukleri sonradan ogrenilemedi -
    tek sayac iki bambaska arizayi (donmus akis / mikroyapi gurultusu)
    topluyordu."""
    from polybot.pricing.fair_value import (
        SIGMA_REALIZED_BAND_HIGH, SIGMA_REALIZED_BAND_LOW)

    report = _gate_with_n_markets(tmp_path, n=24)
    line = next(x for x in report.describe().splitlines()
                if "sigma GERIYE donuk bant" in x)
    below = sum(1 for o in report.observations
                if o.sigma_realized_ratio is not None
                and o.sigma_realized_ratio < SIGMA_REALIZED_BAND_LOW)
    above = sum(1 for o in report.observations
                if o.sigma_realized_ratio is not None
                and o.sigma_realized_ratio > SIGMA_REALIZED_BAND_HIGH)
    assert f"ALTINDA {below}" in line
    assert f"USTUNDE {above}" in line
    # ARTIK BIR DUSURME SEBEBI DEGIL, ve satir bunu SOYLUYOR.
    assert "DUSURMEZ" in line
    assert "sigma_far_from_realized" not in report.describe()


def test_the_report_counts_prices_that_saturated_to_zero_or_one(tmp_path):
    """VARYANS POZITIFKEN TAM 0.0/1.0 BIR OLASILIK DEGIL, KAYAN NOKTA
    DOYGUNLUGUDUR - ve canli arsivde 212 olculen gozlemin 11'inde
    gercekten oluyor. Hicbir yerde sayilmiyordu.

    KAPI SARTI DEGIL: "sonucu gercekten belirlenmis market" ile "donmus
    akis" ayni z'yi uretir ve ikisini ayiran bir olcu YOK. Sayilmasi
    ise sart.
    """
    report = _gate_with_n_markets(tmp_path, n=24)
    line = next(x for x in report.describe().splitlines()
                if "doygun fiyat" in x)
    saturated = sum(1 for o in report.observations
                    if o.model_prob <= 0.0 or o.model_prob >= 1.0)
    assert f"{saturated}/{len(report.observations)}" in line
    if saturated:
        assert line.startswith("DIKKAT")


def test_both_new_lines_are_always_printed(tmp_path):
    """Satirin YOKLUGU ile "olculdu ve temiz" ayni goruntuyu uretirdi."""
    text = _gate_with_n_markets(tmp_path, n=24).describe()
    assert sum(1 for x in text.splitlines()
               if "sigma GERIYE donuk bant" in x) == 1
    assert sum(1 for x in text.splitlines() if "doygun fiyat" in x) == 1


# --- DOGRUDAN SINAV: guven - dogruluk, HICBIR VOL REFERANSI OLMADAN ------
#
# "sigma fazla kucuk mu" sorusu bir vol referansi olmadan da
# cevaplanabilir ve bu, `Brier(c) = a(1-c)^2 + (1-a)c^2` ozdesliginin
# dogrudan olcusudur (docs/ARASTIRMA_SECIM_YANLILIGI.md, D1: gercek
# sigma'da ortalama guven 0.9224 ve dogruluk 0.9224, fark -0.0000).
# POZITIF = model fazla EMIN, NEGATIF = fazla CEKINGEN.

def test_the_confidence_gap_is_derived_from_the_observations_alone():
    """Elle turetilmis deger; ciktidan OKUNMADI.

    Dort gozlem: p = 0.9 / 0.9 / 0.8 / 0.6, sonuclar 1 / 0 / 1 / 1.
    guven = (0.9 + 0.9 + 0.8 + 0.6) / 4 = 0.80
    dogruluk: 1. dogru, 2. YANLIS, 3. dogru, 4. dogru = 0.75
    bosluk = +0.05 -> model fazla EMIN.
    """
    from polybot.research.proof_gate import confidence_gap

    rows = [_observation(model_prob=0.9, outcome=1),
            _observation(model_prob=0.9, outcome=0),
            _observation(model_prob=0.8, outcome=1),
            _observation(model_prob=0.6, outcome=1)]
    gap = confidence_gap(rows)
    assert gap is not None
    assert gap.n == 4
    assert gap.confidence == pytest.approx(0.80)
    assert gap.accuracy == pytest.approx(0.75)
    assert gap.gap == pytest.approx(0.05)


def test_a_timid_model_produces_a_negative_confidence_gap():
    """Isaret IKI YONLU olmak zorunda: "fazla emin" ile "fazla cekingen"
    ayni sayinin iki ucudur ve biri gorunmezse okuyan tek yonlu bir alet
    sanir."""
    from polybot.research.proof_gate import confidence_gap

    rows = [_observation(model_prob=0.6, outcome=1) for _ in range(10)]
    gap = confidence_gap(rows)
    assert gap.gap == pytest.approx(-0.4)


def test_the_confidence_gap_cannot_be_measured_without_observations():
    from polybot.research.proof_gate import confidence_gap
    assert confidence_gap([]) is None


def test_the_confidence_gap_line_is_always_printed_with_both_scopes(tmp_path):
    """Satirin YOKLUGU ile "olculdu ve sifir" ayni goruntuyu uretirdi.

    IKI KAPSAM, IKI SAYI, HER BIRI KENDI `n`I ILE: tum gozlemler
    (secim penceresi DAHIL) ve gercekten ornek-disi TEST dilimi. Tek
    sayi basilsaydi okuyan hangi kume uzerinde durdugunu bilemezdi -
    `Brier model` / `ornek disi Brier` ciftiyle ayni gerekce.
    """
    report = _gate_with_n_markets(tmp_path, n=24)
    line = next(x for x in report.describe().splitlines()
                if "guven - dogruluk" in x)
    assert f"n={report.sample_size}" in line
    assert "TEST dilimi" in line
    assert "kapi sartina GIRMEZ" in line.lower() or "KAPI SARTI DEGIL" in line


def test_the_confidence_gap_line_gets_loud_when_it_is_big(tmp_path):
    """Yeterince buyuk bir bosluk GURULTULU soylenmeli."""
    from polybot.research.proof_gate import CONFIDENCE_GAP_ALARM

    report = _gate_with_n_markets(tmp_path, n=24)
    line = next(x for x in report.describe().splitlines()
                if "guven - dogruluk" in x)
    gap = report.confidence_gap
    assert gap is not None
    if abs(gap.gap) > CONFIDENCE_GAP_ALARM:
        assert line.startswith("DIKKAT")
    else:
        assert not line.startswith("DIKKAT")
    # Esik HER DALDA satirda yazili: okuyan neye gore gurultulu
    # oldugunu sormak zorunda kalmasin.
    assert f"{CONFIDENCE_GAP_ALARM:.2f}" in line


def test_the_confidence_gap_is_not_a_gate_condition(tmp_path):
    """GORUNURLUK ALETI, KAPI SARTI DEGIL. Bosluk ne kadar buyurse
    buyusun `passed` ve `failures` ondan ETKILENMEZ - satir yalnizca
    GURULTULENIR."""
    from polybot.research.proof_gate import ConfidenceGap

    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.passed is True
    loud = replace(report,
                   confidence_gap=ConfidenceGap(600, 0.99, 0.50, 0.01),
                   out_of_sample_confidence_gap=ConfidenceGap(
                       120, 0.99, 0.50, 0.02))
    line = next(x for x in loud.describe().splitlines()
                if "guven - dogruluk" in x)
    assert line.startswith("DIKKAT")
    assert "+0.4900" in line
    # KAPININ KARARI DEGISMEDI.
    assert loud.passed is True
    assert loud.failures == ()
    assert not any("guven" in r for r in loud.reasons)


# --------------------------------- brief 3: bosluk KENDI s.h.'si ile basilsin

def test_the_confidence_gap_carries_its_own_standard_error():
    """Bosluk TEK BASINA okunamaz: yaninda KENDI sacilimi durmali.

    OLCULEN KUSUR: bir kosumda tek bir DILIMIN boslugu (+0.0000) "model
    kusursuz kalibre" diye okundu; ayni kosumun TUM ornegindeki bosluk
    +0.0206 (t=+1.92) ve kesif dilimindeki +0.0296 (t=+2.17) idi. Sayi
    dogruydu, TASIDIGI IDDIA yanlisti - cunku yaninda ne `n`ini asan bir
    sacilim ne de bir `t` duruyordu.

    ELLE TURETILDI, ciktidan OKUNMADI. Gozlem basina fark
    `d_i = max(p, 1-p) - 1{dogru}`:

        p=0.9 sonuc 1 -> 0.9 - 1 = -0.1
        p=0.9 sonuc 0 -> 0.9 - 0 = +0.9
        p=0.8 sonuc 1 -> 0.8 - 1 = -0.2
        p=0.6 sonuc 1 -> 0.6 - 1 = -0.4

    ortalama = +0.05; sapmalar -0.15/+0.85/-0.25/-0.45, kareler toplami
    1.01; ornek varyansi 1.01/3, s.h. = sqrt(1.01/3)/2.
    """
    from polybot.research.proof_gate import confidence_gap

    rows = [_observation(model_prob=0.9, outcome=1),
            _observation(model_prob=0.9, outcome=0),
            _observation(model_prob=0.8, outcome=1),
            _observation(model_prob=0.6, outcome=1)]
    gap = confidence_gap(rows)
    expected_se = math.sqrt(1.01 / 3.0) / 2.0
    assert gap.se == pytest.approx(expected_se)
    assert gap.t == pytest.approx(0.05 / expected_se)


def test_a_single_observation_has_no_spread_and_says_so():
    """`n=1`de ornek sacilimi YOKTUR - 0.0 yazmak "olctuk ve sifir cikti"
    demek olurdu ve tek gozlemlik bir bosluk sonsuz `t` uretirdi."""
    from polybot.research.proof_gate import confidence_gap

    gap = confidence_gap([_observation(model_prob=0.9, outcome=1)])
    assert gap.n == 1
    assert gap.se is None
    assert gap.t is None


def test_a_zero_spread_gap_is_not_the_same_as_an_unmeasurable_one():
    """IKI AYRI GERCEKLIK: "tek gozlem, sacilim YOK" ile "cok gozlem,
    hepsinde AYNI fark". Ikisi de `t` uretmez ama ayni sey degildir."""
    from polybot.research.proof_gate import confidence_gap

    rows = [_observation(model_prob=0.6, outcome=1) for _ in range(10)]
    gap = confidence_gap(rows)
    assert gap.gap == pytest.approx(-0.4)
    assert gap.se == 0.0          # olculdu ve TAM sifir
    assert gap.t is None          # ama `t` yine de tanimsiz


def test_each_confidence_gap_scope_prints_its_own_n_and_spread(tmp_path):
    """IKI KAPSAM, IKI TAM SATIR. Birinin sayisi otekinin yerine
    okunamamali: her kapsam KENDI `n`i, KENDI s.h.'si ve KENDI `t`si ile
    basilir."""
    from polybot.research.proof_gate import ConfidenceGap

    report = _gate_with_n_markets(tmp_path, n=24)
    gap = report.confidence_gap
    assert gap is not None and gap.se is not None
    line = next(x for x in report.describe().splitlines()
                if "guven - dogruluk" in x)
    whole, _ = line.split("TEST dilimi")
    assert f"n={gap.n}" in whole
    assert f"s.h.={gap.se:.4f}" in whole
    assert "t=" in whole

    # IKI KAPSAM DOLUYKEN: her satir KENDI ucluSunu tasir ve birinin
    # sayilari otekinde GORUNMEZ.
    both = replace(report,
                   confidence_gap=ConfidenceGap(700, 0.90, 0.80, 0.0100),
                   out_of_sample_confidence_gap=ConfidenceGap(
                       200, 0.70, 0.65, 0.0250))
    line = next(x for x in both.describe().splitlines()
                if "guven - dogruluk" in x)
    whole, test_slice = line.split("TEST dilimi")
    assert "n=700" in whole and "s.h.=0.0100" in whole and "t=+10.00" in whole
    assert "n=200" not in whole and "s.h.=0.0250" not in whole
    assert "n=200" in test_slice and "s.h.=0.0250" in test_slice
    assert "t=+2.00" in test_slice
    assert "n=700" not in test_slice


def test_an_unmeasurable_t_says_WHICH_kind_of_unmeasurable(tmp_path):
    """`t` yoksa SEBEBI yazilir: `n<2` mi, yoksa sacilim TAM SIFIR mi."""
    from polybot.research.proof_gate import ConfidenceGap

    report = _gate_with_n_markets(tmp_path, n=24)
    single = replace(report,
                     confidence_gap=ConfidenceGap(1, 0.9, 1.0, None),
                     out_of_sample_confidence_gap=ConfidenceGap(
                         40, 0.9, 1.0, 0.0))
    line = next(x for x in single.describe().splitlines()
                if "guven - dogruluk" in x)
    whole, test_slice = line.split("TEST dilimi")
    assert "n<2" in whole
    assert "TAM SIFIR" in test_slice


# ------------------- brief 1: kapinin VARSAYDIGI eksen veride varye etti mi

def _obs_at(index: int, *, window_s: float, lead_s: float,
            horizon_s: float = 900.0):
    """Ufku, TWAP penceresini ve karar gecikmesini ACIKCA secen bir gozlem."""
    start = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(
        seconds=index * 10_000)
    end = start + timedelta(seconds=horizon_s)
    return _observation(
        market_id=f"mx{index}", range_start=start, range_end=end,
        decided_at=end - timedelta(seconds=window_s + lead_s))


def test_a_single_valued_axis_is_named_as_UNTESTED_not_as_measured():
    """OLCULEN KUSUR: arsivdeki 3956/3956 markette `twap_window_s = 60`
    ve karar ani HER ZAMAN `range_end - 90 s` idi. Tezin tamami varyansin
    kubik cokmesiydi - yani kenarin gelmesi beklenen yer `c`nin degistigi
    yerdi - ve o eksen veride HIC VARYE ETMEDI. Kapi bunu SOYLEMEDI."""
    from polybot.research.proof_gate import (
        AXIS_DECISION_GAP, AXIS_TWAP_WINDOW, axis_coverage,
    )

    rows = [_obs_at(i, window_s=60.0, lead_s=30.0) for i in range(5)]
    windows = {o.market_id: 60.0 for o in rows}
    found = {a.spec: a for a in axis_coverage(rows, windows)}

    w = found[AXIS_TWAP_WINDOW]
    assert w.n == 5 and w.unmeasured == 0
    assert w.distinct == 1 and w.values == (60.0,)
    assert w.varied is False

    c = found[AXIS_DECISION_GAP]
    assert c.distinct == 1 and c.values == (30.0,)
    assert c.varied is False


def test_an_axis_that_really_varies_is_not_called_untested():
    from polybot.research.proof_gate import AXIS_TWAP_WINDOW, axis_coverage

    rows = [_obs_at(0, window_s=60.0, lead_s=30.0),
            _obs_at(1, window_s=120.0, lead_s=30.0)]
    windows = {"mx0": 60.0, "mx1": 120.0}
    found = {a.spec: a for a in axis_coverage(rows, windows)}
    w = found[AXIS_TWAP_WINDOW]
    assert w.distinct == 2 and w.varied is True
    assert w.lo == 60.0 and w.hi == 120.0


def test_an_unreadable_axis_is_not_the_same_as_an_untested_one():
    """"Eksen okunamadi" ile "eksen tek degerli" AYNI SATIRI uretmemeli:
    birincisi bir veri eksigi, ikincisi bir SINAMA eksigi."""
    from polybot.research.proof_gate import AXIS_TWAP_WINDOW, axis_coverage

    rows = [_obs_at(i, window_s=60.0, lead_s=30.0) for i in range(3)]
    found = {a.spec: a for a in axis_coverage(rows, {})}
    w = found[AXIS_TWAP_WINDOW]
    assert w.n == 0 and w.unmeasured == 3
    assert w.distinct == 0 and w.varied is False
    assert w.lo is None and w.hi is None


def test_the_report_prints_every_thesis_axis_and_says_which_were_untested(
        tmp_path):
    """HER ZAMAN BASILIR ve tek degerli eksen ADIYLA "SINANMADI" der."""
    from polybot.research.proof_gate import THESIS_AXES

    report = _gate_with_n_markets(tmp_path, n=24)
    text = report.describe()
    assert "veride GERCEKTEN varye etti mi" in text
    for spec in THESIS_AXES:
        assert spec.name in text, spec.name
    # Sentetik arsivin tamami W=60, c=30, ufuk=900 - yani UC eksen de
    # tek degerli ve UCU DE bunu SOYLEMEK zorunda.
    untested = [line for line in text.splitlines()
                if "BU EKSEN SINANMADI" in line]
    assert len(untested) == len(THESIS_AXES), text
    assert any("60" in line for line in untested)
    assert any("30" in line for line in untested)
    assert any("900" in line for line in untested)


def test_untested_axes_are_named_next_to_the_four_conditions(tmp_path):
    """"dort sartin dordu de saglandi" cumlesi, HIC SINANMAMIS eksenlerin
    yaninda tek basina durursa yaniltir."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.passed is True
    text = report.describe()
    line = next(x for x in text.splitlines() if "dort sartin dordu" in x)
    assert "SINANMAMIS" in line, line


def test_the_axis_block_is_not_a_gate_condition(tmp_path):
    """GORUNURLUK ALETI. Uc eksenin ucu de sinanmamisken kapi yine de
    GECEBILIR - bu satirlar hicbir sarta girmez."""
    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.passed is True
    assert report.failures == ()
    assert all(not a.varied for a in report.axis_coverage)


def test_the_out_of_scope_axis_list_cannot_rot():
    """Kapsam disi eksen listesi de CURUR: kapsama alinmis bir eksen
    hala "kapsam disi" diye yazilirsa okuyan olculen bir seyi
    olculmemis sanar - damganin kapsam cumlesiyle ayni gerekce."""
    import polybot.research.proof_gate as pg

    assert pg.AXES_OUT_OF_SCOPE
    names = {spec.name for spec in pg.THESIS_AXES}
    for name, reason in pg.AXES_OUT_OF_SCOPE:
        assert name not in names, name
        assert len(reason) > 30, name


def test_the_report_names_the_axes_it_does_NOT_cover(tmp_path):
    """Neyi kapsadigini soyleyip neyi kapsamadigini susan bir blok,
    kapsamadigi sey hakkinda YANLIS GUVENCE verir."""
    import polybot.research.proof_gate as pg

    report = _gate_with_n_markets(tmp_path, n=24)
    text = report.describe()
    assert "KAPSAM DISI EKSENLER" in text
    for name, _ in pg.AXES_OUT_OF_SCOPE:
        assert name in text, name


# ------------- brief 4: "dolum orani=0.000" HANGI sifir - raporda AYRI AYRI

def test_the_report_says_WHICH_zero_a_zero_fill_rate_is(tmp_path):
    """OLCULEN KUSUR: `dolum orani=0.000` iki bambaska gercekligi ayni
    gosteriyordu - "kimse gelmedi" ve "herkes ustumuzden gecti". Canli
    kosumda 455 emrin 229'unda (%50,3) piyasa seviyemizin ICINDEN
    gecmisti; motorun aradigi "tam seviyede baski" 0 emirde olustu.

    HER KOVA HER ZAMAN BASILIR, BOS OLANLAR DA: `tam_seviyemizde_baski`
    kovasinin SIFIR olmasi, motorun kuralinin fiilen BAGLAYICI oldugunun
    kanitidir ve atlanirsa o kanit gorunmez olur.
    """
    from polybot.shadow.engine import FILL_CHANCES

    report = _gate_with_n_markets(tmp_path, n=24)
    text = report.describe()
    assert "dolum sansi" in text
    for name in FILL_CHANCES:
        assert str(name) in text, name


def test_the_fill_chance_block_carries_its_own_magnitudes(tmp_path):
    """"Seviyemiz asildi" ile "rekabetci degildik" BIRER SAYI DEGIL birer
    BUYUKLUK tasir: ilki kac hisse ustumuzden gectigini, ikincisi en
    yakin karsi baskinin kac dolar uzakta oldugunu. Adet tek basina
    ikisini de ayirt ettirmez."""
    from polybot.shadow.engine import FillChance, OrderFillChance

    report = _gate_with_n_markets(tmp_path, n=24)
    loud = replace(report, shadow_fill_chances=(
        OrderFillChance("m0", "up0", "buy", 0.40,
                        str(FillChance.LEVEL_CROSSED), 1234.0, None),
        OrderFillChance("m1", "up1", "buy", 0.40,
                        str(FillChance.NOT_COMPETITIVE), 0.0, 0.061),
        OrderFillChance("m2", "up2", "buy", 0.40,
                        str(FillChance.NOT_COMPETITIVE), 0.0, 0.021),
        OrderFillChance("m3", "up3", "buy", 0.40,
                        str(FillChance.NO_FLOW), 0.0, None),
    ))
    text = loud.describe()
    # KOVA SATIRLARI YALNIZCA SAYAR - buyukluk tasimazlar.
    for name in (FillChance.LEVEL_CROSSED, FillChance.NOT_COMPETITIVE,
                 FillChance.NO_FLOW):
        row = next(x for x in text.splitlines() if str(name) in x)
        assert "hisse" not in row and "$" not in row, row

    crossed = next(x for x in text.splitlines()
                   if "seviyemizin ICINDEN gecen baski" in x)
    assert "1/4 emir" in crossed
    assert "1234" in crossed
    assert "GERCEKTE DOLARDIK" in crossed

    weak = next(x for x in text.splitlines()
                if "en yakin YANLIS TARAF baskisi" in x)
    # `rekabetci_degildik` kovasindaki IKI emrin medyani:
    # (0.021 + 0.061) / 2 = 0.041
    assert "rekabetci_degildik kovasi" in weak
    assert "n=2" in weak
    assert "0.0410" in weak


def test_the_fill_chance_block_is_not_a_gate_condition(tmp_path):
    """GORUNURLUK ALETI. Emirlerin tamami "seviyemiz asildi" kovasinda
    olsa bile kapinin karari DEGISMEZ - dolum modeli ayni kaldigi icin
    PnL de ayni kalir."""
    from polybot.shadow.engine import FillChance, OrderFillChance

    report = _gate_with(tmp_path, n=600, model_brier=0.18, market_brier=0.20,
                        shadow_pnl=15.0)
    assert report.passed is True
    loud = replace(report, shadow_fill_chances=tuple(
        OrderFillChance(f"m{i}", f"up{i}", "buy", 0.40,
                        str(FillChance.LEVEL_CROSSED), 100.0, None)
        for i in range(400)))
    assert loud.passed is True
    assert loud.failures == ()
    assert loud.shadow_pnl == report.shadow_pnl


# ------------- brief 2: kapinin SAYMADIGI ufuk AYRI bir TESHIS satiri olsun

def test_the_paired_brier_difference_carries_its_own_spread():
    """ELLE TURETILDI. Gozlem basina eslesmis fark
    `d_i = (model-y)^2 - (piyasa-y)^2`:

        model 0.9 / piyasa 0.8 / y=1 -> 0.01 - 0.04 = -0.03
        model 0.2 / piyasa 0.5 / y=0 -> 0.04 - 0.25 = -0.21

    ortalama -0.12; sapmalar +0.09 / -0.09, kareler toplami 0.0162;
    ornek varyansi 0.0162, s.h. = sqrt(0.0162)/sqrt(2) = 0.09;
    t = -0.12 / 0.09.
    """
    from polybot.research.proof_gate import paired_brier

    rows = [_observation(model_prob=0.9, market_prob=0.8, outcome=1),
            _observation(model_prob=0.2, market_prob=0.5, outcome=0)]
    paired = paired_brier(rows)
    assert paired.n == 2
    assert paired.edge == pytest.approx(-0.12)
    assert paired.se == pytest.approx(0.09)
    assert paired.t == pytest.approx(-0.12 / 0.09)


def test_a_paired_difference_needs_two_observations_to_have_a_spread():
    from polybot.research.proof_gate import paired_brier

    assert paired_brier([]) is None
    one = paired_brier([_observation(model_prob=0.9, market_prob=0.8,
                                     outcome=1)])
    assert one.n == 1 and one.se is None and one.t is None


def test_the_report_names_the_horizon_it_counts_and_the_one_it_does_not(
        tmp_path):
    """Kapi yalnizca TEK bir ufku sayiyor (`wrong_horizon` ile dusen her
    market o ufkun disinda). Saymadigi ufuk hakkinda HICBIR SEY
    SOYLEMEMEK, o ufkun olculemedigi izlenimini verir."""
    from polybot.research.proof_gate import DIAGNOSTIC_HORIZONS_S

    report = _gate_with_n_markets(tmp_path, n=24)
    text = report.describe()
    assert "ufuk teshisi" in text
    counted = [h for h in report.horizon_diagnostics if h.counted_by_gate]
    assert len(counted) == 1
    assert counted[0].horizon_s == 900
    others = {h.horizon_s for h in report.horizon_diagnostics
              if not h.counted_by_gate}
    assert others == set(DIAGNOSTIC_HORIZONS_S)
    assert "[KAPI SARTI]" in text
    assert "[TESHIS - KAPI SARTINA GIRMEZ]" in text


def test_the_report_says_WHY_only_one_horizon_counts(tmp_path):
    report = _gate_with_n_markets(tmp_path, n=24)
    text = report.describe()
    assert "REQUIRED_MARKETS" in text
    assert "TEK bir Brier'de TOPLANMAZ" in text


def test_an_empty_diagnostic_horizon_says_so_instead_of_printing_nothing(
        tmp_path):
    """Satirin YOKLUGU ile "o ufukta market yok" ayni goruntuyu
    uretirdi; bu dosyadaki her sayacin kurali ayni."""
    report = _gate_with_n_markets(tmp_path, n=24)
    short = next(h for h in report.horizon_diagnostics
                 if not h.counted_by_gate)
    assert short.n == 0
    assert short.markets_seen == 0
    assert short.paired is None
    line = next(x for x in report.describe().splitlines()
                if f"{short.horizon_s} s" in x and "TESHIS" in x)
    assert "market yok" in line


def test_the_uncounted_horizon_is_MEASURED_not_just_dropped(tmp_path):
    """OLCULEN KUSUR: kapi 5 dakikalik marketleri `wrong_horizon` diye
    atiyordu ve o ufukta sonuc TARTISMASIZDI (model +0,00946 kaybediyor,
    t=+5,66, n=2519) - baktigi ufukta ise gurultu (+0,00184, t=+0,61).
    Kapinin HIC BAKMADIGI yerde en guclu sayi duruyordu.

    BU SATIR KAPI SARTINA GIRMEZ ve 15dk ile AYNI BRIER'DE TOPLANMAZ:
    iki ayri soru, iki ayri satir.
    """
    from tests.research.synthetic import SHORT_HORIZON_S

    long_plans = _plans(24, 0.25, 0.25, None, True)
    # Kisa ufukta model KASITLI olarak kotu: her market "coin" (0.25)
    # ama piyasa sonuca 0.1 uzakta (0.01). Fark eslesmis olarak
    # +0.24 - yani kapinin saymadigi ufukta model KAYBEDIYOR.
    short_plans = [MarketPlan("coin", "Up" if i % 2 == 0 else "Down",
                              0.9 if i % 2 == 0 else 0.1,
                              horizon_s=SHORT_HORIZON_S)
                   for i in range(12)]
    plans = long_plans + short_plans

    archive = build_archive(tmp_path, plans)
    try:
        report = run_proof_gate(archive, GateConfig(research=ResearchConfig(
            now=last_range_end(len(plans), plans) + timedelta(seconds=60))))
    finally:
        archive.close()

    # KAPININ SAYDIGI SAYI DEGISMEDI: kisa ufuk ornege girmedi.
    assert report.sample_size == 24
    assert report.model_brier == pytest.approx(0.25)

    short = next(h for h in report.horizon_diagnostics
                 if h.horizon_s == SHORT_HORIZON_S)
    assert short.counted_by_gate is False
    assert short.n == 12
    assert short.model_brier == pytest.approx(0.25)
    assert short.market_brier == pytest.approx(0.01)
    assert short.paired.edge == pytest.approx(0.24)
    # AYRI BRIER, AYRI `n`: iki ufuk hicbir yerde toplanmadi.
    assert short.n + report.sample_size != report.sample_size
    counted = next(h for h in report.horizon_diagnostics if h.counted_by_gate)
    assert counted.n == report.sample_size
    assert counted.model_brier == pytest.approx(report.model_brier)


def test_the_horizon_diagnostic_is_not_a_gate_condition(tmp_path):
    """Kapinin saymadigi ufukta model ne kadar kaybederse kaybetsin
    `passed` ve `failures` DEGISMEZ."""
    from tests.research.synthetic import SHORT_HORIZON_S

    long_plans = _plans(600, 0.18, 0.20, 15.0, True)
    short_plans = [MarketPlan("coin", "Up" if i % 2 == 0 else "Down",
                              0.9 if i % 2 == 0 else 0.1,
                              horizon_s=SHORT_HORIZON_S)
                   for i in range(8)]
    plans = long_plans + short_plans
    archive = build_archive(tmp_path, plans)
    try:
        report = run_proof_gate(archive, GateConfig(research=ResearchConfig(
            now=last_range_end(len(plans), plans) + timedelta(seconds=60))))
    finally:
        archive.close()

    short = next(h for h in report.horizon_diagnostics
                 if h.horizon_s == SHORT_HORIZON_S)
    assert short.n == 8
    assert short.paired.edge > 0.0        # model o ufukta KAYBEDIYOR
    assert report.passed is True
    assert report.failures == ()
    assert not any("ufuk" in r for r in report.reasons)


def test_a_diagnostic_horizon_says_WHY_its_markets_fell(tmp_path):
    """KENDI DIFFIMDE BULUNAN SESSIZLIK: teshis satiri yalnizca KAPSAMA
    oranini tasiyordu. Kapinin kendi ufku icin "dusen marketler (sebep ->
    adet)" blogu var; teshis ufkunda ayni bilgi tek bir orana cokuyordu ve
    okuyan "%85,5" ile "neden %85,5" arasindaki farki soramiyordu."""
    from types import MappingProxyType

    from polybot.research.proof_gate import HorizonDiagnostic, PairedBrier

    report = _gate_with_n_markets(tmp_path, n=24)
    row = HorizonDiagnostic(
        horizon_s=300, counted_by_gate=False, markets_seen=100, n=80,
        coverage=0.80, model_brier=0.11, market_brier=0.10,
        paired=PairedBrier(80, 0.01, 0.002),
        excluded=MappingProxyType({"no_resolution": 15, "stale_book": 5}),
    )
    loud = replace(report, horizon_diagnostics=(
        report.horizon_diagnostics[0], row))
    text = loud.describe()
    line = next(x for x in text.splitlines()
                if "300 s" in x and "dusenler" in x)
    assert "no_resolution=15" in line
    assert "stale_book=5" in line


def test_the_counted_horizon_does_not_repeat_the_drop_table(tmp_path):
    """Sayilan ufkun dusenleri raporda ZATEN var ("dusen marketler").
    Ikinci kez basilsaydi ayni sayi iki yerden okunur ve ayrisabilirdi;
    satir bunun yerine NEREYE bakilacagini soyluyor."""
    report = _gate_with_n_markets(tmp_path, n=24)
    line = next(x for x in report.describe().splitlines()
                if "900 s" in x and "KAPI SARTI" in x)
    assert "dusenler:" not in line
    assert "dusen marketler" in line          # NEREYE bakilacagini soyler
    # Sayilan ufkun dusen marketleri raporun KENDI blogunda: dusen yoksa
    # o blok "dusen market yok" der - satirin YOKLUGU ile karismaz.
    text = report.describe()
    assert ("dusen marketler (sebep -> adet):" in text
            or "dusen market yok" in text)


def test_the_two_magnitudes_say_WHICH_population_they_stand_on(tmp_path):
    """IKI BUYUKLUK, IKI AYRI POPULASYON - ve her biri hangisinin
    uzerinde durdugunu YAZAR.

      - ASILMA tum emirler uzerinden: kova onceligi `AT_LEVEL`i once
        aldigi icin tam seviyede de baski goren bir emir
        `seviyemiz_asildi` kovasina DUSMEZ ama seviyesi yine de
        asilmistir; `n` kova sayisindan BUYUK cikabilir.
      - MESAFE `rekabetci_degildik` kovasinin KENDI sorusudur: "gercekten
        rekabetci degildik" ancak yaninda bir uzaklik varsa bir sey
        soyler.
    """
    from polybot.shadow.engine import FillChance, OrderFillChance

    report = _gate_with_n_markets(tmp_path, n=24)
    loud = replace(report, shadow_fill_chances=(
        # TAM seviyede baski VAR - ama seviyesi de asilmis ve yanlis
        # tarafta baski da var. Kova `AT_LEVEL`, olculer YINE DE ham.
        OrderFillChance("m0", "up0", "buy", 0.40,
                        str(FillChance.AT_LEVEL), 500.0, 0.100),
        OrderFillChance("m1", "up1", "buy", 0.40,
                        str(FillChance.LEVEL_CROSSED), 300.0, None),
        OrderFillChance("m2", "up2", "buy", 0.40,
                        str(FillChance.NOT_COMPETITIVE), 0.0, 0.020),
    ))
    text = loud.describe()
    crossed = next(x for x in text.splitlines()
                   if "seviyemizin ICINDEN gecen baski" in x)
    assert "TUM emirler" in crossed
    assert "2/3 emir" in crossed          # kova sayisi 1, populasyon 2
    assert "800" in crossed               # 500 + 300, KIRPILMADAN

    weak = next(x for x in text.splitlines()
                if "en yakin YANLIS TARAF baskisi" in x)
    assert "rekabetci_degildik kovasi" in weak
    assert "n=1" in weak                  # 0.100 O KOVAYA ait DEGIL
    assert "0.0200" in weak


def test_an_empty_uncompetitive_bucket_is_not_reported_as_zero_distance(
        tmp_path):
    """O kovada emir yoksa mesafe OLCULEMEDI - 0.0000 $ yazmak "olctuk ve
    sifir cikti", yani "tam seviyedeydik" demek olurdu."""
    from polybot.shadow.engine import FillChance, OrderFillChance

    report = _gate_with_n_markets(tmp_path, n=24)
    loud = replace(report, shadow_fill_chances=(
        OrderFillChance("m0", "up0", "buy", 0.40,
                        str(FillChance.NO_FLOW), 0.0, None),
    ))
    weak = next(x for x in loud.describe().splitlines()
                if "en yakin YANLIS TARAF baskisi" in x)
    assert "OLCULEMEDI (sifir DEGIL)" in weak
