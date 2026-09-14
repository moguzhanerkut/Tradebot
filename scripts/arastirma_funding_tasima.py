"""Funding/basis tasima karli mi? -- gecikmeye duyarsiz tek adayin olcumu.

Soru: spot al + ayni buyuklukte perp sat (delta-notr), periyodik funding topla.
Bu bir YARIS degil bir TASIMA isidir; milisaniye onemsiz. Ama karli mi?

BU SCRIPT'IN OMURGASI -- uc tuzak
---------------------------------
1. HAYATTA KALMA YANLILIGI. Bugun listelenen sembollerle gecmisi taramak
   kazananlari sisirir. Cozum: sembol evreni `data.binance.vision` S3
   dizin listesinden alinir -- o liste DELIST OLMUS sembolleri de icerir
   (FTTUSDT, LUNAUSDT, BTSUSDT...). Bugunun `exchangeInfo`'su ile evren
   kurmak, delist olan her sembolu gecmisten silerdi.
2. KAZANAN ALT KUMEYI SONRADAN SECME. Esikler, lookback, tutma kurali
   YALNIZCA kesif diliminde (erken %70) secilir; dogrulama diliminde
   (gec %30) hicbir sey degistirilmez. Kac hipotez denendigi SAYILIR ve
   sansa beklenen kazanan sayisiyla karsilastirilir.
3. MALIYETI SONRADAN CIKARMAK. Ucret ve slipaj her getiri hesabina
   BASTAN girer; brut hicbir yerde hukum icin kullanilmaz.

FUNDING PERIYODU SABIT DEGIL -- olculdu
---------------------------------------
`fapi/v1/fundingInfo`: sembollerin cogunlugu 4 saatte bir, bir kismi 8
saatte bir, birkaci 1 saatte bir odemeli. Ustelik periyot ZAMAN ICINDE
degisiyor (LPTUSDT 2022'de 8 saatlik, bugun 4 saatlik). Bu yuzden hicbir
yerde "x8h" carpani kullanilmaz; funding odemeleri UTC GUNUNE toplanir ve
butun analiz GUNLUK oran uzerinden yurur. Periyodu sabit varsaymak 4
saatlik sembollerin yillik getirisini tam YARIYA bolerdi.

VERI
----
* Evren      : S3 `data.binance.vision` dizin listesi (delist dahil)
* Funding    : `fapi/v1/fundingRate` (public, limit 1000, startTime ile sayfalanir)
* Perp fiyat : `fapi/v1/klines` 1d
* Spot fiyat : `api/v3/klines` 1d
* Defter     : `fapi/v1/depth` + `api/v3/depth` (yalnizca ANLIK kapasite olcumu)
Hepsi public; API anahtari, hesap, kimlik dogrulama YOK.

Kosum:
    .venv/Scripts/python.exe scripts/arastirma_funding_tasima.py \
        [--cache-dir data/funding] [--asama indir|olc|derinlik|hepsi]

Ham veri `--cache-dir` altina onbelleklenir (gitignore'lu `/data/`); script
yeniden kosturulabilir ve indirileni tekrar indirmez.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx
import numpy as np
from scipy import stats

S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
FAPI = "https://fapi.binance.com"
SAPI = "https://api.binance.com"

# Olcum penceresi. Baslangic 2022-01-01: 2022 ayi piyasasi, 2023 yatay,
# 2024-2025 boga ve duzeltmeler -- tek rejim degil.
PENCERE_BAS = datetime(2022, 1, 1, tzinfo=timezone.utc)

# Binance yayinlanmis ucretleri (VIP 0, BNB indirimi YOK). Bu sayilar public
# bir uctan DOGRULANAMIYOR (ucret tablosu yalnizca hesapla acilan uclarda);
# bu yuzden rapor duyarlilik da basar.
SPOT_TAKER = 0.00100
PERP_TAKER = 0.00050
PERP_MAKER = 0.00020

# 1000X / 1000000X onekli perp'lerin spot karsiligi. Carpan fiyat oranini
# etkiler ama getiri ORANINI etkilemez (her iki bacak da ayni carpanla
# olceklenir); yine de acikca tasinir.
ONEK_CARPAN = [("1000000", 1000000.0), ("1000", 1000.0)]


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def _log(*a):
    print(*a, flush=True)


def _now_ms():
    return int(time.time() * 1000)


class Istemci:
    """DPI arkasindan kosuyoruz; her istek yeniden denenir ve BASARISIZLIK
    SESSIZ GECILMEZ -- sayaca yazilir, rapora basilir."""

    def __init__(self, isci=6):
        self.cli = httpx.Client(
            timeout=httpx.Timeout(30.0, connect=15.0),
            limits=httpx.Limits(max_connections=isci * 2,
                                max_keepalive_connections=isci * 2),
            follow_redirects=True,
            headers={"User-Agent": "tradebot-arastirma/1.0"},
        )
        self.istek = 0
        self.yeniden_deneme = 0
        self.basarisiz = 0
        self.hata_turu = {}

    def get(self, url, params=None, deneme=6):
        son = None
        for i in range(deneme):
            try:
                r = self.cli.get(url, params=params)
                self.istek += 1
                if r.status_code == 200:
                    return r
                if r.status_code in (418, 429):
                    self.yeniden_deneme += 1
                    time.sleep(min(60.0, 2.0 * (2 ** i)))
                    continue
                if r.status_code >= 500:
                    self.yeniden_deneme += 1
                    time.sleep(min(20.0, 1.0 * (2 ** i)))
                    continue
                son = "HTTP%d" % r.status_code
                break
            except Exception as e:
                son = type(e).__name__
                self.hata_turu[son] = self.hata_turu.get(son, 0) + 1
                self.yeniden_deneme += 1
                time.sleep(min(20.0, 0.5 * (2 ** i)) + random.random())
        self.basarisiz += 1
        if son:
            self.hata_turu[son] = self.hata_turu.get(son, 0) + 1
        return None


def _yol(kok, alt, sym):
    d = os.path.join(kok, alt)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, sym + ".json.gz")


def _yaz(path, obj):
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", encoding="ascii") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


def _oku(path):
    if not os.path.exists(path):
        return None
    try:
        with gzip.open(path, "rt", encoding="ascii") as f:
            return json.load(f)
    except Exception:
        return None


# --------------------------------------------------------------------------
# 1. EVREN -- delist olmus semboller DAHIL
# --------------------------------------------------------------------------
def s3_dizinleri(cli, prefix):
    out, marker = [], ""
    while True:
        p = {"delimiter": "/", "prefix": prefix, "max-keys": "1000"}
        if marker:
            p["marker"] = marker
        r = cli.get(S3, params=p)
        if r is None:
            raise RuntimeError("S3 listesi alinamadi: " + prefix)
        t = r.text
        out += re.findall(r"<Prefix>" + re.escape(prefix) + r"([^<]+)/</Prefix>", t)
        if "<IsTruncated>true</IsTruncated>" in t:
            m = re.search(r"<NextMarker>([^<]+)</NextMarker>", t)
            if not m:
                break
            marker = m.group(1)
        else:
            break
    return out


def evren_kur(cli, kok):
    yol = os.path.join(kok, "evren.json.gz")
    v = _oku(yol)
    if v:
        return v
    _log("[evren] S3 dizin listesi cekiliyor (delist olmus semboller dahil)...")
    perp = s3_dizinleri(cli, "data/futures/um/monthly/fundingRate/")
    spot = s3_dizinleri(cli, "data/spot/monthly/klines/")
    r = cli.get(FAPI + "/fapi/v1/exchangeInfo")
    ei = r.json()["symbols"] if r else []
    rf = cli.get(FAPI + "/fapi/v1/fundingInfo")
    fi = rf.json() if rf else []
    v = {
        "perp_tum": sorted(perp),
        "spot_tum": sorted(spot),
        "exchange_info": [
            {"symbol": s["symbol"], "status": s["status"],
             "contractType": s.get("contractType"), "quoteAsset": s["quoteAsset"],
             "onboardDate": s.get("onboardDate")} for s in ei],
        "funding_info": fi,
        "cekildi": _now_ms(),
    }
    _yaz(yol, v)
    return v


def perp_spot_eslesmesi(evren):
    perp_usdt = [s for s in evren["perp_tum"] if s.endswith("USDT")]
    spot_usdt = set(s for s in evren["spot_tum"] if s.endswith("USDT"))
    esle = {}
    for s in perp_usdt:
        if s in spot_usdt:
            esle[s] = [s, 1.0]
            continue
        for onek, carpan in ONEK_CARPAN:
            if s.startswith(onek):
                aday = s[len(onek):]
                if aday in spot_usdt:
                    esle[s] = [aday, carpan]
                break
    return perp_usdt, esle


# --------------------------------------------------------------------------
# 2. INDIRME
# --------------------------------------------------------------------------
def funding_indir(cli, kok, sym):
    yol = _yol(kok, "funding", sym)
    v = _oku(yol)
    if v is not None:
        return v
    rows, st = [], int(PENCERE_BAS.timestamp() * 1000)
    while True:
        r = cli.get(FAPI + "/fapi/v1/fundingRate",
                    params={"symbol": sym, "startTime": st, "limit": 1000})
        if r is None:
            return None
        j = r.json()
        if not isinstance(j, list) or not j:
            break
        rows += [[x["fundingTime"], float(x["fundingRate"]),
                  float(x.get("markPrice") or 0.0)] for x in j]
        if len(j) < 1000:
            break
        st = j[-1]["fundingTime"] + 1
        if st > _now_ms():
            break
    _yaz(yol, rows)
    return rows


def kline_indir(cli, kok, alt, base, path, sym, limit):
    yol = _yol(kok, alt, sym)
    v = _oku(yol)
    if v is not None:
        return v
    rows, st = [], int(PENCERE_BAS.timestamp() * 1000)
    while True:
        r = cli.get(base + path, params={"symbol": sym, "interval": "1d",
                                         "startTime": st, "limit": limit})
        if r is None:
            return None
        j = r.json()
        if not isinstance(j, list) or not j:
            break
        rows += [[x[0], float(x[1]), float(x[2]), float(x[3]), float(x[4]),
                  float(x[7])] for x in j]
        if len(j) < limit:
            break
        st = j[-1][0] + 1
        if st > _now_ms():
            break
    _yaz(yol, rows)
    return rows


def indir(cli, kok, isci):
    evren = evren_kur(cli, kok)
    perp_usdt, esle = perp_spot_eslesmesi(evren)
    _log("[evren] tum zamanlarda USDT perp : %d" % len(perp_usdt))
    _log("[evren] spot karsiligi olan      : %d" % len(esle))
    canli = set(s["symbol"] for s in evren["exchange_info"]
                if s["status"] == "TRADING" and s["contractType"] == "PERPETUAL"
                and s["quoteAsset"] == "USDT")
    _log("[evren] BUGUN listeli USDT perp  : %d" % len(canli))

    eksik = {"funding": [], "perp1d": [], "spot1d": []}
    t0 = time.time()
    _log("[indir] funding gecmisi: %d sembol" % len(perp_usdt))
    with ThreadPoolExecutor(max_workers=isci) as ex:
        for i, (s, v) in enumerate(ex.map(
                lambda s: (s, funding_indir(cli, kok, s)), perp_usdt)):
            if v is None:
                eksik["funding"].append(s)
            if (i + 1) % 100 == 0:
                _log("   ... %d/%d  (%.0f sn)" % (i + 1, len(perp_usdt), time.time() - t0))

    perp_sym = sorted(esle.keys())
    spot_sym = sorted(set(v[0] for v in esle.values()))
    _log("[indir] perp 1d klines: %d sembol" % len(perp_sym))
    with ThreadPoolExecutor(max_workers=isci) as ex:
        for i, (s, v) in enumerate(ex.map(
                lambda s: (s, kline_indir(cli, kok, "perp1d", FAPI,
                                          "/fapi/v1/klines", s, 1000)), perp_sym)):
            if v is None:
                eksik["perp1d"].append(s)
            if (i + 1) % 100 == 0:
                _log("   ... %d/%d" % (i + 1, len(perp_sym)))

    _log("[indir] spot 1d klines: %d sembol" % len(spot_sym))
    with ThreadPoolExecutor(max_workers=isci) as ex:
        for i, (s, v) in enumerate(ex.map(
                lambda s: (s, kline_indir(cli, kok, "spot1d", SAPI,
                                          "/api/v3/klines", s, 1000)), spot_sym)):
            if v is None:
                eksik["spot1d"].append(s)
            if (i + 1) % 100 == 0:
                _log("   ... %d/%d" % (i + 1, len(spot_sym)))

    _log("[indir] istek=%d yeniden_deneme=%d BASARISIZ=%d"
         % (cli.istek, cli.yeniden_deneme, cli.basarisiz))
    if cli.hata_turu:
        _log("[indir] hata turleri: %s" % cli.hata_turu)
    for k, v in eksik.items():
        if v:
            _log("[indir] EKSIK %s (%d): %s" % (k, len(v), v[:20]))
    _yaz(os.path.join(kok, "indirme_raporu.json.gz"),
         {"eksik": eksik, "istek": cli.istek, "yeniden_deneme": cli.yeniden_deneme,
          "basarisiz": cli.basarisiz, "hata_turu": cli.hata_turu, "bitti": _now_ms()})
    return {"evren": evren, "esle": esle, "eksik": eksik}


# ==========================================================================
# 3. OLCUM
# ==========================================================================
# ONCEDEN YAZILMIS KURAL IZGARASI. Bu sabitler tek bir sonuca bakilmadan
# once yazildi ve sonradan OYNATILMADI. Toplam hipotez = 5 * 4 * 2 = 40.
LOOKBACK_GUN = [1, 3, 7, 14, 30]          # N: funding ortalamasinin penceresi
GIRIS_ESIGI = [0.00005, 0.0001, 0.0002, 0.0005]   # X: gunluk funding esigi
CIKIS_CARPANI = [0.0, 0.5]                # Y = carpan * X
MAX_POZ = 20                              # ayni anda acik en fazla pozisyon
MIN_HACIM_USD = 5_000_000.0               # perp 7 gunluk medyan quote hacmi
ISINMA_GUN = 30                           # en uzun lookback kadar
# VERI BUTUNLUGU (onceden yazili). Delta-notr bir tasima pozisyonu iki
# bacagin AYNI varlik olmasini gerektirir; bunun sinavi basis'tir. Gunluk
# kapanista %10'u asan bir basis, Binance'in likit perp'lerinde gercek
# degildir -- ya sembol yeniden kullanilmistir (LUNA -> LUNA2), ya perp
# delist olup kline'i DONMUSTUR (STRAXUSDT: perp 1.4174'te sabit, hacim 0,
# spot 0.00826 -> b = +%17060). Bu iki arizanin ikisi de "kar" gibi gorunur.
MAX_BASIS = 0.10                          # gunluk sembol-gun gecerlilik siniri
ESLESME_MED_BASIS = 0.02                  # sembol eslesmesinin kabul siniri
KESIF_ORANI = 0.70                        # erken %70 KESIF, gec %30 DOGRULAMA
# SINYAL GECIKMESI. F[g] = fday'i g olan funding odemeleri, yani gun g'nin
# kline kapanisindan (23:59:59.999) 1 ms SONRAKI odeme de icinde. Gun g
# kapanisinda F[g]'yi iceren bir sinyalle islem acmak 1 ms ileriye bakmaktir.
# Buyuklugu kucuk ama sorunun tamamen kapanmasi icin sinyal 1 GUN geciktirilir:
# gun g'de karar, gun g-1'e kadarki funding ile verilir.
SINYAL_GECIKME = 1

# Maliyet: taker-taker gidis-donus. Spot bacagi 0.10% + perp bacagi 0.05%
# giriste, ayni cikista. Slipaj AYRI olculur (bolum 7) ve duyarlilik basilir.
GIRIS_MALIYET = SPOT_TAKER + PERP_TAKER   # 0.0015
GIDIS_DONUS_MALIYET = 2 * GIRIS_MALIYET   # 0.0030

GUN_MS = 86400000


def _gun(ms):
    return int(ms) // GUN_MS


def _tarih(g):
    return datetime.fromtimestamp(g * 86400, timezone.utc).strftime("%Y-%m-%d")


def matris_kur(kok):
    """Sembol x gun matrisleri. Funding UTC GUNUNE toplanir (4sa/8sa/1sa
    periyot farki boylece kendiliginden normallesir)."""
    evren = _oku(os.path.join(kok, "evren.json.gz"))
    perp_usdt, esle = perp_spot_eslesmesi(evren)
    g0 = _gun(int(PENCERE_BAS.timestamp() * 1000))
    g1 = _gun(_now_ms()) - 1          # bugun tamamlanmadi, disarida
    ng = g1 - g0 + 1

    syms, F, P, S, V, SV, PERIYOT = [], [], [], [], [], [], []
    for sym in perp_usdt:
        fr = _oku(_yol(kok, "funding", sym))
        if not fr:
            continue
        f = np.full(ng, np.nan)
        say = np.zeros(ng)
        for ft, rate, _mp in fr:
            g = _gun(ft - 1) - g0     # odeme ani gunun SONU sayilir
            if 0 <= g < ng:
                f[g] = (0.0 if np.isnan(f[g]) else f[g]) + rate
                say[g] += 1
        p = np.full(ng, np.nan)
        v = np.full(ng, np.nan)
        s_ = np.full(ng, np.nan)
        sv = np.full(ng, np.nan)
        pk = _oku(_yol(kok, "perp1d", sym)) if sym in esle else None
        if pk:
            for ot, _o, _h, _l, c, qv in pk:
                g = _gun(ot) - g0
                if 0 <= g < ng:
                    p[g] = c
                    v[g] = qv
        if sym in esle:
            sk = _oku(_yol(kok, "spot1d", esle[sym][0]))
            if sk:
                carpan = esle[sym][1]
                for ot, _o, _h, _l, c, qv in sk:
                    g = _gun(ot) - g0
                    if 0 <= g < ng:
                        s_[g] = c * carpan
                        sv[g] = qv
        syms.append(sym)
        F.append(f)
        P.append(p)
        S.append(s_)
        V.append(v)
        SV.append(sv)
        PERIYOT.append(say)
    return {
        "evren": evren, "esle": esle, "syms": syms, "g0": g0, "g1": g1, "ng": ng,
        "F": np.array(F), "P": np.array(P), "S": np.array(S), "V": np.array(V),
        "SV": np.array(SV), "SAY": np.array(PERIYOT),
    }


def gecerlilik(M, out):
    """Iki bacagin AYNI varlik oldugunu ve BARIN GERCEKTEN ISLEM GORDUGUNU
    dogrular. Bu bir strateji suzgeci DEGIL, bir veri butunlugu suzgecidir;
    hukumden ONCE ve sonuclara bakilmadan yazilmistir."""
    P, S, V, SV = M["P"], M["S"], M["V"], M["SV"]
    islem_gordu = np.isfinite(V) & (V > 0) & np.isfinite(SV) & (SV > 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        B = P / S - 1.0
    B = np.where(islem_gordu, B, np.nan)
    kotu_sembol = []
    for i, sym in enumerate(M["syms"]):
        b = B[i][np.isfinite(B[i])]
        if len(b) >= 20 and np.median(np.abs(b)) > ESLESME_MED_BASIS:
            kotu_sembol.append((sym, float(np.median(np.abs(b))), len(b)))
    kotu = set(x[0] for x in kotu_sembol)
    GEC = islem_gordu & np.isfinite(B) & (np.abs(B) <= MAX_BASIS)
    for i, sym in enumerate(M["syms"]):
        if sym in kotu:
            GEC[i, :] = False
    out("")
    out("=" * 78)
    out("BOLUM 0 -- VERI BUTUNLUGU SUZGECI (hukumden ONCE, sonuclara bakmadan)")
    out("=" * 78)
    out("Delta-notr tasima iki bacagin AYNI varlik olmasini gerektirir; sinavi")
    out("basis'tir. Iki ariza 'kar' gibi gorunur ve ikisi de olculdu:")
    out("  (a) sembol yeniden kullanimi -- LUNAUSDT perp'i 2022-05'te eski Luna,")
    out("      spot'ta ise yeni LUNA. Olculen basis o gun +%15900.")
    out("  (b) delist sonrasi DONMUS kline -- STRAXUSDT perp 1.4174'te sabit,")
    out("      hacim 0, spot 0.00826. Olculen basis +%17060.")
    out("")
    ham = int((np.isfinite(P) & np.isfinite(S)).sum())
    out("iki bacagi da olan sembol-gun          : %d" % ham)
    out("  bar GERCEKTEN islem gordu (hacim>0)  : %d  (%%%.1f)"
        % (int(islem_gordu.sum()), 100.0 * islem_gordu.sum() / max(1, ham)))
    out("  + |basis| <= %.0f%%                     : %d  (%%%.1f)"
        % (100 * MAX_BASIS, int((islem_gordu & np.isfinite(B) & (np.abs(B) <= MAX_BASIS)).sum()),
           100.0 * (islem_gordu & np.isfinite(B) & (np.abs(B) <= MAX_BASIS)).sum() / max(1, ham)))
    out("  + eslesmesi reddedilen sembol atildi : %d  (%%%.1f)"
        % (int(GEC.sum()), 100.0 * GEC.sum() / max(1, ham)))
    out("")
    out("ESLESMESI REDDEDILEN SEMBOL (medyan |basis| > %.0f%%): %d adet"
        % (100 * ESLESME_MED_BASIS, len(kotu_sembol)))
    for sym, mb, n in sorted(kotu_sembol, key=lambda x: -x[1])[:25]:
        out("    %-16s medyan |basis| = %8.2f%%   (n=%d gun)" % (sym, 100 * mb, n))
    if len(kotu_sembol) > 25:
        out("    ... ve %d sembol daha" % (len(kotu_sembol) - 25))
    M["GEC"] = GEC
    M["B"] = B
    return {"kotu": kotu_sembol, "gec": int(GEC.sum()), "ham": ham}


def _yuvarlanan_ort(F, n):
    """nan-duyarli n gunluk yuvarlanan ortalama; gecmis veri eksikse nan."""
    X = np.where(np.isnan(F), 0.0, F)
    M = (~np.isnan(F)).astype(float)
    cs = np.cumsum(np.concatenate([np.zeros((F.shape[0], 1)), X], axis=1), axis=1)
    cm = np.cumsum(np.concatenate([np.zeros((F.shape[0], 1)), M], axis=1), axis=1)
    top = cs[:, n:] - cs[:, :-n]
    adet = cm[:, n:] - cm[:, :-n]
    out = np.full(F.shape, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        val = np.where(adet >= max(1, int(0.6 * n)), top / np.maximum(adet, 1), np.nan)
    out[:, n - 1:] = val
    return out


def _spearman(x, y):
    m = np.isfinite(x) & np.isfinite(y)
    if m.sum() < 10:
        return np.nan, int(m.sum())
    return float(stats.spearmanr(x[m], y[m]).statistic), int(m.sum())


def _ozet(d):
    d = np.asarray(d, dtype=float)
    d = d[np.isfinite(d)]
    n = len(d)
    if n == 0:
        return 0, np.nan, np.nan, np.nan
    ort = float(d.mean())
    sh = float(d.std(ddof=1) / np.sqrt(n)) if n > 1 else np.nan
    t = ort / sh if sh and sh > 0 else np.nan
    return n, ort, sh, t


def bolum1_evren(M, out):
    ev = M["evren"]
    perp_usdt = [s for s in ev["perp_tum"] if s.endswith("USDT")]
    canli = set(s["symbol"] for s in ev["exchange_info"]
                if s["status"] == "TRADING" and s["contractType"] == "PERPETUAL"
                and s["quoteAsset"] == "USDT")
    settling = set(s["symbol"] for s in ev["exchange_info"] if s["status"] == "SETTLING")
    yok = [s for s in perp_usdt if s not in canli]
    out("")
    out("=" * 78)
    out("BOLUM 1 -- EVREN VE HAYATTA KALMA YANLILIGI")
    out("=" * 78)
    out("tum zamanlarda USDT perp (S3)        : %d" % len(perp_usdt))
    out("BUGUN TRADING olan USDT perp         : %d" % len(canli))
    out("bugun SETTLING (delist suruyor)      : %d" % len(settling))
    out("artik listeli OLMAYAN                : %d  (evrenin %%%.1f'i)"
        % (len(yok), 100.0 * len(yok) / len(perp_usdt)))
    out("spot bacagi eslesen (islenebilir)    : %d" % len(M["esle"]))
    out("funding verisi yuklenen              : %d" % len(M["syms"]))
    fi = ev.get("funding_info") or []
    dist = {}
    for x in fi:
        dist[x.get("fundingIntervalHours")] = dist.get(x.get("fundingIntervalHours"), 0) + 1
    out("funding periyodu (BUGUN, fundingInfo): %s" % sorted(dist.items()))
    SAY = M["SAY"]
    for yil in (2022, 2023, 2024, 2025, 2026):
        gb = _gun(int(datetime(yil, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)) - M["g0"]
        ge = _gun(int(datetime(yil + 1, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)) - M["g0"]
        gb, ge = max(0, gb), min(M["ng"], ge)
        if ge <= gb:
            continue
        blok = SAY[:, gb:ge]
        aktif = blok.sum(axis=1) > 0
        if aktif.sum() == 0:
            continue
        ort_gunluk = blok[aktif].sum(axis=1) / np.maximum((blok[aktif] > 0).sum(axis=1), 1)
        out("  %d: aktif sembol %3d  gun basina ortalama odeme %.2f  (3=8sa, 6=4sa)"
            % (yil, int(aktif.sum()), float(np.median(ort_gunluk))))
    out("")
    out("NOT: brief 'x8sa' varsayiyor. Odeme sayisi gun basina 3'ten 6'ya")
    out("     kaydi; yillik cevirimde sabit 8sa carpani kullanmak 4 saatlik")
    out("     sembollerin getirisini TAM YARIYA bolerdi. Bu script funding'i")
    out("     GUNE toplar, carpan kullanmaz.")
    return {"perp_tum": len(perp_usdt), "canli": len(canli), "yok": len(yok),
            "esle": len(M["esle"]), "settling": len(settling)}


def bolum2_taban(M, out, kesif_son):
    F = M["F"]
    out("")
    out("=" * 78)
    out("BOLUM 2 -- FUNDING TABAN DAGILIMI (gunluk, tum sembol-gun)")
    out("=" * 78)
    f = F[np.isfinite(F)]
    q = np.percentile(f, [1, 5, 25, 50, 75, 95, 99])
    out("n sembol-gun = %d" % f.size)
    out("gunluk funding yuzdelikleri (%/gun):")
    out("  p1=%.5f p5=%.5f p25=%.5f MEDYAN=%.5f p75=%.5f p95=%.5f p99=%.5f"
        % tuple(100 * x for x in q))
    out("  ortalama=%.5f%%/gun   pozitif oran=%.4f" % (100 * f.mean(), float((f > 0).mean())))
    out("  MEDYAN yillik (x365, bilesik degil) = %+.2f%%/yil" % (100 * q[3] * 365))
    out("  ORTALAMA yillik (x365)              = %+.2f%%/yil" % (100 * f.mean() * 365))
    # bugunku enstantane -- brief'in sayisiyla karsilastirma
    son = F[:, M["ng"] - 2]
    son = son[np.isfinite(son)]
    if son.size:
        out("  SON TAM GUN (%s): n=%d medyan=%.5f%%/gun (=%+.2f%%/yil) pozitif=%.3f"
            % (_tarih(M["g1"] - 1), son.size, 100 * np.median(son),
               100 * np.median(son) * 365, float((son > 0).mean())))
    # kesif/dogrulama ayrimi
    out("")
    out("ZAMAN AYRIMI (onceden yazili, %70/%30):")
    out("  KESIF     : %s .. %s" % (_tarih(M["g0"]), _tarih(M["g0"] + kesif_son)))
    out("  DOGRULAMA : %s .. %s" % (_tarih(M["g0"] + kesif_son + 1), _tarih(M["g1"])))
    return {"medyan_gunluk": float(q[3]), "ort_gunluk": float(f.mean()),
            "pozitif_oran": float((f > 0).mean())}


def bolum3_kalicilik(M, out, kesif_son):
    """Bugunku yuksek funding yarinkini ONGORUYOR MU?"""
    F = M["F"]
    ng = M["ng"]
    out("")
    out("=" * 78)
    out("BOLUM 3 -- KALICILIK")
    out("=" * 78)
    sonuc = {}

    # 3.1 havuzlanmis otokorelasyon (ham) ve sembol-ici (sembol ortalamasi cikarilmis)
    ort = np.nanmean(F, axis=1, keepdims=True)
    Fd = F - ort
    out("")
    out("3.1 Otokorelasyon -- Spearman rho")
    out("   k    HAM(havuzlanmis)   n          SEMBOL-ICI(demeaned)   n")
    for k in (1, 7, 30):
        x = F[:, :-k].ravel()
        y = F[:, k:].ravel()
        r1, n1 = _spearman(x, y)
        xd = Fd[:, :-k].ravel()
        yd = Fd[:, k:].ravel()
        r2, n2 = _spearman(xd, yd)
        out("  %3d   %+.4f            %-10d %+.4f                %-10d" % (k, r1, n1, r2, n2))
        sonuc["rho_ham_%d" % k] = r1
        sonuc["rho_ici_%d" % k] = r2
    out("  HAM rho sembol kimligini de tasir (hep yuksek odeyen sembol vardir);")
    out("  SEMBOL-ICI rho 'bugunku SAPMA yarinki sapmayi ongoruyor mu' sorusudur.")

    # 3.2 AR(1) ve yari omur
    x = F[:, :-1].ravel()
    y = F[:, 1:].ravel()
    m = np.isfinite(x) & np.isfinite(y)
    lr = stats.linregress(x[m], y[m])
    hl = np.log(0.5) / np.log(lr.slope) if 0 < lr.slope < 1 else np.nan
    out("")
    out("3.2 AR(1): f[t+1] = a + b*f[t]   (havuzlanmis, n=%d)" % int(m.sum()))
    out("  b = %.4f  (s.h. %.5f)   R^2 = %.4f   YARI OMUR = %.2f gun"
        % (lr.slope, lr.stderr, lr.rvalue ** 2, hl))
    sonuc["ar1_b"] = float(lr.slope)
    sonuc["ar1_yarim_omur"] = float(hl)

    # 3.3 KARAR-ILGILI test: capraz kesitte sirala, ileriye bak
    out("")
    out("3.3 Capraz kesit ongoru -- 'bugun en cok odeyeni sec, H gun sonra ne oluyor?'")
    out("    Her gun semboller 7 gunluk funding ortalamasina gore siralanir;")
    out("    Spearman(siralama, ONUMUZDEKI H gunun ortalama funding'i).")
    R7 = _yuvarlanan_ort(F, 7)
    for H in (1, 7, 30):
        ileri = _yuvarlanan_ort(np.concatenate([F[:, 1:], np.full((F.shape[0], 1), np.nan)],
                                               axis=1)[:, ::-1], H)[:, ::-1]
        rlist_k, rlist_d = [], []
        for g in range(ISINMA_GUN, ng - H - 1, H):     # ORTUSMEYEN gunler
            r, n = _spearman(R7[:, g], ileri[:, g])
            if np.isfinite(r) and n >= 30:
                (rlist_k if g <= kesif_son else rlist_d).append(r)
        for ad, lst in (("KESIF", rlist_k), ("DOGRULAMA", rlist_d)):
            n, o, sh, t = _ozet(lst)
            out("  H=%2d  %-10s gun=%3d  ort rho=%+.4f  s.h.=%.4f  t=%+.2f"
                % (H, ad, n, o, sh, t))
            sonuc["xs_rho_H%d_%s" % (H, ad)] = o

    # 3.4 desil bozunmasi -- yari omur (KESIF diliminden)
    out("")
    out("3.4 Ust desil bozunmasi (KESIF dilimi): gun g'de 7g funding'e gore ust")
    out("    %10 secilir, k gun sonraki ORTALAMA funding'i izlenir (evren")
    out("    ortalamasina gore fazlasi).")
    lag = [0, 1, 2, 3, 5, 7, 14, 21, 30, 45, 60]
    fazla = {k: [] for k in lag}
    for g in range(ISINMA_GUN, min(kesif_son, ng - 61)):
        r = R7[:, g]
        mm = np.isfinite(r)
        if mm.sum() < 40:
            continue
        esik = np.percentile(r[mm], 90)
        sec = mm & (r >= esik)
        if sec.sum() < 4:
            continue
        for k in lag:
            fk = F[:, g + k]
            ok = np.isfinite(fk)
            if (sec & ok).sum() < 4 or ok.sum() < 20:
                continue
            fazla[k].append(float(np.mean(fk[sec & ok]) - np.mean(fk[ok])))
    out("   k(gun)  fazla funding(%/gun)   s.h.       t      baslangicin %'i")
    b0 = None
    for k in lag:
        n, o, sh, t = _ozet(fazla[k])
        if k == 0:
            b0 = o
        out("   %3d     %+.5f              %.5f   %+6.2f   %.3f"
            % (k, 100 * o, 100 * sh, t, (o / b0) if b0 else np.nan))
    # yari omur: fazla'nin yariya dustugu k
    hl_desil = np.nan
    for k in lag:
        n, o, sh, t = _ozet(fazla[k])
        if b0 and o < 0.5 * b0:
            hl_desil = k
            break
    out("   -> ust desil fazlasinin YARI OMRU ~ %s gun" % hl_desil)
    sonuc["desil_yarim_omur"] = hl_desil
    sonuc["desil_fazla_0"] = b0
    return sonuc


def _kural_kos(M, N, X, Y, g_bas, g_son, hacim_ok, R, GEC=None):
    """Tek kuralin bir zaman diliminde kosulmasi. Maliyetler BASTAN dahil."""
    F, P, S = M["F"], M["P"], M["S"]
    if GEC is None:
        GEC = M["GEC"]
    ns, ng = F.shape
    acik = {}          # sym_idx -> [giris_gun, P_ent, S_ent]
    poz_getiri, poz_gun, poz_tip = [], [], []
    poz_max_basis, poz_max_fiyat = [], []
    poz_funding, poz_fiyat = [], []
    gunluk = np.zeros(ng)
    dolu_slot = np.zeros(ng)
    islem = 0

    def kapat(i, g, sebep):
        nonlocal islem
        gi, pe, se = acik.pop(i)
        p, s = P[i, g], S[i, g]
        if not (np.isfinite(p) and np.isfinite(s)):
            return
        fnd = 0.0
        mx_b, mx_p = 0.0, 0.0
        b_ent = P[i, gi] / S[i, gi] - 1.0
        for d in range(gi + 1, g + 1):
            if np.isfinite(F[i, d]) and np.isfinite(P[i, d]):
                fnd += F[i, d] * (P[i, d] / pe)
            if np.isfinite(P[i, d]) and np.isfinite(S[i, d]):
                mx_b = max(mx_b, (P[i, d] / S[i, d] - 1.0) - b_ent)
                mx_p = max(mx_p, P[i, d] / pe - 1.0)
        fiyat = (s / se - 1.0) - (p / pe - 1.0)
        r = fiyat + fnd - GIDIS_DONUS_MALIYET
        poz_getiri.append(r)
        poz_funding.append(fnd)
        poz_fiyat.append(fiyat)
        poz_gun.append(g - gi)
        poz_tip.append(sebep)
        poz_max_basis.append(mx_b)
        poz_max_fiyat.append(mx_p)
        islem += 1

    for g in range(max(g_bas, ISINMA_GUN), g_son + 1):
        dolu_slot[g] = len(acik)
        # 1. gunluk PnL (dun acik olan pozisyonlar)
        for i, (gi, pe, se) in list(acik.items()):
            if g <= gi:
                continue
            if GEC[i, g] and GEC[i, g - 1]:
                dp = (P[i, g] - P[i, g - 1]) / pe
                ds = (S[i, g] - S[i, g - 1]) / se
            else:
                dp = ds = 0.0
            fd = F[i, g] * (P[i, g] / pe) if np.isfinite(F[i, g]) and np.isfinite(P[i, g]) else 0.0
            gunluk[g] += (ds - dp + fd) / MAX_POZ
        # 2. cikislar
        for i in list(acik.keys()):
            gi = acik[i][0]
            if g <= gi:
                continue
            if not GEC[i, g]:
                # delist / veri kesildi / basis bozuldu -> son GECERLI gunden cik
                gg = g - 1
                while gg > gi and not GEC[i, gg]:
                    gg -= 1
                kapat(i, gg, "delist")
                gunluk[g] -= GIRIS_MALIYET / MAX_POZ
                continue
            gs = g - SINYAL_GECIKME
            if not np.isfinite(R[i, gs]) or R[i, gs] < Y:
                kapat(i, g, "sinyal")
                gunluk[g] -= GIRIS_MALIYET / MAX_POZ
        # 3. girisler
        if len(acik) < MAX_POZ:
            r = R[:, g - SINYAL_GECIKME].copy()
            uygun = np.isfinite(r) & (r >= X) & hacim_ok[:, g] & GEC[:, g]
            # slot sayisi bagladiginda EN YUKSEK sinyalli sembol girer
            aday = np.where(uygun)[0]
            aday = aday[np.argsort(-r[aday], kind="stable")]
            for i in aday:
                if i in acik:
                    continue
                if len(acik) >= MAX_POZ:
                    break
                acik[int(i)] = [g, float(P[i, g]), float(S[i, g])]
                gunluk[g] -= GIRIS_MALIYET / MAX_POZ
    # dilim sonunda acik kalanlar kapatilmaz (getiri sayimina girmez, gunluk
    # PnL'de zaten var)
    return {"gunluk": gunluk[max(g_bas, ISINMA_GUN):g_son + 1],
            "poz_getiri": np.array(poz_getiri), "poz_gun": np.array(poz_gun),
            "poz_tip": poz_tip, "poz_max_basis": np.array(poz_max_basis),
            "poz_max_fiyat": np.array(poz_max_fiyat), "islem": islem,
            "poz_funding": np.array(poz_funding), "poz_fiyat": np.array(poz_fiyat),
            "dolu_slot": dolu_slot[max(g_bas, ISINMA_GUN):g_son + 1],
            "acik_kalan": len(acik)}


def _perf(g):
    n = len(g)
    if n == 0:
        return dict(n=0, yillik=np.nan, sh=np.nan, t=np.nan, sharpe=np.nan, dd=np.nan)
    ort, sd = float(g.mean()), float(g.std(ddof=1)) if n > 1 else 0.0
    yillik = ort * 365
    sh = (sd / np.sqrt(n)) * 365 if sd > 0 else np.nan
    kum = np.cumsum(g)
    dd = float(np.max(np.maximum.accumulate(kum) - kum)) if n else np.nan
    return dict(n=n, yillik=yillik, sh=sh, t=(yillik / sh if sh and sh > 0 else np.nan),
                sharpe=(ort / sd * np.sqrt(365) if sd > 0 else np.nan), dd=dd,
                toplam=float(kum[-1]))


def bolum4_backtest(M, out, kesif_son):
    out("")
    out("=" * 78)
    out("BOLUM 4 -- TASIMA BACKTEST (ucret BASTAN dahil)")
    out("=" * 78)
    out("Kural ailesi (ONCEDEN yazili): 'son N gunun ortalama funding'i X'in")
    out("ustundeyse gir; Y'nin altina inerse cik.' Esitlikte agirlik, en fazla")
    out("%d es zamanli pozisyon, sermaye %d slota bolunur (bos slot 0 kazanir)." % (MAX_POZ, MAX_POZ))
    out("Maliyet: giris %.4f + cikis %.4f = %.4f (spot taker %.4f + perp taker %.4f, x2)"
        % (GIRIS_MALIYET, GIRIS_MALIYET, GIDIS_DONUS_MALIYET, SPOT_TAKER, PERP_TAKER))
    out("Likidite suzgeci: perp 7g medyan quote hacmi >= %.0f USD" % MIN_HACIM_USD)
    out("HIPOTEZ SAYISI = %d x %d x %d = %d"
        % (len(LOOKBACK_GUN), len(GIRIS_ESIGI), len(CIKIS_CARPANI),
           len(LOOKBACK_GUN) * len(GIRIS_ESIGI) * len(CIKIS_CARPANI)))

    V = M["V"]
    hac = np.full(V.shape, np.nan)
    for i in range(V.shape[0]):
        v = V[i]
        for g in range(6, V.shape[1]):
            w = v[g - 6:g + 1]
            w = w[np.isfinite(w)]
            if len(w) >= 4:
                hac[i, g] = np.median(w)
    hacim_ok = np.isfinite(hac) & (hac >= MIN_HACIM_USD)
    out("likidite suzgecini gecen sembol-gun: %d / %d (%%%.1f)"
        % (int(hacim_ok.sum()), int(np.isfinite(M["P"]).sum()),
           100.0 * hacim_ok.sum() / max(1, np.isfinite(M["P"]).sum())))

    R_cache = {N: _yuvarlanan_ort(M["F"], N) for N in LOOKBACK_GUN}
    satir = []
    out("")
    out("KESIF dilimi -- 40 kuralin tamami (secim YALNIZCA burada):")
    out("   N   X(%/gun)  Y       islem  ort tutma  net yillik  s.h.   t     Sharpe  maxDD")
    for N in LOOKBACK_GUN:
        for X in GIRIS_ESIGI:
            for c in CIKIS_CARPANI:
                Y = c * X
                r = _kural_kos(M, N, X, Y, ISINMA_GUN, kesif_son, hacim_ok, R_cache[N])
                p = _perf(r["gunluk"])
                ort_tut = float(np.mean(r["poz_gun"])) if len(r["poz_gun"]) else np.nan
                satir.append((N, X, c, Y, p, r, ort_tut))
                out("  %3d  %.4f    %.4f  %5d  %8.1f   %+8.2f%%  %.2f%%  %+5.2f  %+6.2f  %6.2f%%"
                    % (N, 100 * X, 100 * Y, r["islem"], ort_tut, 100 * p["yillik"],
                       100 * (p["sh"] if np.isfinite(p["sh"]) else 0), p["t"],
                       p["sharpe"], 100 * p["dd"]))
    kazanan = [s for s in satir if np.isfinite(s[4]["yillik"]) and s[4]["yillik"] > 0]
    out("")
    out("KESIFTE net yillik getirisi POZITIF olan kural: %d / %d" % (len(kazanan), len(satir)))

    # ONCEDEN YAZILI SECIM KURALI: kesifte en yuksek net yillik getiri.
    en = max(satir, key=lambda s: (s[4]["yillik"] if np.isfinite(s[4]["yillik"]) else -9e9))
    N, X, c, Y = en[0], en[1], en[2], en[3]
    out("SECILEN KURAL (kesifte en yuksek net yillik): N=%d X=%.4f%%/gun Y=%.4f%%/gun"
        % (N, 100 * X, 100 * Y))

    out("")
    out("DOGRULAMA dilimi -- 40 kuralin tamami (yalnizca SAYIM icin basiliyor;")
    out("secim yukarida yapildi ve DEGISTIRILMEDI):")
    out("   N   X(%/gun)  Y       islem  ort tutma  net yillik  s.h.   t     Sharpe  maxDD")
    dsatir = []
    for N2, X2, c2, Y2, _p, _r, _o in satir:
        r = _kural_kos(M, N2, X2, Y2, kesif_son + 1, M["ng"] - 1, hacim_ok, R_cache[N2])
        p = _perf(r["gunluk"])
        ort_tut = float(np.mean(r["poz_gun"])) if len(r["poz_gun"]) else np.nan
        dsatir.append((N2, X2, c2, Y2, p, r, ort_tut))
        out("  %3d  %.4f    %.4f  %5d  %8.1f   %+8.2f%%  %.2f%%  %+5.2f  %+6.2f  %6.2f%%"
            % (N2, 100 * X2, 100 * Y2, r["islem"], ort_tut, 100 * p["yillik"],
               100 * (p["sh"] if np.isfinite(p["sh"]) else 0), p["t"],
               p["sharpe"], 100 * p["dd"]))

    tutan = 0
    for a, b in zip(satir, dsatir):
        if np.isfinite(a[4]["yillik"]) and a[4]["yillik"] > 0 and \
           np.isfinite(b[4]["yillik"]) and b[4]["yillik"] > 0:
            tutan += 1
    out("")
    out("COKLU KARSILASTIRMA SAYIMI")
    out("  test edilen kural                          : %d" % len(satir))
    out("  KESIFTE pozitif                            : %d   (sansa beklenen ~%d)"
        % (len(kazanan), len(satir) // 2))
    out("  KESIF VE DOGRULAMADA pozitif               : %d   (sansa beklenen ~%d)"
        % (tutan, len(satir) // 4))

    # AILE DUZEYI -- hicbir secim yok, 40 kuralin tamaminin dogrulama sonucu.
    # "Bu kural ailesinden rastgele bir kural secseydim ne olurdu?" sorusunun
    # yanlilik tasimayan cevabi budur.
    dy = np.array([b[4]["yillik"] for b in dsatir], dtype=float)
    ky = np.array([a[4]["yillik"] for a in satir], dtype=float)
    out("")
    out("AILE DUZEYI (secim YOK -- 40 kuralin tamami):")
    out("  KESIF     yillik getiri: medyan %+.2f%%  ortalama %+.2f%%  min %+.2f%%  max %+.2f%%"
        % (100 * np.median(ky), 100 * np.mean(ky), 100 * np.min(ky), 100 * np.max(ky)))
    out("  DOGRULAMA yillik getiri: medyan %+.2f%%  ortalama %+.2f%%  min %+.2f%%  max %+.2f%%"
        % (100 * np.median(dy), 100 * np.mean(dy), 100 * np.min(dy), 100 * np.max(dy)))
    out("  kurallar arasi s.h. (bagimsiz DEGIL, ust sinir): %.2f puan"
        % (100 * dy.std(ddof=1) / np.sqrt(len(dy))))
    rho, _n = _spearman(ky, dy)
    out("  Spearman(KESIF getirisi, DOGRULAMA getirisi) = %+.4f" % rho)
    out("  -> bu sayi 'kesifte iyi olan dogrulamada da iyi mi' sorusunun")
    out("     dogrudan cevabidir; negatifse secim kurali ZARARLIDIR.")

    idx = [i for i, s in enumerate(satir) if s[:4] == en[:4]][0]
    dr = dsatir[idx]
    out("")
    out("SECILEN KURALIN DOGRULAMA SONUCU (ornek disi, tek sayi):")
    p = dr[4]
    r = dr[5]
    out("  islem                = %d" % r["islem"])
    out("  ortalama tutma       = %.1f gun" % dr[6])
    out("  NET yillik getiri    = %+.3f%%  (s.h. %.3f%%, t = %+.2f)"
        % (100 * p["yillik"], 100 * p["sh"], p["t"]))
    out("  Sharpe               = %+.2f" % p["sharpe"])
    out("  dilim toplam getiri  = %+.3f%%  (%d gun)" % (100 * p["toplam"], p["n"]))
    out("  max drawdown         = %.3f%%" % (100 * p["dd"]))
    if len(r["poz_getiri"]):
        pg = r["poz_getiri"]
        n_, o_, sh_, t_ = _ozet(pg)
        out("  pozisyon basina NET  = %+.4f%%  (s.h. %.4f%%, t = %+.2f, n = %d)"
            % (100 * o_, 100 * sh_, t_, n_))
        out("  en kotu tek pozisyon = %+.3f%%" % (100 * pg.min()))
        out("  en iyi tek pozisyon  = %+.3f%%" % (100 * pg.max()))
        out("  kazanan pozisyon     = %.3f" % float((pg > 0).mean()))
        out("")
        out("  GETIRININ AYRISTIRILMASI (pozisyon basina ortalama):")
        out("    toplanan funding        = %+.4f%%" % (100 * float(r["poz_funding"].mean())))
        out("    fiyat/basis bacagi      = %+.4f%%" % (100 * float(r["poz_fiyat"].mean())))
        out("    ucret                   = %+.4f%%" % (-100 * GIDIS_DONUS_MALIYET))
        out("    ---------------------------------------")
        out("    NET                     = %+.4f%%" % (100 * o_))
        out("    -> funding'in %%%.1f'i hedge'in fiyat bacagi tarafindan YENIYOR."
            % (-100 * float(r["poz_fiyat"].mean()) / max(1e-12, float(r["poz_funding"].mean()))))
        ds = r["dolu_slot"]
        out("  slot doluluk: ortalama %.1f / %d  (%%%.1f)  -- bos slotlar SIFIR kazanir"
            % (float(ds.mean()), MAX_POZ, 100.0 * ds.mean() / MAX_POZ))
    # KONTROL GRUBU -- bu rapordaki en onemli tek karsilastirma.
    # "Funding'e HIC BAKMADAN, sadece en likit 20 sembolu hedge'li tut."
    # Eger bu, kuralla ayni getiriyi veriyorsa funding SINYALI hicbir sey
    # katmiyor demektir ve olculen sey yalnizca TABAN funding'dir.
    out("")
    out("KONTROL GRUBU -- funding sinyali bir sey katiyor mu?")
    out("  'Sinyale BAKMA, her gun en likit %d sembolu hedge'li tut' kurali:" % MAX_POZ)
    V = M["V"]
    SIRA = np.full(V.shape, -np.inf)
    ok = np.isfinite(V)
    SIRA[ok] = V[ok]
    for ad, g0_, g1_ in (("KESIF", ISINMA_GUN, kesif_son),
                         ("DOGRULAMA", kesif_son + 1, M["ng"] - 1)):
        rk = _kural_kos(M, 30, -9.0, -9.0, g0_, g1_, hacim_ok, SIRA)
        pk = _perf(rk["gunluk"])
        fnd = float(rk["poz_funding"].mean()) if len(rk["poz_funding"]) else np.nan
        out("    %-10s net %+7.2f%%/yil (s.h. %.2f, t=%+.2f)  islem=%d  ort tutma=%.0f g  poz basina funding %+.4f%%"
            % (ad, 100 * pk["yillik"], 100 * pk["sh"], pk["t"], rk["islem"],
               float(np.mean(rk["poz_gun"])) if len(rk["poz_gun"]) else np.nan, 100 * fnd))
    out("  (bu kontrolde 'sinyal' = perp quote hacmi; esik -9 oldugu icin her")
    out("   uygun sembol girise aday, slotlar en yuksek hacimliye gider)")

    # YILLARA GORE -- rejim bagimliligi
    out("")
    out("SECILEN KURAL, YILLARA GORE (rejim bagimliligi):")
    for yil in (2022, 2023, 2024, 2025, 2026):
        gb = _gun(int(datetime(yil, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)) - M["g0"]
        ge = _gun(int(datetime(yil + 1, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)) - M["g0"]
        gb, ge = max(ISINMA_GUN, gb), min(M["ng"] - 1, ge)
        if ge - gb < 60:
            continue
        ry = _kural_kos(M, en[0], en[1], en[3], gb, ge, hacim_ok, R_cache[en[0]])
        py = _perf(ry["gunluk"])
        dilim = "KESIF" if ge <= kesif_son else ("DOGRULAMA" if gb > kesif_son else "KARISIK")
        out("  %d (%-9s) net %+7.2f%%/yil  s.h. %.2f  t=%+5.2f  islem=%3d  maxDD %.2f%%"
            % (yil, dilim, 100 * py["yillik"], 100 * py["sh"], py["t"], ry["islem"],
               100 * py["dd"]))

    # IKINCI SECIM OLCUTU -- SONRADAN EKLENDI, temiz ornek disi DEGIL.
    en2 = max(satir, key=lambda q: (q[4]["t"] if np.isfinite(q[4]["t"]) else -9e9))
    idx2 = [i for i, q in enumerate(satir) if q[:4] == en2[:4]][0]
    dr2 = dsatir[idx2]
    out("")
    out("  --- IKINCI SECIM OLCUTU (DURUSTLUK NOTU) ---")
    out("  Onceden yazili olcut 'kesifte en yuksek net yillik getiri' idi ve")
    out("  bu olcut standart hatayi HIC saymaz -- dejenere bir kural sececek")
    out("  kadar kirilgandir. Kontrol icin ikinci bir olcut ('kesifte en")
    out("  yuksek t') de hesaplandi:")
    out("  secilen-2: N=%d X=%.4f%%/gun Y=%.4f%%/gun (kesif t=%+.2f, kesif s.h. %.2f puan)"
        % (en2[0], 100 * en2[1], 100 * en2[3], en2[4]["t"], 100 * en2[4]["sh"]))
    if en2[:4] == en[:4]:
        out("  IKI OLCUT AYNI KURALI SECIYOR -- secim kirilgan degil.")
    else:
        out("  Iki olcut FARKLI kural seciyor; asagidaki sayi SONRADAN bakilmistir")
        out("  ve temiz ornek disi DEGILDIR, hukum icin KULLANILMAZ.")
        out("  dogrulama: %+.3f%%/yil (s.h. %.3f%%, t=%+.2f, islem=%d, Sharpe %+.2f, maxDD %.2f%%)"
            % (100 * dr2[4]["yillik"], 100 * dr2[4]["sh"], dr2[4]["t"],
               dr2[5]["islem"], dr2[4]["sharpe"], 100 * dr2[4]["dd"]))

    # Sermaye tabani duyarliligi
    out("")
    out("  SERMAYE TABANI: yukaridaki getiri SPOT NOSYONU basinadir. Perp")
    out("  bacagi ayrica teminat ister; gercek yatirilan sermaye = nosyon*(1+m).")
    for kald, m in (("1x (tam teminatli)", 1.0), ("2x", 0.5), ("3x", 1.0 / 3), ("5x", 0.2)):
        out("    perp kaldirac %-18s -> sermaye getirisi %+.3f%%/yil"
            % (kald, 100 * p["yillik"] / (1 + m)))
    return {"satir": satir, "dsatir": dsatir, "secilen": en, "secilen_dogrulama": dr,
            "kazanan": len(kazanan), "tutan": tutan, "hacim_ok": hacim_ok,
            "R_cache": R_cache, "idx": idx}


def bolum5_maliyet_duyarlilik(M, out, kesif_son, bt):
    out("")
    out("=" * 78)
    out("BOLUM 5 -- MALIYET DUYARLILIGI (kural sabit, yalnizca ucret degisiyor)")
    out("=" * 78)
    global GIRIS_MALIYET, GIDIS_DONUS_MALIYET
    eski_g, eski_gd = GIRIS_MALIYET, GIDIS_DONUS_MALIYET
    N, X, c, Y = bt["secilen"][:4]
    out("Kural: N=%d X=%.4f%%/gun Y=%.4f%%/gun" % (N, 100 * X, 100 * Y))
    out("  senaryo                              gidis-donus   KESIF yillik  DOGR. yillik")
    senaryo = [
        ("ucret YOK (brut -- hukum icin DEGIL)", 0.0),
        ("brief'in tahmini %0.28", 0.0028),
        ("olculen taker-taker %0.30", 0.0030),
        ("maker-maker %0.24 (spot0.10+perp0.02)", 2 * (SPOT_TAKER + PERP_MAKER)),
        ("taker + %0.05 slipaj/bacak", 0.0030 + 0.0020),
        ("taker + %0.10 slipaj/bacak (kapasite ~66k)", 0.0030 + 0.0040),
        ("taker + %0.15 slipaj/bacak", 0.0030 + 0.0060),
        ("taker + %0.25 slipaj/bacak (kapasite ~504k)", 0.0030 + 0.0100),
        ("taker + %0.50 slipaj/bacak", 0.0030 + 0.0200),
    ]
    for ad, gd in senaryo:
        GIDIS_DONUS_MALIYET = gd
        GIRIS_MALIYET = gd / 2
        rk = _kural_kos(M, N, X, Y, ISINMA_GUN, kesif_son, bt["hacim_ok"], bt["R_cache"][N])
        rd = _kural_kos(M, N, X, Y, kesif_son + 1, M["ng"] - 1, bt["hacim_ok"], bt["R_cache"][N])
        pk, pd = _perf(rk["gunluk"]), _perf(rd["gunluk"])
        out("  %-36s %.4f        %+8.2f%%     %+8.2f%%"
            % (ad, gd, 100 * pk["yillik"], 100 * pd["yillik"]))
    GIRIS_MALIYET, GIDIS_DONUS_MALIYET = eski_g, eski_gd
    out("")
    out("5.1 VERI BUTUNLUGU SUZGECININ ETKISI -- bu raporun en kirilgan yeri")
    out("   Ayni kural, BOLUM 0 suzgeci KAPALI olarak (donmus kline'lar ve")
    out("   sembol yeniden kullanimlari iceride) kosuldu:")
    HAM = np.isfinite(M["P"]) & np.isfinite(M["S"])
    for ad, g0_, g1_ in (("KESIF", ISINMA_GUN, kesif_son),
                         ("DOGRULAMA", kesif_son + 1, M["ng"] - 1)):
        rg = _kural_kos(M, N, X, Y, g0_, g1_, bt["hacim_ok"], bt["R_cache"][N])
        rh = _kural_kos(M, N, X, Y, g0_, g1_, bt["hacim_ok"], bt["R_cache"][N], GEC=HAM)
        pg, ph = _perf(rg["gunluk"]), _perf(rh["gunluk"])
        wg = rg["poz_getiri"].min() if len(rg["poz_getiri"]) else np.nan
        wh = rh["poz_getiri"].min() if len(rh["poz_getiri"]) else np.nan
        out("    %-10s SUZGECLI %+8.2f%%/yil (en kotu poz %+.1f%%)   SUZGECSIZ %+8.2f%%/yil (en kotu poz %+.1f%%)"
            % (ad, 100 * pg["yillik"], 100 * wg, 100 * ph["yillik"], 100 * wh))
    out("   Suzgecsiz sayilar VERI ARIZASIDIR, gercek zarar degil: perp delist")
    out("   olunca Binance pozisyonu adil mark fiyatindan kapatir, donmus")
    out("   kline'dan DEGIL. Ama suzgecin hukmu ne kadar tasidigi buradan")
    out("   okunmalidir -- bu rapordaki en buyuk tekil modelleme karari budur.")


def bolum6_riskler(M, out, kesif_son, bt):
    out("")
    out("=" * 78)
    out("BOLUM 6 -- RISKLER")
    out("=" * 78)
    F, P, S = M["F"], M["P"], M["S"]
    R7 = bt["R_cache"][7]
    X = bt["secilen"][1]

    # 6.1 funding ters donmesi
    out("")
    out("6.1 FUNDING TERS DONER")
    sec = np.isfinite(R7) & (R7 >= X)
    ng = M["ng"]
    ertesi_neg, yedi_neg, otuz_neg = [], [], []
    for g in range(ISINMA_GUN, ng - 31):
        idx = np.where(sec[:, g])[0]
        if not len(idx):
            continue
        f1 = F[idx, g + 1]
        ertesi_neg.append(float(np.mean(f1[np.isfinite(f1)] < 0)) if np.isfinite(f1).any() else np.nan)
        w7 = F[idx, g + 1:g + 8]
        yedi_neg.append(float(np.mean(np.nanmin(w7, axis=1) < 0)))
        w30 = F[idx, g + 1:g + 31]
        otuz_neg.append(float(np.mean(np.nanmin(w30, axis=1) < 0)))
    for ad, lst in (("ertesi gun funding < 0", ertesi_neg),
                    ("onumuzdeki 7 gunde EN AZ BIR negatif gun", yedi_neg),
                    ("onumuzdeki 30 gunde EN AZ BIR negatif gun", otuz_neg)):
        n, o, sh, t = _ozet(lst)
        out("  girise uygun sembol-gunlerde P(%s) = %.4f" % (ad, o))
    # ardisik pozitif seri uzunlugu
    seri = []
    for i in range(F.shape[0]):
        f = F[i]
        run = 0
        for g in range(ng):
            if np.isfinite(f[g]) and f[g] > 0:
                run += 1
            else:
                if run:
                    seri.append(run)
                run = 0
        if run:
            seri.append(run)
    seri = np.array(seri)
    if len(seri):
        out("  ardisik POZITIF funding gunu serisi: n=%d medyan=%.0f p75=%.0f p90=%.0f p99=%.0f max=%d"
            % (len(seri), np.median(seri), np.percentile(seri, 75),
               np.percentile(seri, 90), np.percentile(seri, 99), seri.max()))
        out("  -> brief'in '19 gunden uzun pozitif kalmali' sarti: P(seri>=19) = %.4f"
            % float((seri >= 19).mean()))

    # 6.2 basis
    out("")
    out("6.2 BASIS ACILMASI  b = perp/spot - 1")
    B = np.where(M["GEC"], M["B"], np.nan)
    b = B[np.isfinite(B)]
    q = np.percentile(b, [0.1, 1, 5, 25, 50, 75, 95, 99, 99.9])
    out("  n sembol-gun = %d" % b.size)
    out("  p0.1=%+.3f%% p1=%+.3f%% p5=%+.3f%% p25=%+.3f%% MED=%+.3f%% p75=%+.3f%% p95=%+.3f%% p99=%+.3f%% p99.9=%+.3f%%"
        % tuple(100 * x for x in q))
    out("  |b| max = %.2f%%  (GECERLI sembol-gunlerde; suzgec zaten %.0f%%'te kesiyor)"
        % (100 * np.abs(b).max(), 100 * MAX_BASIS))
    Bh = M["B"]
    bh = Bh[np.isfinite(Bh)]
    out("  SUZGECSIZ (ham) dagilim: p1=%+.3f%% MED=%+.3f%% p99=%+.3f%% |b|max=%.0f%%"
        % (100 * np.percentile(bh, 1), 100 * np.median(bh),
           100 * np.percentile(bh, 99), 100 * np.abs(bh).max()))
    r = bt["secilen_dogrulama"][5]
    if len(r["poz_max_basis"]):
        mb = r["poz_max_basis"]
        out("  SECILEN KURALIN pozisyonlarinda giris sonrasi EN KOTU basis acilmasi:")
        out("    medyan %+.3f%%  p90 %+.3f%%  p99 %+.3f%%  max %+.3f%%"
            % (100 * np.median(mb), 100 * np.percentile(mb, 90),
               100 * np.percentile(mb, 99), 100 * mb.max()))

    # 6.3 likidasyon
    out("")
    out("6.3 LIKIDASYON -- perp SHORT bacaginda fiyat yukari firlarsa")
    if len(r["poz_max_fiyat"]):
        mf = r["poz_max_fiyat"]
        out("  pozisyon suresince perp fiyatinin girise gore EN YUKSEK artisi:")
        out("    medyan %+.2f%%  p90 %+.2f%%  p99 %+.2f%%  max %+.2f%%"
            % (100 * np.median(mf), 100 * np.percentile(mf, 90),
               100 * np.percentile(mf, 99), 100 * mf.max()))
        out("  IZOLE marjda kaldirac L -> fiyat ~%s%% yukselince likidasyon:" % "1/L")
        for L in (1, 2, 3, 5, 10):
            esik = 1.0 / L - 0.005      # bakim marji ~%0.5 (BTC icin; altcoinlerde daha yuksek)
            pay = float((mf >= esik).mean())
            out("    L=%2dx  likidasyon esigi ~%+.1f%%  pozisyonlarin %%%.1f'i bu esigi ASTI"
                % (L, 100 * esik, 100 * pay))
        out("  NOT: capraz teminatta spot bacagin kazanci perp zararini karsilar;")
        out("       Binance'te bunun icin Portfolio Margin gerekir. IZOLE marjda")
        out("       hedge'li pozisyon bile likide olabilir -- yukaridaki sayilar")
        out("       bu senaryonun sikligidir.")

    # 6.4 delist
    out("")
    out("6.4 DELIST")
    tipler = {}
    for t_ in r["poz_tip"]:
        tipler[t_] = tipler.get(t_, 0) + 1
    out("  SECILEN KURALIN dogrulama dilimindeki cikis sebepleri: %s" % tipler)
    if len(r["poz_getiri"]):
        for t_ in sorted(tipler):
            m = np.array([x == t_ for x in r["poz_tip"]])
            n, o, sh, tt = _ozet(r["poz_getiri"][m])
            out("    %-8s n=%3d  ort getiri %+.4f%%  s.h. %.4f%%" % (t_, n, 100 * o, 100 * sh))
    # delist edilmis sembollerin son 30 gunu
    ev = M["evren"]
    canli = set(s["symbol"] for s in ev["exchange_info"]
                if s["status"] == "TRADING" and s["contractType"] == "PERPETUAL")
    son30_olu, son30_canli = [], []
    for i, sym in enumerate(M["syms"]):
        f = F[i]
        ok = np.where(np.isfinite(f))[0]
        if len(ok) < 60:
            continue
        son = ok[-1]
        if son >= M["ng"] - 5:
            son30_canli.append(float(np.nanmean(f[max(0, son - 29):son + 1])))
        else:
            son30_olu.append(float(np.nanmean(f[max(0, son - 29):son + 1])))
    n1, o1, s1, t1 = _ozet(son30_olu)
    n2, o2, s2, t2 = _ozet(son30_canli)
    out("  delist olmus sembollerin SON 30 gunundeki ortalama funding:")
    out("    n=%d  ort=%+.5f%%/gun (%+.2f%%/yil)  s.h.=%.5f%%" % (n1, 100 * o1, 100 * o1 * 365, 100 * s1))
    out("  hala listeli sembollerin SON 30 gunu:")
    out("    n=%d  ort=%+.5f%%/gun (%+.2f%%/yil)  s.h.=%.5f%%" % (n2, 100 * o2, 100 * o2 * 365, 100 * s2))
    out("  -> delist oncesi funding %s. Bugunun sembol listesiyle gecmis taramak"
        % ("DAHA DUSUK" if o1 < o2 else "DAHA YUKSEK"))
    out("     bu sembolleri tamamen disarida birakirdi.")

    # 6.5 hayatta kalma yanliligi -- dogrudan olcum
    out("")
    out("6.5 HAYATTA KALMA YANLILIGININ BUYUKLUGU -- ayni kural, sahte evren")
    out("    (yalnizca BUGUN listeli semboller) ile kosuldu:")
    N, X, cc, Y = bt["secilen"][:4]
    sahte = bt["hacim_ok"].copy()
    for i, sym in enumerate(M["syms"]):
        if sym not in canli:
            sahte[i, :] = False
    for ad, g0_, g1_ in (("KESIF", ISINMA_GUN, kesif_son),
                         ("DOGRULAMA", kesif_son + 1, M["ng"] - 1)):
        rg = _kural_kos(M, N, X, Y, g0_, g1_, bt["hacim_ok"], bt["R_cache"][N])
        rs = _kural_kos(M, N, X, Y, g0_, g1_, sahte, bt["R_cache"][N])
        pg, ps = _perf(rg["gunluk"]), _perf(rs["gunluk"])
        out("    %-10s dogru evren %+8.2f%%/yil   sahte(hayatta kalan) %+8.2f%%/yil   fark %+.2f puan"
            % (ad, 100 * pg["yillik"], 100 * ps["yillik"],
               100 * (ps["yillik"] - pg["yillik"])))


def derinlik_olc(cli, kok):
    """ANLIK defter derinligi -- kapasite ve slipaj. Tarihsel defter yok;
    bu olcum bugunun anlik goruntusudur ve rapora oyle yazilir."""
    yol = os.path.join(kok, "derinlik.json.gz")
    if _oku(yol) is not None:
        return
    # Aday secimi: SECILEN KURALIN bugun tutacagi semboller, yani son 30
    # gunun ortalama funding'ine gore en ustteki 25 sembol (spot bacagi olan).
    ev = _oku(os.path.join(kok, "evren.json.gz"))
    _p, esle = perp_spot_eslesmesi(ev)
    bas = _now_ms() - 30 * GUN_MS
    hbas = _now_ms() - 7 * GUN_MS
    skor = []
    for sym in esle:
        if not sym.isascii():
            continue
        fr = _oku(_yol(kok, "funding", sym))
        if not fr:
            continue
        # BACKTEST ILE AYNI likidite suzgeci: perp 7 gunluk medyan quote hacmi
        pk = _oku(_yol(kok, "perp1d", sym))
        if not pk:
            continue
        hv = sorted(x[5] for x in pk if x[0] >= hbas)
        if len(hv) < 4 or hv[len(hv) // 2] < MIN_HACIM_USD:
            continue
        xs = [x[1] for x in fr if x[0] >= bas]
        if len(xs) >= 60:
            skor.append((sum(xs) / 30.0, sym))
    skor.sort(reverse=True)
    aday = [s for _v, s in skor[:25]]
    puan = dict((s, v) for v, s in skor)
    out = {}
    for sym in aday:
        rp = cli.get(FAPI + "/fapi/v1/depth", params={"symbol": sym, "limit": 1000})
        spot_sym, carpan = esle[sym]
        rs = cli.get(SAPI + "/api/v3/depth", params={"symbol": spot_sym, "limit": 1000})
        if rp is None or rs is None:
            continue
        out[sym] = {"perp": rp.json(), "spot": rs.json(), "spot_sym": spot_sym,
                    "carpan": carpan, "funding": puan[sym]}
        time.sleep(0.05)
    _yaz(yol, {"t": _now_ms(), "veri": out})
    _log("[derinlik] %d sembol icin defter alindi" % len(out))


def _kapasite(defter, taraf, max_maliyet):
    """Ortalama gerceklesme fiyati MID'den en fazla `max_maliyet` sapacak
    sekilde bu taraftan kaldirilabilecek EN BUYUK nosyon (USD).

    Referans MID'dir, en iyi fiyat DEGIL: yarim spread gercek bir maliyettir
    ve ince alt-coinlerde tek basina %0.1'i asar. En iyi fiyati referans
    almak, kapasiteyi sistematik olarak fazla gosterirdi."""
    bids, asks = defter.get("bids") or [], defter.get("asks") or []
    if not bids or not asks:
        return 0.0
    mid = 0.5 * (float(bids[0][0]) + float(asks[0][0]))
    seviye = asks if taraf == "ask" else bids
    hedef = mid * (1.0 + max_maliyet) if taraf == "ask" else mid * (1.0 - max_maliyet)
    nos = adet = 0.0
    for px, qty in seviye:
        px, qty = float(px), float(qty)
        if px <= 0 or qty <= 0:
            continue
        n2, a2 = nos + px * qty, adet + qty
        ort = n2 / a2
        if (taraf == "ask" and ort <= hedef) or (taraf == "bid" and ort >= hedef):
            nos, adet = n2, a2
            continue
        payda = 1.0 - hedef / px
        if abs(payda) < 1e-15:
            break
        x = (hedef * adet - nos) / payda
        if x > 0:
            nos += x
        break
    return nos


def _slipaj(seviye, taraf, hedef_usd):
    """taraf='ask' -> alis (ask'leri sup), 'bid' -> satis. Ortalama fiyatin
    en iyi fiyattan sapmasi."""
    if not seviye:
        return np.nan, 0.0
    en_iyi = float(seviye[0][0])
    kalan, maliyet, adet = hedef_usd, 0.0, 0.0
    for px, qty in seviye:
        px, qty = float(px), float(qty)
        nos = px * qty
        al = min(kalan, nos)
        maliyet += al
        adet += al / px
        kalan -= al
        if kalan <= 0:
            break
    if adet == 0:
        return np.nan, 0.0
    ort = maliyet / adet
    slip = (ort / en_iyi - 1.0) if taraf == "ask" else (1.0 - ort / en_iyi)
    return slip, hedef_usd - max(0.0, kalan)


def bolum7_kapasite(kok, out):
    out("")
    out("=" * 78)
    out("BOLUM 7 -- LIKIDITE / KAPASITE (ANLIK defter, tarihsel DEGIL)")
    out("=" * 78)
    d = _oku(os.path.join(kok, "derinlik.json.gz"))
    if not d:
        out("  defter verisi yok -- --asama derinlik ile cekilmeli")
        return
    out("  Olcum ani: %s UTC" % datetime.fromtimestamp(d["t"] / 1000, timezone.utc)
        .strftime("%Y-%m-%d %H:%M"))
    out("  Semboller: BACKTEST ILE AYNI likidite suzgecinden (perp 7g medyan")
    out("  hacim >= 5M USD) gecen, son 30 gunun ortalama funding'ine gore en")
    out("  ustteki 25 sembol -- yani secilen kuralin BUGUN tutacagi semboller.")
    out("  Soru (brief): %0.1 slipajla ne kadar buyukluk girilebilir?")
    out("  Kapasite = DORT bacagin (spot al / perp sat / spot sat / perp al)")
    out("  en dar olani; cunku pozisyon ancak dordu birden dolarsa kurulur.")
    out("")
    out("  sembol         funding%/gun    kap@%0.10(mid)   kap@%0.25(mid)  darbogaz")
    kap10, kap25 = [], []
    atlanan = []
    for sym, v in sorted(d["veri"].items(), key=lambda kv: -kv[1]["funding"]):
        pk = v.get("perp") or {}
        sk = v.get("spot") or {}
        if "bids" not in pk or "bids" not in sk:
            atlanan.append(sym)
            continue
        sat = []
        for ms in (0.001, 0.0025):
            bacak = {
                "spot al": _kapasite(sk, "ask", ms),
                "perp sat": _kapasite(pk, "bid", ms),
                "spot sat": _kapasite(sk, "bid", ms),
                "perp al": _kapasite(pk, "ask", ms),
            }
            en_dar = min(bacak, key=bacak.get)
            sat.append((bacak[en_dar], en_dar))
        kap10.append(sat[0][0])
        kap25.append(sat[1][0])
        out("  %-14s %+.5f      %14s   %14s   %s"
            % (sym, 100 * v["funding"], format(sat[0][0], ",.0f") + " USD",
               format(sat[1][0], ",.0f") + " USD", sat[0][1]))
    if atlanan:
        out("  (defter alinamayan sembol -- spot bacagi yok/kapali: %s)" % atlanan)
    if kap10:
        k10 = np.array(kap10)
        k25 = np.array(kap25)
        out("")
        out("  KAPASITE OZETI (%d sembol):" % len(k10))
        out("    mid'e gore %0.10 maliyette: medyan " + format(float(np.median(k10)), ",.0f")
            + " USD/sembol   toplam " + format(float(k10.sum()), ",.0f") + " USD")
        out("    mid'e gore %0.25 maliyette: medyan " + format(float(np.median(k25)), ",.0f")
            + " USD/sembol   toplam " + format(float(k25.sum()), ",.0f") + " USD")
        out("    20 slotluk portfoyun %0.10 slipajla tasiyabilecegi TOPLAM")
        out("    spot nosyonu ~ " + format(float(np.sort(k10)[::-1][:20].sum()), ",.0f")
            + " USD  (en iyi 20 sembolun toplami)")
        out("")
        out("  NOT: bu bir ANLIK goruntudur, tarihsel defter YOK. Pozisyon 100")
        out("  gun tutuluyor; giris ve cikis tek seferde degil zamana yayilarak")
        out("  yapilabilir, bu kapasiteyi artirir. Ama uc funding'li semboller")
        out("  sistematik olarak INCE -- bu, ucun neden ucta kaldiginin cevabi")
        out("  olabilir ve rapor bunu iddia degil gozlem olarak yazar.")


def bolum8_borsalar(kok, out):
    out("")
    out("=" * 78)
    out("BOLUM 8 -- BORSALAR ARASI FUNDING AYRISMASI")
    out("=" * 78)
    d = _oku(os.path.join(kok, "borsalar.json.gz"))
    if not d:
        out("  veri yok")
        return
    out("  Ayni enstrumanin gunluk funding orani, %s .. %s" % (d["bas"], d["son"]))
    out("")
    out("  sembol      Binance    Bybit      OKX        maks-min   en cok odeyen")
    fark = []
    for sym in sorted(d["ort"]):
        v = d["ort"][sym]
        vals = {k: x for k, x in v.items() if x is not None and np.isfinite(x)}
        if len(vals) < 2:
            continue
        mx, mn = max(vals.values()), min(vals.values())
        fark.append(mx - mn)
        out("  %-11s %-10s %-10s %-10s %+.5f%%  %s"
            % (sym,
               ("%+.5f%%" % (100 * v["binance"])) if v.get("binance") is not None else "-",
               ("%+.5f%%" % (100 * v["bybit"])) if v.get("bybit") is not None else "-",
               ("%+.5f%%" % (100 * v["okx"])) if v.get("okx") is not None else "-",
               100 * (mx - mn), max(vals, key=vals.get)))
    if fark:
        fark = np.array(fark)
        out("")
        out("  ayrisma (maks-min, gunluk): medyan %+.5f%% (=%+.2f%%/yil)  p90 %+.5f%% (=%+.2f%%/yil)"
            % (100 * np.median(fark), 100 * np.median(fark) * 365,
               100 * np.percentile(fark, 90), 100 * np.percentile(fark, 90) * 365))
        out("  n = %d sembol" % len(fark))


def borsalar_topla(cli, kok, gun=30):
    """Bybit ve OKX funding gecmisi -- ayni enstruman, ayni gunler."""
    yol = os.path.join(kok, "borsalar.json.gz")
    if _oku(yol) is not None:
        return
    ev = _oku(os.path.join(kok, "evren.json.gz"))
    canli = [s["symbol"] for s in ev["exchange_info"]
             if s["status"] == "TRADING" and s["contractType"] == "PERPETUAL"
             and s["quoteAsset"] == "USDT"]
    # Bybit evreni
    rb = cli.get("https://api.bybit.com/v5/market/instruments-info",
                 params={"category": "linear", "limit": 1000})
    byb = set()
    if rb:
        j = rb.json()
        byb = set(x["symbol"] for x in j.get("result", {}).get("list", []))
    ro = cli.get("https://www.okx.com/api/v5/public/instruments",
                 params={"instType": "SWAP"})
    okx = {}
    if ro:
        for x in ro.json().get("data", []):
            if x.get("settleCcy") == "USDT":
                okx[x["ctValCcy"] + "USDT"] = x["instId"]
    ortak = [s for s in canli if s in byb and s in okx][:60]
    _log("[borsalar] ortak sembol: %d" % len(ortak))
    bas_ms = _now_ms() - gun * GUN_MS
    ort = {}
    for sym in ortak:
        v = {"binance": None, "bybit": None, "okx": None}
        fr = _oku(_yol(kok, "funding", sym))
        if fr:
            xs = [x[1] for x in fr if x[0] >= bas_ms]
            if xs:
                v["binance"] = sum(xs) / gun
        r = cli.get("https://api.bybit.com/v5/market/funding/history",
                    params={"category": "linear", "symbol": sym,
                            "startTime": bas_ms, "endTime": _now_ms(), "limit": 200})
        if r:
            lst = r.json().get("result", {}).get("list", [])
            if lst:
                v["bybit"] = sum(float(x["fundingRate"]) for x in lst) / gun
        r = cli.get("https://www.okx.com/api/v5/public/funding-rate-history",
                    params={"instId": okx[sym], "before": str(bas_ms), "limit": "100"})
        if r:
            lst = r.json().get("data", [])
            lst = [x for x in lst if int(x["fundingTime"]) >= bas_ms]
            if lst:
                v["okx"] = sum(float(x["fundingRate"]) for x in lst) / gun
        ort[sym] = v
        time.sleep(0.05)
    _yaz(yol, {"ort": ort, "gun": gun,
               "bas": datetime.fromtimestamp(bas_ms / 1000, timezone.utc).strftime("%Y-%m-%d"),
               "son": datetime.fromtimestamp(_now_ms() / 1000, timezone.utc).strftime("%Y-%m-%d")})
    _log("[borsalar] %d sembol" % len(ort))


def olc(kok, rapor_yol=None):
    satirlar = []

    def out(s=""):
        print(s, flush=True)
        satirlar.append(s)

    t0 = time.time()
    M = matris_kur(kok)
    kesif_son = int(KESIF_ORANI * (M["ng"] - 1))
    out("FUNDING/BASIS TASIMA -- OLCUM")
    out("pencere: %s .. %s  (%d gun)" % (_tarih(M["g0"]), _tarih(M["g1"]), M["ng"]))
    out("yuklenen sembol: %d  (matris %d x %d)" % (len(M["syms"]), *M["F"].shape))
    bolum1_evren(M, out)
    gecerlilik(M, out)
    bolum2_taban(M, out, kesif_son)
    bolum3_kalicilik(M, out, kesif_son)
    bt = bolum4_backtest(M, out, kesif_son)
    bolum5_maliyet_duyarlilik(M, out, kesif_son, bt)
    bolum6_riskler(M, out, kesif_son, bt)
    bolum7_kapasite(kok, out)
    bolum8_borsalar(kok, out)
    out("")
    out("olcum suresi: %.0f sn" % (time.time() - t0))
    if rapor_yol:
        with open(rapor_yol, "w", encoding="ascii", errors="replace") as f:
            f.write("\n".join(satirlar))
    return satirlar


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache-dir", default=os.path.join("data", "funding"))
    ap.add_argument("--asama", default="hepsi",
                    choices=["indir", "olc", "derinlik", "hepsi"])
    ap.add_argument("--isci", type=int, default=6)
    ap.add_argument("--rapor", default=None)
    a = ap.parse_args(argv)
    os.makedirs(a.cache_dir, exist_ok=True)
    cli = Istemci(a.isci)
    if a.asama in ("indir", "hepsi"):
        indir(cli, a.cache_dir, a.isci)
    if a.asama in ("derinlik", "hepsi"):
        derinlik_olc(cli, a.cache_dir)
        borsalar_topla(cli, a.cache_dir)
    if a.asama in ("olc", "hepsi"):
        olc(a.cache_dir, a.rapor)
    return 0


if __name__ == "__main__":
    sys.exit(main())
