"""Canli uctan uca dogrulama scripti (Gorev 12).

ELLE calistirilir, CI'da kosmaz, pytest tarafindan toplanmaz (testpaths=tests).
Yeni bir ozellik degil; amaci sistemin gercekten calistigini OLCMEK.

Bu projede birden cok kez "dogru gorunen ama sessizce yanlis veri toplayan"
kod bulundu. Script tam olarak o arizalari hedefler:

  a) Kesif  - `discover()` bir kez ~24 saat ilerideki marketleri donduruyordu;
              o marketler islem gormedigi icin arsiv bos defterlerle dolardi.
              Bu yuzden market SAYMAK yetmez: `range_end` gercekten gelecekte
              mi ve pencere SU AN acik mi, ayri ayri dogrulanir.
  b) RTDS   - Abonelikte `filters` alani gonderilirse akis susuyor; bu yuzden
              `build_subscription()` filtresizdir. Tick/sn olculur.
  c) CLOB   - Canli trafik ~252 mesaj/sn. Tek baglantida 8'den fazla token
              `1013 slow consumer` ile kapaniyor, o yuzden burada da tavan 8.
  d) Kaynak - RTDS degerleri Binance 1dk mum kapanislariyla esiyor, market ise
              Chainlink TWAP ile kapaniyor. Faz 2'nin karar girdisi olan
              gecikme (payload.timestamp -> simdi) her kosuda yeniden olculur.

Kullanim:
    ./.venv/Scripts/python.exe scripts/verify_live.py              # a,b,c,d
    ./.venv/Scripts/python.exe scripts/verify_live.py --seconds 30
    ./.venv/Scripts/python.exe scripts/verify_live.py --archive    # arsiv ozeti

ONKOSUL: GoodbyeDPI mod -2 ile calisiyor olmali; aksi halde bu makineden
Polymarket'e hicbir istek ulasmaz. Script bunu yalnizca RAPORLAR, baslatmaz
(baslatmak yonetici onayi / UAC istemi gerektirir).

HICBIR SAYI UYDURULMAZ. Olculemeyen yerde sayi degil "yok" yazar; bir adim
patlarsa hata oldugu gibi basilir.
"""
import argparse
import asyncio
import json
import logging
import sys
import time
from collections import Counter
from datetime import timezone
from pathlib import Path

import httpx
import websockets

from polybot.core.clock import utc_now
from polybot.core.config import load_config
from polybot.feed import clob_ws, gamma, rtds
from polybot.feed.clob_ws import BookStore
from polybot.net.goodbyedpi import GoodbyeDPI
from polybot.store.writer import Archive

# Tek baglantida olculen `1013 slow consumer` siniri. Asilmaz.
MAX_TOKENS_PER_CONN = 8
DEFAULT_LISTEN_S = 60.0
HTTP_TIMEOUT_S = 20.0
# Bu kadardan az omru kalmis market secilmez: dinleme suresi bitmeden kapanir
# ve "defter bos" gibi gorunur.
MIN_MARKET_REMAINING_S = 20.0
DPI_EXE = Path("tools/goodbyedpi/x86_64/goodbyedpi.exe")


def hr(title: str) -> None:
    print()
    print("=" * 74)
    print(title)
    print("=" * 74)


def _fmt(value) -> str:
    """Olculemeyeni sayi gibi gostermemek icin: bos yerde "yok" yazar."""
    return "yok" if value is None else str(value)


# --- onkosul ---------------------------------------------------------------

def step_dpi() -> bool:
    """GoodbyeDPI calisiyor mu. Baslatmayi DENEMEZ, yalnizca rapor eder.

    `is_running()` tasklist uzerinden bakar, exe yolunu kullanmaz; yol
    yalnizca yapicinin sozlesmesi geregi verilir.
    """
    hr("0) ONKOSUL: GoodbyeDPI")
    try:
        running = GoodbyeDPI(DPI_EXE, "-2").is_running()
    except Exception as exc:
        print(f"  tasklist calistirilamadi: {exc!r}")
        print("  SONUC: bakilamadi - BLOCKED sayilmali.")
        return False
    print(f"  goodbyedpi.exe calisiyor: {running}")
    if not running:
        print("  SONUC: BLOCKED - GoodbyeDPI mod -2 ile ELLE baslatilmali. "
              "UAC istemi gerektirdigi icin bu script baslatamaz.")
    return running


# --- a) kesif --------------------------------------------------------------

