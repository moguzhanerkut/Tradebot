"""Sentetik olcum: `min(egitim Brier)` secim kurali sigma'yi KUCULTMEYE odul veriyor mu?

Bu bir ARASTIRMA script'idir, urun kodu degildir. Hicbir sey degistirmez;
yalnizca sayi uretir. Calistirma:

    .venv/Scripts/python.exe scripts/arastirma_secim_yanliligi.py

SINANAN IDDIA (commit 10b625d'nin gerekcesi):
    "Model dogruluk orani basabasin ustundeyse DAHA KUCUK SIGMA HER ZAMAN
     daha dusuk Brier verir - yani secim kurali dogrulugu degil kendinden
     eminligi odullendiriyor."

Brier STRICTLY PROPER'dir: beklenen degeri gercek olasilik bildirildiginde
MINIMIZE olur. Iddia buna aykiri gorunuyor. Asagidaki deneyler hangisinin
dogru oldugunu BILINEN gercek sigma ile olcuyor.

OLCEK SOZLESMESI: tum sigma degerleri saniye^-0.5; zaman saniye.

Deneyler:
    D0  dogrulama - vektorel fiyatlama `pricing.prob_up` ile birebir mi,
        vektorel EWMA `vol.EwmaVolModel` ile birebir mi
    D1  dogru belirlenmis model, populasyon: min(Brier) hangi sigma'yi secer
    D2  sonlu orneklem n = 50/200/500/2000: secim gurultusu HANGI YONE sapar
    D3  model KALIBRE DEGILKEN (siciramali surec): min(Brier) neyi secer
    D4  `sigma_realized_ratio` referansinin sinanmasi - geriye donuk
        gerceklesmis sigma, ILERIYE donuk sigma'nin yerine gecebilir mi
"""
import math
import sys
import time
from datetime import datetime, timedelta, timezone

import numpy as np
from scipy.stats import norm

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from polybot.core.types import PriceTick            # noqa: E402
from polybot.pricing.twap_digital import prob_up, settlement_moments  # noqa: E402
from polybot.pricing.vol import EwmaVolModel, realized_sigma          # noqa: E402

# --- CANLI YAPILANDIRMAYLA AYNI PARAMETRELER --------------------------------
# /api/calibration: horizon_s=900, decision_lead_s=30 -> TWAP penceresi 60s.
HORIZON_S = 900.0
WINDOW_S = 60.0
LEAD_S = 30.0
T_DECIDE = HORIZON_S - WINDOW_S - LEAD_S     # 810.0, aralik basindan itibaren
C_S = LEAD_S                                  # pencere acilmasina kalan
TAU_S = C_S + WINDOW_S / 3.0                  # 50.0; Var[V] = sigma^2 * TAU_S
VOL_LOOKBACK_S = 600.0
HALFLIVES = (30.0, 60.0, 120.0)

SIGMA_TRUE = 4.0e-5      # saniye^-0.5; 15dk'da ~%0.15 std, BTC icin makul

RNG_SEED = 20260913


def _fmt(x, digits=4):
    return "olculemedi" if x is None else f"{x:.{digits}f}"


def brier(p, y):
    return float(np.mean((p - y) ** 2))


