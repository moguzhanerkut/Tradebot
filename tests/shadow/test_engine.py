"""Shadow motorunun testleri - "bu emri koysaydim ne olurdu"nun sozlesmesi.

Bu dosyanin uc isi var:

1. KUYRUK POZISYONU GERCEK. Bir maker emri onundeki hacim tukenmeden
   dolmaz. Kuyrugu modellemeyen bir simulator hic gerceklesmeyecek dolumlar
   raporlar ve butun PnL kurgu olur.

2. EKSIK VERIDE DOLUM YOK. Kuyrugu yeniden kuramadigimiz her market ATLANIR
   ve sebebiyle SAYILIR. Iyimser bir dolum uydurulmus bir kardir; bu
   projenin tek isi gercek bir kenar olup olmadigina karar vermek.

3. SIFIR PnL TEK BIR SEY ANLATIR. "Hicbir islem mumkun degildi", "her
   market eksik veriden atlandi" ve "islemler oldu ve sifirda kapandi" UC
   AYRI cevaptir; tek bir 0.0 ucunu birden anlatamaz.

Beklenen degerler testin ICINDE turetilir (settlement 1/0, ucret formulu,
kuyruk aritmetigi), ilk kosumun ciktisindan degil.
"""
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pytest

from polybot.core.types import BookLevel, BookSnapshot, Market, Resolution
from polybot.shadow.engine import (
    DEFAULT_MAX_BOOK_BLACKOUT_S,
    DEFAULT_MAX_BOOK_STALENESS_S,
    MakerOrder,
    ShadowEngine,
    ShadowStatus,
    SkipReason,
)
from polybot.shadow.fees import FEE_RATES, MAKER_REBATE_RATES, taker_fee
from polybot.store.writer import Archive

T0 = datetime(2026, 9, 11, 12, 0, 0, tzinfo=timezone.utc)
RANGE_S = 30
TOKEN_UP = "tok_up"
TOKEN_DN = "tok_dn"
LOGGER = "polybot.shadow.engine"

RATE = FEE_RATES["crypto"]
REBATE = MAKER_REBATE_RATES["crypto"]


# ----------------------------------------------------------------- kurulum

def _market(market_id: str = "m1", slug: str = "btc-updown-15m-1",
            range_s: int = RANGE_S,
            token_up: str = TOKEN_UP, token_dn: str = TOKEN_DN) -> Market:
    return Market(
        market_id=market_id,
        slug=slug,
        asset="btc",
        horizon_s=range_s,
        range_start=T0,
        range_end=T0 + timedelta(seconds=range_s),
        twap_window_s=30,
        token_up=token_up,
        token_down=token_dn,
        twap_lookback_s=30,
        resolution_source="https://data.chain.link/streams/btc-usd-twap-60s-streams",
    )


def _at(offset_s: float) -> datetime:
    return T0 + timedelta(seconds=offset_s)


def _snapshot(archive: Archive, token: str, ts: datetime,
              bids=(), asks=()) -> None:
    archive.write_book(BookSnapshot(
        ts, token,
        [BookLevel(float(p), float(s)) for p, s in sorted(bids)],
        [BookLevel(float(p), float(s)) for p, s in sorted(asks)],
        int(ts.timestamp() * 1000),
    ))


def _stream(archive: Archive, tokens, from_s: float, to_s: float,
            bids=(), asks=(), step_s: float = 1.0) -> None:
    """Token'lara `step_s` araliklarla ayni defteri yazar.

    Toplayici degismeyen defteri yazmaz; burada YAZIYORUZ cunku testin
    amaci kuyruk/dolum mantigi, kapsama boslugu degil. Kapsama boslugunu
    sinayan testler akisi bilerek kesiyor.
    """
    t = from_s
    while t <= to_s + 1e-9:
        for token in tokens:
            _snapshot(archive, token, _at(t), bids, asks)
        t += step_s


def _trade(archive: Archive, token: str, at_s: float, price: float,
           size: float, side: str | None) -> None:
    archive.write_trade(_at(at_s), token, float(price), float(size), side, None)


def _archive(tmp_path, *, market: Market | None = None,
             outcome: str | None = "Up") -> Archive:
    """tmp_path uzerinde kendi arsivimiz - calisan toplayicinin dosyasina
    DOKUNULMAZ."""
    archive = Archive(tmp_path)
    if market is not None:
        archive.write_market(market)
        if outcome is not None:
            archive.write_resolution(Resolution(
                market.market_id, market.slug, outcome,
                market.range_end + timedelta(seconds=5), "gamma",
            ))
    return archive


@dataclass
class FixedStrategy:
    """Sabit emir listesi donduren strateji."""
    orders: tuple[MakerOrder, ...] = ()

    def orders_for(self, market: Market):
        return [o for o in self.orders if o.market_id == market.market_id]


def _order(price: float = 0.40, size: float = 50.0, at_s: float = 2.0,
           side: str = "buy", token: str = TOKEN_UP,
           market_id: str = "m1") -> MakerOrder:
    return MakerOrder(market_id=market_id, token_id=token, side=side,
                      price=price, size=size, placed_at=_at(at_s))


def _standard(tmp_path, *, outcome: str = "Up", queue: float = 100.0):
    """Iki token'da 1 Hz defter + 0.40'ta `queue` kadar onde hacim."""
    market = _market()
    archive = _archive(tmp_path, market=market, outcome=outcome)
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, RANGE_S,
            bids=[(0.40, queue), (0.39, 500.0)], asks=[(0.42, 300.0)])
    return market, archive


# ------------------------------------------------------- KUYRUK POZISYONU

def test_maker_order_does_not_fill_until_the_queue_ahead_is_consumed(tmp_path):
    """0.40'ta onumuzde 100 hisse var; 60 hisselik islem bizi doldurmaz.

    Kuyrugu modellemeyen bir simulator burada 50 hissenin tamamini dolmus
    sayar - hic gerceklesmeyecek bir dolum ve onun uzerine kurulmus bir kar.
    """
    market, archive = _standard(tmp_path, queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.40, 60.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(),)), [market.market_id])

    assert result.shares_filled == 0.0
    assert result.trades == ()
    assert result.markets_simulated == 1
    assert result.orders_placed == 1
    assert result.fill_rate == 0.0          # "kondu ama dolmadi" - 0.0 dogru
    assert result.status is ShadowStatus.NO_FILLS
    assert result.pnl is None               # islem yok -> sayi da yok


