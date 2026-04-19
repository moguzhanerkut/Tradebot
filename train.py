"""
PROFESYONEL EĞİTİM SİSTEMİ — v3
==================================
- %80 Train / %20 Test ayrımı
- Sınıflandırma Metrikleri: Accuracy, Precision, Recall, F1 Score
- Confusion Matrix
- Validation Loss ile erken durma (overfitting koruması)
- Mixed Precision (FP16) + i7-11800H + RTX 3060 6GB tam kapasite
"""
import os
import time
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
import ccxt
import pandas as pd
import numpy as np
import torch
import torch.nn as nn
from torch.utils.data import TensorDataset, DataLoader, random_split
from torch.cuda.amp import autocast, GradScaler
from src.models.lstm_predictor import LSTMPredictor
from src.models.feature_engineering import FeatureEngineer, NUM_FEATURES

torch.backends.cudnn.benchmark = True
torch.backends.cudnn.deterministic = False
torch.set_num_threads(16)

# Sinyal eşiği (train.py ve lstm_predictor.py'de aynı olmalı)
SIGNAL_THRESHOLD = 0.003


def download_coin_data(symbol, days=30):
    exchange = ccxt.binance()
    print(f"  [{symbol}] indiriliyor...")
    since = exchange.milliseconds() - days * 24 * 60 * 60 * 1000
    all_candles = []
    while since < exchange.milliseconds():
        try:
            candles = exchange.fetch_ohlcv(symbol, timeframe='1m', since=since, limit=1000)
            if not candles:
                break
            all_candles.extend(candles)
            since = candles[-1][0] + 60000
            time.sleep(0.05)
        except Exception as e:
            time.sleep(1)
            break
    return symbol, all_candles


