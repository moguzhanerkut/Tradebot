"""Tahmin GEREKTIRMEYEN yapisal kenar var mi? -- arsivde olcum.

Soru: Up ve Down tamamlayici oldugu icin

    ask_up + ask_down + ucret < 1   ->  IKISINI DE AL, kesin kar
    bid_up + bid_down - ucret > 1   ->  IKISINI DE SAT, kesin kar

Bu hicbir tahmin gerektirmez. Arsivde iki bacagin da defteri var; olculebilir.

EN BUYUK TEHLIKE VE BU SCRIPT'IN OMURGASI
-----------------------------------------
"Gercek arbitraj" ile "bizim veri hattimizin urettigi hayalet" AYNI SAYIYI
uretir ve sakin olan -- "kar buldum" -- yanlis olandir. Bu yuzden script tek
bir sayi basmaz; her adayi bes BAGIMSIZ olcuye karsi tartar (bkz. `bolum_6`):

  1. Defter yasi gradyani     -- firsat orani goruntunun bayatligiyla artiyor mu?
  2. Islem supurme testi      -- firsat aninda iki bacakta da o seviyeden islem
                                 gecti mi? KONTROL grubuyla (firsatsiz, taze,
                                 iki tarafli anlar) karsilastirilir.
  3. Onceki 2 saniyedeki hareket -- aday, bacaklardan biri siradisi bir sicrama
                                 yaptigi anda mi olusuyor?
  4. Kalicilik                -- kac ardisik 1 Hz goruntude duruyor?
  5. Varliklar arasi es zamanlilik -- btc/eth/sol/xrp ayni saniyede birden
                                 "arbitraj" gosteriyorsa sebep piyasa degil,
                                 TEK bir besleme olayidir.

TEK BIR ORAN TEK BASINA HICBIR SEY SOYLEMEZ. "Adaylarin %2'sinde iki bacakta da
islem gecti" cumlesi, ayni sartlari saglayan firsatsiz anlarda bu oranin %7
oldugu bilinmeden okunamaz. Bu yuzden her hayalet testinin yaninda KONTROL
grubu vardir ve kontrol grubu adaylarla AYNI tazelik/iki-taraflilik suzgecinden
gecer -- tek fark kenarin pozitif olmamasidir.

VERI HATTI TUZAKLARI (polybot/store/schema.py `books` notu)
-----------------------------------------------------------
* `books` yalnizca defter DEGISTIGINDE satir yazar. Iki ardisik ornekleme
  aninda satir olmamasi "veri yok" DEGIL "defter ayni kaldi" demektir --
  bu yuzden iki bacak ASOF (ileri-doldurmali) birlestirilir, ts esitligiyle
  DEGIL. ts esitligi arayan bir sorgu, bir bacagin degisip otekinin
  degismedigi anlari -- yani firsatin dogdugu anlari -- gormezdi.
* Ayni sebeple "bosluk" dort ayri seye isaret edebilir (olu baglanti parcasi,
  abonelik yenilemesi, donmus defter, gercekten degismemis defter) ve arsivde
  dordu de ayni gorunur. Tek savunma goruntu YASI'ni acikca olcup gradyanini
  basmaktir.
* `quote_from_snapshot` kurali: `ask <= bid` CAPRAZ defterdir ve bir kotasyon
  sayilmaz (`ExcludeReason.BAD_BOOK_PRICE`). Capraz defter tam olarak arbitraj
  gibi gorunur; AYRI SAYILIR ve elenir.
* Fiyat izgarasi 0.001; 0.001 altinda / 0.999 ustunde gecerli fiyat YOKTUR.
  Bir bacagin satis tarafi hic yoksa o anda ALIM arbitraji tanimsizdir (NULL
  olarak birakilir, sifir sayilmaz) -- eksik tarafi 0 ya da 1 varsaymak
  kenari uydururdu.

UCRET
-----
`polybot/shadow/fees.py`: `ucret = hisse * feeRate * p * (1-p)`, kripto 0.07.
IKI BACAGIN UCRETI AYRI hesaplanir -- `p` her bacakta farklidir. Tek bir
ortalama `p` kullanmak ucreti 0.5'ten uzakta sistematik olarak sapitirdi.

Kosum:
    .venv/Scripts/python.exe scripts/arastirma_yapisal_kenar.py \
        --data-dir <ARSIV_KOPYASI_DIZINI> [--work-dir <TEMP>]

`--data-dir` icinde `polybot.duckdb` beklenir ve SALT OKUNUR acilir. Ara
tablolar ayri bir DuckDB dosyasina yazilir; arsive hicbir sey yazilmaz.
"""
from __future__ import annotations

import argparse
import os
import time
from collections import defaultdict

import duckdb