def test_fill_starts_exactly_where_the_queue_ends(tmp_path):
    """Onde 100, islem 130 -> tam 30 hisse dolar. Aritmetik testin icinde."""
    queue, traded, our_size = 100.0, 130.0, 50.0
    market, archive = _standard(tmp_path, queue=queue)
    _trade(archive, TOKEN_UP, 5.0, 0.40, traded, "SELL")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(size=our_size),)), [market.market_id])

    expected_fill = min(traded - queue, our_size)      # 30.0
    assert result.shares_filled == pytest.approx(expected_fill)
    assert len(result.trades) == 1
    assert result.trades[0].shares == pytest.approx(expected_fill)
    assert result.trades[0].queue_ahead_at_placement == pytest.approx(queue)
    assert result.fill_rate == pytest.approx(expected_fill / our_size)


def test_queue_is_consumed_across_several_trades(tmp_path):
    """Kuyruk islemler ARASINDA tasinir; her islem bastan saymaz."""
    market, archive = _standard(tmp_path, queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.40, 60.0, "SELL")     # kuyruk 100 -> 40
    _trade(archive, TOKEN_UP, 10.0, 0.40, 70.0, "SELL")    # 40 yer, 30 doldurur
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(size=50.0),)), [market.market_id])

    assert result.shares_filled == pytest.approx(30.0)
    assert len(result.trades) == 1
    assert result.trades[0].ts == _at(10.0)


def test_partial_fills_accumulate_and_stop_at_order_size(tmp_path):
    """Kismi dolum dogru muhasebelesir ve emir boyutunu ASMAZ."""
    market, archive = _standard(tmp_path, queue=0.0)
    # Kuyruk yok: emir 0.40'ta tek basina (0.40 seviyesi 0 hacimle yazilmaz,
    # bu yuzden 0.41'e koyup defteri IYILESTIRIYORUZ - kuyruk tanimi geregi 0.
    _trade(archive, TOKEN_UP, 5.0, 0.41, 12.0, "SELL")
    _trade(archive, TOKEN_UP, 6.0, 0.41, 12.0, "SELL")
    _trade(archive, TOKEN_UP, 7.0, 0.41, 12.0, "SELL")     # toplam 36 > 25
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(price=0.41, size=25.0),)), [market.market_id])

    assert [t.shares for t in result.trades] == pytest.approx([12.0, 12.0, 1.0])
    assert result.shares_filled == pytest.approx(25.0)
    assert result.orders_filled == 1
    assert result.fill_rate == pytest.approx(1.0)


def test_an_order_that_improves_the_book_starts_at_the_front(tmp_path):
    """Defterin ustune gecen emrin onunde hacim YOKTUR - bu cikarim degil."""
    market, archive = _standard(tmp_path, queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.41, 20.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(price=0.41, size=50.0),)), [market.market_id])

    assert result.trades[0].queue_ahead_at_placement == 0.0
    assert result.shares_filled == pytest.approx(20.0)


def test_trades_at_other_levels_do_not_consume_our_queue(tmp_path):
    """0.39'da gerceklesen bir islem 0.40'taki kuyrugumuza dokunmaz."""
    market, archive = _standard(tmp_path, queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.39, 5000.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(size=50.0),)), [market.market_id])

    assert result.shares_filled == 0.0


def test_a_taker_buy_does_not_fill_a_maker_bid(tmp_path):
    """Maker alisi ancak taker SATISI ile dolar; yon karisirsa her emir dolar."""
    market, archive = _standard(tmp_path, queue=0.0)
    _trade(archive, TOKEN_UP, 5.0, 0.41, 500.0, "BUY")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(price=0.41, size=50.0),)), [market.market_id])

    assert result.shares_filled == 0.0


def test_a_maker_ask_is_filled_by_a_taker_buy(tmp_path):
    """Satis tarafi da modelleniyor: 0.41'lik teklif taker ALISIYLA dolar."""
    market, archive = _standard(tmp_path, queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.41, 30.0, "BUY")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(price=0.41, size=50.0, side="sell"),)),
        [market.market_id])

    # 0.41 en iyi satistan (0.42) daha iyi -> kuyruk 0, 30 hisse dolar.
    assert result.trades[0].queue_ahead_at_placement == 0.0
    assert result.shares_filled == pytest.approx(30.0)


def test_trades_before_the_order_was_placed_are_ignored(tmp_path):
    """Emir konmadan once gerceklesen islem kuyrugu tuketmis SAYILMAZ.

    Sayilsaydi simulator gecmisi kullanarak kendi onunu temizlerdi - en saf
    bakis-ilerisi hatasi.
    """
    market, archive = _standard(tmp_path, queue=100.0)
    _trade(archive, TOKEN_UP, 1.0, 0.40, 5000.0, "SELL")   # emirden ONCE
    _trade(archive, TOKEN_UP, 5.0, 0.40, 60.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(at_s=2.0, size=50.0),)), [market.market_id])

    assert result.shares_filled == 0.0


def test_an_earlier_order_does_not_clear_the_queue_of_a_later_one(tmp_path):
    """Emir basina zaman kontrolu: her emir KENDI konma aninda baslar.

    Bir marketteki en erken emir sorgu penceresini aciyor; icerideki
    kontrol kalkarsa o pencerenin basindaki islemler DAHA SONRA konan
    emirlerin de kuyrugunu tuketmis sayilir. Tek emirli her test bunu
    goremez - pencerenin basi zaten emrin kendisidir. Bu, gecmisi
    kullanarak kendi onunu temizlemenin ikinci ve sinsi bicimi.
    """
    market, archive = _standard(tmp_path, queue=100.0)      # 0.39'da 500 var
    _trade(archive, TOKEN_UP, 5.0, 0.39, 5000.0, "SELL")    # gec emirden ONCE
    _trade(archive, TOKEN_UP, 10.0, 0.39, 520.0, "SELL")    # 500 yer, 20 doldurur
    archive.flush()

    early = _order(price=0.40, size=50.0, at_s=2.0)
    late = _order(price=0.39, size=50.0, at_s=8.0)
    result = ShadowEngine(archive).replay(
        FixedStrategy((early, late)), [market.market_id])

    assert result.shares_filled == pytest.approx(20.0)
    assert [t.price for t in result.trades] == [0.39]


def test_a_corrupt_trade_row_skips_the_market(tmp_path):
    """Negatif ya da sonsuz hacimli bir islem kuyruk aritmetigini bozar.

    Sessizce atlansaydi o islem "olmamis" sayilir ve kuyruk oldugundan
    uzun kalirdi - yani bozuk veri dolum SAKLARDI.
    """
    market, archive = _standard(tmp_path, queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.40, -5.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(),)), [market.market_id])

    assert result.skipped[SkipReason.BAD_TRADE] == 1
    assert result.pnl is None