async def step_discovery(client, config) -> list:
    """`discover()` cagirir ve marketlerin GERCEKTEN acik oldugunu dogrular."""
    hr("a) KESIF (gamma.discover)")
    t0 = time.monotonic()
    markets = await gamma.discover(client, config)
    elapsed = time.monotonic() - t0
    now = utc_now()
    print(f"  varliklar : {config.assets}")
    print(f"  ufuklar   : {config.horizons}")
    print(f"  sure      : {elapsed:.2f}s")
    print(f"  bulunan market sayisi: {len(markets)}")
    if not markets:
        print("  UYARI: hicbir market donmedi. Slug semasi degismis ya da "
              "Gamma erisilemiyor olabilir.")
        return markets
    print()
    print(f"  {'slug':<34} {'ufuk':>5} {'bitise kalan':>13}  durum")
    trading = 0
    future_end = 0
    for m in sorted(markets, key=lambda x: x.range_end):
        remaining = (m.range_end - now).total_seconds()
        if remaining > 0:
            future_end += 1
        if m.range_start <= now < m.range_end:
            state = "ISLEMDE"
            trading += 1
        elif now < m.range_start:
            state = "gelecek"
        else:
            state = "BITMIS"
        print(f"  {m.slug:<34} {m.horizon_s:>4}s {remaining:>12.1f}s  {state}")
    print()
    print(f"  range_end GELECEKTE olan          : {future_end}/{len(markets)}")
    print(f"  SU AN islem goren (start<=now<end): {trading}/{len(markets)}")
    if not trading:
        # Eski arizanin imzasi: marketler var, hicbiri acik degil.
        print("  UYARI: hicbiri su an islem gormuyor. `discover` bir kez ~24 "
              "saat ilerisini donduruyordu; bu tablo o arizanin imzasidir.")
    return markets


# --- b) RTDS ---------------------------------------------------------------

async def step_rtds(config, seconds: float) -> dict:
    """RTDS'i `seconds` saniye dinler; ham/ayristirilmis sayilari olcer."""
    hr(f"b) RTDS FIYAT AKISI ({seconds:.0f} saniye dinleniyor)")
    subscription = json.dumps(rtds.build_subscription())
    print(f"  abonelik: {subscription}")
    print("  not: `filters` alani GONDERILMEZ - gonderilirse akis susuyor.")
    print("  ... dinleniyor")
    raw_frames = 0
    frames_with_tick = 0
    ticks_total = 0
    per_symbol: Counter = Counter()
    last: dict = {}
    # Dinleme suresi soketin ICINDE olculur: `async with` cikisi kapanis el
    # sikismasini bekler ve o sure dinleme degildir. Disarida olculseydi
    # "tick/sn" gercekte oldugundan dusuk cikardi.
    elapsed = 0.0
    error = None
    try:
        async with websockets.connect(
            config.rtds_ws_url, open_timeout=20, ping_interval=20
        ) as ws:
            await ws.send(subscription)
            started = time.monotonic()
            deadline = started + seconds
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                raw_frames += 1
                ticks = rtds.parse_price_message(raw)
                if ticks:
                    frames_with_tick += 1
                for tick in ticks:
                    ticks_total += 1
                    per_symbol[tick.symbol] += 1
                    last[tick.symbol] = (tick, utc_now())
            elapsed = time.monotonic() - started
    except Exception as exc:
        error = repr(exc)
        print(f"  HATA: RTDS baglantisi patladi: {error}")
    share = f"  ({100.0 * frames_with_tick / raw_frames:.1f}%)" if raw_frames else ""
    print()
    print(f"  gecen sure                    : {elapsed:.1f}s")
    print(f"  ham WS frame                  : {raw_frames}")
    print(f"  tick ureten frame             : {frames_with_tick}{share}")
    print(f"  parse edilen toplam tick      : {ticks_total}")
    if elapsed > 0:
        print(f"  tick/sn (tum semboller)       : {ticks_total / elapsed:.2f}")
    print()
    print(f"  {'sembol':<10} {'tick':>6} {'tick/sn':>9} {'son fiyat':>16}")
    for symbol in sorted(per_symbol):
        count = per_symbol[symbol]
        rate = count / elapsed if elapsed else 0.0
        print(f"  {symbol:<10} {count:>6} {rate:>9.2f} "
              f"{last[symbol][0].price:>16.4f}")
    if not per_symbol:
        print("  (hicbir tick gelmedi)")
    return {"elapsed": elapsed, "raw_frames": raw_frames,
            "frames_with_tick": frames_with_tick, "ticks": ticks_total,
            "per_symbol": dict(per_symbol), "last": last, "error": error}


