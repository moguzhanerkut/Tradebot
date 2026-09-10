"""
Quantitative Performance Analyzer & Metrics Engine
=====================================================
Kantitatif ticaret stratejileri için performans ölçüm ve analiz modülü:
- Sharpe, Sortino, Calmar Ratio
- Max Drawdown (MDD) & Drawdown Duration
- Profit Factor, Win/Loss Oranı, Risk-Reward Expectancy
- Trade Log ve Portföy Equity Raporlaması
"""
import numpy as np
import pandas as pd
from typing import List, Dict, Any, Optional


class PerformanceAnalyzer:
    """Kantitatif portföy ve strateji performans değerlendirici."""

    @staticmethod
    def calculate_metrics(pnl_list: List[float], equity_curve: List[float], initial_balance: float = 1000.0) -> Dict[str, Any]:
        """Tüm kantitatif metrikleri hesaplar."""
        if not pnl_list:
            return {
                "total_trades": 0,
                "win_rate_pct": 0.0,
                "profit_factor": 0.0,
                "sharpe_ratio": 0.0,
                "sortino_ratio": 0.0,
                "calmar_ratio": 0.0,
                "max_drawdown_pct": 0.0,
                "expectancy_usd": 0.0,
                "net_profit_usd": 0.0,
                "net_profit_pct": 0.0
            }

        pnls = np.array(pnl_list, dtype=np.float64)
        equities = np.array(equity_curve, dtype=np.float64) if equity_curve else np.array([initial_balance + np.cumsum(pnls)])

        wins = pnls[pnls > 0]
        losses = pnls[pnls < 0]

        total_trades = len(pnls)
        winning_trades = len(wins)
        losing_trades = len(losses)
        win_rate = (winning_trades / total_trades) * 100 if total_trades > 0 else 0.0

        gross_profit = float(np.sum(wins)) if len(wins) > 0 else 0.0
        gross_loss = float(abs(np.sum(losses))) if len(losses) > 0 else 0.0
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (gross_profit if gross_profit > 0 else 0.0)

        net_profit = float(np.sum(pnls))
        net_profit_pct = (net_profit / initial_balance) * 100

        # Drawdown hesabı
        running_max = np.maximum.accumulate(equities)
        drawdowns = (running_max - equities) / running_max * 100
        max_dd_pct = float(np.max(drawdowns)) if len(drawdowns) > 0 else 0.0

        # Getiri serisi ve Sharpe / Sortino
        returns = np.diff(equities) / (equities[:-1] + 1e-10) if len(equities) > 1 else np.array([0.0])
        mean_ret = np.mean(returns) if len(returns) > 0 else 0.0
        std_ret = np.std(returns) if len(returns) > 0 else 1e-10

        annual_factor = np.sqrt(365 * 24 * 60)  # Dakikalık getiri yıllıklandırma yaklaşımı
        sharpe = float((mean_ret / (std_ret + 1e-10)) * np.sqrt(365)) if len(returns) > 1 else 0.0

        downside_returns = returns[returns < 0]
        downside_std = np.std(downside_returns) if len(downside_returns) > 0 else 1e-10
        sortino = float((mean_ret / (downside_std + 1e-10)) * np.sqrt(365)) if len(returns) > 1 else 0.0

        calmar = (net_profit_pct / max_dd_pct) if max_dd_pct > 0 else 0.0
        expectancy = net_profit / total_trades if total_trades > 0 else 0.0

        return {
            "total_trades": total_trades,
            "winning_trades": winning_trades,
            "losing_trades": losing_trades,
            "win_rate_pct": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2),
            "gross_profit": round(gross_profit, 2),
            "gross_loss": round(gross_loss, 2),
            "net_profit_usd": round(net_profit, 2),
            "net_profit_pct": round(net_profit_pct, 2),
            "max_drawdown_pct": round(max_dd_pct, 2),
            "sharpe_ratio": round(sharpe, 2),
            "sortino_ratio": round(sortino, 2),
            "calmar_ratio": round(calmar, 2),
            "expectancy_usd": round(expectancy, 4)
        }
