"""
Multi-Timeframe Teknik Analiz Feature Engineering Motoru — v2
================================================================
Saniyelik algılama + çoklu zaman dilimi:
- 1s (hızlı: tick-level özellikler, OFI, CVD)
- 5s (orta: kısa vadeli momentum)
- 15s (yavaş: mikro trend)
- 60s (LSTM: mevcut model uyumu)

25+ teknik gösterge: Mevcut 15 + OFI, CVD, VWAP, Funding Rate, Spread, vb.
"""
import numpy as np
import torch
import time
import logging
from typing import Optional, Dict, List, Tuple
from collections import deque

logger = logging.getLogger(__name__)

# Modelin giriş boyutu — her timestep'te hesaplanan gösterge sayısı
NUM_FEATURES = 15          # Mevcut LSTM uyumu (değiştirilmedi)
NUM_FAST_FEATURES = 25     # Hızlı model (LightGBM) için genişletilmiş set


class MultiTimeframeBuffer:
    """
    Çoklu zaman dilimli veri tamponu.
    Ham tick'leri alır, farklı aralıklarla örnekler ve feature hesaplar.
    """
    
    def __init__(self, symbol: str, fast_interval: int = 1,
                 medium_interval: int = 5, slow_interval: int = 15,
                 lstm_interval: int = 60) -> None:
        self.symbol = symbol
        self.fast_interval = fast_interval
        self.medium_interval = medium_interval
        self.slow_interval = slow_interval
        self.lstm_interval = lstm_interval
        
        # Tick bazlı tamponlar (saniye bazlı toplanacak)
        self.tick_prices: deque = deque(maxlen=1000)
        self.tick_timestamps: deque = deque(maxlen=1000)
        self.tick_bid_qty: deque = deque(maxlen=1000)
        self.tick_ask_qty: deque = deque(maxlen=1000)
        
        # Zaman dilimi bazlı fiyat tamponları
        self.prices_1s: deque = deque(maxlen=500)     # 1s örnekler
        self.prices_5s: deque = deque(maxlen=200)     # 5s örnekler
        self.prices_15s: deque = deque(maxlen=200)    # 15s örnekler
        self.prices_60s: deque = deque(maxlen=200)    # 60s örnekler (LSTM)
        
        # Hacim tamponları (CVD, OFI için)
        self.bid_volumes_1s: deque = deque(maxlen=500)
        self.ask_volumes_1s: deque = deque(maxlen=500)
        
        # Feature tamponları
        self.fast_features: deque = deque(maxlen=200)   # 1s features
        self.lstm_features: deque = deque(maxlen=200)   # 60s features
        
        # Zaman takibi
        self.last_sample: Dict[str, float] = {
            '1s': 0, '5s': 0, '15s': 0, '60s': 0
        }
        
        # OFI hesabı için önceki orderbook durumu
        self.prev_best_bid: float = 0.0
        self.prev_best_ask: float = 0.0
        self.prev_bid_qty: float = 0.0
        self.prev_ask_qty: float = 0.0
        
        # CVD (Cumulative Volume Delta) takibi
        self.cvd: float = 0.0
        self.cvd_history: deque = deque(maxlen=500)
        
        # Spread takibi
        self.spread_history: deque = deque(maxlen=500)
        
        # VWAP bileşenleri
        self.vwap_cum_pv: float = 0.0
        self.vwap_cum_vol: float = 0.0
        self.vwap_reset_time: float = 0.0


