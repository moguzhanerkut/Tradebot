import asyncio
import websockets
import json
import logging
from src.core.redis_client import redis_manager
from src.config import SETTINGS

logger = logging.getLogger(__name__)

class BinanceStreamClient:
    def __init__(self):
        self.symbols = [s.replace('/', '').lower() for s in SETTINGS['exchange']['symbols']]
        # Binance testnet veya mainnet ws endpointi
        base_url = "wss://stream.binance.com:9443" if not SETTINGS['exchange'].get('testnet', True) else "wss://stream.testnet.binance.vision"
        # Combined Streams format: stream?streams=btcusdt@depth5@100ms/ethusdt@depth5@100ms
        streams = '/'.join([f"{sym}@depth5@100ms" for sym in self.symbols])
        self.ws_url = f"{base_url}/stream?streams={streams}"
        self.running = False

    async def _process_message(self, message):
        try:
            raw_data = json.loads(message)
            # Combined stream kullanıldığında asıl veri 'data' içerisinde gelir
            data = raw_data.get('data', raw_data)
            
            if 'lastUpdateId' in data: # Depth veri formatı kontrolü
                stream_name = raw_data.get('stream', '')
                if stream_name:
                    data['s'] = stream_name.split('@')[0].upper()
                # Veriyi Redis'e yönlendir
                await redis_manager.publish('market_data', data)
                # logger.info(f"Binance -> Redis Aktarıldı [Symbol: {data.get('s')} | UpdateID: {data['lastUpdateId']}]")
        except Exception as e:
            logger.error(f"Mesaj işleme hatası: {e}")

    async def start(self):
        self.running = True
        logger.info(f"Binance WS'ye bağlanılıyor: {self.ws_url}")
        
        while self.running:
            try:
                async with websockets.connect(self.ws_url) as ws:
                    logger.info("Binance WS bağlantısı kuruldu.")
                    while self.running:
                        message = await ws.recv()
                        await self._process_message(message)
            except websockets.exceptions.ConnectionClosed as e:
                logger.warning(f"Binance WS kapandı, tekrar bağlanılıyor... Hata: {e}")
                await asyncio.sleep(2)
            except Exception as e:
                logger.error(f"Beklenmeyen WS hatası: {e}")
                await asyncio.sleep(5)

    def stop(self):
        self.running = False
        logger.info("Binance WS Client durduruldu.")

async def run_feed_handler():
    # Redis başlat
    await redis_manager.connect()
    
    client = BinanceStreamClient()
    try:
        await client.start()
    except asyncio.CancelledError:
        client.stop()
    finally:
        await redis_manager.close()
