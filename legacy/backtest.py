"""
Tradebot Event-Driven Backtest & Monte Carlo CLI
===================================================
Geçmiş verileri Binance üzerinden indirir, Event-Driven motoru ve
Ensemble AI / Risk Engine mimarisiyle test edip kantitatif rapor sunar.
"""
import argparse
import asyncio
import ccxt.async_support as ccxt
import pandas as pd
import numpy as np
from src.backtest.backtest_engine import BacktestEngine
from src.backtest.monte_carlo import MonteCarloSimulator
from src.backtest.performance_analyzer import PerformanceAnalyzer
from src.models.feature_engineering import FeatureEngineer, NUM_FEATURES
from src.models.regime_detector import RegimeDetector
from src.models.ensemble_predictor import EnsemblePredictor


async def download_history(symbol: str, days: int = 15) -> pd.DataFrame:
    """Binance Futures üzerinden geçmiş 1m OHLCV verisi indirir."""
    exchange = ccxt.binance({'options': {'defaultType': 'future'}})
    print(f"📥 [{symbol}] için son {days} günlük 1m verisi çekiliyor...")
    
    since = exchange.milliseconds() - days * 24 * 60 * 60 * 1000
    all_candles = []
    
    try:
        while since < exchange.milliseconds():
            candles = await exchange.fetch_ohlcv(symbol, timeframe='1m', since=since, limit=1000)
            if not candles:
                break
            all_candles.extend(candles)
            since = candles[-1][0] + 60000
            await asyncio.sleep(0.05)
    except Exception as e:
        print(f"Veri çekme sırasında uyarı: {e}")
    finally:
        await exchange.close()

    df = pd.DataFrame(all_candles, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
    df.drop_duplicates(subset=['timestamp'], inplace=True)
    df.sort_values('timestamp', inplace=True)
    print(f"✅ Toplam {len(df):,} mum verisi başarıyla yüklendi.")
    return df


def run_cli():
    parser = argparse.ArgumentParser(description="Tradebot Kantitatif Backtest & Doğrulama")
    parser.add_argument("--symbol", type=str, default="BTC/USDT", help="İşlem sembolü")
    parser.add_argument("--days", type=int, default=15, help="Test edilecek geçmiş gün sayısı")
    parser.add_argument("--balance", type=float, default=1000.0, help="Başlangıç bakiyesi (USDT)")
    parser.add_argument("--monte-carlo", action="store_true", default=True, help="Monte Carlo simülasyonunu çalıştır")
    args = parser.parse_args()

    # 1. Veri İndirme
    df = asyncio.run(download_history(args.symbol, args.days))
    if df.empty or len(df) < 200:
        print("❌ Yetersiz veri. Backtest iptal edildi.")
        return

    # 2. Backtest Motorunu Başlat
    engine = BacktestEngine(initial_balance=args.balance, fee_pct=0.001, max_margin=10.0)
    regime_det = RegimeDetector()
    ensemble_pred = EnsemblePredictor()

    def ensemble_signal_fn(prices_so_far, features_slice):
        current_price = prices_so_far[-1]
        regime = regime_det.detect_regime(args.symbol, current_price)
        weights = regime_det.get_strategy_weights(regime)
        
        # Basit momentum / reversion skoru simülasyonu
        raw_score = (features_slice[1] * 0.5 + features_slice[2] * 0.3) / 100.0
        final_score, signal, _ = ensemble_pred.predict(args.symbol, raw_score, None, weights)
        return signal, abs(final_score)

    print("\n⚙️ Event-Driven Backtest yürütülüyor...")
    result = engine.run_backtest(df, ensemble_signal_fn, symbol=args.symbol.replace('/', ''))
    engine.print_report(result)

    # 3. Performans Analizi
    pnls = [t.pnl for t in result.trades]
    metrics = PerformanceAnalyzer.calculate_metrics(pnls, result.equity_curve, initial_balance=args.balance)
    print("\n📈 DETAYLI KANTİTATİF PERFORMANS METRİKLERİ:")
    for k, v in metrics.items():
        print(f"   • {k:<20}: {v}")

    # 4. Monte Carlo Doğrulaması
    if args.monte_carlo and len(pnls) >= 5:
        mc = MonteCarloSimulator(initial_balance=args.balance)
        mc_res = mc.run(pnls, num_simulations=5000)
        mc.print_report(mc_res)


if __name__ == "__main__":
    run_cli()
