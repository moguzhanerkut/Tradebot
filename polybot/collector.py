"""Toplayici orkestrator: 7/24 calisip veri kaybetmeden arsiv biriktiren surec.

Market kesfi, RTDS fiyat akisi ve CLOB emir defteri tek bir asenkron surecte
birlestirilip arsive yazilir. Bu fazda emir gonderilmez; tek amac boslugsuz
arsivlemektir, bu yuzden "sessizce hicbir sey toplamamak" cokmekten daha
kotudur ve her sessiz ariza yolu loga cikarilir.

Mimariyi belirleyen canli olcum (2026-09-10):

  - TEK marketin iki token'i 70 saniyede 17.665 mesaj uretti (~252 msg/sn).
    Her mesajda tam defter snapshot'i yazmak saniyede ~25.000 satir demekti.
    Bu yuzden `recv` callback'i ASLA arsive yazmaz; yalnizca bellekteki
    defteri gunceller. Arsivleme ayri ve sabit kadansli bir gorevde
    (varsayilan 1 Hz, `config.book_sample_hz`) yapilir.
  - Callback'ten kacan bir istisna bir yeniden baglanmaya ve o parcadaki tum
    mesajlarin kaybina mal olur; bu yuzden callback ucuz ve savunmacidir.
"""
import argparse
import asyncio
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from polybot.api import embed
from polybot.core.clock import utc_now
from polybot.core.config import Config, load_config
from polybot.core.types import Market, PriceTick
from polybot.feed import clob_ws, gamma, rtds
from polybot.feed.clob_ws import BookStore
from polybot.net.goodbyedpi import GoodbyeDPI
from polybot.net.guard import ConnectionGuard
from polybot.store.writer import Archive

log = logging.getLogger(__name__)

# Kesif turlari arasi bekleme. 5dk'lik marketler surekli yenileniyor.
DISCOVERY_INTERVAL_S = 60.0
# Tamponun diske indigi aralik. Toplayici arsivi `flush_every=0` ile acar
# (otomatik flush yok), yani diske yazma YALNIZCA burada ve ayri bir is
# parcaciginda olur. 2 saniye: 1 Hz'de ~3.400 satir/tur uretiliyor, yani her
# turda ~7.000 satirlik bir yazim - olculen ~123.000 satir/sn hizinda ~0,06
# saniye. Daha seyrek yazmak tamponu buyutur, daha sik yazmak kazanc
# saglamaz.
FLUSH_INTERVAL_S = 2.0
# Guard'in saglik denetim araligi. AÇIKÇA gecilir (bkz. _run_collector).
GUARD_INTERVAL_S = 15.0
# Token kumesi degismese bile supervizorun yeniden bakacagi ust sinir; olay
# sinyali kaybolursa abonelik sonsuza kadar bayat kalmasin.
SUPERVISOR_RECHECK_S = 30.0
# Marketin bitisinden sonra bu kadar sure daha izlenir (kapanis anindaki
# defter degerli), sonra token'lar birakilir. Birakilmazsa token sayisi
# saatler icinde yuzlere cikar ve her 8 token icin bir baglanti acilir.
MARKET_RETENTION_S = 120.0
# Baglanti bozuk oldugu icin atlanan kesif turu bu sayida birikince yeniden
# ERROR basilir. Tek bir gecis satiri yetmez: guard'in yoklama gorevi olur ya
# da DPI ayaga kalkmazsa kesif suresiz durur, marketler suresi dolup duser ve
# arsiv tamamen susar - bu projenin en kotu sonucu, sessizce hicbir sey
# toplamak.
HEALTH_SKIP_ALERT_EVERY = 5
# Ardisik sink arizasi bu sayida birikince ERROR ile yukseltilir. Her arizada
# traceback basmak (canlida ~6 tick/sn) kalici veri kaybini siradan log
# gurultusu gibi gosterirdi.
SINK_FAILURE_ALERT_EVERY = 50
GAMMA_PROBE_TIMEOUT_S = 20.0
DPI_EXE = Path("tools/goodbyedpi/x86_64/goodbyedpi.exe")


