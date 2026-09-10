import asyncio
import ccxt.async_support as ccxt
from src.config import SETTINGS

async def debug_markets():
    exchange_id = SETTINGS['exchange']['id']
    exchange_class = getattr(ccxt, exchange_id)
    exchange = exchange_class({
        'enableRateLimit': True,
        'options': {'defaultType': 'future'}
    })
    if SETTINGS['exchange'].get('testnet'):
        exchange.set_sandbox_mode(True)
    
    print(f"Connecting to {exchange_id} (Testnet: {SETTINGS['exchange'].get('testnet')})...")
    try:
        markets = await exchange.load_markets()
        print(f"Total markets found: {len(markets)}")
        
        # Binance Futures Testnet usually has :USDT format
        usdt_symbols = [s for s in markets.keys() if 'USDT' in s]
        print(f"Top 20 USDT symbols: {usdt_symbols[:20]}")
        
        config_symbols = SETTINGS['exchange']['symbols']
        print(f"Config symbols (first 10): {config_symbols[:10]}")
        
        for s in config_symbols[:15]:
            # Try plain, try / format, try : format
            candidates = [s, s.replace('USDT', '/USDT'), s + ':USDT']
            found = False
            for c in candidates:
                if c in markets:
                    print(f"Symbol {s} -> Found as {c} ✅")
                    found = True
                    break
            if not found:
                print(f"Symbol {s} -> NOT FOUND ❌")
                
    except Exception as e:
        print(f"Error loading markets: {e}")
    finally:
        await exchange.close()

if __name__ == "__main__":
    asyncio.run(debug_markets())
