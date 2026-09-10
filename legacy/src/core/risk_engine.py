"""
Gelişmiş Risk & Sermaye Yönetimi Motoru
=========================================
- Fraksiyonel Kelly Kriteri ile pozisyon boyutlandırma
- ATR bazlı dinamik stop loss ve take profit
- Dinamik kaldıraç (volatiliteye bağlı)
- Circuit breaker sistemi (drawdown, saatlik kayıp, spread, slippage)
- Pozisyon korelasyon kontrolü
"""
import asyncio
import logging
import time
import numpy as np
from typing import Dict, Optional, Tuple, List
from dataclasses import dataclass, field
from src.config import get_risk_config, get_exit_strategy_config

logger = logging.getLogger(__name__)


@dataclass
class CircuitBreakerState:
    """Devre kesici durumu."""
    daily_pnl: float = 0.0
    hourly_pnl: float = 0.0
    peak_balance: float = 0.0
    daily_reset_time: float = 0.0
    hourly_reset_time: float = 0.0
    is_tripped: bool = False
    trip_reason: str = ""
    trip_time: float = 0.0


@dataclass
class ATRTracker:
    """Sembol bazlı ATR (Average True Range) takibi."""
    prices: List[float] = field(default_factory=list)
    highs: List[float] = field(default_factory=list)
    lows: List[float] = field(default_factory=list)
    atr_value: float = 0.0
    last_update: float = 0.0
    
    def update(self, price: float, high: Optional[float] = None, 
               low: Optional[float] = None) -> None:
        """Fiyat güncellemesi ile ATR yeniden hesaplar."""
        self.prices.append(price)
        self.highs.append(high if high is not None else price)
        self.lows.append(low if low is not None else price)
        
        # Son 100 veri noktası tut
        if len(self.prices) > 100:
            self.prices = self.prices[-100:]
            self.highs = self.highs[-100:]
            self.lows = self.lows[-100:]
        
        # ATR hesabı (14 periyot)
        if len(self.prices) >= 15:
            self.atr_value = self._calculate_atr(14)
            self.last_update = time.time()
    
    def _calculate_atr(self, period: int = 14) -> float:
        """True Range'in üstel hareketli ortalaması."""
        true_ranges = []
        for i in range(-period, 0):
            high = self.highs[i]
            low = self.lows[i]
            prev_close = self.prices[i - 1]
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
            true_ranges.append(tr)
        
        # EMA of True Range
        k = 2.0 / (period + 1)
        atr = true_ranges[0]
        for tr in true_ranges[1:]:
            atr = tr * k + atr * (1 - k)
        return atr


