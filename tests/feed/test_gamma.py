# tests/feed/test_gamma.py
import json
import logging
from pathlib import Path
import polybot.feed.gamma as gamma
from polybot.feed.gamma import parse_slug, market_from_event

FIX = Path(__file__).parent.parent / "fixtures" / "gamma_events.json"


def test_parse_slug_15m():
    assert parse_slug("btc-updown-15m-1789152300") == ("btc", 900, 1789152300)


def test_parse_slug_5m():
    assert parse_slug("eth-updown-5m-1789151100") == ("eth", 300, 1789151100)


def test_parse_slug_rejects_non_updown():
    assert parse_slug("swe2-nkp-odd-2026-09-13") is None


def test_parse_slug_rejects_hourly_format():
    # Saatlik marketler artik acilmiyor; format da farkli
    assert parse_slug("bitcoin-up-or-down-february-23-2pm-et") is None


def test_market_from_event_uses_slug_epoch_not_enddate():
    """Gamma'nin endDate alani bu marketlerde guvenilmez."""
    ev = {
        "slug": "btc-updown-15m-1789152300",
        "endDate": "2099-01-01T00:00:00Z",          # kasten sacma
        "markets": [{
            "id": "m1",
            "clobTokenIds": '["tok_up", "tok_down"]',
            "outcomes": '["Up", "Down"]',
        }],
    }
    m = market_from_event(ev)
    assert m is not None
    assert m.range_start.timestamp() == 1789152300
    assert m.range_end.timestamp() == 1789152300 + 900   # endDate DEGIL
    assert m.twap_window_s == 60
    assert m.token_up == "tok_up"
    assert m.token_down == "tok_down"


def test_market_from_event_handles_list_token_ids():
    ev = {
        "slug": "sol-updown-5m-1789151100",
        "markets": [{"id": "m2", "clobTokenIds": ["a", "b"], "outcomes": '["Up","Down"]'}],
    }
    m = market_from_event(ev)
    assert m.token_up == "a" and m.token_down == "b"
    assert m.twap_window_s == 30


def test_market_from_event_returns_none_on_bad_slug():
    assert market_from_event({"slug": "nope", "markets": [{}]}) is None


def test_market_from_event_returns_none_on_out_of_range_epoch():
    """Milisaniye epoch'lu slug OSError firlatmali degil, None donmeli."""
    ev = {
        "slug": "btc-updown-5m-1789154700000",       # saniye degil milisaniye
        "markets": [{"id": "m3", "clobTokenIds": '["a", "b"]',
                     "outcomes": '["Up", "Down"]'}],
    }
    assert market_from_event(ev) is None


def test_market_from_event_rejects_inverted_outcomes():
    """Up/Down sirasi tersse token esleme bozulur; sessizce ters yazmak yerine reddet."""
    ev = {
        "slug": "btc-updown-15m-1789152300",
        "markets": [{"id": "m4", "clobTokenIds": '["a", "b"]',
                     "outcomes": '["Down", "Up"]'}],
    }
    assert market_from_event(ev) is None


def test_market_from_event_rejects_missing_outcomes():
    """outcomes yoksa etiketleme dogrulanamaz."""
    ev = {
        "slug": "btc-updown-15m-1789152300",
        "markets": [{"id": "m5", "clobTokenIds": '["a", "b"]'}],
    }
    assert market_from_event(ev) is None


def test_market_from_event_accepts_outcomes_as_list():
    """outcomes clobTokenIds gibi liste olarak da gelebilir."""
    ev = {
        "slug": "btc-updown-15m-1789152300",
        "markets": [{"id": "m6", "clobTokenIds": ["a", "b"],
                     "outcomes": ["Up", "Down"]}],
    }
    m = market_from_event(ev)
    assert m is not None and m.token_up == "a"


