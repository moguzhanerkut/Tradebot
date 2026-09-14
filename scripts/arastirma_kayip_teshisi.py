"""Kayip teshisi: model piyasaya NEREDE kaybediyor - yogun mu yaygin mi?

Kanit kapisi 779 markette gecmedi ve kayip tutarli: model Brier 0.09030,
piyasa 0.08846. Bu script o kaybi ONCEDEN YAZILMIS eksenlerde diliyor ve
her dilimi ORNEK DISI (zaman sirali %70 kesif / %30 dogrulama) siniyor.

URUN KODUNA DOKUNMAZ. Yalnizca `polybot.research.calibration`in okuma ve
fiyatlama yollarini cagirir; arsivi READ-ONLY acar.

YONTEM UYARISI (rapora da yazili): 779 gozlem yeterince cok yonden
dilimlenirse SANSA modelin kazandigi bir alt kume mutlaka bulunur. Bu
yuzden:
  - dilimler ve kova sinirlari BASTA sabitlenir (asagidaki SLICE tablolari),
  - vol/spread gibi veriye bagli sinirlar YALNIZCA kesif diliminden
    hesaplanir ve dogrulamaya AYNEN tasinir,
  - her kova icin eslesmis Brier farki VE standart hatasi basilir,
  - test edilen hipotez sayisi SAYILIR.

Kullanim:
    .venv/Scripts/python.exe scripts/arastirma_kayip_teshisi.py \
        --data-dir <ARSIV_KOPYA_DIZINI> [--now 2026-09-14T09:18:48+00:00]

`--data-dir` icinde `polybot.duckdb` aranir (kapiyla ayni kural).
"""
from __future__ import annotations

import argparse
import math
import statistics
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scipy.stats import norm

from polybot.pricing.conventions import StrikeConvention
from polybot.research.calibration import (
    Candidate,
    Observation,
    ResearchConfig,
    ResearchData,
    load_research_data,
    observations_for,
)
from polybot.research.proof_gate import (
    DEFAULT_QUOTE_MARGIN,
    DEFAULT_QUOTE_SIZE,
    PRICE_TICK,
    brier_by_bucket,
    confidence_gap,
    quote_bucket,
    quote_for,
)
from polybot.store.writer import Archive

# --------------------------------------------------------------------------
# Sabitler - hepsi BASTA, hicbiri sonucu gorunce oynatilmaz
# --------------------------------------------------------------------------

# Kapinin walk-forward'inin SECTIGI aday. Bu script onu yeniden secmez;
# secim zaten ornek disi yapildi ve burada sorulan soru "hangi aday" degil
# "secilen aday NEREDE kaybediyor".
SELECTED = Candidate(StrikeConvention.TWAP_AT_OPEN, 120.0)

# Kesif / dogrulama ayrimi: ZAMAN SIRALI, %70 / %30.
DISCOVERY_SHARE = 0.70

# Eksen 3 (tezin kalbi) icin karar ani suprumu. `decision_lead_s`, TWAP
# penceresi ACILMADAN once beklenen saniyedir; varyans pencere disinda
# sigma^2*(c + W/3) oldugu icin bu suprum dogrudan c'yi tariyor.
LEAD_SWEEP_S = (30.0, 60.0, 120.0, 240.0, 480.0)

# Moneyness kovalari: |p_model - 0.5|.
MONEYNESS_EDGES = (0.0, 0.05, 0.15, 0.30, 0.50001)

# Defter yasi kovalari (saniye).
BOOK_AGE_EDGES = (0.0, 1.0, 5.0, 30.01)

# Spread kovalari (ask - bid, olasilik puani).
SPREAD_EDGES = (0.0, 0.01001, 0.03001, 0.10001, 1.01)

# Harmanlama agirlik izgarasi: p = w*model + (1-w)*piyasa.
BLEND_WEIGHTS = tuple(i / 20.0 for i in range(21))

ASSETS = ("btc", "eth", "sol", "xrp")

# Sigma olcek suprumu. Model p = Phi(z), z = (E[V] - log K) / sqrt(Var) ve
# Var sigma^2 ile orantili oldugu icin sigma'yi s ile carpmak z'yi s'e
# BOLMEKTIR - yeniden fiyatlamaya gerek yok, donusum TAM.
SIGMA_SCALES = (0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0)