# ------------------------------------------------------------- SETTLEMENT

def test_a_winning_position_pays_one_per_share(tmp_path):
    """Sonuc Up ise token_up hisse basina 1 oder: PnL = adet * (1 - fiyat)."""
    market, archive = _standard(tmp_path, outcome="Up", queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.40, 130.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive, rebate_rate=0.0).replay(
        FixedStrategy((_order(price=0.40, size=50.0),)), [market.market_id])

    assert result.gross_pnl == pytest.approx(30.0 * (1.0 - 0.40))
    assert result.pnl == pytest.approx(18.0)
    assert result.status is ShadowStatus.TRADED


def test_a_losing_position_pays_zero_per_share(tmp_path):
    """Sonuc Down ise token_up sifir oder: PnL = -adet * fiyat."""
    market, archive = _standard(tmp_path, outcome="Down", queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.40, 130.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive, rebate_rate=0.0).replay(
        FixedStrategy((_order(price=0.40, size=50.0),)), [market.market_id])

    assert result.gross_pnl == pytest.approx(-30.0 * 0.40)


def test_the_down_token_pays_one_when_the_market_closes_down(tmp_path):
    """Odemenin token'a gore yonlendigi kontrol edilir, sonuca gore degil."""
    market, archive = _standard(tmp_path, outcome="Down", queue=100.0)
    _trade(archive, TOKEN_DN, 5.0, 0.40, 130.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive, rebate_rate=0.0).replay(
        FixedStrategy((_order(token=TOKEN_DN, price=0.40, size=50.0),)),
        [market.market_id])

    assert result.gross_pnl == pytest.approx(30.0 * (1.0 - 0.40))


def test_a_short_maker_ask_settles_against_the_seller(tmp_path):
    """Satilan hisse kazanirsa borc olur: PnL = adet * (fiyat - odeme)."""
    market, archive = _standard(tmp_path, outcome="Up", queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.41, 30.0, "BUY")
    archive.flush()

    result = ShadowEngine(archive, rebate_rate=0.0).replay(
        FixedStrategy((_order(price=0.41, size=50.0, side="sell"),)),
        [market.market_id])

    assert result.gross_pnl == pytest.approx(30.0 * (0.41 - 1.0))


# --------------------------------------------------------- UCRET ve REBATE

def test_maker_pays_no_fee_and_earns_the_rebate(tmp_path):
    """Maker ucreti tam sifir; rebate toplanan taker ucretinin %20'si."""
    market, archive = _standard(tmp_path, outcome="Up", queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.40, 130.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(price=0.40, size=50.0),)), [market.market_id])

    expected_rebate = REBATE * (30.0 * RATE * 0.40 * 0.60)
    assert expected_rebate == pytest.approx(
        REBATE * taker_fee(30.0, 0.40, RATE))
    assert result.fees_paid == 0.0
    assert result.rebates == pytest.approx(expected_rebate)
    assert result.pnl == pytest.approx(result.gross_pnl + expected_rebate)
    # Rebate PnL'e KARISMAZ: ayri alanda durdugu icin sifirlanabilir.
    assert result.gross_pnl == pytest.approx(18.0)


# ------------------------------------------------- ATLANAN MARKETLER (LOUD)

def test_a_market_without_a_resolution_is_skipped_not_guessed(tmp_path, caplog):
    """Sonucu bilinmeyen market ATLANIR ve SAYILIR - uydurma PnL yok."""
    market = _market()
    archive = _archive(tmp_path, market=market, outcome=None)
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, RANGE_S,
            bids=[(0.40, 100.0)], asks=[(0.42, 300.0)])
    _trade(archive, TOKEN_UP, 5.0, 0.40, 500.0, "SELL")
    archive.flush()

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        result = ShadowEngine(archive).replay(
            FixedStrategy((_order(),)), [market.market_id])

    assert result.skipped[SkipReason.NO_RESOLUTION] == 1
    assert result.skipped_total == 1
    assert result.markets_simulated == 0
    assert result.trades == ()
    assert result.pnl is None
    assert result.status is ShadowStatus.ALL_SKIPPED
    assert f"reason={SkipReason.NO_RESOLUTION.value}" in caplog.text


def test_an_unrecognised_outcome_is_skipped_not_mapped_to_down(tmp_path):
    """"Up" degilse "Down"dur varsayimi, bilinmeyen bir degeri sessizce
    kaybeden bir bahistir."""
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Unknown")
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, RANGE_S,
            bids=[(0.40, 100.0)], asks=[(0.42, 300.0)])
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(),)), [market.market_id])

    assert result.skipped[SkipReason.BAD_OUTCOME] == 1
    assert result.pnl is None


def test_an_unknown_market_is_skipped(tmp_path):
    archive = _archive(tmp_path, market=_market())
    archive.flush()
    result = ShadowEngine(archive).replay(FixedStrategy(()), ["yok"])
    assert result.skipped[SkipReason.UNKNOWN_MARKET] == 1
    assert result.status is ShadowStatus.ALL_SKIPPED


def test_two_market_rows_with_the_same_id_are_skipped_not_picked(tmp_path):
    """markets'in PK'si slug; ayni market_id iki slug altinda durabilir.

    Birini secmek, hangi araligin/token'larin dogru oldugunu TAHMIN etmek
    olurdu ve yanlis secim PnL'i sessizce degistirirdi.
    """
    first = _market(market_id="m1", slug="slug-a")
    second = _market(market_id="m1", slug="slug-b", token_up="baska")
    archive = _archive(tmp_path, market=first, outcome="Up")
    archive.write_market(second)
    archive.flush()

    result = ShadowEngine(archive).replay(FixedStrategy((_order(),)), ["m1"])

    assert result.skipped[SkipReason.AMBIGUOUS_MARKET] == 1
    assert result.pnl is None


def test_no_book_before_the_order_is_skipped_not_treated_as_empty(tmp_path):
    """Emir aninda defteri GORMEDIYSEK kuyruk 0 DEGIL, bilinmiyordur.

    "Goremedim" ile "bosmus" ayni sayilsaydi, en az verinin oldugu market
    en hizli dolan market olurdu.
    """
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Up")
    # Kapsama diger token'dan geliyor (kararma yok), ama TOKEN_UP'in emir
    # anindan once hic satiri yok.
    _stream(archive, [TOKEN_DN], -5, RANGE_S, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    _stream(archive, [TOKEN_UP], 5, RANGE_S, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(at_s=2.0),)), [market.market_id])

    assert result.skipped[SkipReason.NO_BOOK_BEFORE_ORDER] == 1
    assert result.pnl is None