# `polybot/shadow/fees.py` ile AYNI degerler. Elle yazilmalarinin sebebi
# script'in urun kodundan bagimsiz kosabilmesi; ayrisirlarsa ASSERT patlar
# (`_ucret_modelini_dogrula`). Sessiz bir ayrisma butun kenarlari yeniden
# fiyatlandirir ve hicbir sey hata vermezdi.
FEE_RATE = 0.07
PRICE_TICK = 0.001
# Maker rebate orani -- MODELLENMIS, OLCULMEMIS. Yalnizca duyarlilik icin.
REBATE_RATE = 0.20

SEP = "=" * 78


def _ucret_modelini_dogrula() -> None:
    try:
        from polybot.shadow.fees import FEE_RATES, MAKER_REBATE_RATES
    except Exception:  # urun kodu yoksa script yine kossun, ama sessiz kalmasin
        print("UYARI: polybot.shadow.fees okunamadi; oranlar DOGRULANMADI.")
        return
    assert FEE_RATES["crypto"] == FEE_RATE, (
        f"ucret orani ayristi: urun {FEE_RATES['crypto']} != script {FEE_RATE}")
    assert MAKER_REBATE_RATES["crypto"] == REBATE_RATE, (
        f"rebate orani ayristi: {MAKER_REBATE_RATES['crypto']} != {REBATE_RATE}")
    print(f"ucret modeli dogrulandi: feeRate={FEE_RATE}, rebate={REBATE_RATE}")


def baslik(t: str) -> None:
    print("\n" + SEP + "\n" + t + "\n" + SEP)


def goster(con, etiket: str, sql: str) -> None:
    cur = con.execute(sql)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    print("\n--- " + etiket)
    print("    " + " | ".join(str(c) for c in cols))
    for r in rows:
        print("    " + " | ".join(
            (("%.6g" % v) if isinstance(v, float) else str(v)) for v in r))


# ---------------------------------------------------------------------------
# 0. Veri hatti
# ---------------------------------------------------------------------------

def kur(con, db_path: str) -> None:
    """`tob` (goruntu basina en iyi seviye) ve `edg` (iki bacak ASOF + kenar)."""
    con.execute("ATTACH IF NOT EXISTS '" + db_path + "' AS src (READ_ONLY)")
    t0 = time.time()
    # Bir goruntu = (token_id, ts) ikilisinin TUM satirlari. Toplayici defteri
    # ancak icerigi degistiginde yazar ve o turda defterin BUTUN seviyelerini
    # yazar -- yani (token, ts) tam bir defterdir, kismi guncelleme degil.
    con.execute("""
      CREATE OR REPLACE TABLE tob AS
      SELECT token_id, ts,
             max(price)          FILTER (WHERE side='bid') AS bid,
             max_by(size, price) FILTER (WHERE side='bid') AS bid_sz,
             min(price)          FILTER (WHERE side='ask') AS ask,
             min_by(size, price) FILTER (WHERE side='ask') AS ask_sz
      FROM src.books GROUP BY token_id, ts""")
    con.execute("""
      CREATE OR REPLACE TABLE mk AS
      SELECT slug, asset, horizon_s, range_start, range_end, token_up, token_down
      FROM src.markets""")
    con.execute("""
      CREATE OR REPLACE TABLE tokmap AS
      SELECT token_up AS token_id, slug FROM mk
      UNION ALL SELECT token_down, slug FROM mk""")
    con.execute("""
      CREATE OR REPLACE TABLE ev AS
      SELECT k.slug, t.ts FROM tob t JOIN tokmap k USING(token_id) GROUP BY 1,2""")
    con.execute("""
      CREATE OR REPLACE TABLE pair AS
      SELECT e.slug, m.asset, m.horizon_s, m.range_start, m.range_end, e.ts,
             u.ts AS up_ts, u.bid AS ubid, u.bid_sz AS ubid_sz,
             u.ask AS uask, u.ask_sz AS uask_sz,
             d.ts AS dn_ts, d.bid AS dbid, d.bid_sz AS dbid_sz,
             d.ask AS dask, d.ask_sz AS dask_sz,
             m.token_up, m.token_down
      FROM ev e JOIN mk m USING(slug)
      ASOF LEFT JOIN tob u ON u.token_id = m.token_up   AND u.ts <= e.ts
      ASOF LEFT JOIN tob d ON d.token_id = m.token_down AND d.ts <= e.ts
      WHERE e.ts <= m.range_end""")
    con.execute("""
      CREATE OR REPLACE TABLE edg AS SELECT *,
        1.0 - (uask+dask) AS brut_al,
        1.0 - (uask+dask)
          - %(f)s*(uask*(1-uask) + dask*(1-dask))  AS kenar_al,
        (ubid+dbid) - 1.0 AS brut_sat,
        (ubid+dbid) - 1.0
          - %(f)s*(ubid*(1-ubid) + dbid*(1-dbid))  AS kenar_sat,
        epoch(ts-up_ts) AS up_yas, epoch(ts-dn_ts) AS dn_yas,
        greatest(epoch(ts-up_ts), epoch(ts-dn_ts)) AS yas,
        (ubid IS NOT NULL AND uask IS NOT NULL AND uask<=ubid) AS up_capraz,
        (dbid IS NOT NULL AND dask IS NOT NULL AND dask<=dbid) AS dn_capraz
      FROM pair""" % {"f": FEE_RATE})
    con.execute(
        "CREATE OR REPLACE TABLE tr AS SELECT ts, token_id, price, size FROM src.trades")
    print("veri hatti kuruldu: %.1f s" % (time.time() - t0))


