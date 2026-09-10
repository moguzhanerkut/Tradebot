"""Polymarket CLOB emir defteri akisi.

Canli yakalamadan (2026-09-10) cikan ve mimariyi belirleyen olculer:

  - Tek marketin iki token'i 70 saniyede 17.665 mesaj uretti (~252 msg/sn).
    24 token'a tek baglantidan abone olununca sunucu baglantiyi
    `1013 try again later - slow consumer: send buffer full` ile kapatti.
    Bu yuzden abonelik `max_per_conn` token'lik parcalara bolunur ve `recv`
    dongusu asla agir is yapmaz: mesaji cozer, bellekteki defteri gunceller,
    callback'i cagirir. Disk yazimi ve ag cagrisi Gorev 10'un ayri zaman-
    layicisina birakilir.

  - `price_change` mesajinda `asset_id` ust seviyede degil, `price_changes`
    dizisinin her girdisindedir; ust seviyedeki `market` Up ve Down
    token'larinin ortak condition id'sidir. Yani tek mesaj iki farkli
    token'in defterini gunceller.

  - Mesajlarda `seq` alani yok. Elimizdeki tek tutarlilik korumasi zaman
    damgasinin geri gitmemesi; geri giden guncelleme uygulanmaz ve
    `stale_drops` sayaci artar.

  - Defter tek tarafli olabilir (yakalamada 99 bid / 0 ask goruldu) ve
    seviyeler string gelir.
"""
import asyncio
import json
import logging
from datetime import datetime

import websockets

from polybot.core.types import BookLevel, BookSnapshot

log = logging.getLogger(__name__)

_MIN_BACKOFF_S = 1.0
_MAX_BACKOFF_S = 30.0


def build_subscription(token_ids: list[str]) -> dict:
    """market kanalina abonelik mesaji. Bicim canli olarak dogrulandi."""
    return {"assets_ids": list(token_ids), "type": "market"}


def _to_float(raw) -> float | None:
    """String seviyeleri float'a cevirir; cevrilemeyende None doner."""
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _to_ms(raw) -> int | None:
    value = _to_float(raw)
    return None if value is None else int(value)


def _levels(raw) -> dict[float, float]:
    """`[{"price": "0.01", "size": "4935.21"}, ...]` -> `{fiyat: boyut}`.

    Eksik ya da bozuk girdiler sessizce atlanir; taraf hic gelmemisse
    (tek tarafli defter) bos sozluk doner.
    """
    levels: dict[float, float] = {}
    if not isinstance(raw, list):
        return levels
    for item in raw:
        if not isinstance(item, dict):
            continue
        price = _to_float(item.get("price"))
        size = _to_float(item.get("size"))
        if price is None or size is None or size == 0:
            continue
        levels[price] = size
    return levels


class OrderBook:
    """Tek bir token'in emir defteri: `fiyat -> boyut` sozlugu."""

    def __init__(self, token_id: str):
        self.token_id = token_id
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.last_ts_ms: int = 0
        self.stale_drops: int = 0

    def _accept(self, ts_ms: int | None) -> bool:
        """Zaman damgasi geri gidiyorsa guncellemeyi reddeder.

        `seq` alani gelmedigi icin sira kontrolu ancak boyle yapilabilir.
        Ayni milisaniyeli guncellemeler kabul edilir: saniyede ~252 mesaj
        geliyor, esitlikte atmak gercek veriyi kaybettirirdi. Zaman damgasi
        hic yoksa guncelleme uygulanir ama sayac ilerletilmez.
        """
        if ts_ms is None:
            return True
        if ts_ms < self.last_ts_ms:
            self.stale_drops += 1
            return False
        self.last_ts_ms = ts_ms
        return True

    def apply_snapshot(self, msg: dict) -> None:
        """`book` mesajindan tam defteri kurar."""
        if not isinstance(msg, dict):
            return
        if not self._accept(_to_ms(msg.get("timestamp"))):
            return
        self.bids = _levels(msg.get("bids"))
        self.asks = _levels(msg.get("asks"))

    def apply_price_change_entry(self, entry: dict, ts_ms: int) -> None:
        """`price_changes` dizisinin tek bir girdisini uygular.

        `side` `"BUY"` ise bid, aksi halde ask tarafi. `size == 0` o
        seviyenin kaldirildigi anlamina gelir.
        """
        if not isinstance(entry, dict):
            return
        price = _to_float(entry.get("price"))
        size = _to_float(entry.get("size"))
        if price is None or size is None:
            return
        if not self._accept(_to_ms(ts_ms)):
            return
        levels = self.bids if entry.get("side") == "BUY" else self.asks
        if size == 0:
            levels.pop(price, None)
        else:
            levels[price] = size

    def best_bid(self) -> BookLevel | None:
        """En yuksek alis; defterin bu tarafi bossa None."""
        if not self.bids:
            return None
        price = max(self.bids)
        return BookLevel(price, self.bids[price])

    def best_ask(self) -> BookLevel | None:
        """En dusuk satis; defterin bu tarafi bossa None."""
        if not self.asks:
            return None
        price = min(self.asks)
        return BookLevel(price, self.asks[price])

    def to_snapshot(self, ts: datetime) -> BookSnapshot:
        """Arsivlenebilir goruntu. Iki taraf da artan fiyat sirasinda.

        `BookSnapshot.seq` tip sozlesmesi geregi doldurulmali ama akista
        `seq` diye bir alan yok; son gorulen zaman damgasi (ms) kullanilir.
        """
        return BookSnapshot(
            ts,
            self.token_id,
            [BookLevel(p, self.bids[p]) for p in sorted(self.bids)],
            [BookLevel(p, self.asks[p]) for p in sorted(self.asks)],
            self.last_ts_ms,
        )


