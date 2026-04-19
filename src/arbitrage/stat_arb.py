import multiprocessing
import asyncio
import json
import logging
import random
from src.core.redis_client import RedisManager
from src.config import SETTINGS

def setup_logger():
    logger = logging.getLogger("StatArb")
    logger.setLevel(logging.INFO)
    ch = logging.StreamHandler()
    formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    ch.setFormatter(formatter)
    logger.addHandler(ch)
    return logger

class ArbitrageEngine:
    def __init__(self, logger):
        self.logger = logger
        self.running = False
        self.redis_mgr = RedisManager()
        self.min_spread_bps = SETTINGS['arbitrage']['min_spread_bps']
        
    async def process_market_data(self, data):
        # Yapay Zeka (LSTM) tam kapasite çalıştığı için, bu dosyadaki eski rastgele "Dummy" sinyalleri
        # ve sisteme sahte %85'lik (17x) kaldıraçlı emir gönderen mantığı tamamen sildik.
        # Arbitraj analizleri ilerleyen aşamalarda buraya eklenecektir.
        pass
            
    async def listen_redis(self):
        await self.redis_mgr.connect()
        pubsub = await self.redis_mgr.subscribe('market_data')
        self.logger.info("StatArb motoru Redis 'market_data' kanalını dinlemeye başladı.")
        
        while self.running:
            try:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.1)
                if message and message['type'] == 'message':
                    data = json.loads(message['data'])
                    await self.process_market_data(data)
                
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(f"Redis dinleme hatası: {e}")
                await asyncio.sleep(1)

    async def start(self):
        self.running = True
        try:
            await self.listen_redis()
        finally:
            await self.redis_mgr.close()

def run_arbitrage_engine():
    """Multiprocessing ile çağrılacak asıl metot"""
    logger = setup_logger()
    logger.info("İstatistiksel Arbitraj süreci (Process) başlatılıyor...")
    
    engine = ArbitrageEngine(logger)
    
    # Yeni process için yeni bir asyncio event loop oluştur
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    try:
        loop.run_until_complete(engine.start())
    except KeyboardInterrupt:
        logger.info("StatArb manuel kapatıldı.")
    finally:
        engine.running = False
        loop.close()