def test_market_from_event_rejects_non_list_token_ids():
    """clobTokenIds='"ab"' string karakterlerini token id sanmamali."""
    ev = {
        "slug": "btc-updown-15m-1789152300",
        "markets": [{"id": "m7", "clobTokenIds": '"ab"',
                     "outcomes": '["Up", "Down"]'}],
    }
    assert market_from_event(ev) is None


def test_real_fixture_all_parse():
    events = json.loads(FIX.read_text(encoding="utf-8"))
    markets = [market_from_event(e) for e in events]
    assert all(m is not None for m in markets)
    for m in markets:
        assert m.horizon_s in (300, 900)
        assert m.range_end > m.range_start
        assert m.token_up and m.token_down


# --- discover() ---------------------------------------------------------
# Canli yakalama: /events?closed=false sayfalamasi yalnizca ~23.7 saat sonrasi
# icin on-acilmis marketleri donduruyordu; su an islem goren pencereye hicbir
# zaman ulasmiyordu. Bu yuzden discover slug'i hesaplar.

NOW = 1789071663                 # pencere ortasi, kasten hizali degil
ALIGNED_5M = 1789071600
ALIGNED_15M = 1789071300


def _freeze(monkeypatch, epoch: int) -> None:
    from datetime import datetime, timezone
    import polybot.feed.gamma as gamma
    monkeypatch.setattr(
        gamma, "utc_now", lambda: datetime.fromtimestamp(epoch, tz=timezone.utc)
    )


def _event(slug: str) -> dict:
    return {"slug": slug, "markets": [{
        "id": "id-" + slug, "clobTokenIds": ["up-" + slug, "down-" + slug],
        "outcomes": ["Up", "Down"],
    }]}


class _FakeResponse:
    def __init__(self, events):
        self._events = events

    def raise_for_status(self):
        return None

    def json(self):
        return self._events


class _SlugClient:
    """Istenen slug parametrelerine gore event dondurur; istekleri kaydeder.

    known:     var olan slug'lar (digerleri bos doner, canli API'deki gibi)
    fail_on:   bu slug bir istekte geciyorsa o istek hata atar
    duplicate: her eslesen event iki kez dondurulur
    extra:     her cevaba eklenen, istenmemis eventler
    """

    def __init__(self, known=(), fail_on=(), duplicate=False, extra=()):
        self.known = set(known)
        self.fail_on = set(fail_on)
        self.duplicate = duplicate
        self.extra = list(extra)
        self.calls = []

    async def get(self, url, headers=None, params=None):
        self.calls.append((url, headers, params))
        slugs = [v for k, v in params if k == "slug"]
        if self.fail_on & set(slugs):
            raise RuntimeError("baglanti koptu")
        events = [_event(s) for s in slugs if s in self.known]
        if self.duplicate:
            events = events * 2
        return _FakeResponse(events + self.extra)


def _requested(client) -> list[str]:
    return [v for _, _, params in client.calls for k, v in params if k == "slug"]


def _config(**kw):
    from polybot.core.config import Config
    return Config(**kw)


async def test_discover_asks_for_aligned_current_and_next_two_windows(monkeypatch):
    """Slug epoch'u pencereye asagi yuvarlanir; simdiki + 2 sonraki istenir."""
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    client = _SlugClient()

    await discover(client, _config(assets=["btc"], horizons=[900, 300]))

    assert set(_requested(client)) == {
        f"btc-updown-15m-{ALIGNED_15M}",
        f"btc-updown-15m-{ALIGNED_15M + 900}",
        f"btc-updown-15m-{ALIGNED_15M + 1800}",
        f"btc-updown-5m-{ALIGNED_5M}",
        f"btc-updown-5m-{ALIGNED_5M + 300}",
        f"btc-updown-5m-{ALIGNED_5M + 600}",
    }


