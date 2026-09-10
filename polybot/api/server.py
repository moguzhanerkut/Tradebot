"""Arayuz icin FastAPI backend.

Bu faz ARSIVLEME fazidir: emir gonderen kod yoktur, bu sunucu da arsivi
yalnizca OKUR. Tek yazma kolu toplayicinindir.

Kullanicidan gelen her deger (`symbol`, `token_id`, `limit`) parametreli
sorguyla baglanir; SQL metnine string olarak gomulmez. Sunucu localhost'a
bagli olsa bile enjeksiyona acik sorgu kod tabaninda birakilmaz.
"""
import asyncio
import json
import logging
from datetime import datetime

from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware

from polybot.api.readonly import ArchiveUnavailable, ReadOnlyArchive
from polybot.core.config import load_config

log = logging.getLogger(__name__)

# Vite gelistirme sunucusu (5173) ve `vite preview` (4173).
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173",
               "http://localhost:4173", "http://127.0.0.1:4173"]
# Canli durumun WS'ten itilme araligi. Sayaclar 1 Hz kadansla artiyor;
# daha sik itmek arsivi bosuna tarar.
LIVE_PUSH_INTERVAL_S = 2.0
MARKET_LIMIT = 200

_MARKET_COLS = ["market_id", "slug", "asset", "horizon_s", "range_start",
                "range_end", "twap_window_s", "token_up", "token_down"]
_TRADE_COLS = ["ts", "token_id", "price", "size", "side", "fee_rate_bps"]


def _iso(value):
    """TIMESTAMPTZ degerini tarayicinin `Date` ile dogrudan okuyabildigi
    UTC bicimine cevirir. `+00:00` yerine `Z`: ikisi de gecerli, ama `Z`
    her yerde UTC olarak okunur."""
    if not isinstance(value, datetime):
        return value
    return value.isoformat().replace("+00:00", "Z")


