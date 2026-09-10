"""
MySQL Veritabanı Yöneticisi — v2
==================================
Asenkron connection pool, retry logic, health monitoring.
Trade logları ve wallet geçmişi kayıt yönetimi.
"""
import asyncio
import aiomysql
import logging
import warnings
from typing import Optional, Tuple, Any
from src.config import CREDENTIALS

# 'Table exists' veya 'Database exists' gibi zararsız MySQL uyarılarını filtrele
warnings.filterwarnings('ignore', category=aiomysql.Warning)

logger = logging.getLogger(__name__)

# Retry sabitleri
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0


class MySQLManager:
    """Asenkron MySQL bağlantı havuzu ve sorgu yöneticisi."""
    
    def __init__(self) -> None:
        self.pool: Optional[aiomysql.Pool] = None
        self.config = CREDENTIALS['mysql']
        self._connected = False

    async def connect(self) -> None:
        """Veritabanına bağlanır, yoksa oluşturur ve tabloları hazırlar."""
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                # Önce veritabanının var olduğundan emin olmak için db'siz bağlan
                conn = await aiomysql.connect(
                    host=self.config['host'],
                    port=self.config['port'],
                    user=self.config['user'],
                    password=self.config['password'],
                    connect_timeout=5
                )
                async with conn.cursor() as cur:
                    await cur.execute(f"CREATE DATABASE IF NOT EXISTS {self.config['db']}")
                conn.close()
                await conn.ensure_closed()
                del conn

                # Connection pool oluştur
                self.pool = await aiomysql.create_pool(
                    host=self.config['host'],
                    port=self.config['port'],
                    user=self.config['user'],
                    password=self.config['password'],
                    db=self.config['db'],
                    autocommit=True,
                    minsize=2,
                    maxsize=10,
                    pool_recycle=3600,  # 1 saat sonra bağlantıları yenile
                )
                self._connected = True
                logger.info(f"MySQL bağlantısı başarılı: {self.config['host']}:{self.config['port']} (Deneme {attempt})")
                await self._create_tables()
                return
                
            except Exception as e:
                delay = RETRY_BASE_DELAY * (2 ** (attempt - 1))
                logger.error(f"MySQL bağlantı hatası (Deneme {attempt}/{MAX_RETRIES}): {e}")
                if attempt < MAX_RETRIES:
                    logger.info(f"  {delay:.1f}s sonra tekrar denenecek...")
                    await asyncio.sleep(delay)
                else:
                    raise

    async def _create_tables(self) -> None:
        """Gerekli tabloları oluşturur."""
        # Trade log tablosu
        trade_log_sql = """
        CREATE TABLE IF NOT EXISTS trade_logs (
            id INT AUTO_INCREMENT PRIMARY KEY,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            symbol VARCHAR(20),
            side VARCHAR(10),
            amount DECIMAL(18,8),
            price DECIMAL(18,8),
            fee DECIMAL(18,8) DEFAULT 0,
            pnl DECIMAL(18,8) DEFAULT 0,
            strategy VARCHAR(50),
            status VARCHAR(20),
            INDEX idx_symbol (symbol),
            INDEX idx_timestamp (timestamp)
        );
        """
        # Sanal cüzdan takip tablosu
        wallet_sql = """
        CREATE TABLE IF NOT EXISTS paper_wallet_history (
            id INT AUTO_INCREMENT PRIMARY KEY,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            balance DECIMAL(18,8),
            pnl DECIMAL(18,8) DEFAULT 0,
            INDEX idx_timestamp (timestamp)
        );
        """
        # Rejim geçmişi tablosu (yeni)
        regime_sql = """
        CREATE TABLE IF NOT EXISTS regime_history (
            id INT AUTO_INCREMENT PRIMARY KEY,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            symbol VARCHAR(20),
            regime VARCHAR(20),
            hurst_exponent DECIMAL(8,6),
            volatility DECIMAL(18,8),
            INDEX idx_symbol_ts (symbol, timestamp)
        );
        """
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(trade_log_sql)
                await cur.execute(wallet_sql)
                await cur.execute(regime_sql)
        logger.info("Veritabanı tabloları kontrol edildi/oluşturuldu.")

    async def execute(self, query: str, args: Optional[tuple] = None) -> Tuple[Any, ...]:
        """Retry mantığı ile sorgu çalıştırır."""
        if not self.pool:
            raise Exception("Veritabanı bağlantısı yok!")
        
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                async with self.pool.acquire() as conn:
                    async with conn.cursor() as cur:
                        await cur.execute(query, args)
                        return await cur.fetchall()
            except Exception as e:
                if attempt < MAX_RETRIES:
                    await asyncio.sleep(RETRY_BASE_DELAY * attempt)
                else:
                    logger.error(f"MySQL sorgu hatası ({MAX_RETRIES} deneme sonrası): {e}")
                    raise

    async def insert_trade(self, symbol: str, side: str, amount: float,
                           price: float, fee: float, pnl: float,
                           strategy: str, status: str) -> None:
        """Trade kaydı ekler."""
        query = """
        INSERT INTO trade_logs (symbol, side, amount, price, fee, pnl, strategy, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """
        await self.execute(query, (symbol, side, amount, price, fee, pnl, strategy, status))

    async def insert_wallet_history(self, balance: float, pnl: float) -> None:
        """Cüzdan bakiye geçmişi kaydı ekler."""
        query = """
        INSERT INTO paper_wallet_history (balance, pnl)
        VALUES (%s, %s)
        """
        await self.execute(query, (balance, pnl))

    async def insert_regime(self, symbol: str, regime: str,
                            hurst: float, volatility: float) -> None:
        """Piyasa rejimi kaydı ekler."""
        query = """
        INSERT INTO regime_history (symbol, regime, hurst_exponent, volatility)
        VALUES (%s, %s, %s, %s)
        """
        await self.execute(query, (symbol, regime, hurst, volatility))

    @property
    def is_connected(self) -> bool:
        """Bağlantı durumunu döndürür."""
        return self._connected and self.pool is not None

    async def close(self) -> None:
        """Bağlantı havuzunu güvenli şekilde kapatır."""
        if self.pool:
            self.pool.close()
            try:
                await asyncio.wait_for(self.pool.wait_closed(), timeout=2.0)
            except asyncio.TimeoutError:
                self.pool.terminate()
            except Exception:
                self.pool.terminate()
            self._connected = False
            logger.info("MySQL bağlantısı kapatıldı.")


# Singleton instance
db_manager = MySQLManager()
