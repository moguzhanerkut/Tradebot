"""Gorev 7'nin sahiplendigi UC KARAR - tahminle degil OLCUMLE.

Uc soru da Faz 2 boyunca "muhtemelen boyle" diye tasindi. Burada ucu de
sayiya baglanir ve **veri cevabi vermeye yetmiyorsa bu da bir cevaptir** -
ustelik en sik dogru olani. "Olculemedi" ile "olculdu, fark yok" AYRI
sonuclardir ve ayri ayri raporlanir.

1. HANGI STRIKE KONVANSIYONU GERCEK (`compare_conventions`).
   Resolution metni "aralik basindaki fiyat" diyor, resolution KAYNAGI ise
   60 saniyelik TWAP stream'i. Ikisi de savunulabilir. Karsilastirma
   YALNIZCA ikisinin gercekten AYRISTIGI marketlerde anlamlidir: 60
   saniyelik pencerede tek tick varsa uretilen "TWAP" spot ile sayisal
   olarak AYNIDIR ve iki konvansiyon ayni Brier'i verir. O durumda dogru
   cumle "ikisi de ayni derecede iyi" degil, "veri ayrim yapacak kadar
   yogun degil"dir - bu yuzden ayrisan alt kumenin BUYUKLUGU de raporlanir.

2. LOG-FIYAT YAKLASIMI ONEMLI MI (`log_price_approximation`).
   `twap_digital` LOG fiyatlarin ortalamasini alir, Chainlink ise
   FIYATLARIN ortalamasini. Fark ikinci mertebedendir ve "%0.1-0.3'luk
   hareketlerde ihmal edilebilir" diye VARSAYILDI. Burada olculur. Karar
   icin onemli olan farkin buyuklugu degil, KAPANIS YONUNU degistirip
   degistirmedigidir: yonu hic degistirmiyorsa yaklasim bedavadir,
   degistiriyorsa Jensen duzeltmesi sart.

3. SIGMA BESLEME YOGUNLUGUNDAN KIRLENIYOR MU (`sigma_vs_density`).
   Gorev 5'in R1'i: calisma aninda hicbir sey bir cagirani `garch11_sigma`'ya
   ham duzensiz tick vermekten alikoyamaz, ve sapmanin yonu patlama
   sirasinda DUSUK sigma'dir - yani fiyat 0/1'e kayar ve model "bozuk"
   degil "daha emin" okunur. Bu yuzden sigma dagilimi tick yogunluguna
   KARSI cizilir. `EwmaVolModel` (sure agirlikli, desteklenen yol) ile
   `garch11_sigma`'nin ham tick'lerle YANLIS kullanimi yan yana olculur:
   ikisi arasindaki fark, kapatilan tuzagin buyuklugudur.
"""
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType

from polybot.core.types import PriceTick
from polybot.feed.rtds import symbols_for
from polybot.pricing.conventions import StrikeConvention, strike_from_ticks
from polybot.pricing.vol import garch11_sigma
from polybot.research.calibration import (
    Candidate,
    Observation,
    ResearchConfig,
    ResearchData,
    ticks_between,
    observations_for,
)
from polybot.store.writer import Archive

# Iki konvansiyonun "ayristigi" sayilmasi icin gereken en kucuk goreli
# strike farki. 1e-9 kayan nokta gurultusunun ustunde, BTC fiyatlarinda
# ~1e-4 dolar: gercek bir TWAP/spot farki bunun cok ustundedir.
STRIKE_DIFFERENCE_TOL = 1e-9

# Ayrisan alt kume bundan kucukse karsilastirma SONUC VERMEZ. 30 market,
# 0.05'lik bir Brier farkinin gurultuden ayrilabilmesi icin gereken en
# kucuk buyukluk mertebesidir; altinda "kazanan" ilan etmek zar atmaktir.
MIN_DIFFERING_MARKETS = 30

