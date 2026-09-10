"""
Monte Carlo Simülasyonu
========================
İşlem sırasını rastgele karıştırarak alternatif equity curve'ler üretir.
%95 güven aralığında beklenen drawdown ve getiri tahmini.
Overfitting tespiti.
"""
import numpy as np
import logging
from typing import List, Tuple, Optional
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass
class MonteCarloResult:
    """Monte Carlo simülasyon sonuçları."""
    num_simulations: int = 0
    median_final_balance: float = 0.0
    mean_final_balance: float = 0.0
    percentile_5: float = 0.0
    percentile_25: float = 0.0
    percentile_75: float = 0.0
    percentile_95: float = 0.0
    median_max_drawdown: float = 0.0
    worst_drawdown: float = 0.0
    probability_of_ruin: float = 0.0
    confidence_interval_95: Tuple[float, float] = (0.0, 0.0)
    all_final_balances: List[float] = field(default_factory=list)
    all_max_drawdowns: List[float] = field(default_factory=list)


class MonteCarloSimulator:
    """
    Bootstrap tabanlı Monte Carlo simülatörü.
    İşlem PnL'lerini rastgele karıştırarak olası senaryolar üretir.
    """
    
    def __init__(self, initial_balance: float = 1000.0) -> None:
        self.initial_balance = initial_balance
    
    def run(self, pnl_list: List[float], 
            num_simulations: int = 10000,
            ruin_threshold: float = 0.1) -> MonteCarloResult:
        """
        Monte Carlo simülasyonunu çalıştırır.
        
        Args:
            pnl_list: Gerçek işlem PnL listesi
            num_simulations: Simülasyon sayısı
            ruin_threshold: Bakiyenin bu oranına düşerse "ruin" sayılır
        
        Returns:
            MonteCarloResult
        """
        if len(pnl_list) < 5:
            logger.warning("Monte Carlo için yetersiz işlem sayısı.")
            return MonteCarloResult()
        
        pnls = np.array(pnl_list, dtype=np.float64)
        n_trades = len(pnls)
        ruin_level = self.initial_balance * ruin_threshold
        
        final_balances = []
        max_drawdowns = []
        ruin_count = 0
        
        for _ in range(num_simulations):
            # Bootstrap: PnL'leri rastgele sırayla uygula
            shuffled = np.random.choice(pnls, size=n_trades, replace=True)
            
            balance = self.initial_balance
            peak = self.initial_balance
            max_dd = 0.0
            ruined = False
            
            for pnl in shuffled:
                balance += pnl
                
                if balance > peak:
                    peak = balance
                
                dd = (peak - balance) / peak * 100 if peak > 0 else 0
                if dd > max_dd:
                    max_dd = dd
                
                if balance <= ruin_level:
                    ruined = True
                    break
            
            final_balances.append(balance)
            max_drawdowns.append(max_dd)
            if ruined:
                ruin_count += 1
        
        final_arr = np.array(final_balances)
        dd_arr = np.array(max_drawdowns)
        
        result = MonteCarloResult(
            num_simulations=num_simulations,
            median_final_balance=float(np.median(final_arr)),
            mean_final_balance=float(np.mean(final_arr)),
            percentile_5=float(np.percentile(final_arr, 5)),
            percentile_25=float(np.percentile(final_arr, 25)),
            percentile_75=float(np.percentile(final_arr, 75)),
            percentile_95=float(np.percentile(final_arr, 95)),
            median_max_drawdown=float(np.median(dd_arr)),
            worst_drawdown=float(np.max(dd_arr)),
            probability_of_ruin=ruin_count / num_simulations * 100,
            confidence_interval_95=(
                float(np.percentile(final_arr, 2.5)),
                float(np.percentile(final_arr, 97.5))
            ),
            all_final_balances=final_balances,
            all_max_drawdowns=max_drawdowns,
        )
        
        return result
    
    def print_report(self, result: MonteCarloResult) -> None:
        """Monte Carlo sonuç raporu."""
        print("\n" + "=" * 60)
        print("  🎲 MONTE CARLO SİMÜLASYON RAPORU".center(60))
        print("=" * 60)
        print(f"  Simülasyon Sayısı:     {result.num_simulations:,}")
        print(f"  Başlangıç Bakiye:      {self.initial_balance:.2f} USDT")
        print("-" * 60)
        print(f"  Medyan Son Bakiye:     {result.median_final_balance:.2f} USDT")
        print(f"  Ortalama Son Bakiye:   {result.mean_final_balance:.2f} USDT")
        print(f"  %5 Percentile:         {result.percentile_5:.2f} USDT")
        print(f"  %25 Percentile:        {result.percentile_25:.2f} USDT")
        print(f"  %75 Percentile:        {result.percentile_75:.2f} USDT")
        print(f"  %95 Percentile:        {result.percentile_95:.2f} USDT")
        print("-" * 60)
        print(f"  %95 Güven Aralığı:     [{result.confidence_interval_95[0]:.2f}, {result.confidence_interval_95[1]:.2f}]")
        print(f"  Medyan Max DD:         {result.median_max_drawdown:.2f}%")
        print(f"  En Kötü DD:            {result.worst_drawdown:.2f}%")
        print(f"  İflas Olasılığı:       {result.probability_of_ruin:.2f}%")
        print("=" * 60)