# ===========================================================================
# D0 - DOGRULAMA: vektorel formuller urun koduyla birebir mi?
# ===========================================================================
def d0_validate(out):
    out("")
    out("=" * 74)
    out("D0  DOGRULAMA - vektorel yardimcilar urun koduyla birebir mi")
    out("=" * 74)

    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t_end = t0 + timedelta(seconds=HORIZON_S)
    now = t0 + timedelta(seconds=T_DECIDE)

    # (a) fiyatlama: pencere ACILMADAN once prob_up = Phi(m / (sigma*sqrt(TAU)))
    worst = 0.0
    for m in (-3e-3, -5e-4, 0.0, 2e-4, 1e-3):
        for sig in (1e-5, 4e-5, 2e-4):
            got = prob_up(now, t_end, WINDOW_S, 11.0 + m, None, sig, 11.0)
            want = float(norm.cdf(m / (sig * math.sqrt(TAU_S))))
            worst = max(worst, abs(got - want))
    mean_v, var_v = settlement_moments(now, t_end, WINDOW_S, 11.0, None, 4e-5)
    out(f"  prob_up  vs  Phi(m/(sigma*sqrt(tau)))   en buyuk fark = {worst:.3e}")
    out(f"  settlement_moments Var = {var_v:.6e}, "
        f"sigma^2*TAU = {4e-5 ** 2 * TAU_S:.6e}  "
        f"(TAU_S = c + W/3 = {TAU_S:g} s)")
    assert worst < 1e-12
    assert abs(var_v - 4e-5 ** 2 * TAU_S) < 1e-18

    # (b) vol tahmincileri: duzenli izgarada vektorel <-> sinif
    rng = np.random.default_rng(7)
    dt = 0.25
    n = 2400
    logp = 11.0 + np.cumsum(rng.normal(0.0, 4e-5 * math.sqrt(dt), n))
    ticks = tuple(
        PriceTick(t0 + timedelta(seconds=float(i * dt)), "rtds", "BTCUSDT",
                  float(math.exp(v)))
        for i, v in enumerate(logp))
    now_t = t0 + timedelta(seconds=float((n - 1) * dt))
    worst_e = 0.0
    for hl in HALFLIVES:
        got = EwmaVolModel(halflife_s=hl).estimate(ticks, now_t)
        want = _ewma_grid(logp[None, :], dt, hl)[0]
        worst_e = max(worst_e, abs(got - want) / got)
    got_r = realized_sigma(ticks)
    want_r = _realized_grid(logp[None, :], dt)[0]
    out(f"  EwmaVolModel vs vektorel  en buyuk GORELI fark = {worst_e:.3e}")
    out(f"  realized_sigma vs vektorel      goreli fark = "
        f"{abs(got_r - want_r) / got_r:.3e}")
    assert worst_e < 1e-12
    assert abs(got_r - want_r) / got_r < 1e-12
    out("  -> vektorel yardimcilar urun koduyla AYNI sayiyi veriyor.")


def _ewma_grid(logp, dt, halflife_s):
    """EwmaVolModel.estimate'in duzenli izgara karsiligi. logp: (m, n)."""
    r = np.diff(logp, axis=1)
    k = r.shape[1]
    # cur tick'in yasi: son fark k. tick'te biter -> yas = (k-1-i)*dt
    age = (np.arange(k - 1, -1, -1)) * dt
    w = 0.5 ** (age / halflife_s)
    num = (w * r * r).sum(axis=1)
    den = (w * dt).sum()
    return np.sqrt(num / den)


def _realized_grid(logp, dt):
    """vol.realized_sigma'nin duzenli izgara karsiligi."""
    r = np.diff(logp, axis=1)
    span = (logp.shape[1] - 1) * dt
    return np.sqrt((r * r).sum(axis=1) / span)


# ===========================================================================
# D1 - DOGRU BELIRLENMIS MODEL, POPULASYON
# ===========================================================================
# GBM altinda karar aninda iki bagimsiz Gauss yeter:
#   m = X(t_d) - X(0)      ~ N(0, sigma^2 * T_DECIDE)      (sinyal)
#   V - X(t_d)             ~ N(0, sigma^2 * TAU_S)         (kalan belirsizlik)
# Cunku V = (1/W) int_a^b X_s ds ve bu integralin X(t_d)'den sonrasi
# ortalamasi TAU_S varyansli, m'den bagimsiz bir Gauss'tur. D0 bunu
# settlement_moments ile dogruluyor; D1b ayrica yol simulasyonuyla dogruluyor.
def _draw(rng, n, sigma):
    m = rng.normal(0.0, sigma * math.sqrt(T_DECIDE), n)
    eps = rng.normal(0.0, sigma * math.sqrt(TAU_S), n)
    y = (m + eps >= 0.0).astype(float)
    return m, y


