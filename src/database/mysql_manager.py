import aiomysql
import logging
from src.config import CREDENTIALS

logger = logging.getLogger(__name__)

class MySQLManager:
    def __init__(self):
        self.pool = None
        self.config = CREDENTIALS['mysql']

    async def connect(self):
        try:
            # Önce veritabanının var olduğundan emin olmak için db'siz bağlan
            conn = await aiomysql.connect(
                host=self.config['host'],
                port=self.config['port'],
                user=self.config['user'],
                password=self.config['password']
            )
            async with conn.cursor() as cur:
                await cur.execute(f"CREATE DATABASE IF NOT EXISTS {self.config['db']}")
            conn.close()

            # Connection pool oluştur
            self.pool = await aiomysql.create_pool(
                host=self.config['host'],
                port=self.config['port'],
                user=self.config['user'],
                password=self.config['password'],
                db=self.config['db'],
                autocommit=True,
                minsize=1,
                maxsize=10
            )
            logger.info(f"MySQL bağlantısı başarılı: {self.config['host']}:{self.config['port']}")
            await self._create_tables()
        except Exception as e:
            logger.error(f"MySQL bağlantı hatası: {e}")
            raise

    async def _create_tables(self):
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
            status VARCHAR(20)
        );
        """
        # Sanal cüzdan takip tablosu
        wallet_sql = """
        CREATE TABLE IF NOT EXISTS paper_wallet_history (
            id INT AUTO_INCREMENT PRIMARY KEY,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            balance DECIMAL(18,8),
            pnl DECIMAL(18,8) DEFAULT 0
        );
        """
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(trade_log_sql)
                await cur.execute(wallet_sql)
        logger.info("Veritabanı tabloları kontrol edildi/oluşturuldu.")

    async def execute(self, query, args=None):
        if not self.pool:
            raise Exception("Veritabanı bağlantısı yok!")
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(query, args)
                return await cur.fetchall()

    async def insert_trade(self, symbol, side, amount, price, fee, pnl, strategy, status):
        query = """
        INSERT INTO trade_logs (symbol, side, amount, price, fee, pnl, strategy, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """
        await self.execute(query, (symbol, side, amount, price, fee, pnl, strategy, status))

    async def insert_wallet_history(self, balance, pnl):
        query = """
        INSERT INTO paper_wallet_history (balance, pnl)
        VALUES (%s, %s)
        """
        await self.execute(query, (balance, pnl))

    async def close(self):
        if self.pool:
            self.pool.close()
            await self.pool.wait_closed()
            logger.info("MySQL bağlantısı kapatıldı.")

# Singleton instance
db_manager = MySQLManager()
