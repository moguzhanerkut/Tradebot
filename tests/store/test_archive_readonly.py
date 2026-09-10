"""Arsivin salt-okunur acilisi ve parametreli sorgu yolu.

Arayuz sunucusu arsivi yalnizca okur; yazma koluna hic girmemeli ve
kullanicidan gelen degeri asla SQL metnine gommemeli.
"""
import threading
from datetime import datetime, timedelta, timezone

import duckdb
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
    # Tur DARALTILDI: cikplak Exception, arsivin hic acilamamasi gibi bir
    # regresyonu da "gecti" diye okurdu. Beklenen sey DuckDB'nin yazmayi
    # reddetmesi.
    with pytest.raises(duckdb.InvalidInputException):
        ro.write_market(_market())
    ro.close()


def test_read_only_archive_refuses_to_invent_a_missing_file(tmp_path):
    """ONCEDEN: olmayan arsiv icin bos ama semali bir dosya YARATILIYORDU.

    Sonucu sessiz ve kotuydu: baska bir calisma dizininden baslatilan bir API
    kendine ikinci bir bos arsiv acar, `ok: true` ve her sayacta sifir
    dondururdu - "toplayici hicbir sey toplamiyor" ile "yanlis dosyaya
    bakiyorum" ayirt edilemez hale gelirdi. Salt-okunur kol dosya yaratmaz."""
    missing = tmp_path / "hic-yok"
    with pytest.raises(FileNotFoundError) as err:
        Archive(missing, read_only=True)

    assert str(missing.resolve()) in str(err.value), "hangi dosya oldugu yazmali"
    assert not missing.exists(), "dizin bile yaratilmamali"


def test_reads_are_isolated_from_a_writer_on_another_thread(tmp_path):
    """Toplayici sureci icinde API'yi barindirinca olay dongusu YAZARKEN havuz
    is parcaciklari ayni Archive'i OKUR. Tek baglantiyi paylasmak sonuc
    kumelerini karistirir (olculen ariza: /api/trades defter satirlarini trade
    sutunlariyla dondurdu). Okuma basina ayri bir cursor bunu yalitir."""
    a = Archive(tmp_path, flush_every=1)
    a.write_market(_market())
    for i in range(300):
        a.write_price(PriceTick(S + timedelta(seconds=i), "polymarket_rtds",
                                "btcusdt", 60000.0 + i))
    a.flush()

    problems: list = []
    stop = threading.Event()

    def writer():
        i = 1000
        while not stop.is_set():
            a.write_price(PriceTick(S + timedelta(seconds=i), "polymarket_rtds",
                                    "ethusdt", float(i)))
            a.write_market(_market())          # dogrudan _con.execute eder
            i += 1

    def reader(sql, width):
        for _ in range(120):
            for row in a.query(sql):
                if len(row) != width:
                    problems.append((sql, row))

    w = threading.Thread(target=writer)
    w.start()
    try:
        readers = [
            threading.Thread(target=reader,
                             args=("SELECT ts, price FROM prices", 2)),
            threading.Thread(target=reader,
                             args=("SELECT slug, asset, horizon_s FROM markets", 3)),
            threading.Thread(target=reader,
                             args=("SELECT ts, price FROM prices", 2)),
        ]
        for t in readers:
            t.start()
        for t in readers:
            t.join()
    finally:
        stop.set()
        w.join()

    assert not problems, problems[:3]
    a.close()


def test_reads_use_utc_even_on_a_fresh_cursor(tmp_path):
    """Cursor `SET TimeZone='UTC'` ayarini MIRAS ALMAZ - yeni bir oturumdur ve
    makinenin yerel saatine duser. Okuma basina cursor acan yol bunu her
    seferinde yeniden kurmali, yoksa arayuze yerel saatli damga gider."""
    a = Archive(tmp_path)
    a.write_market(_market())
    a.flush()
    start = a.query("SELECT range_start FROM markets")[0][0]
    assert start == S
    assert start.utcoffset() == timedelta(0)
    assert a.query_params(
        "SELECT range_start FROM markets WHERE slug = ?",
        [_market().slug])[0][0].utcoffset() == timedelta(0)
    a.close()


def test_read_only_archive_keeps_timestamps_in_utc(tmp_path):
    a = Archive(tmp_path)
    a.write_market(_market())
    a.close()

    ro = Archive(tmp_path, read_only=True)
    assert ro.query("SELECT range_start FROM markets")[0][0] == S
    ro.close()