async def test_discover_covers_every_configured_asset(monkeypatch):
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    client = _SlugClient(known={
        f"btc-updown-5m-{ALIGNED_5M}", f"eth-updown-5m-{ALIGNED_5M}",
        f"sol-updown-5m-{ALIGNED_5M}", f"xrp-updown-5m-{ALIGNED_5M}",
    })

    markets = await discover(client, _config(horizons=[300]))

    assert sorted(m.asset for m in markets) == ["btc", "eth", "sol", "xrp"]
    assert all(m.horizon_s == 300 for m in markets)
    assert markets[0].range_start.timestamp() == ALIGNED_5M


async def test_discover_skips_slugs_that_do_not_exist(monkeypatch):
    """Her varligin her ufku acilmiyor; bos cevap hata degil."""
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    client = _SlugClient(known={f"btc-updown-15m-{ALIGNED_15M}"})

    markets = await discover(client, _config(assets=["btc"], horizons=[900, 300]))

    assert [m.slug for m in markets] == [f"btc-updown-15m-{ALIGNED_15M}"]


async def test_discover_survives_a_failing_request(monkeypatch):
    """Bir istek patlarsa digerlerinin sonucu kaybolmamali."""
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    btc = f"btc-updown-5m-{ALIGNED_5M}"
    eth = f"eth-updown-5m-{ALIGNED_5M}"
    client = _SlugClient(known={btc, eth}, fail_on={btc})

    markets = await discover(client, _config(assets=["btc", "eth"], horizons=[300]))

    assert [m.slug for m in markets] == [eth]


async def test_discover_dedupes_repeated_events(monkeypatch):
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    client = _SlugClient(known={f"btc-updown-5m-{ALIGNED_5M}"}, duplicate=True)

    markets = await discover(client, _config(assets=["btc"], horizons=[300]))

    assert len(markets) == 1


async def test_discover_ignores_events_it_did_not_ask_for(monkeypatch):
    """Istenmemis slug arsive girmemeli."""
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    client = _SlugClient(
        known={f"btc-updown-5m-{ALIGNED_5M}"},
        extra=[_event("doge-updown-5m-1789071600")],
    )

    markets = await discover(client, _config(assets=["btc"], horizons=[300]))

    assert [m.asset for m in markets] == ["btc"]


async def test_discover_ignores_unsupported_horizon(monkeypatch):
    """Slug semasinda yalnizca 5m/15m var; baska ufuk istek uretmemeli."""
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    client = _SlugClient()

    await discover(client, _config(assets=["btc"], horizons=[3600]))

    assert client.calls == []


async def test_discover_sends_browser_ua_and_explicit_limit(monkeypatch):
    """Canli API limit varsayilani 20; slug sayisi kadar limit yollanmazsa
    istenen slug'larin bir kismi sessizce dusuyor."""
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    client = _SlugClient()
    config = _config(assets=["btc"], horizons=[900, 300])

    await discover(client, config)

    for url, headers, params in client.calls:
        assert url == config.gamma_url
        assert headers["User-Agent"] == config.user_agent
        n_slugs = sum(1 for k, _ in params if k == "slug")
        limits = [int(v) for k, v in params if k == "limit"]
        assert limits and limits[0] >= n_slugs


async def test_discover_warns_when_an_asset_yields_nothing(monkeypatch, caplog):
    """Tek varlik listeden kaldirilirsa sessizce kaybolmamali."""
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    client = _SlugClient(known={f"btc-updown-5m-{ALIGNED_5M}"})

    with caplog.at_level(logging.WARNING, logger="polybot.feed.gamma"):
        markets = await discover(client, _config(assets=["btc", "eth"], horizons=[300]))

    assert [m.asset for m in markets] == ["btc"]
    said = [r.getMessage() for r in caplog.records]
    assert any(w.startswith("eth") and "hicbir market bulunamadi" in w for w in said)
    assert not any(w.startswith("btc") for w in said)
    assert not any("kesif dongusu hicbir market dondurmedi" in w for w in said)