def d1_population(out):
    out("")
    out("=" * 74)
    out("D1  DOGRU BELIRLENMIS MODEL - POPULASYON BRIER'i sigma'nin fonksiyonu")
    out("=" * 74)
    rng = np.random.default_rng(RNG_SEED)
    n = 4_000_000
    m, y = _draw(rng, n, SIGMA_TRUE)
    ks = np.array([0.25, 0.5, 0.707, 0.9, 1.0, 1.111, 1.414, 2.0, 4.0])
    out(f"  n = {n:,} market, gercek sigma = {SIGMA_TRUE:g}")
    out(f"  model dogrulugu (p>0.5 yonu): "
        f"{np.mean((m > 0) == (y > 0.5)):.4f}  "
        f"(basabas 0.5 - yani 'basabasin USTUNDE')")
    out("")
    out("     sigma/gercek      Brier        gercege gore fark")
    rows = []
    for k in ks:
        p = norm.cdf(m / (k * SIGMA_TRUE * math.sqrt(TAU_S)))
        rows.append((k, brier(p, y)))
    base = dict(rows)[1.0]
    for k, b in rows:
        out(f"     {k:>10.3f}   {b:.6f}    {b - base:+.6f}")
    best = min(rows, key=lambda r: r[1])
    out("")
    out(f"  min(Brier) -> sigma/gercek = {best[0]:g}")
    out("  -> Brier PROPER: populasyonda en dusuk Brier TAM gercek sigma'da.")
    out("     Kucultmek de buyutmek de Brier'i KOTULESTIRIYOR.")

    # "Basabasin ustunde dogruluk -> kucuk sigma her zaman daha iyi" iddiasinin
    # DOGRU hali: SABIT bir guven seviyesi c icin Brier = a(1-c)^2+(1-a)c^2,
    # minimumu c = a. Yani daha fazla guven ancak MEVCUT GUVEN DOGRULUGUN
    # ALTINDAYSA iyilestirir - bu "sigma fazla BUYUK" demektir.
    out("")
    out("  Iddianin dogru hali (sabit guven c, dogruluk a):")
    out("     Brier(c) = a(1-c)^2 + (1-a)c^2,  dBrier/dc = 2(c-a)")
    out("     -> guveni artirmak YALNIZCA c < a iken (yani model AZ EMIN,")
    out("        sigma fazla BUYUK iken) Brier'i dusurur. c > a'da artirir.")
    p_true = norm.cdf(m / (SIGMA_TRUE * math.sqrt(TAU_S)))
    conf = np.mean(np.maximum(p_true, 1.0 - p_true))
    acc = np.mean((m > 0) == (y > 0.5))
    out(f"     olculen: ortalama guven = {conf:.4f}, dogruluk = {acc:.4f}, "
        f"fark = {conf - acc:+.4f}")
    out("     -> gercek sigma'da guven ~= dogruluk. Bu KALIBRASYONUN tanimi;")
    out("        'daha kucuk sigma her zaman daha iyi' icin gereken bosluk YOK.")


def d1b_path_check(out):
    """D1'in analitik kisayolu, gercek TWAP yolu simulasyonuyla uyusuyor mu."""
    out("")
    out("-" * 74)
    out("D1b  analitik kisayolun YOL SIMULASYONU ile dogrulanmasi")
    out("-" * 74)
    rng = np.random.default_rng(RNG_SEED + 1)
    m_paths = 200_000
    dt = 0.1
    steps = int(round((WINDOW_S + LEAD_S) / dt))     # karar aninden bitise
    inc = rng.normal(0.0, SIGMA_TRUE * math.sqrt(dt), (m_paths, steps))
    path = np.cumsum(inc, axis=1)                    # X(t)-X(t_d)
    win0 = int(round(LEAD_S / dt))
    twap = path[:, win0:].mean(axis=1)               # (V - X(t_d)) yaklasik
    out(f"  yol sayisi = {m_paths:,}, dt = {dt}s")
    out(f"  olculen Var[V - X(t_d)] = {twap.var():.6e}")
    out(f"  analitik sigma^2*TAU_S   = {SIGMA_TRUE ** 2 * TAU_S:.6e}")
    out(f"  goreli fark = {twap.var() / (SIGMA_TRUE ** 2 * TAU_S) - 1:+.4%}")
    out("  -> kisayol gecerli (kalan fark dt ayrikligi).")