# --------------------------------------------------------------------------
# Olcum yardimcilari
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Cmp:
    """Bir kovanin eslesmis model-piyasa karsilastirmasi.

    `mean_diff` = ortalama( (p_model - y)^2 - (p_piyasa - y)^2 ).
    POZITIF ise model KAYBEDIYOR. Standart hata ESLESMIS farklardan
    gelir: iki Brier'i ayri ayri standart hatalandirmak, ayni marketlerde
    olculduklari icin korelasyonu yok sayardi ve hatayi SISIRIRDI.
    """

    n: int
    model_brier: float | None
    market_brier: float | None
    mean_diff: float | None
    se_diff: float | None

    @property
    def t(self) -> float | None:
        if self.mean_diff is None or not self.se_diff:
            return None
        return self.mean_diff / self.se_diff

    def line(self) -> str:
        if self.n == 0:
            return "n=0"
        t = self.t
        return (f"n={self.n:4d}  model={self.model_brier:.5f} "
                f"piyasa={self.market_brier:.5f} "
                f"fark={self.mean_diff:+.5f} s.h.={self.se_diff:.5f} "
                f"t={t:+.2f}" if t is not None else f"n={self.n}")


def compare(obs: Sequence[Observation], prob: Callable[[Observation], float] | None = None) -> Cmp:
    """Model ve piyasa Brier'i + ESLESMIS fark. `prob` verilirse model yerine o."""
    if not obs:
        return Cmp(0, None, None, None, None)
    pick = prob or (lambda o: o.model_prob)
    diffs = [(pick(o) - o.outcome) ** 2 - (o.market_prob - o.outcome) ** 2
             for o in obs]
    model = sum((pick(o) - o.outcome) ** 2 for o in obs) / len(obs)
    market = sum((o.market_prob - o.outcome) ** 2 for o in obs) / len(obs)
    mean = sum(diffs) / len(diffs)
    se = (statistics.stdev(diffs) / math.sqrt(len(diffs))
          if len(diffs) >= 2 else None)
    return Cmp(len(obs), model, market, mean, se)


def concentration(label: str, obs: Sequence[Observation]) -> None:
    """Kayip YOGUN mu YAYGIN mi - eslesmis farklarin dagilimi.

    Toplam kayip = toplam( d_i ). Eger bu toplamin buyuk kismi birkac
    marketten geliyorsa kayip YOGUNDUR (duzeltilebilir bir kusur
    olabilir); marketlere yayilmissa YAYGINDIR.
    """
    if not obs:
        return
    diffs = sorted(((o.model_prob - o.outcome) ** 2
                    - (o.market_prob - o.outcome) ** 2) for o in obs)
    n = len(diffs)
    total = sum(diffs)
    loss_mass = sum(d for d in diffs if d > 0)
    win_mass = -sum(d for d in diffs if d < 0)
    worst = sorted(diffs, reverse=True)
    print(f"  {label}: n={n} NET kayip={total:+.4f} "
          f"(ortalama {total / n:+.5f})")
    print(f"    kayip kutlesi (d>0 toplami) = {loss_mass:.4f}; "
          f"kazanc kutlesi (d<0) = {win_mass:.4f}; "
          f"net = kayip - kazanc = {total:+.4f}")
    print(f"    modelin KAZANDIGI market orani (d<0): "
          f"{sum(1 for d in diffs if d < 0) / n:.3f}")
    print(f"    medyan d = {statistics.median(diffs):+.6f}")
    for share in (0.01, 0.05, 0.10, 0.25):
        k = max(1, int(round(n * share)))
        print(f"    en kotu %{share * 100:4.0f} ({k:4d} market) KAYIP "
              f"KUTLESININ %{100.0 * sum(worst[:k]) / loss_mass:5.1f}'ini "
              f"tasiyor")


def split_time(obs: Sequence[Observation]) -> tuple[list[Observation], list[Observation]]:
    """Zaman sirali %70 kesif / %30 dogrulama."""
    ordered = sorted(obs, key=lambda o: (o.decided_at, o.market_id))
    cut = int(round(len(ordered) * DISCOVERY_SHARE))
    return ordered[:cut], ordered[cut:]