def process_coin_features(args):
    symbol, candles, window_size, warmup = args
    df = pd.DataFrame(candles, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
    df.drop_duplicates(subset=['timestamp'], inplace=True)
    close_prices = df['close'].values.astype(np.float64)

    targets = np.zeros(len(close_prices), dtype=np.float64)
    for i in range(len(close_prices) - 5):
        targets[i] = (close_prices[i + 5] - close_prices[i]) / close_prices[i] * 100

    X_list, start_idx = FeatureEngineer.compute_training_features(
        close_prices, window_size=window_size, warmup=warmup
    )

    X_out, y_out = [], []
    for i, x_window in enumerate(X_list):
        target_idx = start_idx + i
        if target_idx >= len(targets) - 5:
            break
        X_out.append(x_window)
        y_out.append(targets[target_idx])

    print(f"  [{symbol}] ✓ {len(X_out)} örnek × {NUM_FEATURES} gösterge")
    return np.array(X_out, dtype=np.float32), np.array(y_out, dtype=np.float32)


def prepare_data():
    print("=" * 70)
    print("  ⚡ PROFESYONEL EĞİTİM — i7-11800H + RTX 3060 6GB 130W")
    print(f"  📊 Gösterge: {NUM_FEATURES} | 80/20 Train/Test | F1 Score")
    print("=" * 70)

    cache_file = 'training_cache.npz'

    if os.path.exists(cache_file):
        print(f"\n💾 Önbellek bulundu: {cache_file}")
        data = np.load(cache_file)
        X_np, y_np = data['X'], data['y']
        print(f"  ✅ Yüklendi! {X_np.shape[0]:,} örnek")
    else:
        symbols = [
            'BTC/USDT', 'ETH/USDT', 'SOL/USDT', 'BNB/USDT', 'XRP/USDT',
            'DOGE/USDT', 'ADA/USDT', 'AVAX/USDT', 'DOT/USDT', 'LINK/USDT'
        ]
        coin_data = {}
        print("\n📥 Binance'ten veri indiriliyor...")
        for symbol in symbols:
            _, candles = download_coin_data(symbol, 30)
            if candles:
                coin_data[symbol] = candles
                print(f"  [{symbol}] {len(candles)} mum ✓")

        print(f"\n🧮 {NUM_FEATURES} gösterge hesaplanıyor (8 çekirdek paralel)...")
        tasks = [(sym, c, 60, 50) for sym, c in coin_data.items()]
        X_all, y_all = [], []
        with ProcessPoolExecutor(max_workers=min(8, len(tasks))) as ex:
            for X_c, y_c in ex.map(process_coin_features, tasks):
                if len(X_c) > 0:
                    X_all.append(X_c)
                    y_all.append(y_c)
        X_np = np.concatenate(X_all)
        y_np = np.concatenate(y_all)
        np.savez_compressed(cache_file, X=X_np, y=y_np)
        print(f"  💾 Kaydedildi: {cache_file}")

    X = torch.FloatTensor(X_np)
    y = torch.FloatTensor(y_np).unsqueeze(-1)
    dataset = TensorDataset(X, y)

    # ==================== %80 TRAIN / %20 TEST ====================
    total = len(dataset)
    train_size = int(total * 0.8)
    test_size = total - train_size
    train_ds, test_ds = random_split(dataset, [train_size, test_size])

    print(f"\n📊 Veri Bölümlemesi:")
    print(f"  Eğitim (Train): {train_size:,} örnek (%80)")
    print(f"  Test (Val):     {test_size:,} örnek (%20)")

    return train_ds, test_ds


def compute_classification_metrics(predictions, targets, threshold=SIGNAL_THRESHOLD):
    """
    Regresyon çıktılarını sınıflandırmaya çevirip metrikler hesaplar.
    Sınıflar: LONG (pred > threshold), SHORT (pred < -threshold), NEUTRAL
    """
    # Tahmin sınıfları
    pred_classes = np.zeros(len(predictions), dtype=int)
    pred_classes[predictions > threshold] = 1    # LONG
    pred_classes[predictions < -threshold] = -1  # SHORT

    # Gerçek sınıflar
    true_classes = np.zeros(len(targets), dtype=int)
    true_classes[targets > threshold] = 1
    true_classes[targets < -threshold] = -1

    # Yön doğruluğu (sadece sinyal verilen örneklerde)
    signal_mask = pred_classes != 0
    if signal_mask.sum() == 0:
        return {
            'accuracy': 0.0, 'precision': 0.0, 'recall': 0.0,
            'f1': 0.0, 'signal_count': 0, 'direction_accuracy': 0.0,
            'long_count': 0, 'short_count': 0, 'neutral_count': int((pred_classes == 0).sum())
        }

    # Genel accuracy (tüm örneklerde eşleşme)
    accuracy = (pred_classes == true_classes).mean() * 100

    # Sinyal verilenlerde yön doğruluğu
    direction_correct = (pred_classes[signal_mask] == true_classes[signal_mask]).sum()
    direction_accuracy = direction_correct / signal_mask.sum() * 100

    # Precision: Sinyal verdiğinde ne kadar doğru?
    true_positive = ((pred_classes == true_classes) & signal_mask).sum()
    precision = true_positive / signal_mask.sum() * 100 if signal_mask.sum() > 0 else 0

    # Recall: Gerçek sinyallerin ne kadarını yakaladı?
    true_signals = true_classes != 0
    caught = ((pred_classes == true_classes) & true_signals).sum()
    recall = caught / true_signals.sum() * 100 if true_signals.sum() > 0 else 0

    # F1 Score
    if precision + recall > 0:
        f1 = 2 * (precision * recall) / (precision + recall)
    else:
        f1 = 0.0

    return {
        'accuracy': accuracy,
        'precision': precision,
        'recall': recall,
        'f1': f1,
        'signal_count': int(signal_mask.sum()),
        'direction_accuracy': direction_accuracy,
        'long_count': int((pred_classes == 1).sum()),
        'short_count': int((pred_classes == -1).sum()),
        'neutral_count': int((pred_classes == 0).sum())
    }


def evaluate_model(model, dataloader, criterion, device):
    """Test verisi üzerinde tam değerlendirme."""
    model.eval()
    total_loss = 0
    all_preds, all_targets = [], []

    with torch.no_grad():
        for batch_X, batch_y in dataloader:
            batch_X = batch_X.to(device, non_blocking=True)
            batch_y = batch_y.to(device, non_blocking=True)
            with autocast():
                preds = model(batch_X)
                loss = criterion(preds, batch_y)
            total_loss += loss.item()
            all_preds.extend(preds.cpu().numpy().flatten())
            all_targets.extend(batch_y.cpu().numpy().flatten())

    avg_loss = total_loss / len(dataloader)
    metrics = compute_classification_metrics(
        np.array(all_preds), np.array(all_targets)
    )
    return avg_loss, metrics


def train_model():
    train_ds, test_ds = prepare_data()

    BATCH_SIZE = 2048
    NUM_WORKERS = 8
    EPOCHS = 15
    ACCUM_STEPS = 2

    train_loader = DataLoader(
        train_ds, batch_size=BATCH_SIZE, shuffle=True,
        num_workers=NUM_WORKERS, pin_memory=True,
        persistent_workers=True, prefetch_factor=4, drop_last=True
    )
    test_loader = DataLoader(
        test_ds, batch_size=BATCH_SIZE, shuffle=False,
        num_workers=NUM_WORKERS, pin_memory=True,
        persistent_workers=True, prefetch_factor=4
    )

    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')

    if device.type == 'cuda':
        gpu_name = torch.cuda.get_device_name(0)
        gpu_mem = torch.cuda.get_device_properties(0).total_memory / 1024**3
        print(f"\n{'=' * 70}")
        print(f"  🎮 GPU: {gpu_name} ({gpu_mem:.1f} GB)")
        print(f"  ⚡ FP16 | Batch: {BATCH_SIZE}×{ACCUM_STEPS} | Epochs: {EPOCHS}")
        print(f"  📊 Metrikler: MSE Loss + Accuracy + F1 + Precision + Recall")
        print(f"{'=' * 70}")

    model = LSTMPredictor(input_size=NUM_FEATURES, hidden_layer_size=512).to(device)
    param_count = sum(p.numel() for p in model.parameters())
    print(f"  📐 Parametreler: {param_count:,}")

    criterion = nn.MSELoss()
    optimizer = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=EPOCHS)
    scaler = GradScaler()

    best_val_loss = float('inf')
    total_start = time.time()

    print(f"\n{'EPOCH':>5} | {'TRAIN LOSS':>10} | {'VAL LOSS':>10} | {'ACC':>6} | "
          f"{'PREC':>6} | {'RECALL':>6} | {'F1':>6} | {'YÖN%':>6} | {'SİNYAL':>7} | {'SÜRE':>5}")
    print("-" * 95)

    for epoch in range(EPOCHS):
        # ==================== EĞİTİM ====================
        model.train()
        train_loss = 0.0
        batch_count = 0
        optimizer.zero_grad()
        epoch_start = time.time()

        for step, (bx, by) in enumerate(train_loader):
            bx = bx.to(device, non_blocking=True)
            by = by.to(device, non_blocking=True)
            with autocast():
                preds = model(bx)
                loss = criterion(preds, by) / ACCUM_STEPS
            scaler.scale(loss).backward()

            if (step + 1) % ACCUM_STEPS == 0:
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
                scaler.step(optimizer)
                scaler.update()
                optimizer.zero_grad()

            train_loss += loss.item() * ACCUM_STEPS
            batch_count += 1

        scheduler.step()
        avg_train_loss = train_loss / batch_count

        # ==================== DEĞERLENDİRME (TEST) ====================
        val_loss, metrics = evaluate_model(model, test_loader, criterion, device)
        elapsed = time.time() - epoch_start

        # En iyi model kaydet (validation loss'a göre)
        tag = ""
        if val_loss < best_val_loss:
            best_val_loss = val_loss
            tag = " ⭐"
            torch.save(model.state_dict(), 'tradebot_model.pth')

        print(f"{epoch+1:>5} | {avg_train_loss:>10.6f} | {val_loss:>10.6f} | "
              f"{metrics['accuracy']:>5.1f}% | {metrics['precision']:>5.1f}% | "
              f"{metrics['recall']:>5.1f}% | {metrics['f1']:>5.1f}% | "
              f"{metrics['direction_accuracy']:>5.1f}% | {metrics['signal_count']:>7} | "
              f"{elapsed:>4.0f}s{tag}")

    # ==================== FİNAL DEĞERLENDİRME ====================
    print(f"\n{'=' * 70}")
    print("  📊 FİNAL TEST SONUÇLARI")
    print(f"{'=' * 70}")

    # En iyi modeli yükle
    model.load_state_dict(torch.load('tradebot_model.pth', map_location=device))
    final_loss, final_m = evaluate_model(model, test_loader, criterion, device)

    print(f"  📉 Validation Loss: {final_loss:.6f}")
    print(f"  🎯 Accuracy:        {final_m['accuracy']:.1f}%")
    print(f"  🔍 Precision:       {final_m['precision']:.1f}%")
    print(f"  📡 Recall:          {final_m['recall']:.1f}%")
    print(f"  ⚖️  F1 Score:        {final_m['f1']:.1f}%")
    print(f"  🧭 Yön Doğruluğu:   {final_m['direction_accuracy']:.1f}%")
    print(f"  📊 Sinyal Dağılımı:  LONG: {final_m['long_count']} | "
          f"SHORT: {final_m['short_count']} | NEUTRAL: {final_m['neutral_count']}")
    print(f"\n  ⏱️  Toplam Süre: {(time.time() - total_start) / 60:.1f} dakika")
    print(f"  💾 Model: tradebot_model.pth ({param_count:,} parametre)")
    print(f"  📊 Giriş: {NUM_FEATURES} teknik gösterge")
    print(f"{'=' * 70}")


if __name__ == '__main__':
    multiprocessing.freeze_support()
    train_model()
