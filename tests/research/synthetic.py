"""Kanit kapisi testleri icin SENTETIK ARSIV kurucusu.

Bu dosyanin tek kurali su: **kapinin olctugu sayilari fixture UYDURMAZ,
INSA EDER.** Model olasiligi `fair_value`'nun gercek zincirinden
(tick -> strike -> sigma -> prob_up) cikar; piyasa olasiligi gercek
`books` satirlarindan; shadow PnL gercek `ShadowEngine` dolumlarindan.
Fixture yalnizca GIRDIYI secer - istenen Brier ve PnL degerlerine
ulasmak icin sayilari sonradan duzeltmez. Kendi girdisini taklit eden
bir fixture, kapi hakkinda hicbir sey kanitlamaz.

NASIL TAM DEGER TUTTURULUYOR

  prob_up = Phi( (ln S - ln K) / sqrt(Var) ) ve Var = sigma^2 * (c + W/3).

  - TAM 0.5: karar anindaki son tick fiyati acilis fiyatina BIREBIR esit
    olur (S == K), yani pay tam 0.0 ve Phi(0) = 0.5.
  - TAM 1.0 / 0.0: S, K'dan ~%1 uzaga konur; sigma ise karar anindan
    onceki 600 saniyede +-1e-4'luk kucuk salinimlardan gelir. z ~ 44
    cikar ve Phi(44) kayan noktada TAM 1.0'dir.
  - Seviye sicramasi (K -> S) BILEREK ornekleme boslugunda durur:
    `vol_lookback_s` penceresine girmez, yani sigma'yi salinim genligi
    belirler. Bu sentetik bir kurgudur ve gercek feed hakkinda bir iddia
    DEGILDIR; amaci prob_up'i tam degerlere oturtup Brier'in analitik
    olarak hesaplanabilmesidir.

  Acilis penceresindeki dort tick de ayni fiyattadir, bu yuzden
  SPOT_AT_OPEN ve TWAP_AT_OPEN AYNI strike'i verir - yani bu fixture
  konvansiyon ayrimini SINAMAZ ve kapi da "ayrisma yok" der. Ayrimi
  sinayan test kendi tick'lerini kurar.
"""
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pyarrow as pa

from polybot.core.types import BookLevel, BookSnapshot, Market, PriceTick, Resolution
from polybot.store.writer import Archive

_MARKET_COLUMNS = (
    "market_id", "slug", "asset", "horizon_s", "range_start", "range_end",
    "twap_window_s", "token_up", "token_down", "twap_lookback_s",
    "resolution_source")
_RESOLUTION_COLUMNS = ("market_id", "slug", "outcome", "resolved_at", "source")

T0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

HORIZON_S = 900
# Kapinin SAYMADIGI ufuk. Ayni fixture ile kurulabiliyor olmasi onemli:
# "kapinin bakmadigi ufukta ne oluyor" sorusu ancak iki ufuk AYNI
# kurulumdan cikarsa karsilastirilabilir.
SHORT_HORIZON_S = 300
TWAP_WINDOW_S = 60
DECISION_LEAD_S = 30.0
# Karar ani: aralik acilisindan 810 s sonra (= range_end - 60 - 30).
DECISION_OFFSET_S = HORIZON_S - TWAP_WINDOW_S - int(DECISION_LEAD_S)

ASSET = "btc"
SYMBOL = "btcusdt"
SOURCE = "polymarket_rtds"

# 2'nin kuvveti: dort esit fiyatin ortalamasi kayan noktada TAM ayni sayi
# cikar, yani TWAP strike'i ile spot strike'i birebir esitlenir.
BASE_PRICE = 65536.0
WIGGLE = 1e-4          # sigma'yi belirleyen salinim genligi
LEVEL_MOVE = 0.01      # S = K * (1 +- LEVEL_MOVE)

# Vol penceresi tick'leri: KARAR ANINDAN geriye 120 s, varsayilan olarak
# 10 saniyede bir (13 tick). `MarketPlan.vol_tick_step_s` bunu market
# basina degistirir; salinim genligi adimin KARE KOKUYLE olceklenir, yani
# rastgele yuruyusun kendi olcegiyle. Boylece besleme yogunlugu degisirken
# GERCEK volatilite sabit kalir - Karar 3'un olcumu tam olarak buna
# dayanir: sigma yogunlukla degisiyorsa degisen sey piyasa degil AKIS.
#
# PENCERE KARAR ANINA BAGLI, `range_start`e DEGIL: sabit bir ofset (690 s)
# yalnizca 900 s'lik ufukta dogruydu ve kisa ufuklu bir market kurulmaya
# calisildiginda vol penceresi karar anindan SONRAYA duserdi - yani
# fixture, olcmek istedigi seyi sessizce kuramazdi.
VOL_TICK_SPAN_S = 120
VOL_TICK_STEP_S = 10

