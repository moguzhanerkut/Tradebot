"""Arsivin salt-okunur acilisi ve parametreli sorgu yolu.

Arayuz sunucusu arsivi yalnizca okur; yazma koluna hic girmemeli ve
kullanicidan gelen degeri asla SQL metnine gommemeli.
"""
from datetime import datetime, timedelta, timezone

import pytest

from polybot.core.types import Market, PriceTick
from polybot.store.writer import Archive

S = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)


def _market():
    return Market("m1", "btc-updown-15m-1789152300", "btc", 900,
                  S, S + timedelta(seconds=900), 60, "tok_up", "tok_down")


def test_query_params_binds_values_instead_of_interpolating(tmp_path):
    a = Archive(tmp_path)
    a.write_price(PriceTick(S, "polymarket_rtds", "btcusdt", 60000.0))
    a.flush()
    assert a.query_params(
        "SELECT price FROM prices WHERE symbol = ?", ["btcusdt"]) == [(60000.0,)]
    # Tirnak iceren deger sorguyu bozmaz, sadece eslesmez.
    assert a.query_params(
        "SELECT price FROM prices WHERE symbol = ?", ["btcusdt' OR '1'='1"]) == []
    a.close()


def test_read_only_archive_reads_existing_rows(tmp_path):
    a = Archive(tmp_path)
    a.write_market(_market())
    a.close()

    ro = Archive(tmp_path, read_only=True)
    assert ro.query("SELECT slug FROM markets") == [("btc-updown-15m-1789152300",)]
    ro.close()


def test_read_only_archive_refuses_writes(tmp_path):
    a = Archive(tmp_path)
    a.write_market(_market())
    a.close()

    ro = Archive(tmp_path, read_only=True)
    with pytest.raises(Exception):
        ro.write_market(_market())
    ro.close()


def test_read_only_archive_opens_a_data_dir_that_does_not_exist_yet(tmp_path):
    """Arayuz toplayicidan once acilabilir; sema yoksa sorgular patlamamali."""
    ro = Archive(tmp_path / "hic-yok", read_only=True)
    assert ro.query("SELECT count(*) FROM markets") == [(0,)]
    ro.close()


def test_read_only_archive_keeps_timestamps_in_utc(tmp_path):
    a = Archive(tmp_path)
    a.write_market(_market())
    a.close()

    ro = Archive(tmp_path, read_only=True)
    assert ro.query("SELECT range_start FROM markets")[0][0] == S
    ro.close()
