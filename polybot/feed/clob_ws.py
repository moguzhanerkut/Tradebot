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

  - Sunucu bir baglantiya YALNIZCA abone oldugu token'i gondermiyor:
    marketin butun `price_changes` dizisini, o marketin herhangi bir
    token'ina abone olan her baglantiya yolluyor (2026-09-11 olcumu:
    yalnizca UP token'ina abone olan bir baglanti 15.229 `price_change`
    aldi, 15.229'unun da icinde DOWN girdisi vardi; simetrigi
    15.107/15.107). Bir marketin iki token id'si sayisal olarak iliskisiz
    oldugu icin genellikle AYRI parcalara duser, yani ayni girdi iki
    baglantidan iki kez gelir: 75 saniyelik canli yakalamada 426.610
    girdinin 181.506'si (%42,5) boyle bir kopyaydi ve 181.346'si
    (%99,91) kendi parcasinin girdisiyle BIREBIR ayniydi. Bu yuzden her
    baglanti yalnizca KENDI abone oldugu token'lari uygular
    (`BookStore.handle(msg, tokens)`).

  - Mesajlarda `seq` alani yok. Elimizdeki tek tutarlilik korumasi zaman
    damgasinin geri gitmemesi; geri giden guncelleme uygulanmaz ve
    `stale_drops` sayaci artar.

  - Defter tek tarafli olabilir (yakalamada 99 bid / 0 ask goruldu) ve
    seviyeler string gelir.