# Ham (duzensiz) tick'lerle GARCH capraz kontrolu icin parametreler.
# Duragan (alpha+beta<1) ve kripto icin tipik; amac dogru bir sigma
# uretmek DEGIL, YANLIS KULLANIMIN sapma yonunu olcmek - bu yuzden
# `dt_s` bilerek varsayilan 1.0'da birakilir, tam da bir cagiranin
# yapacagi hata budur.
# Kova ortancalari arasindaki orani "onemli" saymak icin esik. Sira
# korelasyonu TEK BASINA yeterli degil ve bu olculdu: sentetik bir kurguda
# EWMA sigma'si butun yogunluklarda 3.162e-05 cikarken Spearman +1.000
# veriyor - cunku sira korelasyonu BUYUKLUGU gormez, yalnizca siralamayi.
# Tek basina raporlansaydi ihmal edilebilir bir sapma "sigma yogunlukla
# tam iliskili" diye okunurdu. Iki sayi, iki ayri soru:
#   rho    -> tek yonlu bir iliski VAR MI
#   spread -> o iliski FIYATI DEGISTIRECEK KADAR BUYUK MU
SIGMA_SPREAD_TOL = 1.05

GARCH_OMEGA = 1e-10
GARCH_ALPHA = 0.10
GARCH_BETA = 0.85


# =====================================================================
#  Karar 1: hangi strike konvansiyonu gercek
# =====================================================================

@dataclass(frozen=True)
class ConventionScore:
    convention: str
    observations: int
    model_brier: float | None
    market_brier: float | None
    differing_observations: int
    differing_model_brier: float | None
    differing_market_brier: float | None


@dataclass(frozen=True)
class ConventionComparison:
    """Iki okumanin karsilastirmasi ve KARSILASTIRILABILIR alt kumenin boyu."""

    scores: tuple[ConventionScore, ...]
    common_markets: int
    differing_markets: int
    max_relative_strike_gap: float | None
    verdict: str

    def describe(self) -> str:
        lines = [
            "--- Karar 1: strike konvansiyonu ---",
            f"ortak market: {self.common_markets}, GERCEKTEN ayrisan: "
            f"{self.differing_markets}"
            + ("" if self.max_relative_strike_gap is None
               else f" (en buyuk goreli strike farki "
                    f"{self.max_relative_strike_gap:.3e})"),
        ]
        for s in self.scores:
            lines.append(
                f"  {s.convention:<14} n={s.observations:<5} "
                + "model=" + _fmt(s.model_brier)
                + " piyasa=" + _fmt(s.market_brier)
                + f" | ayrisan alt kume n={s.differing_observations} "
                + "model=" + _fmt(s.differing_model_brier)
                + " piyasa=" + _fmt(s.differing_market_brier)
            )
        lines.append(f"  SONUC: {self.verdict}")
        return "\n".join(lines)


def _fmt(value: float | None) -> str:
    return "yok" if value is None else f"{value:.5f}"


def _brier(rows: Sequence[Observation], which: str) -> float | None:
    if not rows:
        return None
    getter = (lambda o: o.model_prob) if which == "model" else (
        lambda o: o.market_prob)
    return sum((getter(o) - o.outcome) ** 2 for o in rows) / len(rows)


