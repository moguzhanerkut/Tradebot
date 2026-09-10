"""
İstatistiksel Arbitraj Motoru — v2
=====================================
Pairs Trading stratejisi:
- Korelasyon ve kointegrasyon analizi
- Z-score bazlı giriş/çıkış sinyalleri
- Spread takibi ve ortalamaya dönüş
"""
import asyncio
import json
import logging
import time
import numpy as np
from typing import Dict, List, Tuple, Optional
from collections import deque
from src.core.redis_client import RedisManager
from src.config import SETTINGS

logger_name = "StatArb"


def setup_logger():
    _logger = logging.getLogger(logger_name)
    _logger.setLevel(logging.INFO)
    if not _logger.handlers:
        ch = logging.StreamHandler()
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        ch.setFormatter(formatter)
        _logger.addHandler(ch)
    return _logger


class PairTracker:
    """Bir çift sembolün spread ve korelasyon takibi."""
    
    def __init__(self, sym_a: str, sym_b: str, window: int = 100) -> None:
        self.sym_a = sym_a
        self.sym_b = sym_b
        self.prices_a: deque = deque(maxlen=window)
        self.prices_b: deque = deque(maxlen=window)
        self.spread_history: deque = deque(maxlen=window)
        self.correlation: float = 0.0
        self.zscore: float = 0.0
        self.hedge_ratio: float = 1.0
        self.last_sample_time: float = 0.0
    
    def update(self, price_a: float, price_b: float) -> Optional[float]:
        """Fiyatları 1 saniyede bir örnekleyerek günceller ve z-score döndürür."""
        now = time.time()
        if now - self.last_sample_time < 1.0:
            return None
        self.last_sample_time = now
        
        self.prices_a.append(price_a)
        self.prices_b.append(price_b)
        
        if len(self.prices_a) < 50:
            return None
        
        arr_a = np.array(list(self.prices_a), dtype=np.float64)
        arr_b = np.array(list(self.prices_b), dtype=np.float64)
        
        std_a = np.std(arr_a)
        std_b = np.std(arr_b)
        if std_a < 1e-6 or std_b < 1e-6:
            return None
        
        # Korelasyon
        corr_matrix = np.corrcoef(arr_a, arr_b)
        if np.isnan(corr_matrix[0, 1]):
            return None
        self.correlation = float(corr_matrix[0, 1])
        
        # Hedge ratio (OLS)
        var_b = np.var(arr_b)
        if var_b > 1e-8:
            self.hedge_ratio = float(np.cov(arr_a, arr_b)[0, 1] / var_b)
        
        # Spread
        spread = arr_a - self.hedge_ratio * arr_b
        self.spread_history.append(spread[-1])
        
        # Z-score
        spread_mean = np.mean(spread)
        spread_std = np.std(spread)
        if spread_std < 1e-6:
            return None
        self.zscore = float((spread[-1] - spread_mean) / spread_std)
        
        return self.zscore


class ArbitrageEngine:
    """İstatistiksel arbitraj motoru."""
    
    def __init__(self, logger) -> None:
        self.logger = logger
        self.running = False
        self.redis_mgr = RedisManager()
        
        # Konfigürasyon
        arb_cfg = SETTINGS.get('arbitrage', {})
        self.correlation_threshold = arb_cfg.get('correlation_threshold', 0.85)
        self.zscore_entry = arb_cfg.get('zscore_entry', 2.2)
        self.zscore_exit = arb_cfg.get('zscore_exit', 0.5)
        self.last_signal_time: Dict[str, float] = {}
        
        # Fiyat cache
        self.latest_prices: Dict[str, float] = {}
        
        # Çift takipçileri
        self.pairs: Dict[str, PairTracker] = {}
        
        # Sabit çiftler (yüksek korelasyonlu bilinen çiftler)
        self.watched_pairs = [
            ('BTCUSDT', 'ETHUSDT'),
            ('ETHUSDT', 'SOLUSDT'),
            ('BNBUSDT', 'ETHUSDT'),
            ('DOGEUSDT', 'ADAUSDT'),
        ]
        
        for sym_a, sym_b in self.watched_pairs:
            key = f"{sym_a}_{sym_b}"
            self.pairs[key] = PairTracker(sym_a, sym_b)
        
        self.logger.info(f"StatArb: {len(self.watched_pairs)} çift izleniyor")

    async def process_market_data(self, data: dict) -> None:
        """Gelen piyasa verisini işler ve arbitraj fırsatlarını kontrol eder."""
        symbol = data.get('s', '')
        
        if 'bids' in data and data['bids']:
            price = float(data['bids'][0][0])
            self.latest_prices[symbol] = price
        
        now = time.time()
        # Tüm çiftleri kontrol et
        for key, pair in self.pairs.items():
            price_a = self.latest_prices.get(pair.sym_a)
            price_b = self.latest_prices.get(pair.sym_b)
            
            if price_a is None or price_b is None:
                continue
            
            zscore = pair.update(price_a, price_b)
            if zscore is None or np.isnan(zscore):
                continue
            
            # Geçerli korelasyon kontrolü
            if np.isnan(pair.correlation) or pair.correlation < self.correlation_threshold:
                continue
            
            # Cooldown (Aynı çiftten 2 dakikada en fazla 1 sinyal)
            if now - self.last_signal_time.get(key, 0) < 120:
                continue
            
            # Z-score bazlı sinyal (Yüksek sapma)
            if zscore > self.zscore_entry:
                self.last_signal_time[key] = now
                self.logger.info(
                    f"StatArb Sinyal: {pair.sym_a} SHORT / {pair.sym_b} LONG | "
                    f"Z={zscore:.2f} | Corr={pair.correlation:.3f}"
                )
                await self.redis_mgr.publish('trading_signals', {
                    'symbol': pair.sym_a,
                    'signal': 'SHORT',
                    'confidence': min(abs(zscore) / 3.0, 0.8),
                    'sender': 'StatArb',
                })
                
            elif zscore < -self.zscore_entry:
                self.last_signal_time[key] = now
                self.logger.info(
                    f"StatArb Sinyal: {pair.sym_a} LONG / {pair.sym_b} SHORT | "
                    f"Z={zscore:.2f} | Corr={pair.correlation:.3f}"
                )
                await self.redis_mgr.publish('trading_signals', {
                    'symbol': pair.sym_a,
                    'signal': 'LONG',
                    'confidence': min(abs(zscore) / 3.0, 0.8),
                    'sender': 'StatArb',
                })

    async def listen_redis(self) -> None:
        """Redis'ten piyasa verisi dinler."""
        await self.redis_mgr.connect()
        pubsub = await self.redis_mgr.subscribe('market_data')
        self.logger.info("StatArb motoru Redis 'market_data' kanalını dinlemeye başladı.")
        
        while self.running:
            try:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.1)
                if message and message['type'] == 'message':
                    data = json.loads(message['data'])
                    await self.process_market_data(data)
                
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"Redis dinleme hatası: {e}")
                await asyncio.sleep(1)

    async def start(self) -> None:
        """Motoru başlatır."""
        self.running = True
        try:
            await self.listen_redis()
        finally:
            await self.redis_mgr.close()


def run_arbitrage_engine() -> None:
    """Multiprocessing ile çağrılacak giriş noktası."""
    logger = setup_logger()
    logger.info("İstatistiksel Arbitraj (Pairs Trading) başlatılıyor...")
    
    engine = ArbitrageEngine(logger)
    
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    try:
        loop.run_until_complete(engine.start())
    except KeyboardInterrupt:
        logger.info("StatArb manuel kapatıldı.")
    finally:
        engine.running = False
        loop.close()