def bucket_of(value: float, edges: Sequence[float]) -> int | None:
    for i in range(len(edges) - 1):
        if edges[i] <= value < edges[i + 1]:
            return i
    return None


def edge_label(edges: Sequence[float], i: int) -> str:
    return f"[{edges[i]:g}, {edges[i + 1]:g})"


# --------------------------------------------------------------------------
# Yukleme
# --------------------------------------------------------------------------

def load(archive: Archive, horizon_s: int, now: datetime,
         lead_s: float = 30.0) -> tuple[ResearchData, dict[str, str]]:
    """Bir ufuk + bir karar ani icin ham veri ve market_id -> varlik haritasi."""
    cfg = ResearchConfig(horizon_s=horizon_s, decision_lead_s=lead_s,
                         vol_halflife_s=SELECTED.vol_halflife_s, now=now)
    data = load_research_data(archive, cfg)
    assets = {m.market_id: m.asset for m in data.markets}
    return data, assets


def observe(data: ResearchData, horizon_s: int, now: datetime,
            candidate: Candidate, lead_s: float = 30.0) -> list[Observation]:
    cfg = ResearchConfig(horizon_s=horizon_s, decision_lead_s=lead_s,
                         vol_halflife_s=candidate.vol_halflife_s, now=now)
    return list(observations_for(data, candidate, cfg).observations)


# --------------------------------------------------------------------------
# Raporlama bloklari
# --------------------------------------------------------------------------

class Counter:
    """Test edilen hipotez sayaci - coklu karsilastirma icin."""

    def __init__(self) -> None:
        self.total = 0
        self.discovery_wins = 0
        self.validated_wins = 0

    def note(self, disc: Cmp, valid: Cmp, min_n: int = 20) -> str:
        """Bir kovayi say; kesifte kazandi mi, dogrulamada tuttu mu."""
        if disc.n < min_n:
            return "kucuk-kova"
        self.total += 1
        won = disc.mean_diff is not None and disc.mean_diff < 0.0
        if not won:
            return "kesifte-kaybetti"
        self.discovery_wins += 1
        if valid.n < min_n or valid.mean_diff is None:
            return "KESIFTE-KAZANDI / dogrulama-yok"
        if valid.mean_diff < 0.0:
            self.validated_wins += 1
            return "KESIFTE-KAZANDI / DOGRULAMADA-TUTTU"
        return "KESIFTE-KAZANDI / dogrulamada-TUTMADI"


def report_axis(title: str, groups: Sequence[tuple[str, list[Observation]]],
                counter: Counter) -> None:
    print()
    print(f"--- {title}")
    for name, obs in groups:
        disc, valid = split_time(obs)
        cd, cv = compare(disc), compare(valid)
        ca = compare(obs)
        verdict = counter.note(cd, cv)
        print(f"  {name:<26s} TUM    {ca.line()}")
        if cd.n:
            print(f"  {'':<26s} KESIF  {cd.line()}")
        if cv.n:
            print(f"  {'':<26s} DOGRU  {cv.line()}")
        print(f"  {'':<26s} -> {verdict}")


# --------------------------------------------------------------------------
# Golge dolum teshisi
# --------------------------------------------------------------------------

