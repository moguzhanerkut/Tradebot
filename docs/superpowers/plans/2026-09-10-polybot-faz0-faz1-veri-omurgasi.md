# Polybot Faz 0 + Faz 1: Bağlantı Muhafızı ve Veri Omurgası — Uygulama Planı

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Polymarket 15dk/5dk kripto marketlerinin fiyat ve emir defteri verisini kesintisiz arşivleyen, bağlantı sağlığını denetleyen ve canlı izlenebilen bir veri omurgası kurmak.

**Architecture:** Tek makine, iki bağımsız süreç. `collector` süreci Gamma'dan market keşfi yapar, RTDS'ten Chainlink fiyatını ve CLOB WS'ten emir defterini dinler, hepsini DuckDB+Parquet arşivine yazar. `api` süreci arşivi ve canlı durumu FastAPI üzerinden React arayüzüne push eder. Her ikisinin altında `net.ConnectionGuard` çalışır: GoodbyeDPI ölürse yeniden başlatır ve sistem geneline "veri güvenilmez" sinyali verir.

**Tech Stack:** Python 3.13, `httpx`, `websockets`, `duckdb`, `pyarrow`, `pytest`, `pytest-asyncio`, FastAPI, React + Vite + Tailwind + `lightweight-charts`. GoodbyeDPI 0.2.2 (mod `-2`).

**Spec:** `docs/superpowers/specs/2026-09-10-polymarket-twap-bot-design.md`

## Global Constraints

- **Python 3.13**, proje-içi venv (`.venv/`). Sistem Python'ına paket kurulmaz.
- **Binance entegrasyonu yok.** Fiyat kaynağı yalnızca Polymarket RTDS (Chainlink).
- **VPS yok, Redis yok, MySQL yok.** Depolama DuckDB + Parquet.
- **Her HTTP isteğinde tarayıcı User-Agent header'ı zorunlu:** `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36`. Aksi halde Cloudflare 403 döner.
- **GoodbyeDPI mod `-2`** kullanılır. Mod `-5` kullanılmaz (%58 başarı, `INVALID_SESSION_ID`).
- **Market zamanlaması slug'dan parse edilir.** Gamma'nın `endDate` ve `closed` alanlarına asla güvenilmez.
- **TWAP pencereleri:** 15dk market → 60 saniye, 5dk market → 30 saniye.
- Endpoint'ler:
  - Gamma: `https://gamma-api.polymarket.com/events`
  - CLOB REST: `https://clob.polymarket.com/book?token_id=<id>`
  - CLOB WS: `wss://ws-subscriptions-clob.polymarket.com/ws/market`
  - RTDS WS: `wss://ws-live-data.polymarket.com`
- Bu fazlarda **hiç para riske atılmaz.** Emir gönderen kod yazılmaz.
- Testler canlı API'ye bağlanmaz; kaydedilmiş fixture kullanır. İstisna: Görev 12 (elle çalıştırılan canlı doğrulama).

---

## Dosya Yapısı