def _to_float(raw) -> float | None:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _trade_row(msg: dict) -> tuple | None:
    """`last_trade_price` mesajini `trades` satirina cevirir; bozuksa None.

    Alanlar canli yakalamada string geliyor (`"price": "0.999"`), zaman
    damgasi milisaniye epoch'u.
    """
    token_id = msg.get("asset_id")
    price = _to_float(msg.get("price"))
    size = _to_float(msg.get("size"))
    stamp = _to_float(msg.get("timestamp"))
    if not isinstance(token_id, str) or price is None or size is None:
        return None
    if stamp is None:
        return None
    try:
        ts = datetime.fromtimestamp(stamp / 1000.0, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        return None
    side = msg.get("side")
    return (ts, token_id, price, size,
            side if isinstance(side, str) else None,
            _to_float(msg.get("fee_rate_bps")))


class Collector:
    """Kesif + fiyat + defter akislarini arsive baglayan orkestrator."""

    def __init__(self, config: Config, archive: Archive, guard=None,
                 client=None) -> None:
        self.config = config
        self.archive = archive
        self.guard = guard
        self.client = client
        self.book_store = BookStore()
        # token -> en son ARSIVLENEN defter goruntusu (fiyat/boyut seviyeleri).
        # Degismemis defteri yeniden yazmamak icin (bkz. sample_books_once).
        self._sampled_state: dict[str, tuple] = {}
        self.tracked_tokens: set[str] = set()
        self.markets: dict[str, Market] = {}
        # Arka arkaya sifir market donen kesif turu sayisi (C3).
        self.empty_discovery_cycles = 0
        # Sink basina ardisik basarisiz arsiv yazimi sayisi (C4).
        self.sink_failures: dict[str, int] = {}
        self.clob_restarts = 0
        # None = guard'a hic bakilmadi; gecis loglari icin.
        self._connection_healthy: bool | None = None
        # Baglanti bozuk diye arka arkaya atlanan kesif turu sayisi.
        self.skipped_discovery_cycles = 0
        self._tokens_changed = asyncio.Event()

    # --- arsiv erisimi ---------------------------------------------------

    def _write(self, sink: str, fn, *args) -> bool:
        """Arsive yazar; ardisik arizalari SINK BASINA sayar ve esikte yukseltir.

        Kalici bir sink arizasi (dolu disk, kapali DB kolu) gelen HER kaydi
        kaybettirir. Her seferinde traceback basmak bunu siradan gurultuye
        cevirirdi; ilk ariza tam izle, sonrakiler seyreltilerek ve esikte
        sonucu adiyla anan bir ERROR ile loglanir.

        Sayac neden sink basina: `write_market` tamponsuz calisir, yani yalnizca
        o INSERT bozulursa tur basina bir ariza olusur; genel-ardisik bir sayac
        araya giren basarili bir fiyat yazimiyla sifirlanir ve C4 ERROR'u hic
        atesledigi olmazdi - geriye 60 saniyede bir traceback ve yaniltici bir
        "toparlandi" satiri kalirdi.
        """
        try:
            fn(*args)
        except Exception:
            count = self.sink_failures.get(sink, 0) + 1
            self.sink_failures[sink] = count
            if count >= SINK_FAILURE_ALERT_EVERY and count % SINK_FAILURE_ALERT_EVERY == 0:
                log.error(
                    "%s yazimi arka arkaya %d kez basarisiz: bu sure boyunca "
                    "gelen HER %s kaydi kalici olarak kayboldu. Toplayici "
                    "calisiyor gorunuyor ama bu veri arsive hic yazilmiyor "
                    "(dolu disk / kapali DB kolu?). Elle mudahale gerekli.",
                    sink, count, sink, exc_info=True,
                )
            elif count == 1:
                log.exception("arsive yazilamadi (%s), kayit dusuruldu", sink)
            return False
        previous = self.sink_failures.pop(sink, 0)
        if previous:
            log.warning(
                "%s yazimi toparlandi; %d yazim denemesi kaybedilmisti",
                sink, previous,
            )
        return True

    # --- kesif -----------------------------------------------------------

    def _set_tracked_tokens(self, tokens: set[str]) -> None:
        """Izlenen token kumesini YENIDEN BAGLAR (yerinde degistirmez).

        Supervizor kumeyi okurken kesif dongusu ayni nesneyi degistirseydi
        iterasyon sirasinda mutasyon riski olurdu; yeni nesne baglamak
        okuyucuya her zaman tutarli bir goruntu verir.
        """
        new = set(tokens)
        if new == self.tracked_tokens:
            return
        self.tracked_tokens = new
        self._tokens_changed.set()

    def _refresh_tracked_tokens(self) -> None:
        """Suresi dolmus marketleri birakir, token kumesini yeniden kurar."""
        cutoff = utc_now() - timedelta(seconds=MARKET_RETENTION_S)
        live = {slug: m for slug, m in self.markets.items() if m.range_end >= cutoff}
        dropped = len(self.markets) - len(live)
        if dropped:
            log.info("%d market suresi doldu, izlemeden cikarildi", dropped)
        self.markets = live
        tokens = {t for m in live.values() for t in (m.token_up, m.token_down) if t}
        self._set_tracked_tokens(tokens)

    async def run_discovery_once(self) -> list[Market]:
        """Bir kesif turu: marketleri arsivler ve izlenen token'lari gunceller.

        Suresi dolmus marketlerin birakilmasi `finally` icindedir: kesif
        istisna atarsa `_refresh_tracked_tokens` hic calismaz, biten marketler
        sonsuza kadar izlenir ve donmus defterleri taze zaman damgasiyla
        arsivlenmeye devam ederdi.
        """
        try:
            markets = await self._discover_and_store()
        finally:
            self._refresh_tracked_tokens()
        return markets

    async def _discover_and_store(self) -> list[Market]:
        markets = await gamma.discover(self.client, self.config)
        if not markets:
            # C3: gamma zaten varlik basina uyariyor; buradaki mesaj farkli ve
            # daha yuksek sesli: "sistem hicbir market gormuyor". Gorev 6
            # outcomes dogrulamasi beklenmedik etiketlerde (ornegin "Yes"/"No")
            # her marketi sessizce dusurur; bu sayac o arizanin tek isaretidir.
            self.empty_discovery_cycles += 1
            log.error(
                "kesif hicbir market dondurmedi (ardisik %d tur): muhtemel "
                "format degisikligi (slug semasi ya da outcomes etiketleri) "
                "veya Gamma erisilemiyor. Bu haliyle arsive hicbir defter ve "
                "hicbir market yazilmiyor.",
                self.empty_discovery_cycles,
            )
        else:
            if self.empty_discovery_cycles:
                log.info(
                    "kesif toparlandi: %d bos turdan sonra %d market",
                    self.empty_discovery_cycles, len(markets),
                )
            self.empty_discovery_cycles = 0
            # write_market yazma kilidini alir; ayri is parcaciginda suren bir
            # flush varken dongude cagrilsa dongu o sure boyunca beklerdi.
            await asyncio.to_thread(self._write_markets, markets)
            for m in markets:
                self.markets[m.slug] = m
        return markets

    def _connection_ok(self) -> bool:
        """Kesif turu calistirilsin mi. Atlanan turlari sayar ve bagirir.

        Yalnizca `is_healthy()` okunur: `trading_allowed` bu fazda anlamsizdir
        (islem yok). Guard yoksa kesif her zaman calisir.

        DIKKAT - burasi fail-open DEGIL: `ConnectionGuard.__init__`
        `_healthy = False` ile basliyor, yani ilk basarili yoklamaya kadar ve
        yoklama dongusu bozuk durumdayken olurse SONSUZA KADAR bu metot False
        doner. Kesif durunca canli marketler suresi dolup duser, izlenen token
        kalmaz ve arsive hicbir sey yazilmaz. Bu yuzden atlama gorunmez
        olamaz: tek bir gecis satiri degil, C3'teki sifir-market sayaciyla
        ayni desende, `HEALTH_SKIP_ALERT_EVERY` turda bir sonucu adiyla anan
        bir ERROR basilir.
        """
        if self.guard is None:
            return True
        healthy = bool(self.guard.is_healthy())
        if healthy != self._connection_healthy:
            self._connection_healthy = healthy
            if healthy:
                log.info(
                    "baglanti saglikli, kesif suruyor (atlanan tur: %d)",
                    self.skipped_discovery_cycles,
                )
            else:
                log.warning(
                    "baglanti bozuk (guard yoklamasi basarisiz): kesif "
                    "duraklatildi, olu link uzerinden Gamma dovulmeyecek"
                )
        if healthy:
            self.skipped_discovery_cycles = 0
            return True
        self.skipped_discovery_cycles += 1
        count = self.skipped_discovery_cycles
        if count % HEALTH_SKIP_ALERT_EVERY == 0:
            log.error(
                "baglanti %d turdur bozuk (~%.0f sn): hicbir market "
                "kesfedilmiyor, suresi dolan marketler izlemeden dusuyor ve "
                "ARSIVE HICBIR SEY YAZILMIYOR. Guard'in yoklama gorevi olmus "
                "ya da GoodbyeDPI ayaga kalkmamis olabilir; elle bakilmali.",
                count, count * DISCOVERY_INTERVAL_S,
            )
        return False

    def _write_markets(self, markets: list[Market]) -> None:
        """Market kayitlarini yazar. Ayri is parcaciginda calisir."""
        for m in markets:
            self._write("market", self.archive.write_market, m)

    async def _discovery_loop(self) -> None:
        """Periyodik kesif. Kesif hatasi toplayiciyi dusurmez."""
        while True:
            await asyncio.sleep(DISCOVERY_INTERVAL_S)
            try:
                # Saglik kontrolu de `try` icinde: bugun duz bir alan okumasi
                # ama disarida kalirsa ileride patlayan bir guard butun kesif
                # dongusunu sessizce oldururdu.
                if not self._connection_ok():
                    continue
                await self.run_discovery_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("kesif turu basarisiz, toplayici devam ediyor")

    # --- sicak yol: callback'ler -----------------------------------------

    def handle_price(self, tick: PriceTick) -> None:
        """RTDS tick'ini arsivler (tamponlu, ucuz)."""
        self._write("price", self.archive.write_price, tick)

    def handle_book_message(self, msg) -> None:
        """CLOB mesajini isler. ARSIVE DEFTER YAZMAZ.

        Bu callback saniyede yuzlerce kez cagriliyor; tek isi bellekteki
        defteri guncellemek. Defterler ayri bir gorevde sabit kadansta
        arsivlenir. Gerceklesen islemler (`last_trade_price`) defteri
        degistirmedigi icin nadirdir ve dogrudan arsivlenir.

        Istisna sizdirmaz: kacan bir istisna soketi kapatir ve o parcaya
        gelen butun mesajlar yeniden baglanma suresince kaybolur.
        """
        try:
            self.book_store.handle(msg)
            if isinstance(msg, dict) and msg.get("event_type") == "last_trade_price":
                row = _trade_row(msg)
                if row is None:
                    log.warning("bozuk last_trade_price atlandi: %s",
                                msg.get("asset_id"))
                else:
                    self._write("trade", self.archive.write_trade, *row)
        except Exception:
            log.exception("defter mesaji islenemedi, mesaj atlandi")

    # --- sabit kadansli defter ornekleme ---------------------------------

    def sample_books_once(self) -> int:
        """Izlenen her defterin o anki goruntusunu arsivler; yazilan defter sayisi.

        Bos defterler atlanir: henuz snapshot'i gelmemis bir token icin bos
        satir yazmak arsivde "defter bostu" ile "veri yoktu"yu birbirine
        karistirirdi.

        FAZ 2 OKUYUCUSU ICIN: bir token icin ardisik ornekleme anlarinda satir
        OLMAMASI "toplanmadi" degil "DEFTER DEGISMEDI" demektir; o araligin
        gecerli defteri, bosluktan onceki son satirdir.

        Suresi dolmus marketlerin defterleri bellekten dusurulur; olcut
        defterin canli bir markete ait olmasidir. Dusurulmezse donmus defter
        her turda TAZE bir zaman damgasiyla yazilir, yani bayat veri arsive
        canli veri diye girer - bu projede coken bir surecten daha kotudur.
        Temizligi "kume bos ise atla" diye sinirlamak (onceki hali) tam da C3
        senaryosunda - kesif kalici olarak sifir market donduren etiket
        degisikliginde - temizligi kapatirdi.
        """
        ts = utc_now()
        written = 0
        # Kumenin tek okumasi: kesif dongusu araya girip yeniden baglayabilir.
        tracked = self.tracked_tokens
        # Liste kopyasi: callback ayni dongude yeni defter ekleyebilir.
        for token_id, book in list(self.book_store.books.items()):
            if token_id not in tracked:
                self.book_store.books.pop(token_id, None)
                self._sampled_state.pop(token_id, None)
                continue
            if not book.bids and not book.asks:
                continue
            # Defter gercekten degisti mi? Olcut, en son ARSIVLENEN goruntuyle
            # birebir ayni olup olmadigi.
            #
            # Neden `seq` (kaynagin zaman damgasi) tek basina yetmiyor: iki
            # yonde de yaniltir. (1) Donmus defterde seq ilerlemez - canlida
            # 7 ardisik tur ayni defteri TAZE ts ile yazdi, ~24.000 bayat
            # satir; icerik karsilastirmasi bunu da yakalar. (2) Ayni
            # milisaniyeli guncellemeler UYGULANIR ama seq'i ilerletmez
            # (`OrderBook._accept_delta`), yani yalnizca seq'e bakan bir kural
            # GERCEK bir degisikligi sessizce atlardi - bayat veri yazmanin
            # oteki yonu, veri kaybi.
            snapshot = book.to_snapshot(ts)
            state = (
                tuple((lvl.price, lvl.size) for lvl in snapshot.bids),
                tuple((lvl.price, lvl.size) for lvl in snapshot.asks),
            )
            if self._sampled_state.get(token_id) == state:
                continue
            if self._write("book", self.archive.write_book, snapshot):
                self._sampled_state[token_id] = state
                written += 1
        return written

    async def _sample_books_loop(self) -> None:
        """`config.book_sample_hz` kadansiyla defterleri arsivler."""
        hz = self.config.book_sample_hz
        if not hz or hz <= 0:
            log.error("book_sample_hz gecersiz (%r), defter arsivlenmeyecek", hz)
            return
        period = 1.0 / hz
        log.info("defter ornekleme kadansi: %.3g Hz", hz)
        while True:
            await asyncio.sleep(period)
            try:
                self.sample_books_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("defter ornekleme turu basarisiz")

    # --- CLOB supervizoru -------------------------------------------------

    async def _clob_supervisor(self) -> None:
        """Token kumesi degistiginde CLOB akisini yeniden baslatir.

        Bu olmadan collector yalnizca acilistaki marketlere abone kalir;
        5dk'lik marketler surekli yenilendigi icin abonelik kisa surede
        olu marketlere isaret eder ve surec saglikli gorunurken arsiv bosalir.
        """
        task: asyncio.Task | None = None
        current: frozenset[str] = frozenset()
        try:
            while True:
                # Once temizle, sonra oku: arada gelen degisiklik kaybolmasin.
                self._tokens_changed.clear()
                wanted = frozenset(self.tracked_tokens)   # canli kumenin kopyasi
                # Gorev kendiliginden bitmis olabilir (butun parcalar hata ile
                # sonlandi). Fark edilmezse CLOB verisi bir daha hic gelmez ve
                # surec saglikli gorunmeye devam eder.
                died = task is not None and task.done()
                if wanted and (wanted != current or died):
                    if died:
                        log.error("CLOB akisi kendiliginden sonlandi, "
                                  "yeniden baslatiliyor")
                    task = await self._restart_clob(task, wanted)
                    current = wanted
                elif not wanted and current:
                    log.warning(
                        "izlenecek token kalmadi; mevcut CLOB aboneligi "
                        "korunuyor (kesif toparlanabilir)"
                    )
                try:
                    await asyncio.wait_for(self._tokens_changed.wait(),
                                           timeout=SUPERVISOR_RECHECK_S)
                except asyncio.TimeoutError:
                    pass
        finally:
            await _stop(task)

    async def _restart_clob(self, task, tokens: frozenset[str]):
        await _stop(task)
        self.clob_restarts += 1
        # sorted(...) hem deterministik hem de canli kumeden bagimsiz bir liste.
        token_ids = sorted(tokens)
        log.info("CLOB aboneligi yenileniyor: %d token (%d. kez)",
                 len(token_ids), self.clob_restarts)
        return asyncio.create_task(
            clob_ws.stream(self.config, token_ids, self.handle_book_message)
        )

    # --- tampon ------------------------------------------------------------

    async def _flush_loop(self) -> None:
        """Tamponu periyodik olarak diske indirir - AYRI BIR IS PARCACIGINDA.

        Olay dongusunde yapilinca butun surec yazim boyunca duruyordu. Canli
        kosumda gorulen belirtiler ag arizasi gibi gorunuyordu ama degildi:
        127.0.0.1'e `ConnectTimeout`, sifir market donduren kesif, guard'in
        "baglanti bozuldu" ERROR'u ve ~31 saniyede kopan CLOB keepalive'i.
        Hepsinin tek sebebi bloke olan dongudur. Yazim yolu artik ~500 kat
        hizli ama ucuz "bedava" demek degil: saniyede ~900 mesaj akarken
        milisaniyelerce durmak bile tuketiciyi yavaslatir ve sunucu yavas
        tuketiciyi `1013` ile atar.
        """
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_S)
            await asyncio.to_thread(self._write, "flush", self.archive.flush)

    # --- calistir ----------------------------------------------------------

    async def run(self) -> None:
        """Once bir kesif turu, sonra tum dongulerin eszamanli calismasi."""
        try:
            await self.run_discovery_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("ilk kesif turu basarisiz, dongulerle devam ediliyor")
        await asyncio.gather(
            self._discovery_loop(),
            self._flush_loop(),
            self._sample_books_loop(),
            self._clob_supervisor(),
            rtds.stream(self.config, self.config.assets, self.handle_price),
        )


