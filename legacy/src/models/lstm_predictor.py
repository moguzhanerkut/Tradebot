"""
LSTM + Ensemble Predictor — Yapay Zeka Motoru v2
==================================================
Saniyelik algılama + çoklu model ensemble:
- LSTM: 60s pencere, 15 gösterge (mevcut eğitilmiş model)
- LightGBM: 1s pencere, 25 gösterge (hızlı sinyal)
- Rejim Filtresi: Hurst + GARCH (strateji ağırlıklandırma)

Her saniye fast feature hesaplanır ve LightGBM + rejim çalışır.
Her 60 saniyede LSTM çıkarım yapılır ve ensemble güncellenir.
"""
import torch
import torch.nn as nn
import asyncio
import os
import json
import logging
import time
import ccxt.async_support as ccxt
from typing import Optional, Dict
from src.core.redis_client import RedisManager
from src.models.feature_engineering import FeatureEngineer, NUM_FEATURES
from src.models.regime_detector import RegimeDetector, MarketRegime
from src.models.ensemble_predictor import EnsemblePredictor
from src.config import SETTINGS, get_regime_config, get_multi_tf_config


def setup_logger():
    logger = logging.getLogger("ML_Engine")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        ch = logging.StreamHandler()
        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        ch.setFormatter(formatter)
        logger.addHandler(ch)
    return logger


class LSTMPredictor(nn.Module):
    """4 katmanlı, 512 nöronlu derin LSTM ağı."""
    
    def __init__(self, input_size: int = NUM_FEATURES, 
                 hidden_layer_size: int = 512, 
                 output_size: int = 1) -> None:
        super().__init__()
        self.lstm = nn.LSTM(input_size, hidden_layer_size, num_layers=4,
                            batch_first=True, dropout=0.2)
        self.fc1 = nn.Linear(hidden_layer_size, 1024)
        self.relu = nn.ReLU()
        self.dropout = nn.Dropout(0.1)
        self.fc2 = nn.Linear(1024, output_size)

    def forward(self, input_seq: torch.Tensor) -> torch.Tensor:
        lstm_out, _ = self.lstm(input_seq)
        x = self.fc1(lstm_out[:, -1, :])
        x = self.relu(x)
        x = self.dropout(x)
        predictions = self.fc2(x)
        return predictions