class FeatureEngineer:
    """
    Multi-timeframe feature engineering motoru.
    1 saniyede bir fast features, 60 saniyede bir LSTM features üretir.
    """
    
    def __init__(self, window_size: int = 60) -> None:
        self.window_size = window_size
        self.warmup_size = 50
        
        # Her sembol için multi-timeframe tampon
        self.buffers: Dict[str, MultiTimeframeBuffer] = {}
        
        # Legacy uyumluluk için eski tamponlar
        self.price_buffers: Dict[str, list] = {}
        self.feature_buffers: Dict[str, list] = {}
        self.last_sample_time: Dict[str, float] = {}
        self.sample_interval = 60  # LSTM hala 60s'de çalışır
    
    def _get_buffer(self, symbol: str) -> MultiTimeframeBuffer:
        """Sembol için tampon oluşturur veya döndürür."""
        if symbol not in self.buffers:
            self.buffers[symbol] = MultiTimeframeBuffer(symbol)
        return self.buffers[symbol]
    
    # ======================== TEKNİK GÖSTERGELER ========================
    
    @staticmethod
    def _ema(prices, period: int) -> float:
        """Exponential Moving Average (Üstel Hareketli Ortalama)"""
        k = 2.0 / (period + 1)
        ema = float(prices[0])
        for p in prices[1:]:
            ema = float(p) * k + ema * (1.0 - k)
        return ema

    @staticmethod
    def _sma(prices, period: int) -> float:
        """Simple Moving Average (Basit Hareketli Ortalama)"""
        return float(np.mean(prices[-period:]))

    @staticmethod
    def _rsi(prices, period: int = 14) -> float:
        """
        Relative Strength Index (Göreceli Güç Endeksi)
        Piyasa aşırı alım (>70) veya aşırı satım (<30) bölgelerini tespit eder.
        """
        deltas = np.diff(prices[-(period + 1):])
        gains = np.where(deltas > 0, deltas, 0.0)
        losses = np.where(deltas < 0, -deltas, 0.0)
        avg_gain = np.mean(gains) + 1e-10
        avg_loss = np.mean(losses) + 1e-10
        rs = avg_gain / avg_loss
        return (100.0 - 100.0 / (1.0 + rs)) / 100.0

    @staticmethod
    def _macd(prices) -> Tuple[float, float, float]:
        """
        Moving Average Convergence Divergence
        Returns: (macd_line, signal, histogram)
        """
        k12 = 2.0 / 13.0
        k26 = 2.0 / 27.0
        k9 = 2.0 / 10.0

        ema12 = float(prices[0])
        ema26 = float(prices[0])
        macd_vals = []

        for p in prices:
            p = float(p)
            ema12 = p * k12 + ema12 * (1 - k12)
            ema26 = p * k26 + ema26 * (1 - k26)
            macd_vals.append(ema12 - ema26)

        signal = macd_vals[0]
        for m in macd_vals[1:]:
            signal = m * k9 + signal * (1 - k9)

        macd_line = macd_vals[-1]
        histogram = macd_line - signal
        return macd_line, signal, histogram

    @staticmethod
    def _bollinger(prices, period: int = 20, num_std: float = 2.0) -> Tuple[float, float]:
        """Bollinger Bantları — %B ve Bandwidth"""
        window = prices[-period:]
        sma = np.mean(window)
        std = np.std(window) + 1e-10
        upper = sma + num_std * std
        lower = sma - num_std * std
        pct_b = (float(prices[-1]) - lower) / (upper - lower + 1e-10)
        bandwidth = (upper - lower) / (sma + 1e-10)
        return float(pct_b), float(bandwidth)

    # ======================== YENİ GÖSTERGELER ========================
    
    @staticmethod
    def _calculate_ofi(buf: MultiTimeframeBuffer, bid_price: float, 
                        ask_price: float, bid_qty: float, ask_qty: float) -> float:
        """
        Order Flow Imbalance (OFI)
        Alıcı ve satıcı tarafındaki emir akışı dengesizliğini ölçer.
        Pozitif OFI = alıcı baskısı, negatif = satıcı baskısı.
        """
        ofi = 0.0
        
        # Bid tarafı
        if bid_price >= buf.prev_best_bid:
            ofi += bid_qty
        elif bid_price < buf.prev_best_bid:
            ofi -= buf.prev_bid_qty
        
        # Ask tarafı
        if ask_price <= buf.prev_best_ask:
            ofi -= ask_qty
        elif ask_price > buf.prev_best_ask:
            ofi += buf.prev_ask_qty
        
        # Güncelle
        buf.prev_best_bid = bid_price
        buf.prev_best_ask = ask_price
        buf.prev_bid_qty = bid_qty
        buf.prev_ask_qty = ask_qty
        
        return ofi
    
    @staticmethod
    def _calculate_cvd(buf: MultiTimeframeBuffer, bid_qty: float, ask_qty: float) -> float:
        """
        Cumulative Volume Delta (CVD)
        Alıcı ve satıcı hacmi arasındaki kümülatif farkı izler.
        """
        delta = bid_qty - ask_qty
        buf.cvd += delta
        buf.cvd_history.append(buf.cvd)
        return buf.cvd
    
    @staticmethod
    def _calculate_vwap(buf: MultiTimeframeBuffer, price: float, volume: float) -> float:
        """
        Volume Weighted Average Price (VWAP)
        Hacimle ağırlıklı ortalama fiyat.
        """
        now = time.time()
        # Her saat sıfırla
        if now - buf.vwap_reset_time > 3600:
            buf.vwap_cum_pv = 0.0
            buf.vwap_cum_vol = 0.0
            buf.vwap_reset_time = now
        
        buf.vwap_cum_pv += price * volume
        buf.vwap_cum_vol += volume
        
        if buf.vwap_cum_vol > 0:
            return buf.vwap_cum_pv / buf.vwap_cum_vol
        return price

    # ======================== FEATURE VEKTÖRLERI ========================

    def extract_features(self, prices) -> np.ndarray:
        """
        Fiyat geçmişinden 15 teknik gösterge hesaplar (LSTM uyumlu).
        prices: numpy array, en az 50 eleman
        Returns: (15,) numpy float32 array
        """
        p = float(prices[-1])

        # 1. Z-Score Normalized Price
        w = prices[-60:] if len(prices) >= 60 else prices
        z_price = (p - np.mean(w)) / (np.std(w) + 1e-10)

        # 2. Anlık Getiri (% değişim)
        returns = (p - float(prices[-2])) / (float(prices[-2]) + 1e-10) * 100

        # 3. RSI(14)
        rsi = self._rsi(prices, 14)

        # 4-6. MACD (Line, Signal, Histogram)
        macd_line, macd_signal, macd_hist = self._macd(prices)
        norm = p + 1e-10
        macd_line_n = macd_line / norm * 100
        macd_signal_n = macd_signal / norm * 100
        macd_hist_n = macd_hist / norm * 100

        # 7-8. Bollinger Bands (%B, Bandwidth)
        boll_b, boll_bw = self._bollinger(prices)

        # 9. EMA(9) / Fiyat Oranı
        ema9 = self._ema(prices, 9)
        ema9_r = (ema9 - p) / norm * 100

        # 10. EMA(21) / Fiyat Oranı
        ema21 = self._ema(prices, 21)
        ema21_r = (ema21 - p) / norm * 100

        # 11. SMA(5) / Fiyat Oranı
        sma5 = self._sma(prices, 5)
        sma5_r = (sma5 - p) / norm * 100

        # 12. SMA(20) / Fiyat Oranı
        sma20 = self._sma(prices, 20)
        sma20_r = (sma20 - p) / norm * 100

        # 13. Rate of Change 5-periyot
        roc5 = (p - float(prices[-6])) / (float(prices[-6]) + 1e-10) * 100

        # 14. Rate of Change 10-periyot
        roc10 = (p - float(prices[-11])) / (float(prices[-11]) + 1e-10) * 100

        # 15. Rolling Volatilite (son 20 getirinin standart sapması)
        recent = np.diff(prices[-21:]) / (np.array(prices[-21:-1], dtype=np.float64) + 1e-10)
        volatility = float(np.std(recent)) * 100

        return np.array([
            z_price, returns, rsi,
            macd_line_n, macd_signal_n, macd_hist_n,
            boll_b, boll_bw,
            ema9_r, ema21_r, sma5_r, sma20_r,
            roc5, roc10, volatility
        ], dtype=np.float32)

    def extract_fast_features(self, symbol: str, prices_1s: np.ndarray,
                                buf: MultiTimeframeBuffer) -> Optional[np.ndarray]:
        """
        1 saniyelik verilere dayalı 25 hızlı gösterge hesaplar (LightGBM için).
        Micro-momentum, order flow ve cross-timeframe sinyaller içerir.
        """
        if len(prices_1s) < 30:
            return None
        
        p = float(prices_1s[-1])
        norm = p + 1e-10
        
        features = []
        
        # === 1. TEMEL FİYAT ÖZELLİKLERİ (1-5) ===
        # 1. Z-score (30s pencere)
        w = prices_1s[-30:]
        features.append((p - np.mean(w)) / (np.std(w) + 1e-10))
        
        # 2. 1s getiri
        features.append((p - float(prices_1s[-2])) / (float(prices_1s[-2]) + 1e-10) * 100)
        
        # 3. 5s getiri
        if len(prices_1s) >= 6:
            features.append((p - float(prices_1s[-6])) / (float(prices_1s[-6]) + 1e-10) * 100)
        else:
            features.append(0.0)
        
        # 4. 15s getiri
        if len(prices_1s) >= 16:
            features.append((p - float(prices_1s[-16])) / (float(prices_1s[-16]) + 1e-10) * 100)
        else:
            features.append(0.0)
        
        # 5. 30s getiri
        if len(prices_1s) >= 31:
            features.append((p - float(prices_1s[-31])) / (float(prices_1s[-31]) + 1e-10) * 100)
        else:
            features.append(0.0)
        
        # === 2. MİKRO MOMENTUM (6-10) ===
        # 6. RSI(14) — 1s verilerle
        features.append(self._rsi(prices_1s, min(14, len(prices_1s) - 2)))
        
        # 7. Micro EMA(5) sapması
        ema5 = self._ema(prices_1s[-20:], 5)
        features.append((ema5 - p) / norm * 100)
        
        # 8. Micro EMA(13) sapması
        ema13 = self._ema(prices_1s[-30:], 13)
        features.append((ema13 - p) / norm * 100)
        
        # 9. Micro Bollinger %B (10 periyot)
        if len(prices_1s) >= 10:
            bb_b, _ = self._bollinger(prices_1s, period=10, num_std=2.0)
            features.append(bb_b)
        else:
            features.append(0.5)
        
        # 10. Micro volatilite (10s)
        if len(prices_1s) >= 11:
            recent = np.diff(prices_1s[-11:]) / (np.array(prices_1s[-11:-1], dtype=np.float64) + 1e-10)
            features.append(float(np.std(recent)) * 100)
        else:
            features.append(0.0)
        
        # === 3. ORDER FLOW & HACİM (11-16) ===
        # 11. OFI (Order Flow Imbalance) — son değer
        if len(buf.bid_volumes_1s) > 0 and len(buf.ask_volumes_1s) > 0:
            bid_sum = sum(list(buf.bid_volumes_1s)[-10:])
            ask_sum = sum(list(buf.ask_volumes_1s)[-10:])
            total = bid_sum + ask_sum + 1e-10
            features.append((bid_sum - ask_sum) / total)
        else:
            features.append(0.0)
        
        # 12. CVD (Cumulative Volume Delta) — normalize
        if len(buf.cvd_history) >= 2:
            cvd_arr = np.array(list(buf.cvd_history)[-30:])
            cvd_z = (buf.cvd - np.mean(cvd_arr)) / (np.std(cvd_arr) + 1e-10)
            features.append(float(cvd_z))
        else:
            features.append(0.0)
        
        # 13. CVD değişim hızı (5s)
        if len(buf.cvd_history) >= 6:
            cvd_list = list(buf.cvd_history)
            features.append(cvd_list[-1] - cvd_list[-6])
        else:
            features.append(0.0)
        
        # 14. Bid/Ask imbalance oranı
        if len(buf.bid_volumes_1s) > 0 and len(buf.ask_volumes_1s) > 0:
            last_bid = list(buf.bid_volumes_1s)[-1]
            last_ask = list(buf.ask_volumes_1s)[-1]
            features.append((last_bid - last_ask) / (last_bid + last_ask + 1e-10))
        else:
            features.append(0.0)
        
        # 15. Spread (bps)
        if len(buf.spread_history) > 0:
            features.append(float(list(buf.spread_history)[-1]))
        else:
            features.append(0.0)
        
        # 16. Spread değişim (5s)
        if len(buf.spread_history) >= 6:
            sp_list = list(buf.spread_history)
            features.append(sp_list[-1] - sp_list[-6])
        else:
            features.append(0.0)
        
        # === 4. CROSS-TIMEFRAME SİNYALLER (17-21) ===
        # 17. 5s vs 1s trend uyumu
        if len(buf.prices_5s) >= 3 and len(prices_1s) >= 3:
            trend_5s = float(list(buf.prices_5s)[-1]) - float(list(buf.prices_5s)[-3])
            trend_1s = float(prices_1s[-1]) - float(prices_1s[-3])
            features.append(1.0 if (trend_5s > 0 and trend_1s > 0) or (trend_5s < 0 and trend_1s < 0) else -1.0)
        else:
            features.append(0.0)
        
        # 18. 15s vs 1s trend uyumu
        if len(buf.prices_15s) >= 3 and len(prices_1s) >= 3:
            trend_15s = float(list(buf.prices_15s)[-1]) - float(list(buf.prices_15s)[-3])
            trend_1s = float(prices_1s[-1]) - float(prices_1s[-3])
            features.append(1.0 if (trend_15s > 0 and trend_1s > 0) or (trend_15s < 0 and trend_1s < 0) else -1.0)
        else:
            features.append(0.0)
        
        # 19. Fiyat-VWAP sapması
        if buf.vwap_cum_vol > 0:
            vwap = buf.vwap_cum_pv / buf.vwap_cum_vol
            features.append((p - vwap) / norm * 100)
        else:
            features.append(0.0)
        
        # 20. Acceleration (getirinin getirisi — 2. türev)
        if len(prices_1s) >= 4:
            r1 = float(prices_1s[-1]) - float(prices_1s[-2])
            r2 = float(prices_1s[-2]) - float(prices_1s[-3])
            features.append((r1 - r2) / norm * 100)
        else:
            features.append(0.0)
        
        # 21. Jerk (ivmenin değişimi — 3. türev)
        if len(prices_1s) >= 5:
            r1 = float(prices_1s[-1]) - float(prices_1s[-2])
            r2 = float(prices_1s[-2]) - float(prices_1s[-3])
            r3 = float(prices_1s[-3]) - float(prices_1s[-4])
            acc1 = r1 - r2
            acc2 = r2 - r3
            features.append((acc1 - acc2) / norm * 100)
        else:
            features.append(0.0)
        
        # === 5. İSTATİSTİKSEL ÖZELLİKLER (22-25) ===
        # 22. Skewness (eğrilik) — 30s pencere
        if len(prices_1s) >= 30:
            rets = np.diff(prices_1s[-31:]) / (np.array(prices_1s[-31:-1], dtype=np.float64) + 1e-10)
            mean_r = np.mean(rets)
            std_r = np.std(rets) + 1e-10
            features.append(float(np.mean(((rets - mean_r) / std_r) ** 3)))
        else:
            features.append(0.0)
        
        # 23. Kurtosis (sivrilik) — 30s pencere
        if len(prices_1s) >= 30:
            rets = np.diff(prices_1s[-31:]) / (np.array(prices_1s[-31:-1], dtype=np.float64) + 1e-10)
            mean_r = np.mean(rets)
            std_r = np.std(rets) + 1e-10
            features.append(float(np.mean(((rets - mean_r) / std_r) ** 4)) - 3.0)
        else:
            features.append(0.0)
        
        # 24. Autocorrelation(1) — 30s getiri
        if len(prices_1s) >= 32:
            rets = np.diff(prices_1s[-32:])
            r1 = rets[:-1]
            r2 = rets[1:]
            corr = np.corrcoef(r1, r2)[0, 1]
            features.append(float(corr) if not np.isnan(corr) else 0.0)
        else:
            features.append(0.0)
        
        # 25. Realized volatility (10s)
        if len(prices_1s) >= 11:
            log_rets = np.diff(np.log(np.array(prices_1s[-11:], dtype=np.float64) + 1e-10))
            features.append(float(np.sqrt(np.sum(log_rets**2))) * 100)
        else:
            features.append(0.0)
        
        return np.array(features, dtype=np.float32)

    # ======================== CANLI ÇIKARIM (1s) ========================
    
    def process_new_data(self, raw_data: dict) -> Optional[torch.FloatTensor]:
        """
        Redis'ten gelen Binance depth verisini alır.
        LSTM modeli için 60s örnekleme — mevcut model uyumluluğunu korur.
        Returns: torch.FloatTensor (1, window_size, 15) veya None
        """
        try:
            symbol = raw_data.get('s', 'BTCUSDT')

            # Fiyat çıkar (L2 Book)
            if 'bids' in raw_data and 'asks' in raw_data and raw_data['bids'] and raw_data['asks']:
                price = (float(raw_data['bids'][0][0]) + float(raw_data['asks'][0][0])) / 2.0
            elif 'c' in raw_data:
                price = float(raw_data['c'])
            else:
                return None

            if price <= 0:
                return None

            # Buffer'ları başlat
            if symbol not in self.price_buffers:
                self.price_buffers[symbol] = []
                self.feature_buffers[symbol] = []
                self.last_sample_time[symbol] = 0

            # LSTM: 60s örnekleme (mevcut model uyumu)
            now = time.time()
            if now - self.last_sample_time[symbol] < self.sample_interval:
                return None
            self.last_sample_time[symbol] = now

            self.price_buffers[symbol].append(price)

            max_buf = self.warmup_size + self.window_size + 200
            if len(self.price_buffers[symbol]) > max_buf:
                self.price_buffers[symbol] = self.price_buffers[symbol][-max_buf:]

            if len(self.price_buffers[symbol]) < self.warmup_size:
                return None

            prices_arr = np.array(self.price_buffers[symbol], dtype=np.float64)
            features = self.extract_features(prices_arr)
            self.feature_buffers[symbol].append(features)

            if len(self.feature_buffers[symbol]) > self.window_size + 50:
                self.feature_buffers[symbol] = self.feature_buffers[symbol][-(self.window_size + 50):]

            if len(self.feature_buffers[symbol]) < self.window_size:
                return None

            matrix = np.array(self.feature_buffers[symbol][-self.window_size:], dtype=np.float32)
            tensor = torch.FloatTensor(matrix).unsqueeze(0)
            return tensor

        except Exception as e:
            logger.error(f"LSTM Feature hatası ({raw_data.get('s', '?')}): {e}")
            return None

    def process_fast_data(self, raw_data: dict) -> Optional[np.ndarray]:
        """
        Her saniye çağrılır — 1s hızlı feature vektörü üretir.
        LightGBM ve ensemble modeli için 25 gösterge.
        Returns: (25,) numpy float32 array veya None
        """
        try:
            symbol = raw_data.get('s', 'BTCUSDT')
            
            # Fiyat ve hacim çıkar
            bid_price, ask_price = 0.0, 0.0
            bid_qty, ask_qty = 0.0, 0.0
            
            if 'bids' in raw_data and 'asks' in raw_data:
                if raw_data['bids'] and raw_data['asks']:
                    bid_price = float(raw_data['bids'][0][0])
                    ask_price = float(raw_data['asks'][0][0])
                    bid_qty = sum(float(b[1]) for b in raw_data['bids'][:5])
                    ask_qty = sum(float(a[1]) for a in raw_data['asks'][:5])
            
            price = (bid_price + ask_price) / 2.0 if bid_price > 0 else 0.0
            if price <= 0:
                return None
            
            buf = self._get_buffer(symbol)
            now = time.time()
            
            # Tick kaydet
            buf.tick_prices.append(price)
            buf.tick_timestamps.append(now)
            buf.tick_bid_qty.append(bid_qty)
            buf.tick_ask_qty.append(ask_qty)
            
            # OFI hesapla
            if buf.prev_best_bid > 0:
                self._calculate_ofi(buf, bid_price, ask_price, bid_qty, ask_qty)
            else:
                buf.prev_best_bid = bid_price
                buf.prev_best_ask = ask_price
                buf.prev_bid_qty = bid_qty
                buf.prev_ask_qty = ask_qty
            
            # CVD hesapla
            self._calculate_cvd(buf, bid_qty, ask_qty)
            
            # VWAP güncelle
            volume = bid_qty + ask_qty
            self._calculate_vwap(buf, price, volume)
            
            # Spread kaydet
            if bid_price > 0 and ask_price > 0:
                spread_bps = (ask_price - bid_price) / ((ask_price + bid_price) / 2) * 10000
                buf.spread_history.append(spread_bps)
            
            # 1s örnekleme
            if now - buf.last_sample['1s'] >= 1.0:
                buf.last_sample['1s'] = now
                buf.prices_1s.append(price)
                buf.bid_volumes_1s.append(bid_qty)
                buf.ask_volumes_1s.append(ask_qty)
                
                # 5s örnekleme
                if now - buf.last_sample['5s'] >= 5.0:
                    buf.last_sample['5s'] = now
                    buf.prices_5s.append(price)
                
                # 15s örnekleme
                if now - buf.last_sample['15s'] >= 15.0:
                    buf.last_sample['15s'] = now
                    buf.prices_15s.append(price)
                
                # 60s örnekleme
                if now - buf.last_sample['60s'] >= 60.0:
                    buf.last_sample['60s'] = now
                    buf.prices_60s.append(price)
                
                # 1s fiyat yeterli mi?
                if len(buf.prices_1s) >= 30:
                    prices_arr = np.array(list(buf.prices_1s), dtype=np.float64)
                    fast_feat = self.extract_fast_features(symbol, prices_arr, buf)
                    if fast_feat is not None:
                        buf.fast_features.append(fast_feat)
                        return fast_feat
            
            return None
            
        except Exception as e:
            logger.error(f"Fast Feature hatası ({raw_data.get('s', '?')}): {e}")
            return None

    def get_fast_feature_window(self, symbol: str, window: int = 60) -> Optional[np.ndarray]:
        """
        Son N saniyelik fast feature matrisini döndürür.
        Returns: (window, 25) numpy array veya None
        """
        buf = self.buffers.get(symbol)
        if buf is None or len(buf.fast_features) < window:
            return None
        
        matrix = np.array(list(buf.fast_features)[-window:], dtype=np.float32)
        return matrix

    # ======================== WARMUP ========================
    
    def warmup_history(self, symbol: str, prices: list) -> None:
        """
        Başlangıçta geçmiş verileri tamponlara yükler.
        symbol: 'BTCUSDT' gibi sembol
        prices: list of floats (en az 110 tane olması önerilir)
        """
        if not prices:
            return

        # LSTM tamponlarını doldur
        self.price_buffers[symbol] = []
        self.feature_buffers[symbol] = []
        self.last_sample_time[symbol] = time.time()

        for price in prices:
            self.price_buffers[symbol].append(float(price))
            
            if len(self.price_buffers[symbol]) >= self.warmup_size:
                prices_arr = np.array(self.price_buffers[symbol], dtype=np.float64)
                features = self.extract_features(prices_arr)
                self.feature_buffers[symbol].append(features)
        
        # Multi-timeframe tamponlarını da doldur
        buf = self._get_buffer(symbol)
        for price in prices:
            buf.prices_1s.append(float(price))
            buf.prices_5s.append(float(price))
            buf.prices_15s.append(float(price))
            buf.prices_60s.append(float(price))
        
        logger.info(f"[{symbol}] Isınma tamamlandı: {len(self.feature_buffers.get(symbol, []))} LSTM + {len(buf.prices_1s)} fast özellik vektörü")

    # ======================== BATCH EĞİTİM ========================

    @staticmethod
    def compute_training_features(close_prices, window_size: int = 60, warmup: int = 50):
        """
        Eğitim verisi için toplu feature hesaplama.
        close_prices: numpy array (tüm kapanış fiyatları)
        Returns: (X_list, valid_indices)
        """
        fe = FeatureEngineer(window_size=window_size)
        all_features = []

        for i in range(warmup, len(close_prices)):
            price_slice = close_prices[max(0, i - warmup - window_size):i + 1]
            feat = fe.extract_features(price_slice)
            all_features.append(feat)

        X_list = []
        for i in range(window_size, len(all_features)):
            window = np.array(all_features[i - window_size:i], dtype=np.float32)
            X_list.append(window)

        start_idx = warmup + window_size
        return X_list, start_idx
