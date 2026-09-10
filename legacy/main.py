import asyncio
import multiprocessing
import logging
from src.feed.binance_ws import run_feed_handler
from src.arbitrage.stat_arb import run_arbitrage_engine
from src.models.lstm_predictor import run_ml_engine
from src.execution.oems import run_oems

def setup_logger():
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    return logging.getLogger("MAIN")

async def run_async_tasks(logger):
    """
    I/O tabanlı olan Feed Handler ve OEMS aynı CPU üzerinde asenkron
    coroutine (asyncio.gather) olarak çalışır.
    """
    logger.info("Ana Async Loop: Feed Handler ve OEMS başlatılıyor...")
    
    feed_task = asyncio.create_task(run_feed_handler())
    oems_task = asyncio.create_task(run_oems())
    
    try:
        await asyncio.gather(feed_task, oems_task)
    except asyncio.CancelledError:
        logger.info("Ana async döngü kapatılıyor...")
        feed_task.cancel()
        oems_task.cancel()

def start_system():
    logger = setup_logger()
    logger.info("===== TRADEBOT SİSTEMİ BAŞLATILIYOR =====")
    
    processes = []
    
    # 1. Arbitraj Motoru (Ayrı CPU)
    arb_process = multiprocessing.Process(target=run_arbitrage_engine, name="StatArb_Process")
    processes.append(arb_process)
    
    # 2. Makine Öğrenimi Motoru (Ayrı CPU)
    ml_process = multiprocessing.Process(target=run_ml_engine, name="MLEngine_Process")
    processes.append(ml_process)

    # Ayrılmış prosesleri başlat
    for p in processes:
        p.start()
        logger.info(f"Process Başlatıldı: {p.name} (PID: {p.pid})")

    try:
        # Ana thread içinde asenkron I/O görevlerini çalıştır (Feed ve OEMS)
        asyncio.run(run_async_tasks(logger))
    except KeyboardInterrupt:
        logger.info("Kullanıcı müdahalesi (Ctrl+C). Sistem kapatılıyor...")
    finally:
        # Tüm prosesleri kapat
        for p in processes:
            p.terminate()
            p.join()
        logger.info("Sistem güvenli şekilde kapatıldı.")

if __name__ == "__main__":
    start_system()