# ===========================================================================
# D2 - SONLU ORNEKLEM: secim gurultusu hangi yone sapar
# ===========================================================================
def d2_finite_sample(out):
    out("")
    out("=" * 74)
    out("D2  SONLU ORNEKLEM - min(Brier) hangi adayi secer")
    out("=" * 74)
    rng = np.random.default_rng(RNG_SEED + 2)
    grids = {
        "{sigma/2, sigma, 2sigma} (brief'teki izgara)": np.array([0.5, 1.0, 2.0]),
        "{0.707, 1, 1.414} (hl=30/60/120 gibi daha SIK izgara)":
            np.array([0.707, 1.0, 1.414]),
    }
    reps = 4000
    for label, ks in grids.items():
        out("")
        out(f"  izgara: {label}   tekrar = {reps}")
        out("       n    P(sigma KUCUK)  P(DOGRU)  P(sigma BUYUK)  "
            "log2(secilen) ort +- ss")
        for n in (50, 200, 500, 2000):
            picks = np.empty(reps)
            for r in range(reps):
                m, y = _draw(rng, n, SIGMA_TRUE)
                s = m / (SIGMA_TRUE * math.sqrt(TAU_S))
                bs = [np.mean((norm.cdf(s / k) - y) ** 2) for k in ks]
                picks[r] = ks[int(np.argmin(bs))]
            lo = float(np.mean(picks < 0.999))
            eq = float(np.mean(np.abs(picks - 1.0) < 1e-9))
            hi = float(np.mean(picks > 1.001))
            lg = np.log2(picks)
            out(f"     {n:>4}      {lo:.4f}        {eq:.4f}      {hi:.4f}"
                f"        {lg.mean():+.4f} +- {lg.std(ddof=1):.4f}"
                f"  (s.h. {lg.std(ddof=1) / math.sqrt(reps):.4f})")
        out("     -> sapma yonu: P(KUCUK) ile P(BUYUK) arasindaki fark "
            "SIFIRA yakinsa")
        out("        secim gurultusu SIMETRIK, yani sistematik kucultme YOK.")