# ---------------------------------------------------------------------------
# 1. Firsat var mi, ne siklikta
# ---------------------------------------------------------------------------

def bolum_1(con) -> None:
    baslik("1. FIRSAT VAR MI, NE SIKLIKTA")
    goster(con, "arsiv kapsami", """
      SELECT count(*) AS market_saniye, count(DISTINCT slug) AS market,
             min(ts) AS ilk, max(ts) AS son,
             epoch(max(ts)-min(ts))/3600 AS saat FROM edg""")
    goster(con, "ucret oncesi / sonrasi (ham, hicbir eleme yok)", """
      SELECT
        count(*) FILTER (WHERE uask IS NOT NULL AND dask IS NOT NULL) AS al_olculebilir,
        count(*) FILTER (WHERE brut_al>0)  AS brut_al_poz,
        count(*) FILTER (WHERE kenar_al>0) AS kenar_al_poz,
        count(*) FILTER (WHERE ubid IS NOT NULL AND dbid IS NOT NULL) AS sat_olculebilir,
        count(*) FILTER (WHERE brut_sat>0)  AS brut_sat_poz,
        count(*) FILTER (WHERE kenar_sat>0) AS kenar_sat_poz
      FROM edg""")
    goster(con, "eleme merdiveni (AL yonu)", """
      SELECT 'a ham' AS kademe, count(*) n, count(DISTINCT slug) market
        FROM edg WHERE kenar_al>0
      UNION ALL SELECT 'b capraz defter elendi', count(*), count(DISTINCT slug)
        FROM edg WHERE kenar_al>0 AND NOT up_capraz AND NOT dn_capraz
      UNION ALL SELECT 'c + iki bacak da TAZE (yas=0)', count(*), count(DISTINCT slug)
        FROM edg WHERE kenar_al>0 AND NOT up_capraz AND NOT dn_capraz AND yas=0
      ORDER BY 1""")
    goster(con, "eleme merdiveni (SAT yonu)", """
      SELECT 'a ham' AS kademe, count(*) n, count(DISTINCT slug) market
        FROM edg WHERE kenar_sat>0
      UNION ALL SELECT 'b capraz defter elendi', count(*), count(DISTINCT slug)
        FROM edg WHERE kenar_sat>0 AND NOT up_capraz AND NOT dn_capraz
      UNION ALL SELECT 'c + iki bacak da TAZE (yas=0)', count(*), count(DISTINCT slug)
        FROM edg WHERE kenar_sat>0 AND NOT up_capraz AND NOT dn_capraz AND yas=0
      ORDER BY 1""")


def aday_kur(con) -> None:
    """En SIKI yasal aday kumesi + onunla ayni suzgecten gecmis KONTROL grubu."""
    con.execute("""
      CREATE OR REPLACE TABLE aday AS
      SELECT *, CASE WHEN kenar_al>0 THEN 'AL' ELSE 'SAT' END AS yon,
             greatest(kenar_al, kenar_sat) AS kenar
      FROM edg
      WHERE NOT up_capraz AND NOT dn_capraz AND yas=0
        AND (kenar_al>0 OR kenar_sat>0)""")
    con.execute("""
      CREATE OR REPLACE TABLE kontrol AS
      SELECT * FROM edg
      WHERE NOT up_capraz AND NOT dn_capraz AND yas=0
        AND kenar_al<=0 AND kenar_sat<=0
        AND uask IS NOT NULL AND dask IS NOT NULL
        AND ubid IS NOT NULL AND dbid IS NOT NULL
      USING SAMPLE reservoir(20000 ROWS) REPEATABLE (20260914)""")
    for t in ("aday", "kontrol"):
        con.execute("""
          CREATE OR REPLACE TABLE %(t)s_x AS SELECT c.*,
            (SELECT count(*) FROM tr t WHERE t.token_id=c.token_up
               AND t.ts>c.ts AND t.ts<=c.ts+INTERVAL 2 SECOND
               AND t.price<=c.uask+1e-9) AS al_u,
            (SELECT count(*) FROM tr t WHERE t.token_id=c.token_down
               AND t.ts>c.ts AND t.ts<=c.ts+INTERVAL 2 SECOND
               AND t.price<=c.dask+1e-9) AS al_d,
            (SELECT count(*) FROM tr t WHERE t.token_id=c.token_up
               AND t.ts>c.ts AND t.ts<=c.ts+INTERVAL 2 SECOND
               AND t.price>=c.ubid-1e-9) AS sat_u,
            (SELECT count(*) FROM tr t WHERE t.token_id=c.token_down
               AND t.ts>c.ts AND t.ts<=c.ts+INTERVAL 2 SECOND
               AND t.price>=c.dbid-1e-9) AS sat_d,
            (SELECT (b.bid+b.ask)/2 FROM tob b WHERE b.token_id=c.token_up
               AND b.ts<=c.ts-INTERVAL 2 SECOND AND b.bid IS NOT NULL AND b.ask IS NOT NULL
               ORDER BY b.ts DESC LIMIT 1) AS u_mid_onceki,
            (SELECT (b.bid+b.ask)/2 FROM tob b WHERE b.token_id=c.token_down
               AND b.ts<=c.ts-INTERVAL 2 SECOND AND b.bid IS NOT NULL AND b.ask IS NOT NULL
               ORDER BY b.ts DESC LIMIT 1) AS d_mid_onceki
          FROM %(t)s c""" % {"t": t})
    con.execute("""
      CREATE OR REPLACE TABLE aday_t AS SELECT *,
        CASE WHEN yon='AL' THEN (al_u>0 AND al_d>0) ELSE (sat_u>0 AND sat_d>0) END AS teyitli,
        CASE WHEN yon='AL' THEN least(uask_sz,dask_sz) ELSE least(ubid_sz,dbid_sz) END AS boy
      FROM aday_x""")