def compare_conventions(
    data: ResearchData, config: ResearchConfig
) -> ConventionComparison:
    """Iki konvansiyonu gerceklesen sonuclara karsi puanlar.

    KARSILASTIRMA ORTAK MARKETLERDE YAPILIR ve ayrica AYRISAN alt kumede
    tekrarlanir. Ikincisi olmadan sonuc yaniltici olurdu: ayni strike'i
    ureten marketler iki tarafa da ayni skoru yazar ve gercek farki
    seyreltir - yani veri seyreldikce iki konvansiyon "gitgide daha cok
    anlasiyor" gorunur.
    """
    conventions = tuple(config.conventions)
    per = {
        c: observations_for(data, Candidate(c, config.vol_halflife_s), config)
        for c in conventions
    }
    by_market: dict[str, dict[StrikeConvention, Observation]] = {}
    for c, obs_set in per.items():
        for obs in obs_set.observations:
            by_market.setdefault(obs.market_id, {})[c] = obs
    common = [m for m, d in by_market.items() if len(d) == len(conventions)]

    differing: list[str] = []
    max_gap: float | None = None
    for market_id in common:
        strikes = [by_market[market_id][c].strike for c in conventions]
        base = max(abs(s) for s in strikes) or 1.0
        gap = (max(strikes) - min(strikes)) / base
        max_gap = gap if max_gap is None else max(max_gap, gap)
        if gap > STRIKE_DIFFERENCE_TOL:
            differing.append(market_id)
    differing_set = set(differing)

    scores = []
    for c in conventions:
        rows = [by_market[m][c] for m in common]
        diff_rows = [by_market[m][c] for m in differing]
        scores.append(ConventionScore(
            convention=c.value,
            observations=len(rows),
            model_brier=_brier(rows, "model"),
            market_brier=_brier(rows, "market"),
            differing_observations=len(diff_rows),
            differing_model_brier=_brier(diff_rows, "model"),
            differing_market_brier=_brier(diff_rows, "market"),
        ))

    if len(conventions) < 2:
        verdict = "tek konvansiyon istendi; karsilastirma yapilmadi"
    elif not common:
        verdict = ("AYIRT EDILEMEZ: hicbir market iki konvansiyonun da "
                   "fiyatlayabildigi hale gelmedi")
    elif not differing_set:
        verdict = (
            f"AYIRT EDILEMEZ: {len(common)} ortak marketin HICBIRINDE iki "
            "konvansiyon farkli strike uretmedi. Bu, ikisinin ayni oldugu "
            "anlamina GELMEZ - acilis penceresi tek tick'lik oldugunda "
            "uretilen 'TWAP' spot ile sayisal olarak ayni sayidir."
        )
    elif len(differing_set) < MIN_DIFFERING_MARKETS:
        verdict = (
            f"AYIRT EDILEMEZ: yalnizca {len(differing_set)} market ayrisiyor "
            f"(en az {MIN_DIFFERING_MARKETS} gerekiyor); bu buyuklukte bir "
            "Brier farki gurultudur"
        )
    else:
        ranked = sorted(
            (s for s in scores if s.differing_model_brier is not None),
            key=lambda s: s.differing_model_brier,
        )
        best, worst = ranked[0], ranked[-1]
        gap = worst.differing_model_brier - best.differing_model_brier
        if gap <= 0.0:
            verdict = ("AYIRT EDILEMEZ: ayrisan alt kumede iki konvansiyon "
                       "ayni Brier'i veriyor")
        else:
            verdict = (
                f"{best.convention} daha iyi acikliyor: ayrisan "
                f"{len(differing_set)} markette Brier "
                f"{best.differing_model_brier:.5f} vs "
                f"{worst.differing_model_brier:.5f} (fark {gap:.5f})"
            )

    return ConventionComparison(
        scores=tuple(scores),
        common_markets=len(common),
        differing_markets=len(differing_set),
        max_relative_strike_gap=max_gap,
        verdict=verdict,
    )


# =====================================================================
#  Karar 2: log-fiyat yaklasimi onemli mi
# =====================================================================

