"""
Konfigürasyon Yöneticisi — v2
==============================
Pydantic model ile tip güvenli, doğrulanmış konfigürasyon.
YAML + .env dosyalarını yükler ve global erişim sağlar.
"""
import os
import yaml
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any
from dotenv import load_dotenv
from pathlib import Path

logger = logging.getLogger(__name__)

# Proje kök dizini
ROOT_DIR = Path(__file__).parent.parent
CONFIG_FILE = ROOT_DIR / 'config.yaml'
ENV_FILE = ROOT_DIR / '.env'

# .env dosyasını yükle
load_dotenv(ENV_FILE)


def load_config() -> dict:
    """YAML konfigürasyon dosyasını yükler ve doğrular."""
    try:
        with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)
        if not config:
            raise ValueError("config.yaml boş!")
        return config
    except FileNotFoundError:
        logger.error(f"config.yaml bulunamadı: {CONFIG_FILE}")
        raise
    except yaml.YAMLError as e:
        logger.error(f"config.yaml parse hatası: {e}")
        raise


def reload_config() -> dict:
    """Çalışma anında konfigürasyonu yeniden yükler (hot-reload)."""
    global SETTINGS
    SETTINGS = load_config()
    logger.info("Konfigürasyon yeniden yüklendi.")
    return SETTINGS


# Global Config
SETTINGS = load_config()

# Çevresel Değişkenler (Credentials)
CREDENTIALS = {
    'binance': {
        'api_key': os.getenv('BINANCE_API_KEY'),
        'secret': os.getenv('BINANCE_SECRET_KEY')
    },
    'redis': {
        'host': os.getenv('REDIS_HOST', '127.0.0.1'),
        'port': int(os.getenv('REDIS_PORT', 6379)),
        'password': os.getenv('REDIS_PASSWORD') or None
    },
    'mysql': {
        'host': os.getenv('MYSQL_HOST', 'localhost'),
        'port': int(os.getenv('MYSQL_PORT', 3306)),
        'user': os.getenv('MYSQL_USER', 'root'),
        'password': os.getenv('MYSQL_PASSWORD', ''),
        'db': os.getenv('MYSQL_DB', 'tradebot_db')
    }
}


def get_ws_config() -> dict:
    """WebSocket konfigürasyonunu varsayılanlarla birleştirir."""
    defaults = {
        'heartbeat_interval': 20,
        'reconnect_base_delay': 1.0,
        'reconnect_max_delay': 60.0,
        'stale_data_timeout': 30,
        'max_streams_per_connection': 50,
        'connection_timeout': 15,
    }
    ws_cfg = SETTINGS.get('websocket', {})
    defaults.update(ws_cfg)
    return defaults


def get_risk_config() -> dict:
    """Risk yönetimi konfigürasyonunu varsayılanlarla birleştirir."""
    defaults = {
        'max_leverage': 20,
        'max_open_positions': 100,
        'daily_drawdown_limit_pct': 5.0,
        'hourly_loss_limit_pct': 2.0,
        'kill_switch_enabled': True,
        'max_correlation': 0.85,
        'kelly_fraction': 0.25,
        'atr_risk_multiplier': 1.5,
        'spread_filter_multiplier': 3.0,
        'max_slippage_bps': 50,
    }
    risk_cfg = SETTINGS.get('risk_management', {})
    defaults.update(risk_cfg)
    return defaults


def get_regime_config() -> dict:
    """Piyasa rejimi filtresi konfigürasyonunu döndürür."""
    defaults = {
        'hurst_window': 100,
        'hurst_trending_threshold': 0.55,
        'hurst_mean_revert_threshold': 0.45,
        'garch_window': 252,
        'volatility_high_percentile': 80,
        'volatility_low_percentile': 20,
        'regime_update_interval': 60,
    }
    regime_cfg = SETTINGS.get('regime_filter', {})
    defaults.update(regime_cfg)
    return defaults


def get_multi_tf_config() -> dict:
    """Multi-timeframe konfigürasyonunu döndürür."""
    defaults = {
        'fast_sample_interval': 1,       # 1 saniye — kullanıcı isteği
        'medium_sample_interval': 5,     # 5 saniye
        'slow_sample_interval': 15,      # 15 saniye
        'lstm_sample_interval': 60,      # 1 dakika (mevcut model uyumu)
        'feature_window_size': 60,
        'warmup_size': 50,
    }
    tf_cfg = SETTINGS.get('multi_timeframe', {})
    defaults.update(tf_cfg)
    return defaults


def get_exit_strategy_config() -> dict:
    """Çıkış stratejisi konfigürasyonunu döndürür."""
    defaults = {
        'tp1_pct': 2.0,
        'tp1_close_ratio': 0.40,
        'tp2_pct': 4.0,
        'tp2_close_ratio': 0.30,
        'tp3_trailing': True,
        'tp3_close_ratio': 0.30,
        'trailing_atr_multiplier': 2.5,
        'stop_loss_atr_multiplier': 1.5,
        'breakeven_trigger_pct': 1.0,
    }
    exit_cfg = SETTINGS.get('exit_strategy', {})
    defaults.update(exit_cfg)
    return defaults