def test_a_price_level_missing_from_the_book_is_skipped(tmp_path):
    """Defteri IYILESTIRMEYEN ama defterde de olmayan seviye bilinmiyordur.

    Kuyrugu 0 saymak burada bedava on sira demek olurdu.
    """
    market, archive = _standard(tmp_path)
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(price=0.35),)), [market.market_id])

    assert result.skipped[SkipReason.LEVEL_NOT_IN_BOOK] == 1
    assert result.pnl is None


def test_a_simultaneous_book_blackout_is_skipped(tmp_path, caplog):
    """TUM token'lar ayni anda susarsa defter BILINMIYORDUR (docs 1.2).

    Abonelik yenilemesi ~10 saniyelik gercek bir kor nokta birakiyor; o
    aralikta defter degismis olabilir ve forward-fill YANLIS defteri yayar.
    """
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Up")
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, 10, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    # 10. saniyeden 30'a kadar HICBIR token satir yazmiyor.
    _trade(archive, TOKEN_UP, 20.0, 0.40, 500.0, "SELL")
    archive.flush()

    with caplog.at_level(logging.WARNING, logger=LOGGER):
        result = ShadowEngine(archive).replay(
            FixedStrategy((_order(),)), [market.market_id])

    assert result.skipped[SkipReason.BOOK_BLACKOUT] == 1
    assert result.trades == ()
    assert result.pnl is None
    assert f"reason={SkipReason.BOOK_BLACKOUT.value}" in caplog.text


def test_a_single_token_going_quiet_is_not_a_blackout(tmp_path):
    """Tek token'in susmasi "defter degismedi" demektir - atlama sebebi DEGIL.

    Bu ayrim docs/LIVE_VERIFICATION.md 1.2'nin tam kendisi: "degismedi"
    boslugu tek token'da olur, yenileme boslugu TUM token'larda ayni anda.
    Ikisini ayni sayan bir motor saglam marketlerin cogunu atardi.
    """
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Up")
    _stream(archive, [TOKEN_UP], -5, 2, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    _stream(archive, [TOKEN_DN], -5, RANGE_S, bids=[(0.55, 100.0)],
            asks=[(0.57, 300.0)])
    _trade(archive, TOKEN_UP, 5.0, 0.40, 130.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(size=50.0),)), [market.market_id])

    assert result.skipped_total == 0
    assert result.markets_simulated == 1
    assert result.shares_filled == pytest.approx(30.0)


def test_an_archive_that_ends_before_the_market_does_is_a_blackout(tmp_path):
    """Arsiv market bitmeden tukeniyorsa kalan sure BILINMIYORDUR."""
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Up")
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, 12, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(),)), [market.market_id])

    assert result.skipped[SkipReason.BOOK_BLACKOUT] == 1


def test_a_stale_book_snapshot_is_skipped_not_forward_filled(tmp_path):
    """Tek token'in AKISI OLDUYSE bayat goruntu canli defter degildir.

    Tablo geneli kararma kontrolu bu durumu temiz gecirir - oteki token
    yaziyor, yani tablo susmus degil. Ama TOKEN_UP'in goruntusu emir
    anindan cok once kalmis: o seviyede 20 hisse gorunuyor olabilir ama
    gercekte 5.000 olabilir ve tape'teki satis bizi "doldurur". Arsivin
    desteklemedigi bir dolum, yani uydurulmus bir kar.

    Tek token sessizliginin IKI sebebi var (defter degismedi / akis oldu)
    ve `books` tablosundan ayirt edilemezler; bu yuzden yas SINIRLANIR.
    """
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Up")
    _stream(archive, [TOKEN_UP], -5, 0, bids=[(0.40, 20.0)], asks=[(0.42, 300.0)])
    _stream(archive, [TOKEN_DN], -5, RANGE_S, bids=[(0.55, 100.0)],
            asks=[(0.57, 300.0)])
    _trade(archive, TOKEN_UP, 12.0, 0.40, 5000.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive, max_book_staleness_s=5.0).replay(
        FixedStrategy((_order(price=0.40, size=50.0, at_s=10.0),)),
        [market.market_id])

    assert result.skipped[SkipReason.STALE_BOOK] == 1
    assert result.skipped_total == 1
    # Kararma kontrolu bunu GORMEZ ve gormemeli: o baska bir soru soruyor.
    assert SkipReason.BOOK_BLACKOUT not in result.skipped
    assert result.trades == ()
    assert result.pnl is None