async def _stop(task, label: str = "CLOB akisi") -> None:
    """Bir gorevi iptal edip bitmesini bekler.

    Iptal sessizce yutulur; gercek bir istisna yutulmaz, loglanir: sessizce
    olen bir akis "surec calisiyor ama arsiv bos" arizasinin ta kendisidir.
    `label` cagri yerine gore verilir - yanlis etiketli bir hata kaydi,
    hata kaydi olmamasindan daha yaniltici olurdu.
    """
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:
        log.exception("%s hata ile sonlandi", label)


# --- giris noktasi --------------------------------------------------------

def _make_client(config: Config) -> httpx.AsyncClient:
    """Kesif ve saglik yoklamasi icin ortak HTTP istemcisi.

    Tarayici User-Agent'i zorunlu: aksi halde Cloudflare 403 doner.
    """
    return httpx.AsyncClient(
        timeout=GAMMA_PROBE_TIMEOUT_S,
        headers={"User-Agent": config.user_agent},
    )


def _make_probe(client, config: Config):
    """Guard'in kullanacagi saglik yoklamasi: Gamma 200 donuyor mu."""

    async def probe() -> bool:
        resp = await client.get(
            config.gamma_url,
            headers={"User-Agent": config.user_agent},
            params={"limit": 1},
        )
        return resp.status_code == 200

    return probe


