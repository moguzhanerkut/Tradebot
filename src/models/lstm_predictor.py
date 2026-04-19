"""
LSTM Predictor — Ağırlaştırılmış Yapay Zeka Motoru
===================================================
15 teknik gösterge girdisi ile çalışan derin LSTM mimarisi.
4 katman, 512 nöron, 1024 dense çıkış.
"""
import torch
import torch.nn as nn
import asyncio
import os
import json
import logging
import ccxt.async_support as ccxt
from src.core.redis_client import RedisManager
from src.models.feature_engineering import FeatureEngineer, NUM_FEATURES
from src.config import SETTINGS


def setup_logger():
    logger = logging.getLogger("ML_Engine")
    logger.setLevel(logging.INFO)
    ch = logging.StreamHandler()
    formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    ch.setFormatter(formatter)
    logger.addHandler(ch)
    return logger


class LSTMPredictor(nn.Module):
    def __init__(self, input_size=NUM_FEATURES, hidden_layer_size=512, output_size=1):
        super().__init__()
        # Ağırlaştırılmış Mimari:
        # - Giriş: 15 teknik gösterge (RSI, MACD, Bollinger, EMA, SMA, ROC, Vol)
        # - 4 Katman LSTM, 512 gizli nöron
        # - Dropout %20 (aşırı ezberlemeyi engeller)
        # - Dense: 512 -> 1024 -> 1
        self.lstm = nn.LSTM(input_size, hidden_layer_size, num_layers=4,
                            batch_first=True, dropout=0.2)
        self.fc1 = nn.Linear(hidden_layer_size, 1024)
        self.relu = nn.ReLU()
        self.dropout = nn.Dropout(0.1)
        self.fc2 = nn.Linear(1024, output_size)

    def forward(self, input_seq):
        lstm_out, _ = self.lstm(input_seq)
        x = self.fc1(lstm_out[:, -1, :])
        x = self.relu(x)
        x = self.dropout(x)
        predictions = self.fc2(x)
        return predictions


