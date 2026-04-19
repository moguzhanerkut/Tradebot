"""
Teknik Analiz Feature Engineering Motoru
========================================
15 adet teknik gösterge (RSI, MACD, Bollinger, EMA, SMA, ROC, Volatilite)
hesaplayarak LSTM modeline zengin feature vektörleri sunar.

Hem canlı (streaming/inference) hem eğitim (batch/training) modunda çalışır.
"""
import numpy as np
import torch
import time
import logging

logger = logging.getLogger(__name__)

# Modelin giriş boyutu — her timestep'te 15 teknik gösterge hesaplanır
NUM_FEATURES = 15


class FeatureEngineer:
    def __init__(self, window_size=60):
        self.window_size = window_size
        # Teknik göstergelerin hesaplanabilmesi için minimum fiyat geçmişi
        # MACD(26) + Signal(9) = 35 minimum, güvenlik payıyla 50
        self.warmup_size = 50
        # Her coin için ayrı tampon
        self.price_buffers = {}    # symbol -> [float]
        self.feature_buffers = {}  # symbol -> [[15 floats]]
        self.last_sample_time = {} # symbol -> float (son örnekleme zamanı)
        # Zamana dayalı örnekleme aralığı (saniye)
        # Eğitim 1 dakikalık mumlarla yapıldı (60 örnek = 60 dakika).
        # Canlıda her 60 saniyede 1 fiyat alarak tam uyum sağlıyoruz.
        self.sample_interval = 60  # saniye (1 dakika)

    # ======================== TEKNİK GÖSTERGELER ========================

    @staticmethod
    def _ema(prices, period):
        """Exponential Moving Average (Üstel Hareketli Ortalama)"""
        k = 2.0 / (period + 1)
        ema = float(prices[0])
        for p in prices[1:]:
            ema = float(p) * k + ema * (1.0 - k)
        return ema

    @staticmethod
    def _sma(prices, period):
        """Simple Moving Average (Basit Hareketli Ortalama)"""
        return float(np.mean(prices[-period:]))

    @staticmethod
    def _rsi(prices, period=14):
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
        return (100.0 - 100.0 / (1.0 + rs)) / 100.0  # 0-1 arasına normalize

    @staticmethod
    def _macd(prices):
        """
        Moving Average Convergence Divergence
        Trend yönü ve momentum gücünü ölçer. 3 bileşen döner:
        - MACD Line (EMA12 - EMA26)
        - Signal Line (MACD'nin EMA9'u)
        - Histogram (MACD - Signal)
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

        # Signal line (9-period EMA of MACD line)
        signal = macd_vals[0]
        for m in macd_vals[1:]:
            signal = m * k9 + signal * (1 - k9)

        macd_line = macd_vals[-1]
        histogram = macd_line - signal
        return macd_line, signal, histogram

    @staticmethod
    def _bollinger(prices, period=20, num_std=2.0):
        """
        Bollinger Bantları — Volatilite temelli destek/direnç göstergesi.
        %B: Fiyatın bant içindeki konumu (0=alt, 1=üst)
        Bandwidth: Bantların genişliği (volatilite ölçüsü)
        """
        window = prices[-period:]
        sma = np.mean(window)
        std = np.std(window) + 1e-10
        upper = sma + num_std * std
        lower = sma - num_std * std
        pct_b = (float(prices[-1]) - lower) / (upper - lower + 1e-10)
        bandwidth = (upper - lower) / (sma + 1e-10)
        return float(pct_b), float(bandwidth)

    # ======================== FEATURE VEKTÖRÜ ========================

    def extract_features(self, prices):
        """
        Fiyat geçmişinden 15 teknik gösterge hesaplar.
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
        norm = p + 1e-10  # Fiyata göre normalize et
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
            z_price,        # 1  — Normalize Edilmiş Fiyat
            returns,        # 2  — Anlık Getiri (%)
            rsi,            # 3  — RSI(14)
            macd_line_n,    # 4  — MACD Line
            macd_signal_n,  # 5  — MACD Signal
            macd_hist_n,    # 6  — MACD Histogram
            boll_b,         # 7  — Bollinger %B
            boll_bw,        # 8  — Bollinger Bandwidth
            ema9_r,         # 9  — EMA(9) Sapması
            ema21_r,        # 10 — EMA(21) Sapması
            sma5_r,         # 11 — SMA(5) Sapması
            sma20_r,        # 12 — SMA(20) Sapması
            roc5,           # 13 — Momentum(5)
            roc10,          # 14 — Momentum(10)
            volatility      # 15 — Volatilite
        ], dtype=np.float32)

    # ======================== CANLI ÇIKARIM ========================

    def process_new_data(self, raw_data):
        """
        Redis'ten gelen Binance depth verisini alır, teknik analiz
        göstergeleriyle zenginleştirir ve LSTM'e hazır tensor döner.
        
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

            # ZAMANA DAYALI ÖRNEKLEME: Eğitim verisini taklit etmek için
            # her tick'i değil, sadece N saniyede 1 fiyatı al.
            # Bu sayede 100ms noise yerine anlamlı fiyat hareketleri işlenir.
            now = time.time()
            if now - self.last_sample_time[symbol] < self.sample_interval:
                return None  # Henüz örnekleme zamanı gelmedi
            self.last_sample_time[symbol] = now

            self.price_buffers[symbol].append(price)

            # Buffer boyutunu sınırla (bellek koruması)
            max_buf = self.warmup_size + self.window_size + 200
            if len(self.price_buffers[symbol]) > max_buf:
                self.price_buffers[symbol] = self.price_buffers[symbol][-max_buf:]

            # Yeterli fiyat geçmişi yoksa feature hesaplanamaz
            if len(self.price_buffers[symbol]) < self.warmup_size:
                return None

            # Bu timestep için 15 gösterge hesapla
            prices_arr = np.array(self.price_buffers[symbol], dtype=np.float64)
            features = self.extract_features(prices_arr)
            self.feature_buffers[symbol].append(features)

            # Feature buffer boyutunu sınırla
            if len(self.feature_buffers[symbol]) > self.window_size + 50:
                self.feature_buffers[symbol] = self.feature_buffers[symbol][-(self.window_size + 50):]

            # Yeterli feature vektörü yoksa tensor oluşturulamaz
            if len(self.feature_buffers[symbol]) < self.window_size:
                return None

            # Son window_size kadar feature vektörünü al -> (1, 60, 15)
            matrix = np.array(self.feature_buffers[symbol][-self.window_size:], dtype=np.float32)
            tensor = torch.FloatTensor(matrix).unsqueeze(0)
            return tensor

        except Exception as e:
            logger.error(f"Feature çıkarma hatası ({raw_data.get('s', '?')}): {e}")
            return None

    def warmup_history(self, symbol, prices):
        """
        Başlangıçta geçmiş verileri tamponlara yükler.
        symbol: 'BTCUSDT' gibi sembol
        prices: list of floats (en az 110 tane olması önerilir)
        """
        if not prices:
            return

        # Buffers sıfırla
        self.price_buffers[symbol] = []
        self.feature_buffers[symbol] = []
        self.last_sample_time[symbol] = time.time() # Örnekleme periyodunu şimdi başlat

        for i, price in enumerate(prices):
            self.price_buffers[symbol].append(float(price))
            
            # Yeterli fiyat geçmişi oluşunca feature'ları hesaplamaya başla
            # (extract_features için en az warmup_size kadar veri lazım)
            if len(self.price_buffers[symbol]) >= self.warmup_size:
                prices_arr = np.array(self.price_buffers[symbol], dtype=np.float64)
                features = self.extract_features(prices_arr)
                self.feature_buffers[symbol].append(features)

        logger.info(f"[{symbol}] Isınma tamamlandı: {len(self.feature_buffers[symbol])} özellik vektörü hazır.")

    # ======================== BATCH EĞİTİM ========================

    @staticmethod
    def compute_training_features(close_prices, window_size=60, warmup=50):
        """
        Eğitim verisi için toplu feature hesaplama.
        close_prices: numpy array (tüm kapanış fiyatları)
        Returns: (X_list, valid_indices) — X_list: list of (window_size, 15) arrays
        """
        fe = FeatureEngineer(window_size=window_size)
        all_features = []

        # Her timestep için feature hesapla (warmup sonrasından itibaren)
        for i in range(warmup, len(close_prices)):
            price_slice = close_prices[max(0, i - warmup - window_size):i + 1]
            feat = fe.extract_features(price_slice)
            all_features.append(feat)

        # Feature dizisinden window_size'lık pencereler oluştur
        X_list = []
        for i in range(window_size, len(all_features)):
            window = np.array(all_features[i - window_size:i], dtype=np.float32)
            X_list.append(window)

        # Hedef değerler için geçerli indeksler: warmup + window_size'dan itibaren
        start_idx = warmup + window_size
        return X_list, start_idx
