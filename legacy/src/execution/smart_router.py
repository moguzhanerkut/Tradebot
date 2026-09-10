"""
Smart Order Router — Akıllı Emir İletim Motoru
=================================================
- Post-Only limit emir (maker komisyon avantajı)
- TWAP (Time-Weighted Average Price) emir parçalama
- Iceberg emir (görünür miktarı sınırlama)
- Slippage tahmini (orderbook derinliğinden)
- Spread filtresi
"""
import asyncio
import logging
import time
from typing import Optional, List, Dict, Tuple
from src.config import SETTINGS

logger = logging.getLogger(__name__)


class SmartOrderRouter:
    """
    Akıllı emir yönlendirici.
    Büyük emirleri parçalar, komisyon optimizasyonu yapar.
    """
    
    def __init__(self) -> None:
        cfg = SETTINGS.get('smart_routing', {})
        self.use_post_only = cfg.get('use_post_only', True)
        self.twap_slices = cfg.get('twap_slices', 5)
        self.twap_interval = cfg.get('twap_interval_seconds', 10)
        self.iceberg_visible_pct = cfg.get('iceberg_visible_pct', 0.20)
        self.max_retry = cfg.get('max_retry_attempts', 3)
        
        # Aktif TWAP emirleri
        self.active_twaps: Dict[str, dict] = {}
    
    def estimate_slippage(self, orderbook: dict, side: str, 
                           amount: float) -> float:
        """
        Orderbook derinliğinden beklenen slippage'ı tahmin eder.
        
        Args:
            orderbook: {'bids': [[price, qty], ...], 'asks': [[price, qty], ...]}
            side: 'buy' veya 'sell'
            amount: İşlem büyüklüğü (coin cinsinden)
        
        Returns:
            Tahmini slippage (bps cinsinden)
        """
        levels = orderbook.get('asks' if side == 'buy' else 'bids', [])
        if not levels:
            return 0.0
        
        best_price = float(levels[0][0])
        remaining = amount
        weighted_price = 0.0
        total_filled = 0.0
        
        for level in levels:
            price = float(level[0])
            qty = float(level[1])
            
            fill = min(remaining, qty)
            weighted_price += price * fill
            total_filled += fill
            remaining -= fill
            
            if remaining <= 0:
                break
        
        if total_filled <= 0:
            return 0.0
        
        avg_price = weighted_price / total_filled
        slippage_bps = abs(avg_price - best_price) / best_price * 10000
        
        return slippage_bps
    
    def should_use_twap(self, amount_usd: float, 
                         avg_daily_volume_usd: float = 0) -> bool:
        """Emrin TWAP ile bölünmesi gerekip gerekmediğini kontrol eder."""
        # Günlük hacmin %1'inden büyükse TWAP kullan
        if avg_daily_volume_usd > 0:
            return amount_usd > avg_daily_volume_usd * 0.01
        # Veya mutlak büyüklük kontrolü
        return amount_usd > 5000
    
    def create_twap_schedule(self, symbol: str, side: str, 
                              total_amount: float, 
                              num_slices: Optional[int] = None,
                              interval: Optional[int] = None) -> List[dict]:
        """
        TWAP emir takvimi oluşturur.
        Toplam emri eşit parçalara böler ve zamana yayar.
        """
        slices = num_slices or self.twap_slices
        intv = interval or self.twap_interval
        
        slice_amount = total_amount / slices
        schedule = []
        
        for i in range(slices):
            schedule.append({
                'symbol': symbol,
                'side': side,
                'amount': slice_amount,
                'execute_at': time.time() + (i * intv),
                'slice_index': i + 1,
                'total_slices': slices,
                'status': 'pending',
            })
        
        logger.info(
            f"TWAP Takvimi: {symbol} {side} | "
            f"{slices} dilim × {slice_amount:.6f} | "
            f"Toplam süre: {slices * intv}s"
        )
        
        return schedule
    
    def create_iceberg_order(self, symbol: str, side: str,
                              total_amount: float,
                              visible_pct: Optional[float] = None) -> dict:
        """
        Iceberg emir oluşturur.
        Toplam miktarın sadece bir kısmı görünür, geri kalanı gizli.
        """
        vis_pct = visible_pct or self.iceberg_visible_pct
        visible_amount = total_amount * vis_pct
        hidden_amount = total_amount - visible_amount
        
        order = {
            'symbol': symbol,
            'side': side,
            'total_amount': total_amount,
            'visible_amount': visible_amount,
            'hidden_amount': hidden_amount,
            'filled_amount': 0.0,
            'status': 'active',
        }
        
        logger.info(
            f"Iceberg Emir: {symbol} {side} | "
            f"Görünür: {visible_amount:.6f} ({vis_pct*100:.0f}%) | "
            f"Gizli: {hidden_amount:.6f}"
        )
        
        return order
    
    def get_optimal_order_type(self, amount_usd: float,
                                spread_bps: float,
                                urgency: str = 'normal') -> str:
        """
        Koşullara göre optimal emir tipini seçer.
        
        Returns:
            'market': Acil emir
            'post_only': Maker komisyon avantajı
            'twap': Büyük emir parçalama
            'iceberg': Gizli büyük emir
        """
        if urgency == 'high':
            return 'market'
        
        if amount_usd > 5000:
            return 'twap'
        
        if amount_usd > 1000:
            return 'iceberg'
        
        if self.use_post_only and spread_bps > 5:
            return 'post_only'
        
        return 'market'