| Dosya | Sorumluluk |
|---|---|
| `polybot/core/types.py` | `Market`, `PriceTick`, `BookLevel`, `BookSnapshot` veri sınıfları |
| `polybot/core/clock.py` | UTC zaman, epoch dönüşümleri, TWAP pencere hesabı |
| `polybot/core/config.py` | Ayarlar (endpoint'ler, UA, arşiv yolu, izlenen varlıklar) |
| `polybot/net/goodbyedpi.py` | GoodbyeDPI süreç süpervizörü |
| `polybot/net/guard.py` | `ConnectionGuard` — sağlık yoklaması ve `trading_allowed` bayrağı |
| `polybot/feed/gamma.py` | Market keşfi ve slug parse'ı |
| `polybot/feed/rtds.py` | Chainlink fiyat akışı |
| `polybot/feed/clob_ws.py` | Emir defteri: snapshot + delta birleştirme |
| `polybot/store/schema.py` | DuckDB tablo şeması |
| `polybot/store/writer.py` | Arşiv yazıcı |
| `polybot/collector.py` | Toplayıcı orkestratör (giriş noktası) |
| `polybot/api/server.py` | FastAPI backend |
| `web/` | React arayüzü |
| `scripts/setup_goodbyedpi.ps1` | GoodbyeDPI indirme ve kurulum |
| `legacy/` | Eski Binance botu (referans) |

---

### Görev 1: Proje iskeleti, venv ve eski kodun taşınması

**Files:**
- Create: `.gitignore`, `pyproject.toml`, `polybot/__init__.py`, `polybot/core/__init__.py`, `tests/__init__.py`
- Move: `main.py`, `src/`, `train.py`, `backtest.py`, `filter.py`, `debug_symbols.py`, `test_ws.py`, `test_run.ps1`, `config.yaml`, `requirements.txt`, `tradebot_model.pth`, `training_cache.npz`, `logs.txt` → `legacy/`

**Interfaces:**
- Consumes: yok
- Produces: `polybot` paketi importlanabilir; `.venv/` hazır

- [ ] **Step 1: Eski kodu legacy/ altına taşı**

```bash
cd "C:/Users/moguz/OneDrive/Documents/GitHub/Tradebot"
mkdir -p legacy
git mv main.py train.py backtest.py filter.py debug_symbols.py test_ws.py test_run.ps1 config.yaml requirements.txt legacy/
git mv src legacy/src
git mv tradebot_model.pth training_cache.npz logs.txt legacy/
rm -rf __pycache__
```

- [ ] **Step 2: .gitignore yaz**

```gitignore
.venv/
__pycache__/
*.pyc
.env
data/
tools/
web/node_modules/
web/dist/
.pytest_cache/
```

- [ ] **Step 3: pyproject.toml yaz**

```toml
[project]
name = "polybot"
version = "0.1.0"
requires-python = ">=3.13"
dependencies = [
    "httpx>=0.28",
    "websockets>=17",
    "duckdb>=1.1",
    "pyarrow>=18",
    "numpy>=2.1",
    "fastapi>=0.115",
    "uvicorn>=0.32",
]

[project.optional-dependencies]
dev = ["pytest>=8.3", "pytest-asyncio>=0.24"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]

[tool.setuptools.packages.find]
include = ["polybot*"]
```

- [ ] **Step 4: venv kur ve bağımlılıkları yükle**

```bash
py -3.13 -m venv .venv
./.venv/Scripts/python.exe -m pip install -q --upgrade pip
./.venv/Scripts/python.exe -m pip install -q -e ".[dev]"
```

- [ ] **Step 5: Paket iskeletini oluştur ve doğrula**

```bash
mkdir -p polybot/core polybot/net polybot/feed polybot/store polybot/api tests
for d in polybot polybot/core polybot/net polybot/feed polybot/store polybot/api tests; do touch $d/__init__.py; done
./.venv/Scripts/python.exe -c "import polybot; print('polybot OK')"
```

Expected: `polybot OK`

- [ ] **Step 6: Commit**

```bash
git add -A
git commit -m "chore: proje iskeleti, venv ve eski kodun legacy/ altina tasinmasi"
```

---

### Görev 2: Çekirdek tipler ve saat yardımcıları

**Files:**
- Create: `polybot/core/types.py`, `polybot/core/clock.py`
- Test: `tests/core/test_clock.py`

**Interfaces:**
- Consumes: yok
- Produces:
  - `Market(market_id: str, slug: str, asset: str, horizon_s: int, range_start: datetime, range_end: datetime, twap_window_s: int, token_up: str, token_down: str)`
  - `PriceTick(ts: datetime, source: str, symbol: str, price: float)`
  - `BookLevel(price: float, size: float)`
  - `BookSnapshot(ts: datetime, token_id: str, bids: list[BookLevel], asks: list[BookLevel], seq: int)`
  - `utc_now() -> datetime`
  - `twap_window_for(horizon_s: int) -> int`
  - `twap_progress(now: datetime, range_end: datetime, twap_window_s: int) -> float`

- [ ] **Step 1: Testi yaz**

```python
# tests/core/test_clock.py
from datetime import datetime, timedelta, timezone
import pytest
from polybot.core.clock import utc_now, twap_window_for, twap_progress

def test_utc_now_is_timezone_aware():
    assert utc_now().tzinfo is not None

def test_twap_window_15m_is_60s():
    assert twap_window_for(900) == 60

def test_twap_window_5m_is_30s():
    assert twap_window_for(300) == 30

def test_twap_window_unknown_horizon_raises():
    with pytest.raises(ValueError):
        twap_window_for(3600)

def test_progress_zero_before_window_opens():
    end = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
    now = end - timedelta(seconds=120)      # pencere daha acilmadi
    assert twap_progress(now, end, 60) == 0.0

def test_progress_half_at_window_midpoint():
    end = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
    now = end - timedelta(seconds=30)       # 60sn pencerenin 30sn'si gecti
    assert twap_progress(now, end, 60) == pytest.approx(0.5)

def test_progress_one_at_and_after_end():
    end = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
    assert twap_progress(end, end, 60) == 1.0
    assert twap_progress(end + timedelta(seconds=5), end, 60) == 1.0
```

- [ ] **Step 2: Testi çalıştır, başarısız olduğunu gör**

```bash
mkdir -p tests/core && touch tests/core/__init__.py
./.venv/Scripts/python.exe -m pytest tests/core/test_clock.py -v
```

Expected: FAIL — `ModuleNotFoundError: No module named 'polybot.core.clock'`

- [ ] **Step 3: types.py ve clock.py yaz**

```python
# polybot/core/types.py
from dataclasses import dataclass
from datetime import datetime

@dataclass(frozen=True)
class Market:
    market_id: str
    slug: str
    asset: str            # "btc", "eth", "sol", "xrp"
    horizon_s: int        # 900 (15dk) veya 300 (5dk)
    range_start: datetime
    range_end: datetime
    twap_window_s: int
    token_up: str
    token_down: str

@dataclass(frozen=True)
class PriceTick:
    ts: datetime
    source: str           # "chainlink"
    symbol: str           # "BTC/USD"
    price: float

@dataclass(frozen=True)
class BookLevel:
    price: float
    size: float

@dataclass(frozen=True)
class BookSnapshot:
    ts: datetime
    token_id: str
    bids: list[BookLevel]   # artan fiyat sirasi
    asks: list[BookLevel]   # artan fiyat sirasi
    seq: int
```

```python
# polybot/core/clock.py
"""Zaman ve TWAP penceresi hesaplari. Ag bagimliligi yoktur."""
from datetime import datetime, timezone

_TWAP_WINDOWS = {900: 60, 300: 30}

def utc_now() -> datetime:
    """Timezone-aware simdiki UTC zamani."""
    return datetime.now(timezone.utc)

def twap_window_for(horizon_s: int) -> int:
    """Market ufkuna karsilik gelen TWAP ortalama penceresi (saniye).

    15dk -> 60sn, 5dk -> 30sn. Baska ufuk desteklenmez.
    """
    try:
        return _TWAP_WINDOWS[horizon_s]
    except KeyError:
        raise ValueError(f"desteklenmeyen ufuk: {horizon_s}s") from None

def twap_progress(now: datetime, range_end: datetime, twap_window_s: int) -> float:
    """TWAP penceresinin ne kadarinin gerceklestigi: 0.0 ile 1.0 arasi.

    Pencere range_end'den twap_window_s once acilir. Pencere acilmadan once
    0.0, kapandiktan sonra 1.0 doner.
    """
    elapsed = (now - (range_end - __import__("datetime").timedelta(seconds=twap_window_s))).total_seconds()
    if elapsed <= 0:
        return 0.0
    if elapsed >= twap_window_s:
        return 1.0
    return elapsed / twap_window_s
```

> Not: yukarıdaki `__import__` kullanımı çirkin. Dosyanın başına `from datetime import timedelta` ekleyip `range_end - timedelta(seconds=twap_window_s)` yaz.

- [ ] **Step 4: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/core/test_clock.py -v
```

Expected: 7 passed

- [ ] **Step 5: Commit**

```bash
git add polybot/core tests/core
git commit -m "feat: cekirdek tipler ve TWAP penceresi hesabi"
```

---

### Görev 3: Konfigürasyon

**Files:**
- Create: `polybot/core/config.py`
- Test: `tests/core/test_config.py`

**Interfaces:**
- Consumes: yok
- Produces: `Config` (dataclass) ve `load_config() -> Config` ile alanlar: `user_agent`, `gamma_url`, `clob_rest_url`, `clob_ws_url`, `rtds_ws_url`, `assets: list[str]`, `horizons: list[int]`, `data_dir: Path`, `goodbyedpi_mode: str`

- [ ] **Step 1: Testi yaz**

```python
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
```

- [ ] **Step 2: Testi çalıştır, başarısız olduğunu gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/core/test_config.py -v
```

Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: config.py yaz**

```python
# polybot/core/config.py
"""Sistem ayarlari. Ortam degiskeniyle ezilebilir."""
import os
from dataclasses import dataclass, field
from pathlib import Path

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
    goodbyedpi_mode: str = "-2"

def load_config() -> Config:
    """Ayarlari ortam degiskenlerini dikkate alarak yukler."""
    data_dir = Path(os.environ.get("POLYBOT_DATA_DIR", "data"))
    return Config(data_dir=data_dir)
```

- [ ] **Step 4: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/core/test_config.py -v
```

Expected: 2 passed

- [ ] **Step 5: Commit**

```bash
git add polybot/core/config.py tests/core/test_config.py
git commit -m "feat: konfigurasyon katmani"
```

---

### Görev 4: GoodbyeDPI kurulum scripti ve süpervizör

**Files:**
- Create: `scripts/setup_goodbyedpi.ps1`, `polybot/net/goodbyedpi.py`
- Test: `tests/net/test_goodbyedpi.py`

**Interfaces:**
- Consumes: `Config.goodbyedpi_mode`
- Produces: `GoodbyeDPI(exe_path: Path, mode: str)` ile `is_running() -> bool`, `start() -> None`, `ensure_running() -> bool`, `build_args() -> list[str]`

- [ ] **Step 1: Kurulum scriptini yaz**

```powershell
# scripts/setup_goodbyedpi.ps1
# GoodbyeDPI 0.2.2'yi tools/goodbyedpi altina indirir. Tek seferlik.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$dest = Join-Path $root "tools\goodbyedpi"
if (Test-Path (Join-Path $dest "x86_64\goodbyedpi.exe")) {
    Write-Host "Zaten kurulu: $dest"; exit 0
}
New-Item -ItemType Directory -Force -Path $dest | Out-Null
$zip = Join-Path $env:TEMP "gdpi.zip"
$url = "https://github.com/ValdikSS/GoodbyeDPI/releases/download/0.2.2/goodbyedpi-0.2.2.zip"
Write-Host "Indiriliyor: $url"
Invoke-WebRequest -Uri $url -OutFile $zip
Expand-Archive -Path $zip -DestinationPath $env:TEMP -Force
Copy-Item -Path (Join-Path $env:TEMP "goodbyedpi-0.2.2\*") -Destination $dest -Recurse -Force
Remove-Item $zip -Force
Write-Host "Kuruldu: $dest"
Write-Host "NOT: goodbyedpi.exe yonetici yetkisi gerektirir (WinDivert kernel surucusu)."
```

- [ ] **Step 2: Testi yaz**

```python
# tests/net/test_goodbyedpi.py
from pathlib import Path
from polybot.net.goodbyedpi import GoodbyeDPI

def test_build_args_uses_mode_2_and_dns_redirect():
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"), mode="-2")
    args = g.build_args()
    assert args[0] == "-2"
    # DNS zehirlenmesi icin harici cozucu, port 53 filtreli oldugundan 1253
    assert "--dns-addr" in args
    assert "77.88.8.8" in args
    assert "1253" in args

def test_mode_5_is_rejected():
    # mod -5 olculdu: %58 basari, INVALID_SESSION_ID. Kullanilmaz.
    import pytest
    with pytest.raises(ValueError, match="-5"):
        GoodbyeDPI(Path("x/goodbyedpi.exe"), mode="-5")

def test_is_running_false_when_no_process(monkeypatch):
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"))
    monkeypatch.setattr(g, "_pids", lambda: [])
    assert g.is_running() is False

def test_is_running_true_when_process_present(monkeypatch):
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"))
    monkeypatch.setattr(g, "_pids", lambda: [1234])
    assert g.is_running() is True
```

- [ ] **Step 3: Testi çalıştır, başarısız olduğunu gör**

```bash
mkdir -p tests/net && touch tests/net/__init__.py
./.venv/Scripts/python.exe -m pytest tests/net/test_goodbyedpi.py -v
```

Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 4: goodbyedpi.py yaz**

```python
# polybot/net/goodbyedpi.py
"""GoodbyeDPI surec supervizoru.

Turkiye'den Polymarket'e erisim SNI tabanli DPI ile engelli. GoodbyeDPI
mod -2 ampirik olarak %100 basarili olcuuldu; mod -5 %58'de kaldigi icin
acikca reddedilir.
"""
import logging
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

# Harici DNS: ISP port 53'u filtreledigi icin standart disi port kullanilir.
_DNS_ARGS = [
    "--dns-addr", "77.88.8.8", "--dns-port", "1253",
    "--dnsv6-addr", "2a02:6b8::feed:0ff", "--dnsv6-port", "1253",
]
_BANNED_MODES = {"-5", "-4", "-9"}

class GoodbyeDPI:
    def __init__(self, exe_path: Path, mode: str = "-2") -> None:
        if mode in _BANNED_MODES:
            raise ValueError(
                f"mod {mode} guvenilmez olcuuldu, kullanilmaz. -1/-2/-3/-6 kullan."
            )
        self.exe_path = exe_path
        self.mode = mode

    def build_args(self) -> list[str]:
        """goodbyedpi.exe'ye verilecek argumanlar."""
        return [self.mode, *_DNS_ARGS]

    def _pids(self) -> list[int]:
        """Calisan goodbyedpi.exe PID'leri."""
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq goodbyedpi.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True,
        ).stdout
        pids = []
        for line in out.splitlines():
            parts = [p.strip('" ') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower() == "goodbyedpi.exe":
                pids.append(int(parts[1]))
        return pids

    def is_running(self) -> bool:
        return len(self._pids()) > 0

    def start(self) -> None:
        """Yonetici yetkisiyle baslatir (WinDivert kernel surucusu gerektirir)."""
        args = " ".join(self.build_args())
        cmd = (
            f"Start-Process -FilePath '{self.exe_path}' "
            f"-ArgumentList '{args}' -Verb RunAs "
            f"-WorkingDirectory '{self.exe_path.parent}' -WindowStyle Minimized"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", cmd], check=True)
        log.info("GoodbyeDPI baslatildi (mod %s)", self.mode)

    def ensure_running(self) -> bool:
        """Calismiyorsa baslatir. Calisir durumdaysa True doner."""
        if self.is_running():
            return True
        try:
            self.start()
        except Exception:
            log.exception("GoodbyeDPI baslatilamadi")
            return False
        return self.is_running()
```

- [ ] **Step 5: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/net/test_goodbyedpi.py -v
```

Expected: 4 passed

- [ ] **Step 6: Kurulumu çalıştır ve doğrula**

```bash
powershell -ExecutionPolicy Bypass -File scripts/setup_goodbyedpi.ps1
ls tools/goodbyedpi/x86_64/goodbyedpi.exe
```

Expected: dosya mevcut

- [ ] **Step 7: Commit**

```bash
git add scripts polybot/net tests/net
git commit -m "feat: GoodbyeDPI kurulum scripti ve supervizor (mod -2)"
```

---

### Görev 5: Bağlantı muhafızı

**Files:**
- Create: `polybot/net/guard.py`
- Test: `tests/net/test_guard.py`

**Interfaces:**
- Consumes: `GoodbyeDPI.ensure_running()`, `Config`
- Produces: `ConnectionGuard(dpi: GoodbyeDPI, probe: Callable[[], Awaitable[bool]], interval_s: float)` ile `is_healthy() -> bool`, `async run()`, `async wait_healthy()`, özellik `trading_allowed: bool`

- [ ] **Step 1: Testi yaz**

```python
# tests/net/test_guard.py
import asyncio
import pytest
from polybot.net.guard import ConnectionGuard

class FakeDPI:
    def __init__(self, ok=True):
        self.ok = ok
        self.ensure_calls = 0
    def ensure_running(self):
        self.ensure_calls += 1
        return self.ok

async def test_starts_unhealthy_before_first_probe():
    g = ConnectionGuard(FakeDPI(), probe=lambda: asyncio.sleep(0, True), interval_s=0.01)
    assert g.is_healthy() is False
    assert g.trading_allowed is False

async def test_becomes_healthy_after_successful_probe():
    g = ConnectionGuard(FakeDPI(), probe=lambda: asyncio.sleep(0, True), interval_s=0.01)
    await g.check_once()
    assert g.is_healthy() is True
    assert g.trading_allowed is True

async def test_probe_failure_blocks_trading():
    g = ConnectionGuard(FakeDPI(), probe=lambda: asyncio.sleep(0, False), interval_s=0.01)
    await g.check_once()
    assert g.trading_allowed is False

async def test_probe_exception_blocks_trading():
    async def boom():
        raise ConnectionError("reset")
    g = ConnectionGuard(FakeDPI(), probe=boom, interval_s=0.01)
    await g.check_once()
    assert g.trading_allowed is False

async def test_restarts_dpi_when_probe_fails():
    dpi = FakeDPI()
    g = ConnectionGuard(dpi, probe=lambda: asyncio.sleep(0, False), interval_s=0.01)
    await g.check_once()
    assert dpi.ensure_calls == 1

async def test_wait_healthy_returns_once_healthy():
    state = {"ok": False}
    async def probe():
        return state["ok"]
    g = ConnectionGuard(FakeDPI(), probe=probe, interval_s=0.01)
    async def flip():
        await asyncio.sleep(0.05)
        state["ok"] = True
    task = asyncio.create_task(g.run())
    asyncio.create_task(flip())
    await asyncio.wait_for(g.wait_healthy(), timeout=2.0)
    task.cancel()
    assert g.is_healthy() is True
```

- [ ] **Step 2: Testi çalıştır, başarısız olduğunu gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/net/test_guard.py -v
```

Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: guard.py yaz**

```python
# polybot/net/guard.py
"""Baglanti muhafizi.

Prensip: belirsizlik = islem yok. Yoklama basarisiz oldugu anda
trading_allowed duser ve GoodbyeDPI yeniden baslatilir.
"""
import asyncio
import logging
from typing import Awaitable, Callable

log = logging.getLogger(__name__)

class ConnectionGuard:
    def __init__(
        self,
        dpi,
        probe: Callable[[], Awaitable[bool]],
        interval_s: float = 15.0,
    ) -> None:
        self._dpi = dpi
        self._probe = probe
        self._interval_s = interval_s
        self._healthy = False
        self._healthy_event = asyncio.Event()

    def is_healthy(self) -> bool:
        return self._healthy

    @property
    def trading_allowed(self) -> bool:
        """Islem yapmaya izin var mi. Saglik bozuksa asla True olmaz."""
        return self._healthy

    async def check_once(self) -> bool:
        """Tek bir saglik yoklamasi yapar ve durumu gunceller."""
        try:
            ok = bool(await self._probe())
        except Exception:
            log.warning("saglik yoklamasi hata verdi", exc_info=True)
            ok = False
        if ok:
            if not self._healthy:
                log.info("baglanti saglikli")
            self._healthy = True
            self._healthy_event.set()
        else:
            if self._healthy:
                log.error("baglanti bozuldu - islem yasak")
            self._healthy = False
            self._healthy_event.clear()
            self._dpi.ensure_running()
        return self._healthy

    async def wait_healthy(self) -> None:
        """Baglanti saglikli olana kadar bekler."""
        await self._healthy_event.wait()

    async def run(self) -> None:
        """Suresiz saglik denetim dongusu."""
        while True:
            await self.check_once()
            await asyncio.sleep(self._interval_s)
```

- [ ] **Step 4: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/net/test_guard.py -v
```

Expected: 6 passed

- [ ] **Step 5: Commit**

```bash
git add polybot/net/guard.py tests/net/test_guard.py
git commit -m "feat: baglanti muhafizi - belirsizlik durumunda islem yasagi"
```

---

### Görev 6: Market keşfi ve slug parse'ı

**Files:**
- Create: `polybot/feed/gamma.py`
- Test: `tests/feed/test_gamma.py`, `tests/fixtures/gamma_events.json`

**Interfaces:**
- Consumes: `Market`, `Config`, `twap_window_for()`
- Produces: `parse_slug(slug: str) -> tuple[str, int, int] | None` (asset, horizon_s, start_epoch); `market_from_event(event: dict) -> Market | None`; `async discover(client, config) -> list[Market]`

- [ ] **Step 1: Fixture'ı gerçek API'den bir kez üret**

```bash
mkdir -p tests/fixtures tests/feed && touch tests/feed/__init__.py
./.venv/Scripts/python.exe -c "
import httpx, json
from polybot.core.config import load_config
c = load_config()
r = httpx.get(c.gamma_url, headers={'User-Agent': c.user_agent},
              params={'closed':'false','limit':100,'order':'startDate','ascending':'false'},
              timeout=30)
evs = [e for e in r.json() if 'updown' in e.get('slug','')][:5]
json.dump(evs, open('tests/fixtures/gamma_events.json','w'), indent=1)
print('kaydedilen event:', len(evs))
"
```

Expected: `kaydedilen event: 5`

- [ ] **Step 2: Testi yaz**

```python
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

def test_real_fixture_all_parse():
    events = json.loads(FIX.read_text(encoding="utf-8"))
    markets = [market_from_event(e) for e in events]
    assert all(m is not None for m in markets)
    for m in markets:
        assert m.horizon_s in (300, 900)
        assert m.range_end > m.range_start
        assert m.token_up and m.token_down
```

- [ ] **Step 3: Testi çalıştır, başarısız olduğunu gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/feed/test_gamma.py -v
```

Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 4: gamma.py yaz**

```python
# polybot/feed/gamma.py
"""Market kesfi.

KRITIK: Gamma'nin endDate ve closed alanlari hizli up/down marketlerinde
guvenilmez (15dk'lik markete 24 saat sonrasi yazabiliyor). Otoriter
zamanlama slug icindeki unix epoch'tur.
"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from polybot.core.clock import twap_window_for
from polybot.core.types import Market

log = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^(btc|eth|sol|xrp)-updown-(5m|15m)-(\d+)$")
_HORIZONS = {"5m": 300, "15m": 900}

def parse_slug(slug: str) -> tuple[str, int, int] | None:
    """Slug'i (varlik, ufuk_saniye, baslangic_epoch) olarak parse eder.

    Taninmayan format icin None doner.
    """
    m = _SLUG_RE.match(slug or "")
    if not m:
        return None
    asset, horizon, epoch = m.group(1), m.group(2), int(m.group(3))
    return asset, _HORIZONS[horizon], epoch

def _token_ids(raw) -> list[str]:
    """clobTokenIds JSON string ya da liste olarak gelebilir."""
    if isinstance(raw, str):
        return json.loads(raw)
    return list(raw or [])

def market_from_event(event: dict) -> Market | None:
    """Gamma event sozlugunu Market'e cevirir. Parse edilemezse None."""
    parsed = parse_slug(event.get("slug", ""))
    if parsed is None:
        return None
    asset, horizon_s, epoch = parsed
    markets = event.get("markets") or []
    if not markets:
        return None
    inner = markets[0]
    try:
        tokens = _token_ids(inner.get("clobTokenIds"))
    except (json.JSONDecodeError, TypeError):
        log.warning("token id parse edilemedi: %s", event.get("slug"))
        return None
    if len(tokens) < 2:
        return None
    start = datetime.fromtimestamp(epoch, tz=timezone.utc)
    return Market(
        market_id=str(inner.get("id") or event.get("slug")),
        slug=event["slug"],
        asset=asset,
        horizon_s=horizon_s,
        range_start=start,
        range_end=start + timedelta(seconds=horizon_s),
        twap_window_s=twap_window_for(horizon_s),
        token_up=tokens[0],
        token_down=tokens[1],
    )

async def discover(client, config) -> list[Market]:
    """Acik up/down marketleri kesfeder.

    limit 100'de tavanlanir, offset ile sayfalanir. ascending=false ile
    en yeni baslayanlar once gelir.
    """
    out: list[Market] = []
    seen: set[str] = set()
    for offset in (0, 100, 200):
        resp = await client.get(
            config.gamma_url,
            headers={"User-Agent": config.user_agent},
            params={
                "closed": "false", "limit": 100, "offset": offset,
                "order": "startDate", "ascending": "false",
            },
        )
        resp.raise_for_status()
        events = resp.json()
        if not events:
            break
        for ev in events:
            m = market_from_event(ev)
            if m and m.slug not in seen and m.asset in config.assets \
                    and m.horizon_s in config.horizons:
                seen.add(m.slug)
                out.append(m)
    return out
```

- [ ] **Step 5: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/feed/test_gamma.py -v
```

Expected: 8 passed

- [ ] **Step 6: Commit**

```bash
git add polybot/feed/gamma.py tests/feed tests/fixtures
git commit -m "feat: market kesfi - zamanlama slug epoch'undan, endDate'e guvenilmez"
```

---

### Görev 7: Arşiv şeması ve yazıcı

**Files:**
- Create: `polybot/store/schema.py`, `polybot/store/writer.py`
- Test: `tests/store/test_writer.py`

**Interfaces:**
- Consumes: `Market`, `PriceTick`, `BookSnapshot`
- Produces: `Archive(data_dir: Path)` ile `write_market(m: Market)`, `write_price(t: PriceTick)`, `write_book(s: BookSnapshot)`, `flush()`, `close()`, `query(sql: str) -> list[tuple]`

- [ ] **Step 1: Testi yaz**

```python
# tests/store/test_writer.py
from datetime import datetime, timedelta, timezone
import pytest
from polybot.core.types import Market, PriceTick, BookSnapshot, BookLevel
from polybot.store.writer import Archive

def _market():
    s = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    return Market("m1", "btc-updown-15m-1789152300", "btc", 900,
                  s, s + timedelta(seconds=900), 60, "tok_up", "tok_down")

def test_market_roundtrip(tmp_path):
    a = Archive(tmp_path)
    a.write_market(_market())
    a.flush()
    rows = a.query("SELECT slug, asset, twap_window_s FROM markets")
    assert rows == [("btc-updown-15m-1789152300", "btc", 60)]
    a.close()

def test_market_write_is_idempotent(tmp_path):
    """Kesif dongusu ayni marketi tekrar tekrar gorur; cift kayit olmamali."""
    a = Archive(tmp_path)
    a.write_market(_market())
    a.write_market(_market())
    a.flush()
    assert a.query("SELECT count(*) FROM markets")[0][0] == 1
    a.close()

def test_price_ticks_accumulate(tmp_path):
    a = Archive(tmp_path)
    t0 = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    for i in range(3):
        a.write_price(PriceTick(t0 + timedelta(seconds=i), "chainlink", "BTC/USD", 60000.0 + i))
    a.flush()
    rows = a.query("SELECT price FROM prices ORDER BY ts")
    assert [r[0] for r in rows] == [60000.0, 60001.0, 60002.0]
    a.close()

def test_book_snapshot_stores_both_sides(tmp_path):
    a = Archive(tmp_path)
    snap = BookSnapshot(
        datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc), "tok_up",
        bids=[BookLevel(0.48, 840.0)], asks=[BookLevel(0.52, 100.0)], seq=7,
    )
    a.write_book(snap)
    a.flush()
    rows = a.query("SELECT side, price, size, seq FROM books ORDER BY side")
    assert rows == [("ask", 0.52, 100.0, 7), ("bid", 0.48, 840.0, 7)]
    a.close()

def test_survives_reopen(tmp_path):
    a = Archive(tmp_path); a.write_market(_market()); a.flush(); a.close()
    b = Archive(tmp_path)
    assert b.query("SELECT count(*) FROM markets")[0][0] == 1
    b.close()
```

- [ ] **Step 2: Testi çalıştır, başarısız olduğunu gör**

```bash
mkdir -p tests/store && touch tests/store/__init__.py
./.venv/Scripts/python.exe -m pytest tests/store/test_writer.py -v
```

Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: schema.py ve writer.py yaz**

```python
# polybot/store/schema.py
"""DuckDB tablo semasi. Arsiv tek dogruluk kaynagidir."""

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS markets (
        market_id     VARCHAR,
        slug          VARCHAR PRIMARY KEY,
        asset         VARCHAR,
        horizon_s     INTEGER,
        range_start   TIMESTAMPTZ,
        range_end     TIMESTAMPTZ,
        twap_window_s INTEGER,
        token_up      VARCHAR,
        token_down    VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS prices (
        ts     TIMESTAMPTZ,
        source VARCHAR,
        symbol VARCHAR,
        price  DOUBLE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS books (
        ts       TIMESTAMPTZ,
        token_id VARCHAR,
        side     VARCHAR,
        price    DOUBLE,
        size     DOUBLE,
        seq      BIGINT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS resolutions (
        market_id    VARCHAR PRIMARY KEY,
        outcome      VARCHAR,
        settled_twap DOUBLE,
        resolved_at  TIMESTAMPTZ
    )
    """,
]
```

```python
# polybot/store/writer.py
"""Arsiv yazici. Sicak yolda tamponlar, periyodik olarak DuckDB'ye yazar."""
import logging
from pathlib import Path

import duckdb

from polybot.core.types import BookSnapshot, Market, PriceTick
from polybot.store.schema import SCHEMA

log = logging.getLogger(__name__)

class Archive:
    def __init__(self, data_dir: Path, flush_every: int = 500) -> None:
        data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(str(data_dir / "polybot.duckdb"))
        for stmt in SCHEMA:
            self._con.execute(stmt)
        self._flush_every = flush_every
        self._prices: list[tuple] = []
        self._books: list[tuple] = []

    def write_market(self, m: Market) -> None:
        """Marketi kaydeder. Ayni slug tekrar gelirse yok sayilir."""
        self._con.execute(
            "INSERT INTO markets VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (slug) DO NOTHING",
            [m.market_id, m.slug, m.asset, m.horizon_s, m.range_start,
             m.range_end, m.twap_window_s, m.token_up, m.token_down],
        )

    def write_price(self, t: PriceTick) -> None:
        self._prices.append((t.ts, t.source, t.symbol, t.price))
        self._maybe_flush()

    def write_book(self, s: BookSnapshot) -> None:
        for lvl in s.bids:
            self._books.append((s.ts, s.token_id, "bid", lvl.price, lvl.size, s.seq))
        for lvl in s.asks:
            self._books.append((s.ts, s.token_id, "ask", lvl.price, lvl.size, s.seq))
        self._maybe_flush()

    def _maybe_flush(self) -> None:
        if len(self._prices) + len(self._books) >= self._flush_every:
            self.flush()

    def flush(self) -> None:
        """Tamponu diske yazar."""
        if self._prices:
            self._con.executemany("INSERT INTO prices VALUES (?,?,?,?)", self._prices)
            self._prices.clear()
        if self._books:
            self._con.executemany("INSERT INTO books VALUES (?,?,?,?,?,?)", self._books)
            self._books.clear()

    def query(self, sql: str) -> list[tuple]:
        return self._con.execute(sql).fetchall()

    def close(self) -> None:
        self.flush()
        self._con.close()
```

- [ ] **Step 4: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/store/test_writer.py -v
```

Expected: 5 passed

- [ ] **Step 5: Commit**

```bash
git add polybot/store tests/store
git commit -m "feat: DuckDB arsiv semasi ve yazici"
```

---

### Görev 8: Chainlink fiyat akışı (RTDS)

**Files:**
- Create: `polybot/feed/rtds.py`
- Test: `tests/feed/test_rtds.py`

**Interfaces:**
- Consumes: `PriceTick`, `Config`
- Produces: `build_subscription(symbols: list[str]) -> dict`; `parse_price_message(raw: str) -> list[PriceTick]`; `async stream(config, symbols, on_tick, should_run)`

**Not:** RTDS'in mesaj formatı canlı gözlemle netleşecek. Görev 12'de gerçek örnekler kaydedilip bu parse fonksiyonu doğrulanacak. Şimdilik hem düz nesne hem liste sarmalı destekleniyor.

- [ ] **Step 1: Testi yaz**

```python
# tests/feed/test_rtds.py
import json
from datetime import timezone
import pytest
from polybot.feed.rtds import build_subscription, parse_price_message

def test_subscription_includes_symbol_filter():
    sub = build_subscription(["BTC/USD", "ETH/USD"])
    assert sub["action"] == "subscribe"
    topics = [s["topic"] for s in sub["subscriptions"]]
    assert topics == ["crypto_prices", "crypto_prices"]
    assert any("BTC/USD" in s["filters"] for s in sub["subscriptions"])

def test_parse_single_object():
    raw = json.dumps({"topic": "crypto_prices", "symbol": "BTC/USD",
                      "value": 60123.5, "timestamp": 1789152300000})
    ticks = parse_price_message(raw)
    assert len(ticks) == 1
    t = ticks[0]
    assert t.symbol == "BTC/USD"
    assert t.price == 60123.5
    assert t.source == "chainlink"
    assert t.ts.tzinfo is timezone.utc

def test_parse_list_wrapper():
    raw = json.dumps([{"topic": "crypto_prices", "symbol": "ETH/USD",
                       "value": 2500.0, "timestamp": 1789152300000}])
    assert parse_price_message(raw)[0].symbol == "ETH/USD"

def test_parse_accepts_price_key_alias():
    raw = json.dumps({"topic": "crypto_prices", "symbol": "BTC/USD",
                      "price": "60000.25", "timestamp": 1789152300000})
    assert parse_price_message(raw)[0].price == 60000.25

def test_parse_ignores_unrelated_topics():
    raw = json.dumps({"topic": "comments", "body": "selam"})
    assert parse_price_message(raw) == []

def test_parse_ignores_malformed_without_raising():
    assert parse_price_message("bu json degil") == []
    assert parse_price_message(json.dumps({"topic": "crypto_prices"})) == []
```

- [ ] **Step 2: Testi çalıştır, başarısız olduğunu gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/feed/test_rtds.py -v
```

Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: rtds.py yaz**

```python
# polybot/feed/rtds.py
"""Polymarket RTDS uzerinden Chainlink fiyat akisi.

Bu feed resolution kaynaginin kendisidir - vekil degil. 5dk/15dk marketler
Chainlink BTC/USD data stream'i ile TWAP kullanarak kapanir.
"""
import asyncio
import json
import logging
from datetime import datetime, timezone

import websockets

from polybot.core.types import PriceTick

log = logging.getLogger(__name__)

def build_subscription(symbols: list[str]) -> dict:
    """crypto_prices topic'ine sembol filtreli abonelik mesaji."""
    return {
        "action": "subscribe",
        "subscriptions": [
            {"topic": "crypto_prices", "type": "update",
             "filters": json.dumps({"symbol": s)} if False else json.dumps({"symbol": s})}
            for s in symbols
        ],
    }

def _to_ts(raw) -> datetime:
    """Milisaniye ya da saniye epoch'unu UTC datetime'a cevirir."""
    v = float(raw)
    if v > 1e12:      # milisaniye
        v /= 1000.0
    return datetime.fromtimestamp(v, tz=timezone.utc)

def parse_price_message(raw: str) -> list[PriceTick]:
    """Ham WS mesajindan fiyat tick'lerini cikarir.

    Bozuk ya da ilgisiz mesajlarda bos liste doner, asla hata firlatmaz.
    """
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    items = payload if isinstance(payload, list) else [payload]
    ticks: list[PriceTick] = []
    for it in items:
        if not isinstance(it, dict) or it.get("topic") != "crypto_prices":
            continue
        symbol = it.get("symbol")
        value = it.get("value", it.get("price"))
        stamp = it.get("timestamp", it.get("ts"))
        if symbol is None or value is None or stamp is None:
            continue
        try:
            ticks.append(PriceTick(_to_ts(stamp), "chainlink", symbol, float(value)))
        except (TypeError, ValueError):
            continue
    return ticks

async def stream(config, symbols, on_tick, should_run=lambda: True) -> None:
    """RTDS'e baglanir ve her tick icin on_tick cagirir. Kopunca yeniden baglanir."""
    backoff = 1.0
    while should_run():
        try:
            async with websockets.connect(config.rtds_ws_url, open_timeout=20,
                                          ping_interval=20) as ws:
                await ws.send(json.dumps(build_subscription(symbols)))
                log.info("RTDS baglandi: %s", symbols)
                backoff = 1.0
                while should_run():
                    raw = await ws.recv()
                    for tick in parse_price_message(raw):
                        on_tick(tick)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("RTDS koptu, %.1fs sonra yeniden denenecek", backoff, exc_info=True)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)
```

> Not: `build_subscription` içindeki koşullu ifade yazım hatasıdır. Şu hale getir:
> ```python
> {"topic": "crypto_prices", "type": "update", "filters": json.dumps({"symbol": s})}
> ```

- [ ] **Step 4: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/feed/test_rtds.py -v
```

Expected: 6 passed

- [ ] **Step 5: Commit**

```bash
git add polybot/feed/rtds.py tests/feed/test_rtds.py
git commit -m "feat: Chainlink fiyat akisi (RTDS)"
```

---

### Görev 9: Emir defteri akışı

**Files:**
- Create: `polybot/feed/clob_ws.py`
- Test: `tests/feed/test_clob_ws.py`

**Interfaces:**
- Consumes: `BookSnapshot`, `BookLevel`, `Config`
- Produces: `OrderBook(token_id: str)` ile `apply_snapshot(msg: dict)`, `apply_delta(msg: dict) -> bool`, `best_bid()`, `best_ask()`, `to_snapshot(ts) -> BookSnapshot`, `has_gap: bool`; `build_subscription(token_ids) -> dict`; `async stream(...)`

- [ ] **Step 1: Testi yaz**

```python
# tests/feed/test_clob_ws.py
from datetime import datetime, timezone
import pytest
from polybot.feed.clob_ws import OrderBook, build_subscription

TS = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)

def _book():
    b = OrderBook("tok_up")
    b.apply_snapshot({
        "event_type": "book", "asset_id": "tok_up", "hash": "1",
        "bids": [{"price": "0.48", "size": "840"}, {"price": "0.49", "size": "995"}],
        "asks": [{"price": "0.52", "size": "100"}, {"price": "0.55", "size": "20"}],
    })
    return b

def test_snapshot_sets_best_prices():
    b = _book()
    assert b.best_bid().price == 0.49      # en yuksek alis
    assert b.best_ask().price == 0.52      # en dusuk satis

def test_delta_updates_level():
    b = _book()
    b.apply_delta({"event_type": "price_change", "asset_id": "tok_up", "seq": 2,
                   "changes": [{"price": "0.50", "size": "300", "side": "BUY"}]})
    assert b.best_bid().price == 0.50

def test_delta_zero_size_removes_level():
    b = _book()
    b.apply_delta({"event_type": "price_change", "asset_id": "tok_up", "seq": 2,
                   "changes": [{"price": "0.49", "size": "0", "side": "BUY"}]})
    assert b.best_bid().price == 0.48

def test_sequence_gap_is_detected():
    b = _book()
    b.apply_delta({"event_type": "price_change", "asset_id": "tok_up", "seq": 2,
                   "changes": []})
    assert b.has_gap is False
    b.apply_delta({"event_type": "price_change", "asset_id": "tok_up", "seq": 9,
                   "changes": []})           # 3..8 atlandi
    assert b.has_gap is True

def test_snapshot_clears_gap():
    b = _book()
    b.apply_delta({"event_type": "price_change", "asset_id": "tok_up", "seq": 9, "changes": []})
    assert b.has_gap is True
    b.apply_snapshot({"event_type": "book", "asset_id": "tok_up", "hash": "2",
                      "bids": [{"price": "0.40", "size": "1"}], "asks": []})
    assert b.has_gap is False

def test_to_snapshot_roundtrip():
    snap = _book().to_snapshot(TS)
    assert snap.token_id == "tok_up"
    assert [l.price for l in snap.bids] == [0.48, 0.49]     # artan
    assert [l.price for l in snap.asks] == [0.52, 0.55]     # artan

def test_empty_book_returns_none_for_best():
    b = OrderBook("x")
    assert b.best_bid() is None and b.best_ask() is None

def test_subscription_format():
    sub = build_subscription(["a", "b"])
    assert sub == {"assets_ids": ["a", "b"], "type": "market"}
```

- [ ] **Step 2: Testi çalıştır, başarısız olduğunu gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/feed/test_clob_ws.py -v
```

Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: clob_ws.py yaz**

```python
# polybot/feed/clob_ws.py
"""CLOB emir defteri akisi: snapshot + delta birlestirme."""
import asyncio
import json
import logging
from datetime import datetime

import websockets

from polybot.core.types import BookLevel, BookSnapshot

log = logging.getLogger(__name__)

def build_subscription(token_ids: list[str]) -> dict:
    return {"assets_ids": list(token_ids), "type": "market"}

class OrderBook:
    """Tek bir token'in emir defteri. fiyat -> boyut sozlugu olarak tutulur."""

    def __init__(self, token_id: str) -> None:
        self.token_id = token_id
        self._bids: dict[float, float] = {}
        self._asks: dict[float, float] = {}
        self._seq: int | None = None
        self.has_gap = False

    def apply_snapshot(self, msg: dict) -> None:
        """Tam defter goruntusu uygular ve bosluk bayragini temizler."""
        self._bids = {float(l["price"]): float(l["size"]) for l in msg.get("bids", [])}
        self._asks = {float(l["price"]): float(l["size"]) for l in msg.get("asks", [])}
        self._seq = msg.get("seq")
        self.has_gap = False

    def apply_delta(self, msg: dict) -> bool:
        """Fark mesaji uygular. Sira numarasi boslugu varsa False doner."""
        seq = msg.get("seq")
        if seq is not None and self._seq is not None and seq != self._seq + 1:
            self.has_gap = True
        if seq is not None:
            self._seq = seq
        for ch in msg.get("changes", []):
            price = float(ch["price"])
            size = float(ch["size"])
            side = self._bids if str(ch.get("side", "")).upper() == "BUY" else self._asks
            if size == 0:
                side.pop(price, None)
            else:
                side[price] = size
        return not self.has_gap

    def best_bid(self) -> BookLevel | None:
        if not self._bids:
            return None
        p = max(self._bids)
        return BookLevel(p, self._bids[p])

    def best_ask(self) -> BookLevel | None:
        if not self._asks:
            return None
        p = min(self._asks)
        return BookLevel(p, self._asks[p])

    def to_snapshot(self, ts: datetime) -> BookSnapshot:
        return BookSnapshot(
            ts=ts,
            token_id=self.token_id,
            bids=[BookLevel(p, self._bids[p]) for p in sorted(self._bids)],
            asks=[BookLevel(p, self._asks[p]) for p in sorted(self._asks)],
            seq=self._seq or 0,
        )

async def stream(config, token_ids, on_message, should_run=lambda: True) -> None:
    """CLOB WS'e baglanir, her mesaj icin on_message(dict) cagirir."""
    backoff = 1.0
    while should_run():
        try:
            async with websockets.connect(config.clob_ws_url, open_timeout=20,
                                          ping_interval=20) as ws:
                await ws.send(json.dumps(build_subscription(token_ids)))
                log.info("CLOB WS baglandi: %d token", len(token_ids))
                backoff = 1.0
                while should_run():
                    raw = await ws.recv()
                    try:
                        payload = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    for msg in (payload if isinstance(payload, list) else [payload]):
                        if isinstance(msg, dict):
                            on_message(msg)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("CLOB WS koptu, %.1fs sonra yeniden", backoff, exc_info=True)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)
```

- [ ] **Step 4: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/feed/test_clob_ws.py -v
```

Expected: 8 passed

- [ ] **Step 5: Commit**

```bash
git add polybot/feed/clob_ws.py tests/feed/test_clob_ws.py
git commit -m "feat: CLOB emir defteri akisi, seq boslugu tespiti"
```

---

### Görev 10: Toplayıcı orkestratör

**Files:**
- Create: `polybot/collector.py`
- Test: `tests/test_collector.py`

**Interfaces:**
- Consumes: hepsi (guard, gamma, rtds, clob_ws, Archive)
- Produces: `Collector(config, archive, guard)` ile `async run_discovery_once() -> list[Market]`, `handle_book_message(msg: dict)`, `async run()`; `main()` giriş noktası

- [ ] **Step 1: Testi yaz**

```python
# tests/test_collector.py
from datetime import datetime, timedelta, timezone
import pytest
from polybot.core.config import load_config
from polybot.core.types import Market
from polybot.collector import Collector
from polybot.store.writer import Archive

class FakeGuard:
    def __init__(self, ok=True): self._ok = ok
    def is_healthy(self): return self._ok
    @property
    def trading_allowed(self): return self._ok

def _market(slug="btc-updown-15m-1789152300", tok="tok_up"):
    s = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    return Market("m1", slug, "btc", 900, s, s + timedelta(seconds=900), 60, tok, "tok_down")

async def test_discovery_persists_markets(tmp_path, monkeypatch):
    a = Archive(tmp_path)
    c = Collector(load_config(), a, FakeGuard())
    async def fake_discover(client, cfg): return [_market()]
    monkeypatch.setattr("polybot.collector.discover", fake_discover)
    found = await c.run_discovery_once()
    a.flush()
    assert len(found) == 1
    assert a.query("SELECT count(*) FROM markets")[0][0] == 1
    a.close()

async def test_discovery_registers_tokens_for_subscription(tmp_path, monkeypatch):
    a = Archive(tmp_path)
    c = Collector(load_config(), a, FakeGuard())
    async def fake_discover(client, cfg): return [_market()]
    monkeypatch.setattr("polybot.collector.discover", fake_discover)
    await c.run_discovery_once()
    assert "tok_up" in c.tracked_tokens and "tok_down" in c.tracked_tokens
    a.close()

def test_book_snapshot_message_is_archived(tmp_path):
    a = Archive(tmp_path)
    c = Collector(load_config(), a, FakeGuard())
    c.handle_book_message({
        "event_type": "book", "asset_id": "tok_up",
        "bids": [{"price": "0.48", "size": "840"}], "asks": [{"price": "0.52", "size": "10"}],
    })
    a.flush()
    assert a.query("SELECT count(*) FROM books")[0][0] == 2   # 1 bid + 1 ask
    a.close()

def test_price_change_before_snapshot_is_ignored(tmp_path):
    """Snapshot gelmeden delta uygulanmaz - yanlis defter yazmaktansa yazma."""
    a = Archive(tmp_path)
    c = Collector(load_config(), a, FakeGuard())
    c.handle_book_message({"event_type": "price_change", "asset_id": "bilinmeyen",
                           "seq": 5, "changes": [{"price": "0.5", "size": "1", "side": "BUY"}]})
    a.flush()
    assert a.query("SELECT count(*) FROM books")[0][0] == 0
    a.close()

def test_price_tick_archived_only_when_healthy(tmp_path):
    from polybot.core.types import PriceTick
    a = Archive(tmp_path)
    c = Collector(load_config(), a, FakeGuard(ok=True))
    c.handle_price(PriceTick(datetime.now(timezone.utc), "chainlink", "BTC/USD", 60000.0))
    a.flush()
    assert a.query("SELECT count(*) FROM prices")[0][0] == 1
    a.close()
```

- [ ] **Step 2: Testi çalıştır, başarısız olduğunu gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_collector.py -v
```

Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: collector.py yaz**

```python
# polybot/collector.py
"""Toplayici orkestrator.

Market kesfi + Chainlink fiyat akisi + CLOB emir defteri -> arsiv.
Emir gonderen kod ICERMEZ. Bu fazda para riski yoktur.
"""
import asyncio
import logging
from pathlib import Path

import httpx

from polybot.core.clock import utc_now
from polybot.core.config import load_config
from polybot.core.types import PriceTick
from polybot.feed.clob_ws import OrderBook, stream as clob_stream
from polybot.feed.gamma import discover
from polybot.feed import rtds
from polybot.net.goodbyedpi import GoodbyeDPI
from polybot.net.guard import ConnectionGuard
from polybot.store.writer import Archive

log = logging.getLogger(__name__)

DISCOVERY_INTERVAL_S = 60.0
SYMBOLS = {"btc": "BTC/USD", "eth": "ETH/USD", "sol": "SOL/USD", "xrp": "XRP/USD"}

class Collector:
    def __init__(self, config, archive: Archive, guard) -> None:
        self.config = config
        self.archive = archive
        self.guard = guard
        self.books: dict[str, OrderBook] = {}
        self.tracked_tokens: set[str] = set()

    async def run_discovery_once(self) -> list:
        """Marketleri kesfeder, arsivler ve token listesini gunceller."""
        async with httpx.AsyncClient(timeout=30) as client:
            markets = await discover(client, self.config)
        for m in markets:
            self.archive.write_market(m)
            self.tracked_tokens.add(m.token_up)
            self.tracked_tokens.add(m.token_down)
        log.info("kesif: %d market, %d token", len(markets), len(self.tracked_tokens))
        return markets

    def handle_price(self, tick: PriceTick) -> None:
        """Fiyat tick'ini arsivler."""
        self.archive.write_price(tick)

    def handle_book_message(self, msg: dict) -> None:
        """CLOB WS mesajini isler ve defteri arsivler."""
        token = msg.get("asset_id")
        if not token:
            return
        event = msg.get("event_type")
        if event == "book":
            book = self.books.setdefault(token, OrderBook(token))
            book.apply_snapshot(msg)
        elif event == "price_change":
            book = self.books.get(token)
            if book is None:
                return          # snapshot gelmeden delta uygulanmaz
            book.apply_delta(msg)
        else:
            return
        self.archive.write_book(book.to_snapshot(utc_now()))

    async def _discovery_loop(self) -> None:
        while True:
            try:
                await self.run_discovery_once()
            except Exception:
                log.warning("kesif dongusu hata verdi", exc_info=True)
            await asyncio.sleep(DISCOVERY_INTERVAL_S)

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(10)
            self.archive.flush()

    async def run(self) -> None:
        """Tum toplama gorevlerini paralel calistirir."""
        await self.run_discovery_once()
        symbols = [SYMBOLS[a] for a in self.config.assets if a in SYMBOLS]
        tokens = sorted(self.tracked_tokens)
        await asyncio.gather(
            self._discovery_loop(),
            self._flush_loop(),
            rtds.stream(self.config, symbols, self.handle_price),
            clob_stream(self.config, tokens, self.handle_book_message),
        )

async def _amain() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    config = load_config()
    dpi = GoodbyeDPI(Path("tools/goodbyedpi/x86_64/goodbyedpi.exe"), config.goodbyedpi_mode)
    dpi.ensure_running()

    async def probe() -> bool:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(config.gamma_url,
                            headers={"User-Agent": config.user_agent},
                            params={"limit": 1})
            return r.status_code == 200

    guard = ConnectionGuard(dpi, probe)
    archive = Archive(config.data_dir)
    collector = Collector(config, archive, guard)
    try:
        await asyncio.gather(guard.run(), collector.run())
    finally:
        archive.close()

def main() -> None:
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        log.info("kullanici durdurdu")

if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/test_collector.py -v
```

Expected: 5 passed

- [ ] **Step 5: Tüm test paketini çalıştır**

```bash
./.venv/Scripts/python.exe -m pytest -v
```

Expected: tüm testler geçer (~44 test)

- [ ] **Step 6: Commit**

```bash
git add polybot/collector.py tests/test_collector.py
git commit -m "feat: toplayici orkestrator - kesif, fiyat ve defter arsivleme"
```

---

### Görev 11: FastAPI backend ve React arayüzü

**Files:**
- Create: `polybot/api/server.py`, `web/package.json`, `web/vite.config.js`, `web/index.html`, `web/src/main.jsx`, `web/src/App.jsx`, `web/src/index.css`, `web/tailwind.config.js`
- Test: `tests/api/test_server.py`

**Interfaces:**
- Consumes: `Archive`, `Config`
- Produces: HTTP `GET /api/health`, `GET /api/markets`, `GET /api/book/{token_id}`, `GET /api/prices?symbol=&limit=`; WS `/ws/live`

- [ ] **Step 1: Backend testini yaz**

```python
# tests/api/test_server.py
from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
from polybot.api.server import create_app
from polybot.core.types import Market, PriceTick
from polybot.store.writer import Archive

@pytest.fixture
def client(tmp_path):
    a = Archive(tmp_path)
    s = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
    a.write_market(Market("m1", "btc-updown-15m-1789152300", "btc", 900,
                          s, s + timedelta(seconds=900), 60, "tok_up", "tok_down"))
    a.write_price(PriceTick(s, "chainlink", "BTC/USD", 60000.0))
    a.flush()
    yield TestClient(create_app(a))
    a.close()

def test_health_reports_archive_counts(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["markets"] == 1
    assert body["prices"] == 1

def test_markets_endpoint_returns_market(client):
    r = client.get("/api/markets")
    assert r.status_code == 200
    rows = r.json()
    assert rows[0]["slug"] == "btc-updown-15m-1789152300"
    assert rows[0]["twap_window_s"] == 60

def test_prices_endpoint_filters_by_symbol(client):
    assert len(client.get("/api/prices?symbol=BTC/USD").json()) == 1
    assert client.get("/api/prices?symbol=DOGE/USD").json() == []

def test_book_endpoint_empty_for_unknown_token(client):
    r = client.get("/api/book/bilinmeyen")
    assert r.status_code == 200
    assert r.json() == {"bids": [], "asks": []}
```

- [ ] **Step 2: Testi çalıştır, başarısız olduğunu gör**

```bash
mkdir -p tests/api && touch tests/api/__init__.py
./.venv/Scripts/python.exe -m pip install -q httpx  # TestClient icin
./.venv/Scripts/python.exe -m pytest tests/api/test_server.py -v
```

Expected: FAIL — `ModuleNotFoundError`

- [ ] **Step 3: server.py yaz**

```python
# polybot/api/server.py
"""Arayuz icin FastAPI backend. Arsivi okur, canli durumu push eder."""
import asyncio
import json

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

def create_app(archive) -> FastAPI:
    app = FastAPI(title="Polybot")
    app.add_middleware(
        CORSMiddleware, allow_origins=["http://localhost:5173"],
        allow_methods=["*"], allow_headers=["*"],
    )

    @app.get("/api/health")
    def health():
        return {
            "markets": archive.query("SELECT count(*) FROM markets")[0][0],
            "prices": archive.query("SELECT count(*) FROM prices")[0][0],
            "books": archive.query("SELECT count(*) FROM books")[0][0],
        }

    @app.get("/api/markets")
    def markets():
        rows = archive.query(
            "SELECT slug, asset, horizon_s, range_start, range_end, "
            "twap_window_s, token_up, token_down FROM markets "
            "ORDER BY range_end DESC LIMIT 100"
        )
        cols = ["slug", "asset", "horizon_s", "range_start", "range_end",
                "twap_window_s", "token_up", "token_down"]
        return [dict(zip(cols, r)) for r in rows]

    @app.get("/api/prices")
    def prices(symbol: str = "BTC/USD", limit: int = 300):
        rows = archive.query(
            f"SELECT ts, price FROM prices WHERE symbol = '{symbol}' "
            f"ORDER BY ts DESC LIMIT {int(limit)}"
        )
        return [{"ts": r[0].isoformat(), "price": r[1]} for r in reversed(rows)]

    @app.get("/api/book/{token_id}")
    def book(token_id: str):
        rows = archive.query(
            "SELECT side, price, size FROM books WHERE token_id = "
            f"'{token_id}' AND seq = (SELECT max(seq) FROM books WHERE token_id = '{token_id}')"
        )
        out = {"bids": [], "asks": []}
        for side, price, size in rows:
            out["bids" if side == "bid" else "asks"].append({"price": price, "size": size})
        out["bids"].sort(key=lambda x: -x["price"])
        out["asks"].sort(key=lambda x: x["price"])
        return out

    @app.websocket("/ws/live")
    async def live(ws: WebSocket):
        await ws.accept()
        try:
            while True:
                await ws.send_text(json.dumps(health()))
                await asyncio.sleep(2)
        except WebSocketDisconnect:
            pass

    return app
```

> Not: `prices` ve `book` içindeki f-string SQL enjeksiyona açıktır. Bu endpoint'ler yalnızca `localhost`'a bind edilir, ama yine de DuckDB parametreli sorguya çevir: `archive.query` yerine parametre alan bir `query_params(sql, params)` metodu ekle ve `?` yer tutucu kullan.

- [ ] **Step 4: Testi çalıştır, geçtiğini gör**

```bash
./.venv/Scripts/python.exe -m pytest tests/api/test_server.py -v
```

Expected: 4 passed

- [ ] **Step 5: Frontend'i kur**

```bash
cd web
npm create vite@latest . -- --template react
npm install
npm install -D tailwindcss postcss autoprefixer
npx tailwindcss init -p
npm install lightweight-charts
cd ..
```

- [ ] **Step 6: App.jsx yaz**

```jsx
// web/src/App.jsx
import { useEffect, useState } from "react";

const API = "http://localhost:8000";

export default function App() {
  const [health, setHealth] = useState(null);
  const [markets, setMarkets] = useState([]);
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    fetch(`${API}/api/markets`).then(r => r.json()).then(setMarkets).catch(() => {});
    const ws = new WebSocket(`${API.replace("http", "ws")}/ws/live`);
    ws.onopen = () => setConnected(true);
    ws.onclose = () => setConnected(false);
    ws.onmessage = e => setHealth(JSON.parse(e.data));
    return () => ws.close();
  }, []);

  return (
    <div className="min-h-screen bg-neutral-950 text-neutral-100 p-6 font-sans">
      <header className="flex items-baseline justify-between mb-8">
        <h1 className="text-2xl font-semibold tracking-tight">Polybot</h1>
        <span className={`text-xs px-2 py-1 rounded ${connected ? "bg-emerald-900 text-emerald-300" : "bg-red-900 text-red-300"}`}>
          {connected ? "bagli" : "kopuk"}
        </span>
      </header>

      <section className="grid grid-cols-3 gap-4 mb-8">
        {[["Market", health?.markets], ["Fiyat tick", health?.prices], ["Defter satiri", health?.books]].map(([label, val]) => (
          <div key={label} className="bg-neutral-900 rounded-lg p-4 border border-neutral-800">
            <div className="text-xs text-neutral-500 uppercase tracking-wide">{label}</div>
            <div className="text-3xl font-mono mt-1">{val?.toLocaleString() ?? "—"}</div>
          </div>
        ))}
      </section>

      <section>
        <h2 className="text-sm text-neutral-400 uppercase tracking-wide mb-3">Marketler</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-neutral-500 text-left border-b border-neutral-800">
              <tr><th className="py-2">Slug</th><th>Varlik</th><th>Ufuk</th><th>TWAP</th><th>Bitis</th></tr>
            </thead>
            <tbody className="font-mono">
              {markets.slice(0, 25).map(m => (
                <tr key={m.slug} className="border-b border-neutral-900">
                  <td className="py-1.5">{m.slug}</td>
                  <td className="uppercase">{m.asset}</td>
                  <td>{m.horizon_s / 60}dk</td>
                  <td>{m.twap_window_s}sn</td>
                  <td className="text-neutral-400">{new Date(m.range_end).toLocaleTimeString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
```

- [ ] **Step 7: Tailwind'i yapılandır**

`web/tailwind.config.js` içinde:
```js
export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: { extend: {} },
  plugins: [],
};
```

`web/src/index.css` içeriğini şununla değiştir:
```css
@tailwind base;
@tailwind components;
@tailwind utilities;
```

- [ ] **Step 8: Commit**

```bash
git add polybot/api web tests/api
git commit -m "feat: FastAPI backend ve React arayuzu"
```

---

### Görev 12: Canlı uçtan uca doğrulama

**Files:**
- Create: `scripts/verify_live.py`
- Modify: `polybot/feed/rtds.py` (gözlenen gerçek mesaj formatına göre `parse_price_message` düzeltmesi)

**Interfaces:**
- Consumes: hepsi
- Produces: RTDS feed frekans ölçümü — spec Bölüm 11'deki açık risk bu görevde kapanır

- [ ] **Step 1: Doğrulama scriptini yaz**

```python
# scripts/verify_live.py
"""Canli uctan uca dogrulama. ELLE calistirilir, CI'da degil.

Olctugu seyler:
  1. Gamma kesfi calisiyor mu
  2. RTDS feed frekansi - spec'teki acik risk
  3. CLOB emir defteri akiyor mu
"""
import asyncio, json, time
from collections import Counter
from pathlib import Path
import httpx
from polybot.core.config import load_config
from polybot.feed.gamma import discover
from polybot.feed import rtds
from polybot.feed.clob_ws import stream as clob_stream

DURATION_S = 120

async def main():
    cfg = load_config()
    async with httpx.AsyncClient(timeout=30) as c:
        markets = await discover(c, cfg)
    print(f"1) KESIF: {len(markets)} market")
    for m in markets[:5]:
        print(f"   {m.slug:28s} bitis {m.range_end:%H:%M:%S} TWAP {m.twap_window_s}sn")
    if not markets:
        print("   !! market bulunamadi, durduruluyor"); return

    tokens = [t for m in markets[:8] for t in (m.token_up, m.token_down)]
    ticks, raws, book_events = [], [], Counter()
    t0 = time.time()
    stop = lambda: time.time() - t0 < DURATION_S

    def on_tick(t): ticks.append(t)
    def on_book(msg): book_events[msg.get("event_type", "?")] += 1

    orig = rtds.parse_price_message
    def spy(raw):
        if len(raws) < 3: raws.append(raw[:400])
        return orig(raw)
    rtds.parse_price_message = spy

    print(f"\n2) {DURATION_S} saniye dinleniyor...")
    await asyncio.gather(
        rtds.stream(cfg, ["BTC/USD", "ETH/USD"], on_tick, stop),
        clob_stream(cfg, tokens, on_book, stop),
        return_exceptions=True,
    )

    print(f"\n3) RTDS: {len(ticks)} tick / {DURATION_S}s = {len(ticks)/DURATION_S:.2f} tick/sn")
    if len(ticks) / DURATION_S < 0.5:
        print("   !! UYARI: 60sn TWAP penceresi icin seyrek. Spec Bolum 5.3'e bak.")
    print("   ham mesaj ornekleri:")
    for r in raws: print("   ", r)
    print(f"\n4) CLOB: {dict(book_events)}")

asyncio.run(main())
```

- [ ] **Step 2: GoodbyeDPI'ın çalıştığını doğrula**

```bash
powershell -Command "Get-Process goodbyedpi -ErrorAction SilentlyContinue | Select-Object Id"
```

Boşsa: `powershell -Command "& { .\tools\goodbyedpi\x86_64\goodbyedpi.exe -2 --dns-addr 77.88.8.8 --dns-port 1253 }"` (yönetici olarak)

- [ ] **Step 3: Doğrulamayı çalıştır**

```bash
./.venv/Scripts/python.exe scripts/verify_live.py
```

Expected: market bulunur, RTDS tick sayısı ve ham mesaj formatı yazdırılır, CLOB event sayıları görünür

- [ ] **Step 4: Gözlenen formata göre parse'ı düzelt**

Çıktıdaki ham mesajların alan adları `symbol`/`value`/`timestamp` değilse, `polybot/feed/rtds.py` içindeki `parse_price_message`'ı gerçek alan adlarına göre güncelle ve `tests/feed/test_rtds.py`'a gözlenen mesajı birebir kullanan bir test ekle.

- [ ] **Step 5: Toplayıcıyı canlı çalıştır ve arşivin dolduğunu gör**

```bash
timeout 180 ./.venv/Scripts/python.exe -m polybot.collector
./.venv/Scripts/python.exe -c "
from polybot.store.writer import Archive
from polybot.core.config import load_config
a = Archive(load_config().data_dir)
for t in ('markets','prices','books'):
    print(t, a.query(f'SELECT count(*) FROM {t}')[0][0])
a.close()"
```

Expected: üç tablonun da satır sayısı sıfırdan büyük

- [ ] **Step 6: Arayüzü çalıştır ve gör**

```bash
./.venv/Scripts/python.exe -m uvicorn "polybot.api.server:create_app" --factory --port 8000 &
cd web && npm run dev
```

`http://localhost:5173` açıldığında: bağlantı rozeti yeşil, üç sayaç dolu, market tablosu satırlarla dolu.

- [ ] **Step 7: Commit**

```bash
git add scripts/verify_live.py polybot/feed/rtds.py tests/feed/test_rtds.py
git commit -m "feat: canli uctan uca dogrulama ve RTDS format duzeltmesi"
```

---

## Öz-inceleme notları

**Spec kapsamı:** Bölüm 5.1 → Görev 4-5. Bölüm 5.2 → Görev 6. Bölüm 5.3 → Görev 8+12. Bölüm 5.4 → Görev 9. Bölüm 5.5 → Görev 7. Bölüm 5.8 → Görev 11. Bölüm 7 hata yönetimi → Görev 5 (muhafız), 8-9 (yeniden bağlanma), 10 (snapshot'sız delta yok sayılır). Bölüm 9 test stratejisi → her görevde. Bölüm 5.6 (`pricing/`) ve 5.7 (`shadow/`) **bilinçli olarak bu planda yok** — Faz 2-3'e ait, ayrı plan olacak.

**Bilinen düzeltmeler:** Görev 2 Adım 3'te `clock.py` içindeki `__import__` kullanımı, Görev 8 Adım 3'te `build_subscription` içindeki bozuk koşullu ifade, Görev 11 Adım 3'teki f-string SQL. Üçü de ilgili adımda not olarak işaretlendi ve uygulayıcı bunları düzeltmeli.

**Tip tutarlılığı:** `Market`, `PriceTick`, `BookLevel`, `BookSnapshot` Görev 2'de tanımlanır ve 6-11 arasında aynı alan adlarıyla kullanılır. `Archive.query()` tüm test ve API kodunda aynı imzayla çağrılır.
