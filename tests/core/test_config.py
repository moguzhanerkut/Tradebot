# tests/core/test_config.py
import logging

from polybot.core.config import load_config


def test_defaults_are_sane():
    c = load_config()
    assert "Mozilla/5.0" in c.user_agent          # Cloudflare 403 onlemi
    assert c.gamma_url.startswith("https://")
    assert c.rtds_ws_url.startswith("wss://")
    assert 900 in c.horizons                      # 15dk zorunlu
    assert "btc" in c.assets
    assert c.goodbyedpi_mode == "-2"              # -5 KULLANILMAZ


def test_env_overrides_data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("POLYBOT_DATA_DIR", str(tmp_path))
    assert load_config().data_dir == tmp_path


def test_api_port_env_override_is_honoured(monkeypatch):
    monkeypatch.setenv("POLYBOT_API_PORT", "9001")
    assert load_config().api_port == 9001


def test_a_malformed_api_port_does_not_kill_the_archiver(monkeypatch, caplog):
    """`int(...)` yakalanmamis bir ValueError atiyordu ve bu, logging
    kurulmadan ONCE oluyordu: 7/24 kosmasi gereken arsivci, istege bagli ve
    varsayilan olarak kapali bir pano yuzunden hic baslamiyordu."""
    monkeypatch.setenv("POLYBOT_API_PORT", "808O")     # harf O
    with caplog.at_level(logging.WARNING, logger="polybot.core.config"):
        config = load_config()

    assert config.api_port == 8000
    assert any("POLYBOT_API_PORT" in r.getMessage() for r in caplog.records),         "sessizce duselmemeli"


def test_an_out_of_range_api_port_falls_back(monkeypatch, caplog):
    monkeypatch.setenv("POLYBOT_API_PORT", "70000")
    with caplog.at_level(logging.WARNING, logger="polybot.core.config"):
        assert load_config().api_port == 8000
    assert caplog.records
