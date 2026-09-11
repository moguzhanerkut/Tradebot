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

from polybot.core.config import Config
from polybot.core.types import Resolution
from polybot.feed.gamma import market_from_event, parse_resolution
from polybot.resolve import backfill, collect_resolutions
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

    async def get(self, url, headers=None, params=None):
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

    written = await collect_resolutions(client, _config(), a, slugs)

    assert written == len(slugs)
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

    written = await collect_resolutions(
        client, _config(), a, [e["slug"] for e in evs])

    assert written == len(evs) - 1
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

    written = await collect_resolutions(
        client, _config(), a, [e["slug"] for e in evs], batch_size=1)

    assert written == len(evs) - 1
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

    written = await collect_resolutions(client, _config(), a, [evs[0]["slug"]])

    assert written == 1
    assert a.query("SELECT slug FROM resolutions") == [(evs[0]["slug"],)]
    a.close()


async def test_collect_with_no_slugs_makes_no_request(tmp_path):
    a = Archive(tmp_path)
    client = _GammaClient()
    assert await collect_resolutions(client, _config(), a, []) == 0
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
    a = Archive(tmp_path)
    markets = _seed_markets(a)
    a.write_resolution(_resolution(market_id=markets[0].market_id))
    a.flush()
    latest = max(m.range_end for m in markets)
    _freeze(monkeypatch, latest + timedelta(hours=2))
    client = _GammaClient()

    written = await backfill(a, _config(), client=client)

    assert written == len(markets) - 1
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

    written = await backfill(a, _config(), older_than_s=3600, client=client)

    assert written == 0
    assert client.calls == []
    a.close()