# ---------------------------------------------------------------------------
# 2-3. Buyukluk ve derinlik
# ---------------------------------------------------------------------------

def bolum_2(con) -> None:
    baslik("2. FIRSAT NE KADAR BUYUK (en iyi seviye)")
    goster(con, "kenar ve boyut dagilimi (siki aday kumesi)", """
      SELECT yon, count(*) n, count(DISTINCT slug) market,
             quantile_cont(kenar,[0.5,0.9,0.99]) AS kenar_q,
             max(kenar) AS kenar_max,
             quantile_cont(boy,[0.5,0.9]) AS boy_q,
             round(sum(boy*kenar),2) AS toplam_usd
      FROM aday_t GROUP BY 1 ORDER BY 1""")
    goster(con, "dolarlar hangi kenar kovasinda? kaci ISLEMLE TEYITLI?", """
      SELECT yon,
        CASE WHEN kenar>0.20 THEN 'a >0.20' WHEN kenar>0.05 THEN 'b 0.05-0.20'
             WHEN kenar>0.02 THEN 'c 0.02-0.05' WHEN kenar>0.005 THEN 'd 0.005-0.02'
             ELSE 'e <=0.005' END AS kova,
        count(*) n, round(sum(boy*kenar),1) usd,
        count(*) FILTER (WHERE teyitli) teyitli,
        round(coalesce(sum(boy*kenar) FILTER (WHERE teyitli),0),1) usd_teyitli
      FROM aday_t GROUP BY 1,2 ORDER BY 1,2""")
    goster(con, "DURUST UST SINIR: yalnizca islemle teyitli adaylar", """
      SELECT count(*) n, round(sum(boy*kenar),2) usd,
             round(sum(boy*kenar) / (SELECT epoch(max(ts)-min(ts))/3600 FROM edg), 3)
               AS usd_saat
      FROM aday_t WHERE teyitli""")


