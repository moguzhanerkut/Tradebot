# tests/test_resolve.py
"""Sonuc toplayici. Arsivdeki tek "gercekten ne oldu" kaynagi burasi.

Testler AGA CIKMAZ: kaydedilmis `gamma_resolved.json` fixture'i canli
API'den bir kez alinmistir.
"""
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pytest

import duckdb

from polybot.core.config import BROWSER_UA, Config
from polybot.core.types import Resolution
from polybot.feed.gamma import market_from_event, parse_resolution
from polybot.resolve import backfill, collect_resolutions, main
from polybot.store.writer import Archive

FIX = Path(__file__).parent / "fixtures" / "gamma_resolved.json"


def _events() -> list[dict]:
    return json.loads(FIX.read_text(encoding="utf-8"))


def _event() -> dict:
    return _events()[0]


# --- parse_resolution ---------------------------------------------------

def test_parses_outcome_from_outcome_prices():
    r = parse_resolution(_event())
    assert r is not None
    assert r.outcome in ("Up", "Down")


def test_outcome_matches_the_price_that_is_one():
    ev = _event()
    m = ev["markets"][0]
    outcomes = json.loads(m["outcomes"])
    prices = json.loads(m["outcomePrices"])
    expected = outcomes[prices.index("1")]
    assert parse_resolution(ev).outcome == expected


def test_unresolved_market_returns_none():
    ev = _event()
    ev["markets"][0]["umaResolutionStatus"] = "proposed"
    assert parse_resolution(ev) is None


def test_ambiguous_outcome_prices_return_none():
    """Iki taraf da 1 ya da hicbiri 1 degilse sonuc guvenilmez."""
    ev = _event()
    ev["markets"][0]["outcomePrices"] = '["1", "1"]'
    assert parse_resolution(ev) is None
    ev["markets"][0]["outcomePrices"] = '["0.5", "0.5"]'
    assert parse_resolution(ev) is None


def test_ambiguous_outcome_is_logged(caplog):
    """Sessizce atlanirsa "hic cozulmedi" ile "belirsiz cozuldu" ayirt edilemez."""
    ev = _event()
    ev["markets"][0]["outcomePrices"] = '["0.5", "0.5"]'
    with caplog.at_level(logging.WARNING, logger="polybot.feed.gamma"):
        assert parse_resolution(ev) is None
    assert ev["slug"] in caplog.text


def test_resolution_carries_source_and_time():
    r = parse_resolution(_event())
    assert "chain.link" in r.source
    assert r.resolved_at.tzinfo is timezone.utc


def test_every_fixture_event_resolves_consistently():
    """Alti gercek event: sonuc her zaman o event'in kendi outcomes'undan gelir."""
    for ev in _events():
        r = parse_resolution(ev)
        assert isinstance(r, Resolution), ev["slug"]
        assert r.slug == ev["slug"]
        assert r.market_id == str(ev["markets"][0]["id"])
        assert r.outcome in json.loads(ev["markets"][0]["outcomes"])
        assert r.resolved_at.tzinfo is timezone.utc


def test_both_live_timestamp_formats_give_the_same_instant():
    """Canli veride ayni yukte iki bicim birden goruldu:
    closedTime "2026-09-11 02:30:57+00", umaEndDate "2026-09-11T02:30:57Z".
    """
    spaced, zulu = _event(), _event()
    spaced["markets"][0]["closedTime"] = "2026-09-11 02:30:57+00"
    zulu["markets"][0]["closedTime"] = "2026-09-11T02:30:57Z"
    want = datetime(2026, 9, 11, 2, 30, 57, tzinfo=timezone.utc)
    assert parse_resolution(spaced).resolved_at == want
    assert parse_resolution(zulu).resolved_at == want


def test_falls_back_to_uma_end_date_when_closed_time_missing():
    ev = _event()
    ev["markets"][0].pop("closedTime", None)
    ev["markets"][0]["umaEndDate"] = "2026-09-11T02:30:57Z"
    r = parse_resolution(ev)
    assert r.resolved_at == datetime(2026, 9, 11, 2, 30, 57, tzinfo=timezone.utc)


def test_naive_timestamp_is_rejected():
    """Ofseti olmayan damga hangi saat diliminde oldugu bilinmeden yazilamaz."""
    ev = _event()
    ev["markets"][0]["closedTime"] = "2026-09-11 02:30:57"
    ev["markets"][0]["umaEndDate"] = "2026-09-11 02:30:57"
    ev["markets"][0]["endDate"] = "2026-09-11 02:30:57"
    assert parse_resolution(ev) is None


def test_unparseable_timestamp_is_rejected():
    ev = _event()
    for key in ("closedTime", "umaEndDate", "endDate"):
        ev["markets"][0][key] = "hemen az once"
    assert parse_resolution(ev) is None


def test_event_without_markets_returns_none():
    assert parse_resolution({"slug": "x", "markets": []}) is None


# --- market_from_event: twap penceresi kaynagi --------------------------

def test_market_captures_twap_lookback_from_config():
    """cryptoMarketConfig otoriter; sabit tabloya guvenilmez."""
    ev = _event()
    ev["markets"][0]["cryptoMarketConfig"] = {
        "id": "btc-15m-twap-60", "asset": "btc", "duration": "15m",
        "twapEnabled": True, "twapLookbackSeconds": 45,
    }
    m = market_from_event(ev)
    assert m.twap_window_s == 45      # 900 -> 60 varsayilanini EZER


def test_market_falls_back_to_horizon_table_without_config():
    ev = _event()
    ev["markets"][0].pop("cryptoMarketConfig", None)
    m = market_from_event(ev)
    assert m.twap_window_s == 60      # 15dk varsayilani


def test_market_records_where_the_window_came_from():
    """twap_lookback_s ham konfigurasyon degeridir; konfig yoksa None.

    twap_window_s her zaman DOLU (gerekirse tablodan). Ikisi ayri tutulur ki
    kalibrasyon bir marketin penceresinin otoriter mi yoksa tahmin mi
    oldugunu sonradan ayirt edebilsin.
    """
    with_cfg = market_from_event(_event())
    assert with_cfg.twap_lookback_s == 60
    assert with_cfg.resolution_source.startswith("https://data.chain.link/")

    ev = _event()
    ev["markets"][0].pop("cryptoMarketConfig", None)
    without = market_from_event(ev)
    assert without.twap_lookback_s is None
    assert without.twap_window_s == 60


def test_market_ignores_unusable_lookback_value():
    """Bozuk konfig sabit tabloyu bastirmamali; 0'lik pencere sifira bolerdi."""
    for bad in (0, -5, "altmis", None):
        ev = _event()
        ev["markets"][0]["cryptoMarketConfig"] = {"twapLookbackSeconds": bad}
        m = market_from_event(ev)
        assert m.twap_window_s == 60
        assert m.twap_lookback_s is None


# --- Archive ------------------------------------------------------------

def _resolution(market_id="m1", outcome="Up") -> Resolution:
    return Resolution(
        market_id=market_id,
        slug="btc-updown-15m-1789097400",
        outcome=outcome,
        resolved_at=datetime(2026, 9, 11, 3, 46, 27, tzinfo=timezone.utc),
        source="https://data.chain.link/streams/btc-usd-twap-60s-streams",
    )


def test_resolution_roundtrip(tmp_path):
    a = Archive(tmp_path)
    a.write_resolution(_resolution())
    a.flush()
    rows = a.query("SELECT market_id, slug, outcome, resolved_at, source "
                   "FROM resolutions")
    assert rows == [(
        "m1", "btc-updown-15m-1789097400", "Up",
        datetime(2026, 9, 11, 3, 46, 27, tzinfo=timezone.utc),
        "https://data.chain.link/streams/btc-usd-twap-60s-streams",
    )]
    a.close()


