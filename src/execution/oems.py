"""
Order Execution Management System (OEMS) — v2
=================================================
Gelişmiş emir yönetim sistemi:
- Risk Engine entegrasyonu (Kelly, ATR, Circuit Breaker)
- asyncio.Lock ile thread-safe pozisyon yönetimi
- Dinamik TP/SL (ATR bazlı Chandelier Exit)
- Kademeli çıkış (TP1 %40, TP2 %30, Trailing %30)
- Gerçek drawdown hesabı (high water mark)
- Saniyelik fiyat güncellemesi ve akıllı çıkış
"""
import asyncio
import ccxt.async_support as ccxt
import json
import logging
import os
import time
from typing import Dict, Optional
from src.core.redis_client import redis_manager
from src.core.risk_engine import RiskEngine
from src.database.mysql_manager import db_manager
from src.config import CREDENTIALS, SETTINGS

logger = logging.getLogger(__name__)


class OEMS:
    """Gelişmiş Order Execution Management System."""
    
    def __init__(self) -> None:
        self.exchange = None
        self.running = False
        self.exec_settings = SETTINGS.get('execution', {})
        self.mode = self.exec_settings.get('mode', 'live')
        
        # Paper Trading Ayarları
        paper_cfg = self.exec_settings.get('paper', {})
        self.wallet_balance = paper_cfg.get('initial_balance', 1000.0)
        self.fee_pct = paper_cfg.get('fee_pct', 0.001)
        self.max_margin = paper_cfg.get('max_margin_per_trade', 10.0)
        
        # Risk Engine
        self.risk_engine = RiskEngine(initial_balance=self.wallet_balance)
        
        # Pozisyon yönetimi (thread-safe)
        self._positions_lock = asyncio.Lock()
        self.open_positions_count = 0
        
        # Paper trading variables
        self.latest_prices: Dict[str, float] = {}
        self.total_fees_paid = 0.0  # Ödenen toplam komisyon takibi
        if self.mode == 'paper':
            self.active_trades: Dict[str, dict] = {}
            self.trade_history = []
        
        # High water mark (gerçek drawdown hesabı)
        self.peak_balance = self.wallet_balance
        
        # Dashboard ayarları
        self.dashboard_interval = 2  # saniye
        
    async def setup_exchange(self) -> None:
        """Borsa bağlantısı kurulumu."""
        if self.mode == 'paper':
            logger.info(
                f"OEMS: PAPER TRADING MODU AKTİF | "
                f"Bakiye: {self.wallet_balance} USDT | "
                f"Risk Engine: Kelly + ATR + Circuit Breaker"
            )
            try:
                await redis_manager.redis.delete('ml_scores')
                logger.info("Eski ML skorları temizlendi.")
            except Exception:
                pass
            return
            
        try:
            exchange_class = getattr(ccxt, SETTINGS['exchange']['id'])
            self.exchange = exchange_class({
                'apiKey': CREDENTIALS['binance']['api_key'],
                'secret': CREDENTIALS['binance']['secret'],
                'enableRateLimit': True,
                'options': {'defaultType': 'future'}
            })
            if SETTINGS['exchange']['testnet']:
                self.exchange.set_sandbox_mode(True)
                
            await self.exchange.load_markets()
            logger.info("OEMS: Borsa bağlantısı başarılı (LIVE/TESTNET).")
        except Exception as e:
            logger.error(f"OEMS borsa bağlantı hatası: {e}")

    async def check_risk(self, symbol: str, side: str) -> bool:
        """Risk kontrolü — Circuit breaker + pozisyon limiti."""
        risk_settings = SETTINGS.get('risk_management', {})
        
        # Pozisyon limiti
        if self.open_positions_count >= risk_settings.get('max_open_positions', 100):
            return False
        
        # Circuit breaker
        is_safe, reason = await self.risk_engine.check_circuit_breaker()
        if not is_safe:
            logger.error(f"🚨 İşlem BLOKE: {reason}")
            return False
        
        return True

    async def execute_trade(self, symbol: str, side: str, 
                             confidence: float) -> None:
        """Asenkron emir iletimi."""
        try:
            if not await self.check_risk(symbol, side):
                return
                
            if self.mode == 'paper':
                await self._execute_paper_trade(symbol, side, confidence)
            else:
                await self._execute_live_trade(symbol, side, confidence)
                
        except Exception as e:
            logger.error(f"Emir iletim hatası: {e}")

    async def _execute_paper_trade(self, symbol: str, side: str, 
                                    confidence: float) -> None:
        """Paper trading emir iletimi — Risk Engine entegreli."""
        async with self._positions_lock:
            current_price = self.latest_prices.get(symbol.lower(), 0)
            if current_price <= 0:
                return  # Fiyat yoksa işleme girme (fallback yok!)
            
            # Zaten pozisyon varsa (Anti-Whipsaw Koruması)
            if symbol in self.active_trades:
                trade = self.active_trades[symbol]
                if trade['side'] != side:
                    trade_age = time.time() - trade.get('entry_time', 0)
                    # 90 saniyeden genç pozisyonlar küçük gürültülerle kapatılmaz (komisyon koruması)
                    if trade_age >= 90 or abs(confidence) >= 0.50:
                        await self._close_paper_trade_locked(symbol, current_price, f"REVERSAL_SIGNAL (Age:{int(trade_age)}s)", 1.0)
                return
            
            # Risk Engine: Dinamik kaldıraç
            leverage = self.risk_engine.calculate_dynamic_leverage(symbol)
            
            # Risk Engine: Pozisyon büyüklüğü (Kelly + ATR)
            margin = self.risk_engine.calculate_position_size(
                symbol, self.wallet_balance, confidence
            )
            margin = min(margin, self.max_margin, self.wallet_balance)
            
            if margin <= 0:
                logger.error("Bakiye yetersiz! İşleme girilmedi.")
                return
            
            # Spread kontrolü
            if 'bids' in self.latest_prices and 'asks' in self.latest_prices:
                pass  # İleride orderbook verisi ile kontrol
            
            position_size_usd = margin * leverage
            amount = position_size_usd / current_price
            
            # Komisyon ve teminat düşümü
            fee = position_size_usd * self.fee_pct
            self.wallet_balance -= margin
            self.wallet_balance -= fee
            self.total_fees_paid += fee
            
            # Çıkış seviyeleri hesapla (ATR bazlı)
            exit_levels = self.risk_engine.calculate_exit_levels(
                current_price, side, symbol
            )
            
            self.active_trades[symbol] = {
                'symbol': symbol,
                'side': side,
                'entry_price': current_price,
                'size': amount,
                'original_size': amount,
                'leverage': leverage,
                'margin': margin,
                'entry_fee': fee,
                'exit_levels': exit_levels,
                'tp1_hit': False,
                'tp2_hit': False,
                'breakeven_set': False,
                'trailing_high': current_price,
                'trailing_low': current_price,
                'entry_time': time.time(),
            }
            self.open_positions_count += 1
            
            sl_pct = abs(exit_levels['stop_loss'] - current_price) / current_price * 100
            tp1_pct = abs(exit_levels['tp1'] - current_price) / current_price * 100
            
            logger.info(
                f"[PAPER] AÇILDI: {side.upper()} {symbol} | "
                f"Fiyat: {current_price:.2f} | Kaldıraç: {leverage}x | "
                f"Margin: {margin:.2f} | ATR SL: {sl_pct:.2f}% | TP1: {tp1_pct:.2f}%"
            )
            
            await db_manager.insert_trade(
                symbol, side, amount, current_price, fee, 0.0,
                "ENSEMBLE_AI (ENTRY)", "PAPER_OPEN"
            )
            await db_manager.insert_wallet_history(self.wallet_balance, 0.0)

    async def _close_paper_trade(self, symbol: str, current_price: float,
                                  reason: str, close_ratio: float = 1.0) -> None:
        """Lock alarak pozisyon kapatır."""
        async with self._positions_lock:
            await self._close_paper_trade_locked(symbol, current_price, reason, close_ratio)

    async def _close_paper_trade_locked(self, symbol: str, current_price: float,
                                         reason: str, close_ratio: float = 1.0) -> None:
        """Pozisyon kapatma (lock altında çağrılmalı)."""
        if symbol not in self.active_trades:
            return
        
        trade = self.active_trades[symbol]
        
        # Kısmi kapatma
        close_size = trade['size'] * close_ratio
        remaining_size = trade['size'] - close_size
        
        # PnL hesabı
        price_diff = current_price - trade['entry_price']
        if trade['side'] == 'sell':
            price_diff = -price_diff
        
        raw_pnl = price_diff * close_size
        
        # Komisyon
        position_size_usd = current_price * close_size
        exit_fee = position_size_usd * self.fee_pct
        self.total_fees_paid += exit_fee
        entry_fee_portion = trade['entry_fee'] * close_ratio
        total_fees = entry_fee_portion + exit_fee
        final_net_pnl = raw_pnl - total_fees
        
        # Bakiye güncelle
        margin_return = trade['margin'] * close_ratio
        self.wallet_balance += (margin_return + raw_pnl - exit_fee)
        
        # Risk engine'e kaydet
        await self.risk_engine.record_trade_result(final_net_pnl)
        
        # Peak balance güncelle (drawdown hesabı)
        if self.wallet_balance > self.peak_balance:
            self.peak_balance = self.wallet_balance
        
        if close_ratio >= 1.0 or remaining_size < 0.00001:
            # Tam kapatma
            del self.active_trades[symbol]
            self.open_positions_count -= 1
        else:
            # Kısmi kapatma — kalan pozisyonu güncelle
            trade['size'] = remaining_size
            trade['margin'] *= (1 - close_ratio)
            trade['entry_fee'] *= (1 - close_ratio)
            
            # TP1/TP2 bayraklarını ayarla
            if 'TAKE_PROFIT_1' in reason or 'TP_1' in reason or 'TP1' in reason:
                trade['tp1_hit'] = True
            elif 'TAKE_PROFIT_2' in reason or 'TP_2' in reason or 'TP2' in reason:
                trade['tp2_hit'] = True
        
        # İşlem geçmişi
        from datetime import datetime
        self.trade_history.append({
            'time': datetime.now().strftime("%H:%M:%S"),
            'symbol': symbol,
            'side': trade['side'].upper(),
            'margin': trade['margin'] if close_ratio < 1.0 else margin_return,
            'entry': trade['entry_price'],
            'exit': current_price,
            'pnl': final_net_pnl,
            'reason': reason,
            'close_ratio': close_ratio,
        })
        
        ratio_str = f" ({close_ratio*100:.0f}%)" if close_ratio < 1.0 else ""
        logger.info(
            f"[PAPER] KAPATILDI{ratio_str}: {trade['side']} {symbol} ({reason}) | "
            f"Çıkış: {current_price:.2f} | Net PnL: {final_net_pnl:+.4f} USDT | "
            f"Bakiye: {self.wallet_balance:.2f} USDT"
        )
        
        await db_manager.insert_trade(
            symbol, "close", close_size, current_price, exit_fee,
            final_net_pnl, "ENSEMBLE_AI (EXIT)", "PAPER_CLOSED"
        )
        await db_manager.insert_wallet_history(self.wallet_balance, final_net_pnl)

    async def _execute_live_trade(self, symbol: str, side: str, 
                                   confidence: float) -> None:
        """Live trading (placeholder — daha sonra tamamlanacak)."""
        # Risk Engine ile pozisyon büyüklüğü hesapla
        leverage = self.risk_engine.calculate_dynamic_leverage(symbol)
        margin = self.risk_engine.calculate_position_size(
            symbol, self.wallet_balance, confidence
        )
        
        logger.info(f"LIVE Emir: {side} {symbol} | Lev: {leverage}x | Margin: {margin:.2f}")
        # TODO: Gerçek emir iletimi
        self.open_positions_count += 1

    async def listen_market_data(self) -> None:
        """
        Paper trade için anlık fiyatları Redis üzerinden okur.
        Her tick'te ATR güncellenir ve çıkış kontrolleri yapılır.
        """
        import redis.asyncio as redis
        _redis = redis.Redis(
            host=CREDENTIALS['redis']['host'],
            port=CREDENTIALS['redis']['port'],
            password=CREDENTIALS['redis'].get('password', ''),
            decode_responses=True
        )
        ps = _redis.pubsub()
        await ps.subscribe('market_data')
        
        while self.running:
            try:
                message = await ps.get_message(ignore_subscribe_messages=True, timeout=0.05)
                if message and message['type'] == 'message':
                    data = json.loads(message['data'])
                    sym = data.get('s', 'BTCUSDT').lower()
                    
                    if 'bids' in data and len(data['bids']) > 0:
                        price = float(data['bids'][0][0])
                        self.latest_prices[sym] = price
                        
                        # ATR güncelle (risk engine)
                        high = float(data['asks'][0][0]) if data.get('asks') else price
                        low = price
                        self.risk_engine.update_price(sym.upper(), price, high, low)
                        
                    elif 'c' in data:
                        price = float(data['c'])
                        self.latest_prices[sym] = price
                        self.risk_engine.update_price(sym.upper(), price)
                        
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"OEMS market data hatası: {e}")
                await asyncio.sleep(0.5)
            
            await asyncio.sleep(0.001)

    async def listen_signals(self) -> None:
        """Trading sinyallerini dinler."""
        pubsub = await redis_manager.subscribe('trading_signals')
        logger.info("OEMS 'trading_signals' kanalını dinlemeye başladı.")
        
        while self.running:
            try:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.05)
                if message and message['type'] == 'message':
                    data = json.loads(message['data'])
                    symbol = data.get('symbol')
                    signal = data.get('signal')
                    confidence = data.get('confidence', 0.5)
                    
                    if signal in ["LONG", "SHORT"]:
                        side = 'buy' if signal == "LONG" else 'sell'
                        asyncio.create_task(self.execute_trade(symbol, side, confidence))
                        
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"OEMS sinyal dinleme hatası: {e}")
                await asyncio.sleep(0.5)

    async def _exit_monitor(self) -> None:
        """
        Saniyelik çıkış kontrolü.
        Tüm açık pozisyonlar için ATR bazlı TP/SL kontrol eder.
        """
        while self.running:
            await asyncio.sleep(1)
            
            if self.mode != 'paper':
                continue
            
            async with self._positions_lock:
                symbols_to_check = list(self.active_trades.keys())
            
            for sym in symbols_to_check:
                async with self._positions_lock:
                    if sym not in self.active_trades:
                        continue
                    trade = self.active_trades[sym]
                    
                    current_price = self.latest_prices.get(sym.lower(), 0)
                    if current_price <= 0:
                        continue
                    
                    # Risk Engine çıkış kontrolü
                    should_close, reason, close_ratio = self.risk_engine.should_exit(
                        trade, current_price
                    )
                    
                    if should_close:
                        await self._close_paper_trade_locked(
                            sym, current_price, reason, close_ratio
                        )

    async def dashboard_loop(self) -> None:
        """Gelişmiş canlı portföy dashboard'u."""
        while self.running:
            await asyncio.sleep(self.dashboard_interval)
            if self.mode != 'paper':
                continue
            
            async with self._positions_lock:
                active = len(self.active_trades)
                unrealized_pnl = 0.0
                total_locked_margin = 0.0
                
                output = []
                output.append("=" * 90)
                output.append("🚀 T R A D E B O T   v2.0   —   E N S E M B L E   A I".center(90))
                output.append("=" * 90)
                output.append(
                    f"{'#':<3} | {'SEMBOL':<10} | {'YÖN':<5} | {'TEMİNAT':<10} | "
                    f"{'KALDIRAÇ':<8} | {'PNL (USDT)':<12} | {'REJİM':<8}"
                )
                output.append("-" * 90)
                
                idx = 1
                for sym, trade in list(self.active_trades.items()):
                    current_price = self.latest_prices.get(sym.lower(), 0)
                    if current_price <= 0:
                        current_price = trade['entry_price']
                    
                    price_diff = current_price - trade['entry_price']
                    if trade['side'] == 'sell':
                        price_diff = -price_diff
                    
                    trade_pnl = price_diff * trade['size']
                    unrealized_pnl += trade_pnl
                    total_locked_margin += trade['margin']
                    
                    lev_str = f"{trade['leverage']}x"
                    pnl_str = f"{trade_pnl:>+9.2f} USDT"
                    
                    # Rejim bilgisi
                    regime = "—"
                    try:
                        raw_scores = await redis_manager.hgetall('ml_scores')
                        score_str = raw_scores.get(sym.upper(), '')
                        if '|' in score_str:
                            parts = score_str.split('|')
                            if len(parts) >= 3:
                                regime = parts[2]
                    except Exception:
                        pass
                    
                    output.append(
                        f"{idx:<3} | {sym:<10} | {trade['side'].upper():<5} | "
                        f"{trade['margin']:<10.2f} | {lev_str:<8} | {pnl_str} | {regime:<8}"
                    )
                    idx += 1
                
                if active == 0:
                    output.append("  Açık pozisyon yok. Sinyaller bekleniyor...")
                
                output.append("-" * 90)
                
                # Bakiye hesaplamaları
                toplam_varlik = self.wallet_balance + total_locked_margin
                gecici_bakiye = toplam_varlik + unrealized_pnl
                drawdown = ((self.peak_balance - gecici_bakiye) / self.peak_balance * 100) if self.peak_balance > 0 else 0
                
                output.append(f"💰 SERBEST BAKİYE: {self.wallet_balance:.2f} USDT")
                output.append(f"🔒 KİLİTLİ TEMİNAT: {total_locked_margin:.2f} USDT ({active} pozisyon)")
                output.append(f"📊 TOPLAM VARLIK: {toplam_varlik:.2f} USDT")
                output.append(f"💸 ÖDENEN TOPLAM KOMİSYON: {self.total_fees_paid:.2f} USDT")
                output.append(f"📈 ANLIK NET KÂR/ZARAR: {unrealized_pnl:+.2f} USDT")
                output.append(f"💼 GEÇİCİ BAKIYE (EQUITY): {gecici_bakiye:.2f} USDT")
                output.append(f"📉 DRAWDOWN: {drawdown:.2f}% (Zirve: {self.peak_balance:.2f})")
                
                # Risk engine istatistikleri
                risk_stats = self.risk_engine.get_stats()
                output.append(f"🎯 KELLY: {risk_stats['kelly_fraction']:.4f} | Win Rate: {risk_stats['win_rate']:.1f}% | Günlük PnL: {risk_stats['daily_pnl']:+.2f}")
                
                # AI Tahminleri
                output.append("-" * 90)
                try:
                    raw_scores = await redis_manager.hgetall('ml_scores')
                    if raw_scores:
                        parsed = []
                        for sym_s, val_str in raw_scores.items():
                            parts = val_str.split('|')
                            score = float(parts[0])
                            sig = parts[1] if len(parts) > 1 else 'NEUTRAL'
                            regime = parts[2] if len(parts) > 2 else '—'
                            parsed.append((sym_s, score, sig, regime))
                        parsed.sort(key=lambda x: abs(x[1]), reverse=True)
                        
                        top_picks = []
                        for s_sym, s_score, s_sig, s_regime in parsed[:8]:
                            arrow = "↑" if s_sig == "LONG" else "↓" if s_sig == "SHORT" else "—"
                            top_picks.append(f"{s_sym}:{arrow}{s_score:>+.3f}({s_regime})")
                        
                        output.append(f"🤖 ENSEMBLE AI: {' | '.join(top_picks)}")
                    else:
                        output.append("🤖 ENSEMBLE AI: Isınma devam ediyor...")
                except Exception:
                    output.append("🤖 ENSEMBLE AI: Bekleniyor...")
                
                output.append("-" * 90)
                
                # İşlem geçmişi
                if self.trade_history:
                    total_profit = sum(t['pnl'] for t in self.trade_history)
                    win_count = sum(1 for t in self.trade_history if t['pnl'] > 0)
                    total_count = len(self.trade_history)
                    win_rate = (win_count / total_count * 100) if total_count > 0 else 0
                    
                    output.append(
                        f"📋 İŞLEM GEÇMİŞİ — {total_count} işlem | "
                        f"Başarı: %{win_rate:.0f} | Toplam KZ: {total_profit:+.2f} USDT"
                    )
                    output.append(
                        f"{'SAAT':<8} | {'SEMBOL':<8} | {'YÖN':<4} | {'TEMİNAT':>6} | "
                        f"{'GİRİŞ':>8} | {'ÇIKIŞ':>8} | {'KÂR/ZARAR':>11} | {'NEDEN':<15}"
                    )
                    output.append("-" * 90)
                    
                    for t in self.trade_history[-8:]:
                        pnl_icon = "✓" if t['pnl'] > 0 else "✗"
                        reason_short = t['reason'][:15]
                        output.append(
                            f"{t['time']:<8} | {t['symbol'][:8]:<8} | {t['side'][:4]:<4} | "
                            f"{t['margin']:>6.1f} | {t['entry']:>8.2f} | {t['exit']:>8.2f} | "
                            f"{pnl_icon} {t['pnl']:>+7.2f} USD | {reason_short}"
                        )
                    if total_count > 8:
                        output.append(f"  ... (+{total_count - 8} işlem daha)")
                else:
                    output.append("📋 İŞLEM GEÇMİŞİ — Henüz kapanan işlem yok.")
                
                output.append("=" * 90)
            
            # Ekranı temizle ve yazdır
            if os.name == 'nt':
                os.system('cls')
            else:
                os.system('clear')
            
            print("\n".join(output))

    async def start(self) -> None:
        """OEMS'i başlatır."""
        self.running = True
        await self.setup_exchange()
        
        tasks = [
            asyncio.create_task(self.listen_signals()),
            asyncio.create_task(self._exit_monitor()),  # Saniyelik çıkış kontrolü
        ]
        if self.mode == 'paper':
            tasks.append(asyncio.create_task(self.listen_market_data()))
            tasks.append(asyncio.create_task(self.dashboard_loop()))
            
        try:
            await asyncio.gather(*tasks)
        finally:
            if self.exchange:
                await self.exchange.close()


async def run_oems() -> None:
    """OEMS giriş noktası."""
    logger.info("OEMS süreci çalıştırılıyor...")
    await db_manager.connect()
    await redis_manager.connect()
    
    engine = OEMS()
    try:
        await engine.start()
    except asyncio.CancelledError:
        logger.info("OEMS sonlandırılıyor.")
    finally:
        engine.running = False
        await db_manager.close()
        await redis_manager.close()