# --- c) CLOB ---------------------------------------------------------------

def _pick_tokens(markets: list) -> tuple[list[str], list]:
    """Abone olunacak token'lari secer: SU AN islem goren marketler once.

    Omru `MIN_MARKET_REMAINING_S` altinda olanlar elenir (dinleme bitmeden
    kapanirlar) ve en cok omru kalan once gelir. Tavan `MAX_TOKENS_PER_CONN`:
    olculen `1013 slow consumer` siniri.
    """
    now = utc_now()
    def remaining(m):
        return (m.range_end - now).total_seconds()
    live = [m for m in markets
            if m.range_start <= now and remaining(m) >= MIN_MARKET_REMAINING_S]
    if not live:
        # Acik market yoksa hic abone olmamaktansa en yakin acilacak pencereyi
        # dene; sonucta "mesaj gelmedi" de bir olcumdur.
        live = [m for m in markets if remaining(m) > 0]
    tokens: list[str] = []
    used: list = []
    for m in sorted(live, key=remaining, reverse=True):
        pair = [t for t in (m.token_up, m.token_down) if t]
        if len(tokens) + len(pair) > MAX_TOKENS_PER_CONN:
            break
        tokens.extend(pair)
        used.append(m)
    return tokens, used


async def step_clob(config, markets: list, seconds: float) -> dict:
    """Canli marketin token'larina abone olur ve mesaj tiplerini sayar."""
    hr(f"c) CLOB EMIR DEFTERI ({seconds:.0f} saniye dinleniyor)")
    tokens, used = _pick_tokens(markets)
    if not tokens:
        print("  ATLANDI: abone olunacak canli token yok "
              "(kesif hicbir acik market dondurmedi).")
        return {"events": {}, "elapsed": 0.0, "tokens": []}
    now = utc_now()
    for m in used:
        print(f"  market: {m.slug}  (bitise "
              f"{(m.range_end - now).total_seconds():.0f}s)")
    print(f"  abone olunan token: {len(tokens)} "
          f"(tavan {MAX_TOKENS_PER_CONN} - olculen 1013 slow consumer siniri)")
    print("  ... dinleniyor")

    store = BookStore()
    # Uretimdeki gibi PARCA SUZGECI ile uygulanir. Bu betik tek baglanti
    # acar ve butun token'larina birden abone olur, yani suzgecsiz cagri da
    # "dogru"dur - ama uretim artik parca basina suzuyor ve asagida basilan
    # `bayat` (stale_drops) sutunu suzgecsiz olculdugunde uretimdekiyle
    # KIYASLANAMAZ hale gelir: sunucu marketin butun girdilerini her aboneye
    # yolladigi icin abone OLUNMAYAN token'larin girdileri de sayaca girer ve
    # sayaci sisirir (bkz. BookStore.handle). Iki sayinin ayni adla
    # karsilastirilabilmesi icin suzgec geciliyor. Kume sicak dongunun
    # disinda bir kez kuruluyor.
    token_filter = set(tokens)
    events: Counter = Counter()
    frames = 0
    # Bkz. step_rtds: sure soketin ICINDE olculur. CLOB'da fark buyuk -
    # sunucunun gonderme tamponu dolu oldugu icin kapanis el sikismasi
    # saniyeler suruyor ve olculen mesaj/sn'yi yariya indiriyordu.
    elapsed = 0.0
    error = None
    subscription = json.dumps(clob_ws.build_subscription(tokens))
    try:
        async with websockets.connect(
            config.clob_ws_url, open_timeout=20, ping_interval=20
        ) as ws:
            await ws.send(subscription)
            started = time.monotonic()
            deadline = started + seconds
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                frames += 1
                # Uretimdeki cozucunun ta kendisi kullanilir: dogrulama
                # yeniden yazilmis bir kopyayi degil, calisan kodu olcmeli.
                for msg in clob_ws._decode(raw):
                    events[msg.get("event_type") or "(event_type yok)"] += 1
                    store.handle(msg, token_filter)
            elapsed = time.monotonic() - started
    except Exception as exc:
        error = repr(exc)
        print(f"  HATA: CLOB baglantisi patladi: {error}")
    total = sum(events.values())
    print()
    print(f"  gecen sure    : {elapsed:.1f}s")
    print(f"  ham WS frame  : {frames}")
    print(f"  toplam mesaj  : {total}")
    if elapsed > 0:
        print(f"  mesaj/sn      : {total / elapsed:.1f}")
    print()
    print(f"  {'event_type':<22} {'adet':>9} {'oran':>8}")
    for name, count in events.most_common():
        share = (100.0 * count / total) if total else 0.0
        print(f"  {name:<22} {count:>9} {share:>7.1f}%")
    if not events:
        print("  (hicbir mesaj gelmedi)")

    print()
    print("  BookStore uzerinden en iyi alis/satis (defter gercekten olustu mu):")
    print(f"  {'token (ilk 20)':<22} {'seviye':>12} {'best_bid':>20} "
          f"{'best_ask':>20} {'bayat':>7}")
    for token_id in tokens:
        book = store.book(token_id)
        if book is None:
            print(f"  {token_id[:20]:<22} {'DEFTER YOK':>12} {'-':>20} "
                  f"{'-':>20} {'-':>7}")
            continue
        bid, ask = book.best_bid(), book.best_ask()
        bid_s = f"{bid.price:.4f} x {bid.size:.1f}" if bid else "yok"
        ask_s = f"{ask.price:.4f} x {ask.size:.1f}" if ask else "yok"
        levels = f"{len(book.bids)}b/{len(book.asks)}a"
        print(f"  {token_id[:20]:<22} {levels:>12} {bid_s:>20} {ask_s:>20} "
              f"{book.stale_drops:>7}")
    return {"elapsed": elapsed, "frames": frames, "events": dict(events),
            "tokens": tokens, "error": error}