def test_a_book_within_the_staleness_bound_is_still_used(tmp_path):
    """Sinir "her sessizlik suphelidir" demek DEGIL.

    Toplayici degismeyen defteri yazmiyor; her bosluga atlama deseydik
    sakin ama saglikli her market elenirdi. Ayni kurulum, daha genis
    sinirla, normal dolum vermeli.
    """
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Up")
    _stream(archive, [TOKEN_UP], -5, 0, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    _stream(archive, [TOKEN_DN], -5, RANGE_S, bids=[(0.55, 100.0)],
            asks=[(0.57, 300.0)])
    _trade(archive, TOKEN_UP, 12.0, 0.40, 130.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive, max_book_staleness_s=20.0).replay(
        FixedStrategy((_order(price=0.40, size=50.0, at_s=10.0),)),
        [market.market_id])

    assert result.skipped_total == 0
    assert result.shares_filled == pytest.approx(30.0)


def test_the_staleness_bound_defaults_to_the_collector_silence_threshold(tmp_path):
    """Varsayilan esik toplayicinin per-token sessizlik esigiyle ayni.

    Ayni soruya ("bir token ne kadar susarsa dikkate deger") sistemde iki
    ayri cevap durmasin diye. Sayi ithal EDILMIYOR (shadow katmani
    toplayiciya bagimli olmamali), bu yuzden esitligi test tutuyor.
    """
    from polybot.collector import TOKEN_SILENCE_S

    assert DEFAULT_MAX_BOOK_STALENESS_S == TOKEN_SILENCE_S
    # Ve blackout esiginden FARKLI: ikisi ayri soru, ayri sayi.
    assert DEFAULT_MAX_BOOK_STALENESS_S != DEFAULT_MAX_BOOK_BLACKOUT_S


def test_a_stale_mark_is_missing_not_zero_bps(tmp_path):
    """Bayat goruntude isaretleme YOKTUR - ama market atlanmaz.

    Dolum zaten olmus bitmis; geriye donup onu yok saymak gecmisi
    degistirmek olurdu. Bayat defterden orta fiyat uretmek ise olculmemis
    bir sayiyi olculmus gibi gostermek olurdu. Dogru cevap: metrik None,
    sayac artar.
    """
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Up")
    _stream(archive, [TOKEN_UP], -5, 12, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    _stream(archive, [TOKEN_DN], -5, RANGE_S, bids=[(0.55, 100.0)],
            asks=[(0.57, 300.0)])
    _trade(archive, TOKEN_UP, 5.0, 0.40, 130.0, "SELL")
    archive.flush()

    # Emir ani t=2, goruntu t=2 -> taze. Isaretleme ani t=30, TOKEN_UP'in
    # son goruntusu t=12 -> 18 saniye eski, esik 10.
    result = ShadowEngine(archive, max_book_staleness_s=10.0,
                          adverse_horizon_s=60.0).replay(
        FixedStrategy((_order(size=50.0),)), [market.market_id])

    assert result.skipped_total == 0
    assert result.shares_filled == pytest.approx(30.0)
    assert result.adverse_selection_bps is None
    assert result.adverse_marks_missing == 1


def test_an_unrecognised_book_side_is_an_error_not_an_empty_bid_side(tmp_path):
    """Beklenmedik bir `books.side` degeri asks'e DUSMEZ.

    Dusseydi alis tarafi BOS gorunur, her alis emri "defteri
    iyilestiriyor" sayilir ve her bid bedava on sira alirdi: bir sema
    degisikligi kendini KAR olarak gosterirdi. Bugun bu kolonu yalnizca
    writer.py yaziyor ve dogru yaziyor - kontrol gelecege karsi.
    """
    market, archive = _standard(tmp_path)
    # Gelecekteki bir yazicinin uretebilecegi satiri ELDE yaziyoruz;
    # `write_book` bunu uretemez, tam da bu yuzden.
    archive.flush()
    archive.query_params(
        "INSERT INTO books VALUES (?,?,?,?,?,?)",
        [_at(4.0), TOKEN_UP, "BUY", 0.41, 100.0, 1])
    assert archive.query_params(
        "SELECT count(*) FROM books WHERE side = ?", ["BUY"])[0][0] == 1

    with pytest.raises(ValueError, match="books.side taninmiyor"):
        ShadowEngine(archive).replay(
            FixedStrategy((_order(at_s=4.0),)), [market.market_id])


def test_simulate_rechecks_the_one_order_per_level_invariant(tmp_path):
    """`break`in dayandigi degismez, ONA GUVENEN yerde de tutuluyor.

    Bir islem en fazla tek emri ilgilendirir; bu yalnizca ayni
    (token, side, price) uclusunde iki emir olmadigi icin dogru.
    `_validate_orders` bunu zorunlu kiliyor ama bagimlilik uzaktan ve
    sessiz: kural gevsetilse ikinci emrin kuyrugu azalmayi birakir ve o
    emir ERKEN dolardi - yani dogrulamanin gevsemesi kendini KAR olarak
    gosterirdi. Bu yuzden dogrulamayi ATLAYARAK dogrudan `_simulate`
    cagriliyor.
    """
    market, archive = _standard(tmp_path)
    archive.flush()
    engine = ShadowEngine(archive)
    twins = (_order(size=10.0), _order(size=20.0))

    with pytest.raises(ValueError, match="ayni seviyede"):
        engine._simulate(market, twins)


def test_a_trade_with_an_unknown_side_skips_the_market(tmp_path):
    """Yonu okunamayan tek bir islem butun tape'i yorumlanamaz kilar.

    Yonu bilinmeyen islem ya kuyrugumuzu tuketti ya tuketmedi; ikisi
    arasinda secim yapmak dolum uydurmak ya da dolum saklamaktir.
    """
    market, archive = _standard(tmp_path, queue=100.0)
    _trade(archive, TOKEN_UP, 5.0, 0.40, 130.0, None)
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(),)), [market.market_id])

    assert result.skipped[SkipReason.TRADE_SIDE_UNKNOWN] == 1
    assert result.pnl is None


# ------------------------------------------------- SIFIR PnL'IN AYRISTIGI

def test_the_four_zero_pnl_cases_are_all_distinguishable(tmp_path):
    """Tek bir 0.0 dort ayri soruyu birden cevaplayamaz.

    - hic market istenmedi          -> NO_MARKETS,   pnl None
    - her market atlandi            -> ALL_SKIPPED,  pnl None
    - strateji emir koymadi         -> NO_ORDERS,    pnl None
    - emirler kondu ama dolmadi     -> NO_FILLS,     pnl None, fill_rate 0.0
    - islem oldu ve sifirda kapandi -> TRADED,       pnl 0.0
    """
    # 1. hic market yok
    market, archive = _standard(tmp_path / "a")
    archive.flush()
    empty = ShadowEngine(archive).replay(FixedStrategy(()), [])
    assert (empty.status, empty.pnl, empty.fill_rate) == (
        ShadowStatus.NO_MARKETS, None, None)

    # 2. her market atlandi (sonuc yok)
    m2 = _market()
    a2 = _archive(tmp_path / "b", market=m2, outcome=None)
    _stream(a2, [TOKEN_UP, TOKEN_DN], -5, RANGE_S, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    a2.flush()
    skipped = ShadowEngine(a2).replay(FixedStrategy((_order(),)), ["m1"])
    assert (skipped.status, skipped.pnl, skipped.fill_rate) == (
        ShadowStatus.ALL_SKIPPED, None, None)
    assert skipped.skipped_total == 1

    # 3. strateji emir koymadi
    m3, a3 = _standard(tmp_path / "c")
    a3.flush()
    idle = ShadowEngine(a3).replay(FixedStrategy(()), [m3.market_id])
    assert (idle.status, idle.pnl, idle.fill_rate) == (
        ShadowStatus.NO_ORDERS, None, None)
    assert idle.markets_without_orders == 1
    assert idle.skipped_total == 0

    # 4. emir kondu, hic dolmadi
    m4, a4 = _standard(tmp_path / "d", queue=100.0)
    _trade(a4, TOKEN_UP, 5.0, 0.40, 10.0, "SELL")
    a4.flush()
    unfilled = ShadowEngine(a4).replay(
        FixedStrategy((_order(),)), [m4.market_id])
    assert (unfilled.status, unfilled.pnl, unfilled.fill_rate) == (
        ShadowStatus.NO_FILLS, None, 0.0)

    # 5. gercekten islem oldu ve tam sifirda kapandi
    m5 = _market()
    a5 = _archive(tmp_path / "e", market=m5, outcome="Up")
    _stream(a5, [TOKEN_UP, TOKEN_DN], -5, RANGE_S, bids=[(0.50, 10.0)],
            asks=[(0.60, 300.0)])
    _trade(a5, TOKEN_UP, 5.0, 0.50, 30.0, "SELL")
    _trade(a5, TOKEN_DN, 5.0, 0.50, 30.0, "SELL")
    a5.flush()
    flat = ShadowEngine(a5, rebate_rate=0.0).replay(
        FixedStrategy((_order(token=TOKEN_UP, price=0.50, size=20.0),
                       _order(token=TOKEN_DN, price=0.50, size=20.0))),
        [m5.market_id])
    # Iki bacak 0.50'den alindi, biri 1 biri 0 odedi: -20 + 20*1 = 0.
    assert flat.shares_filled == pytest.approx(40.0)
    assert flat.status is ShadowStatus.TRADED
    assert flat.pnl == pytest.approx(0.0)
    assert flat.pnl is not None            # 0.0 ile None AYNI SEY DEGIL

    signatures = {(r.status, r.pnl is None) for r in
                  (empty, skipped, idle, unfilled, flat)}
    assert len(signatures) == 5


def test_skipped_markets_stay_visible_when_other_markets_traded(tmp_path):
    """Karli bir kosum, atlanan marketleri GIZLEMEZ.

    Atlama sayaci yalnizca "her sey atlandi" durumunda okunsaydi, kismi
    kapsama tam kapsama gibi gorunurdu - kenarin buyuklugu hakkinda en
    yaniltici hata.
    """
    good = _market(market_id="m1", slug="slug-a")
    bad = _market(market_id="m2", slug="slug-b")
    archive = _archive(tmp_path, market=good, outcome="Up")
    archive.write_market(bad)              # sonucu YOK
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, RANGE_S,
            bids=[(0.40, 100.0)], asks=[(0.42, 300.0)])
    _trade(archive, TOKEN_UP, 5.0, 0.40, 130.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive, rebate_rate=0.0).replay(
        FixedStrategy((_order(market_id="m1", size=50.0),
                       _order(market_id="m2", size=50.0))),
        ["m1", "m2"])

    assert result.status is ShadowStatus.TRADED
    assert result.pnl == pytest.approx(18.0)
    assert result.markets_simulated == 1
    assert result.skipped[SkipReason.NO_RESOLUTION] == 1
    assert result.markets_requested == 2


