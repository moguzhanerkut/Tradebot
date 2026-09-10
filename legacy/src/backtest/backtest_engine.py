"""
Event-Driven Backtest Motoru
================================
- Tick veya mum bazlı simülasyon
- Komisyon, slippage, latency simülasyonu
- Look-ahead bias koruması
- Walk-Forward Analysis (WFA) desteği
"""
import numpy as np
import pandas as pd
import logging
import time
from typing import Dict, List, Optional, Tuple, Callable
from dataclasses import dataclass, field
from datetime import datetime
from src.models.feature_engineering import FeatureEngineer, NUM_FEATURES
from src.core.risk_engine import RiskEngine

logger = logging.getLogger(__name__)


@dataclass
class BacktestTrade:
    """Backtest işlem kaydı."""
    symbol: str
    side: str  # 'buy' or 'sell'
    entry_price: float
    entry_time: datetime
    size: float
    leverage: int
    margin: float
    exit_price: float = 0.0
    exit_time: Optional[datetime] = None
    pnl: float = 0.0
    fee: float = 0.0
    reason: str = ""
    status: str = "open"


@dataclass
class BacktestResult:
    """Backtest sonuçları."""
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    total_pnl: float = 0.0
    total_fees: float = 0.0
    max_drawdown: float = 0.0
    max_drawdown_pct: float = 0.0
    sharpe_ratio: float = 0.0
    sortino_ratio: float = 0.0
    profit_factor: float = 0.0
    win_rate: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    expectancy: float = 0.0
    max_consecutive_wins: int = 0
    max_consecutive_losses: int = 0
    equity_curve: List[float] = field(default_factory=list)
    trades: List[BacktestTrade] = field(default_factory=list)
    daily_returns: List[float] = field(default_factory=list)


