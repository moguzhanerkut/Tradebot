# tests/store/test_writer.py
from datetime import datetime, timedelta, timezone
from polybot.core.types import Market, PriceTick, BookSnapshot, BookLevel
from polybot.store.writer import Archive


def _market():
    s = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    return Market("m1", "btc-updown-15m-1789152300", "btc", 900,
                  s, s + timedelta(seconds=900), 60, "tok_up", "tok_down")


def test_market_roundtrip(tmp_path):
    a = Archive(tmp_path)
    a.write_market(_market())
    a.flush()
    rows = a.query("SELECT slug, asset, twap_window_s FROM markets")
    assert rows == [("btc-updown-15m-1789152300", "btc", 60)]
    a.close()


def test_market_write_is_idempotent(tmp_path):
    """Kesif dongusu ayni marketi tekrar tekrar gorur; cift kayit olmamali."""
    a = Archive(tmp_path)
    a.write_market(_market())
    a.write_market(_market())
    a.flush()
    assert a.query("SELECT count(*) FROM markets")[0][0] == 1
    a.close()


def test_price_ticks_accumulate(tmp_path):
    a = Archive(tmp_path)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    for i in range(3):
        a.write_price(PriceTick(t0 + timedelta(seconds=i), "chainlink", "BTC/USD", 60000.0 + i))
    a.flush()
    rows = a.query("SELECT price FROM prices ORDER BY ts")
    assert [r[0] for r in rows] == [60000.0, 60001.0, 60002.0]
    a.close()


def test_book_snapshot_stores_both_sides(tmp_path):
    a = Archive(tmp_path)
    snap = BookSnapshot(
        datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc), "tok_up",
        bids=[BookLevel(0.48, 840.0)], asks=[BookLevel(0.52, 100.0)], seq=7,
    )
    a.write_book(snap)
    a.flush()
    rows = a.query("SELECT side, price, size, seq FROM books ORDER BY side")
    assert rows == [("ask", 0.52, 100.0, 7), ("bid", 0.48, 840.0, 7)]
    a.close()


def test_survives_reopen(tmp_path):
    a = Archive(tmp_path); a.write_market(_market()); a.flush(); a.close()
    b = Archive(tmp_path)
    assert b.query("SELECT count(*) FROM markets")[0][0] == 1
    b.close()


def test_buffer_auto_flushes_at_threshold(tmp_path):
    """Sicak yolda tampon dolunca elle flush beklemeden diske inmeli."""
    a = Archive(tmp_path, flush_every=2)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    a.write_price(PriceTick(t0, "chainlink", "BTC/USD", 60000.0))
    assert a.query("SELECT count(*) FROM prices")[0][0] == 0     # esik dolmadi
    a.write_price(PriceTick(t0 + timedelta(seconds=1), "chainlink", "BTC/USD", 60001.0))
    assert a.query("SELECT count(*) FROM prices")[0][0] == 2     # esikte yazildi
    a.close()


def test_timestamps_read_back_as_utc_aware(tmp_path):
    """TIMESTAMPTZ okumasi duckdb'de pytz ister; okunamayan zaman damgasi ise yaramaz."""
    a = Archive(tmp_path)
    a.write_market(_market())
    a.flush()
    start, end = a.query("SELECT range_start, range_end FROM markets")[0]
    assert start == datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    assert (end - start).total_seconds() == 900
    # Yerel saat dilimi donerse an dogru olsa bile serilestirme makineye gore degisir
    assert start.utcoffset() == timedelta(0)
    assert start.strftime("%Y-%m-%dT%H:%M:%S%z") == "2026-09-10T12:00:00+0000"
    a.close()


def test_trade_roundtrip(tmp_path):
    """last_trade_price mesajlari gerceklesen islemleri veriyor; Faz 3
    kalibrasyonu icin arsivlenir."""
    a = Archive(tmp_path)
    ts = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    a.write_trade(ts, "tok_up", 0.999, 10.0, "SELL", 0.0)
    a.flush()
    assert a.query("SELECT ts, token_id, price, size, side, fee_rate_bps FROM trades") == [
        (ts, "tok_up", 0.999, 10.0, "SELL", 0.0)
    ]
    a.close()


def test_trade_buffer_counts_toward_the_flush_threshold(tmp_path):
    """Trade'ler tamponda birikip esige sayilmazsa kapanisa kadar diske inmez."""
    a = Archive(tmp_path, flush_every=2)
    ts = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    a.write_trade(ts, "tok_up", 0.5, 1.0, "BUY", 0.0)
    assert a.query("SELECT count(*) FROM trades")[0][0] == 0
    a.write_trade(ts, "tok_up", 0.6, 1.0, "BUY", 0.0)
    assert a.query("SELECT count(*) FROM trades")[0][0] == 2
    a.close()