@dataclass(frozen=True)
class LogPriceApproximation:
    """`exp(mean(ln p))` ile `mean(p)` arasindaki farkin OLCUSU."""

    markets: int
    measured: int
    skipped: Mapping[str, int]
    mean_window_ticks: float | None
    median_abs_rel_diff: float | None
    max_abs_rel_diff: float | None
    median_abs_moneyness: float | None
    flips: int
    verdict: str

    def describe(self) -> str:
        lines = [
            "--- Karar 2: log-fiyat yaklasimi ---",
            f"olculen market: {self.measured} / {self.markets}"
            + ("" if self.mean_window_ticks is None
               else f", pencere basina ortalama {self.mean_window_ticks:.1f} tick"),
        ]
        if self.skipped:
            lines.append("  olculemeyenler: " + ", ".join(
                f"{k}={v}" for k, v in sorted(self.skipped.items())))
        lines += [
            "  |exp(mean ln p) / mean p - 1|: ortanca "
            + ("yok" if self.median_abs_rel_diff is None
               else f"{self.median_abs_rel_diff:.3e}")
            + ", en buyuk "
            + ("yok" if self.max_abs_rel_diff is None
               else f"{self.max_abs_rel_diff:.3e}"),
            "  kiyas olcegi |V/K - 1| ortancasi: "
            + ("yok" if self.median_abs_moneyness is None
               else f"{self.median_abs_moneyness:.3e}"),
            f"  KAPANIS YONU DEGISEN market: {self.flips}",
            f"  SONUC: {self.verdict}",
        ]
        return "\n".join(lines)


def log_price_approximation(
    archive: Archive, data: ResearchData, config: ResearchConfig,
    convention: StrikeConvention | None = None,
) -> LogPriceApproximation:
    """Kapanis penceresini IKI tanimla hesaplayip farki olcer.

    Kapanis penceresi KARAR ANINDAN SONRADIR, yani `ResearchData.ticks`
    icinde yoktur (oradaki ust sinir bilerek `at`'tir - bir tick bile
    sizsaydi bakis-ilerisi hatasi olurdu). Bu yuzden burada AYRI bir
    sorgu yapilir; bu bir teshis olcumudur, fiyatlama girdisi degil.
    """
    convention = convention or config.conventions[0]
    if not data.markets:
        return LogPriceApproximation(
            0, 0, MappingProxyType({}), None, None, None, None, 0,
            "olculemedi: tamamlanmis market yok")

    # Alt sinir ACILIS penceresini de kapsamali: strike oradan cikiyor.
    # Yalnizca kapanis penceresiyle sinirlansaydi, en eski market her
    # zaman "no_strike" diye duser ve sebebi veri degil SORGU olurdu.
    lo = min(m.range_start - timedelta(seconds=float(m.twap_window_s or 0))
             for m in data.markets)
    hi = max(m.range_end for m in data.markets)
    symbol_rows = archive.query_params(
        "SELECT ts, source, symbol, price FROM prices "
        "WHERE ts >= ? AND ts <= ? ORDER BY symbol, ts", [lo, hi])
    by_symbol: dict[str, list[PriceTick]] = {}
    for ts, source, symbol, price in symbol_rows:
        by_symbol.setdefault(symbol, []).append(
            PriceTick(ts, source, symbol, price))

    skipped: dict[str, int] = {}
    rel_diffs: list[float] = []
    moneyness: list[float] = []
    tick_counts: list[int] = []
    flips = 0
    for market in data.markets:
        window_s = float(market.twap_window_s or 0)
        symbols = symbols_for([market.asset])
        ticks = by_symbol.get(symbols[0], []) if symbols else []
        window = ticks_between(ticks, market.range_end - timedelta(seconds=window_s),
                        market.range_end)
        if len(window) < 2:
            skipped["window_too_sparse"] = skipped.get("window_too_sparse", 0) + 1
            continue
        prices = [t.price for t in window]
        if any(p <= 0.0 or not math.isfinite(p) for p in prices):
            skipped["bad_price"] = skipped.get("bad_price", 0) + 1
            continue
        # Tum tick'ler (acilis penceresi dahil) strike icin gerekli.
        open_ticks = ticks_between(
            ticks, market.range_start - timedelta(seconds=window_s),
            market.range_start)
        strike = strike_from_ticks(
            open_ticks, market.range_start, window_s, convention)
        if strike is None or strike <= 0.0:
            skipped["no_strike"] = skipped.get("no_strike", 0) + 1
            continue

        v_price = sum(prices) / len(prices)                      # Chainlink
        v_log = math.exp(sum(math.log(p) for p in prices) / len(prices))
        rel_diffs.append(abs(v_log / v_price - 1.0))
        moneyness.append(abs(v_price / strike - 1.0))
        tick_counts.append(len(window))
        if (v_price >= strike) != (v_log >= strike):
            flips += 1

    measured = len(rel_diffs)
    if measured == 0:
        verdict = ("OLCULEMEDI: hicbir marketin kapanis penceresinde iki "
                   "tanimi ayirmaya yetecek tick yok")
        return LogPriceApproximation(
            len(data.markets), 0, MappingProxyType(skipped), None, None,
            None, None, 0, verdict)

    median_rel = _median(rel_diffs)
    median_money = _median(moneyness)
    max_rel = max(rel_diffs)
    if flips > 0:
        verdict = (
            f"ANLAMLI: {flips} / {measured} markette iki tanim kapanis "
            "yonunu FARKLI veriyor. Jensen duzeltmesi ihmal edilemez."
        )
    elif median_money > 0.0 and median_rel / median_money > 0.05:
        verdict = (
            f"SINIRDA: yon hicbir markette degismedi ama yaklasim hatasi "
            f"kapanis mesafesinin %{100 * median_rel / median_money:.1f}'i "
            "kadar; ornek buyudukce yon degistiren market beklenmeli."
        )
    else:
        verdict = (
            f"IHMAL EDILEBILIR: {measured} markette yon HIC degismedi ve "
            f"hata, kapanisin strike'a uzakliginin "
            f"%{100 * median_rel / median_money:.2f}'i kadar."
            if median_money > 0.0 else
            f"IHMAL EDILEBILIR: {measured} markette yon HIC degismedi."
        )
    return LogPriceApproximation(
        markets=len(data.markets),
        measured=measured,
        skipped=MappingProxyType(skipped),
        mean_window_ticks=sum(tick_counts) / len(tick_counts),
        median_abs_rel_diff=median_rel,
        max_abs_rel_diff=max_rel,
        median_abs_moneyness=median_money,
        flips=flips,
        verdict=verdict,
    )


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