def shadow_diagnosis(archive: Archive, obs: Sequence[Observation]) -> None:
    """438 emir, sifir dolum: strateji mi rekabetci degil, motor mu karamsar?

    Kapinin motoru YALNIZCA fiyati TAM bizim seviyemizde basilan bir
    taker islemiyle doldurur (`ShadowEngine._consumes`). Seviyemizin
    ICINDEN GECEN baski (bizi asan bir supurme) yok sayilir. Bu bilincli
    ve kotumser bir secim; buyuklugu burada OLCULUYOR.

    Uc sayi ayrilir:
      A) emir anindan kapanisa kadar o token'da HIC islem yok    -> akis yok
      B) islem var ama bizim YONUMUZU tuketen hicbir baski yok   -> yon yok
      C) yonumuzu tuketen baski var ama fiyati bizim seviyemize
         ULASMIYOR (bize gore daha kotu tarafta)                 -> rekabetci degil
      D) yonumuzu tuketen baski bizim seviyemizi GECIYOR ama tam
         orada basilmamis                                        -> motor kotumser
    """
    print()
    print("=== GOLGE DOLUM TESHISI (438 emir, sifir dolum) ===")
    orders = []
    for o in obs:
        if o.book_sides != "two_sided":
            continue
        q = quote_for(o.model_prob, o.book_bid, o.book_ask,
                      margin=DEFAULT_QUOTE_MARGIN, tick=PRICE_TICK,
                      size=DEFAULT_QUOTE_SIZE)
        if q is None:
            continue
        orders.append((o, q))
    print(f"emir sayisi (yeniden kuruldu): {len(orders)}")
    sides = {}
    for _, q in orders:
        sides[q.side] = sides.get(q.side, 0) + 1
    print(f"  yon dagilimi: {sides}")

    cat = {"A_hic_islem": 0, "B_yon_yok": 0, "C_rekabetci_degil": 0,
           "D_seviyemiz_asildi": 0, "E_tam_seviyede": 0}
    gap_ticks: list[float] = []
    through_notional: list[float] = []
    # D kovasindaki emirler GERCEKTE dolardi (piyasa seviyemizi gecti).
    # Dolsalardi ne kazanirdik? Emir basina brut PnL, hisse basina:
    #   alis : (token_up odemesi) - fiyat
    #   satis: fiyat - (token_up odemesi)
    hypo_pnl: list[float] = []
    for o, q in orders:
        rows = archive.query_params(
            "SELECT price, size, side FROM trades "
            "WHERE token_id = ? AND ts >= ? AND ts <= ? ORDER BY ts",
            [o.token_up, o.decided_at, o.range_end])
        if not rows:
            cat["A_hic_islem"] += 1
            continue
        # Maker alisi taker SATISIYLA, maker satisi taker ALISIYLA dolar.
        want = "SELL" if q.side == "buy" else "BUY"
        same = [(float(p), float(s)) for p, s, sd in rows
                if isinstance(sd, str) and sd.strip().upper() == want]
        if not same:
            cat["B_yon_yok"] += 1
            continue
        if q.side == "buy":
            best = max(p for p, _ in same)          # bize en yakin baski
            exact = any(abs(p - q.price) <= 1e-9 for p, _ in same)
            through = [(p, s) for p, s in same if p < q.price - 1e-9]
            gap = q.price - best
        else:
            best = min(p for p, _ in same)
            exact = any(abs(p - q.price) <= 1e-9 for p, _ in same)
            through = [(p, s) for p, s in same if p > q.price + 1e-9]
            gap = best - q.price
        payoff = 1.0 if o.outcome == 1 else 0.0   # emirler HEP token_up'ta
        pnl = (payoff - q.price) if q.side == "buy" else (q.price - payoff)
        if exact:
            cat["E_tam_seviyede"] += 1
            hypo_pnl.append(pnl)
        elif through:
            cat["D_seviyemiz_asildi"] += 1
            through_notional.append(sum(s for _, s in through))
            hypo_pnl.append(pnl)
        else:
            cat["C_rekabetci_degil"] += 1
            gap_ticks.append(abs(gap) / PRICE_TICK)
    print("  kategoriler:")
    for k, v in cat.items():
        print(f"    {k:<22s} {v:4d}")
    if gap_ticks:
        gap_ticks.sort()
        print(f"  C kovasinda en yakin karsi-taraf baskisi bizim fiyatimizin "
              f"YANLIS tarafinda, uzaklik (tick): "
              f"medyan={statistics.median(gap_ticks):.0f} "
              f"min={gap_ticks[0]:.0f} "
              f"p90={gap_ticks[int(0.9 * (len(gap_ticks) - 1))]:.0f}")
    if through_notional:
        through_notional.sort()
        print(f"  D kovasinda seviyemizi ASAN hacim (hisse): "
              f"medyan={statistics.median(through_notional):.1f} "
              f"toplam={sum(through_notional):.0f}")
    if len(hypo_pnl) >= 2:
        mean = sum(hypo_pnl) / len(hypo_pnl)
        se = statistics.stdev(hypo_pnl) / math.sqrt(len(hypo_pnl))
        size = DEFAULT_QUOTE_SIZE
        print()
        print("  VARSAYIMSAL DOLUM PnL'i (D+E kovalari, hisse basina brut;"
              " ucret/rebate YOK):")
        print(f"    dolan emir = {len(hypo_pnl)}  "
              f"ortalama = {mean:+.5f} $/hisse  s.h. = {se:.5f}  "
              f"t = {mean / se:+.2f}")
        print(f"    {size:g} hisselik emirlerle toplam = "
              f"{mean * len(hypo_pnl) * size:+.2f} $")
        print("    UYARI: 'seviyemiz asildi -> dolardik' varsayimi TERS "
              "SECIMLIDIR (piyasa bize gore hareket etmisken dolmak); "
              "yani bu sayi GERCEK bir stratejinin UST SINIRI degil, "
              "kotasyonun karsilastigi akisin isaretidir.")