def test_describe_names_the_status_and_the_skips(tmp_path):
    """Insan tek satira bakip "bu sifir hangi sifir" diyebilmeli."""
    market = _market()
    archive = _archive(tmp_path, market=market, outcome=None)
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, RANGE_S, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    archive.flush()

    text = ShadowEngine(archive).replay(
        FixedStrategy((_order(),)), [market.market_id]).describe()

    assert ShadowStatus.ALL_SKIPPED.value in text
    assert SkipReason.NO_RESOLUTION.value in text
    assert "pnl=yok" in text


# ------------------------------------------------------ ADVERSE SELECTION

def test_adverse_selection_measures_the_mark_after_the_fill(tmp_path):
    """Dolumdan sonra piyasa aleyhimize gittiyse pozitif bps.

    0.40'tan alindi, isaretleme aninda orta fiyat 0.32 -> 800 bps aleyhte.
    """
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Up")
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, 20, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    _stream(archive, [TOKEN_UP, TOKEN_DN], 21, RANGE_S, bids=[(0.30, 100.0)],
            asks=[(0.34, 100.0)])
    _trade(archive, TOKEN_UP, 10.0, 0.40, 130.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive, adverse_horizon_s=60.0).replay(
        FixedStrategy((_order(size=50.0),)), [market.market_id])

    mid = (0.30 + 0.34) / 2.0
    assert result.adverse_selection_bps == pytest.approx((0.40 - mid) * 10_000)
    assert result.adverse_marks_missing == 0


def test_adverse_selection_is_none_when_no_mark_can_be_read(tmp_path):
    """Isaretlenemeyen dolum 0 bps DEGILDIR - 0 "aleyhte hareket yok" demek.

    Olculemeyen bir metrik None doner ve olculemeyen dolum SAYILIR.
    """
    market = _market()
    archive = _archive(tmp_path, market=market, outcome="Up")
    # Isaretleme aninda defterin satis tarafi bos -> orta fiyat yok.
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, 20, bids=[(0.40, 100.0)],
            asks=[(0.42, 300.0)])
    _stream(archive, [TOKEN_UP, TOKEN_DN], 21, RANGE_S, bids=[(0.30, 100.0)])
    _trade(archive, TOKEN_UP, 10.0, 0.40, 130.0, "SELL")
    archive.flush()

    result = ShadowEngine(archive, adverse_horizon_s=60.0).replay(
        FixedStrategy((_order(size=50.0),)), [market.market_id])

    assert result.shares_filled == pytest.approx(30.0)
    assert result.adverse_selection_bps is None
    assert result.adverse_marks_missing == 1


def test_adverse_selection_is_none_without_any_fill(tmp_path):
    market, archive = _standard(tmp_path, queue=100.0)
    archive.flush()
    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(),)), [market.market_id])
    assert result.adverse_selection_bps is None


# -------------------------------------------------- CAGIRAN HATASI = LOUD

@pytest.mark.parametrize("order,message", [
    (_order(price=0.0), "fiyat"),
    (_order(price=1.0), "fiyat"),
    (_order(price=math.nan), "fiyat"),
    (_order(size=0.0), "size"),
    (_order(size=-5.0), "size"),
    (_order(side="hold"), "side"),
    (_order(token="baska_token"), "token"),
    (_order(market_id="m9"), "market_id"),
    (_order(at_s=RANGE_S + 1), "range_end"),
])
def test_a_malformed_order_raises_instead_of_being_skipped(tmp_path, order,
                                                           message):
    """Bozuk emir VERI eksigi degil KOD hatasidir; atlanip sayilmaz.

    Atlansaydi bir strateji hatasi "veri yoktu" diye raporlanirdi ve sayac
    yanlis soruyu cevaplardi.
    """
    market, archive = _standard(tmp_path)
    archive.flush()

    # `m9` icin emir ureten strateji: market_id eslesmedigi icin FixedStrategy
    # filtreler; dogrudan listeleyen bir strateji kullaniyoruz.
    @dataclass
    class Raw:
        orders: tuple = field(default_factory=tuple)

        def orders_for(self, market):
            return list(self.orders)

    with pytest.raises(ValueError, match=message):
        ShadowEngine(archive).replay(Raw((order,)), [market.market_id])


def test_a_naive_placed_at_is_rejected(tmp_path):
    market, archive = _standard(tmp_path)
    archive.flush()
    naive = MakerOrder("m1", TOKEN_UP, "buy", 0.40, 50.0,
                       datetime(2026, 9, 11, 12, 0, 2))
    with pytest.raises(ValueError, match="placed_at"):
        ShadowEngine(archive).replay(FixedStrategy((naive,)), ["m1"])


