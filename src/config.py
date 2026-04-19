import os
import yaml
from dotenv import load_dotenv
from pathlib import Path

# Proje kök dizini
ROOT_DIR = Path(__file__).parent.parent
CONFIG_FILE = ROOT_DIR / 'config.yaml'
ENV_FILE = ROOT_DIR / '.env'

# .env dosyasını yükle
load_dotenv(ENV_FILE)

def load_config():
    with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)

# Global Config
SETTINGS = load_config()

# Çevresel Değişkenler (Credentials)
CREDENTIALS = {
    'binance': {
        'api_key': os.getenv('BINANCE_API_KEY'),
        'secret': os.getenv('BINANCE_SECRET_KEY')
    },
    'redis': {
        'host': os.getenv('REDIS_HOST', 'localhost'),
        'port': int(os.getenv('REDIS_PORT', 6379)),
        'password': os.getenv('REDIS_PASSWORD')
    },
    'mysql': {
        'host': os.getenv('MYSQL_HOST', 'localhost'),
        'port': int(os.getenv('MYSQL_PORT', 3306)),
        'user': os.getenv('MYSQL_USER', 'root'),
        'password': os.getenv('MYSQL_PASSWORD', ''),
        'db': os.getenv('MYSQL_DB', 'tradebot_db')
    }
}