# --- d) kaynak kimligi -----------------------------------------------------

def step_source_identity(result: dict) -> None:
    """RTDS son degeri ve `payload.timestamp` -> simdi gecikmesi.

    Bu sayi Faz 2'nin karar girdisi: RTDS degerleri Binance 1dk mum
    kapanislariyla esiyor, market ise Chainlink TWAP ile kapaniyor. Gecikme
    buyukse "canli fiyat" sanilan seri aslinda gecmisin ortalamasidir.

    Binance'e istek ATILMAZ (proje kisiti: Binance entegrasyonu yok). Burada
    yalnizca RTDS'in kendi zaman damgasiyla duvar saati arasindaki fark
    olculur; Binance mum kapanisi karsilastirmasi elle yapilmis onceki bir
    olcumdur ve `docs/LIVE_VERIFICATION.md` icinde oyle isaretlenir.
    """
    hr("d) KAYNAK KIMLIGI (RTDS son deger + zaman damgasi gecikmesi)")
    print(f"  arsivlenen kaynak etiketi: {rtds.SOURCE!r}")
    print("  etiket 'chainlink' DEGIL: degerler Binance turevi; marketin")
    print("  resolution kaynagi olan Chainlink TWAP ile ayni seri degildir.")
    last = result.get("last") or {}
    if not last:
        print("  OLCULEMEDI: hic tick gelmedi.")
        return
    print()
    print(f"  {'sembol':<10} {'son deger':>16} "
          f"{'payload.timestamp (UTC)':>28} {'gecikme':>10}")
    for symbol in sorted(last):
        tick, seen_at = last[symbol]
        lag = (seen_at - tick.ts).total_seconds()
        stamp = tick.ts.astimezone(timezone.utc).isoformat(timespec="milliseconds")
        print(f"  {symbol:<10} {tick.price:>16.4f} {stamp:>28} {lag:>9.3f}s")


# --- arsiv ozeti -----------------------------------------------------------