def test_resolution_write_is_idempotent(tmp_path):
    """Backfill ayni marketi tekrar gorebilir; ilk yazilan sonuc korunur."""
    a = Archive(tmp_path)
    a.write_resolution(_resolution(outcome="Up"))
    a.write_resolution(_resolution(outcome="Down"))
    a.flush()
    assert a.query("SELECT outcome FROM resolutions") == [("Up",)]
    a.close()


def test_identical_resolution_written_twice_is_silent(tmp_path, caplog):
    """Backfill ayni sonucu tekrar gorur; bu normal, gurultu uretmemeli."""
    a = Archive(tmp_path)
    a.write_resolution(_resolution())
    with caplog.at_level(logging.WARNING, logger="polybot.store.writer"):
        a.write_resolution(_resolution())
    assert caplog.records == []
    assert a.query("SELECT count(*) FROM resolutions")[0][0] == 1
    a.close()


def test_changed_outcome_is_logged_loudly(tmp_path, caplog):
    """UMA bir marketi TERSINE yeniden cozerse arsiv sessizce yanlis kalirdi.

    Bu tablo kanit kapisinin olctugu TEK referans: uzerine sessizce yazmak da,
    sessizce yok saymak da kabul edilemez. Satir korunur, insan uyarilir.
    """
    a = Archive(tmp_path)
    first = _resolution(outcome="Up")
    a.write_resolution(first)
    later = Resolution(
        market_id=first.market_id, slug=first.slug, outcome="Down",
        resolved_at=first.resolved_at + timedelta(minutes=5),
        source=first.source,
    )
    with caplog.at_level(logging.ERROR, logger="polybot.store.writer"):
        a.write_resolution(later)

    assert a.query("SELECT outcome FROM resolutions") == [("Up",)]   # korunur
    text = caplog.text
    assert [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert first.slug in text
    assert "Up" in text and "Down" in text                # iki sonuc da
    assert str(first.resolved_at.year) in text            # iki zaman da
    assert later.resolved_at.strftime("%H:%M") in text
    a.close()


def test_query_df_returns_arrow_table(tmp_path):
    a = Archive(tmp_path)
    a.write_resolution(_resolution())
    a.write_resolution(_resolution(market_id="m2", outcome="Down"))
    a.flush()
    tbl = a.query_df("SELECT outcome FROM resolutions WHERE market_id = ?", ["m2"])
    assert isinstance(tbl, pa.Table)
    assert tbl.column("outcome").to_pylist() == ["Down"]
    a.close()


# --- collect_resolutions ------------------------------------------------

class _FakeResponse:
    def __init__(self, events):
        self._events = events

    def raise_for_status(self):
        return None

    def json(self):
        return self._events


class _GammaClient:
    """Fixture event'lerini slug'a gore dondurur; istekleri kaydeder."""

    def __init__(self, events=None, fail_on=(), extra=()):
        evs = _events() if events is None else events
        self.by_slug = {e["slug"]: e for e in evs}
        self.fail_on = set(fail_on)
        self.extra = list(extra)
        self.calls = []
        self.headers_seen = []

    async def get(self, url, headers=None, params=None):
        # Tarayici UA'si OLMADAN Cloudflare 403 doner; bunu sahte istemcide
        # dogrulamazsak UA'nin dusmesi butun suitten sessizce gecerdi.
        assert (headers or {}).get("User-Agent") == BROWSER_UA, headers
        self.headers_seen.append(headers)
        self.calls.append(params)
        slugs = [v for k, v in params if k == "slug"]
        if self.fail_on & set(slugs):
            raise RuntimeError("baglanti koptu")
        found = [self.by_slug[s] for s in slugs if s in self.by_slug]
        return _FakeResponse(found + self.extra)

    def requested(self) -> list[str]:
        return [v for params in self.calls for k, v in params if k == "slug"]


def _config() -> Config:
    return Config()


async def test_collect_writes_every_resolved_market(tmp_path):
    a = Archive(tmp_path)
    slugs = [e["slug"] for e in _events()]
    client = _GammaClient()

    result = await collect_resolutions(client, _config(), a, slugs)

    assert result.written == len(slugs)
    assert result.failed_batches == 0
    rows = a.query("SELECT slug, outcome FROM resolutions ORDER BY slug")
    assert len(rows) == len(slugs)
    expected = {
        e["slug"]: json.loads(e["markets"][0]["outcomes"])[
            json.loads(e["markets"][0]["outcomePrices"]).index("1")]
        for e in _events()
    }
    assert dict(rows) == expected
    a.close()


async def test_collect_skips_unresolved_markets(tmp_path):
    a = Archive(tmp_path)
    evs = _events()
    evs[0]["markets"][0]["umaResolutionStatus"] = "proposed"
    client = _GammaClient(evs)

    result = await collect_resolutions(
        client, _config(), a, [e["slug"] for e in evs])

    assert result.written == len(evs) - 1
    stored = {r[0] for r in a.query("SELECT slug FROM resolutions")}
    assert evs[0]["slug"] not in stored
    a.close()


async def test_collect_asks_for_an_explicit_limit(tmp_path):
    """Gamma varsayilan limit 20 ile fazlasini SESSIZCE kirpiyor."""
    a = Archive(tmp_path)
    slugs = [e["slug"] for e in _events()]
    client = _GammaClient()

    await collect_resolutions(client, _config(), a, slugs)

    for params in client.calls:
        asked = [v for k, v in params if k == "slug"]
        limit = [v for k, v in params if k == "limit"]
        assert limit == [str(len(asked))]
    a.close()


async def test_collect_survives_a_failing_request(tmp_path):
    """Bir istegin patlamasi digerlerinin sonuclarini dusurmemeli."""
    a = Archive(tmp_path)
    evs = _events()
    client = _GammaClient(evs, fail_on=[evs[0]["slug"]])

    result = await collect_resolutions(
        client, _config(), a, [e["slug"] for e in evs], batch_size=1)

    assert result.written == len(evs) - 1
    assert result.failed_batches == 1
    stored = {r[0] for r in a.query("SELECT slug FROM resolutions")}
    assert evs[0]["slug"] not in stored
    assert len(stored) == len(evs) - 1
    a.close()


async def test_collect_batches_long_slug_lists(tmp_path):
    a = Archive(tmp_path)
    slugs = [e["slug"] for e in _events()]
    client = _GammaClient()

    await collect_resolutions(client, _config(), a, slugs, batch_size=2)

    assert len(client.calls) == 3
    assert sorted(client.requested()) == sorted(slugs)
    a.close()


async def test_collect_ignores_events_it_did_not_ask_for(tmp_path):
    """Gamma sorulmayan event de donduruyor (bkz. discover'daki ayni koruma).

    Istenmemis bir sonucu arsivlemek sessizce yabanci satir uretirdi.
    """
    a = Archive(tmp_path)
    evs = _events()
    client = _GammaClient([evs[0]], extra=[evs[1]])

    result = await collect_resolutions(client, _config(), a, [evs[0]["slug"]])

    assert result.written == 1
    assert a.query("SELECT slug FROM resolutions") == [(evs[0]["slug"],)]
    a.close()


async def test_collect_with_no_slugs_makes_no_request(tmp_path):
    a = Archive(tmp_path)
    client = _GammaClient()
    result = await collect_resolutions(client, _config(), a, [])
    assert (result.requested, result.written, result.conflicts) == (0, 0, 0)
    assert (result.failed_batches, result.failed_writes) == (0, 0)
    assert client.calls == []
    a.close()


# --- backfill -----------------------------------------------------------

def _freeze(monkeypatch, moment: datetime) -> None:
    import polybot.resolve as resolve
    monkeypatch.setattr(resolve, "utc_now", lambda: moment)


def _seed_markets(archive: Archive) -> list:
    markets = [market_from_event(e) for e in _events()]
    assert all(m is not None for m in markets)
    for m in markets:
        archive.write_market(m)
    return markets


async def test_backfill_asks_only_for_markets_without_a_resolution(tmp_path, monkeypatch):
    """Yeniden kontrol penceresi KAPALIYKEN yalnizca sonucu olmayanlar sorulur."""
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    a.write_resolution(_resolution(market_id=markets[0].market_id))
    a.flush()
    latest = max(m.range_end for m in markets)
    _freeze(monkeypatch, latest + timedelta(hours=2))
    client = _GammaClient()

    result = await backfill(a, _config(), client=client, recheck_window_s=0)

    assert result.written == len(markets) - 1
    assert markets[0].slug not in client.requested()
    assert sorted(client.requested()) == sorted(
        m.slug for m in markets[1:])
    a.close()


async def test_backfill_waits_for_the_uma_delay(tmp_path, monkeypatch):
    """UMA cozumu market bitiminden ~1 dk sonra geliyor; taze market sorulmaz."""
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    a.flush()
    latest = max(m.range_end for m in markets)
    _freeze(monkeypatch, latest + timedelta(seconds=60))
    client = _GammaClient()

    result = await backfill(a, _config(), older_than_s=3600, client=client)

    assert (result.requested, result.written, result.conflicts) == (0, 0, 0)
    assert (result.failed_batches, result.failed_writes) == (0, 0)
    assert client.calls == []
    a.close()


async def test_collect_sends_the_browser_user_agent(tmp_path):
    """UA dusunce Cloudflare 403 doner ve HICBIR sonuc toplanamaz."""
    a = Archive(tmp_path)
    client = _GammaClient()
    await collect_resolutions(client, _config(), a, [_event()["slug"]])
    assert client.headers_seen == [{"User-Agent": BROWSER_UA}]
    a.close()


async def test_collect_counts_every_failed_batch(tmp_path):
    """Sifir "bekleyen yoktu" DEMEK DEGIL: her istek patlamis da olabilir.

    UA regresyonunda Cloudflare her parcaya 403 doner; sayilmazsa `main()`
    "yazilan sonuc: 0" basar ve saglikli gorunur.
    """
    a = Archive(tmp_path)
    evs = _events()
    slugs = [e["slug"] for e in evs]
    client = _GammaClient(evs, fail_on=slugs)

    result = await collect_resolutions(client, _config(), a, slugs, batch_size=2)

    assert result.written == 0
    assert result.failed_batches == 3      # hepsi patladi, sessiz kalmamali
    a.close()


async def test_backfill_passes_failure_count_through(tmp_path, monkeypatch):
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    a.flush()
    _freeze(monkeypatch, max(m.range_end for m in markets) + timedelta(hours=2))
    client = _GammaClient(fail_on=[m.slug for m in markets])

    result = await backfill(a, _config(), client=client, batch_size=1)

    assert result.written == 0
    assert result.failed_batches == len(markets)
    a.close()


# --- main() -------------------------------------------------------------

def _result(requested=0, written=0, unchanged=0, conflicts=0,
            failed_batches=0, failed_writes=0, unparseable=0,
            not_resolved_yet=0, missing=0, unprocessed=0,
            unknown_statuses=(), oldest_pending_s=0.0):
    from polybot.resolve import CollectResult
    return CollectResult(requested=requested, written=written,
                         unchanged=unchanged, conflicts=conflicts,
                         failed_batches=failed_batches,
                         failed_writes=failed_writes,
                         unparseable=unparseable,
                         not_resolved_yet=not_resolved_yet,
                         missing=missing, unprocessed=unprocessed,
                         unknown_statuses=unknown_statuses,
                         oldest_pending_s=oldest_pending_s)


def _run_main(monkeypatch, tmp_path, argv=("polybot.resolve",), seed=True):
    monkeypatch.setenv("POLYBOT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("sys.argv", list(argv))
    a = Archive(tmp_path)              # arsiv dosyasini yarat
    if seed:
        # Bos arsiv artik AYRI bir durum; cogu test dolu arsiv varsayar.
        _seed_markets(a)
        a.flush()
    a.close()
    main()


def test_main_exits_nonzero_when_a_batch_failed(monkeypatch, tmp_path, capsys):
    """Basarisiz tur sessizce 0 ile bitmemeli; otomasyon bunu yakalayamaz."""
    import polybot.resolve as resolve

    async def _fake(*a, **kw):
        return _result(requested=10, written=2, failed_batches=3)
    monkeypatch.setattr(resolve, "backfill", _fake)

    try:
        _run_main(monkeypatch, tmp_path)
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("basarisiz parti oldugu halde 0 ile cikildi")
    out = capsys.readouterr().out
    assert "2" in out and "3" in out


def test_main_exits_zero_on_a_clean_round(monkeypatch, tmp_path, capsys):
    import polybot.resolve as resolve

    async def _fake(*a, **kw):
        return _result(requested=4, written=4)
    monkeypatch.setattr(resolve, "backfill", _fake)

    _run_main(monkeypatch, tmp_path)      # SystemExit ATMAMALI
    assert "4" in capsys.readouterr().out


def test_main_explains_a_locked_archive_instead_of_a_traceback(monkeypatch, tmp_path, capsys):
    """Toplayici kosarken yazma kolu tekelcidir; README bunu soyluyor, arac da soylemeli."""
    import polybot.resolve as resolve

    def _locked(*a, **kw):
        raise duckdb.IOException("Cannot open file: baska bir surec kullaniyor")
    monkeypatch.setattr(resolve, "Archive", _locked)
    monkeypatch.setenv("POLYBOT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("sys.argv", ["polybot.resolve"])

    try:
        main()
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("kilitli arsivde sessizce basarili olundu")
    err = capsys.readouterr()
    assert "toplayici" in (err.out + err.err).lower()


class _BrokenArchive:
    """write_resolution'i her zaman patlayan arsiv (dolu disk / sema uyusmazligi)."""

    def __init__(self):
        self.attempts = 0

    def write_resolution(self, r):
        self.attempts += 1
        raise RuntimeError("disk dolu")


async def test_collect_counts_rows_it_could_not_write():
    """Her satirin yazimi patlasa bile tur "0 yazildi" deyip basarili gorunurdu.

    Bu, parca seviyesinde duzeltilen arizanin SATIR seviyesindeki ayni hali.
    """
    broken = _BrokenArchive()
    slugs = [e["slug"] for e in _events()]
    client = _GammaClient()

    result = await collect_resolutions(client, _config(), broken, slugs)

    assert result.written == 0
    assert result.failed_batches == 0        # istekler basariliydi
    assert result.failed_writes == len(slugs)
    assert broken.attempts == len(slugs)


def test_main_exits_nonzero_when_rows_could_not_be_written(
        monkeypatch, tmp_path, capsys):
    import polybot.resolve as resolve

    async def _fake(*a, **kw):
        return _result(requested=5, failed_writes=5)
    monkeypatch.setattr(resolve, "backfill", _fake)

    try:
        _run_main(monkeypatch, tmp_path)
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("hicbir satir yazilamadigi halde 0 ile cikildi")
    out = capsys.readouterr().out
    assert "5" in out
    assert "yaz" in out.lower()          # "yazilamayan" - parca degil SATIR sorunu


# --- yeniden kontrol penceresi ------------------------------------------

def _resolution_at(market_id: str, slug: str, moment: datetime,
                   outcome: str = "Up") -> Resolution:
    return Resolution(market_id=market_id, slug=slug, outcome=outcome,
                      resolved_at=moment, source="chain.link")


async def test_backfill_rechecks_a_recently_resolved_market(tmp_path, monkeypatch):
    """UMA bir marketi saatler icinde TERSINE cozebilir; pencere icinde tekrar sorulur."""
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    now = max(m.range_end for m in markets) + timedelta(hours=2)
    a.write_resolution(_resolution_at(markets[0].market_id, markets[0].slug,
                                      now - timedelta(hours=2)))
    a.flush()
    _freeze(monkeypatch, now)
    client = _GammaClient()

    await backfill(a, _config(), client=client, recheck_window_s=24 * 3600)

    assert markets[0].slug in client.requested()
    a.close()


async def test_backfill_does_not_recheck_an_old_resolution(tmp_path, monkeypatch):
    """Pencere disi sonuclar bir daha sorulmaz; aksi halde sorgu sonsuza kadar buyurdu."""
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    now = max(m.range_end for m in markets) + timedelta(hours=2)
    a.write_resolution(_resolution_at(markets[0].market_id, markets[0].slug,
                                      now - timedelta(hours=48)))
    a.flush()
    _freeze(monkeypatch, now)
    client = _GammaClient()

    await backfill(a, _config(), client=client, recheck_window_s=24 * 3600)

    assert markets[0].slug not in client.requested()
    # digerlerinin hicbirinde sonuc yok, hepsi sorulmali
    assert sorted(client.requested()) == sorted(m.slug for m in markets[1:])
    a.close()


async def test_recheck_window_can_be_switched_off(tmp_path, monkeypatch):
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    now = max(m.range_end for m in markets) + timedelta(hours=2)
    a.write_resolution(_resolution_at(markets[0].market_id, markets[0].slug,
                                      now - timedelta(minutes=5)))
    a.flush()
    _freeze(monkeypatch, now)
    client = _GammaClient()

    await backfill(a, _config(), client=client, recheck_window_s=0)

    assert markets[0].slug not in client.requested()
    a.close()


async def test_rechecked_unchanged_market_is_not_counted_as_written(
        tmp_path, monkeypatch):
    """Yeniden kontrol turu "yazilan sonuc" sayisini SISIRMEMELI.

    Pencere icindeki her market her turda tekrar soruluyor; degismeyenler
    yazilmis gibi sayilsaydi CLI'nin bastigi sayi anlamini yitirirdi.
    """
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    now = max(m.range_end for m in markets) + timedelta(hours=2)
    # Fixture'daki gercek sonucu onceden yaz: yeniden kontrol AYNI sonucu bulur.
    stored = parse_resolution(_events()[0])
    a.write_resolution(stored)
    a.flush()
    _freeze(monkeypatch, now)
    client = _GammaClient()

    result = await backfill(a, _config(), client=client)

    assert stored.slug in client.requested()      # yine de soruldu
    assert result.written == len(markets) - 1     # ama yeniden yazilmadi
    assert a.query("SELECT count(*) FROM resolutions")[0][0] == len(markets)
    a.close()



# --- catisma sayaci: insanin GERCEKTEN harekete gecmesi gereken tek sinyal ---

async def test_conflict_is_counted_not_just_logged(tmp_path):
    """UMA marketi TERSINE cozerse bu bir sayaca ULASMALI.

    Yalnizca log.error olsaydi tur `written=0` ile biter ve CLI "yapilacak
    is yoktu" derdi: yeniden kontrol penceresinin var olma sebebi olan olay,
    bilecek kisiye "hicbir sey olmadi" diye bildirilirdi.
    """
    a = Archive(tmp_path)
    ev = _events()[0]
    real = parse_resolution(ev)
    flipped = "Down" if real.outcome == "Up" else "Up"
    a.write_resolution(Resolution(
        market_id=real.market_id, slug=real.slug, outcome=flipped,
        resolved_at=real.resolved_at, source=real.source))
    client = _GammaClient()

    result = await collect_resolutions(client, _config(), a, [real.slug])

    assert result.conflicts == 1
    assert result.written == 0
    assert result.unchanged == 0
    assert a.query("SELECT outcome FROM resolutions") == [(flipped,)]  # korunur
    a.close()


async def test_agreeing_recheck_is_counted_as_unchanged(tmp_path):
    a = Archive(tmp_path)
    stored = parse_resolution(_events()[0])
    a.write_resolution(stored)
    client = _GammaClient()

    result = await collect_resolutions(client, _config(), a, [stored.slug])

    assert (result.written, result.unchanged, result.conflicts) == (0, 1, 0)
    a.close()


def test_write_resolution_reports_which_of_three_things_happened(tmp_path):
    from polybot.store.writer import ResolutionWrite
    a = Archive(tmp_path)
    first = _resolution(outcome="Up")
    assert a.write_resolution(first) is ResolutionWrite.INSERTED
    assert a.write_resolution(first) is ResolutionWrite.UNCHANGED
    assert a.write_resolution(_resolution(outcome="Down")) is ResolutionWrite.CONFLICT
    a.close()


def test_main_exits_nonzero_and_shouts_on_a_conflict(monkeypatch, tmp_path, capsys):
    import polybot.resolve as resolve
    async def _fake(*a, **kw):
        return _result(requested=800, written=0, unchanged=799, conflicts=1)
    monkeypatch.setattr(resolve, "backfill", _fake)

    try:
        _run_main(monkeypatch, tmp_path)
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("catisma varken 0 ile cikildi")
    out = capsys.readouterr().out
    assert "CATISMA" in out
    assert "yapilacak is yoktu" not in out


# --- "is yoktu" mesaji artik dogru sarta bagli ---

def test_main_does_not_claim_idle_when_markets_were_checked(
        monkeypatch, tmp_path, capsys):
    """1.500 market sorulup hepsi mutabik ciktiysa "is yoktu" YANLISTIR."""
    import polybot.resolve as resolve
    async def _fake(*a, **kw):
        return _result(requested=1500, written=0, unchanged=1500)
    monkeypatch.setattr(resolve, "backfill", _fake)

    _run_main(monkeypatch, tmp_path)          # temiz tur, SystemExit yok
    out = capsys.readouterr().out
    assert "yapilacak is yoktu" not in out
    assert "1500" in out


def test_main_says_idle_only_when_nothing_was_pending(
        monkeypatch, tmp_path, capsys):
    import polybot.resolve as resolve
    async def _fake(*a, **kw):
        return _result(requested=0)
    monkeypatch.setattr(resolve, "backfill", _fake)

    _run_main(monkeypatch, tmp_path)
    assert "yapilacak is yoktu" in capsys.readouterr().out


async def test_collect_reports_how_many_it_asked_about(tmp_path):
    a = Archive(tmp_path)
    slugs = [e["slug"] for e in _events()]
    result = await collect_resolutions(_GammaClient(), _config(), a, slugs)
    assert result.requested == len(slugs)
    a.close()


# --- BESINCI ornek: ayristirilamayan event hic sayilmiyordu ---------------

async def test_unparseable_resolved_market_is_counted_loudly(tmp_path):
    """Gamma "resolved" diyor ama sonuc okunamiyorsa bu SESSIZ kalmamali.

    `parse_resolution` dogru davranip None donuyor (yanlis satir yazmaktansa
    hic yazmamak). Ama hicbir sayaca ulasmadigi icin, Gamma sema degistirse
    ve BUTUN marketler okunamaz hale gelse tur yine "sorulan 1500, yeni 0"
    deyip 0 ile cikardi - arsiv bir daha hic satir kazanmazdi. Faz 1'de
    yasanan slug-semasi arizasinin birebir ayni sekli.
    """
    a = Archive(tmp_path)
    evs = _events()
    for ev in evs:                       # cozulmus ama sonuc belirsiz
        ev["markets"][0]["outcomePrices"] = '["1", "1"]'
    client = _GammaClient(evs)

    result = await collect_resolutions(
        client, _config(), a, [e["slug"] for e in evs])

    assert result.written == 0
    assert result.unparseable == len(evs)
    assert result.not_resolved_yet == 0
    a.close()


async def test_markets_upstream_has_not_resolved_are_counted_separately(tmp_path):
    """Henuz cozulmemis market NORMALDIR; okunamayan marketle ayni sayilmamali."""
    a = Archive(tmp_path)
    evs = _events()
    for ev in evs:
        ev["markets"][0]["umaResolutionStatus"] = "proposed"
    client = _GammaClient(evs)

    result = await collect_resolutions(
        client, _config(), a, [e["slug"] for e in evs])

    assert result.not_resolved_yet == len(evs)
    assert result.unparseable == 0
    a.close()


def test_main_shouts_when_resolved_markets_could_not_be_parsed(
        monkeypatch, tmp_path, capsys):
    import polybot.resolve as resolve
    async def _fake(*a, **kw):
        return _result(requested=1500, unparseable=1500)
    monkeypatch.setattr(resolve, "backfill", _fake)

    try:
        _run_main(monkeypatch, tmp_path)
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("hicbir sonuc okunamadigi halde 0 ile cikildi")
    assert "OKUNAMAYAN" in capsys.readouterr().out


def test_main_stays_quiet_about_markets_not_yet_resolved(
        monkeypatch, tmp_path, capsys):
    """BAZI marketlerin beklemesi normaldir; alarm uretmemeli.

    (Hepsinin beklemesi ayri bir durum - bkz.
    test_every_market_pending_is_an_alarm.)
    """
    import polybot.resolve as resolve
    async def _fake(*a, **kw):
        return _result(requested=100, not_resolved_yet=40, written=60)
    monkeypatch.setattr(resolve, "backfill", _fake)

    _run_main(monkeypatch, tmp_path)          # SystemExit YOK
    out = capsys.readouterr().out
    assert "OKUNAMAYAN" not in out
    assert "40" in out


async def test_slugs_gamma_returned_nothing_for_are_counted(tmp_path):
    """Cevapsiz kalan slug HICBIR kovaya dusmuyordu.

    Sonuc: "sorulan 1500, yeni 0, dogrulanan 0" + cikis 0 - yani slug semasi
    degisip Gamma bos donmeye baslasa tur saglikli gorunurdu. Faz 1'de tam
    olarak bu olmustu (200 + [] donen kesif). Sayaca ulassin ki muhasebe
    kapansin: sorulan = yazilan + dogrulanan + celisen + okunamayan +
    cozulmemis + yazilamayan + cevapsiz.
    """
    a = Archive(tmp_path)
    client = _GammaClient([])            # hicbir slug'i tanimiyor

    result = await collect_resolutions(
        client, _config(), a, ["btc-updown-15m-1789097400"])

    assert result.requested == 1
    assert result.missing == 1
    assert (result.written, result.unchanged, result.unparseable) == (0, 0, 0)
    a.close()



async def test_every_requested_slug_lands_in_exactly_one_bucket(tmp_path):
    """Muhasebe KAPANMALI: sorulan = kovalarin toplami.

    Bu testin asil isi gelecekteki bir sessiz durumu yakalamak. Yeni bir
    "atlandi" dali eklenip sayilmazsa iki sayi ayrisir ve bu test duser -
    bu bilesenin dort kez uretttigi ariza tam da sayilmayan dallardi.
    """
    a = Archive(tmp_path)
    evs = _events()
    stored = parse_resolution(evs[0])
    a.write_resolution(stored)                       # -> unchanged
    evs[1]["markets"][0]["umaResolutionStatus"] = "proposed"   # -> not_resolved_yet
    evs[2]["markets"][0]["outcomePrices"] = '["1", "1"]'       # -> unparseable
    slugs = [e["slug"] for e in evs] + ["btc-updown-15m-1"]    # -> missing

    result = await collect_resolutions(_GammaClient(evs), _config(), a, slugs)

    assert result.requested == len(slugs)
    assert result.accounted() == result.requested
    assert (result.unchanged, result.not_resolved_yet,
            result.unparseable, result.missing) == (1, 1, 1, 1)
    assert result.written == len(evs) - 3
    a.close()


# --- YEDINCI ornek: siniflandirma sessiz kovaya dusuyordu ----------------
#
# Kural: TANIMADIGIMIZ her sey gurultulu kovaya gider. Sessiz kova yalnizca
# "heniz cozulmedi" diye POZITIF olarak tanidigimiz durumlar icindir.

async def test_missing_status_field_is_loud_not_quiet(tmp_path):
    """Gamma alani yeniden adlandirirsa HER market sessiz kovaya duserdi.

    umaResolutionStatus kaybolunca eski kod "heniz cozulmemis" sayiyordu:
    %100 sessiz, cikis 0, arsiv bir daha buyumez.
    """
    a = Archive(tmp_path)
    evs = _events()
    for ev in evs:
        ev["markets"][0].pop("umaResolutionStatus", None)
    client = _GammaClient(evs)

    result = await collect_resolutions(
        client, _config(), a, [e["slug"] for e in evs])

    assert result.unparseable == len(evs)
    assert result.not_resolved_yet == 0
    a.close()


async def test_renamed_markets_key_is_loud_not_quiet(tmp_path):
    a = Archive(tmp_path)
    evs = _events()
    for ev in evs:
        ev["markets"] = []
    client = _GammaClient(evs)

    result = await collect_resolutions(
        client, _config(), a, [e["slug"] for e in evs])

    assert result.unparseable == len(evs)
    assert result.not_resolved_yet == 0
    a.close()


async def test_recognised_pending_status_stays_quiet(tmp_path):
    """Alan DURUYOR ve degeri "resolved" degil: sema saglam, market bekliyor."""
    a = Archive(tmp_path)
    evs = _events()
    for ev in evs:
        ev["markets"][0]["umaResolutionStatus"] = "proposed"
    result = await collect_resolutions(
        _GammaClient(evs), _config(), a, [e["slug"] for e in evs])
    assert result.not_resolved_yet == len(evs)
    assert result.unparseable == 0
    a.close()


async def test_non_string_status_is_loud(tmp_path):
    a = Archive(tmp_path)
    evs = _events()[:1]
    evs[0]["markets"][0]["umaResolutionStatus"] = {"state": "resolved"}
    result = await collect_resolutions(
        _GammaClient(evs), _config(), a, [evs[0]["slug"]])
    assert result.unparseable == 1
    assert result.not_resolved_yet == 0
    a.close()


# --- muhasebe KOSULSUZ kapanir ------------------------------------------

async def test_failed_batches_report_how_many_markets_went_unchecked(tmp_path):
    """Parca sayisi market sayisi DEGILDIR; okuyan BATCH_SIZE'i bilmek zorunda kalmasin."""
    a = Archive(tmp_path)
    evs = _events()
    slugs = [e["slug"] for e in evs]
    client = _GammaClient(evs, fail_on=slugs[:2])

    result = await collect_resolutions(client, _config(), a, slugs, batch_size=2)

    assert result.failed_batches == 1
    assert result.unprocessed == 2            # parca degil MARKET sayisi
    assert result.accounted() + result.unprocessed == result.requested
    a.close()


async def test_accounting_closes_even_when_batches_fail(tmp_path):
    a = Archive(tmp_path)
    evs = _events()
    stored = parse_resolution(evs[0])
    a.write_resolution(stored)
    evs[1]["markets"][0]["umaResolutionStatus"] = "proposed"
    evs[2]["markets"][0]["outcomePrices"] = '["1", "1"]'
    slugs = [e["slug"] for e in evs] + ["btc-updown-15m-1"]
    client = _GammaClient(evs, fail_on=[evs[4]["slug"]])

    result = await collect_resolutions(client, _config(), a, slugs, batch_size=1)

    assert result.accounted() + result.unprocessed == result.requested
    assert result.unprocessed == 1
    a.close()


# --- cikis kodu: otomasyonun okudugu TEK sayi de durumlari ayirmali ------

def _main_exit(monkeypatch, tmp_path, capsys, **kw):
    import polybot.resolve as resolve
    async def _fake(*a, **k):
        return _result(**kw)
    monkeypatch.setattr(resolve, "backfill", _fake)
    code = 0
    try:
        _run_main(monkeypatch, tmp_path)
    except SystemExit as exc:
        code = exc.code or 0
    return code, capsys.readouterr().out


def test_conflict_with_failed_batches_keeps_both_signals(monkeypatch, tmp_path, capsys):
    """Catisma erken donup "tekrar kos" sinyalini YUTMAMALI.

    Otomasyon yalnizca cikis kodunu okur; 3 gorup tur tamamlandi sanirsa
    kontrol edilmemis marketler bir daha hic sorulmaz.
    """
    only_conflict, _ = _main_exit(monkeypatch, tmp_path, capsys,
                                  requested=10, conflicts=1)
    both, out = _main_exit(monkeypatch, tmp_path, capsys, requested=10,
                           conflicts=1, failed_batches=2, unprocessed=100)

    assert both != only_conflict           # iki durum ayni kod olamaz
    assert both & 1                        # "tekrar kos" biti duruyor
    assert both & 4                        # "catisma" biti duruyor
    assert "CATISMA" in out
    assert "BASARISIZ PARCA" in out


def test_exit_codes_are_distinct_per_condition(monkeypatch, tmp_path, capsys):
    clean, _ = _main_exit(monkeypatch, tmp_path, capsys, requested=5, written=5)
    rerun, _ = _main_exit(monkeypatch, tmp_path, capsys, requested=5,
                          failed_batches=1, unprocessed=5)
    conflict, _ = _main_exit(monkeypatch, tmp_path, capsys, requested=5, conflicts=1)
    both, _ = _main_exit(monkeypatch, tmp_path, capsys, requested=5,
                         conflicts=1, failed_writes=1)
    assert clean == 0
    assert len({rerun, conflict, both}) == 3
    assert 0 not in (rerun, conflict, both)


def test_unchecked_market_count_is_printed(monkeypatch, tmp_path, capsys):
    _, out = _main_exit(monkeypatch, tmp_path, capsys, requested=1500,
                        failed_batches=30, unprocessed=1500)
    assert "1500" in out


# --- sinir alarmlari: Faz 1 imzasi --------------------------------------

def test_every_slug_unanswered_is_an_alarm(monkeypatch, tmp_path, capsys):
    """Faz 1 imzasi: her slug bos dondu, arac basarili dedi, arsiv sabit kaldi."""
    code, out = _main_exit(monkeypatch, tmp_path, capsys,
                           requested=1500, missing=1500)
    assert code != 0
    assert "HICBIR" in out.upper()


def test_some_slugs_unanswered_is_only_a_number(monkeypatch, tmp_path, capsys):
    """Birkac bos cevap normaldir; esik uydurulmaz, yalnizca sayi gosterilir."""
    code, out = _main_exit(monkeypatch, tmp_path, capsys,
                           requested=1500, missing=3, written=1497)
    assert code == 0
    assert "cevap gelmeyen" in out.lower()
    assert "3" in out


def test_every_market_pending_is_an_alarm(monkeypatch, tmp_path, capsys):
    """Hepsi "heniz cozulmemis" VE en eskisi saatlerdir bekliyorsa alarm.

    Yas sarti soguk baslangici disarida birakir - bkz.
    test_young_archive_all_pending_is_not_an_alarm.
    """
    code, out = _main_exit(monkeypatch, tmp_path, capsys, requested=800,
                           not_resolved_yet=800, oldest_pending_s=8 * 3600)
    assert code != 0
    assert "HEPSI" in out.upper() or "TAMAMI" in out.upper()


def test_some_markets_pending_is_normal(monkeypatch, tmp_path, capsys):
    code, _ = _main_exit(monkeypatch, tmp_path, capsys, requested=800,
                         not_resolved_yet=40, written=760)
    assert code == 0


def test_accounting_mismatch_is_reported(monkeypatch, tmp_path, capsys):
    """Kovalar toplami sorulani tutmuyorsa SAYILMAYAN bir dal var demektir."""
    code, out = _main_exit(monkeypatch, tmp_path, capsys,
                           requested=100, written=10)     # 90 kayip
    assert code != 0
    assert "MUHASEBE" in out.upper()


# --- SEKIZINCI ornek: bos arsiv "yapacak is yok" gibi okunuyordu ---------

def test_empty_archive_is_not_reported_as_nothing_to_do(
        monkeypatch, tmp_path, capsys):
    """`markets` bossa yapilacak is YOK degil, CALISILACAK SEY yok demektir.

    Yazma kolu arsiv dosyasini YARATIR: yanlis POLYBOT_DATA_DIR ile
    calistirmak bos bir arsiv uydurur ve arac "bekleyen market bulunmadi"
    deyip 0 ile cikardi - saglikli bir bosta tur ile ayirt edilemezdi.
    Bu, Archive'in salt-okunur kolunda zaten engellenmis olan arizanin
    CLI'daki hali.
    """
    import polybot.resolve as resolve
    async def _fake(*a, **kw):
        return _result(requested=0)
    monkeypatch.setattr(resolve, "backfill", _fake)

    try:
        _run_main(monkeypatch, tmp_path, seed=False)
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("bos arsiv sessizce basarili sayildi")
    out = capsys.readouterr().out
    assert "HIC MARKET YOK" in out.upper()
    assert "yapilacak is yoktu" not in out


def test_idle_round_on_a_populated_archive_stays_quiet(
        monkeypatch, tmp_path, capsys):
    import polybot.resolve as resolve
    async def _fake(*a, **kw):
        return _result(requested=0)
    monkeypatch.setattr(resolve, "backfill", _fake)

    _run_main(monkeypatch, tmp_path, seed=True)      # SystemExit YOK
    assert "yapilacak is yoktu" in capsys.readouterr().out


# --- gorulmemis durum degeri --------------------------------------------

async def test_unseen_status_value_is_collected(tmp_path):
    """Kismi yeniden adlandirma sessiz kalmamali.

    Hangi degerin "bekliyor" demek oldugunu bilmiyoruz ve TAHMIN ETMIYORUZ;
    yalnizca daha once hic gorulmemis bir degerin ortaya ciktigini fark
    ediyoruz. Bu, liste uydurmadan kapatilabilen tek kisim.
    """
    a = Archive(tmp_path)
    evs = _events()
    evs[0]["markets"][0]["umaResolutionStatus"] = "finalized"
    result = await collect_resolutions(
        _GammaClient(evs), _config(), a, [e["slug"] for e in evs])
    assert result.unknown_statuses == ("finalized",)
    a.close()


async def test_known_status_is_not_reported_as_unseen(tmp_path):
    a = Archive(tmp_path)
    evs = _events()
    result = await collect_resolutions(
        _GammaClient(evs), _config(), a, [e["slug"] for e in evs])
    assert result.unknown_statuses == ()
    a.close()


def test_main_alarms_on_an_unseen_status(monkeypatch, tmp_path, capsys):
    code, out = _main_exit(monkeypatch, tmp_path, capsys, requested=10,
                           written=10, unknown_statuses=("finalized",))
    assert code & 4
    assert "GORULMEMIS DURUM" in out.upper()
    assert "finalized" in out


# --- soguk baslangic: ilk kosuda alarm calmamali ------------------------

def test_young_archive_all_pending_is_not_an_alarm(monkeypatch, tmp_path, capsys):
    """Arsiv yeni ve UMA daha yetismemis: NORMAL. Ilk kosu alarm calmamali."""
    code, out = _main_exit(monkeypatch, tmp_path, capsys, requested=3,
                           not_resolved_yet=3, oldest_pending_s=40 * 60)
    assert code == 0
    assert "HEPSI" not in out.upper()


def test_long_stale_all_pending_is_an_alarm(monkeypatch, tmp_path, capsys):
    """En eskisi saatlerdir bekliyorsa bu gecikme degil, ariza."""
    code, out = _main_exit(monkeypatch, tmp_path, capsys, requested=800,
                           not_resolved_yet=800, oldest_pending_s=8 * 3600)
    assert code & 4
    assert "8.0 saat" in out


async def test_backfill_measures_oldest_pending_market(tmp_path, monkeypatch):
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    oldest_end = min(m.range_end for m in markets)
    now = max(m.range_end for m in markets) + timedelta(hours=2)
    a.flush()
    _freeze(monkeypatch, now)

    result = await backfill(a, _config(), client=_GammaClient())

    assert result.oldest_pending_s == pytest.approx(
        (now - oldest_end).total_seconds(), abs=1)
    a.close()


# --- denetim tablosunun kombinasyon satirlari ---------------------------
# Bu bilesenin arizasi tam da kombinasyonlarda saklaniyordu (catisma +
# basarisiz parca), bu yuzden satirlar tek tek olculur.

def test_batch_and_write_failures_are_both_reported(monkeypatch, tmp_path, capsys):
    code, out = _main_exit(monkeypatch, tmp_path, capsys, requested=100,
                           failed_batches=1, unprocessed=50, failed_writes=50)
    assert code == 1                       # ikisi de "tekrar kos"
    assert "BASARISIZ PARCA" in out
    assert "YAZILAMAYAN SATIR" in out


def test_unparseable_and_pending_are_both_reported(monkeypatch, tmp_path, capsys):
    code, out = _main_exit(monkeypatch, tmp_path, capsys, requested=100,
                           unparseable=10, not_resolved_yet=90)
    assert code & 4
    assert "OKUNAMAYAN" in out
    assert "heniz cozulmemis" in out


def test_conflict_unparseable_and_missing_are_all_reported(
        monkeypatch, tmp_path, capsys):
    code, out = _main_exit(monkeypatch, tmp_path, capsys, requested=100,
                           conflicts=1, unparseable=2, missing=3, written=94)
    assert code & 4
    for expected in ("CATISMA", "OKUNAMAYAN", "cevap gelmeyen"):
        assert expected in out


def test_every_condition_at_once_reports_all_of_them(monkeypatch, tmp_path, capsys):
    """Hicbir satir bir digerini yutmamali."""
    code, out = _main_exit(
        monkeypatch, tmp_path, capsys, requested=100, written=10, unchanged=10,
        conflicts=1, unparseable=2, not_resolved_yet=3, missing=4,
        failed_writes=5, failed_batches=1, unprocessed=65)
    assert code == 5                       # tekrar kos + insan bakmali
    for expected in ("CATISMA", "OKUNAMAYAN", "cevap gelmeyen",
                     "heniz cozulmemis", "kontrol EDILMEYEN",
                     "BASARISIZ PARCA", "YAZILAMAYAN SATIR"):
        assert expected in out, expected


async def test_duplicate_slug_breaks_accounting_loudly(tmp_path, caplog):
    """Ayni slug iki kez donerse esitlik bozulur - ama SESSIZCE degil.

    Muhasebe esitligi "her zaman dogru" degildir; garanti ettigimiz sey
    bozuldugunda gorunur olmasi.
    """
    a = Archive(tmp_path)
    ev = _events()[0]
    client = _GammaClient([ev], extra=[ev])          # ayni event iki kez
    with caplog.at_level(logging.ERROR, logger="polybot.resolve"):
        result = await collect_resolutions(client, _config(), a, [ev["slug"]])

    assert result.accounted() + result.unprocessed != result.requested
    assert "MUHASEBE TUTMUYOR" in caplog.text          # sessiz degil
    a.close()


# --- toplayici sureci icinden kosmak ------------------------------------
# `resolve` artik iki yerden kosuyor: elle (`main`) ve toplayicinin
# icindeki periyodik gorevden. IKI KOPYA OLMAMASI icin ortak yol tektir;
# tek fark ARSIV CAGRILARININ NEREDE kostugudur.

async def test_archive_calls_go_through_the_given_wrapper(tmp_path):
    """`call`, arsiv cagrisini saran await edilebilir.

    Toplayici surecinde DuckDB yazimi olay dongusunu BLOKLAR: saniyede
    ~900 CLOB mesaji akarken milisaniyelerce durmak tuketiciyi
    yavaslatir ve sunucu yavas tuketiciyi `1013` ile atar. Sarmalayici
    olmadan bu modul toplayiciya gomulemez - `collect_resolutions`in
    kendi docstring'i bunu zaten soyluyordu.
    """
    a = Archive(tmp_path)
    seen = []

    async def call(fn, *args):
        seen.append(fn.__name__)
        return fn(*args)

    slugs = [e["slug"] for e in _events()]
    result = await collect_resolutions(_GammaClient(), _config(), a, slugs,
                                       call=call)

    assert result.written == len(slugs)
    # HER yazim sarmalayicidan gecmeli: biri kacarsa dongu o kadar durur.
    assert seen == ["write_resolution"] * len(slugs)
    a.close()


async def test_backfill_routes_its_queries_through_the_wrapper(tmp_path, monkeypatch):
    """Sorgular da BLOKLAR: `_pending_slugs` butun `markets` tablosunu tarar.

    Yazimi sarmalayip sorguyu dongude birakmak, 1.800 marketlik bir
    taramayi olay dongusune birakirdi - defter ornekleme kadansi tam da
    orada kayardi.
    """
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    a.flush()
    _freeze(monkeypatch, max(m.range_end for m in markets) + timedelta(hours=2))
    seen = []

    async def call(fn, *args):
        seen.append(fn.__name__)
        return fn(*args)

    await backfill(a, _config(), client=_GammaClient(), call=call)

    assert "_pending_slugs" in seen, "bekleyen market sorgusu dongude kaldi"
    assert "_pending_count" in seen
    assert "_oldest_pending_age_s" in seen
    assert "write_resolution" in seen
    a.close()


async def test_backfill_counts_markets_that_should_have_a_resolution(
        tmp_path, monkeypatch):
    """KAPSAMANIN ONCU GOSTERGESI: bitmis ama sonucu olmayan market sayisi.

    Kapsama kanit kapisinda olculuyor ve orada `no_resolution` bir sebep
    sayacinin derinlerinde duruyor. Bu sayi, kapsama duSMEDEN once
    gorunen tek isaret.
    """
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    a.flush()
    _freeze(monkeypatch, max(m.range_end for m in markets) + timedelta(hours=2))

    before = await backfill(a, _config(), client=_GammaClient(fail_on=[
        m.slug for m in markets]), batch_size=99)
    assert before.pending_markets == len(markets)

    after = await backfill(a, _config(), client=_GammaClient())
    assert after.pending_markets == len(markets), (
        "sayim tur BASINDA yapilir: turun kendi yazimlari sayiyi "
        "dusurseydi 'bu turda ne buldum' ile 'arsivde ne eksik' ayni "
        "alana yazilmis olurdu")

    idle = await backfill(a, _config(), client=_GammaClient())
    assert idle.pending_markets == 0
    a.close()


async def test_an_idle_round_still_reports_the_pending_age(tmp_path, monkeypatch):
    """Sorulacak market yokken de olculer TASINIR.

    Eskiden `oldest_pending_s` bu yolda hesaplanip ATILIYORDU: bitisi
    UMA payinin icinde kalan (yani heniz sorulamayan) bekleyen bir
    market varken tur "0" diyordu - olculmemis degil, SIFIR.
    """
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    a.flush()
    # Marketler bitti ama UMA payi (older_than_s) daha dolmadi.
    latest = max(m.range_end for m in markets)
    oldest = min(m.range_end for m in markets)
    now = latest + timedelta(seconds=60)
    _freeze(monkeypatch, now)

    result = await backfill(a, _config(), older_than_s=3600,
                            client=_GammaClient())

    assert result.requested == 0
    assert result.oldest_pending_s == pytest.approx(
        (now - oldest).total_seconds(), abs=1)
    # ...ama "sonucu OLMASI GEREKEN" sayisi sifirdir: heniz sirasi gelmedi.
    assert result.pending_markets == 0
    a.close()


# --- CLI'in alarm KARARI tek yerde --------------------------------------

def test_the_cli_alarm_conditions_are_a_reusable_function(monkeypatch, tmp_path, capsys):
    """`main`in bastigi her alarmin bir SEBEP KODU var ve kod tek yerde.

    Toplayicinin icindeki periyodik tur, CLI kadar GURULTULU olmali:
    elle kosan insan `OKUNAMAYAN SONUC` satirini gorur, arka planda kosan
    tur icin o satiri gorecek kimse yoktur. Kosullar iki yere
    kopyalansaydi biri degistiginde oteki sessizce eski kurala gore
    karar verirdi - bu kod tabaninin tekrar tekrar bulunan kusuru.
    """
    from polybot.resolve import alarm_reasons, rerun_reasons

    clean = _result(requested=10, written=10)
    assert alarm_reasons(clean) == ()
    assert rerun_reasons(clean) == ()

    assert alarm_reasons(_result(requested=1, conflicts=1)) == ("conflict",)
    assert alarm_reasons(_result(requested=1, unparseable=1)) == ("unparseable",)
    assert alarm_reasons(_result(requested=3, missing=3)) == ("no_answer",)
    assert alarm_reasons(
        _result(requested=1, written=1,
                unknown_statuses=("finalized",))) == ("unknown_status",)
    assert alarm_reasons(_result(requested=5, not_resolved_yet=5,
                                 oldest_pending_s=8 * 3600)) == ("all_pending",)
    assert alarm_reasons(_result(requested=100, written=10)) == ("accounting",)
    assert rerun_reasons(_result(requested=10, failed_batches=1,
                                 unprocessed=10)) == ("failed_batches",)
    assert rerun_reasons(_result(requested=10, written=9,
                                 failed_writes=1)) == ("failed_writes",)

    # ...ve CLI GERCEKTEN bu fonksiyonlari kullanir: kosullar orada
    # kopyalanmis olsaydi asagidaki yama hicbir seyi degistirmezdi.
    import polybot.resolve as resolve
    monkeypatch.setattr(resolve, "alarm_reasons", lambda r: ())
    monkeypatch.setattr(resolve, "rerun_reasons", lambda r: ())

    async def _fake(*a, **kw):
        return _result(requested=10, written=9, conflicts=1, failed_batches=1,
                       unprocessed=0)
    monkeypatch.setattr(resolve, "backfill", _fake)
    _run_main(monkeypatch, tmp_path)         # SystemExit ATMAMALI


def test_a_reason_code_without_a_sentence_is_reported_not_swallowed(
        monkeypatch, tmp_path, capsys):
    """OZ-INCELEMEDE BULUNAN SESSIZLIK (bu diffin kendi actigi).

    Kosullar `alarm_reasons`a tasininca kosul ile INSAN CUMLESI ayri
    yerlere dustu. `alarm_reasons`a yeni bir kod eklenip `main`e cumle
    yazilmazsa arac sifir DISI bir kodla cikardi ve ekrana o sebep
    hakkinda TEK KELIME yazmazdi: "bir sey yanlis ama ne oldugunu
    soylemiyorum". Kosul ile cumlenin birlikte durdugu eski halde bu
    mumkun degildi.
    """
    import polybot.resolve as resolve

    monkeypatch.setattr(resolve, "alarm_reasons",
                        lambda r: ("gamma_moved_to_graphql",))

    async def _fake(*a, **kw):
        return _result(requested=10, written=10)
    monkeypatch.setattr(resolve, "backfill", _fake)

    try:
        _run_main(monkeypatch, tmp_path)
    except SystemExit as exc:
        assert exc.code & 4
    else:
        raise AssertionError("aciklanmamis alarm sessizce gecti")
    out = capsys.readouterr().out
    assert "gamma_moved_to_graphql" in out
    assert "CUMLESI YAZILMAMIS" in out


def test_every_reason_code_the_cli_can_raise_has_a_sentence(
        monkeypatch, tmp_path, capsys):
    """Bugun tanimli HER sebep kodunun bir cumlesi VAR.

    Ustteki test bosluğu GURULTULU yapiyor; bu test bugun bosluk
    OLMADIGINI olcuyor. Ikisi ayri soru: biri "kacarsa gorur muyuz",
    oteki "su an kacan var mi".
    """
    import polybot.resolve as resolve

    alarms = tuple(v for k, v in vars(resolve).items()
                   if k.startswith("ALARM_"))
    reruns = tuple(v for k, v in vars(resolve).items()
                   if k.startswith("RERUN_"))
    assert len(alarms) + len(reruns) >= 8, (alarms, reruns)
    monkeypatch.setattr(resolve, "alarm_reasons", lambda r: alarms)
    monkeypatch.setattr(resolve, "rerun_reasons", lambda r: reruns)

    async def _fake(*a, **kw):
        return _result(requested=10, written=10, unknown_statuses=("x",))
    monkeypatch.setattr(resolve, "backfill", _fake)

    try:
        _run_main(monkeypatch, tmp_path)
    except SystemExit:
        pass
    assert "CUMLESI YAZILMAMIS" not in capsys.readouterr().out
