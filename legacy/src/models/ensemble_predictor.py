"""
Ensemble Sinyal Üretici — LSTM + LightGBM + Rejim Filtresi
=============================================================
3 bağımsız modelin sinyallerini rejim ağırlıklarıyla birleştirir:
1. LSTM: Derin öğrenme (60s pencere, 15 gösterge) — trend yakalama
2. LightGBM: Gradient boosting (1s pencere, 25 gösterge) — hızlı tepki
3. Rejim Filtresi: Hurst + GARCH bazlı strateji ağırlıklandırma

Saniyelik algılama LightGBM ile, trend doğrulama LSTM ile yapılır.
"""
import numpy as np
import logging
import time
import pickle
import os
from typing import Optional, Dict, Tuple
from collections import deque

logger = logging.getLogger(__name__)

# LightGBM opsiyonel (yüklenmemişse sadece LSTM + rejim çalışır)
try:
    import lightgbm as lgb
    HAS_LIGHTGBM = True
except (ImportError, ValueError, OSError) as _lgb_err:
    HAS_LIGHTGBM = False
    lgb = None
    logger.warning(f"LightGBM yüklenemedi ({type(_lgb_err).__name__}). Ensemble sadece LSTM + Rejim ile çalışacak.")


class LightGBMSignalModel:
    """
    LightGBM tabanlı hızlı sinyal modeli.
    1 saniyelik 25 gösterge ile çalışır.
    Çıktı: [-1, 1] arası sürekli sinyal skoru.
    """
    
    def __init__(self) -> None:
        self.model = None
        self.is_trained = False
        self.feature_importance: Optional[np.ndarray] = None
        
        # Online öğrenme için veri tamponu
        self.train_buffer_X: deque = deque(maxlen=10000)
        self.train_buffer_y: deque = deque(maxlen=10000)
        self.min_train_samples = 500
        self.last_train_time = 0.0
        self.retrain_interval = 3600  # Her saat yeniden eğit
    
    def predict(self, features: np.ndarray) -> float:
        """
        Tek bir feature vektöründen sinyal üretir.
        features: (25,) array
        Returns: float [-1, 1] — negatif=SHORT, pozitif=LONG
        """
        if not self.is_trained or self.model is None:
            return 0.0
        
        try:
            pred = self.model.predict(features.reshape(1, -1))[0]
            # Tanh ile [-1, 1] arasına sıkıştır
            return float(np.tanh(pred))
        except Exception as e:
            logger.error(f"LightGBM tahmin hatası: {e}")
            return 0.0
    
    def add_training_sample(self, features: np.ndarray, 
                             future_return: float) -> None:
        """Online öğrenme için veri noktası ekler."""
        self.train_buffer_X.append(features)
        self.train_buffer_y.append(future_return)
    
    def should_retrain(self) -> bool:
        """Yeniden eğitim gerekip gerekmediğini kontrol eder."""
        now = time.time()
        has_enough_data = len(self.train_buffer_X) >= self.min_train_samples
        time_elapsed = (now - self.last_train_time) > self.retrain_interval
        return has_enough_data and (not self.is_trained or time_elapsed)
    
    def train(self) -> bool:
        """Tampondaki verilerle modeli eğitir."""
        if not HAS_LIGHTGBM:
            return False
        
        if len(self.train_buffer_X) < self.min_train_samples:
            return False
        
        try:
            X = np.array(list(self.train_buffer_X), dtype=np.float32)
            y = np.array(list(self.train_buffer_y), dtype=np.float32)
            
            # NaN ve Inf temizle
            mask = np.isfinite(X).all(axis=1) & np.isfinite(y)
            X = X[mask]
            y = y[mask]
            
            if len(X) < 100:
                return False
            
            # Eğitim/doğrulama bölümü
            split = int(len(X) * 0.8)
            train_data = lgb.Dataset(X[:split], label=y[:split])
            valid_data = lgb.Dataset(X[split:], label=y[split:])
            
            params = {
                'objective': 'regression',
                'metric': 'mse',
                'learning_rate': 0.05,
                'num_leaves': 31,
                'max_depth': 6,
                'min_child_samples': 20,
                'subsample': 0.8,
                'colsample_bytree': 0.8,
                'reg_alpha': 0.1,
                'reg_lambda': 0.1,
                'verbose': -1,
                'n_jobs': -1,
            }
            
            callbacks = [lgb.log_evaluation(period=0)]
            
            self.model = lgb.train(
                params,
                train_data,
                num_boost_round=200,
                valid_sets=[valid_data],
                callbacks=callbacks + [lgb.early_stopping(stopping_rounds=20)],
            )
            
            self.is_trained = True
            self.last_train_time = time.time()
            self.feature_importance = self.model.feature_importance(importance_type='gain')
            
            # Doğrulama skoru
            val_pred = self.model.predict(X[split:])
            mse = float(np.mean((val_pred - y[split:]) ** 2))
            logger.info(f"LightGBM eğitimi tamamlandı | Örnekler: {len(X)} | Val MSE: {mse:.6f}")
            
            return True
            
        except Exception as e:
            logger.error(f"LightGBM eğitim hatası: {e}")
            return False
    
    def save(self, path: str = 'lightgbm_model.txt') -> None:
        """Modeli diske kaydeder."""
        if self.model is not None:
            self.model.save_model(path)
            logger.info(f"LightGBM modeli kaydedildi: {path}")
    
    def load(self, path: str = 'lightgbm_model.txt') -> bool:
        """Modeli diskten yükler."""
        if not HAS_LIGHTGBM:
            return False
        if os.path.exists(path):
            try:
                self.model = lgb.Booster(model_file=path)
                self.is_trained = True
                logger.info(f"LightGBM modeli yüklendi: {path}")
                return True
            except Exception as e:
                logger.error(f"LightGBM yükleme hatası: {e}")
        return False


