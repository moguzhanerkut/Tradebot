import asyncio
import websockets

async def test():
    urls = [
        "wss://stream.testnet.binance.vision/stream?streams=btcusdt@depth5@100ms/ethusdt@depth5@100ms",
        "wss://stream.testnet.binance.vision/ws/btcusdt@depth5@100ms",
        "wss://testnet.binance.vision/ws/btcusdt@depth5@100ms"
    ]
    for u in urls:
        print("Testing:", u)
        try:
            async with websockets.connect(u) as ws:
                print("Success:", u)
                await ws.close()
        except Exception as e:
            print("Failed:", type(e).__name__, getattr(e, 'status_code', str(e)))

asyncio.run(test())