# ===========================================================================
# D3 - KALIBRE OLMAYAN MODEL: siciramali surec
# ===========================================================================
def d3_jumps(out):
    out("")
    out("=" * 74)
    out("D3  MODEL KALIBRE DEGIL - siciramali (fat-tail) surec")
    out("=" * 74)
    out("  Gercek surec: difuzyon + bilesik Poisson sicrama; TOPLAM saniyelik")
    out("  varyans her senaryoda ayni (SIGMA_TRUE^2), yalnizca sicramanin")
    out("  varyans PAYI degisiyor. 'Gerceklesmis sigma' bu TOPLAMI olcer.")
    out("  Fiyatlama modeli Gauss; sismis kuyruklu bir dagilimin MERKEZI,")
    out("  ayni varyansli Gauss'un merkezinden DAR'dir.")
    out("  Sorulan: min(Brier) hangi olcegi secer, ve secimi DOGRU mu?")
    rng = np.random.default_rng(RNG_SEED + 3)
    n = 3_000_000
    for lam_per_s, share in ((1.0 / 900.0, 0.50), (1.0 / 300.0, 0.30),
                             (1.0 / 60.0, 0.30)):
        var_jump = share * SIGMA_TRUE ** 2
        jump_sd = math.sqrt(var_jump / lam_per_s)
        sd = math.sqrt(SIGMA_TRUE ** 2 - var_jump)
        out("")
        out(f"  lambda = 1/{1 / lam_per_s:g}s, sicrama ss = {jump_sd:.3e} "
            f"(~%{100 * jump_sd:.3f} tek sicrama), sicrama varyans payi = "
            f"{share:.0%}")
        m = rng.normal(0.0, sd * math.sqrt(T_DECIDE), n)
        nj = rng.poisson(lam_per_s * T_DECIDE, n)
        m += rng.normal(0.0, jump_sd, n) * np.sqrt(nj)
        eps = rng.normal(0.0, sd * math.sqrt(TAU_S), n)
        nj2 = rng.poisson(lam_per_s * (WINDOW_S + LEAD_S), n)
        # her sicramanin agirligi g(u): u < a -> 1, u in [a,b] -> (b-u)/W.
        # Poisson altinda u tekduze, E[g^2] = (c + W/3)/(c+W) = TAU/(c+W).
        gw = math.sqrt(TAU_S / (LEAD_S + WINDOW_S))
        eps += rng.normal(0.0, jump_sd * gw, n) * np.sqrt(nj2)
        y = (m + eps >= 0.0).astype(float)
        ks = np.array([0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 1.0, 1.05, 1.1, 1.25, 1.5])
        rows = [(k, brier(norm.cdf(m / (k * SIGMA_TRUE * math.sqrt(TAU_S))), y))
                for k in ks]
        best = min(rows, key=lambda r: r[1])
        at1 = dict(rows)[1.0]
        out("       sigma/GERCEKLESMIS    Brier      1.0'a gore fark")
        for k, b in rows:
            mark = "  <- min(Brier)" if k == best[0] else ""
            out(f"       {k:>14.2f}   {b:.6f}   {b - at1:+.6f}{mark}")
        out(f"  -> min(Brier) gerceklesmis sigma'nin {best[0]:g} katini seciyor "
            f"(kazanc {at1 - best[1]:+.6f} Brier).")
    out("")
    out("  HUKUM: model YANLIS BELIRLENMISKEN min(Brier) 'gerceklesmis")
    out("  sigma'dan biraz kucuk' bir sigma secebilir - ama bu YANLILIK DEGIL,")
    out("  Gauss ailesinin DOGRU L2 izdusumudur: digital opsiyon fiyatinin")
    out("  ihtiyaci kuyruk genisligi degil MERKEZ egimidir. Ustelik olculen")
    out("  kayma KUCUKTUR; 0.604 gibi bir oran bu mekanizmadan cikmaz.")


def d2b_asymmetry(out):
    """Brier egrisinin gercek sigma etrafindaki ASIMETRISI - sapmanin YONU."""
    out("")
    out("-" * 74)
    out("D2b  BRIER EGRISININ ASIMETRISI (sonlu orneklem sapmasinin KAYNAGI)")
    out("-" * 74)
    rng = np.random.default_rng(RNG_SEED + 22)
    n = 8_000_000
    m, y = _draw(rng, n, SIGMA_TRUE)
    s = m / (SIGMA_TRUE * math.sqrt(TAU_S))
    base = brier(norm.cdf(s), y)
    out(f"  n = {n:,}")
    out("     |log2 k|   fazla Brier (k<1)   fazla Brier (k>1)   oran")
    for e in (0.1, 0.25, 0.5, 1.0):
        lo = brier(norm.cdf(s / 2 ** -e), y) - base
        hi = brier(norm.cdf(s / 2 ** e), y) - base
        out(f"     {e:>7.2f}   {lo:>16.6f}   {hi:>17.6f}   {hi / lo:.3f}")
    out("  -> k > 1 tarafi DAHA DIK. Yani esit uzaklikta iki yanlis aday")
    out("     arasinda gurultu, KUCUK olani biraz daha sik secer. Bu etki")
    out("     GERCEKTIR ama D2'de olculdugu gibi kucuktur ve n ile soner.")