def step_archive(config) -> None:
    """Dort tablonun satir sayisi + defter ornekleme kadansi.

    DIKKAT: DuckDB dosya kilidi surec disi ve tekelcidir; bu adim toplayici
    CALISMIYORKEN kosturulmali, aksi halde acilis patlar.
    """
    hr("ARSIV OZETI")
    print(f"  veri dizini: {config.data_dir}")
    try:
        archive = Archive(config.data_dir, read_only=True)
    except Exception as exc:
        print(f"  HATA: arsiv acilamadi: {exc!r}")
        print("  (toplayici hala calisiyor olabilir - DuckDB kilidi tekelcidir)")
        return
    try:
        for table in ("markets", "prices", "books", "trades"):
            count = archive.query(f"SELECT count(*) FROM {table}")[0][0]
            note = ""
            if table == "trades" and count == 0:
                note = "   <- sifir OLABILIR: o pencerede islem gecmemis olabilir"
            print(f"  {table:<8} satir: {count:>10}{note}")

        distinct_ts, first_ts, last_ts, tokens = archive.query(
            "SELECT count(DISTINCT ts), min(ts), max(ts), "
            "count(DISTINCT token_id) FROM books"
        )[0]
        print()
        print("  DEFTER ORNEKLEME KADANSI (1 Hz bekleniyor)")
        print(f"    farkli ts sayisi : {_fmt(distinct_ts)}")
        print(f"    farkli token     : {_fmt(tokens)}")
        print(f"    ilk ts           : {_fmt(first_ts)}")
        print(f"    son ts           : {_fmt(last_ts)}")
        if first_ts is not None and last_ts is not None:
            span = (last_ts - first_ts).total_seconds()
            print(f"    kapsanan sure    : {span:.1f}s")
            if span > 0:
                print(f"    ornek/sn         : {distinct_ts / span:.3f}"
                      "  (mesaj basina yazilsaydi on binlerce olurdu)")

        symbols, p_first, p_last = archive.query(
            "SELECT count(DISTINCT symbol), min(ts), max(ts) FROM prices")[0]
        print()
        print("  FIYAT SERISI")
        print(f"    farkli sembol    : {_fmt(symbols)}")
        print(f"    ilk / son ts     : {_fmt(p_first)} / {_fmt(p_last)}")
    finally:
        archive.close()


# --- giris noktasi ---------------------------------------------------------

async def _amain(args) -> int:
    config = load_config()
    print(f"kosum zamani (UTC): {utc_now().isoformat(timespec='seconds')}")
    print(f"gamma   : {config.gamma_url}")
    print(f"rtds    : {config.rtds_ws_url}")
    print(f"clob ws : {config.clob_ws_url}")

    if args.archive:
        step_archive(config)
        return 0

    if not step_dpi() and not args.force:
        print("\nBLOCKED: GoodbyeDPI calismiyor. --force ile yine de denenebilir.")
        return 2

    async with httpx.AsyncClient(
        timeout=HTTP_TIMEOUT_S,
        headers={"User-Agent": config.user_agent},
    ) as client:
        markets = await step_discovery(client, config)

    # Adimlar sirayla kosar (ciktinin okunabilir kalmasi icin); CLOB once,
    # cunku kesfedilen pencere yaslandikca kapanmaya yaklasiyor.
    clob_result = await step_clob(config, markets, args.seconds)
    rtds_result = await step_rtds(config, args.seconds)
    step_source_identity(rtds_result)

    hr("OZET (yalnizca olculen degerler)")
    print(f"  kesfedilen market : {len(markets)}")
    rtds_elapsed = rtds_result.get("elapsed") or 0.0
    rate = f"{rtds_result['ticks'] / rtds_elapsed:.2f}/sn" if rtds_elapsed else "olculemedi"
    print(f"  RTDS tick         : {rtds_result.get('ticks', 0)}  ({rate})")
    clob_total = sum(clob_result.get("events", {}).values())
    clob_elapsed = clob_result.get("elapsed") or 0.0
    crate = f"{clob_total / clob_elapsed:.1f}/sn" if clob_elapsed else "olculemedi"
    print(f"  CLOB mesaj        : {clob_total}  ({crate})")
    print()
    print("  Arsiv satir sayilari icin toplayiciyi kosturun, sonra:")
    print("    ./.venv/Scripts/python.exe scripts/verify_live.py --archive")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="verify_live",
        description="Polybot canli uctan uca dogrulama (elle calistirilir).",
    )
    parser.add_argument(
        "--seconds", type=float, default=DEFAULT_LISTEN_S,
        help=f"RTDS/CLOB dinleme suresi (varsayilan {DEFAULT_LISTEN_S:.0f})")
    parser.add_argument(
        "--archive", action="store_true",
        help="Yalnizca arsiv ozetini yazdir (toplayici KAPALIYKEN)")
    parser.add_argument(
        "--force", action="store_true",
        help="GoodbyeDPI calismasa da devam et")
    parser.add_argument(
        "--verbose", action="store_true",
        help="Kutuphane loglarini da goster")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return asyncio.run(_amain(args))
    except KeyboardInterrupt:
        print("\niptal edildi")
        return 130


if __name__ == "__main__":
    sys.exit(main())
