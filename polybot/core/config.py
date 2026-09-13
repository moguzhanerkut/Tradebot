"""Sistem ayarlari. Ortam degiskeniyle ezilebilir."""
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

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
    # Periyodik sonuc toplama turlari arasi bekleme (saniye).
    # `None` = TURET: bkz. `collector.resolve_interval_for`. Sabit bir
    # varsayilan yazmak, periyodu marketlerin ufkundan degil bu satirdan
    # gelen bir sihirli sayi yapardi.
    resolve_interval_s: float | None = None
    # Arayuz sunucusu toplayici sureci ICINDE calissin mi? DuckDB dosya kilidi
    # surec disi ve tekelcidir: canli arsivi okumanin baska yolu yok. Kapaliyken
    # toplayici hicbir sey degistirmeden eskisi gibi calisir.
    api_enabled: bool = False
    api_host: str = "127.0.0.1"   # asla 0.0.0.0 degil: pano disari acilmaz
    api_port: int = 8000


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "evet"}


def _env_port(name: str, default: int) -> int:
    """Port ortam degiskenini okur; bozuksa varsayilana DUSER, sessizce degil.

    Onceden duz `int(...)` idi: `POLYBOT_API_PORT=808O` gibi bir yazim hatasi
    `load_config()` icinde yakalanmamis bir `ValueError` atiyordu - ustelik
    logging kurulmadan once, yani ekranda yalnizca bir traceback ile. Sonuc,
    7/24 kosmasi gereken ARSIVCININ istege bagli ve varsayilan olarak KAPALI
    bir pano yuzunden hic baslamamasiydi. Arsivleme panoya feda edilmez.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        port = int(raw.strip())
    except ValueError:
        log.warning("%s gecersiz (%r): sayi degil, %d kullaniliyor",
                    name, raw, default)
        return default
    if not 1 <= port <= 65535:
        log.warning("%s araligin disinda (%d): 1-65535 olmali, %d kullaniliyor",
                    name, port, default)
        return default
    return port


def load_config() -> Config:
    """Ayarlari ortam degiskenlerini dikkate alarak yukler."""
    data_dir = Path(os.environ.get("POLYBOT_DATA_DIR", "data"))
    return Config(
        data_dir=data_dir,
        api_enabled=_env_flag("POLYBOT_API"),
        api_host=os.environ.get("POLYBOT_API_HOST", "127.0.0.1"),
        api_port=_env_port("POLYBOT_API_PORT", 8000),
    )