def test_two_orders_at_the_same_level_are_rejected(tmp_path):
    """Ayni seviyedeki iki emrimiz birbirinin kuyrugunda olurdu.

    Bagimsiz simule edilseydi ikisi de ayni hacimle dolar - kuyruk modelinin
    tam olarak engellemek icin var oldugu cift sayim.
    """
    market, archive = _standard(tmp_path)
    archive.flush()
    with pytest.raises(ValueError, match="ayni seviye"):
        ShadowEngine(archive).replay(
            FixedStrategy((_order(size=10.0), _order(size=20.0))), ["m1"])


def test_duplicate_market_ids_are_rejected(tmp_path):
    """Ayni market iki kez sayilsaydi PnL de iki kez sayilirdi."""
    market, archive = _standard(tmp_path)
    archive.flush()
    with pytest.raises(ValueError, match="tekrar"):
        ShadowEngine(archive).replay(FixedStrategy(()), ["m1", "m1"])


def test_unknown_category_is_rejected_at_construction(tmp_path):
    """Bilinmeyen kategoriye sifir ucret vermek her stratejiyi karli gosterir."""
    market, archive = _standard(tmp_path)
    archive.flush()
    with pytest.raises(KeyError):
        ShadowEngine(archive, category="sports")


# ---------------- "dolum orani=0.000" HANGI SIFIR? - emir basina siniflama

def _multi(tmp_path, count: int, *, queue: float = 100.0):
    """`count` ayri market, her biri kendi token'lariyla, 1 Hz defter.

    Ayri token'lar ZORUNLU: ayni token'i paylasan marketlerde bir
    marketin islemi otekinin emrini de ilgilendirirdi ve siniflama,
    testin kurdugu gercekligi degil o karismayi olcerdi.
    """
    markets = [_market(market_id=f"m{i}", slug=f"btc-updown-15m-{i}",
                       token_up=f"up{i}", token_dn=f"dn{i}")
               for i in range(1, count + 1)]
    archive = _archive(tmp_path)
    for market in markets:
        archive.write_market(market)
        archive.write_resolution(Resolution(
            market.market_id, market.slug, "Up",
            market.range_end + timedelta(seconds=5), "gamma"))
    tokens = [t for m in markets for t in (m.token_up, m.token_down)]
    _stream(archive, tokens, -5, RANGE_S,
            bids=[(0.40, queue), (0.39, 500.0)], asks=[(0.42, 300.0)])
    return markets, archive


def test_a_sweep_THROUGH_our_level_is_counted_even_though_it_never_fills(
        tmp_path):
    """OLCULEN KUSUR: 455 emrin 229'unda (%50,3) piyasa bizim
    seviyemizin ICINDEN gecti - yani gercekte DOLARDIK - ve motor
    `dolum orani=0.000` yazdi. O sifir, "kimse gelmedi" ile "herkes
    ustumuzden gecti"yi ayni gosteriyordu.

    DOLUM MODELI DEGISMIYOR: motor hala yalnizca TAM seviyede basilan
    islemle doldurur (bilincli ve kotumser). Degisen tek sey, sifirin
    HANGI sifir oldugunun GORUNMESI.
    """
    from polybot.shadow.engine import FillChance

    markets, archive = _multi(tmp_path, 1)
    _trade(archive, "up1", 5.0, 0.39, 250.0, "SELL")   # bizim 0.40'in ICINDEN
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(token="up1"),)), [m.market_id for m in markets])

    assert result.shares_filled == 0.0        # DOLUM MODELI AYNI
    assert result.fill_rate == 0.0
    chance = result.fill_chances[0]
    assert chance.chance == FillChance.LEVEL_CROSSED
    assert chance.crossed_shares == pytest.approx(250.0)


def test_the_three_zeros_behind_a_zero_fill_rate_are_counted_separately(
        tmp_path):
    """"Seviyemiz asildi", "gercekten rekabetci degildik" ve "hic akis
    yoktu" UC AYRI GERCEKLIK. Tek bir `dolum orani=0.000` ucunu birden
    anlatamaz."""
    from polybot.shadow.engine import FillChance, fill_chance_counts

    markets, archive = _multi(tmp_path, 4)
    _trade(archive, "up1", 5.0, 0.39, 250.0, "SELL")   # D: seviyemiz asildi
    _trade(archive, "up2", 5.0, 0.45, 10.0, "SELL")    # C: rekabetci degil
    _trade(archive, "up3", 5.0, 0.42, 10.0, "BUY")     # B: yonu yanlis akis
    # m4: hic islem yok                                # A: akis yok
    archive.flush()

    orders = tuple(_order(token=f"up{i}", market_id=f"m{i}")
                   for i in range(1, 5))
    result = ShadowEngine(archive).replay(
        FixedStrategy(orders), [m.market_id for m in markets])

    counts = fill_chance_counts(result.fill_chances)
    assert counts[FillChance.LEVEL_CROSSED] == 1
    assert counts[FillChance.NOT_COMPETITIVE] == 1
    assert counts[FillChance.WRONG_SIDE_FLOW] == 1
    assert counts[FillChance.NO_FLOW] == 1
    assert counts[FillChance.AT_LEVEL] == 0     # BOS KOVA DA SAYILIR


def test_pressure_exactly_at_our_level_is_its_own_bucket(tmp_path):
    """Motorun dolum icin aradigi TEK durum. Olculen arsivde bu 455
    emrin SIFIRINDA olusmustu - yani motorun kurali fiilen baglayiciydi
    ve bunun gorunmesi icin kendi kovasi gerekiyor."""
    from polybot.shadow.engine import FillChance

    markets, archive = _multi(tmp_path, 1, queue=100.0)
    _trade(archive, "up1", 5.0, 0.40, 10.0, "SELL")   # tam seviyede, kuyruk yer
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(token="up1"),)), [m.market_id for m in markets])

    assert result.shares_filled == 0.0     # kuyruk tukenmedi
    assert result.fill_chances[0].chance == FillChance.AT_LEVEL


def test_an_uncompetitive_order_records_HOW_FAR_the_flow_was(tmp_path):
    """"Rekabetci degildik" tek basina bir buyukluk tasimiyor: bir tick
    mi, altmis tick mi? Olculen arsivde en yakin karsi baski MEDYAN 61
    tick (0,061 $) uzaktaydi - yani mesafe hukmun kendisi."""
    from polybot.shadow.engine import FillChance

    markets, archive = _multi(tmp_path, 1)
    _trade(archive, "up1", 5.0, 0.50, 10.0, "SELL")
    _trade(archive, "up1", 6.0, 0.45, 10.0, "SELL")    # daha YAKIN olan
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(token="up1"),)), [m.market_id for m in markets])

    chance = result.fill_chances[0]
    assert chance.chance == FillChance.NOT_COMPETITIVE
    assert chance.nearest_gap == pytest.approx(0.05)


