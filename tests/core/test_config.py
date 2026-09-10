# tests/core/test_config.py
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