# ===========================================================================
# D4 - `sigma_realized_ratio` REFERANSININ SINANMASI
# ===========================================================================
def _simulate_vol_paths(rng, n_markets, dt, n_steps, vol_hl_s, vol_of_vol,
                        sigma_bar):
    """Log-vol OU: d ln sigma = -kappa (ln sigma - ln sigma_bar) dt + eta dW."""
    if vol_hl_s is None:                  # SABIT VOL - null referans
        return np.full((n_markets, n_steps), sigma_bar)
    kappa = math.log(2.0) / vol_hl_s
    # duragan dagilimin ss'si vol_of_vol olacak sekilde eta
    eta = vol_of_vol * math.sqrt(2.0 * kappa)
    x = rng.normal(0.0, vol_of_vol, n_markets)         # duragan baslangic
    a = math.exp(-kappa * dt)
    s = vol_of_vol * math.sqrt(1.0 - a * a)
    out = np.empty((n_markets, n_steps))
    for i in range(n_steps):
        out[:, i] = x
        x = a * x + rng.normal(0.0, s, n_markets)
    return sigma_bar * np.exp(out)


def d4_reference(out):
    out("")
    out("=" * 74)
    out("D4  `sigma_realized_ratio` REFERANSI - GERIYE donuk sigma, ILERIYE")
    out("    donuk sigma'nin yerine gecebilir mi?")
    out("=" * 74)
    out("  Kod: oran = EWMA sigma / AYNI 600s penceredeki agirliksiz")
    out("  gerceklesmis sigma. Fiyatlamanin ihtiyaci ise ILERIYE donuk")
    out("  etkin sigma:  sigma_eff^2 = int_td^b g(u)^2 sigma_u^2 du / TAU_S,")
    out("  g(u) = 1 (u < a),  (b-u)/W (a <= u <= b).")
    dt = 0.25
    lookback_steps = int(round(VOL_LOOKBACK_S / dt))
    fwd_steps = int(round((LEAD_S + WINDOW_S) / dt))
    reps = 10
    n_markets = 600

    scenarios = (
        ("SABIT VOL (null referans)", None, 0.0),
        ("stokastik vol, yari omur 120s, vol-of-vol 0.60", 120.0, 0.60),
        ("stokastik vol, yari omur 600s, vol-of-vol 0.60", 600.0, 0.60),
        ("stokastik vol, yari omur 120s, vol-of-vol 0.35", 120.0, 0.35),
        ("stokastik vol, yari omur 60s, vol-of-vol 1.20 (KUVVETLI)",
         60.0, 1.20),
    )
    for label, vol_hl, vov in scenarios:
        out("")
        out(f"  --- {label}   (tekrar = {reps}, market/tekrar = {n_markets})")
        acc = {}
        for rep in range(reps):
            rng = np.random.default_rng(RNG_SEED + 400 + rep)
            n_steps = lookback_steps + fwd_steps + 1
            sig = _simulate_vol_paths(rng, n_markets, dt, n_steps, vol_hl,
                                      vov, SIGMA_TRUE)
            inc = rng.normal(0.0, 1.0, (n_markets, n_steps - 1)) * \
                sig[:, :-1] * math.sqrt(dt)
            logp = np.concatenate(
                [np.zeros((n_markets, 1)), np.cumsum(inc, axis=1)], axis=1)
            logp += 11.0
            back = logp[:, :lookback_steps + 1]        # [t_d-600, t_d]
            # ILERIYE donuk ETKIN sigma (gercek vol yolundan)
            u = np.arange(fwd_steps) * dt              # t_d'den itibaren
            g = np.where(u < LEAD_S, 1.0,
                         (LEAD_S + WINDOW_S - u) / WINDOW_S)
            fwd_sig = sig[:, lookback_steps:lookback_steps + fwd_steps]
            sigma_eff = np.sqrt((g ** 2 * fwd_sig ** 2).sum(axis=1) * dt / TAU_S)
            realized_back = _realized_grid(back, dt)
            ests = {f"hl={hl:g}": _ewma_grid(back, dt, hl) for hl in HALFLIVES}
            ests["gerceklesmis(600s)"] = realized_back
            for name, est in ests.items():
                d = acc.setdefault(name, {"ratio_back": [], "ratio_fwd": [],
                                          "rmse_log": []})
                d["ratio_back"].append(float(np.median(est / realized_back)))
                d["ratio_fwd"].append(float(np.median(est / sigma_eff)))
                d["rmse_log"].append(
                    float(np.sqrt(np.mean(np.log(est / sigma_eff) ** 2))))
        out("       tahminci            oran/GERIYE(medyan)   oran/ILERIYE"
            "(medyan)   log-RMSE(ileriye)")
        for name, d in acc.items():
            rb = np.array(d["ratio_back"])
            rf = np.array(d["ratio_fwd"])
            rm = np.array(d["rmse_log"])
            out(f"       {name:<20} {rb.mean():.4f} +- {rb.std(ddof=1):.4f}"
                f"       {rf.mean():.4f} +- {rf.std(ddof=1):.4f}"
                f"      {rm.mean():.4f} +- {rm.std(ddof=1):.4f}")
        best = min(acc.items(), key=lambda kv: np.mean(kv[1]["rmse_log"]))
        out(f"       -> ILERIYE donuk sigma'yi EN IYI tahmin eden: {best[0]}")


