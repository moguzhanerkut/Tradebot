"""Sistem ayarlari. Ortam degiskeniyle ezilebilir."""
import os
from dataclasses import dataclass, field
from pathlib import Path

# Cloudflare 403 donmesin diye her HTTP isteginde bu UA gonderilir.
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"
)


@dataclass(frozen=True)
class Config:
    user_agent: str = BROWSER_UA
    gamma_url: str = "https://gamma-api.polymarket.com/events"
    clob_rest_url: str = "https://clob.polymarket.com"
    clob_ws_url: str = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
    rtds_ws_url: str = "wss://ws-live-data.polymarket.com"
    assets: list[str] = field(default_factory=lambda: ["btc", "eth", "sol", "xrp"])
    horizons: list[int] = field(default_factory=lambda: [900, 300])
    data_dir: Path = Path("data")
    # Defter arsivleme kadansi. Sicak yolda her mesajda yazmak canli olcumde
    # saniyede ~25.000 satir demekti; arsivleme bu sabit kadansta yapilir.
    book_sample_hz: float = 1.0
    goodbyedpi_mode: str = "-2"   # mod -5 kullanilmaz


def load_config() -> Config:
    """Ayarlari ortam degiskenlerini dikkate alarak yukler."""
    data_dir = Path(os.environ.get("POLYBOT_DATA_DIR", "data"))
    return Config(data_dir=data_dir)
