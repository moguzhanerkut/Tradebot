"""
Binance WebSocket Feed Handler — v2
=====================================
Sağlamlaştırılmış WebSocket bağlantısı:
- Exponential backoff reconnect
- Ping/Pong heartbeat (20s aralıklarla)
- Veri tazeliği kontrolü (stale data detection)
- Çoklu bağlantı (50 stream/bağlantı limiti)
- Sequence ID takibi (veri kaybı tespiti)
"""
import asyncio
import websockets
import json
import logging
import time
from typing import Dict, List, Optional, Set
from src.core.redis_client import redis_manager
from src.config import SETTINGS, get_ws_config

logger = logging.getLogger(__name__)


class WebSocketHealthManager:
    """WebSocket bağlantılarının sağlık durumunu izler."""
    
    def __init__(self) -> None:
        self.last_message_time: Dict[str, float] = {}  # symbol -> timestamp
        self.message_counts: Dict[str, int] = {}       # symbol -> count
        self.sequence_ids: Dict[str, int] = {}          # symbol -> lastUpdateId
        self.stale_symbols: Set[str] = set()
        self.ws_config = get_ws_config()
    
    def record_message(self, symbol: str, update_id: Optional[int] = None) -> None:
        """Mesaj alındığını kaydeder."""
        now = time.time()
        self.last_message_time[symbol] = now
        self.message_counts[symbol] = self.message_counts.get(symbol, 0) + 1
        
        # Sequence kontrolü
        if update_id is not None:
            prev_id = self.sequence_ids.get(symbol)
            if prev_id is not None and update_id <= prev_id:
                logger.warning(f"[{symbol}] Sıra dışı updateId: prev={prev_id}, curr={update_id}")
            self.sequence_ids[symbol] = update_id
        
        # Bayat sembol listesinden çıkar
        self.stale_symbols.discard(symbol)
    
    def check_staleness(self) -> List[str]:
        """Bayat veri gönderen sembolleri tespit eder."""
        now = time.time()
        timeout = self.ws_config['stale_data_timeout']
        stale = []
        
        for symbol, last_time in self.last_message_time.items():
            if now - last_time > timeout:
                stale.append(symbol)
                self.stale_symbols.add(symbol)
        
        return stale
    
    def get_stats(self) -> dict:
        """İstatistikleri döndürür."""
        return {
            'active_symbols': len(self.last_message_time),
            'total_messages': sum(self.message_counts.values()),
            'stale_symbols': len(self.stale_symbols),
        }