def bolum_3(con) -> None:
    baslik("3. DERINLIK: en iyi seviyenin otesi")
    rows = con.execute(
        "SELECT slug, ts, yon, up_ts, dn_ts, token_up, token_down, teyitli "
        "FROM aday_t").fetchall()
    if not rows:
        print("aday yok.")
        return
    con.execute("""
      CREATE OR REPLACE TEMP TABLE gerek AS
      SELECT DISTINCT token_up AS token_id, up_ts AS ts FROM aday_t
      UNION SELECT token_down, dn_ts FROM aday_t""")
    bk = con.execute("""
      SELECT b.token_id, b.ts, b.side, b.price, b.size FROM src.books b
      JOIN gerek g ON b.token_id=g.token_id AND b.ts=g.ts""").fetchall()
    books = defaultdict(lambda: ([], []))
    for tid, ts, side, px, sz in bk:
        books[(tid, ts)][0 if side == "bid" else 1].append((px, sz))

    def yuru(a, b, al):
        """Kenar pozitif kaldigi surece iki defteri BIRLIKTE tuket.

        Iki bacagi ayri ayri "kenar pozitif olan tum seviyeler" diye toplamak
        YANLIS olurdu: bir bacakta 500 hisse, otekinde 20 hisse varsa
        alinabilecek miktar 20'dir. Bagli olan minimumdur ve seviye seviye
        yeniden baglar.
        """
        a = sorted(a, reverse=not al)
        b = sorted(b, reverse=not al)
        i = j = 0
        q = kar = 0.0
        while i < len(a) and j < len(b):
            pa, sa = a[i]
            pb, sb = b[j]
            fee = FEE_RATE * (pa * (1 - pa) + pb * (1 - pb))
            e = (1.0 - (pa + pb) - fee) if al else ((pa + pb) - 1.0 - fee)
            if e <= 0:
                break
            take = min(sa, sb)
            q += take
            kar += take * e
            a[i] = (pa, sa - take)
            b[j] = (pb, sb - take)
            if sa - take <= 1e-9:
                i += 1
            if sb - take <= 1e-9:
                j += 1
        return q, kar

    out = defaultdict(list)
    for slug, ts, yon, uts, dts, tu, td, teyit in rows:
        ub, ua = books[(tu, uts)]
        db, da = books[(td, dts)]
        q, kar = yuru(ua, da, True) if yon == "AL" else yuru(ub, db, False)
        out[(yon, bool(teyit))].append((q, kar))
    import statistics
    print("\n--- tam defter kapasitesi (kenar pozitif kalirken alinabilen hisse)")
    print("    yon | teyitli | n | medyan_hisse | p90_hisse | max_hisse | toplam_usd")
    for key in sorted(out):
        v = out[key]
        qs = sorted(x[0] for x in v)
        print("    %s | %s | %d | %.1f | %.1f | %.1f | %.2f" % (
            key[0], key[1], len(v), statistics.median(qs),
            qs[int(0.9 * (len(qs) - 1))], qs[-1], sum(x[1] for x in v)))


# ---------------------------------------------------------------------------
# 4-5. Sure ve zaman dagilimi
# ---------------------------------------------------------------------------

def bolum_4(con) -> None:
    baslik("4. NE KADAR DAYANIYOR (1 Hz ornekleme -> bu bir ALT SINIRDIR)")
    for yon, cond in (("AL", "kenar_al>0"), ("SAT", "kenar_sat>0")):
        for lvl, extra in (
                ("a ham", ""),
                ("b capraz elendi", " AND NOT up_capraz AND NOT dn_capraz"),
                ("c + taze (yas=0)",
                 " AND NOT up_capraz AND NOT dn_capraz AND yas=0")):
            con.execute("""
              CREATE OR REPLACE TEMP TABLE run AS
              WITH x AS (SELECT slug, ts, row_number() OVER (PARTITION BY slug ORDER BY ts) rn
                         FROM edg WHERE uask IS NOT NULL AND dask IS NOT NULL
                           AND ubid IS NOT NULL AND dbid IS NOT NULL),
                   y AS (SELECT e.slug, e.ts, x.rn FROM edg e JOIN x USING(slug,ts)
                         WHERE %(c)s %(x)s),
                   z AS (SELECT *, rn - row_number() OVER (PARTITION BY slug ORDER BY ts) g
                         FROM y)
              SELECT slug, g, count(*) uzunluk, epoch(max(ts)-min(ts)) sure
              FROM z GROUP BY 1,2""" % {"c": cond, "x": extra})
            goster(con, yon + " / " + lvl + " -- firsat pencereleri", """
              SELECT count(*) pencere, sum(uzunluk) goruntu,
                     count(*) FILTER (WHERE uzunluk=1) tek_goruntu,
                     quantile_cont(sure,[0.5,0.9]) sure_q, max(sure) sure_max
              FROM run""")


def bolum_5(con) -> None:
    baslik("5. ZAMAN ICINDEKI DAGILIM")
    goster(con, "saatlik (UTC) -- arsivin BASINDA yogunlasiyor mu?", """
      SELECT date_trunc('hour', ts AT TIME ZONE 'UTC') saat, count(*) aday
      FROM aday_t GROUP BY 1 ORDER BY 1""")
    goster(con, "marketin omrunun neresinde (aday)", """
      SELECT horizon_s, count(*) n,
             quantile_cont(epoch(ts-range_start),[0.1,0.5,0.9]) t_rel,
             count(*) FILTER (WHERE ts<range_start) acilis_oncesi,
             count(*) FILTER (WHERE epoch(range_end-ts)<=90) son_90s
      FROM aday_t GROUP BY 1 ORDER BY 1""")
    goster(con, "TABAN (ayni tazelikteki TUM anlar) -- karsilastirma icin", """
      SELECT horizon_s, count(*) n,
             quantile_cont(epoch(ts-range_start),[0.1,0.5,0.9]) t_rel,
             count(*) FILTER (WHERE ts<range_start) acilis_oncesi,
             count(*) FILTER (WHERE epoch(range_end-ts)<=90) son_90s
      FROM edg WHERE yas=0 AND NOT up_capraz AND NOT dn_capraz GROUP BY 1 ORDER BY 1""")


# ---------------------------------------------------------------------------
# 6. Hayalet bataryasi
# ---------------------------------------------------------------------------