async def _run_collector(config: Config, archive, client, dpi) -> None:
    """Guard ve toplayiciyi birlikte calistirir."""
    # C1: interval_s ACIKCA gecilir. Guard'in tazelik toleransi bu degerden
    # turuyor (trading_allowed son basarili yoklamanin 2 * interval_s icinde
    # olmasini sart kosuyor); varsayilana guvenmek bu iliskiyi cagri yerinde
    # gorunmez kilardi.
    guard = ConnectionGuard(dpi, _make_probe(client, config),
                            interval_s=GUARD_INTERVAL_S)
    collector = Collector(config, archive, guard, client=client)

    # Arayuz sunucusu AYNI surecte, AYNI arsiv nesnesiyle. Ayri surec canli
    # arsivi okuyamaz: DuckDB dosya kilidi surec disi ve tekelcidir.
    # Ayri bir gorev olarak kosar ve gather'a KATILMAZ: gather'a girseydi
    # sunucunun kapanmasi toplayiciyi da bitirirdi.
    api_task = None
    if config.api_enabled:
        api_task = asyncio.create_task(
            embed.serve_guarded(archive, config.api_host, config.api_port),
            name="api",
        )
    try:
        await asyncio.gather(guard.run(), collector.run())
    finally:
        # Once sunucu durur, sonra (cagiran tarafta) arsiv kapanir; ters sirada
        # kapali bir baglantiya sorgu giderdi.
        await _stop(api_task, "arayuz sunucusu")