class BinanceStreamClient:
    """
    Binance Futures WebSocket istemcisi.
    Birden fazla bağlantıyı yönetir, her bağlantı max 50 stream taşır.
    """
    
    def __init__(self) -> None:
        self.symbols = [s.replace('/', '').lower() for s in SETTINGS['exchange']['symbols']]
        self.ws_config = get_ws_config()
        self.health = WebSocketHealthManager()
        self.running = False
        
        # Testnet/Mainnet URL
        self.base_url = (
            "wss://stream.testnet.binance.vision"
            if SETTINGS['exchange'].get('testnet', True)
            else "wss://stream.binance.com:9443"
        )
        
        # Sembolleri bağlantı gruplarına böl
        max_per = self.ws_config['max_streams_per_connection']
        self.symbol_groups = [
            self.symbols[i:i + max_per]
            for i in range(0, len(self.symbols), max_per)
        ]
        logger.info(
            f"WebSocket: {len(self.symbols)} sembol, "
            f"{len(self.symbol_groups)} bağlantı grubuna bölündü"
        )

    def _build_url(self, symbols: List[str]) -> str:
        """Bir sembol grubu için combined stream URL'i oluşturur."""
        streams = '/'.join([f"{sym}@depth5@100ms" for sym in symbols])
        return f"{self.base_url}/stream?streams={streams}"

    async def _process_message(self, message: str) -> None:
        """Gelen WebSocket mesajını işler ve Redis'e yönlendirir."""
        try:
            raw_data = json.loads(message)
            data = raw_data.get('data', raw_data)
            
            if 'lastUpdateId' in data:
                stream_name = raw_data.get('stream', '')
                if stream_name:
                    data['s'] = stream_name.split('@')[0].upper()
                
                symbol = data.get('s', 'UNKNOWN')
                update_id = data.get('lastUpdateId')
                
                # Sağlık kaydı
                self.health.record_message(symbol, update_id)
                
                # Redis'e yönlendir
                await redis_manager.publish('market_data', data)
                
        except json.JSONDecodeError as e:
            logger.error(f"JSON parse hatası: {e}")
        except Exception as e:
            logger.error(f"Mesaj işleme hatası: {e}")

    async def _run_connection(self, group_index: int, symbols: List[str]) -> None:
        """
        Tek bir WebSocket bağlantısını yönetir.
        Exponential backoff ile yeniden bağlanma ve heartbeat içerir.
        """
        url = self._build_url(symbols)
        reconnect_count = 0
        base_delay = self.ws_config['reconnect_base_delay']
        max_delay = self.ws_config['reconnect_max_delay']
        heartbeat_interval = self.ws_config['heartbeat_interval']
        
        while self.running:
            try:
                logger.info(f"WS Grup-{group_index}: Bağlanılıyor ({len(symbols)} sembol)...")
                
                async with websockets.connect(
                    url,
                    ping_interval=heartbeat_interval,
                    ping_timeout=heartbeat_interval,
                    close_timeout=5,
                    max_size=2**20,  # 1MB max mesaj
                ) as ws:
                    reconnect_count = 0  # Başarılı bağlantı, sayacı sıfırla
                    logger.info(f"WS Grup-{group_index}: Bağlantı kuruldu ✓")
                    
                    while self.running:
                        try:
                            message = await asyncio.wait_for(
                                ws.recv(),
                                timeout=heartbeat_interval + 10
                            )
                            await self._process_message(message)
                        except asyncio.TimeoutError:
                            # Heartbeat timeout — bağlantı muhtemelen kopmuş
                            logger.warning(f"WS Grup-{group_index}: Heartbeat timeout, bağlantı yenileniyor...")
                            break
                            
            except websockets.exceptions.ConnectionClosed as e:
                reconnect_count += 1
                delay = min(base_delay * (2 ** reconnect_count), max_delay)
                logger.warning(
                    f"WS Grup-{group_index}: Bağlantı kapandı (Kod: {e.code}). "
                    f"{delay:.1f}s sonra tekrar denenecek... (Deneme {reconnect_count})"
                )
                await asyncio.sleep(delay)
                
            except ConnectionRefusedError:
                reconnect_count += 1
                delay = min(base_delay * (2 ** reconnect_count), max_delay)
                logger.error(f"WS Grup-{group_index}: Bağlantı reddedildi. {delay:.1f}s bekleniyor...")
                await asyncio.sleep(delay)
                
            except Exception as e:
                reconnect_count += 1
                delay = min(base_delay * (2 ** reconnect_count), max_delay)
                logger.error(f"WS Grup-{group_index}: Beklenmeyen hata: {e}. {delay:.1f}s bekleniyor...")
                await asyncio.sleep(delay)

    async def _health_monitor(self) -> None:
        """Periyodik olarak veri tazeliğini ve bağlantı sağlığını kontrol eder."""
        while self.running:
            await asyncio.sleep(30)
            
            stale = self.health.check_staleness()
            if stale:
                logger.warning(f"BAYAT VERİ UYARISI: {len(stale)} sembol güncelleme almıyor: {stale[:5]}...")
            
            stats = self.health.get_stats()
            logger.info(
                f"WS Sağlık: {stats['active_symbols']} aktif sembol, "
                f"{stats['total_messages']} toplam mesaj, "
                f"{stats['stale_symbols']} bayat"
            )

    async def start(self) -> None:
        """Tüm WebSocket bağlantılarını ve sağlık izleyiciyi başlatır."""
        self.running = True
        
        tasks = []
        # Her sembol grubu için ayrı bağlantı görevi
        for i, group in enumerate(self.symbol_groups):
            tasks.append(asyncio.create_task(
                self._run_connection(i, group),
                name=f"ws_group_{i}"
            ))
        
        # Sağlık izleyici
        tasks.append(asyncio.create_task(
            self._health_monitor(),
            name="ws_health_monitor"
        ))
        
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            logger.info("WebSocket bağlantıları kapatılıyor...")
            self.running = False
            for t in tasks:
                t.cancel()

    def stop(self) -> None:
        """İstemciyi durdurur."""
        self.running = False
        logger.info("Binance WS Client durduruldu.")


async def run_feed_handler() -> None:
    """Feed handler giriş noktası."""
    await redis_manager.connect()
    
    client = BinanceStreamClient()
    try:
        await client.start()
    except asyncio.CancelledError:
        client.stop()
    finally:
        await redis_manager.close()
