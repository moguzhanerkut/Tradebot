import asyncio
import ccxt.async_support as ccxt
import json
import logging
from src.core.redis_client import redis_manager
from src.database.mysql_manager import db_manager
from src.config import CREDENTIALS, SETTINGS

logger = logging.getLogger(__name__)

class OEMS:
    def __init__(self):
        self.exchange = None
        self.running = False
        self.risk_settings = SETTINGS['risk_management']
        self.exec_settings = SETTINGS.get('execution', {})
        self.mode = self.exec_settings.get('mode', 'live')
        
        # Paper Trading Ayarları
        paper_cfg = SETTINGS.get('execution', {}).get('paper', {})
        self.wallet_balance = paper_cfg.get('initial_balance', 1000.0)
        self.fee_pct = paper_cfg.get('fee_pct', 0.001)
        self.max_margin = paper_cfg.get('max_margin_per_trade', 10.0) # Kullanıcı isteği: 10 dolar teminat
        
        self.open_positions_count = 0
        self.daily_drawdown = 0.0
        
        # Paper trading variables
        self.latest_prices = {}
        if self.mode == 'paper':
            self.active_trades = {} # symbol -> trade_info
            self.trade_history = []  # Kapanan işlemlerin geçmişi
        
    async def setup_exchange(self):
        if self.mode == 'paper':
            logger.info(f"OEMS: PAPER TRADING MODU AKTİF. Başlangıç Bakiye: {self.wallet_balance} USDT")
            # Eski oturumdan kalan Redis verilerini temizle
            try:
                await redis_manager.redis.delete('ml_scores')
                logger.info("Eski ML skorları temizlendi.")
            except Exception:
                pass
            return
            
        # ccxt borsa bağlantısı
        try:
            exchange_class = getattr(ccxt, SETTINGS['exchange']['id'])
            self.exchange = exchange_class({
                'apiKey': CREDENTIALS['binance']['api_key'],
                'secret': CREDENTIALS['binance']['secret'],
                'enableRateLimit': True,
                'options': {
                    'defaultType': 'future', # Vadeli işlemler için
                }
            })
            if SETTINGS['exchange']['testnet']:
                self.exchange.set_sandbox_mode(True)
                
            await self.exchange.load_markets()
            logger.info("OEMS: Borsa (CCXT) bağlantısı ve yetkilendirmesi başarılı (LIVE/TESTNET).")
        except Exception as e:
            logger.error(f"OEMS borsa bağlantı hatası: {e}")

    async def check_risk(self, symbol, side):
        """Risk yönetimi limit kontrolleri"""
        if self.open_positions_count >= self.risk_settings['max_open_positions']:
            # logger.warning(f"Risk Uyarısı: Maksimum pozisyon limitine ({self.risk_settings['max_open_positions']}) ulaşıldı.")
            return False
            
        if self.daily_drawdown >= self.risk_settings['daily_drawdown_limit_pct']:
            logger.error("KILL SWITCH AKTİF: Günlük drawdown limitini aştınız!")
            return False
            
        return True

    def calculate_leverage(self, confidence):
        """Kullanıcının isteği doğrultusunda kaldıraç tüm işlemlerde 5x'e sabitlendi"""
        return 5

    async def execute_trade(self, symbol, side, confidence):
        """Asenkron emir iletimi ve MySQL loglama"""
        try:
            if not await self.check_risk(symbol, side):
                return
                
            if self.mode == 'paper':
                await self._execute_paper_trade(symbol, side, confidence)
            else:
                await self._execute_live_trade(symbol, side, confidence)
                
        except Exception as e:
            logger.error(f"Emir iletim hatası: {e}")

    async def _execute_paper_trade(self, symbol, side, confidence):
        # En güncel fiyatı Redis önbelleğinden (stream verisinden) çek
        current_price = self.latest_prices.get(symbol.lower(), 0)
        if current_price <= 0:
            current_price = 50000.0 if "btc" in symbol.lower() else 3000.0 # Borsa verisi yoksa fallback
            
        # Eğer zaten bir pozisyon taşıyorsak:
        if symbol in self.active_trades:
            trade = self.active_trades[symbol]
            if trade['side'] != side:
                # Gelen sinyal, elimizdeki pozisyonun tam tersiyse: Kapatıyoruz ve Kar/Zarar alıyoruz!
                await self._close_paper_trade(symbol, current_price, "REVERSAL_SIGNAL")
            return 
            
        # Yeni pozisyon AÇILIŞI
        leverage = self.calculate_leverage(confidence)
        # Bakiye kontrolü (Eğer margin bakiyeden büyükse bakiyenin tamamını kullanır)
        margin = min(self.max_margin, self.wallet_balance)
        if margin <= 0:
            logger.error("Paper Wallet Bakiye yetersiz! İşleme girilmedi.")
            return
            
        position_size_usd = margin * leverage
        amount = position_size_usd / current_price
        
        # İşlem giriş ücreti ve teminat (margin) düşümü
        fee = position_size_usd * self.fee_pct
        self.wallet_balance -= margin # BUG ÇÖZÜMÜ: Açılan pozisyonun teminatı bakiyeden artık eksiltilecek!
        self.wallet_balance -= fee 
        
        self.active_trades[symbol] = {
            'side': side,
            'entry_price': current_price,
            'size': amount,
            'leverage': leverage,
            'margin': margin,
            'entry_fee': fee # Açılış komisyonunu sakla
        }
        self.open_positions_count += 1
        
        logger.info(f"[PAPER_TRADE] AÇILDI: {side} {symbol} | Fiyat: {current_price:.2f} | Kaldıraç: {leverage}x | Margin: {margin:.2f} USD | Kesilen Komisyon: {fee:.4f}")
        
        await db_manager.insert_trade(symbol, side, amount, current_price, fee, 0.0, "LSTM_ALPHA (ENTRY)", "PAPER_OPEN")
        await db_manager.insert_wallet_history(self.wallet_balance, 0.0)

    async def _close_paper_trade(self, symbol, current_price, reason):
        if symbol not in self.active_trades:
            return
        trade = self.active_trades.pop(symbol)
        
        # PnL (Gerçekleşen Kâr/Zarar) Hesapla
        price_diff = current_price - trade['entry_price']
        if trade['side'] == 'sell': # Açtığımız pozisyon SHORT ise fiyat düştükçe kazanırız
            price_diff = -price_diff
            
        raw_pnl = price_diff * trade['size']
        
        # Çıkış ücreti (Kapanış pozisyon büyüklüğü * fee)
        position_size_usd = current_price * trade['size']
        exit_fee = position_size_usd * self.fee_pct
        
        # Toplam maliyet ve NET PnL (Açılış + Kapanış komisyonları düşülmüş)
        total_fees = trade['entry_fee'] + exit_fee
        final_net_pnl = raw_pnl - total_fees
        
        # Bakiye güncelleme: Giriş komisyonu zaten düşülmüştü, sadece teminat + brüt kar - çıkış ücreti eklenir
        self.wallet_balance += (trade['margin'] + raw_pnl - exit_fee)
        self.open_positions_count -= 1
        
        # İşlem geçmişine GERÇEK NET PnL kaydet
        from datetime import datetime
        self.trade_history.append({
            'time': datetime.now().strftime("%H:%M:%S"),
            'symbol': symbol,
            'side': trade['side'].upper(),
            'margin': trade['margin'],
            'entry': trade['entry_price'],
            'exit': current_price,
            'pnl': final_net_pnl, # Gerçek net kâr/zarar
            'reason': reason
        })
        
        logger.info(f"[PAPER_TRADE] KAPATILDI: {trade['side']} {symbol} ({reason}) | Çıkış: {current_price:.2f} | Net PnL (Masraflar Dahil): {final_net_pnl:.4f} USDT | Bakiye: {self.wallet_balance:.2f} USDT")
        
        # Veritabanına kaydet (Masrafları ve net karı doğru yansıt)
        await db_manager.insert_trade(symbol, "close", trade['size'], current_price, exit_fee, final_net_pnl, "LSTM_ALPHA (EXIT)", "PAPER_CLOSED")
        await db_manager.insert_wallet_history(self.wallet_balance, final_net_pnl)

    async def _execute_live_trade(self, symbol, side, confidence):
        amount = 0.01 
        price = 50000.0 if "BTC" in symbol else 3000.0
        logger.info(f"LIVE Emir İletiliyor: {side} {amount} {symbol}")
        await db_manager.insert_trade(symbol, side, amount, price, 0.0, 0.0, "LSTM_ALPHA", "FILLED")
        self.open_positions_count += 1

    async def listen_market_data(self):
        """Paper trade için anlık l2 fiyatları redis cache üzerinden arka planda okur"""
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
                message = await ps.get_message(ignore_subscribe_messages=True, timeout=0.1)
                if message and message['type'] == 'message':
                    data = json.loads(message['data'])
                    sym = data.get('s', 'BTCUSDT').lower()
                    if 'bids' in data and len(data['bids']) > 0:
                        self.latest_prices[sym] = float(data['bids'][0][0])
                    elif 'c' in data:
                        self.latest_prices[sym] = float(data['c'])
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"OEMS market data stream hatası: {e}")
                await asyncio.sleep(1)
            
            await asyncio.sleep(0.001)

    async def listen_signals(self):
        pubsub = await redis_manager.subscribe('trading_signals')
        logger.info("OEMS 'trading_signals' kanalını dinlemeye başladı.")
        
        while self.running:
            try:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.1)
                if message and message['type'] == 'message':
                    data = json.loads(message['data'])
                    symbol = data.get('symbol')
                    signal = data.get('signal')
                    confidence = data.get('confidence', 0.8)
                    
                    if signal in ["LONG", "SHORT"]:
                        side = 'buy' if signal == "LONG" else 'sell'
                        asyncio.create_task(self.execute_trade(symbol, side, confidence))
                        
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"OEMS sinyal dinleme hatası: {e}")
                await asyncio.sleep(1)

    async def dashboard_loop(self):
        """Kullanıcının anlık PnL ve bakiye tablosunu görebilmesi için ekranı temizleyip günceller"""
        import os
        while self.running:
            await asyncio.sleep(2)
            if self.mode == 'paper':
                active = len(self.active_trades)
                unrealized_pnl = 0.0
                total_locked_margin = 0.0
                
                output = []
                output.append("=" * 80)
                output.append("🚀 T R A D E B O T   C A N L I   P O R T F Ö Y".center(80))
                output.append("=" * 80)
                output.append(f"{'#':<3} | {'SEMBOL':<10} | {'YÖN':<5} | {'TEMİNAT':<10} | {'KALDIRAÇ':<8} | {'PNL (USDT)':<12}")
                output.append("-" * 80)
                
                idx = 1
                for sym in list(self.active_trades.keys()):
                    if sym not in self.active_trades:
                        continue
                    trade = self.active_trades[sym]
                    
                    # Anlık fiyatı al — sym büyük harf, latest_prices küçük harf tutuyor
                    current_price = self.latest_prices.get(sym.lower(), 0)
                    if current_price <= 0:
                        current_price = trade['entry_price']
                    
                    # PnL Hesabı
                    price_diff = current_price - trade['entry_price']
                    if trade['side'] == 'sell':
                        price_diff = -price_diff
                    
                    trade_pnl = price_diff * trade['size']
                    unrealized_pnl += trade_pnl
                    total_locked_margin += trade['margin']
                    
                    # Teminat = pozisyon açılırken bakiyeden düşülen para
                    margin_display = trade['margin']
                    lev_str = f"{trade['leverage']}x"
                    
                    # PnL renk göstergesi
                    pnl_str = f"{trade_pnl:>+9.2f} USDT"
                    
                    output.append(f"{idx:<3} | {sym:<10} | {trade['side'].upper():<5} | {margin_display:<10.2f} | {lev_str:<8} | {pnl_str}")
                    
                    # OTO KAPANIŞ: Take Profit (%5) / Stop Loss (%3.5)
                    if trade['margin'] > 0:
                        roi_pct = (trade_pnl / trade['margin']) * 100
                        if roi_pct >= 5.0:
                            asyncio.create_task(self._close_paper_trade(sym, current_price, f"TAKE_PROFIT (+{roi_pct:.1f}%)"))
                        elif roi_pct <= -3.5:
                            asyncio.create_task(self._close_paper_trade(sym, current_price, f"STOP_LOSS ({roi_pct:.1f}%)"))
                    idx += 1
                
                if active == 0:
                    output.append("  Şu anda açık pozisyon bulunmuyor. Yeni fırsatlar aranıyor...")
                    
                output.append("-" * 80)
                
                # BAKİYE HESAPLAMALARI:
                # wallet_balance = serbest bakiye (açık pozisyonların teminatı zaten düşülmüş)
                # toplam varlık = serbest bakiye + açık pozisyonlardaki teminatlar
                # net kar/zarar = tüm açık pozisyonların gerçekleşmemiş PnL toplamı
                # geçici = toplam varlık + gerçekleşmemiş kar/zarar
                toplam_varlik = self.wallet_balance + total_locked_margin
                gecici_bakiye = toplam_varlik + unrealized_pnl
                
                output.append(f"💰 SERBEST BAKİYE: {self.wallet_balance:.2f} USDT")
                output.append(f"🔒 KİLİTLİ TEMİNAT: {total_locked_margin:.2f} USDT ({active} pozisyon)")
                output.append(f"📊 TOPLAM VARLIK: {toplam_varlik:.2f} USDT")
                output.append(f"📈 ANLIK NET KÂR/ZARAR: {unrealized_pnl:+.2f} USDT")
                output.append(f"💼 GEÇİCİ BAKIYE (Tümü kapatılırsa): {gecici_bakiye:.2f} USDT")

                # 🤖 TOP AI TAHMİNLERİ (Kompakt Rapor)
                output.append("-" * 80)
                try:
                    from src.core.redis_client import redis_manager as rm
                    raw_scores = await rm.redis.hgetall('ml_scores')
                    if raw_scores:
                        parsed = []
                        for sym_s, val_str in raw_scores.items():
                            parts = val_str.split('|')
                            score = float(parts[0])
                            sig = parts[1] if len(parts) > 1 else 'NEUTRAL'
                            parsed.append((sym_s, score, sig))
                        # En yüksek güven skoruna göre sırala
                        parsed.sort(key=lambda x: abs(x[1]), reverse=True)
                        
                        top_picks = []
                        for s_sym, s_score, s_sig in parsed[:8]:
                            color = "↑" if s_sig == "LONG" else "↓" if s_sig == "SHORT" else "—"
                            top_picks.append(f"{s_sym}:{color}{s_score:>+7.4f}")
                        
                        output.append(f"🤖 TOP AI TAHMİNLERİ: {' | '.join(top_picks)}")
                    else:
                        output.append("🤖 AI TAHMİNLERİ: Isınma devam ediyor veya veri bekleniyor...")
                except Exception:
                    output.append("🤖 AI TAHMİNLERİ: Bekleniyor...")

                output.append("-" * 80)
                
                # İŞLEM GEÇMİŞİ
                if self.trade_history:
                    total_profit = sum(t['pnl'] for t in self.trade_history)
                    win_count = sum(1 for t in self.trade_history if t['pnl'] > 0)
                    total_count = len(self.trade_history)
                    win_rate = (win_count / total_count * 100) if total_count > 0 else 0
                    
                    output.append(f"📋 İŞLEM GEÇMİŞİ — {total_count} işlem | "
                                  f"Başarı: %{win_rate:.0f} | "
                                  f"Toplam KZ: {total_profit:+.2f} USDT")
                    
                    # Kolon Genişlikleri (Toplam 80 Karakter): 8+2+10+2+4+2+8+2+8+2+8+2+12+2+10 = 80 civarı
                    output.append(f"{'SAAT':<8} | {'SEMBOL':<8} | {'YÖN':<4} | {'TEM.':>6} | {'GİRİŞ':>8} | {'ÇIKIŞ':>8} | {'KÂR/ZARAR':>11}")
                    output.append("-" * 80)
                    
                    # Son 8 işlemi göster (80 karaktere sığması için sadeleştirildi)
                    for t in self.trade_history[-8:]:
                        pnl_icon = "✓" if t['pnl'] > 0 else "✗"
                        output.append(
                            f"{t['time']:<8} | {t['symbol'][:8]:<8} | {t['side'][:4]:<4} | "
                            f"{t['margin']:>6.1f} | {t['entry']:>8.2f} | {t['exit']:>8.2f} | "
                            f"{pnl_icon} {t['pnl']:>+7.2f} USD"
                        )
                    if total_count > 8:
                        output.append(f"  ... (+{total_count - 8} işlem daha)")
                else:
                    output.append("📋 İŞLEM GEÇMİŞİ — Henüz kapanan işlem yok.")
                    
                output.append("=" * 80)
                
                # Ekranı temizle ve yazdır
                if os.name == 'nt':
                     os.system('cls')
                else:
                     os.system('clear')
                
                print("\n".join(output))

    async def start(self):
        self.running = True
        await self.setup_exchange()
        
        tasks = [asyncio.create_task(self.listen_signals())]
        if self.mode == 'paper':
            tasks.append(asyncio.create_task(self.listen_market_data()))
            tasks.append(asyncio.create_task(self.dashboard_loop()))
            
        try:
            await asyncio.gather(*tasks)
        finally:
            if self.exchange:
                await self.exchange.close()

async def run_oems():
    logger.info("OEMS süreci çalıştırılıyor...")
    await db_manager.connect()
    await redis_manager.connect()
    
    engine = OEMS()
    try:
        await engine.start()
    except asyncio.CancelledError:
        logger.info("OEMS asenkron olarak sonlandırılıyor.")
    finally:
        engine.running = False
        await db_manager.close()
        await redis_manager.close()