class BookStore:
    """Birden cok token'in defterini tutar ve mesajlari dogru deftere yonlendirir."""

    def __init__(self):
        self.books: dict[str, OrderBook] = {}

    def book(self, token_id: str) -> OrderBook | None:
        return self.books.get(token_id)

    def handle(self, msg: dict) -> list[str]:
        """Mesaji isler, mesajin ilgilendirdigi token id'lerini doner.

        Taninmayan ya da bozuk mesajda hata firlatmaz: tek kotu mesaj
        arsiv dongusunu durdurmamali. Eskilik nedeniyle uygulanmayan bir
        guncellemede de token id doner; cagiran taraf o defterin guncel
        halini yeniden arsivler, bu zararsizdir.
        """
        if not isinstance(msg, dict):
            return []
        event = msg.get("event_type")
        if event == "book":
            return self._apply_book(msg)
        if event == "price_change":
            return self._apply_price_change(msg)
        if event == "tick_size_change":
            # Canlida gercekten oluyor (0.01 -> 0.001); defteri degistirmez.
            log.info(
                "tick_size degisti: token=%s %s -> %s",
                msg.get("asset_id"), msg.get("old_tick_size"),
                msg.get("new_tick_size"),
            )
        # last_trade_price defteri degistirmez; onu Gorev 10 ayrica arsivler.
        elif event != "last_trade_price":
            log.debug("bilinmeyen event_type: %s", event)
        return []

    def _apply_book(self, msg: dict) -> list[str]:
        token_id = msg.get("asset_id")
        if not isinstance(token_id, str) or not token_id:
            return []
        book = self.books.get(token_id)
        if book is None:
            book = self.books[token_id] = OrderBook(token_id)
        book.apply_snapshot(msg)
        return [token_id]

    def _apply_price_change(self, msg: dict) -> list[str]:
        entries = msg.get("price_changes")
        if not isinstance(entries, list):
            return []
        ts_ms = _to_ms(msg.get("timestamp"))
        touched: list[str] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            token_id = entry.get("asset_id")
            book = self.books.get(token_id) if isinstance(token_id, str) else None
            if book is None:
                # Snapshot'i gelmemis token: yanlis defter yazmaktansa yazma.
                continue
            book.apply_price_change_entry(entry, ts_ms)
            if token_id not in touched:
                touched.append(token_id)
        return touched


def _decode(raw) -> list[dict]:
    """Ham frame'den dict mesajlari cikarir; bozuk frame'de bos liste."""
    try:
        message = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    items = message if isinstance(message, list) else [message]
    return [item for item in items if isinstance(item, dict)]


async def _run_shard(config, token_ids, on_message, should_run) -> None:
    """Tek bir baglantiyi yonetir: abone ol, oku, kopunca geri cekilerek don."""
    subscription = json.dumps(build_subscription(token_ids))
    backoff = _MIN_BACKOFF_S
    while should_run():
        try:
            async with websockets.connect(
                config.clob_ws_url, open_timeout=20, ping_interval=20
            ) as ws:
                await ws.send(subscription)
                log.info("CLOB baglandi: %d token", len(token_ids))
                while should_run():
                    raw = await ws.recv()
                    # Bu dongu agir is yapmaz; callback ucuz olmali.
                    for message in _decode(raw):
                        on_message(message)
                        # Geri cekilme yalnizca gercek veri gelince sifirlanir.
                        backoff = _MIN_BACKOFF_S
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning(
                "CLOB koptu, %.1fs sonra yeniden denenecek", backoff, exc_info=True
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF_S)


async def stream(config, token_ids, on_message, should_run=lambda: True,
                 max_per_conn: int = 8) -> None:
    """Token'lari parcalara bolup her parca icin ayri baglanti calistirir.

    Parcalar eszamanli calisir; tek baglantiya cok token yuklemek sunucunun
    `1013 slow consumer` ile baglantiyi kapatmasina yol aciyor (modul
    docstring'i).
    """
    tokens = [t for t in dict.fromkeys(token_ids or []) if t]
    if not tokens:
        log.error("CLOB akisi icin token yok, baslatilmadi")
        return
    per_conn = max(1, int(max_per_conn))
    shards = [tokens[i:i + per_conn] for i in range(0, len(tokens), per_conn)]
    log.info("CLOB akisi: %d token, %d baglanti", len(tokens), len(shards))
    await asyncio.gather(
        *(_run_shard(config, shard, on_message, should_run) for shard in shards)
    )