# --------------------------------------------------------------------------
# Ana akis
# --------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path,
                        help="icinde polybot.duckdb olan ARSIV KOPYASI dizini")
    parser.add_argument("--now", default=None,
                        help="'tamamlanmis market' esigi (ISO-8601, UTC). "
                             "Verilmezse polybot.duckdb dosya zamani.")
    parser.add_argument("--skip-5m", action="store_true")
    parser.add_argument("--skip-lead-sweep", action="store_true")
    args = parser.parse_args(argv)

    db = args.data_dir / "polybot.duckdb"
    if not db.exists():
        print(f"arsiv bulunamadi: {db}", file=sys.stderr)
        return 2
    if args.now:
        now = datetime.fromisoformat(args.now)
    else:
        now = datetime.fromtimestamp(db.stat().st_mtime, tz=timezone.utc)
    print(f"arsiv : {db}")
    print(f"now   : {now.isoformat()}  (tamamlanmis market esigi)")
    print(f"aday  : {SELECTED.label()}")

    archive = Archive(args.data_dir, read_only=True)
    counter = Counter()

    # ---------------------------------------------------------- 15dk taban
    data15, assets15 = load(archive, 900, now)
    obs15 = observe(data15, 900, now, SELECTED)
    print()
    print("=== TABAN: 15dk, secilen aday ===")
    print(f"markets_seen={data15.markets_seen} gozlem={len(obs15)} "
          f"kapsama={len(obs15) / data15.markets_seen:.4f}")
    print(f"dusen: {dict(data15.excluded)}")
    print(f"filtrelenen: {dict(data15.filtered)}")
    base = compare(obs15)
    print(f"TUM   {base.line()}")
    d0, v0 = split_time(obs15)
    print(f"KESIF {compare(d0).line()}")
    print(f"DOGRU {compare(v0).line()}")
    print(f"kesif araligi : {d0[0].decided_at.isoformat()} .. "
          f"{d0[-1].decided_at.isoformat()}")
    print(f"dogrulama     : {v0[0].decided_at.isoformat()} .. "
          f"{v0[-1].decided_at.isoformat()}")

    # --- Kapinin kendi teshis satirlarinin YENIDEN URETIMI (brief kontrolu)
    print()
    print("--- KAPI TESHISLERININ YENIDEN URETIMI")
    for name, bucket in brier_by_bucket(obs15).items():
        print(f"  kova {name:<22s} n={bucket.n:4d} "
              f"piyasa={bucket.market_brier if bucket.market_brier is None else round(bucket.market_brier, 5)} "
              f"model={bucket.model_brier if bucket.model_brier is None else round(bucket.model_brier, 5)}")
    for label, sample in (("TUM", obs15), ("KESIF", d0), ("DOGRULAMA", v0)):
        gap = confidence_gap(sample)
        # BOSLUGUN STANDART HATASI: gozlem basina
        # max(p,1-p) - 1{dogru}. Kapi raporu boslugu s.h.'siz basiyor ve
        # "+0.0000" tek basina "kusursuz kalibre" gibi okunuyor.
        per = [max(o.model_prob, 1.0 - o.model_prob)
               - (1.0 if (o.model_prob > 0.5) == (o.outcome == 1) else 0.0)
               for o in sample]
        se = statistics.stdev(per) / math.sqrt(len(per))
        print(f"  guven-dogruluk {label:<10s} n={gap.n:4d} "
              f"guven={gap.confidence:.4f} dogruluk={gap.accuracy:.4f} "
              f"bosluk={gap.gap:+.4f} s.h.={se:.4f} t={gap.gap / se:+.2f}")
    fwd = sorted(o.sigma_forward_ratio for o in obs15
                 if o.sigma_forward_ratio is not None)
    if fwd:
        print(f"  sigma / ILERIYE donuk etkin sigma: n={len(fwd)} "
              f"medyan={statistics.median(fwd):.3f} "
              f"p25={fwd[len(fwd) // 4]:.3f} p75={fwd[3 * len(fwd) // 4]:.3f}")
    ages = sorted(o.book_age_s for o in obs15)
    print(f"  defter yasi medyan={statistics.median(ages):.2f}s")

    # Konvansiyon ekseni (ARSIVE TEKRAR GIDILMEZ; observations_for saf hesap)
    print()
    print("--- KONVANSIYON x YARI OMUR (ayni yuklemeden, saf hesap)")
    for conv in (StrikeConvention.SPOT_AT_OPEN, StrikeConvention.TWAP_AT_OPEN):
        for hl in (30.0, 60.0, 120.0):
            cand = Candidate(conv, hl)
            o = observe(data15, 900, now, cand)
            print(f"  {cand.label():<28s} {compare(o).line()}")

    # ------------------------------------------------- Eksen 3: karar ani
    # ONCE DEGISMEZLIGI OLC: twap_window_s sabitse karar ani da sabittir.
    windows = sorted({m.twap_window_s for m in data15.markets})
    leads = sorted({round((m.range_end - data15.decisions[m.market_id])
                          .total_seconds(), 3) for m in data15.markets})
    print()
    print("=== EKSEN 3 HAM HALI: karar aninin pencereye uzakligi")
    print(f"  twap_window_s degerleri : {windows}")
    print(f"  range_end - karar ani   : {leads} saniye")
    print("  -> pencereye uzaklik TEK DEGER ise bu eksen ARSIVDE YOK; "
          "suprum gerekir.")

    if not args.skip_lead_sweep:
        print()
        print("=== EKSEN 3 SUPRUMU: decision_lead_s (pencere acilmasina kalan c)")
        print("  (her lead icin defter ve tick'ler O ANDAN okunur; "
              "model ve piyasa AYNI anda olculur)")
        for lead in LEAD_SWEEP_S:
            dl, _ = load(archive, 900, now, lead_s=lead)
            ol = observe(dl, 900, now, SELECTED, lead_s=lead)
            tau = lead + 60.0 / 3.0
            dd, vv = split_time(ol)
            print(f"  c={lead:6.1f}s (tau={tau:6.1f}s) kapsama="
                  f"{len(ol) / max(dl.markets_seen, 1):.3f}  {compare(ol).line()}")
            print(f"    {'KESIF':<20s} {compare(dd).line()}")
            print(f"    {'DOGRULAMA':<20s} {compare(vv).line()}")

    # ------------------------------------------------------ Eksen 2: varlik
    report_axis("EKSEN 2: VARLIK", [
        (a, [o for o in obs15 if assets15.get(o.market_id) == a])
        for a in ASSETS
    ], counter)

    # --------------------------------------------------- Eksen 4: moneyness
    report_axis("EKSEN 4: MONEYNESS |p_model - 0.5|", [
        (edge_label(MONEYNESS_EDGES, i),
         [o for o in obs15
          if bucket_of(abs(o.model_prob - 0.5), MONEYNESS_EDGES) == i])
        for i in range(len(MONEYNESS_EDGES) - 1)
    ], counter)

    # ------------------------------------------------- Eksen 5: vol rejimi
    # SINIRLAR YALNIZCA KESIFTEN. Tum ornekten hesaplanmis bir ceyreklik,
    # dogrulama kumesinin bilgisini kova sinirina sizdirirdi.
    disc_sigma = sorted(o.sigma for o in d0)
    q1 = disc_sigma[len(disc_sigma) // 4]
    q2 = disc_sigma[len(disc_sigma) // 2]
    q3 = disc_sigma[3 * len(disc_sigma) // 4]
    sigma_edges = (0.0, q1, q2, q3, float("inf"))
    print()
    print(f"EKSEN 5 kova sinirlari (YALNIZCA kesiften): "
          f"q1={q1:.3e} q2={q2:.3e} q3={q3:.3e}")
    report_axis("EKSEN 5: VOLATILITE REJIMI (sigma, s^-0.5)", [
        (f"Q{i + 1} [{sigma_edges[i]:.2e}, {sigma_edges[i + 1]:.2e})",
         [o for o in obs15 if bucket_of(o.sigma, sigma_edges) == i])
        for i in range(4)
    ], counter)

    # ---------------------------------------- Eksen 6: defter tazeligi/spread
    report_axis("EKSEN 6a: DEFTER TARAFI", [
        (s, [o for o in obs15 if o.book_sides == s])
        for s in ("two_sided", "bid_only", "ask_only")
    ], counter)
    report_axis("EKSEN 6b: DEFTER YASI (s)", [
        (edge_label(BOOK_AGE_EDGES, i),
         [o for o in obs15 if bucket_of(o.book_age_s, BOOK_AGE_EDGES) == i])
        for i in range(len(BOOK_AGE_EDGES) - 1)
    ], counter)
    report_axis("EKSEN 6c: SPREAD (ask - bid)", [
        (edge_label(SPREAD_EDGES, i),
         [o for o in obs15
          if bucket_of(o.book_ask - o.book_bid, SPREAD_EDGES) == i])
        for i in range(len(SPREAD_EDGES) - 1)
    ], counter)

    # Kapinin GERCEK yarismasi: iki tarafli VE taze defter
    fresh = [o for o in obs15 if o.book_sides == "two_sided"]
    report_axis("EKSEN 6d: GERCEK YARISMA (yalnizca two_sided)",
                [("two_sided", fresh)], counter)

    # ------------------------------------------------------- Eksen 1: 5dk
    obs5: list[Observation] = []
    if not args.skip_5m:
        data5, assets5 = load(archive, 300, now)
        obs5 = list(observe(data5, 300, now, SELECTED))
        print()
        print("=== EKSEN 1: 5dk UFUK (kapi bunu saymiyor) ===")
        print(f"markets_seen={data5.markets_seen} gozlem={len(obs5)} "
              f"kapsama={len(obs5) / max(data5.markets_seen, 1):.4f}")
        print(f"dusen: {dict(data5.excluded)}")
        d5, v5 = split_time(obs5)
        print(f"TUM   {compare(obs5).line()}")
        print(f"KESIF {compare(d5).line()}")
        print(f"DOGRU {compare(v5).line()}")
        counter.note(compare(d5), compare(v5))
        report_axis("EKSEN 1b: 5dk x VARLIK", [
            (a, [o for o in obs5 if assets5.get(o.market_id) == a])
            for a in ASSETS
        ], counter)
        report_axis("EKSEN 1c: 5dk x MONEYNESS", [
            (edge_label(MONEYNESS_EDGES, i),
             [o for o in obs5
              if bucket_of(abs(o.model_prob - 0.5), MONEYNESS_EDGES) == i])
            for i in range(len(MONEYNESS_EDGES) - 1)
        ], counter)

    # ------------------------------------------------- Kayip YOGUN mu YAYGIN mi
    print()
    print("=== KAYBIN DAGILIMI (yogun mu yaygin mi) ===")
    concentration("15dk tum", obs15)
    concentration("15dk two_sided", fresh)
    if obs5:
        concentration("5dk tum", obs5)

    # ------------------------------------------------- Sigma olcek suprumu
    # "Kayip kuyrukta yogunlasiyor" iddiasinin DUZELTILEBILIR olup
    # olmadigini sinar: sigma'yi s kat buyutup modeli KORKAKLASTIRMAK
    # ornek disinda piyasayi yeniyor mu? s YALNIZCA kesiften secilir.
    print()
    print("=== SIGMA OLCEK SUPRUMU (p = Phi(z / s)) ===")
    print("  (s kesifte secilir, DOGRULAMADA sinanir; s>1 = model "
          "daha CEKINGEN)")

    def scaled(o: Observation, s: float) -> float:
        p = min(max(o.model_prob, 1e-12), 1.0 - 1e-12)
        return float(norm.cdf(norm.ppf(p) / s))

    scale_targets = [("15dk tum", obs15)]
    if obs5:
        scale_targets.append(("5dk tum", obs5))
    for label, sample in scale_targets:
        dd, vv = split_time(sample)
        rows = []
        for s in SIGMA_SCALES:
            cd = compare(dd, prob=lambda o, s=s: scaled(o, s))
            rows.append((cd.model_brier, s, cd))
        for brier, s, cd in rows:
            print(f"  {label} s={s:4.2f} KESIF model={brier:.5f} "
                  f"piyasa={cd.market_brier:.5f} fark={cd.mean_diff:+.5f} "
                  f"t={cd.t:+.2f}")
        best = min(rows)
        s_star = best[1]
        cv = compare(vv, prob=lambda o, s=s_star: scaled(o, s))
        print(f"  -> {label}: kesifte s*={s_star:.2f}; "
              f"DOGRULAMA {cv.line()}")
        counter.note(best[2], cv)

    # --------------------------------------------------------- Harmanlama
    print()
    print("=== HARMANLAMA: p = w*model + (1-w)*piyasa ===")
    print("  (optimal w YALNIZCA kesiften secilir, dogrulamada SINANIR)")

    def blended_brier(sample: Sequence[Observation], w: float) -> float:
        return sum((w * o.model_prob + (1 - w) * o.market_prob - o.outcome) ** 2
                   for o in sample) / len(sample)

    blend_targets = [("15dk tum", obs15), ("15dk two_sided", fresh)]
    if obs5:
        blend_targets.append(("5dk tum", obs5))
    for label, sample in blend_targets:
        dd, vv = split_time(sample)
        scores = [(blended_brier(dd, w), w) for w in BLEND_WEIGHTS]
        best_score, best_w = min(scores)
        print(f"  {label}: kesifte w*={best_w:.2f} "
              f"(Brier {best_score:.5f}; w=0 -> {blended_brier(dd, 0.0):.5f})")
        v_best = blended_brier(vv, best_w)
        v_zero = blended_brier(vv, 0.0)
        cmp_blend = compare(vv, prob=lambda o, w=best_w:
                            w * o.model_prob + (1 - w) * o.market_prob)
        se_txt = ("0 (w*=0, harman SAF PIYASA)" if not cmp_blend.se_diff
                  else f"{cmp_blend.se_diff:.5f} t={cmp_blend.t:+.2f}")
        print(f"    DOGRULAMA: w={best_w:.2f} -> {v_best:.5f}, "
              f"w=0 (saf piyasa) -> {v_zero:.5f}, "
              f"fark={v_best - v_zero:+.5f} s.h.={se_txt}")
        # Dogrulamanin KENDI optimali - sadece gorulsun diye, secim DEGIL.
        v_scores = [(blended_brier(vv, w), w) for w in BLEND_WEIGHTS]
        print(f"    (dogrulamanin kendi optimali w={min(v_scores)[1]:.2f}, "
              f"{min(v_scores)[0]:.5f} - SECIM DEGIL, referans)")

    # ------------------------------------------------------ Golge dolum
    shadow_diagnosis(archive, obs15)

    # ------------------------------------------------- coklu karsilastirma
    print()
    print("=== COKLU KARSILASTIRMA SAYIMI ===")
    print(f"  test edilen kova (n>=20)          : {counter.total}")
    print(f"  kesifte modelin kazandigi kova    : {counter.discovery_wins}")
    print(f"  dogrulamada TUTAN kova            : {counter.validated_wins}")
    print(f"  sansa beklenen (kesif, p=0.5)     : {counter.total * 0.5:.1f}")
    print(f"  sansa beklenen (kesif VE dogrulama, bagimsiz p=0.25)"
          f" : {counter.total * 0.25:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
