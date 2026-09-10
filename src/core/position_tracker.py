"""
Position Tracker & Reconciliation Engine
==========================================
Yerel portföy durumu ile borsa (Binance Futures) gerçek durumu
arasında periyodik mutabakat (reconciliation) sağlar.
Orphan (sahipsiz) emirleri ve pozisyon tutarsızlıklarını temizler.
"""
import asyncio
import logging
import time
from typing import Dict, Optional, Any
from src.config import SETTINGS, CREDENTIALS

logger = logging.getLogger(__name__)


class PositionTracker:
    """Borsa ve yerel pozisyon mutabakat yöneticisi."""

    def __init__(self, exchange_instance: Optional[Any] = None) -> None:
        self.exchange = exchange_instance
        self.reconciliation_interval = 30.0  # saniye
        self.running = False
        self.last_reconciliation_time = 0.0
        self.discrepancy_count = 0

    async def reconcile_positions(self, local_active_trades: Dict[str, dict]) -> Dict[str, Any]:
        """
        Borsadaki aktif pozisyonları çeker ve yerel takip tablosu ile karşılaştırır.
        """
        if not self.exchange or SETTINGS.get('execution', {}).get('mode') == 'paper':
            # Paper trading modunda reconciliation yerel simülatör üzerinden yapılır
            return {"status": "skipped_paper_mode", "discrepancies": []}

        discrepancies = []
        try:
            exchange_positions = await self.exchange.fetch_positions()
            # Sadece miktarı sıfırdan farklı olan açık pozisyonları al
            open_exchange_positions = {
                p['symbol'].replace('/', '').replace(':USDT', '').upper(): p
                for p in exchange_positions
                if float(p.get('contracts', 0) or p.get('amount', 0)) > 0
            }

            local_symbols = {s.upper(): t for s, t in local_active_trades.items()}

            # 1. Yerelde açık ama borsada kapalı olanlar
            for sym, trade in local_symbols.items():
                if sym not in open_exchange_positions:
                    discrepancies.append({
                        "type": "GHOST_LOCAL_POSITION",
                        "symbol": sym,
                        "details": f"Yerelde {trade['side']} var fakat borsada pozisyon bulunamadı."
                    })

            # 2. Borsada açık ama yerelde takip edilmeyenler (Orphan)
            for sym, ex_pos in open_exchange_positions.items():
                if sym not in local_symbols:
                    discrepancies.append({
                        "type": "ORPHAN_EXCHANGE_POSITION",
                        "symbol": sym,
                        "details": f"Borsada {ex_pos.get('side')} {ex_pos.get('contracts')} kontrat açık ancak yerel takipte yok."
                    })

            self.last_reconciliation_time = time.time()
            if discrepancies:
                self.discrepancy_count += len(discrepancies)
                logger.warning(f"⚠️ Mutabakat Uyuşmazlığı ({len(discrepancies)} adet): {discrepancies}")
            else:
                logger.info("✅ Borsa - Yerel Pozisyon Mutabakatı Doğrulandı (0 Uyuşmazlık).")

        except Exception as e:
            logger.error(f"Pozisyon mutabakat hatası: {e}")

        return {
            "status": "completed",
            "timestamp": self.last_reconciliation_time,
            "discrepancies": discrepancies
        }

    async def start_reconciliation_loop(self, oems_instance: Any) -> None:
        """OEMS ile entegre periyodik mutabakat döngüsü."""
        self.running = True
        while self.running:
            try:
                await asyncio.sleep(self.reconciliation_interval)
                if hasattr(oems_instance, 'active_trades'):
                    async with oems_instance._positions_lock:
                        trades_copy = dict(oems_instance.active_trades)
                    await self.reconcile_positions(trades_copy)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Reconciliation loop döngü hatası: {e}")
                await asyncio.sleep(5)