"""
import asyncio
import json
import logging
import time
from datetime import datetime

import websockets

from polybot.core.types import BookLevel, BookSnapshot

log = logging.getLogger(__name__)

_MIN_BACKOFF_S = 1.0
_MAX_BACKOFF_S = 30.0
# Geri cekilme yalnizca bu kadar sure ayakta kalmis bir baglantinin kopusunda
# sifirlanir. "Veri geldi" olcut olarak yetmiyor: sunucu once bir yigin mesaj
# basip ardindan 1013 ile kapatiyor, yani veri gelmis oluyor.
_STABLE_CONN_S = 30.0
# 1013 = try again later. Canlida 24 token tek baglantida bu kodla kapandi.
_SLOW_CONSUMER_CODE = 1013


def shard_tokens(token_ids, max_per_conn: int = 8) -> list[list[str]]:
    """Token'lari baglanti basina parcalara boler.

    `stream` ile AYNI kural: tekrarlar ve bos degerler atilir, sira korunur.
    Disari acik cunku parca sinirini bilmek `stream` disinda da gerekiyor -
    toplayici "bir PARCA olmus mu" sorusunu ancak parcalari bilerek sorabilir
    (tek bir token'in susmasi olagan: islem gormeyen bir market hicbir
    guncelleme uretmez, defteri gercekten degismiyordur).
    """
    tokens = [t for t in dict.fromkeys(token_ids or []) if t]
    per_conn = max(1, int(max_per_conn))
    return [tokens[i:i + per_conn] for i in range(0, len(tokens), per_conn)]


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

    def _accept_delta(self, ts_ms: int | None) -> bool:
        """Zaman damgasi geri giden bir *guncellemeyi* reddeder.

        `seq` alani gelmedigi icin sira kontrolu ancak boyle yapilabilir.
        Yalnizca delta'lara uygulanir; `book` snapshot'i esige takilmaz
        (bkz. `apply_snapshot`). Ayni milisaniyeli guncellemeler kabul
        edilir: saniyede ~252 mesaj geliyor, esitlikte atmak gercek veriyi
        kaybettirirdi. Zaman damgasi hic yoksa guncelleme uygulanir ama
        esik ilerletilmez.
        """
        if ts_ms is None:
            return True
        if ts_ms < self.last_ts_ms:
            self.stale_drops += 1
            # Sessizce veri dusuren bir defter bu projenin en kotu sonucu.
            # Saniyede ~252 mesaj geldigi icin her dususte log basilmaz:
            # ilki ve sonra her 100'de biri yazilir.
            if self.stale_drops == 1 or self.stale_drops % 100 == 0:
                log.warning(
                    "bayat guncelleme atildi: token=%s ts=%d < esik %d "
                    "(toplam %d)",
                    self.token_id, ts_ms, self.last_ts_ms, self.stale_drops,
                )
            return False
        self.last_ts_ms = ts_ms
        return True

    def apply_snapshot(self, msg: dict) -> None:
        """`book` mesajindan tam defteri kurar. Snapshot her zaman kazanir.

        Eskilik esigi bilerek uygulanmaz: snapshot delta degil tam
        durumdur, yani esigin kendisinden kurtulmanin tek yolu. Ileri
        kaymis tek bir `price_change` zaman damgasi (saat kaymasi, baska
        bir servis) esigi gercek zamanin onune atarsa butun guncellemeler
        reddedilir ve defter o ana donar; snapshot da esige takilsaydi
        defter bir daha duzelmez, Gorev 10 donmus defteri canli veri diye
        arsivlemeye devam ederdi. Esik snapshot'in damgasina cekilir.
        """
        if not isinstance(msg, dict):
            return
        self.bids = _levels(msg.get("bids"))
        self.asks = _levels(msg.get("asks"))
        ts_ms = _to_ms(msg.get("timestamp"))
        if ts_ms is not None:
            if ts_ms < self.last_ts_ms:
                log.info(
                    "snapshot esigi geri cekti: token=%s %d -> %d",
                    self.token_id, self.last_ts_ms, ts_ms,
                )
            self.last_ts_ms = ts_ms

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
        if not self._accept_delta(_to_ms(ts_ms)):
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
        # Bellekten DUSURULEN defterlerin `stale_drops` toplami.
        # Sayacin defterle birlikte silinmemesi icin: toplayici her
        # yeniden abonelikte butun defterleri atiyor (olculdu: 100,9
        # dakikada 42 kez). Sayac yalnizca defterin icinde dursaydi,
        # "hic bayat guncelleme olmadi" ile "olanlar 42 kez silindi"
        # tek sayiya - sifira - coker ve insanin gordugu sakin olan olurdu.
        self._forgotten_stale_drops = 0

    def book(self, token_id: str) -> OrderBook | None:
        return self.books.get(token_id)

    def forget(self, token_id: str) -> None:
        """Defteri bellekten duser - SAYACINI KAYBETMEDEN.

        `books.pop` yerine bu cagrilmali: dogrudan pop, defterin
        `stale_drops` sayacini da yok eder.
        """
        book = self.books.pop(token_id, None)
        if book is not None:
            self._forgotten_stale_drops += book.stale_drops

    def stale_drops(self) -> int:
        """Surec boyunca REDDEDILEN (zaman damgasi geri giden) delta sayisi.

        Neden yayinlanmasi gerekiyor: reddedilen bir delta defteri
        DONDURUR. Dedup "defter degismedi" der, `sample_books_once`
        yeni satir yazmaz ve arsivde, `store/schema.py`'nin `books` notu
        altinda listelenen uc bosluk sebebine eklenen DORDUNCU bir sebep
        olusur. Arsivi okuyan bunu veriden ayirt edemez; sayaci
        `feed_status`ta gormeden de ogrenemez.
        """
        return self._forgotten_stale_drops + sum(
            book.stale_drops for book in self.books.values())

    def handle(self, msg: dict, tokens=None) -> list[str]:
        """Mesaji isler; bu baglantinin MESAJ GORDUGU token id'lerini doner.

        DONEN LISTE BIR CANLILIK OLCUSUDUR, "defter kuruldu mu" cevabi
        DEGIL - tek tuketicisi `Collector._token_seen`. Eskiden snapshot'i
        henuz gelmemis bir token listeye GIRMIYORDU, yani mesajlari AKAN
        bir token canlilik isareti alamiyordu; `_clob_started_at` payi
        bunu bir sure ortuyor ama pay bitince o token "sessiz" sayilir ve
        parcasi olu ilan edilirdi - olmayan bir ariza icin yeniden
        abonelik. Olcut "mesaj geldi mi" olmali, "defter kuruldu mu" degil.

        "Defter kuruldu mu" sorusunun kendi yuzeyi var:
        `feed_status.books_open` ile `tokens_tracked`. Iki soru, iki sayi.

        `tokens`: mesajin geldigi BAGLANTININ abone oldugu token kumesi.
        Verilirse yalnizca o token'lar uygulanir; sunucu marketin butun
        girdilerini her aboneye yolladigi icin (modul docstring'i) ayni
        girdi baska parcadan ikinci kez geliyor. Ikinci kopya defteri
        BOZMAZ (`apply_price_change_entry` mutlak seviye yazar, tekrari
        etkisizdir) ama arada esik ilerlemisse `stale_drops` sayacini
        patlatir: canlida token basina 25.000'i asan bir sayac, GERCEK bir
        zaman damgasi arizasini gorunmez kilar.

        `None` = filtre yok, her girdi uygulanir: `BookStore` tek basina da
        kullanilabilir olmali (testler boyle kuruyor). Bos kume ise "hicbir
        sey" demektir, "hepsi" degil. Uretim yolu ve `scripts/verify_live.py`
        ikisi de suzgec gecirir - aksi halde iki tarafin `stale_drops`
        sayaclari ayni adi tasiyip farkli seyi olcerdi.

        Sicak yol oldugu icin kume ICERIDE kurulmaz; cagiran taraf parca
        basina bir kez kurup ayni nesneyi gecirir (bkz. `_shard_loop`).

        Taninmayan ya da bozuk mesajda hata firlatmaz: tek kotu mesaj
        arsiv dongusunu durdurmamali. Eskilik nedeniyle uygulanmayan bir
        guncellemede de token id doner: mesaj GELMISTIR.
        """
        if not isinstance(msg, dict):
            return []
        event = msg.get("event_type")
        if event == "book":
            return self._apply_book(msg, tokens)
        if event == "price_change":
            return self._apply_price_change(msg, tokens)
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

    def _apply_book(self, msg: dict, tokens=None) -> list[str]:
        token_id = msg.get("asset_id")
        if not isinstance(token_id, str) or not token_id:
            return []
        if tokens is not None and token_id not in tokens:
            # Bu baglantinin token'i degil. Sahibi olan parca kendi
            # snapshot'ini zaten aliyor: 75 saniyelik yakalamada gelen 1.123
            # snapshot'in HEPSI kendi parcasina geldi, sifiri yabanciya.
            return []
        book = self.books.get(token_id)
        if book is None:
            book = self.books[token_id] = OrderBook(token_id)
        book.apply_snapshot(msg)
        return [token_id]

    def _apply_price_change(self, msg: dict, tokens=None) -> list[str]:
        entries = msg.get("price_changes")
        if not isinstance(entries, list):
            return []
        ts_ms = _to_ms(msg.get("timestamp"))
        seen: list[str] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            token_id = entry.get("asset_id")
            if not isinstance(token_id, str) or not token_id:
                continue
            if tokens is not None and token_id not in tokens:
                # Baska parcanin token'i: o parca ayni girdiyi kendisi de
                # aliyor. Burada uygulamak isin yarisini bosa harcar ve
                # sahibinin esigi bu arada ilerlemisse girdiyi "bayat"
                # saydirir - olmayan bir ariza. Canlilik isareti de
                # verilmez: capraz kopyalarla doldurulan bir olcu, OLU
                # bir parcayi canli gosterirdi.
                continue
            # MESAJ GELDI: defter kurulabilsin ya da kurulmasin, bu
            # baglanti o token'dan veri aliyor demektir.
            if token_id not in seen:
                seen.append(token_id)
            book = self.books.get(token_id)
            if book is None:
                # Snapshot'i gelmemis token: yanlis defter yazmaktansa
                # yazma. Ama bu bir SESSIZLIK degil - yukarida canlilik
                # isareti zaten verildi.
                continue
            book.apply_price_change_entry(entry, ts_ms)
        return seen


def _decode(raw) -> list[dict]:
    """Ham frame'den dict mesajlari cikarir; bozuk frame'de bos liste."""
    try:
        message = json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    items = message if isinstance(message, list) else [message]
    return [item for item in items if isinstance(item, dict)]


def _close_code(exc: BaseException) -> int | None:
    """Kapanis kodu. `exc.code` 13.1'de deprecate edildi, `rcvd` okunur."""
    return getattr(getattr(exc, "rcvd", None), "code", None)


async def _run_shard(config, token_ids, on_message, should_run,
                     on_reset=None) -> None:
    """Parcayi calistirir; oldugu anda gorunur olmasini garanti eder.

    Hata `gather` sonrasinda degil, tam oldugu yerde loglanir: uretimde
    kardes parcalar sonsuza kadar calistigi icin `gather` hicbir zaman
    donmez ve gather sonrasi bir tarama, olen parcanin token'lari surec
    boyunca akmasa bile tek satir log uretmezdi. Istisna yine de yukari
    verilir; `stream` onu `return_exceptions` ile yalitir.
    """
    try:
        await _shard_loop(config, token_ids, on_message, should_run, on_reset)
    except asyncio.CancelledError:
        raise
    except BaseException:
        log.exception(
            "CLOB parcasi oldu, %d token artik akmiyor: %s",
            len(token_ids), token_ids,
        )
        raise


async def _shard_loop(config, token_ids, on_message, should_run,
                      on_reset=None) -> None:
    """Tek bir baglantiyi yonetir: abone ol, oku, kopunca geri cekilerek don."""
    subscription = json.dumps(build_subscription(token_ids))
    # Parca basina TEK kez kurulur: `on_message` saniyede ~900 kez cagriliyor,
    # her mesajda kume kurmak sicak yolda bos is olurdu.
    subscribed = frozenset(token_ids)
    backoff = _MIN_BACKOFF_S
    while should_run():
        opened_at = time.monotonic()
        try:
            async with websockets.connect(
                config.clob_ws_url, open_timeout=20, ping_interval=20
            ) as ws:
                # Defterler YENI baglantinin ilk snapshot'ina birakilir.
                # Sifirlanmazsa, snapshot'tan once ulasan `price_change`ler
                # KOPUS ONCESI deftere uygulanir; ortaya cikan melez defter
                # arsive taze bir degisiklik diye girer. Canlida ~1
                # snapshot/token/saniye geldigi icin kendini duzeltir, ama
                # snapshot'i kesilen bir token bozuk birlesimi suresiz
                # arsivlerdi.
                _notify_reset(on_reset, token_ids)
                await ws.send(subscription)
                opened_at = time.monotonic()
                log.info("CLOB baglandi: %d token", len(token_ids))
                while should_run():
                    raw = await ws.recv()
                    # Bu dongu agir is yapmaz; callback ucuz olmali.
                    for message in _decode(raw):
                        try:
                            on_message(message, subscribed)
                        except Exception:
                            # Tuketici arizasi (dolu disk, kapali DB kolu,
                            # bozuk satir) soket arizasi DEGIL. Disaridaki
                            # except'e birakilsaydi saglam bir soket kapatilip
                            # yeniden baglanilir, bu gidis-donuste bu 8
                            # token'in butun mesajlari kaybolurdu; ustelik
                            # deterministik bir callback hatasi sonsuz
                            # yeniden baglanma dongusune donerdi.
                            log.exception(
                                "mesaj tuketici hata verdi, mesaj atlandi: %s",
                                message.get("event_type"),
                            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            alive_s = time.monotonic() - opened_at
            if alive_s >= _STABLE_CONN_S:
                # "Veri geldi" olcut degil: 1013'te de once veri geliyor,
                # sunucu bir yigin mesaj basip sonra kapatiyor. Yalnizca bir
                # sure ayakta kalabilmis baglanti saglikli sayilir.
                backoff = _MIN_BACKOFF_S
            if _close_code(exc) == _SLOW_CONSUMER_CODE:
                # Sunucu "try again later" dedi; saniyede bir donmek ayni
                # duvara toslamak olurdu. Muhtemel neden: tek baglantida
                # cok token.
                backoff = max(backoff, _MAX_BACKOFF_S)
                log.error(
                    "CLOB 1013 slow consumer: bu baglantidaki %d token cok "
                    "olabilir (max_per_conn dusurulmeli), %.1fs sonra yeniden "
                    "denenecek", len(token_ids), backoff,
                )
            else:
                log.warning(
                    "CLOB koptu (%.1fs ayakta), %.1fs sonra yeniden denenecek",
                    alive_s, backoff, exc_info=True,
                )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _MAX_BACKOFF_S)


def _notify_reset(on_reset, token_ids) -> None:
    """Sifirlama kancasini cagirir; kanca patlarsa baglanti kurban edilmez."""
    if on_reset is None:
        return
    try:
        on_reset(list(token_ids))
    except Exception:
        log.exception("defter sifirlama kancasi hata verdi, baglanti suruyor")


async def stream(config, token_ids, on_message, should_run=lambda: True,
                 max_per_conn: int = 8, on_reset=None) -> None:
    """Token'lari parcalara bolup her parca icin ayri baglanti calistirir.

    Parcalar eszamanli calisir; tek baglantiya cok token yuklemek sunucunun
    `1013 slow consumer` ile baglantiyi kapatmasina yol aciyor (modul
    docstring'i).

    `on_message(msg, tokens)`: `tokens`, mesajin geldigi baglantinin abone
    oldugu token'larin dondurulmus kumesi. Tuketici bunu bilmek ZORUNDA:
    sunucu marketin butun girdilerini her aboneye yolluyor (modul
    docstring'i), yani "bu mesaj kimin icin" sorusunun cevabi mesajin
    kendisinde degil, geldigi baglantida.

    `on_reset(token_ids)`: bir baglanti (yeniden) kuruldugunda, abonelik
    gonderilmeden ONCE cagrilir. Tuketici o token'larin bellekteki defterini
    atmali; sebebi asagida, `_shard_loop` icinde.
    """
    shards = shard_tokens(token_ids, max_per_conn)
    if not shards:
        log.error("CLOB akisi icin token yok, baslatilmadi")
        return
    log.info("CLOB akisi: %d token, %d baglanti",
             sum(len(shard) for shard in shards), len(shards))
    # return_exceptions=True: bir parca beklenmedik bicimde cikarsa gather
    # hemen firlar ve kardes parcalar beklenmeyen ama calisan gorevler olarak
    # kalirdi. stream'i yeniden baslatan bir yonetici o zaman ayni token'lar
    # icin baglanti sayisini ikiye katlar - 1013'un ta kendisi. Tek tek
    # hatalar burada degil, olduklari anda `_run_shard` icinde loglanir.
    results = await asyncio.gather(
        *(_run_shard(config, shard, on_message, should_run, on_reset)
          for shard in shards),
        return_exceptions=True,
    )
    failed = sum(1 for result in results if isinstance(result, BaseException))
    # stream'in donmesi zaten Gorev 10'un supervizoru icin bir isarettir;
    # nasil bittigini tek satirda soyle.
    log.info("CLOB akisi bitti: %d parcanin %d tanesi hata ile dustu",
             len(shards), failed)