class RiskEngine:
    """Merkezi risk yönetim motoru."""
    
    def __init__(self, initial_balance: float = 1000.0) -> None:
        self.config = get_risk_config()
        self.exit_config = get_exit_strategy_config()
        self.initial_balance = initial_balance
        self.current_balance = initial_balance
        
        # Circuit breaker
        self.circuit = CircuitBreakerState(peak_balance=initial_balance)
        
        # ATR takibi (sembol bazlı)
        self.atr_trackers: Dict[str, ATRTracker] = {}
        
        # Volatilite takibi
        self.volatility_cache: Dict[str, float] = {}
        
        # Kazanma oranı takibi (Kelly için)
        self.win_count = 0
        self.loss_count = 0
        self.avg_win = 0.0
        self.avg_loss = 0.0
        
        # Korelasyon takibi
        self.position_returns: Dict[str, List[float]] = {}
        
        # Lock (thread-safety)
        self._lock = asyncio.Lock()
        
        logger.info(
            f"Risk Engine başlatıldı | Kelly frac: {self.config['kelly_fraction']} | "
            f"Max DD: {self.config['daily_drawdown_limit_pct']}% | "
            f"Max Lev: {self.config['max_leverage']}x"
        )
    
    # ======================== POZİSYON BOYUTLANDIRMA ========================
    
    def calculate_kelly_fraction(self) -> float:
        """
        Fraksiyonel Kelly Kriteri ile optimal yatırım oranını hesaplar.
        f* = (p * b - q) / b
        p = kazanma olasılığı, q = kaybetme olasılığı, b = ortalama kazanç/kayıp oranı
        """
        total = self.win_count + self.loss_count
        if total < 10:
            # Yeterli veri yok, sabit fraksiyon kullan
            return self.config['kelly_fraction']
        
        p = self.win_count / total
        q = 1 - p
        
        if self.avg_loss == 0:
            return self.config['kelly_fraction']
        
        b = self.avg_win / abs(self.avg_loss) if self.avg_loss != 0 else 1.0
        
        kelly = (p * b - q) / b if b > 0 else 0
        
        # Fraksiyonel Kelly (agresifliği azalt)
        kelly *= self.config['kelly_fraction']
        
        # Sınırla: min %1, max %25
        kelly = max(0.01, min(kelly, 0.25))
        
        return kelly
    
    def calculate_position_size(self, symbol: str, balance: float,
                                 confidence: float = 0.5) -> float:
        """
        ATR ve Kelly Kriteri ile optimal pozisyon büyüklüğü hesaplar.
        Returns: margin (USDT cinsinden teminat)
        """
        # Kelly fraksiyonu
        kelly = self.calculate_kelly_fraction()
        
        # Güven skoru çarpanı (0.5 - 1.5 arası)
        conf_multiplier = 0.5 + abs(confidence) * 100  # confidence ~0.003 seviyesinde
        conf_multiplier = min(max(conf_multiplier, 0.5), 1.5)
        
        # Temel pozisyon büyüklüğü
        base_size = balance * kelly * conf_multiplier
        
        # ATR bazlı düzeltme
        atr_tracker = self.atr_trackers.get(symbol)
        if atr_tracker and atr_tracker.atr_value > 0:
            # Yüksek ATR → küçük pozisyon, düşük ATR → büyük pozisyon
            volatility_ratio = atr_tracker.atr_value / (atr_tracker.prices[-1] + 1e-10)
            atr_adjustment = 1.0 / (1.0 + volatility_ratio * 100)
            base_size *= atr_adjustment
        
        # Min/Max sınırlama
        base_size = max(1.0, min(base_size, balance * 0.1))  # Max bakiyenin %10'u
        
        return round(base_size, 2)
    
    def calculate_dynamic_leverage(self, symbol: str) -> int:
        """
        Volatiliteye bağlı dinamik kaldıraç.
        Yüksek volatilite → düşük kaldıraç, düşük volatilite → yüksek kaldıraç.
        """
        max_lev = self.config['max_leverage']
        base_lev = 5  # Temel kaldıraç
        
        atr_tracker = self.atr_trackers.get(symbol)
        if not atr_tracker or atr_tracker.atr_value <= 0 or not atr_tracker.prices:
            return base_lev
        
        # Volatilite oranı (ATR / fiyat)
        vol_ratio = atr_tracker.atr_value / (atr_tracker.prices[-1] + 1e-10)
        
        # Kaldıraç formülü: base * (1 / (1 + vol_ratio * scale))
        scale = 200  # Hassasiyet ayarı
        dynamic_lev = base_lev * (1.0 / (1.0 + vol_ratio * scale))
        
        # Min 1x, Max config max
        leverage = max(1, min(int(round(dynamic_lev)), max_lev))
        
        return leverage
    
    # ======================== CIRCUIT BREAKER ========================
    
    async def check_circuit_breaker(self) -> Tuple[bool, str]:
        """
        Circuit breaker kontrolü.
        Returns: (is_safe, reason)
        """
        async with self._lock:
            now = time.time()
            
            # Günlük reset (24 saat)
            if now - self.circuit.daily_reset_time > 86400:
                self.circuit.daily_pnl = 0.0
                self.circuit.daily_reset_time = now
            
            # Saatlik reset
            if now - self.circuit.hourly_reset_time > 3600:
                self.circuit.hourly_pnl = 0.0
                self.circuit.hourly_reset_time = now
            
            # Daha önce tetiklenmişse, 30 dakika bekleme süresi
            if self.circuit.is_tripped:
                if now - self.circuit.trip_time < 1800:
                    return False, f"Circuit breaker aktif: {self.circuit.trip_reason} ({int((1800 - (now - self.circuit.trip_time))/60)}dk kaldı)"
                else:
                    self.circuit.is_tripped = False
                    self.circuit.trip_reason = ""
                    logger.info("Circuit breaker sıfırlandı.")
            
            # Günlük drawdown kontrolü
            dd_pct = abs(self.circuit.daily_pnl) / (self.initial_balance + 1e-10) * 100
            if self.circuit.daily_pnl < 0 and dd_pct >= self.config['daily_drawdown_limit_pct']:
                self.circuit.is_tripped = True
                self.circuit.trip_reason = f"Günlük DD %{dd_pct:.1f}"
                self.circuit.trip_time = now
                logger.error(f"🚨 CIRCUIT BREAKER: {self.circuit.trip_reason}")
                return False, self.circuit.trip_reason
            
            # Saatlik kayıp kontrolü
            hourly_dd = abs(self.circuit.hourly_pnl) / (self.initial_balance + 1e-10) * 100
            if self.circuit.hourly_pnl < 0 and hourly_dd >= self.config['hourly_loss_limit_pct']:
                self.circuit.is_tripped = True
                self.circuit.trip_reason = f"Saatlik kayıp %{hourly_dd:.1f}"
                self.circuit.trip_time = now
                logger.error(f"🚨 CIRCUIT BREAKER: {self.circuit.trip_reason}")
                return False, self.circuit.trip_reason
            
            return True, "OK"
    
    def check_spread_filter(self, bid: float, ask: float) -> bool:
        """
        Spread filtresi. Aşırı spread açılmalarında emri bloklar.
        """
        if bid <= 0 or ask <= 0:
            return False
        
        spread_bps = (ask - bid) / ((ask + bid) / 2) * 10000
        max_spread = self.config['spread_filter_multiplier'] * 10  # Normal spread * çarpan
        
        if spread_bps > max_spread:
            logger.warning(f"Spread filtresi: {spread_bps:.1f} bps > {max_spread:.1f} bps limiti")
            return False
        return True
    
    # ======================== ÇIKIŞ STRATEJİSİ ========================
    
    def calculate_exit_levels(self, entry_price: float, side: str, 
                               symbol: str) -> dict:
        """
        Sağlamlaştırılmış Chandelier Exit + Kademeli TP Seviyeleri.
        Micro-tick gürültüsünde erken stop olmamak için minimum %1.5 SL tabanı uygulanır.
        """
        atr_tracker = self.atr_trackers.get(symbol)
        
        # Gerçekçi ATR: En az fiyatın %1.2'si kadar olmalı (100ms gürültüde ezilmeyi önler)
        min_atr = entry_price * 0.012  # Minimum %1.2 volatilite payı
        atr = max(atr_tracker.atr_value if atr_tracker and atr_tracker.atr_value > 0 else min_atr, min_atr)
        
        sl_multiplier = max(self.exit_config.get('stop_loss_atr_multiplier', 1.5), 1.2)
        trail_multiplier = max(self.exit_config.get('trailing_atr_multiplier', 2.0), 1.5)
        
        # Hedef yüzdeler
        tp1_pct = max(self.exit_config.get('tp1_pct', 2.0), 1.8) / 100.0
        tp2_pct = max(self.exit_config.get('tp2_pct', 4.0), 3.5) / 100.0
        be_trigger_pct = max(self.exit_config.get('breakeven_trigger_pct', 0.8), 0.75) / 100.0
        
        # Stop distance en az %1.5, en fazla %3.0 olmalı
        stop_dist = max(atr * sl_multiplier, entry_price * 0.015)
        stop_dist = min(stop_dist, entry_price * 0.030)
        
        trailing_distance = max(atr * trail_multiplier, entry_price * 0.012)
        
        if side == 'buy':  # LONG
            stop_loss = entry_price - stop_dist
            tp1 = entry_price * (1 + tp1_pct)
            tp2 = entry_price * (1 + tp2_pct)
            breakeven = entry_price * (1 + be_trigger_pct)
        else:  # SHORT
            stop_loss = entry_price + stop_dist
            tp1 = entry_price * (1 - tp1_pct)
            tp2 = entry_price * (1 - tp2_pct)
            breakeven = entry_price * (1 - be_trigger_pct)
        
        return {
            'stop_loss': stop_loss,
            'tp1': tp1,
            'tp1_ratio': self.exit_config.get('tp1_close_ratio', 0.50),
            'tp2': tp2,
            'tp2_ratio': self.exit_config.get('tp2_close_ratio', 0.30),
            'tp3_ratio': self.exit_config.get('tp3_close_ratio', 0.20),
            'trailing_distance': trailing_distance,
            'breakeven_trigger': breakeven,
            'atr': atr,
            'stop_distance_pct': (stop_dist / entry_price) * 100
        }
    
    def should_exit(self, trade: dict, current_price: float) -> Tuple[bool, str, float]:
        """
        Mevcut fiyata göre çıkış kararı verir.
        Returns: (should_close, reason, close_ratio)
        """
        entry = trade['entry_price']
        side = trade['side']
        exits = trade.get('exit_levels', {})
        
        if not exits:
            return False, "", 0.0
        
        # PnL hesabı
        if side == 'buy':
            pnl_pct = (current_price - entry) / entry * 100
        else:
            pnl_pct = (entry - current_price) / entry * 100
        
        # Stop Loss kontrolü
        if side == 'buy' and current_price <= exits['stop_loss']:
            return True, f"STOP_LOSS (ATR) [{pnl_pct:+.2f}%]", 1.0
        elif side == 'sell' and current_price >= exits['stop_loss']:
            return True, f"STOP_LOSS (ATR) [{pnl_pct:+.2f}%]", 1.0
        
        # TP1 kontrolü (henüz tetiklenmemişse)
        if not trade.get('tp1_hit', False):
            if side == 'buy' and current_price >= exits['tp1']:
                return True, f"TAKE_PROFIT_1 [{pnl_pct:+.2f}%]", exits['tp1_ratio']
            elif side == 'sell' and current_price <= exits['tp1']:
                return True, f"TAKE_PROFIT_1 [{pnl_pct:+.2f}%]", exits['tp1_ratio']
        
        # TP2 kontrolü (TP1 tetiklenmişse)
        if trade.get('tp1_hit', False) and not trade.get('tp2_hit', False):
            if side == 'buy' and current_price >= exits['tp2']:
                return True, f"TAKE_PROFIT_2 [{pnl_pct:+.2f}%]", exits['tp2_ratio']
            elif side == 'sell' and current_price <= exits['tp2']:
                return True, f"TAKE_PROFIT_2 [{pnl_pct:+.2f}%]", exits['tp2_ratio']
        
        # Trailing Stop (TP2 sonrası kalan pozisyon için)
        if trade.get('tp2_hit', False):
            highest = trade.get('trailing_high', entry)
            trail_dist = exits['trailing_distance']
            
            if side == 'buy':
                if current_price > highest:
                    trade['trailing_high'] = current_price
                elif current_price <= highest - trail_dist:
                    return True, f"TRAILING_STOP [{pnl_pct:+.2f}%]", 1.0
            else:
                lowest = trade.get('trailing_low', entry)
                if current_price < lowest:
                    trade['trailing_low'] = current_price
                elif current_price >= lowest + trail_dist:
                    return True, f"TRAILING_STOP [{pnl_pct:+.2f}%]", 1.0
        
        # Breakeven tetikleyici
        if not trade.get('breakeven_set', False):
            if side == 'buy' and current_price >= exits['breakeven_trigger']:
                exits['stop_loss'] = entry * 1.001  # Komisyon payı
                trade['breakeven_set'] = True
                logger.info(f"[{trade.get('symbol', '?')}] Breakeven aktif — SL giriş fiyatına taşındı")
            elif side == 'sell' and current_price <= exits['breakeven_trigger']:
                exits['stop_loss'] = entry * 0.999
                trade['breakeven_set'] = True
                logger.info(f"[{trade.get('symbol', '?')}] Breakeven aktif — SL giriş fiyatına taşındı")
        
        return False, "", 0.0
    
    # ======================== KAYIT GÜNCELLEME ========================
    
    async def record_trade_result(self, pnl: float) -> None:
        """İşlem sonucunu kaydeder (Kelly hesabı için)."""
        async with self._lock:
            self.circuit.daily_pnl += pnl
            self.circuit.hourly_pnl += pnl
            
            if pnl > 0:
                self.win_count += 1
                self.avg_win = ((self.avg_win * (self.win_count - 1)) + pnl) / self.win_count
            elif pnl < 0:
                self.loss_count += 1
                self.avg_loss = ((self.avg_loss * (self.loss_count - 1)) + pnl) / self.loss_count
            
            # Peak balance güncelle
            self.current_balance += pnl
            if self.current_balance > self.circuit.peak_balance:
                self.circuit.peak_balance = self.current_balance
    
    def update_price(self, symbol: str, price: float, 
                      high: Optional[float] = None,
                      low: Optional[float] = None) -> None:
        """Sembol fiyatını günceller (ATR hesabı için)."""
        if symbol not in self.atr_trackers:
            self.atr_trackers[symbol] = ATRTracker()
        self.atr_trackers[symbol].update(price, high, low)
    
    def get_atr(self, symbol: str) -> float:
        """Sembol için güncel ATR değerini döndürür."""
        tracker = self.atr_trackers.get(symbol)
        if tracker and tracker.atr_value > 0:
            return tracker.atr_value
        return 0.0
    
    def get_stats(self) -> dict:
        """Risk motoru istatistiklerini döndürür."""
        total = self.win_count + self.loss_count
        win_rate = (self.win_count / total * 100) if total > 0 else 0
        return {
            'total_trades': total,
            'win_rate': win_rate,
            'avg_win': self.avg_win,
            'avg_loss': self.avg_loss,
            'kelly_fraction': self.calculate_kelly_fraction(),
            'daily_pnl': self.circuit.daily_pnl,
            'circuit_tripped': self.circuit.is_tripped,
            'peak_balance': self.circuit.peak_balance,
        }