# Acilis penceresi tick'leri: range_start - 45, -30, -15, 0.
OPEN_TICK_OFFSETS_S = (-45, -30, -15, 0)

# Defter: karar anindan aralik sonuna 5 saniyede bir goruntu. 5.0 s,
# `ShadowEngine.DEFAULT_MAX_BOOK_BLACKOUT_S` ile ayni; daha seyrek
# yazilsaydi motor marketleri "defter kararmasi" diye atlardi ve fixture
# kapi yerine kendi seyrekligini sinardi.
BOOK_STEP_S = 5
HALF_SPREAD = 0.005
BOOK_SIZE = 100.0


@dataclass(frozen=True)
class MarketPlan:
    """Tek bir sentetik marketin tam tarifi.

    `model`: "up" -> prob_up 1.0, "down" -> 0.0, "coin" -> 0.5
    `outcome`: "Up" | "Down"
    `mid`: defterin orta fiyati, yani piyasanin ima ettigi Up olasiligi
    `fill_shares`: 0.0 ise islem yazilmaz (emir konur, dolmaz)
    `fill_price`: dolumun gerceklestigi seviye (stratejinin kotasyonu)
    """
    model: str
    outcome: str
    mid: float
    fill_shares: float = 0.0
    fill_price: float = 0.0
    # Vol penceresindeki tick araligi (saniye). 120'yi CIFT sayida esit
    # parcaya bolmeli: son tick tam taban seviyede olmali, yoksa "coin"
    # marketinde spot ile strike birebir esitlenmez.
    vol_tick_step_s: int = VOL_TICK_STEP_S
    # Kapanis (TWAP) penceresine yazilacak fiyatlar. Bos birakilirsa o
    # pencerede hic tick olmaz - `log_price_approximation` bunu
    # "olculemedi" diye raporlar, sifir fark diye DEGIL.
    settlement_prices: tuple[float, ...] = ()
    # KARAR ANINDAN `range_end`E kadar tick adimi (saniye). None ise o
    # aralikta hic tick yazilmaz ve ILERIYE donuk sigma referansi
    # OLCULEMEZ - "olculemedi" ile "olculdu" ayni gorunmesin diye
    # varsayilan bilerek None.
    #
    # BU TICK'LER FIYATI DEGISTIREMEZ: karar aninda TWAP penceresi
    # acilmamistir, yani `fair_value` yalnizca `ts <= at` tick'lerini
    # okur. Degistirebilseydi fixture, olcmek istedigi bakis-ilerisi
    # korumasini kendisi delerdi (bkz.
    # `test_the_forward_reference_never_reaches_the_model_price`).
    forward_tick_step_s: float | None = None
    # Ileriye donuk pencerede uygulanan salinim genligi.
    forward_wiggle: float = WIGGLE
    # Bu marketin ufku. Varsayilan kapinin SAYDIGI ufuk; `SHORT_HORIZON_S`
    # verilirse market `wrong_horizon` ile filtrelenir ve yalnizca ufuk
    # TESHISINDE gorunur.
    horizon_s: int = HORIZON_S


def market_for(index: int, horizon_s: int = HORIZON_S,
               start: datetime | None = None) -> Market:
    """`index` numarali market. `start` verilmezse esit ufuklu dizilim.

    `start` PARAMETRESI, KARISIK UFUKLU ARSIV ICIN: marketler zamanda
    ardisik dizilir ve iki ufuk kariştiginda `index * HORIZON_S`
    aritmetigi cakisirdi. Tek ufuklu cagirilarda (mevcut testlerin
    tamami) sonuc BIREBIR ayni kalir.
    """
    if start is None:
        start = T0 + timedelta(seconds=index * horizon_s)
    label = f"{horizon_s // 60}m"
    return Market(
        market_id=f"m{index:05d}",
        slug=f"btc-updown-{label}-{index:05d}",
        asset=ASSET,
        horizon_s=horizon_s,
        range_start=start,
        range_end=start + timedelta(seconds=horizon_s),
        twap_window_s=TWAP_WINDOW_S,
        token_up=f"up{index:05d}",
        token_down=f"dn{index:05d}",
        twap_lookback_s=TWAP_WINDOW_S,
        resolution_source="https://data.chain.link/streams/btc-usd-twap-60s-streams",
    )


def decision_at(market: Market) -> datetime:
    """Karar ani: `range_end - (TWAP penceresi + karar gecikmesi)`.

    MARKETIN KENDISINDEN turer, modul sabitinden DEGIL: sabit ofset
    yalnizca tek bir ufukta dogruydu.
    """
    return market.range_end - timedelta(
        seconds=float(market.twap_window_s) + DECISION_LEAD_S)