class MLEngine:
    """
    Yapay Zeka Motoru — Saniyelik algılama.
    Her saniye fast features → LightGBM + rejim
    Her 60 saniye LSTM inference → ensemble birleşim
    """
    
    def __init__(self, logger) -> None:
        self.logger = logger
        self.running = False
        self.redis_mgr = RedisManager()
        
        # Konfigürasyon
        regime_cfg = get_regime_config()
        tf_cfg = get_multi_tf_config()
        model_cfg = SETTINGS.get('model', {})
        
        # Feature engineering (multi-timeframe)
        self.fe = FeatureEngineer(window_size=tf_cfg['feature_window_size'])
        
        # Rejim detektörü
        self.regime = RegimeDetector(
            hurst_window=regime_cfg['hurst_window'],
            trending_threshold=regime_cfg['hurst_trending_threshold'],
            mean_revert_threshold=regime_cfg['hurst_mean_revert_threshold'],
            vol_high_pctile=regime_cfg['volatility_high_percentile'],
            vol_low_pctile=regime_cfg['volatility_low_percentile'],
            update_interval=regime_cfg['regime_update_interval'],
        )
        
        # Ensemble predictor
        ensemble_w = model_cfg.get('ensemble_weights', {})
        self.ensemble = EnsemblePredictor(
            lstm_weight=ensemble_w.get('lstm', 0.4),
            lgbm_weight=ensemble_w.get('lightgbm', 0.35),
            regime_weight=ensemble_w.get('regime', 0.25),
        )
        
        # Cihaz seçimi
        self.device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
        self.logger.info(f"PyTorch işlem cihazı: {self.device}")

        # LSTM model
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
                f"LSTM Ağırlıkları Yüklendi! "
                f"(Giriş: {NUM_FEATURES} gösterge, Mimari: 4×512 LSTM)"
            )
        else:
            self.logger.warning(
                "DİKKAT! 'tradebot_model.pth' bulunamadı. "
                "Lütfen önce `python train.py` ile modeli eğitin."
            )

        self.model.eval()
        
        # Sinyal ayarları
        self.signal_threshold = model_cfg.get('signal_threshold', 0.003)
        self.confirmation_count = model_cfg.get('confirmation_count', 2)
        self.cooldown_seconds = model_cfg.get('cooldown_seconds', 30)

        # Sinyal onaylama ve cooldown
        self.signal_confirmations: Dict[str, dict] = {}
        self.trade_cooldowns: Dict[str, float] = {}
        
        # LSTM skorları cache (ensemble için)
        self.lstm_scores: Dict[str, float] = {}
        
        # İstatistikler
        self.inference_count = 0
        self.fast_inference_count = 0
        self.signal_count = 0

    async def listen_redis(self) -> None:
        """Redis'ten gelen piyasa verisini dinler ve işler."""
        await self.redis_mgr.connect()
        pubsub = await self.redis_mgr.subscribe('market_data')
        self.logger.info(
            "ML motoru Redis 'market_data' kanalını dinlemeye başladı. "
            "Saniyelik algılama AKTIF."
        )

        while self.running:
            try:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=0.05
                )
                if message and message['type'] == 'message':
                    data = json.loads(message['data'])
                    symbol = data.get('s', 'BTCUSDT')
                    
                    # === 1. FAST PIPELINE (her tick) ===
                    fast_features = self.fe.process_fast_data(data)
                    
                    if fast_features is not None:
                        self.fast_inference_count += 1
                        
                        # Fiyat al
                        price = 0.0
                        if 'bids' in data and data['bids']:
                            price = (float(data['bids'][0][0]) + float(data['asks'][0][0])) / 2.0
                        
                        # Rejim güncelle
                        if price > 0:
                            regime = self.regime.detect_regime(symbol, price)
                            regime_weights = self.regime.get_strategy_weights(regime)
                        else:
                            regime_weights = {'momentum': 0.33, 'mean_reversion': 0.33, 'breakout': 0.34}
                        
                        # Ensemble tahmin (LSTM skoru cache'ten)
                        lstm_score = self.lstm_scores.get(symbol, 0.0)
                        final_score, signal, details = self.ensemble.predict(
                            symbol, lstm_score, fast_features, regime_weights
                        )
                        
                        # Online eğitim kaydı
                        if price > 0:
                            self.ensemble.record_for_training(symbol, price, fast_features)
                            self.ensemble.update_training(symbol, price)
                        
                        # Dashboard için skor yaz
                        regime_str = self.regime.get_regime(symbol).value[:4]
                        await self.redis_mgr.hset(
                            'ml_scores', symbol,
                            f"{final_score:.6f}|{signal}|{regime_str}"
                        )
                        
                        # Sinyal onaylama ve yayınlama
                        if signal != "NEUTRAL":
                            await self._process_signal(symbol, signal, final_score)
                    
                    # === 2. LSTM PIPELINE (60s) ===
                    tensor = self.fe.process_new_data(data)
                    if tensor is not None:
                        tensor = tensor.to(self.device)
                        with torch.no_grad():
                            prediction = self.model(tensor)
                        
                        pred_val = prediction.item()
                        self.lstm_scores[symbol] = pred_val
                        self.inference_count += 1

            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"ML dinleme hatası: {e}")
                await asyncio.sleep(0.5)

    async def _process_signal(self, symbol: str, signal: str, score: float) -> None:
        """Sinyal onaylama ve cooldown mantığı."""
        prev = self.signal_confirmations.get(symbol, {})
        
        if prev.get('direction') == signal:
            prev['count'] = prev.get('count', 0) + 1
        else:
            prev = {'direction': signal, 'count': 1}
        self.signal_confirmations[symbol] = prev
        
        # N ardışık onay + cooldown kontrolü
        now = time.time()
        last_trade_time = self.trade_cooldowns.get(symbol, 0)
        
        if prev['count'] >= self.confirmation_count and \
           (now - last_trade_time) >= self.cooldown_seconds:
            
            sig_data = {
                'symbol': symbol,
                'signal': signal,
                'confidence': score,
                'sender': 'EnsembleEngine',
                'regime': self.regime.get_regime(symbol).value,
            }
            await self.redis_mgr.publish('trading_signals', sig_data)
            self.trade_cooldowns[symbol] = now
            self.signal_confirmations[symbol] = {'direction': None, 'count': 0}
            self.signal_count += 1

    async def warmup_all_symbols(self) -> None:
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
            
            valid_symbols_map = {}
            for s in symbols_config:
                normalized = s.replace('USDT', '/USDT') if '/' not in s else s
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
                            
                            # Rejim detektörünü de ısıt
                            for p in prices:
                                self.regime.detect_regime(api_sym, p)
                        else:
                            self.logger.warning(f"  [{api_sym}] Yetersiz veri.")
                    except Exception:
                        pass

            tasks = [fetch_one(ccxt_s, api_s) for ccxt_s, api_s in valid_symbols_map.items()]
            await asyncio.gather(*tasks)
            self.logger.info("✅ Isınma süreci tamamlandı!")
        except Exception as e:
            self.logger.error(f"❌ Isınma sürecinde kritik hata: {e}")
        finally:
            try:
                await exchange.close()
            except Exception:
                pass

    async def _stats_loop(self) -> None:
        """Periyodik istatistik raporu."""
        while self.running:
            await asyncio.sleep(120)
            
            ensemble_status = self.ensemble.get_component_status()
            regimes = self.regime.get_all_regimes()
            regime_summary = {}
            for sym, info in regimes.items():
                r = info['regime']
                regime_summary[r] = regime_summary.get(r, 0) + 1
            
            lgbm_status = 'Eğitimli' if ensemble_status['lgbm_trained'] else f"Isınıyor ({ensemble_status['lgbm_training_samples']}/{ensemble_status['lgbm_min_required']})"
            self.logger.info(
                f"📊 ML İstatistik | "
                f"LSTM: {self.inference_count} çıkarım | "
                f"Fast: {self.fast_inference_count} çıkarım | "
                f"Sinyal: {self.signal_count} | "
                f"LightGBM: {lgbm_status} | "
                f"Rejimler: {regime_summary}"
            )

    async def start(self) -> None:
        """ML motorunu başlatır."""
        self.running = True
        try:
            await self.warmup_all_symbols()
            
            tasks = [
                asyncio.create_task(self.listen_redis()),
                asyncio.create_task(self._stats_loop()),
            ]
            await asyncio.gather(*tasks)
        except Exception as e:
            self.logger.error(f"MLEngine Hatası: {e}")
        finally:
            try:
                await self.redis_mgr.close()
            except Exception:
                pass


def run_ml_engine() -> None:
    """Multiprocessing için ML fonksiyonu."""
    logger = setup_logger()
    logger.info(
        f"ML Predictor başlatılıyor — "
        f"Ensemble: LSTM + LightGBM + Rejim Filtresi | "
        f"Saniyelik algılama AKTIF"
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