def _log_shutdown_wait() -> None:
    """C2: kapanisin neden asilabilecegini acikca soyler."""
    log.info(
        "kapanis: arsiv tamponu diske yaziliyor. Surec hemen sonlanmazsa "
        "GoodbyeDPI kurtarma thread'i hala calisiyor olabilir "
        "(asyncio.to_thread baslamis bir thread'i iptal edemez ve varsayilan "
        "executor'un thread'leri yorumlayici cikisinda join edilir); ekranda "
        "bir UAC promptu duruyor olabilir, cevaplayin."
    )


async def _amain(args: argparse.Namespace | None = None) -> None:
    config = load_config()
    if args is not None:
        config = _apply_args(config, args)
    dpi = GoodbyeDPI(DPI_EXE, config.goodbyedpi_mode)
    if not dpi.ensure_running():
        log.error("GoodbyeDPI calistigi dogrulanamadi; erisim engelli olabilir")
    # flush_every=0: sicak yolda otomatik flush YOK. Diske yazim yalnizca
    # `_flush_loop` icinde ve ayri bir is parcaciginda yapilir; 500 satirlik
    # esik, yazimi olay dongusunun ortasinda tetikliyordu.
    archive = Archive(config.data_dir, flush_every=0)
    try:
        async with _make_client(config) as client:
            await _run_collector(config, archive, client, dpi)
    except KeyboardInterrupt:
        log.info("Ctrl+C alindi, kapaniliyor")
    except asyncio.CancelledError:
        log.info("kapanis istendi (iptal), kapaniliyor")
    finally:
        # Arsivin kapanmasi her yolda garanti: tamponda bekleyen kayitlar
        # kaybolmamali.
        _log_shutdown_wait()
        archive.close()
        log.info("arsiv kapatildi")


def _parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="polybot.collector",
        description="Polymarket 5/15dk kripto marketlerini arsivler.",
    )
    parser.add_argument(
        "--api", action="store_true",
        help="Arayuz sunucusunu ayni surecte calistir (salt okunur pano). "
             "POLYBOT_API=1 ile de acilir.",
    )
    parser.add_argument("--api-host", default=None, help="Varsayilan 127.0.0.1")
    parser.add_argument("--api-port", type=int, default=None,
                        help="Varsayilan 8000")
    return parser.parse_args(argv)


def _apply_args(config: Config, args: argparse.Namespace) -> Config:
    """CLI bayraklari ayarlari ezer; verilmeyen alan ortamdan geleni korur."""
    return replace(
        config,
        api_enabled=config.api_enabled or args.api,
        api_host=args.api_host or config.api_host,
        api_port=args.api_port or config.api_port,
    )


def main(argv=None) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = _parse_args(argv)
    try:
        asyncio.run(_amain(args))
    except KeyboardInterrupt:
        # asyncio.run icindeki gorevler iptal edildikten sonra buraya duser.
        log.info("kapanis tamamlandi")


if __name__ == "__main__":
    main()