def test_a_sell_order_is_crossed_from_the_other_direction(tmp_path):
    """Siniflama IKI TARAFTA DA calismali: bir satis emri ancak taker
    ALISIYLA dolar ve ancak DAHA YUKSEK fiyatta basilan bir alisla
    ASILIR. Tek yonlu bir sayac ters yondeki gercegi gizlerdi."""
    from polybot.shadow.engine import FillChance

    markets, archive = _multi(tmp_path, 1)
    _trade(archive, "up1", 5.0, 0.43, 80.0, "BUY")    # 0.41 satisimizin USTUNDE
    archive.flush()

    order = _order(token="up1", side="sell", price=0.41)   # defteri iyilestirir
    result = ShadowEngine(archive).replay(
        FixedStrategy((order,)), [m.market_id for m in markets])

    chance = result.fill_chances[0]
    assert chance.chance == FillChance.LEVEL_CROSSED
    assert chance.crossed_shares == pytest.approx(80.0)


def test_every_placed_order_lands_in_exactly_one_bucket(tmp_path):
    """Kovalar emirleri BOLER, secmez: `n`lerin toplami `orders_placed`
    olmak zorunda. Aksi halde bir emir iki kovaya girer ya da hicbirine
    girmez ve sayim sessizce yalan soyler."""
    from polybot.shadow.engine import fill_chance_counts

    markets, archive = _multi(tmp_path, 4)
    _trade(archive, "up1", 5.0, 0.39, 250.0, "SELL")
    _trade(archive, "up2", 5.0, 0.45, 10.0, "SELL")
    _trade(archive, "up3", 5.0, 0.42, 10.0, "BUY")
    archive.flush()

    orders = tuple(_order(token=f"up{i}", market_id=f"m{i}")
                   for i in range(1, 5))
    result = ShadowEngine(archive).replay(
        FixedStrategy(orders), [m.market_id for m in markets])

    counts = fill_chance_counts(result.fill_chances)
    assert sum(counts.values()) == result.orders_placed == 4
    assert len(result.fill_chances) == 4


def test_the_classification_does_not_move_a_single_fill(tmp_path):
    """GORUNURLUK EKLENDI, DOLUM MODELI DEGISMEDI. Ayni kurgu ayni
    dolumu, ayni hisseyi ve ayni PnL'i vermeli."""
    from polybot.shadow.engine import FillChance

    queue, traded, our_size = 100.0, 130.0, 50.0
    market, archive = _standard(tmp_path, queue=queue)
    _trade(archive, TOKEN_UP, 5.0, 0.40, traded, "SELL")
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(size=our_size),)), [market.market_id])

    assert result.shares_filled == pytest.approx(min(traded - queue, our_size))
    assert result.fill_chances[0].chance == FillChance.AT_LEVEL


def test_a_skipped_market_contributes_no_classification(tmp_path):
    """Simule EDILMEYEN bir marketin emri siniflanmaz: siniflansaydi
    "rekabetci degildik" sayaci, aslinda hic bakilmamis bir markete de
    hukum verirdi."""
    from polybot.shadow.engine import fill_chance_counts

    market = _market()
    archive = _archive(tmp_path, market=market, outcome=None)   # sonuc YOK
    _stream(archive, [TOKEN_UP, TOKEN_DN], -5, RANGE_S,
            bids=[(0.40, 100.0)], asks=[(0.42, 300.0)])
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(),)), [market.market_id])

    assert result.skipped_total == 1
    assert result.fill_chances == ()
    assert sum(fill_chance_counts(result.fill_chances).values()) == 0


def test_every_fill_chance_name_is_in_the_canonical_tuple():
    """Prosaya bir SAYI degil bu demet yazilir: yeni bir kova eklenip
    demete girmezse rapor onu hic saymaz."""
    from polybot.shadow.engine import FILL_CHANCES, FillChance

    assert set(FILL_CHANCES) == set(FillChance)
    assert len(FILL_CHANCES) == len(set(FILL_CHANCES))


def test_the_bucket_divides_orders_but_never_clips_a_measurement(tmp_path):
    """KENDI DIFFIMDE BULUNAN SESSIZLIK: olculer once "kendi kovalarinin
    disinda" sifirlaniyordu. `AT_LEVEL` oncelikli oldugu icin, hem tam
    seviyede baski goren HEM DE seviyesi asilan bir emrin asilan hacmi
    sessizce dusuyor ve alan `0.0` yaziyordu - olculmus bir buyukluk,
    olculmus bir SIFIR gibi gorunuyordu."""
    from polybot.shadow.engine import FillChance

    markets, archive = _multi(tmp_path, 1)
    _trade(archive, "up1", 5.0, 0.40, 10.0, "SELL")    # TAM seviyede
    _trade(archive, "up1", 6.0, 0.39, 300.0, "SELL")   # seviyemizin ICINDEN
    _trade(archive, "up1", 7.0, 0.47, 5.0, "SELL")     # YANLIS tarafta
    archive.flush()

    result = ShadowEngine(archive).replay(
        FixedStrategy((_order(token="up1"),)), [m.market_id for m in markets])

    chance = result.fill_chances[0]
    assert chance.chance == FillChance.AT_LEVEL        # kova onceligi
    assert chance.crossed_shares == pytest.approx(300.0)   # KIRPILMADI
    assert chance.nearest_gap == pytest.approx(0.07)       # KIRPILMADI


def test_the_classifier_and_the_fill_rule_agree_on_direction(tmp_path):
    """`_note_flow` yon kuralini `_consumes`tan AYRI yaziyor ve ikisi
    ayrisirsa siniflama, olcmek icin var oldugu dolum modelinden sessizce
    kopar. Bag testle zorlaniyor: TAM seviyede basilan bir islem icin
    "motor doldurur mu" ile "siniflayici AT_LEVEL der mi" ayni cevabi
    vermek zorunda."""
    from polybot.shadow.engine import ShadowEngine as Engine, _Flow

    for side in ("buy", "sell"):
        for taker in ("buy", "sell"):
            order = _order(side=side, price=0.40)
            flow = _Flow()
            Engine._note_flow(order, taker, 0.40, 10.0, flow)
            assert flow.at_level is Engine._consumes(order, taker, 0.40), (
                f"{side=} {taker=}")