def bolum_6(con) -> None:
    baslik("6. HAYALET BATARYASI -- adaylar gercek mi?")
    goster(con, "6.1 DEFTER YASI GRADYANI (capraz olmayan, iki tarafli anlar)", """
      SELECT CASE WHEN yas=0 THEN '0 (o saniye yazildi)' WHEN yas<=1 THEN 'a (0,1]'
                  WHEN yas<=3 THEN 'b (1,3]' WHEN yas<=10 THEN 'c (3,10]'
                  WHEN yas<=30 THEN 'd (10,30]' WHEN yas<=90 THEN 'e (30,90]'
                  ELSE 'f >90' END AS yas_kova,
             count(*) n,
             count(*) FILTER (WHERE kenar_al>0) al,
             count(*) FILTER (WHERE kenar_sat>0) sat,
             round(100.0*count(*) FILTER (WHERE kenar_al>0 OR kenar_sat>0)/count(*),4) yuzde
      FROM edg WHERE NOT up_capraz AND NOT dn_capraz
        AND uask IS NOT NULL AND dask IS NOT NULL
        AND ubid IS NOT NULL AND dbid IS NOT NULL
      GROUP BY 1 ORDER BY 1""")
    goster(con, "6.2 CAPRAZ DEFTER (ask<=bid): ham adaylarin ne kadari", """
      SELECT 'AL' yon, count(*) ham, count(*) FILTER (WHERE up_capraz OR dn_capraz) capraz
        FROM edg WHERE kenar_al>0
      UNION ALL SELECT 'SAT', count(*), count(*) FILTER (WHERE up_capraz OR dn_capraz)
        FROM edg WHERE kenar_sat>0""")
    goster(con, "6.3 ISLEM SUPURME TESTI -- aday vs KONTROL (2 sn ileri pencere)", """
      SELECT 'ADAY-AL' grup, count(*) n,
             count(*) FILTER (WHERE al_u>0) tek_bacak_up,
             count(*) FILTER (WHERE al_d>0) tek_bacak_dn,
             count(*) FILTER (WHERE al_u>0 AND al_d>0) iki_bacak,
             round(100.0*count(*) FILTER (WHERE al_u>0 AND al_d>0)/count(*),2) yuzde
        FROM aday_x WHERE yon='AL'
      UNION ALL SELECT 'KONTROL-AL', count(*), count(*) FILTER (WHERE al_u>0),
             count(*) FILTER (WHERE al_d>0), count(*) FILTER (WHERE al_u>0 AND al_d>0),
             round(100.0*count(*) FILTER (WHERE al_u>0 AND al_d>0)/count(*),2)
        FROM kontrol_x
      UNION ALL SELECT 'ADAY-SAT', count(*), count(*) FILTER (WHERE sat_u>0),
             count(*) FILTER (WHERE sat_d>0), count(*) FILTER (WHERE sat_u>0 AND sat_d>0),
             round(100.0*count(*) FILTER (WHERE sat_u>0 AND sat_d>0)/count(*),2)
        FROM aday_x WHERE yon='SAT'
      UNION ALL SELECT 'KONTROL-SAT', count(*), count(*) FILTER (WHERE sat_u>0),
             count(*) FILTER (WHERE sat_d>0), count(*) FILTER (WHERE sat_u>0 AND sat_d>0),
             round(100.0*count(*) FILTER (WHERE sat_u>0 AND sat_d>0)/count(*),2)
        FROM kontrol_x""")
    goster(con, "6.4 ONCEKI 2 SANIYEDEKI MID HAREKETI -- aday vs KONTROL", """
      SELECT 'ADAY' grup, count(*) n,
             quantile_cont(abs((uask+ubid)/2-u_mid_onceki),[0.5,0.9]) up_hareket,
             quantile_cont(abs((dask+dbid)/2-d_mid_onceki),[0.5,0.9]) dn_hareket
        FROM aday_x WHERE u_mid_onceki IS NOT NULL AND d_mid_onceki IS NOT NULL
      UNION ALL SELECT 'KONTROL', count(*),
             quantile_cont(abs((uask+ubid)/2-u_mid_onceki),[0.5,0.9]),
             quantile_cont(abs((dask+dbid)/2-d_mid_onceki),[0.5,0.9])
        FROM kontrol_x WHERE u_mid_onceki IS NOT NULL AND d_mid_onceki IS NOT NULL""")
    # UYARI: cift-mid toplaminin 1'den ANLIK sapmasi kenarin KENDISIYLE cebirsel
    # olarak baglidir (s-1 = (brut_sat - brut_al)/2), yani adayin sapmasi
    # BAGIMSIZ bir kanit DEGILDIR ve oyle sunulmamalidir. Bagimsiz olan
    # KONTROL grubunun sapmasidir: piyasanin normalde ne kadar tutarli oldugunu
    # soyler ve adaydaki sapmanin buyuklugu ancak ona karsi anlam kazanir.
    goster(con, "6.5 CIFT MID TOPLAMI (yapisal deger 1) -- asil bilgi KONTROL satiri", """
      SELECT 'ADAY' grup, count(*) n, avg((uask+ubid)/2+(dask+dbid)/2) ort,
             avg(abs((uask+ubid)/2+(dask+dbid)/2-1)) ort_sapma FROM aday_x
      UNION ALL SELECT 'KONTROL', count(*), avg((uask+ubid)/2+(dask+dbid)/2),
             avg(abs((uask+ubid)/2+(dask+dbid)/2-1)) FROM kontrol_x""")
    goster(con, "6.6 VARLIKLAR ARASI ES ZAMANLILIK (ayni saniye, kac varlik)", """
      SELECT n_varlik, count(*) saniye, sum(n_aday) aday FROM (
        SELECT date_trunc('second', ts) s, count(DISTINCT asset) n_varlik, count(*) n_aday
        FROM aday_t GROUP BY 1) GROUP BY 1 ORDER BY 1""")
    goster(con, "6.6b bagimsizlik altinda BEKLENEN cok-varlikli saniye sayisi", """
      WITH s AS (SELECT (SELECT epoch(max(ts)-min(ts)) FROM edg) AS toplam_sn),
           a AS (SELECT asset, count(DISTINCT date_trunc('second', ts)) k
                 FROM aday_t GROUP BY 1)
      SELECT round(s.toplam_sn) toplam_sn,
             round(sum(x.k*y.k)/s.toplam_sn, 2) AS beklenen_2li_saniye
      FROM a x JOIN a y ON x.asset < y.asset CROSS JOIN s GROUP BY s.toplam_sn""")


