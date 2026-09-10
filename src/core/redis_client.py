"""
Redis İstemci Yöneticisi — v2
================================
Asenkron Redis bağlantı yönetimi, Pub/Sub, health check ve reconnect.
"""
import asyncio
import redis.asyncio as redis
import json
import logging
import socket
import subprocess
import shutil
import os
from typing import Optional, Any, Dict
from src.config import CREDENTIALS

logger = logging.getLogger(__name__)

# Reconnect sabitleri
MAX_RECONNECT_ATTEMPTS = 10
RECONNECT_BASE_DELAY = 1.0
RECONNECT_MAX_DELAY = 30.0


class RedisManager:
    """Asenkron Redis Pub/Sub ve cache yöneticisi."""
    
    def __init__(self) -> None:
        self.redis: Optional[redis.Redis] = None
        self.config = CREDENTIALS['redis']
        self.pubsub: Optional[redis.client.PubSub] = None
        self._connected = False
        self._reconnect_count = 0

    def _is_port_open(self, host: str, port: int) -> bool:
        """Portun açık olup olmadığını hızlıca kontrol eder (0.3s timeout)."""
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except (socket.timeout, ConnectionRefusedError, OSError):
            return False

    def _ensure_redis_server_running(self) -> None:
        """Yerel makinede Redis sunucusu kapalıysa otomatik olarak başlatmayı dener."""
        redis_path = shutil.which("redis-server")
        if not redis_path:
            local_app = os.getenv('LOCALAPPDATA', '')
            direct_candidates = [
                os.path.join(local_app, r'Microsoft\WinGet\Packages\taizod1024.redis-windows-fork_Microsoft.Winget.Source_8wekyb3d8bbwe\Redis-8.10.1-Windows-x64-msys2\redis-server.exe'),
                r'C:\Program Files\Redis\redis-server.exe',
                r'C:\Redis\redis-server.exe'
            ]
            for p in direct_candidates:
                if os.path.exists(p):
                    redis_path = p
                    break
        if redis_path and os.path.exists(redis_path):
            try:
                flags = 0
                if os.name == 'nt':
                    flags = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0) | getattr(subprocess, 'DETACHED_PROCESS', 0)
                subprocess.Popen(
                    [redis_path, '--save', '', '--appendonly', 'no'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags
                )
                logger.info(f"Yerel Redis sunucusu otomatik başlatıldı: {redis_path}")
            except Exception as ex:
                logger.warning(f"Redis sunucusu otomatik başlatılamadı: {ex}")

    async def connect(self) -> None:
        """Redis'e bağlanır, gerekirse yerel sunucuyu başlatır."""
        # Port kapalıysa ve localhost ise hemen başlatmayı dene
        if not self._is_port_open(self.config['host'], self.config['port']):
            if self.config['host'] in ('127.0.0.1', 'localhost'):
                logger.info("Redis sunucusu kapalı görünüyor, yerel servis başlatılıyor...")
                self._ensure_redis_server_running()
                for _ in range(15):
                    await asyncio.sleep(0.3)
                    if self._is_port_open(self.config['host'], self.config['port']):
                        break

        await self._create_connection()

    async def _create_connection(self) -> None:
        """Redis bağlantısı oluşturur."""
        try:
            self.redis = redis.Redis(
                host=self.config['host'],
                port=self.config['port'],
                password=self.config['password'],
                decode_responses=True,
                socket_timeout=5,
                socket_connect_timeout=5,
                retry_on_timeout=True,
                health_check_interval=30,
            )
            # Bağlantı testi
            await self.redis.ping()
            self._connected = True
            self._reconnect_count = 0
            logger.info(f"Redis bağlantısı başarılı: {self.config['host']}:{self.config['port']}")
        except Exception as e:
            self._connected = False
            logger.error(f"Redis bağlantı hatası: {e}")
            raise

    async def reconnect(self) -> bool:
        """Exponential backoff ile yeniden bağlanma."""
        self._reconnect_count += 1
        if self._reconnect_count > MAX_RECONNECT_ATTEMPTS:
            logger.error(f"Redis yeniden bağlanma limiti aşıldı ({MAX_RECONNECT_ATTEMPTS} deneme)")
            return False
        
        delay = min(
            RECONNECT_BASE_DELAY * (2 ** (self._reconnect_count - 1)),
            RECONNECT_MAX_DELAY
        )
        logger.warning(f"Redis yeniden bağlanılıyor (Deneme {self._reconnect_count}, {delay:.1f}s bekleniyor)...")
        await asyncio.sleep(delay)
        
        try:
            await self.close()
            await self._create_connection()
            return True
        except Exception as e:
            logger.error(f"Redis reconnect hatası: {e}")
            return False

    async def publish(self, channel: str, data: Any) -> None:
        """Veriyi JSON string'e çevirip Redis Pub/Sub'a yollar."""
        if not self.redis:
            return
        try:
            message = json.dumps(data)
            await self.redis.publish(channel, message)
        except redis.ConnectionError:
            logger.warning("Redis publish hatası, yeniden bağlanılıyor...")
            if await self.reconnect():
                message = json.dumps(data)
                await self.redis.publish(channel, message)

    async def subscribe(self, channel: str) -> redis.client.PubSub:
        """Kanalı dinlemek için bağımsız pubsub objesi oluşturup döndürür."""
        if not self.redis:
            await self.connect()
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(channel)
        return pubsub

    async def hset(self, name: str, key: str, value: str) -> None:
        """Hash set operasyonu (retry ile)."""
        if not self.redis:
            return
        try:
            await self.redis.hset(name, key, value)
        except (redis.ConnectionError, redis.TimeoutError):
            if await self.reconnect():
                try:
                    await self.redis.hset(name, key, value)
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"Redis hset uyarısı: {e}")

    async def hgetall(self, name: str) -> Dict[str, str]:
        """Hash get all operasyonu."""
        if not self.redis:
            return {}
        try:
            return await self.redis.hgetall(name)
        except (redis.ConnectionError, redis.TimeoutError):
            if await self.reconnect():
                try:
                    return await self.redis.hgetall(name)
                except Exception:
                    return {}
        except Exception:
            return {}
        return {}

    @property
    def is_connected(self) -> bool:
        """Bağlantı durumunu döndürür."""
        return self._connected

    async def health_check(self) -> bool:
        """Redis sağlık kontrolü."""
        if not self.redis:
            return False
        try:
            await self.redis.ping()
            return True
        except Exception:
            self._connected = False
            return False

    async def close(self) -> None:
        """Bağlantıları güvenli şekilde kapatır."""
        if self.pubsub:
            try:
                await self.pubsub.aclose()
            except Exception:
                pass
            self.pubsub = None
        if self.redis:
            try:
                await self.redis.aclose()
            except Exception:
                pass
            self._connected = False
            self.redis = None


# Singleton instance
redis_manager = RedisManager()