# =====================================================================
#  Karar 3: sigma besleme yogunlugundan kirleniyor mu (Gorev 5 / R1)
# =====================================================================

@dataclass(frozen=True)
class DensityBucket:
    lower_density: float
    upper_density: float
    count: int
    median_sigma_ewma: float | None
    median_sigma_garch_raw: float | None


@dataclass(frozen=True)
class SigmaDensityReport:
    observations: int
    spearman_ewma: float | None
    spearman_garch_raw: float | None
    sigma_spread_ewma: float | None
    sigma_spread_garch_raw: float | None
    buckets: tuple[DensityBucket, ...]
    garch_failures: int
    verdict: str

    def describe(self) -> str:
        lines = [
            "--- Karar 3: sigma vs besleme yogunlugu ---",
            f"gozlem: {self.observations}",
            "  Spearman(yogunluk, sigma): EWMA="
            + ("yok" if self.spearman_ewma is None
               else f"{self.spearman_ewma:+.3f}")
            + ", ham-tick GARCH="
            + ("yok" if self.spearman_garch_raw is None
               else f"{self.spearman_garch_raw:+.3f}")
            + (f" ({self.garch_failures} pencerede hesaplanamadi)"
               if self.garch_failures else ""),
            "  kova ortancalarinin orani (en buyuk/en kucuk): EWMA="
            + ("yok" if self.sigma_spread_ewma is None
               else f"{self.sigma_spread_ewma:.4f}x")
            + ", ham-tick GARCH="
            + ("yok" if self.sigma_spread_garch_raw is None
               else f"{self.sigma_spread_garch_raw:.4f}x"),
        ]
        for b in self.buckets:
            lines.append(
                f"  yogunluk [{b.lower_density:.3f}, {b.upper_density:.3f}] "
                f"tick/s  n={b.count:<5} EWMA sigma="
                + ("yok" if b.median_sigma_ewma is None
                   else f"{b.median_sigma_ewma:.3e}")
                + "  GARCH(ham)="
                + ("yok" if b.median_sigma_garch_raw is None
                   else f"{b.median_sigma_garch_raw:.3e}")
            )
        lines.append(f"  SONUC: {self.verdict}")
        return "\n".join(lines)


