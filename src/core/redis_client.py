import redis.asyncio as redis
import json
import logging
from src.config import CREDENTIALS

logger = logging.getLogger(__name__)

class RedisManager:
    def __init__(self):
        self.redis = None
        self.config = CREDENTIALS['redis']
        self.pubsub = None

    async def connect(self):
        try:
            self.redis = redis.Redis(
                host=self.config['host'],
                port=self.config['port'],
                password=self.config['password'],
                decode_responses=True # String olarak dönmesi için
            )
            # Bağlantı testi
            await self.redis.ping()
            logger.info(f"Redis bağlantısı başarılı: {self.config['host']}:{self.config['port']}")
        except Exception as e:
            logger.error(f"Redis bağlantı hatası: {e}")
            raise

    async def publish(self, channel, data):
        """Veriyi JSON string'e çevirip Redis Pub/Sub'a yollar"""
        if self.redis:
            message = json.dumps(data)
            await self.redis.publish(channel, message)

    async def subscribe(self, channel):
        """Kanalı dinlemek için pubsub objesini döndürür"""
        if self.redis:
            if not self.pubsub:
                self.pubsub = self.redis.pubsub()
            await self.pubsub.subscribe(channel)
            return self.pubsub
        raise Exception("Redis bağlantısı yok!")

    async def close(self):
        if self.pubsub:
            await self.pubsub.close()
        if self.redis:
            await self.redis.close()
            logger.info("Redis bağlantısı kapatıldı.")

# Singleton instance
redis_manager = RedisManager()