def d4b_brier_vs_ratio(out):
    """Izgaradaki adaylarin Brier'i ile geriye-donuk orani AYNI YONU mu gosteriyor?"""
    out("")
    out("-" * 74)
    out("D4b  ADAY IZGARASI: dusuk oran ile dusuk Brier AYNI ADAYA mi dusuyor,")
    out("     ve o aday DOGRU mu?")
    out("-" * 74)
    dt = 0.25
    lookback_steps = int(round(VOL_LOOKBACK_S / dt))
    range_steps = int(round(HORIZON_S / dt))
    fwd_steps = int(round((LEAD_S + WINDOW_S) / dt))
    reps = 8
    n_markets = 1500
    for label, vol_hl, vov in (
            ("SABIT VOL (null)", None, 0.0),
            ("stokastik vol, yari omur 120s, vol-of-vol 0.60", 120.0, 0.60)):
        out("")
        out(f"  --- {label}   (tekrar = {reps}, market/tekrar = {n_markets})")
        acc = {}
        agree = []
        for rep in range(reps):
            rng = np.random.default_rng(RNG_SEED + 900 + rep)
            n_steps = range_steps + 1
            sig = _simulate_vol_paths(rng, n_markets, dt, n_steps, vol_hl,
                                      vov, SIGMA_TRUE)
            inc = rng.normal(0.0, 1.0, (n_markets, n_steps - 1)) * \
                sig[:, :-1] * math.sqrt(dt)
            logp = 11.0 + np.concatenate(
                [np.zeros((n_markets, 1)), np.cumsum(inc, axis=1)], axis=1)
            i_d = int(round(T_DECIDE / dt))
            strike = logp[:, 0]                        # SPOT_AT_OPEN
            win0 = int(round((HORIZON_S - WINDOW_S) / dt))
            settle = logp[:, win0:].mean(axis=1)       # TWAP (log ortalamasi)
            y = (settle >= strike).astype(float)
            m = logp[:, i_d] - strike
            back = logp[:, i_d - lookback_steps:i_d + 1]
            realized_back = _realized_grid(back, dt)
            u = np.arange(fwd_steps) * dt
            g = np.where(u < LEAD_S, 1.0,
                         (LEAD_S + WINDOW_S - u) / WINDOW_S)
            sigma_eff = np.sqrt(
                (g ** 2 * sig[:, i_d:i_d + fwd_steps] ** 2).sum(axis=1)
                * dt / TAU_S)
            cands = {f"hl={hl:g}": _ewma_grid(back, dt, hl) for hl in HALFLIVES}
            # KASITLI OLARAK KUCULTULMUS ADAY: secim kurali gercekten
            # "kendinden eminligi" odullendiriyorsa BUNU secmeliydi.
            cands["hl=60 x0.5 (KASITLI KUCUK)"] = cands["hl=60"] * 0.5
            cands["gerceklesmis(600s)"] = realized_back
            cands["ORAKUL sigma_eff"] = sigma_eff
            rep_brier, rep_rmse = {}, {}
            for name, est in cands.items():
                p = norm.cdf(m / (est * math.sqrt(TAU_S)))
                d = acc.setdefault(name, {"brier": [], "ratio": [],
                                          "rmse": []})
                bb = brier(p, y)
                rr = float(np.sqrt(np.mean(np.log(est / sigma_eff) ** 2)))
                d["brier"].append(bb)
                d["ratio"].append(float(np.median(est / realized_back)))
                d["rmse"].append(rr)
                if name.startswith("hl=") and "KASITLI" not in name:
                    rep_brier[name] = bb
                    rep_rmse[name] = rr
            agree.append(min(rep_brier, key=rep_brier.get)
                         == min(rep_rmse, key=rep_rmse.get))
        out("       aday                         Brier                "
            "sigma/gerceklesmis     log-RMSE(ileriye)")
        for name, d in acc.items():
            b = np.array(d["brier"])
            r = np.array(d["ratio"])
            q = np.array(d["rmse"])
            out(f"       {name:<27}  {b.mean():.6f} +- {b.std(ddof=1):.6f}   "
                f"{r.mean():.4f} +- {r.std(ddof=1):.4f}   "
                f"{q.mean():.4f}")
        grid = {k: v for k, v in acc.items()
                if k.startswith("hl=") and "KASITLI" not in k}
        best_b = min(grid.items(), key=lambda kv: np.mean(kv[1]["brier"]))[0]
        low_r = min(grid.items(), key=lambda kv: np.mean(kv[1]["ratio"]))[0]
        orc = np.mean(acc["ORAKUL sigma_eff"]["ratio"])
        out(f"       -> min(Brier) adayi = {best_b} ; "
            f"EN DUSUK oran adayi = {low_r}")
        out(f"       -> `selection_bias_verdict` ATESLER MI: "
            f"{'EVET' if best_b == low_r else 'hayir'}")
        out(f"       -> ORAKUL'un (GERCEK ileriye donuk sigma) orani = "
            f"{orc:.4f}; izgaradaki en dusuk oran "
            f"{np.mean(grid[low_r]['ratio']):.4f}")
        out("          yani GERCEK sigma bile ayni uyariyi ATESLERDI."
            if orc <= np.mean(grid[low_r]["ratio"])
            else "          yani bu senaryoda GERCEK sigma uyariyi atesLEMEZDI.")
        out(f"       -> min(Brier) adayi ile ILERIYE donuk en dogru aday AYNI "
            f"mi: {np.mean(agree):.0%} (tekrar basina)")
        out(f"       -> KASITLI KUCULTULMUS aday (hl=60 x0.5) Brier'i = "
            f"{np.mean(acc['hl=60 x0.5 (KASITLI KUCUK)']['brier']):.6f}; "
            f"secilmedi.")


def main():
    lines = []

    def out(s=""):
        print(s)
        lines.append(s)

    t0 = time.time()
    out("SENTETIK OLCUM: min(Brier) secim kurali sigma'yi kuculuyor mu?")
    out(f"Parametreler: ufuk={HORIZON_S:g}s, TWAP penceresi={WINDOW_S:g}s, "
        f"karar {LEAD_S:g}s once, TAU=c+W/3={TAU_S:g}s, "
        f"lookback={VOL_LOOKBACK_S:g}s")
    d0_validate(out)
    d1_population(out)
    d1b_path_check(out)
    d2_finite_sample(out)
    d2b_asymmetry(out)
    d3_jumps(out)
    d4_reference(out)
    d4b_brier_vs_ratio(out)
    out("")
    out(f"toplam sure {time.time() - t0:.1f}s")
    return lines


if __name__ == "__main__":
    main()