class EnsemblePredictor:
    """
    Ensemble sinyal birleştirici.
    LSTM, LightGBM ve rejim filtresinin çıktılarını ağırlıklı birleştirir.
    """
    
    def __init__(self, lstm_weight: float = 0.4,
                 lgbm_weight: float = 0.35,
                 regime_weight: float = 0.25) -> None:
        
        self.base_weights = {
            'lstm': lstm_weight,
            'lgbm': lgbm_weight,
            'regime': regime_weight,
        }
        
        # LightGBM model
        self.lgbm = LightGBMSignalModel()
        self.lgbm.load()
        
        # Sinyal geçmişi (performans takibi)
        self.signal_history: Dict[str, deque] = {}
        
        # Future return takibi (LightGBM online eğitim için)
        self.pending_returns: Dict[str, dict] = {}  # symbol -> {time, price, features}
        
        logger.info(
            f"Ensemble Predictor başlatıldı | "
            f"Ağırlıklar: LSTM={lstm_weight}, LightGBM={lgbm_weight}, Regime={regime_weight}"
        )
    
    def predict(self, symbol: str, lstm_score: float,
                fast_features: Optional[np.ndarray],
                regime_weights: dict) -> Tuple[float, str, dict]:
        """
        Ensemble tahmin üretir.
        
        Args:
            symbol: Sembol adı
            lstm_score: LSTM model çıktısı (regresyon skoru)
            fast_features: 1s feature vektörü (25,) — LightGBM için
            regime_weights: Rejim bazlı strateji ağırlıkları
        
        Returns:
            (final_score, signal, details)
            - final_score: [-1, 1] arası birleşik skor
            - signal: "LONG" | "SHORT" | "NEUTRAL"
            - details: Bileşen skorları
        """
        scores = {}
        weights = dict(self.base_weights)
        
        # 1. LSTM sinyali (normalize: tanh ile [-1, 1])
        lstm_signal = float(np.tanh(lstm_score * 100))  # Orijinal skor çok küçük, ölçekle
        scores['lstm'] = lstm_signal
        
        # 2. LightGBM sinyali (1s bazlı)
        lgbm_signal = 0.0
        if fast_features is not None and self.lgbm.is_trained:
            lgbm_signal = self.lgbm.predict(fast_features)
        elif fast_features is not None:
            # LightGBM eğitilmemişse, basit momentum sinyali kullan
            # Feature[1] = 1s getiri, Feature[2] = 5s getiri
            lgbm_signal = float(np.tanh(fast_features[1] * 10 + fast_features[2] * 5))
        
        scores['lgbm'] = lgbm_signal
        
        # 3. Rejim bazlı ağırlık ayarlaması
        momentum_w = regime_weights.get('momentum', 0.33)
        mr_w = regime_weights.get('mean_reversion', 0.33)
        
        # LSTM momentum ağırlığı
        lstm_adjusted = lstm_signal * momentum_w
        # LightGBM her iki modda da kullanılabilir
        lgbm_adjusted = lgbm_signal * (momentum_w * 0.6 + mr_w * 0.4)
        
        scores['lstm_adjusted'] = lstm_adjusted
        scores['lgbm_adjusted'] = lgbm_adjusted
        
        # 4. Ağırlıklı birleşim
        if not self.lgbm.is_trained:
            weights['lstm'] = 0.65
            weights['lgbm'] = 0.15
            weights['regime'] = 0.20
        
        final_score = (
            weights['lstm'] * lstm_adjusted +
            weights['lgbm'] * lgbm_adjusted
        )
        
        # 5. ORDER FLOW & CVD & MULTI-TIMEFRAME CONFLUENCE (3-Pillar Güçlendirme)
        confluence_multiplier = 1.0
        if fast_features is not None and len(fast_features) >= 18:
            ofi = fast_features[10]           # Order Flow Imbalance
            cvd = fast_features[11]           # CVD Z-score
            trend_5s = fast_features[16]      # 5s vs 1s trend uyumu
            trend_15s = fast_features[17]     # 15s vs 1s trend uyumu
            
            # LONG yönü için mikro teyit
            if final_score > 0:
                if ofi > 0 and cvd > 0 and (trend_5s > 0 or trend_15s > 0):
                    confluence_multiplier = 1.35  # Güçlü alıcı teyidi
                elif ofi < 0 and cvd < 0:
                    confluence_multiplier = 0.40  # Satıcı baskısı varken alım yapma!
            # SHORT yönü için mikro teyit
            elif final_score < 0:
                if ofi < 0 and cvd < 0 and (trend_5s > 0 or trend_15s > 0):
                    confluence_multiplier = 1.35  # Güçlü satıcı teyidi
                elif ofi > 0 and cvd > 0:
                    confluence_multiplier = 0.40  # Alıcı baskısı varken shortlama!
                    
        final_score *= confluence_multiplier
        
        # Rejim çarpanı (volatil/random piyasada sinyali filtrele)
        breakout_w = regime_weights.get('breakout', 0.33)
        if breakout_w > 0.4:  # Volatil rejim
            final_score *= 0.65
        
        # 6. Sinyal sınıflandırması — Eşik 0.30'a yükseltildi (yüksek kaliteli teyitli işlemler)
        signal = "NEUTRAL"
        threshold = 0.30
        if final_score > threshold:
            signal = "LONG"
        elif final_score < -threshold:
            signal = "SHORT"
        
        details = {
            'lstm_raw': lstm_score,
            'lstm_signal': lstm_signal,
            'lgbm_signal': lgbm_signal,
            'confluence_multiplier': confluence_multiplier,
            'final_score': final_score,
            'regime_momentum_w': momentum_w,
            'lgbm_trained': self.lgbm.is_trained,
        }
        
        return final_score, signal, details
    
    def record_for_training(self, symbol: str, price: float,
                             fast_features: Optional[np.ndarray]) -> None:
        """
        Online eğitim için mevcut durumu kaydeder.
        5 saniye sonra gerçek getiriyle eşleştirilecek.
        """
        if fast_features is None:
            return
        
        self.pending_returns[symbol] = {
            'time': time.time(),
            'price': price,
            'features': fast_features.copy(),
        }
    
    def update_training(self, symbol: str, current_price: float) -> None:
        """
        Bekleyen eğitim kayıtlarını gerçek getiriyle eşleştirir.
        5 saniye önceki tahmin ile şimdiki fiyatı karşılaştırır.
        """
        pending = self.pending_returns.get(symbol)
        if pending is None:
            return
        
        elapsed = time.time() - pending['time']
        if elapsed < 5.0:
            return
        
        # 5 saniyelik getiri
        future_return = (current_price - pending['price']) / (pending['price'] + 1e-10) * 100
        
        # LightGBM'e eğitim verisi ekle
        self.lgbm.add_training_sample(pending['features'], future_return)
        
        # Temizle
        del self.pending_returns[symbol]
        
        # Periyodik yeniden eğitim
        if self.lgbm.should_retrain():
            self.lgbm.train()
    
    def get_component_status(self) -> dict:
        """Model bileşenlerinin durumunu döndürür."""
        return {
            'lstm': True,  # Her zaman aktif
            'lgbm_trained': self.lgbm.is_trained,
            'lgbm_training_samples': len(self.lgbm.train_buffer_X),
            'lgbm_min_required': self.lgbm.min_train_samples,
            'pending_returns': len(self.pending_returns),
        }