def create_app(archive, status=None) -> FastAPI:
    """`archive`: `query` ve `query_params` sunan salt-okunur bir arsiv.

    `status`: toplayicinin canli durumunu donduren cagrilabilir (bkz.
    `Collector.feed_status`). Arsiv sayaclari tek basina yaniltici: bir token
    tamamen sussa bile `last_book_ts` butun token'larin MAX'i oldugu icin taze
    kalir, ve tampon sinirinda KALICI olarak dusurulen satirlar arsivde hicbir
    iz birakmaz. Ikisi de yalnizca toplayici surecinde bilinir; API ayri bir
    surecte kosuyorsa (`app_factory`) bu alan `null` doner.
    """
    app = FastAPI(title="Polybot", description="Arsiv gorunumu (salt okunur)")
    app.state.archive = archive
    app.add_middleware(
        CORSMiddleware, allow_origins=DEV_ORIGINS,
        allow_methods=["GET"], allow_headers=["*"],
    )

    def _rows(sql: str, params: list | None = None) -> list[tuple]:
        """Arsiv kilitliyse bos doner; bir endpoint 500 vermez."""
        try:
            if params is None:
                return archive.query(sql)
            return archive.query_params(sql, params)
        except ArchiveUnavailable:
            return []

    def _collector_status():
        """Toplayici durumu; yoksa ya da patlarsa None - saglik yaniti hep doner."""
        if status is None:
            return None
        try:
            return status()
        except Exception:
            log.exception("toplayici durumu okunamadi")
            return None

    def _health() -> dict:
        try:
            counts = archive.query(
                "SELECT (SELECT count(*) FROM markets), "
                "(SELECT count(*) FROM prices), "
                "(SELECT count(*) FROM books), "
                "(SELECT count(*) FROM trades), "
                "(SELECT max(ts) FROM prices), "
                "(SELECT max(ts) FROM books), "
                "(SELECT max(ts) FROM trades)"
            )[0]
        except ArchiveUnavailable as exc:
            # Toplayici dosyayi yazarak tutuyor olabilir. Sifir satir
            # gostermek "toplayici olmus" gibi okunurdu; durumu acikca soyle.
            return {"ok": False, "detail": str(exc), "markets": None,
                    "prices": None, "books": None, "trades": None,
                    "last_price_ts": None, "last_book_ts": None,
                    "last_trade_ts": None,
                    # Arsiv okunamiyorken bile toplayici durumu bilinir - ve
                    # dusen satirlarin tam da o sirada onemi vardir.
                    "collector": _collector_status()}
        return {
            "ok": True,
            "markets": counts[0], "prices": counts[1],
            "books": counts[2], "trades": counts[3],
            "last_price_ts": _iso(counts[4]),
            "last_book_ts": _iso(counts[5]),
            "last_trade_ts": _iso(counts[6]),
            "collector": _collector_status(),
        }

    @app.get("/api/health")
    def health():
        """Toplayici hala arsivliyor mu? Sayaclar ve son kayit zamanlari."""
        return _health()

    @app.get("/api/markets")
    def markets(limit: int = Query(MARKET_LIMIT, ge=1, le=1000)):
        rows = _rows(
            f"SELECT {', '.join(_MARKET_COLS)} FROM markets "
            "ORDER BY range_end DESC LIMIT ?", [limit],
        )
        return [
            {c: _iso(v) for c, v in zip(_MARKET_COLS, r)}
            for r in rows
        ]

    @app.get("/api/prices")
    def prices(symbol: str = "btcusdt", limit: int = Query(300, ge=1, le=5000)):
        """Grafik icin fiyat serisi. En yeni `limit` tick secilir, artan
        zamanda dondurulur - grafik kutuphaneleri sirali seri bekler."""
        rows = _rows(
            "SELECT ts, price FROM prices WHERE symbol = ? "
            "ORDER BY ts DESC LIMIT ?", [symbol, limit],
        )
        return [{"ts": _iso(r[0]), "price": r[1]} for r in reversed(rows)]

    @app.get("/api/book/{token_id}")
    def book(token_id: str):
        """Token'in EN SON defter anligi.

        `seq` bu arsivde kaynagin milisaniye zaman damgasini tasir, artan bir
        sira numarasini degil. Defter degismeden 1 Hz ile iki kez orneklenirse
        iki farkli `ts` ayni `seq` ile yazilir; `seq = max(seq)` o zaman birden
        cok ornekleme anini birden dondurup defteri ikiye katlar. Secim bu
        yuzden `ts` uzerinden yapilir.
        """
        rows = _rows(
            "SELECT side, price, size, ts FROM books WHERE token_id = ? "
            "AND ts = (SELECT max(ts) FROM books WHERE token_id = ?)",
            [token_id, token_id],
        )
        out: dict = {"bids": [], "asks": [], "ts": None}
        for side, price, size, ts in rows:
            out["bids" if side == "bid" else "asks"].append(
                {"price": price, "size": size})
            out["ts"] = _iso(ts)
        out["bids"].sort(key=lambda x: -x["price"])   # en iyi alis once
        out["asks"].sort(key=lambda x: x["price"])    # en iyi satis once
        return out

    @app.get("/api/trades")
    def trades(token_id: str | None = None,
               limit: int = Query(100, ge=1, le=2000)):
        if token_id is None:
            rows = _rows(
                f"SELECT {', '.join(_TRADE_COLS)} FROM trades "
                "ORDER BY ts DESC LIMIT ?", [limit])
        else:
            rows = _rows(
                f"SELECT {', '.join(_TRADE_COLS)} FROM trades "
                "WHERE token_id = ? ORDER BY ts DESC LIMIT ?", [token_id, limit])
        return [{c: _iso(v) for c, v in zip(_TRADE_COLS, r)} for r in rows]

    @app.websocket("/ws/live")
    async def live(ws: WebSocket):
        await ws.accept()
        try:
            while True:
                # Sorgu ASLA olay dongusunde kosmaz. Senkron endpoint'leri
                # FastAPI zaten havuza atiyor; burasi tek async yol ve
                # atlanirsa, API toplayici sureci icinde barinirken (embed.py)
                # her istemci icin iki saniyede bir 4 count(*) + 3 max(ts)
                # dongude kosar, CLOB callback'i bekler ve sunucu baglantiyi
                # `1013 slow consumer` ile kapatir. Ustelik havuzdaki bir
                # istek kilidi tutuyorken cursor beklemesi de dongude olurdu.
                payload = await run_in_threadpool(_health)
                await ws.send_text(json.dumps(payload))
                await asyncio.sleep(LIVE_PUSH_INTERVAL_S)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        except RuntimeError:
            # Istemci uyku sirasinda kapandi; soket zaten kapali.
            pass

    return app


def app_factory() -> FastAPI:
    """`uvicorn polybot.api.server:app_factory --factory` icin.

    `--factory` fabrikayi ARGUMANSIZ cagirir, bu yuzden `create_app(archive)`
    dogrudan verilemez. Arsiv ayarlardan kurulur ve salt-okunur acilir.
    """
    return create_app(ReadOnlyArchive(load_config().data_dir))