class BacktestEngine:
    """
    Event-driven backtesting framework.
    Look-ahead bias koruması: sadece geçmiş veriler kullanılır.
    """
    
    def __init__(self, initial_balance: float = 1000.0,
                 fee_pct: float = 0.001,
                 max_margin: float = 10.0,
                 slippage_bps: float = 5.0) -> None:
        
        self.initial_balance = initial_balance
        self.balance = initial_balance
        self.fee_pct = fee_pct
        self.max_margin = max_margin
        self.slippage_bps = slippage_bps
        
        # Risk engine
        self.risk_engine = RiskEngine(initial_balance=initial_balance)
        
        # Feature engineering
        self.fe = FeatureEngineer(window_size=60)
        
        # Aktif pozisyonlar
        self.active_trades: Dict[str, BacktestTrade] = {}
        self.closed_trades: List[BacktestTrade] = []
        
        # Equity curve
        self.equity_curve: List[float] = [initial_balance]
        self.peak_balance = initial_balance
        self.max_drawdown = 0.0
        
        # Günlük getiri takibi
        self.daily_pnl: float = 0.0
        self.daily_returns: List[float] = []
        self.last_day: Optional[int] = None
    
    def _apply_slippage(self, price: float, side: str) -> float:
        """Slippage simülasyonu."""
        slip = price * self.slippage_bps / 10000
        if side == 'buy':
            return price + slip  # Alırken daha pahalı
        else:
            return price - slip  # Satarken daha ucuz
    
    def open_position(self, symbol: str, side: str, price: float,
                       timestamp: datetime, confidence: float = 0.5) -> bool:
        """Pozisyon açar."""
        if symbol in self.active_trades:
            return False
        
        # Risk engine ile kaldıraç ve pozisyon büyüklüğü
        leverage = self.risk_engine.calculate_dynamic_leverage(symbol)
        margin = self.risk_engine.calculate_position_size(
            symbol, self.balance, confidence
        )
        margin = min(margin, self.max_margin, self.balance * 0.1)
        
        if margin <= 0 or self.balance <= margin:
            return False
        
        exec_price = self._apply_slippage(price, side)
        position_size_usd = margin * leverage
        amount = position_size_usd / exec_price
        fee = position_size_usd * self.fee_pct
        
        self.balance -= (margin + fee)
        
        trade = BacktestTrade(
            symbol=symbol,
            side=side,
            entry_price=exec_price,
            entry_time=timestamp,
            size=amount,
            leverage=leverage,
            margin=margin,
            fee=fee,
        )
        
        # Çıkış seviyeleri
        exit_levels = self.risk_engine.calculate_exit_levels(exec_price, side, symbol)
        trade.__dict__['exit_levels'] = exit_levels
        trade.__dict__['tp1_hit'] = False
        trade.__dict__['tp2_hit'] = False
        trade.__dict__['breakeven_set'] = False
        trade.__dict__['trailing_high'] = exec_price
        trade.__dict__['trailing_low'] = exec_price
        
        self.active_trades[symbol] = trade
        return True
    
    def close_position(self, symbol: str, price: float,
                        timestamp: datetime, reason: str = "",
                        close_ratio: float = 1.0) -> Optional[float]:
        """Pozisyon kapatır."""
        if symbol not in self.active_trades:
            return None
        
        trade = self.active_trades[symbol]
        exec_price = self._apply_slippage(price, 
                                           'sell' if trade.side == 'buy' else 'buy')
        
        close_size = trade.size * close_ratio
        
        # PnL
        price_diff = exec_price - trade.entry_price
        if trade.side == 'sell':
            price_diff = -price_diff
        
        raw_pnl = price_diff * close_size
        exit_fee = exec_price * close_size * self.fee_pct
        net_pnl = raw_pnl - exit_fee
        
        # Bakiye güncelle
        margin_return = trade.margin * close_ratio
        self.balance += (margin_return + raw_pnl - exit_fee)
        
        # Equity curve
        self.equity_curve.append(self.balance)
        
        # Peak/Drawdown
        if self.balance > self.peak_balance:
            self.peak_balance = self.balance
        dd = (self.peak_balance - self.balance) / self.peak_balance * 100
        if dd > self.max_drawdown:
            self.max_drawdown = dd
        
        # Günlük PnL
        self.daily_pnl += net_pnl
        
        if close_ratio >= 1.0:
            trade.exit_price = exec_price
            trade.exit_time = timestamp
            trade.pnl = net_pnl
            trade.fee += exit_fee
            trade.reason = reason
            trade.status = "closed"
            self.closed_trades.append(trade)
            del self.active_trades[symbol]
        else:
            trade.size *= (1 - close_ratio)
            trade.margin *= (1 - close_ratio)
        
        return net_pnl
    
    def check_exits(self, symbol: str, current_price: float, 
                     timestamp: datetime) -> None:
        """Risk engine ile çıkış kontrolü."""
        if symbol not in self.active_trades:
            return
        
        trade = self.active_trades[symbol]
        trade_dict = trade.__dict__
        
        should_close, reason, close_ratio = self.risk_engine.should_exit(
            trade_dict, current_price
        )
        
        if should_close:
            self.close_position(symbol, current_price, timestamp, reason, close_ratio)
    
    def update_day(self, day: int) -> None:
        """Gün değişiminde günlük getiriyi kaydet."""
        if self.last_day is not None and day != self.last_day:
            daily_return = self.daily_pnl / self.initial_balance
            self.daily_returns.append(daily_return)
            self.daily_pnl = 0.0
        self.last_day = day
    
    def run_backtest(self, data: pd.DataFrame, 
                      signal_func: Callable,
                      symbol: str = 'BTCUSDT') -> BacktestResult:
        """
        Ana backtest döngüsü.
        
        Args:
            data: DataFrame with columns ['timestamp', 'open', 'high', 'low', 'close', 'volume']
            signal_func: Fonksiyon(prices, features) -> ('LONG'/'SHORT'/'NEUTRAL', confidence)
            symbol: Sembol adı
        
        Returns:
            BacktestResult
        """
        logger.info(f"Backtest başlatılıyor: {symbol} | {len(data)} mum | Bakiye: {self.initial_balance}")
        
        close_prices = data['close'].values.astype(np.float64)
        
        # Feature hesaplama
        X_list, start_idx = FeatureEngineer.compute_training_features(
            close_prices, window_size=60, warmup=50
        )
        
        for i in range(len(X_list)):
            data_idx = start_idx + i
            if data_idx >= len(data):
                break
            
            row = data.iloc[data_idx]
            price = float(row['close'])
            ts = pd.to_datetime(row['timestamp'], unit='ms') if isinstance(row['timestamp'], (int, float)) else row['timestamp']
            
            # ATR güncelle
            self.risk_engine.update_price(
                symbol, price,
                float(row.get('high', price)),
                float(row.get('low', price))
            )
            
            # Gün takibi
            if hasattr(ts, 'day'):
                self.update_day(ts.day)
            
            # Çıkış kontrolü
            self.check_exits(symbol, price, ts)
            
            # Sinyal üret (look-ahead bias koruması: sadece i'ye kadar olan features)
            features = X_list[i]
            signal, confidence = signal_func(close_prices[:data_idx + 1], features)
            
            # Sinyal işle
            if signal == 'LONG' and symbol not in self.active_trades:
                self.open_position(symbol, 'buy', price, ts, confidence)
            elif signal == 'SHORT' and symbol not in self.active_trades:
                self.open_position(symbol, 'sell', price, ts, confidence)
            elif signal == 'NEUTRAL' and symbol in self.active_trades:
                pass  # Çıkış risk engine'e bırakılır
        
        # Kalan açık pozisyonları kapat
        for sym in list(self.active_trades.keys()):
            last_price = float(data.iloc[-1]['close'])
            self.close_position(sym, last_price, 
                              pd.to_datetime(data.iloc[-1]['timestamp'], unit='ms'),
                              "BACKTEST_END")
        
        return self._compile_results()
    
    def _compile_results(self) -> BacktestResult:
        """Backtest sonuçlarını derler."""
        result = BacktestResult()
        result.trades = self.closed_trades
        result.total_trades = len(self.closed_trades)
        result.equity_curve = self.equity_curve
        result.daily_returns = self.daily_returns
        
        if result.total_trades == 0:
            return result
        
        pnls = [t.pnl for t in self.closed_trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        
        result.winning_trades = len(wins)
        result.losing_trades = len(losses)
        result.total_pnl = sum(pnls)
        result.total_fees = sum(t.fee for t in self.closed_trades)
        result.max_drawdown_pct = self.max_drawdown
        result.win_rate = result.winning_trades / result.total_trades * 100
        result.avg_win = np.mean(wins) if wins else 0.0
        result.avg_loss = np.mean(losses) if losses else 0.0
        
        # Profit Factor
        gross_profit = sum(wins)
        gross_loss = abs(sum(losses))
        result.profit_factor = gross_profit / (gross_loss + 1e-10)
        
        # Expectancy
        result.expectancy = result.total_pnl / result.total_trades
        
        # Sharpe Ratio (günlük)
        if len(self.daily_returns) > 1:
            daily_arr = np.array(self.daily_returns)
            result.sharpe_ratio = float(
                np.mean(daily_arr) / (np.std(daily_arr) + 1e-10) * np.sqrt(365)
            )
            
            # Sortino Ratio (sadece negatif getiriler)
            negative_returns = daily_arr[daily_arr < 0]
            downside_std = np.std(negative_returns) + 1e-10 if len(negative_returns) > 0 else 1e-10
            result.sortino_ratio = float(
                np.mean(daily_arr) / downside_std * np.sqrt(365)
            )
        
        # Ardışık kazanç/kayıp
        streak_w, streak_l = 0, 0
        max_w, max_l = 0, 0
        for p in pnls:
            if p > 0:
                streak_w += 1
                streak_l = 0
            else:
                streak_l += 1
                streak_w = 0
            max_w = max(max_w, streak_w)
            max_l = max(max_l, streak_l)
        result.max_consecutive_wins = max_w
        result.max_consecutive_losses = max_l
        
        return result
    
    def print_report(self, result: BacktestResult) -> None:
        """Backtest sonuç raporunu yazdırır."""
        print("\n" + "=" * 70)
        print("  📊 BACKTEST SONUÇ RAPORU".center(70))
        print("=" * 70)
        print(f"  Başlangıç Bakiye:    {self.initial_balance:.2f} USDT")
        print(f"  Son Bakiye:          {self.balance:.2f} USDT")
        print(f"  Net Kâr/Zarar:       {result.total_pnl:+.2f} USDT ({result.total_pnl/self.initial_balance*100:+.2f}%)")
        print(f"  Toplam Komisyon:     {result.total_fees:.2f} USDT")
        print("-" * 70)
        print(f"  Toplam İşlem:        {result.total_trades}")
        print(f"  Kazanan:             {result.winning_trades} ({result.win_rate:.1f}%)")
        print(f"  Kaybeden:            {result.losing_trades}")
        print(f"  Ort. Kazanç:         {result.avg_win:+.4f} USDT")
        print(f"  Ort. Kayıp:          {result.avg_loss:+.4f} USDT")
        print(f"  Profit Factor:       {result.profit_factor:.2f}")
        print(f"  Expectancy:          {result.expectancy:+.4f} USDT/işlem")
        print("-" * 70)
        print(f"  Sharpe Ratio:        {result.sharpe_ratio:.2f}")
        print(f"  Sortino Ratio:       {result.sortino_ratio:.2f}")
        print(f"  Max Drawdown:        {result.max_drawdown_pct:.2f}%")
        print(f"  Max Ardışık Kazanç:  {result.max_consecutive_wins}")
        print(f"  Max Ardışık Kayıp:   {result.max_consecutive_losses}")
        print("=" * 70)
