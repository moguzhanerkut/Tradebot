"""
Piyasa Rejim Tespit Motoru
============================
Piyasanın hangi modda olduğunu belirler:
- TRENDING: Güçlü trend (Hurst > 0.55)
- MEAN_REVERTING: Yatay/düzeltme (Hurst < 0.45)
- VOLATILE: Yüksek volatilite rejimi
- RANDOM: Rastgele yürüyüş (H ≈ 0.5)

Hurst Exponent + GARCH(1,1) volatilite modellemesi kullanır.
"""
import numpy as np
import logging
import time
from typing import Dict, Optional, Tuple
from collections import deque
from enum import Enum

logger = logging.getLogger(__name__)


class MarketRegime(Enum):
    """Piyasa rejim tipleri."""
    TRENDING = "TRENDING"
    MEAN_REVERTING = "MEAN_REVERTING"
    VOLATILE = "VOLATILE"
    RANDOM = "RANDOM"
    UNKNOWN = "UNKNOWN"


class RegimeDetector:
    """Hurst Exponent ve GARCH bazlı piyasa rejimi sınıflandırıcı."""
    
    def __init__(self, hurst_window: int = 100,
                 trending_threshold: float = 0.55,
                 mean_revert_threshold: float = 0.45,
                 vol_high_pctile: int = 80,
                 vol_low_pctile: int = 20,
                 update_interval: int = 60) -> None:
        
        self.hurst_window = hurst_window
        self.trending_threshold = trending_threshold
        self.mean_revert_threshold = mean_revert_threshold
        self.vol_high_pctile = vol_high_pctile
        self.vol_low_pctile = vol_low_pctile
        self.update_interval = update_interval
        
        # Sembol bazlı durum
        self.price_history: Dict[str, deque] = {}
        self.regimes: Dict[str, MarketRegime] = {}
        self.hurst_values: Dict[str, float] = {}
        self.volatility_values: Dict[str, float] = {}
        self.garch_sigma: Dict[str, float] = {}
        self.last_update: Dict[str, float] = {}
        
        # Volatilite dağılımı (yüzdelik hesabı için)
        self.vol_history: deque = deque(maxlen=1000)
        
        logger.info(
            f"Rejim Detektörü başlatıldı | "
            f"Hurst pencere: {hurst_window} | "
            f"Trend eşik: >{trending_threshold} | "
            f"MR eşik: <{mean_revert_threshold}"
        )
    
    @staticmethod
    def calculate_hurst_exponent(prices: np.ndarray) -> float:
        """
        Hurst Exponent (R/S Analizi)
        ==============================
        H > 0.5: Trending (kalıcı hareket, momentum)
        H ≈ 0.5: Rastgele yürüyüş (Random Walk)
        H < 0.5: Mean-reverting (ortalamaya dönüş, kontra-trend)
        
        Klasik Rescaled Range (R/S) yöntemi kullanılır.
        """
        n = len(prices)
        if n < 20:
            return 0.5  # Yetersiz veri
        
        # Log getiriler
        log_returns = np.diff(np.log(prices + 1e-10))
        
        # Farklı alt-pencere boyutları
        max_k = min(n // 4, 50)
        min_k = 10
        
        if max_k <= min_k:
            return 0.5
        
        sizes = []
        rs_values = []
        
        for k in range(min_k, max_k + 1, 2):
            # Alt-pencerelere böl
            num_windows = len(log_returns) // k
            if num_windows < 1:
                continue
            
            rs_list = []
            for i in range(num_windows):
                window = log_returns[i * k:(i + 1) * k]
                mean_r = np.mean(window)
                deviations = np.cumsum(window - mean_r)
                R = np.max(deviations) - np.min(deviations)
                S = np.std(window, ddof=1) + 1e-10
                rs_list.append(R / S)
            
            if rs_list:
                sizes.append(k)
                rs_values.append(np.mean(rs_list))
        
        if len(sizes) < 3:
            return 0.5
        
        # Log-log regresyon: log(R/S) = H * log(n)
        log_sizes = np.log(np.array(sizes, dtype=np.float64))
        log_rs = np.log(np.array(rs_values, dtype=np.float64) + 1e-10)
        
        # Doğrusal regresyon (en küçük kareler)
        coeffs = np.polyfit(log_sizes, log_rs, 1)
        hurst = coeffs[0]
        
        # Sınırla (fiziksel anlamlılık: 0 < H < 1)
        hurst = max(0.01, min(hurst, 0.99))
        
        return float(hurst)
    
    def calculate_garch_volatility(self, symbol: str, 
                                     returns: np.ndarray) -> float:
        """
        GARCH(1,1) — Koşullu Varyans Tahmini
        =======================================
        σ²_t = ω + α * ε²_{t-1} + β * σ²_{t-1}
        
        Tipik kripto parametreleri:
        ω = 0.00001, α = 0.1, β = 0.85
        """
        if len(returns) < 10:
            return float(np.std(returns))
        
        # GARCH(1,1) parametreleri
        omega = 1e-5
        alpha = 0.10
        beta = 0.85
        
        # Başlangıç varyansı
        sigma2 = float(np.var(returns[:20])) if len(returns) >= 20 else float(np.var(returns))
        
        prev_sigma = self.garch_sigma.get(symbol)
        if prev_sigma is not None:
            sigma2 = prev_sigma ** 2
        
        # GARCH güncelleme (son getiri ile)
        epsilon = returns[-1]
        sigma2 = omega + alpha * (epsilon ** 2) + beta * sigma2
        
        sigma = np.sqrt(max(sigma2, 1e-10))
        self.garch_sigma[symbol] = float(sigma)
        
        return float(sigma)
    
    def detect_regime(self, symbol: str, price: float) -> MarketRegime:
        """
        Sembol için piyasa rejimini tespit eder.
        Sonucu önbelleğe alır ve belirli aralıklarla günceller.
        """
        now = time.time()
        
        # Fiyat geçmişini güncelle
        if symbol not in self.price_history:
            self.price_history[symbol] = deque(maxlen=500)
            self.last_update[symbol] = 0
        
        self.price_history[symbol].append(price)
        
        # Güncelleme aralığı kontrolü
        if now - self.last_update.get(symbol, 0) < self.update_interval:
            return self.regimes.get(symbol, MarketRegime.UNKNOWN)
        
        self.last_update[symbol] = now
        
        prices = np.array(list(self.price_history[symbol]), dtype=np.float64)
        
        if len(prices) < self.hurst_window:
            return MarketRegime.UNKNOWN
        
        # 1. Hurst Exponent hesapla
        hurst = self.calculate_hurst_exponent(prices[-self.hurst_window:])
        self.hurst_values[symbol] = hurst
        
        # 2. GARCH volatilite hesapla
        log_returns = np.diff(np.log(prices[-self.hurst_window:] + 1e-10))
        vol = self.calculate_garch_volatility(symbol, log_returns)
        self.volatility_values[symbol] = vol
        self.vol_history.append(vol)
        
        # 3. Volatilite yüzdelik hesabı
        vol_arr = np.array(list(self.vol_history))
        vol_high = np.percentile(vol_arr, self.vol_high_pctile) if len(vol_arr) > 10 else vol * 1.5
        vol_low = np.percentile(vol_arr, self.vol_low_pctile) if len(vol_arr) > 10 else vol * 0.5
        
        # 4. Rejim sınıflandırması
        if vol > vol_high:
            regime = MarketRegime.VOLATILE
        elif hurst > self.trending_threshold:
            regime = MarketRegime.TRENDING
        elif hurst < self.mean_revert_threshold:
            regime = MarketRegime.MEAN_REVERTING
        else:
            regime = MarketRegime.RANDOM
        
        # Önceki rejimden farklıysa logla
        prev_regime = self.regimes.get(symbol)
        if prev_regime != regime:
            logger.info(
                f"[{symbol}] Rejim değişimi: {prev_regime} → {regime.value} "
                f"(H={hurst:.3f}, Vol={vol:.6f})"
            )
        
        self.regimes[symbol] = regime
        return regime
    
    def get_regime(self, symbol: str) -> MarketRegime:
        """Sembol için önbellekteki rejimi döndürür."""
        return self.regimes.get(symbol, MarketRegime.UNKNOWN)
    
    def get_strategy_weights(self, regime: MarketRegime) -> dict:
        """
        Rejime göre strateji ağırlıklarını döndürür.
        Momentum ve mean-reversion sinyallerinin birleştirilmesinde kullanılır.
        """
        if regime == MarketRegime.TRENDING:
            return {'momentum': 0.8, 'mean_reversion': 0.1, 'breakout': 0.1}
        elif regime == MarketRegime.MEAN_REVERTING:
            return {'momentum': 0.1, 'mean_reversion': 0.7, 'breakout': 0.2}
        elif regime == MarketRegime.VOLATILE:
            return {'momentum': 0.3, 'mean_reversion': 0.2, 'breakout': 0.5}
        elif regime == MarketRegime.RANDOM:
            return {'momentum': 0.3, 'mean_reversion': 0.3, 'breakout': 0.4}
        else:
            return {'momentum': 0.33, 'mean_reversion': 0.33, 'breakout': 0.34}
    
    def get_all_regimes(self) -> Dict[str, dict]:
        """Tüm sembollerin rejim bilgilerini döndürür."""
        result = {}
        for symbol in self.regimes:
            result[symbol] = {
                'regime': self.regimes[symbol].value,
                'hurst': self.hurst_values.get(symbol, 0.5),
                'volatility': self.volatility_values.get(symbol, 0.0),
                'garch_sigma': self.garch_sigma.get(symbol, 0.0),
            }
        return result