def _spot_level(model: str) -> float:
    if model == "up":
        return BASE_PRICE * (1.0 + LEVEL_MOVE)
    if model == "down":
        return BASE_PRICE * (1.0 - LEVEL_MOVE)
    if model == "coin":
        return BASE_PRICE
    raise ValueError(f"bilinmeyen model turu: {model!r}")


def _price_ticks(market: Market, plan: MarketPlan) -> list[PriceTick]:
    ticks: list[PriceTick] = []
    for offset in OPEN_TICK_OFFSETS_S:
        ticks.append(PriceTick(
            market.range_start + timedelta(seconds=offset),
            SOURCE, SYMBOL, BASE_PRICE))
    level = _spot_level(plan.model)
    step = plan.vol_tick_step_s
    if VOL_TICK_SPAN_S % step or (VOL_TICK_SPAN_S // step) % 2:
        raise ValueError(
            f"vol_tick_step_s {VOL_TICK_SPAN_S}'i CIFT sayida esit parcaya "
            f"bolmeli: {step}")
    wiggle = WIGGLE * math.sqrt(step / VOL_TICK_STEP_S)
    vol_start = decision_at(market) - timedelta(seconds=VOL_TICK_SPAN_S)
    for i in range(VOL_TICK_SPAN_S // step + 1):
        ts = vol_start + timedelta(seconds=i * step)
        # Tek indisler yukari sapar, cift indisler taban seviyede durur.
        # SON tick (indis cift) tam `level`'dedir: "coin" durumunda spot
        # ile strike'in BIREBIR esit olmasi buna dayanir.
        price = level * (1.0 + wiggle) if i % 2 else level
        ticks.append(PriceTick(ts, SOURCE, SYMBOL, price))
    if plan.forward_tick_step_s:
        # Karar anindan `range_end`e: ileriye donuk etkin sigma'nin
        # kuadratik varyasyonu buradan cikar.
        step = float(plan.forward_tick_step_s)
        start = decision_at(market)
        span_s = (market.range_end - start).total_seconds()
        count = int(span_s / step)
        # BIR SONRAKI MARKETIN ACILIS TICK'LERI AYNI SEMBOLDE VE AYNI
        # SANIYELERDE. Fixture'in marketleri ardisik, yani bu marketin
        # `range_end`ine 45/30/15/0 saniye kalan anlar bir sonrakinin
        # acilis penceresidir. Ayni damgayi ikinci kez yazmak (a) o
        # marketin TWAP strike'ini degistirir - yani fixture, olcmek
        # istedigi seyi bozar - ve (b) tekrarli zaman damgasi uretir.
        clash = {market.range_end - timedelta(seconds=abs(o))
                 for o in OPEN_TICK_OFFSETS_S}
        # i=0 ATLANIR: vol penceresinin SON tick'i zaten tam karar
        # anindadir.
        for i in range(1, count + 1):
            ts = start + timedelta(seconds=i * step)
            if ts in clash:
                continue
            price = level * (1.0 + plan.forward_wiggle) if i % 2 else level
            ticks.append(PriceTick(ts, SOURCE, SYMBOL, price))
    if plan.settlement_prices:
        window_s = float(market.twap_window_s)
        count = len(plan.settlement_prices)
        for i, price in enumerate(plan.settlement_prices):
            # Pencereye esit araliklarla, sonuncusu tam `range_end`'de.
            ts = market.range_end - timedelta(
                seconds=window_s * (count - 1 - i) / max(1, count - 1))
            ticks.append(PriceTick(ts, SOURCE, SYMBOL, price))
    return ticks


def _book_snapshots(market: Market, plan: MarketPlan) -> list[BookSnapshot]:
    bid = plan.mid - HALF_SPREAD
    ask = plan.mid + HALF_SPREAD
    if not 0.0 < bid < ask < 1.0:
        raise ValueError(f"gecersiz defter ustu: {bid=} {ask=}")
    out: list[BookSnapshot] = []
    start = decision_at(market)
    span = int((market.range_end - start).total_seconds())
    for offset in range(0, span + 1, BOOK_STEP_S):
        ts = start + timedelta(seconds=offset)
        seq = int(ts.timestamp() * 1000)
        # YALNIZCA token_up. Strateji Up token'inda hem alis hem satis
        # kotasyonu verebiliyor (bkz. `proof_gate.quote_for`), yani Down
        # defterini ne kuyruk okumasi ne de isaretleme okur; kararma
        # kontrolu ise tablo genelidir, tek token yeter. Yazilsaydi
        # fixture'in defter satirlari iki katina cikar ve bu testlerin
        # suresi bu olculerde IKI KATINA cikardi - hicbir sey sinamadan.
        out.append(BookSnapshot(
            ts, market.token_up,
            [BookLevel(bid, BOOK_SIZE)], [BookLevel(ask, BOOK_SIZE)], seq))
    return out


def _bulk_rows(archive: Archive, table: str, columns: Sequence[str],
               rows: list[list]) -> None:
    """Kurulum satirlarini Arrow uzerinden TEK INSERT..SELECT ile yazar.

    NEDEN `write_market` / `write_resolution` DEGIL: ikisi de tamponsuz,
    satir basina birer DuckDB `execute`'udur - sebebi `writer.py`de
    yazili ve dogru (market basina tek satir, catisma cozulmesi gerek).
    Bu makinede olculdu, 600 market:

        write_market / write_resolution   6.44 s + 3.68 s   (~11 / ~6 ms satir)
        cok satirli parametreli INSERT    2.88 s            (baglama maliyeti)
        Arrow register + INSERT..SELECT   0.06 s

    600 marketlik bir fixture'in yarisindan fazlasi ilk yolda gecerdi ve
    bu testler kapi yerine yazma yolunun hizini olcerdi. Yazma yolunun
    KENDI davranisi `tests/store/test_writer.py` tarafindan sinaniyor.

    `archive._con` OZEL BIR ALAN ve bilerek kullaniliyor: `Archive`
    markets/resolutions icin toplu bir giris noktasi sunmuyor, ve bu
    dosya bir test kurulum yardimcisi - uretim kodu degil.
    """
    if not rows:
        return
    table_data = pa.table({
        name: pa.array([row[i] for row in rows])
        for i, name in enumerate(columns)
    })
    view = f"_bulk_{table}"
    archive._con.register(view, table_data)
    try:
        archive._con.execute(f"INSERT INTO {table} SELECT * FROM {view}")
    finally:
        archive._con.unregister(view)


def build_archive(tmp_path, plans: list[MarketPlan]) -> Archive:
    """Planlardan `tmp_path` uzerinde bir arsiv kurar.

    CALISAN TOPLAYICININ DOSYASINA DOKUNULMAZ; her test kendi arsivini
    kurar.
    """
    archive = Archive(tmp_path, flush_every=100_000)
    market_rows: list[list] = []
    resolution_rows: list[list] = []
    # MARKETLER ZAMANDA ARDISIK DIZILIR. Tek ufuklu bir listede bu
    # `T0 + index * HORIZON_S` ile BIREBIR ayni sonucu verir; karisik
    # ufuklu bir listede ise cakismayi onleyen tek dogru kuraldir.
    cursor = T0
    for index, plan in enumerate(plans):
        market = market_for(index, plan.horizon_s, cursor)
        cursor = market.range_end
        market_rows.append([
            market.market_id, market.slug, market.asset, market.horizon_s,
            market.range_start, market.range_end, market.twap_window_s,
            market.token_up, market.token_down, market.twap_lookback_s,
            market.resolution_source])
        resolution = Resolution(
            market.market_id, market.slug, plan.outcome,
            market.range_end + timedelta(seconds=5), "gamma")
        resolution_rows.append([
            resolution.market_id, resolution.slug, resolution.outcome,
            resolution.resolved_at, resolution.source])
        for tick in _price_ticks(market, plan):
            archive.write_price(tick)
        for snapshot in _book_snapshots(market, plan):
            archive.write_book(snapshot)
        if plan.fill_shares > 0.0:
            # Taker SATISI bizim alis kotasyonumuzu doldurur. Fiyat TAM
            # kotasyon seviyesinde: seviyenin icinden gecen ama orada
            # basilmayan bir baski `ShadowEngine` tarafindan (bilerek)
            # yok sayilir.
            archive.write_trade(
                decision_at(market) + timedelta(seconds=10),
                market.token_up, plan.fill_price, plan.fill_shares,
                "SELL", None)
    _bulk_rows(archive, "markets", _MARKET_COLUMNS, market_rows)
    _bulk_rows(archive, "resolutions", _RESOLUTION_COLUMNS, resolution_rows)
    archive.flush()
    return archive


def last_range_end(count: int,
                   plans: Sequence[MarketPlan] | None = None) -> datetime:
    """Son marketin bitis ani - `ResearchConfig.now` icin.

    `plans` verilirse ufuklar TEK TEK toplanir; verilmezse `count` adet
    varsayilan ufuk varsayilir. Karisik ufuklu bir arsivde sayiyi
    `count * HORIZON_S` ile hesaplamak `now`i marketlerin ILERISINE
    tasir ve kapanmis marketler "henuz bitmedi" diye DUSERDI.
    """
    if plans is None:
        return T0 + timedelta(seconds=count * HORIZON_S)
    return T0 + timedelta(seconds=sum(p.horizon_s for p in plans))