async def test_discover_warns_when_the_whole_cycle_is_empty(monkeypatch, caplog):
    """Slug semasi degisirse her istek 200 + [] doner; toplayici calisiyor
    gorunurken hicbir sey arsivlemez. Bu sessiz kalmamali."""
    from polybot.feed.gamma import discover

    _freeze(monkeypatch, NOW)
    client = _SlugClient()

    with caplog.at_level(logging.WARNING, logger="polybot.feed.gamma"):
        markets = await discover(client, _config(assets=["btc"], horizons=[300]))

    assert markets == []
    said = " | ".join(r.getMessage() for r in caplog.records)
    assert "kesif dongusu hicbir market dondurmedi" in said
    assert "slug semasi" in said        # nedenini soylemeli


# --- OLCULMUS pencere ile VARSAYILMIS pencere ---------------------------

def _event_with_config(config) -> dict:
    """Verilen `cryptoMarketConfig` ile tek marketlik bir event."""
    inner = {
        "id": "m-twap",
        "clobTokenIds": json.dumps(["tok_up", "tok_down"]),
        "outcomes": json.dumps(["Up", "Down"]),
    }
    if config is not _ABSENT:
        inner["cryptoMarketConfig"] = config
    return {"slug": "btc-updown-15m-1789152300", "markets": [inner]}


_ABSENT = object()


def test_a_measured_window_is_marked_as_measured():
    m = market_from_event(_event_with_config({"twapLookbackSeconds": 120}))
    assert m.twap_window_s == 120
    assert m.twap_lookback_s == 120
    assert m.twap_window_reason == gamma.TWAP_MEASURED


def test_a_missing_config_names_its_own_reason():
    """UC AYRI GERCEKLIK tek `None`a iniyordu: konfig yok / tip yanlis /
    deger <= 0. Ucu de "pencere varsayildi" diye ayni sessiz sonuca
    varirken hangisi oldugunu soyleyen hicbir sey yoktu."""
    m = market_from_event(_event_with_config(_ABSENT))
    assert m.twap_lookback_s is None
    assert m.twap_window_reason == gamma.TWAP_NO_CONFIG


def test_a_config_without_the_field_is_loud_and_named(caplog):
    """Alan YENIDEN ADLANDIRILMIS olabilir: semanin degistigi anlamina
    gelir ve her market SESSIZCE W=60 ile fiyatlanirdi."""
    with caplog.at_level("WARNING", logger="polybot.feed.gamma"):
        m = market_from_event(_event_with_config({"someOtherField": 1}))
    assert m.twap_window_reason == gamma.TWAP_NO_FIELD
    assert caplog.records, "beklenmeyen sema degisikligi sessiz kalamaz"


def test_a_non_integer_window_is_loud_and_named(caplog):
    with caplog.at_level("WARNING", logger="polybot.feed.gamma"):
        m = market_from_event(_event_with_config({"twapLookbackSeconds": "60"}))
    assert m.twap_window_reason == gamma.TWAP_BAD_TYPE
    assert caplog.records


def test_a_non_positive_window_is_loud_and_named(caplog):
    """Fiyatlama varyansi pencereye BOLUYOR: 0 sessiz bir sifira bolme."""
    with caplog.at_level("WARNING", logger="polybot.feed.gamma"):
        m = market_from_event(_event_with_config({"twapLookbackSeconds": 0}))
    assert m.twap_window_reason == gamma.TWAP_NOT_POSITIVE
    assert caplog.records


def test_a_config_that_is_not_a_dict_is_loud_and_named(caplog):
    with caplog.at_level("WARNING", logger="polybot.feed.gamma"):
        m = market_from_event(_event_with_config("60"))
    assert m.twap_window_reason == gamma.TWAP_BAD_CONFIG
    assert caplog.records


def test_true_is_not_a_one_second_window():
    """bool int'tir; True'nun 1 saniyelik pencereye donusmesi engellenir."""
    m = market_from_event(_event_with_config({"twapLookbackSeconds": True}))
    assert m.twap_lookback_s is None
    assert m.twap_window_reason == gamma.TWAP_BAD_TYPE