# ---------------------------------------------------------------------------
# 7. Ek soru: saf piyasa yapicilik
# ---------------------------------------------------------------------------

def bolum_7(con) -> None:
    baslik("7. EK SORU -- SAF PIYASA YAPICILIK")
    goster(con, "7.1 spread dagilimi (taze, iki tarafli, bacak basina)", """
      SELECT count(*) n, quantile_cont(sp,[0.1,0.25,0.5,0.75,0.9,0.99]) q, avg(sp) ort
      FROM (
        SELECT uask-ubid sp FROM edg WHERE yas=0 AND NOT up_capraz
          AND ubid IS NOT NULL AND uask IS NOT NULL
        UNION ALL
        SELECT dask-dbid FROM edg WHERE yas=0 AND NOT dn_capraz
          AND dbid IS NOT NULL AND dask IS NOT NULL)""")
    # Saldirgan taraf `trades.side` kolonundan OKUNMUYOR: arsivde 1.28M "BUY"
    # ve 0.13M "SELL" var, yani alan taker yonunu degil emrin hangi token
    # uzerinden girildigini tasiyor (YES satmak = NO almak). Fiyatin mid'e
    # gore yeri tarafsiz ve dogrulanabilir bir olcudur.
    con.execute("""
      CREATE OR REPLACE TABLE tr_mid AS
      SELECT t.ts, t.token_id, t.price, t.size, b.bid, b.ask, epoch(t.ts-b.ts) AS yas
      FROM tr t ASOF LEFT JOIN tob b ON b.token_id=t.token_id AND b.ts<=t.ts""")
    con.execute("""
      CREATE OR REPLACE TABLE odeme AS
      SELECT m.token_up AS token_id, m.horizon_s,
             CASE WHEN r.outcome='Up' THEN 1.0 WHEN r.outcome='Down' THEN 0.0 END AS odeme
        FROM src.markets m JOIN src.resolutions r USING(slug)
      UNION ALL
      SELECT m.token_down, m.horizon_s,
             CASE WHEN r.outcome='Down' THEN 1.0 WHEN r.outcome='Up' THEN 0.0 END
        FROM src.markets m JOIN src.resolutions r USING(slug)""")
    for n in (5, 15, 30):
        con.execute("""
          CREATE OR REPLACE TEMP TABLE ileri AS
          SELECT a.price, a.size, (a.bid+a.ask)/2 AS mid0, a.ask-a.bid AS sp,
                 (f.bid+f.ask)/2 AS midN
          FROM (SELECT * FROM tr_mid WHERE bid IS NOT NULL AND ask IS NOT NULL
                  AND ask>bid AND yas<=2) a
          ASOF LEFT JOIN tob f ON f.token_id=a.token_id AND f.ts<=a.ts+INTERVAL %d SECOND
          WHERE f.bid IS NOT NULL AND f.ask IS NOT NULL AND f.ask>f.bid""" % n)
        goster(con, "7.2 ters secim: mid'e gore maker PnL, N=%d sn" % n, """
          SELECT count(*) n, avg(pnl) pnl_hisse, stddev(pnl)/sqrt(count(*)) sh,
                 avg(pnl)/(stddev(pnl)/sqrt(count(*))) t, sum(size*pnl) toplam_usd,
                 avg(sp)/2 yari_spread
          FROM (SELECT size, sp,
                  CASE WHEN price>mid0 THEN price-midN ELSE midN-price END pnl
                FROM ileri WHERE price<>mid0)""")
    goster(con, "7.3 ASIL OLCU: maker PnL SONUCA kadar (tum islemler)", """
      SELECT count(*) n, sum(size) hisse, avg(pnl) pnl_hisse,
             stddev(pnl)/sqrt(count(*)) sh, avg(pnl)/(stddev(pnl)/sqrt(count(*))) t,
             sum(size*pnl) toplam_usd
      FROM (SELECT t.size,
              CASE WHEN t.price>(t.bid+t.ask)/2 THEN t.price-o.odeme
                   ELSE o.odeme-t.price END pnl
            FROM tr_mid t JOIN odeme o USING(token_id)
            WHERE t.bid IS NOT NULL AND t.ask IS NOT NULL AND t.ask>t.bid AND t.yas<=2
              AND t.price<>(t.bid+t.ask)/2)""")
    goster(con, "7.3b ufka gore", """
      SELECT horizon_s, count(*) n, sum(size) hisse, avg(pnl) pnl_hisse,
             stddev(pnl)/sqrt(count(*)) sh, sum(size*pnl) toplam_usd
      FROM (SELECT o.horizon_s, t.size,
              CASE WHEN t.price>(t.bid+t.ask)/2 THEN t.price-o.odeme
                   ELSE o.odeme-t.price END pnl
            FROM tr_mid t JOIN odeme o USING(token_id)
            WHERE t.bid IS NOT NULL AND t.ask IS NOT NULL AND t.ask>t.bid AND t.yas<=2
              AND t.price<>(t.bid+t.ask)/2) GROUP BY 1 ORDER BY 1""")
    goster(con, "7.3c SADECE DOKUNMADA basilan islemler (gercekci maker seviyesi)", """
      SELECT count(*) n, sum(size) hisse, avg(pnl) pnl_hisse,
             stddev(pnl)/sqrt(count(*)) sh, avg(pnl)/(stddev(pnl)/sqrt(count(*))) t,
             sum(size*pnl) toplam_usd
      FROM (SELECT t.size,
              CASE WHEN t.price=t.ask THEN t.price-o.odeme ELSE o.odeme-t.price END pnl
            FROM tr_mid t JOIN odeme o USING(token_id)
            WHERE t.bid IS NOT NULL AND t.ask IS NOT NULL AND t.ask>t.bid AND t.yas<=1
              AND (t.price=t.ask OR t.price=t.bid))""")
    goster(con, "7.4 rebate DUYARLILIGI (MODELLENMIS, OLCULMEMIS; oran=%s)" % REBATE_RATE,
           """
      SELECT sum(size*%(f)s*price*(1-price)) taker_ucreti,
             sum(size*%(f)s*price*(1-price))*%(r)s tek_maker_ise_rebate,
             sum(size*%(f)s*price*(1-price))*%(r)s/sum(size) rebate_hisse
      FROM tr_mid WHERE bid IS NOT NULL AND ask IS NOT NULL AND ask>bid AND yas<=2
      """ % {"f": FEE_RATE, "r": REBATE_RATE})


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Polymarket Up/Down: yapisal (tahminsiz) kenar olcumu")
    ap.add_argument("--data-dir", required=True,
                    help="polybot.duckdb'yi iceren ARSIV KOPYASI dizini (salt okunur)")
    ap.add_argument("--work-dir", default=None,
                    help="ara tablolarin yazilacagi dizin")
    ap.add_argument("--memory-limit", default="6GB")
    a = ap.parse_args()
    db = os.path.join(a.data_dir, "polybot.duckdb")
    if not os.path.exists(db):
        raise SystemExit("arsiv bulunamadi: " + db)
    work_dir = a.work_dir or os.path.join(a.data_dir, "_yapisal_kenar")
    os.makedirs(work_dir, exist_ok=True)
    work = os.path.join(work_dir, "yapisal_kenar_work.duckdb")

    _ucret_modelini_dogrula()
    print("arsiv  : " + db)
    print("calisma: " + work)
    con = duckdb.connect(work)
    con.execute("PRAGMA memory_limit='" + a.memory_limit + "'")
    con.execute("PRAGMA temp_directory='"
                + os.path.join(work_dir, "ddtmp").replace("\\", "\\\\") + "'")
    kur(con, db.replace("\\", "\\\\"))
    bolum_1(con)
    aday_kur(con)
    bolum_2(con)
    bolum_3(con)
    bolum_4(con)
    bolum_5(con)
    bolum_6(con)
    bolum_7(con)
    con.close()
    print("\nbitti.")


if __name__ == "__main__":
    main()