class MLEngine:
    def __init__(self, logger):
        self.logger = logger
        self.running = False
        self.redis_mgr = RedisManager()
        self.fe = FeatureEngineer(window_size=SETTINGS['model']['feature_window_size'])

        # Cihaz seçimi: CUDA varsa GPU kullan
        self.device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
        self.logger.info(f"PyTorch işlem cihazı: {self.device}")

        # Model: 15 feature girdili ağır LSTM
        self.model = LSTMPredictor(
            input_size=NUM_FEATURES,
            hidden_layer_size=512
        ).to(self.device)

        # Eğitilmiş ağırlıkları yükle
        if os.path.exists('tradebot_model.pth'):
            self.model.load_state_dict(
                torch.load('tradebot_model.pth', map_location=self.device)
            )
            self.logger.info(
                f"Eğitilmiş Yapay Zeka Ağı yüklendi! "
                f"(Giriş: {NUM_FEATURES} gösterge, Mimari: 4×512 LSTM)"
            )
        else:
            self.logger.warning(
                "DİKKAT! 'tradebot_model.pth' bulunamadı. "
                "Lütfen önce `python train.py` ile modeli eğitin."
            )

        self.model.eval()

        # İnference sayacı (dashboard'da göstermek için)
        self.inference_count = 0
        # Sinyal onaylama: aynı yönde 2 ardışık sinyal gerekir
        self.signal_confirmations = {}  # symbol -> {'direction': str, 'count': int}
        # Cooldown: aynı sembolde 120 saniye bekleme
        self.trade_cooldowns = {}  # symbol -> last_trade_timestamp

    async def listen_redis(self):
        await self.redis_mgr.connect()
        pubsub = await self.redis_mgr.subscribe('market_data')
        self.logger.info("ML motoru Redis 'market_data' kanalını dinlemeye başladı.")

        while self.running:
            try:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=0.1
                )
                if message and message['type'] == 'message':
                    data = json.loads(message['data'])
                    symbol = data.get('s', 'BTCUSDT')
                    tensor = self.fe.process_new_data(data)

                    if tensor is not None:
                        # GPU'ya gönder ve çıkarım yap
                        tensor = tensor.to(self.device)
                        with torch.no_grad():
                            prediction = self.model(tensor)

                        pred_val = prediction.item()
                        self.inference_count += 1

                        # Sinyal belirle — eşik 10× yükseltildi (gürültüyü filtreler)
                        signal = "NEUTRAL"
                        if pred_val > 0.003:
                            signal = "LONG"
                        elif pred_val < -0.003:
                            signal = "SHORT"

                        # SİNYAL ONAYLAMA: Aynı yönde 2 ardışık sinyal gerekir
                        if signal != "NEUTRAL":
                            prev = self.signal_confirmations.get(symbol, {})
                            if prev.get('direction') == signal:
                                prev['count'] = prev.get('count', 0) + 1
                            else:
                                prev = {'direction': signal, 'count': 1}
                            self.signal_confirmations[symbol] = prev

                            # 2 ardışık onay + 120 saniye cooldown
                            import time as _time
                            now = _time.time()
                            last_trade_time = self.trade_cooldowns.get(symbol, 0)
                            
                            if prev['count'] >= 2 and (now - last_trade_time) >= 120:
                                sig_data = {
                                    'symbol': symbol,
                                    'signal': signal,
                                    'confidence': pred_val,
                                    'sender': 'MLEngine'
                                }
                                await self.redis_mgr.publish('trading_signals', sig_data)
                                self.trade_cooldowns[symbol] = now
                                self.signal_confirmations[symbol] = {'direction': None, 'count': 0}
                        else:
                            # NEUTRAL sinyali ardışık sayacı sıfırlar
                            self.signal_confirmations[symbol] = {'direction': None, 'count': 0}

                        # Dashboard için skoru Redis Hash'e yaz
                        await self.redis_mgr.redis.hset(
                            'ml_scores', symbol,
                            f"{pred_val:.6f}|{signal}"
                        )

            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"ML dinleme hatası: {e}")
                await asyncio.sleep(1)

    async def warmup_all_symbols(self):
        """Binance'ten tüm semboller için geçmiş verileri çeker ve modelleri ısıtır."""
        symbols_config = SETTINGS['exchange']['symbols']
        self.logger.info("📡 Borsa piyasa verileri yükleniyor...")
        
        exchange_id = SETTINGS['exchange']['id']
        exchange_class = getattr(ccxt, exchange_id)
        exchange = exchange_class({
            'enableRateLimit': True,
            'options': {'defaultType': 'future'}
        })
        if SETTINGS['exchange'].get('testnet'):
            exchange.set_sandbox_mode(True)

        try:
            markets = await exchange.load_markets()
            
            # Sadece borsada var olan ve USDT çifti olanları filtrele
            valid_symbols_map = {} # ccxt_symbol -> api_symbol
            for s in symbols_config:
                normalized = s.replace('USDT', '/USDT') if '/' not in s else s
                # CCXT Futures formatları: 'BTC/USDT' veya 'BTC/USDT:USDT'
                candidates = [normalized, normalized + ':USDT']
                for cand in candidates:
                    if cand in markets:
                        api_sym = s.replace('/', '').replace(':USDT', '')
                        valid_symbols_map[cand] = api_sym
                        break
            
            valid_list = list(valid_symbols_map.keys())
            self.logger.info(f"📊 {len(valid_list)} geçerli sembol bulundu. Isınma başlatılıyor...")
            
            semaphore = asyncio.Semaphore(3)

            async def fetch_one(ccxt_sym, api_sym):
                async with semaphore:
                    try:
                        await asyncio.sleep(0.1)
                        candles = await exchange.fetch_ohlcv(ccxt_sym, timeframe='1m', limit=120)
                        if candles and len(candles) >= 50:
                            prices = [c[4] for c in candles]
                            self.fe.warmup_history(api_sym, prices)
                        else:
                            self.logger.warning(f"  [{api_sym}] Yetersiz veri.")
                    except Exception as e:
                        # Hataları daha sessiz geç, logları kirletme
                        pass

            tasks = [fetch_one(ccxt_s, api_s) for ccxt_s, api_s in valid_symbols_map.items()]
            await asyncio.gather(*tasks)
            self.logger.info("✅ Isınma süreci tamamlandı!")
        except Exception as e:
            self.logger.error(f"❌ Isınma sürecinde kritik hata: {e}")
        finally:
            try:
                await exchange.close()
            except:
                pass

    async def start(self):
        self.running = True
        try:
            await self.warmup_all_symbols()
            await self.listen_redis()
        except Exception as e:
            self.logger.error(f"MLEngine Hatası: {e}")
        finally:
            # Shutdown sırasında 'no running event loop' hatasını yut
            try:
                await self.redis_mgr.close()
            except RuntimeError:
                pass
            except Exception:
                pass


def run_ml_engine():
    """Multiprocessing için ML fonksiyonu"""
    logger = setup_logger()
    logger.info(
        f"ML Predictor başlatılıyor — "
        f"{NUM_FEATURES} Teknik Gösterge × 4-Katmanlı 512-Nöron Ağır LSTM"
    )

    engine = MLEngine(logger)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        loop.run_until_complete(engine.start())
    except KeyboardInterrupt:
        logger.info("ML motoru manuel kapatıldı.")
    finally:
        engine.running = False
        loop.close()