def _spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Sira korelasyonu. Sabit bir seri icin None - 0.0 DEGIL.

    0.0 "iliski yok" demektir; sabit seride ise korelasyon TANIMSIZDIR ve
    ikisini ayni gostermek, olculemeyen bir seyi temiz bir sonuc gibi
    raporlamak olurdu.
    """
    n = len(xs)
    if n < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    sxx = sum((a - mx) ** 2 for a in rx)
    syy = sum((b - my) ** 2 for b in ry)
    if sxx <= 0.0 or syy <= 0.0:
        return None
    return sxy / math.sqrt(sxx * syy)


def _ranks(values: Sequence[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        shared = (i + j) / 2.0
        for k in range(i, j + 1):
            ranks[order[k]] = shared
        i = j + 1
    return ranks


def sigma_vs_density(
    data: ResearchData,
    observations: Sequence[Observation],
    config: ResearchConfig,
    buckets: int = 4,
) -> SigmaDensityReport:
    """Sigma dagilimini tick yogunluguna KARSI cizer.

    IKI TAHMINCI YAN YANA: desteklenen `EwmaVolModel` (sure agirlikli) ve
    `garch11_sigma`'nin ham duzensiz tick'lerle YANLIS kullanimi. Ikincisi
    burada dogru bir sigma uretmek icin degil, Gorev 5'in R1'inde tarif
    edilen sapmanin YONUNU olcmek icin var: yogun anlarda dusuk sigma,
    yani "bozuk" degil "daha emin" gorunen bir model.
    """
    markets_by_id = {m.market_id: m for m in data.markets}
    densities: list[float] = []
    sig_ewma: list[float] = []
    sig_garch: list[float | None] = []
    failures = 0
    for obs in observations:
        if obs.vol_span_s <= 0.0 or obs.vol_ticks < 2:
            continue
        densities.append(obs.vol_ticks / obs.vol_span_s)
        sig_ewma.append(obs.sigma)

        market = markets_by_id.get(obs.market_id)
        raw: float | None = None
        if market is not None:
            symbols = symbols_for([market.asset])
            ticks = data.ticks.get(symbols[0], ()) if symbols else ()
            window = ticks_between(
                ticks, obs.decided_at - timedelta(seconds=config.vol_lookback_s),
                obs.decided_at)
            returns = [math.log(b.price) - math.log(a.price)
                       for a, b in zip(window, window[1:], strict=False)
                       if a.price > 0.0 and b.price > 0.0]
            if len(returns) >= 1:
                try:
                    # `dt_s` BILEREK varsayilan 1.0: olculen sey bir
                    # cagiranin yapacagi hatanin ta kendisi.
                    raw = garch11_sigma(
                        returns, GARCH_OMEGA, GARCH_ALPHA, GARCH_BETA)
                except ValueError:
                    raw = None
        if raw is None:
            failures += 1
        sig_garch.append(raw)

    n = len(densities)
    if n == 0:
        return SigmaDensityReport(
            0, None, None, None, None, (), failures,
            "OLCULEMEDI: tek bir gozlemin bile vol penceresi olculebilir degil")

    paired = [(d, g) for d, g in zip(densities, sig_garch, strict=True)
              if g is not None]
    report_buckets: list[DensityBucket] = []
    order = sorted(range(n), key=lambda i: densities[i])
    size = max(1, n // buckets)
    for b in range(buckets):
        lo = b * size
        hi = n if b == buckets - 1 else min(n, (b + 1) * size)
        idx = order[lo:hi]
        if not idx:
            continue
        garch_vals = [sig_garch[i] for i in idx if sig_garch[i] is not None]
        report_buckets.append(DensityBucket(
            lower_density=densities[idx[0]],
            upper_density=densities[idx[-1]],
            count=len(idx),
            median_sigma_ewma=_median([sig_ewma[i] for i in idx]),
            median_sigma_garch_raw=_median(garch_vals) if garch_vals else None,
        ))

    rho_ewma = _spearman(densities, sig_ewma)
    rho_garch = (_spearman([d for d, _ in paired], [g for _, g in paired])
                 if len(paired) >= 3 else None)
    spread_ewma = _spread([b.median_sigma_ewma for b in report_buckets])
    spread_garch = _spread([b.median_sigma_garch_raw for b in report_buckets])

    # BUYUKLUK, SIRALAMADAN AYRI SORULUR. Bkz. SIGMA_SPREAD_TOL.
    ewma_matters = spread_ewma is not None and spread_ewma > SIGMA_SPREAD_TOL
    garch_matters = spread_garch is not None and spread_garch > SIGMA_SPREAD_TOL

    if rho_ewma is None:
        verdict = ("OLCULEMEDI: yogunluk ya da sigma sabit; sira "
                   "korelasyonu tanimsiz")
    elif (rho_garch is not None and rho_garch < -0.3 and garch_matters
            and not (ewma_matters and rho_ewma < -0.3)):
        verdict = (
            f"TUZAK GERCEK VE KAPALI: ham tick'lerle GARCH yogunlukla TERS "
            f"iliskili (rho={rho_garch:+.3f}, kovalar arasi "
            f"{spread_garch:.2f}x) - yani akis hizlandikca sigma DUSUYOR ve "
            f"model daha emin gorunuyor. Desteklenen `EwmaVolModel` ayni "
            f"veride yalnizca "
            + ("olculemeyen" if spread_ewma is None else f"{spread_ewma:.4f}x")
            + f" sapiyor (rho={rho_ewma:+.3f}), yani pratikte bagimsiz."
        )
    elif ewma_matters and abs(rho_ewma) >= 0.3:
        verdict = (
            f"DIKKAT: desteklenen EWMA sigma'si da yogunlukla iliskili "
            f"(rho={rho_ewma:+.3f}, kovalar arasi {spread_ewma:.2f}x). "
            f"Isaret negatifse R1 sapmasi EWMA'da da var demektir; "
            f"pozitifse mikroyapi gurultu tabani (EwmaVolModel "
            f"docstring'i, 'KALAN SINIR') su yuze cikti."
        )
    else:
        verdict = (
            "EWMA sigma'si yogunluktan pratikte bagimsiz: kovalar arasi "
            + ("olculemedi" if spread_ewma is None else f"{spread_ewma:.4f}x")
            + f" (rho={rho_ewma:+.3f})"
            + ("" if rho_garch is None else
               f"; ham-tick GARCH rho={rho_garch:+.3f}"
               + ("" if spread_garch is None else f", {spread_garch:.2f}x"))
            + f". {n} gozlem."
        )
    return SigmaDensityReport(
        observations=n,
        spearman_ewma=rho_ewma,
        spearman_garch_raw=rho_garch,
        sigma_spread_ewma=spread_ewma,
        sigma_spread_garch_raw=spread_garch,
        buckets=tuple(report_buckets),
        garch_failures=failures,
        verdict=verdict,
    )


def _spread(values: Sequence[float | None]) -> float | None:
    """Kova ortancalarinin en buyuk/en kucuk orani; olculemezse None."""
    present = [v for v in values if v is not None and v > 0.0]
    if len(present) < 2:
        return None
    return max(present) / min(present)
