# tests/feed/test_gamma.py
import json
from pathlib import Path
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


class _FakeResponse:
    def __init__(self, events):
        self._events = events

    def raise_for_status(self):
        return None

    def json(self):
        return self._events


class _FakeClient:
    """Sayfa sayfa event dondurur; istekleri kaydeder."""

    def __init__(self, pages):
        self._pages = list(pages)
        self.calls = []

    async def get(self, url, headers=None, params=None):
        self.calls.append((url, headers, params))
        return _FakeResponse(self._pages.pop(0) if self._pages else [])


async def test_discover_filters_by_config_assets_and_dedupes():
    """parse_slug her varligi kabul eder; suzme config.assets ile burada yapilir."""
    from polybot.core.config import load_config
    from polybot.feed.gamma import discover

    events = json.loads(FIX.read_text(encoding="utf-8"))
    # Ayni slug iki kez gelirse tek market olmali
    page0 = events + [events[0], {"slug": "swe2-nkp-odd-2026-09-13", "markets": [{}]}]
    client = _FakeClient([page0, []])
    config = load_config()

    markets = await discover(client, config)

    assets = [m.asset for m in markets]
    assert assets == ["xrp", "sol", "eth"]      # zec ve bnb config disi
    assert len(set(m.slug for m in markets)) == len(markets)
    assert len(client.calls) == 2               # bos sayfada durur
    assert client.calls[0][1]["User-Agent"] == config.user_agent


async def test_discover_survives_one_malformed_event():
    """Tek bozuk event tum kesif dongusunu oldurmemeli; Gorev 10 arsivi durur."""
    from polybot.core.config import load_config
    from polybot.feed.gamma import discover

    events = json.loads(FIX.read_text(encoding="utf-8"))
    bad = {
        "slug": "btc-updown-5m-1789154700000",       # milisaniye epoch
        "markets": [{"id": "bad", "clobTokenIds": '["a", "b"]',
                     "outcomes": '["Up", "Down"]'}],
    }
    client = _FakeClient([[bad] + events, []])

    markets = await discover(client, load_config())

    assert [m.asset for m in markets] == ["xrp", "sol", "eth"]
