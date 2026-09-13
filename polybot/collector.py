"""Toplayici orkestrator: 7/24 calisip veri kaybetmeden arsiv biriktiren surec.

Market kesfi, RTDS fiyat akisi, CLOB emir defteri VE market sonuclari tek bir
asenkron surecte birlestirilip arsive yazilir. Bu fazda emir gonderilmez; tek
amac boslugsuz arsivlemektir, bu yuzden "sessizce hicbir sey toplamamak"
cokmekten daha kotudur ve her sessiz ariza yolu loga cikarilir.

Sonuc toplama (`polybot.resolve`) buraya SONRADAN alindi ve sebebi olculdu:
elle kosturuldugu surece unutuluyordu ve unutuldugunda kanit kapisinin
kapsamasi sessizce cokuyordu (arsivde 1548 markete karsilik 76 sonuc).
Yan fayda: DuckDB yazma kolu surec disi ve tekelci oldugu icin ayri bir
surecten kosan `resolve`, toplayicinin DURDURULMASINI gerektiriyordu;
iceriden kosunca kilit zaten bu surecte.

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
import time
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
from polybot.feed.rtds import symbols_for
from polybot.net.goodbyedpi import GoodbyeDPI
from polybot.net.guard import ConnectionGuard
from polybot import resolve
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
# Baglanti bozuk oldugu icin atlanan SONUC TOPLAMA turu bu sayida
# birikince ERROR basilir. Kesif turundan AYRI bir sayi, cunku AYRI bir
# kadans: kesif 60 saniyede bir, sonuc toplama `resolve_interval_for`
# kadar (varsayilan 900 sn) bir kosar. Uc tur = ~45 dakika boyunca hic
# sonuc toplanmamis demektir ve o sure kapsamanin sessizce dustugu
# suredir.
RESOLVE_SKIP_ALERT_EVERY = 3
# Ardisik sink arizasi bu sayida birikince ERROR ile yukseltilir. Her arizada
# traceback basmak (canlida ~6 tick/sn) kalici veri kaybini siradan log
# gurultusu gibi gosterirdi.
SINK_FAILURE_ALERT_EVERY = 50
# Bir token bu kadar suredir hic mesaj getirmediyse "sessiz" sayilir ve
# /api/health ile panoda oyle gorunur. Olculen canli trafik 8 token'lik bir
# parcada ~900 mesaj/sn, yani ISLEM GOREN token basina ~113 mesaj/sn.
# Sessizlik tek basina ariza degildir - gelecek pencerelerin token'lari
# abonelikte bir snapshot gonderip susar - ama kismi toplamayi tam toplamadan
# ayirmanin tek yolu bu sayidir.
TOKEN_SILENCE_S = 30.0
# Bir PARCANIN butun token'lari bu kadar suredir sessizse abonelik yenilenir.
# `stream()`in `gather`i ancak BUTUN parcalar donunce doner, yani alti
# parcanin biri olmusken ya da 30 saniyelik `1013` geri cekilmesinde
# parkedilmisken `task.done()` False kalir ve supervizor hicbir sey gormez;
# o parcanin 8 token'i saatlerce susar ve forward-fill eden bir okuyucuya
# "defter degismedi" gibi gorunur. Esik geri cekilmenin (30 sn) uc katidir:
# normal bir yeniden baglanmayi kopartmadan olu parcayi yakalar.
#
# Olcut neden TOKEN degil PARCA (2026-09-11 canli kosumunda olculdu): 48
# token'in 8'i 90 saniye boyunca tek mesaj uretmedi ama ayni parcadaki
# kardesleri akiyordu. Sebep olu parca degil, HENUZ ISLEM GORMEYEN market:
# gelecek pencerelerin token'lari abonelikte bir snapshot gonderip susuyor -
# defterleri gercekten degismiyor, yani arsiv dogru. Token bazli bir kural
# bu yuzden 90 saniyede bir, sonsuza kadar yeniden baglanma uretirdi ve her
# yenileme ~10 saniyelik veriyi bosuna kopariyor. Bir parcanin TAMAMI
# susuyorsa ise aciklama tek: o baglanti calismiyor.
TOKEN_SILENCE_RESTART_S = 90.0
# Sessiz token listesinin loga ve /api/health'e cikan azami uzunlugu.
SILENT_TOKEN_SAMPLE = 8

# Bir SPOT sembolu bu kadar suredir tick getirmediyse fiyat beslemesi o
# sembol icin "sessiz" sayilir.
#
# NEDEN DEFTERINKINDEN AYRI BIR ESIK VE AYRI BIR SAYAC: iki besleme ayri
# soketlerden geliyor ve BAGIMSIZ oluyorlar. 2026-09-12 arsivinde
# olculdu: RTDS soketi acik kaldi ama veri yollamayi birakti - en uzun
# sessizlik 6.990 saniye, kosumun %30,4'u - ve defterler bu sure boyunca
# 0,8-2,7 saniye taze kaldi. Tek bir "besleme taze mi" sorusu vardi ve
# cevabini her zaman DEFTER veriyordu; yani iki durum tek duruma
# cokuyordu ve insanin gordugu sakin olandi. Kapsamanin en buyuk kalemi
# (316 tamamlanmis marketin 94'u: 54 `no_ticks`, 23 `no_strike`, 17
# `stale_spot`) tam da bu sessizlikten dustu.
#
# 30 saniye: RTDS canlida sembol basina ~1 Hz yayin yapiyor, yani 30
# saniye normal kadansin otuz kati. Jittere ya da tek bir yeniden
# baglanmaya takilmaz; gercek bir kesintiyi ilk yarim dakikasinda yakalar.
PRICE_SILENCE_S = 30.0

# ILK tick icin taninan acilis payi. Bundan sonra "henuz tick gelmedi"
# artik bir baslangic hali DEGIL, bir ARIZADIR.
#
# NEDEN SINIR GEREKIYOR (bulgu, 2026-09-12): `_price_seen` bos oldugu
# surece "sessiz sembol" listesi KOSULSUZ ve SONSUZA KADAR bos donuyordu.
# Yani RTDS URL'i yanlis yapilandirilmis ya da DNS ile engellenmis bir
# toplayici butun gun kosar, arsiv kilidini tutar, `/api/health` "0 sessiz"
# der, serit "4/4 sembol" gosterir - ve her market `no_ticks` ile duser.
# "Olculmedi" ile "saglikli" tek duruma cokuyordu ve gorunen sakin olandi.
#
# Sayi `rtds.SILENCE_TIMEOUT_S`ten TURETILIYOR, kopyalanmiyor: o sure
# akisin kendi watchdog'unun sabridir. O kadar zaman gectiyse soket ya
# hic kurulamamistir ya da kurulup susmus ve bir kez kopartilmistir;
# iki halde de "henuz" savunulabilir bir okuma degildir.
PRICE_STARTUP_GRACE_S = rtds.SILENCE_TIMEOUT_S

# `feed_status`in "taninan" kovalari. Tek yerde durur: sayimin ve logun
# "bu sebebi taniyor muyuz" sorusuna AYRI cevap vermesi, tam da bu
# dosyanin kovaladigi kusurun sekli olurdu.
# HIC KURULAMAMIS baglantinin sebepleri. Ayri tutuluyorlar cunku
# "soket hic acilmadi" ile "soket acildi sonra koptu/sustu" AYRI
# arizalar ve ayri cumleler gerektiriyor: ilkinde akisi suclamak
# YANLIS TESHISTIR (bkz. rtds.RESTART_CONNECT_TIMEOUT).
_CONNECT_REASONS = (rtds.RESTART_CONNECT_TIMEOUT, rtds.RESTART_CONNECT_ERROR)
_KNOWN_RESTART_REASONS = (
    rtds.RESTART_SILENCE, rtds.RESTART_ERROR) + _CONNECT_REASONS

# `feed_status`in YAYINLADIGI sema surumu.
#
# NEDEN VAR. Pano, kosan toplayicidan DAHA YENI olabilir - ve canlida
# tam olarak oyleydi: surec bu commit'lerden once baslatilmisti ve
# `rtds_restarts_silence`, `price_never_ticked`, `uptime_s` gibi
# anahtarlari hic yayinlamiyordu. Pano o alanlari `?? 0` ile okudugu icin
# "0 sessizlik · 0 hata" diye SAKIN GRI bir satir ciziyor, "spot akisi
# kesiliyor" dali hic atesleyemiyordu. YAYINLANMAMIS ALAN ile OLCULMUS
# SIFIR tek duruma cokmustu ve insanin gordugu sakin olandi.
#
# Alan adlarinin panoda kopyalanmis bir LISTESI yerine tek bir numara:
# liste, "bu alan panoda geciyor" diye tarayan
# `test_every_published_feed_status_field_is_read_by_a_surface` testini
# alani hicbir yerde GOSTERMEDEN gecirirdi.
#
# NE ZAMAN ARTIRILIR: panonun OKUDUGU bir alan eklenince ya da anlami
# degisince. Panodaki karsiligi `web/src/lib/feed.js`,
# `EXPECTED_STATUS_SCHEMA`; esitligi
# `test_the_dashboard_status_schema_matches_the_collectors` zorluyor.
STATUS_SCHEMA = 7
GAMMA_PROBE_TIMEOUT_S = 20.0
DPI_EXE = Path("tools/goodbyedpi/x86_64/goodbyedpi.exe")


def resolve_interval_for(config: Config) -> float:
    """Periyodik sonuc toplama turlari arasi bekleme - TURETILIR, uydurulmaz.

    UC OLCULMUS GERCEKTEN cikar:

      1. Marketler 5 ve 15 dakika ufuklu (`config.horizons`), yani market
         SURELI bir olaydir ve bitisleri o kadansta birikir.
      2. `resolve` bir marketi bitiminden `DEFAULT_BACKFILL_DELAY_S`
         (1800 sn) once HIC sormaz - UMA cozumu canlida bitisten ~1 dakika
         sonra geliyor, pay guvenli taraf.
      3. Bir turda sorulan slug sayisi (olculdu: ~1.500) periyottan
         BAGIMSIZ: yeniden kontrol penceresi 24 saat. Yani daha sik
         kosmak listeyi kisaltmaz, yalnizca ayni listeyi daha sik sorar.

    Buradan: periyot EN UZUN UFUK kadardir (900 sn). Bir periyotta en
    fazla bir market penceresi dolusu market sorulmadan birikir. Ust
    sinir `DEFAULT_BACKFILL_DELAY_S`: daha uzun bir periyotta tazeligi
    artik UMA payi degil BIZIM beklememiz belirlerdi - yani bir toplama
    araci, topladigi seyin en yavas parcasi olurdu.

    Ufuk listesi bosalirsa (kesif semasi degistiyse) periyot KAYBOLMAZ:
    sonuc toplama, kesif bozuldu diye durmamali - arsivdeki eski
    marketlerin sonuclari hala eksik olabilir.
    """
    override = config.resolve_interval_s
    if override:
        return float(override)
    horizons = [float(h) for h in (config.horizons or ())
                if isinstance(h, (int, float)) and h > 0]
    if not horizons:
        return float(resolve.DEFAULT_BACKFILL_DELAY_S)
    return min(max(horizons), float(resolve.DEFAULT_BACKFILL_DELAY_S))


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
        # `books` tamponunda gorulen son dusurme olayi sayisi. Artmissa
        # yukaridaki durum yalan soyluyor demektir (bkz. _forget_dropped_state).
        self._books_drops = 0
        # token -> o token'dan en son mesaj gelen an (monotonic). Parca basina
        # canlilik: 48 token'in 8'i sussa bile `max(ts)` taze kalir.
        self._token_seen: dict[str, float] = {}
        # CLOB aboneliginin en son acildigi an; hic mesaj gelmemis bir token'in
        # sessizligi buradan olculur (yeni abonelige zaman taninir).
        self._clob_started_at: float | None = None
        # sembol -> o sembolden en son tick geldigi an (monotonic).
        # DEFTER CANLILIGINDAN AYRI TUTULUYOR: iki besleme ayri soketler
        # ve biri olurken oteki akiyor (bkz. PRICE_SILENCE_S).
        self._price_seen: dict[str, float] = {}
        # O anda GERCEKTEN abone olunan token listesi (sirasiyla). Parca
        # sinirlari bundan turer; `tracked_tokens` arada degismis olabilir.
        self._clob_tokens: list[str] = []
        self.tracked_tokens: set[str] = set()
        self.markets: dict[str, Market] = {}
        # Arka arkaya sifir market donen kesif turu sayisi (C3).
        self.empty_discovery_cycles = 0
        # Sink basina ardisik basarisiz arsiv yazimi sayisi (C4).
        self.sink_failures: dict[str, int] = {}
        self.clob_restarts = 0
        # RTDS yeniden baglanmalari SEBEBE GORE ayri sayilir. Sessizlik
        # yeniden baglanmasi ("soket acik, yayin kesildi") ile baglanti
        # hatasi ("ag dustu") iki farkli ariza; tek sayaca toplansalardi
        # panonun gordugu sayi iki soruya birden cevap verirdi.
        self.rtds_restarts: dict[str, int] = {
            reason: 0 for reason in _KNOWN_RESTART_REASONS}
        # EN SON KESINTININ ANI (monotonic), hic yoksa None. Sayacin
        # kendisi kumulatif: "son bir saatte 40 kez" ile "9 saat once bir
        # kez" AYNI sayiyi uretir ve pano ikisine de SIMDIKI ZAMAN
        # cumlesi kuruyordu. Simdiki zaman cumlesi ancak simdiki zamana
        # ait bir olcuden kurulabilir.
        self._rtds_last_cut: float | None = None
        # EN SON "hic baglanamadim" ANI (monotonic). `_rtds_last_cut`tan
        # AYRI: kesinti "akiyordu, kesildi" demek; bu ise "akis hic
        # baslamadi". Ayni alana yazilsalardi pano DPI ile engellenmis
        # bir surece "yayin kesiliyor" derdi - tam da duzeltilen
        # yanlis teshisin panodaki hali.
        self._rtds_last_connect_fail: float | None = None
        # Abone olunmayan bir token'dan gelen `last_trade_price` sayisi.
        # Olcumde sifir; sifir kalmazsa varsayim degismis demektir.
        self.foreign_trades = 0
        # None = guard'a hic bakilmadi; gecis loglari icin.
        self._connection_healthy: bool | None = None
        # Baglanti bozuk diye arka arkaya atlanan kesif turu sayisi.
        self.skipped_discovery_cycles = 0
        self._tokens_changed = asyncio.Event()
        # --- periyodik sonuc toplama -------------------------------------
        # `polybot.resolve` ELLE kosturuluyordu ve unutuldugunda kapsama
        # SESSIZCE cokuyordu: olculdu, iki elle kosumdan once arsivde 1548
        # markete karsilik 76 sonuc vardi ve kanit kapisinin kapsamasi 296
        # markette `no_resolution` yuzunden dusuyordu. Tek belirtisi kapi
        # raporunun derinlerindeki bir sebep sayacaydi.
        self.resolve_interval_s = resolve_interval_for(config)
        # TUR SAYACLARI SEBEBE GORE AYRI. Tek sayac olsaydi "muhafiz
        # sagliksiz, atlandi", "kostu ve patladi" ve "kostu, kismen
        # basarisiz" ayni sayida toplanir ve insanin gordugu surum en
        # sakin olani olurdu.
        self.resolve_runs_ok = 0              # tur TAM kosdu
        self.resolve_runs_partial = 0         # kosdu ama parca/satir patladi
        self.resolve_runs_failed = 0          # tur ISTISNA ile dustu
        self.resolve_runs_skipped_guard = 0   # muhafiz sagliksiz: HIC denenmedi
        # Ardisik atlama - yalnizca ERROR kadansi icin (C3 deseni).
        self._resolve_skips = 0
        # EN SON TAMAMLANAN turun ani ve EN SON TAM KOSAN turun ani
        # (monotonic). AYRI: "kosuyor ama her turda patliyor" ile
        # "hic kosmuyor" ayni cumleyi kurmamali. Ikisi de None =
        # OLCULMEDI, 0 DEGIL.
        self._resolve_last_at: float | None = None
        self._resolve_last_ok_at: float | None = None
        # EN SON TAMAMLANAN turun sonucu; hic tamamlanmadiysa None.
        self._resolve_last: resolve.CollectResult | None = None
        self._resolve_last_alarms: list[str] | None = None
        # CATISMA KUMULATIF SAYILIR. Tur basina sayac bir sonraki temiz
        # turda 0'a doner ve yeniden kontrol penceresi (24 saat) dolunca
        # catisan market bir daha hic sorulmaz - oysa arsivdeki satir
        # hala upstream ile CELISIYOR olur. Bilesenin TEK "insan
        # harekete gecmeli" sinyali sessizce kaybolamaz.
        self.resolve_conflicts_total = 0
        # Toplayicinin ayaga kalktigi an. "Ilk tick henuz gelmedi"yi
        # SINIRLAMAK icin var (bkz. PRICE_STARTUP_GRACE_S): sinirsiz bir
        # "henuz", hic baslamamis bir beslemeyi sonsuza kadar saglikli
        # gosteriyordu.
        self._started_at = time.monotonic()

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
        """RTDS tick'ini arsivler (tamponlu, ucuz) ve CANLILIGI isaretler.

        Canlilik isareti arsivden okunamaz: `max(ts)` butun sembollerin
        MAX'idir, yani bir sembol tamamen sussa bile taze kalir - tokenlar
        icin `_token_seen`in var olma sebebinin aynisi. Isaret yazimdan
        ONCE konur: sink patlasa bile besleme KONUSMUSTUR ve "arsive
        yazamiyorum" ile "besleme sustu" ayri arizalardir.
        """
        self._price_seen[tick.symbol] = time.monotonic()
        self._write("price", self.archive.write_price, tick)

    def handle_rtds_restart(self, reason: str) -> None:
        """RTDS'in yeniden baglandigini SEBEBIYLE sayar.

        Bu sayac olmadan watchdog, hafiflettigi arizanin tek insan-okunur
        belirtisini de siliyordu: sunucu her 61 saniyede bir yayini kesse
        `price_silent_s` asla ~60 saniyeyi asmaz (her seferinde yeniden
        baglanildigi icin), `price_symbols_silent` 0 kalir, baslik
        "arsivliyor" der - ve arsiv tick'lerin buyuk kismini kaybeder.
        """
        known = reason in self.rtds_restarts
        if not known:
            # Bilinmeyen sebep SESSIZCE bir kovaya atilmaz: yeni bir
            # yeniden baglanma sebebi eklenip burasi guncellenmezse sayilar
            # dogru gorunurken bir ariza sinifi gorunmez olurdu. Kendi
            # kovasinda sayilir VE `rtds_restarts_by_reason` ile panoya cikar.
            self.rtds_restarts[reason] = 0
        self.rtds_restarts[reason] += 1
        if not known or reason not in _KNOWN_RESTART_REASONS:
            # HER KESINTI LOGLANIR, sebep basina bir kez DEGIL: eskiden
            # bu satir "sozlukte yok mu" dalinin icindeydi, yani ikinci
            # kesintiden itibaren susuyordu ve 40 kesinti tek satira
            # iniyordu. Log satiri sayisi ariza sayisini tutmali.
            log.error("RTDS yeniden baglanma sebebi taninmadi: %r (%d. kez)",
                      reason, self.rtds_restarts[reason])
        if reason == rtds.RESTART_SILENCE or reason not in _KNOWN_RESTART_REASONS:
            # KESINTI = sessizlik ya da taninmayan sebep. "Baglanti
            # hatasi" olagan bir ag olayidir, "hic kurulamadi" ise
            # KESINTI DEGIL: kesilmek icin once akmis olmak gerekir.
            # Ikisini bu alana yazmak, hic baglanamamis bir surece
            # "yayin kesiliyor" dedirtirdi.
            self._rtds_last_cut = time.monotonic()
        if reason in _CONNECT_REASONS:
            self._rtds_last_connect_fail = time.monotonic()
            log.warning(
                "RTDS soketi ACILAMADI (%s, %d. kez): akis hic baslamadi, "
                "bu sure boyunca arsive tick YAZILMADI. Sebep akista "
                "DEGIL baglantinin kendisinde (DPI/DNS/TLS?).",
                reason, self.rtds_restarts[reason])
        if reason == rtds.RESTART_SILENCE:
            log.warning(
                "RTDS sessizlikten yeniden baglandi (%d. kez): bu sure "
                "boyunca arsive tick YAZILMADI.",
                self.rtds_restarts[reason])

    # --- spot beslemesinin canliligi --------------------------------------

    def _silent_price_symbols(self, threshold_s: float) -> list[str]:
        """`threshold_s` saniyedir tick getirmemis spot sembolleri.

        Olcut beklenen sembollerin TAMAMI (`config.assets`), gelmis
        olanlar degil: hic tick gelmemis bir sembol, "sessiz" sayilmaya
        en cok aday olanidir ve yalnizca gorulmuslere bakan bir sayac onu
        hic gostermezdi. Ama ilk tick'ten ONCE, ACILIS PAYI BOYUNCA
        hicbir sey sessiz sayilmaz: yeni ayaga kalkmis bir toplayici,
        feed'i olmus bir toplayici gibi gorunmemeli.

        PAY BITINCE "henuz" BITER. Onceki hali `_price_seen` bos oldugu
        surece kosulsuz bos liste donuyordu, yani hic baslamamis bir
        besleme sonsuza kadar "0 sessiz sembol" olarak okunuyordu
        (bkz. PRICE_STARTUP_GRACE_S).
        """
        now = time.monotonic()
        expected = symbols_for(self.config.assets) or sorted(self._price_seen)
        if not self._price_seen:
            if now - self._started_at <= PRICE_STARTUP_GRACE_S:
                return []
            return list(expected)
        return [symbol for symbol in expected
                if now - self._price_seen.get(symbol, 0.0) > threshold_s]

    def _price_silent_s(self) -> float | None:
        """EN SON konusan sembolden bu yana gecen sure; hic yoksa `None`.

        `None` "olculmedi"dir, "az once konustu" (0.0) DEGIL - bu iki
        durumun tek sayiya cokmesi, hic baslamamis bir beslemeyi saglikli
        gosterirdi.
        """
        if not self._price_seen:
            return None
        return time.monotonic() - max(self._price_seen.values())

    def _price_silent_max_s(self) -> float | None:
        """EN SESSIZ beklenen sembolun yasi; hic tick yoksa `None`.

        `_price_silent_s` ile AYRI SORU: o "en son ne zaman tick geldi"yi
        cevaplar ve dort sembolden biri akarken 0'a yakin kalir. Serit
        ise o sayiyi "kac saniyedir sessiz" diye okutuyordu, yani
        "1/4 sembol - 0 sn sessiz" yazabiliyordu: sayi, etiketinin
        sordugu sorudan baskasini cevapliyordu.

        Hic konusmamis bir sembolun yasi SUREC BASLANGICINDAN olculur -
        bilinen en iyi alt sinir odur. `_price_seen`te olmadigi icin 0
        saymak, olu bir sembolu akiyor gibi okuturdu.
        """
        if not self._price_seen:
            return None
        now = time.monotonic()
        expected = symbols_for(self.config.assets) or sorted(self._price_seen)
        return max(now - self._price_seen.get(symbol, self._started_at)
                   for symbol in expected)

    def handle_book_message(self, msg, tokens=None) -> None:
        """CLOB mesajini isler. ARSIVE DEFTER YAZMAZ.

        Bu callback saniyede yuzlerce kez cagriliyor; tek isi bellekteki
        defteri guncellemek. Defterler ayri bir gorevde sabit kadansta
        arsivlenir. Gerceklesen islemler (`last_trade_price`) defteri
        degistirmedigi icin nadirdir ve dogrudan arsivlenir.

        `tokens`: mesajin geldigi baglantinin abone oldugu token kumesi
        (`clob_ws.stream` veriyor). Sunucu marketin butun girdilerini o
        marketin HERHANGI bir token'ina abone olan her baglantiya
        yolluyor, yani UP ve DOWN ayri parcalardaysa ayni girdi iki kez
        geliyor. Ikinci kopya defteri bozmaz ama iki seyi bozar: isin
        yarisini bosa harcar ve - onemlisi - `stale_drops` sayacini
        gercek bir arizayi gizleyecek kadar sisirir.

        CANLILIK olcusu de bu yuzden parcaya bagli: `_token_seen` capraz
        kopyalarla dolduruldugu surece OLU bir parcanin token'lari, es
        token'lari baska parcada aktigi icin CANLI gorunur ve
        `_silent_shards` alarmi hic atesleyemez.

        Istisna sizdirmaz: kacan bir istisna soketi kapatir ve o parcaya
        gelen butun mesajlar yeniden baglanma suresince kaybolur.
        """
        try:
            seen = self.book_store.handle(msg, tokens)
            # Token BASINA canlilik. Tek isaret `max(ts)` olsaydi (arsivdeki
            # son satir) 48 token'in 8'i tamamen sussa bile taze gorunurdu;
            # olu bir parca boylece hem supervizore hem panoya gorunmez olur.
            #
            # OLCUT "MESAJ GELDI MI": snapshot'i henuz gelmemis bir token
            # de isaret alir. "Defter kuruldu mu" ayri bir soru ve ayri
            # bir sayisi var (`books_open`).
            if seen:
                now = time.monotonic()
                for token_id in seen:
                    self._token_seen[token_id] = now
            if isinstance(msg, dict) and msg.get("event_type") == "last_trade_price":
                row = _trade_row(msg)
                if row is None:
                    log.warning("bozuk last_trade_price atlandi: %s",
                                msg.get("asset_id"))
                elif tokens is not None and row[1] not in tokens:
                    # Bu baglantinin token'i degil. 2026-09-11 olcumunde boyle
                    # bir sey HIC olmadi (505 trade'in 505'i kendi parcasina
                    # geldi; capraz yayin yalnizca `price_changes` dizisinde).
                    # Yine de yazilsaydi ayni islem arsive IKI KEZ girerdi:
                    # defter guncellemesi tekrara dayaniklidir (mutlak seviye),
                    # trade satiri degildir. Olcum degil varsayim oldugu icin
                    # sessiz gecilmez, bagirilir.
                    self.foreign_trades += 1
                    if self.foreign_trades == 1 or self.foreign_trades % 100 == 0:
                        log.warning(
                            "abone OLUNMAYAN token'dan last_trade_price geldi "
                            "(token=%s, toplam %d): sunucu artik islemleri de "
                            "capraz yayinliyor olabilir. Kayit atlandi - o "
                            "token'in kendi parcasi ayni islemi yazar; yazsaydik "
                            "arsivde ayni islem iki kez gorunurdu.",
                            row[1], self.foreign_trades,
                        )
                else:
                    # Trade defteri degistirmez, yani `handle` bu token'i
                    # "touched" saymaz; ama mesaj o token'dan GELDI, canlilik
                    # isaretidir.
                    self._token_seen[row[1]] = time.monotonic()
                    self._write("trade", self.archive.write_trade, *row)
        except Exception:
            log.exception("defter mesaji islenemedi, mesaj atlandi")

    # --- parca canliligi --------------------------------------------------

    def _silent_tokens(self, threshold_s: float) -> list[str]:
        """`threshold_s` saniyedir hic mesaj getirmemis izlenen token'lar.

        Hic mesaj gelmemis bir token icin olcut aboneligin acildigi andir:
        yeni acilmis bir abonelige ilk snapshot'lari gonderme suresi taninir.
        Abonelik hic acilmadiysa sessizlik diye bir sey yoktur.

        DIKKAT: tek bir token'in susmasi ariza DEGILDIR. Henuz islem gormeyen
        bir market (gelecek pencere) abonelikte bir snapshot gonderip susar;
        defteri gercekten degismiyordur, yani arsiv dogrudur. Ariza olcutu
        icin `_silent_shards`e bakin.
        """
        base = self._clob_started_at
        if base is None:
            return []
        now = time.monotonic()
        silent = []
        for token_id in sorted(self.tracked_tokens):
            # max(...): kopustan onceki bir mesaj yeni aboneligi canli
            # gostermemeli.
            seen = max(self._token_seen.get(token_id, base), base)
            if now - seen > threshold_s:
                silent.append(token_id)
        return silent

    def _silent_shards(self, threshold_s: float) -> list[list[str]]:
        """TAMAMI sessiz olan baglanti parcalari - yani olu baglantilar.

        Parca sinirlari `clob_ws.shard_tokens` ile hesaplanir, yani abonelik
        nasil bolunduyse oyle; olcut o an abone olunan liste, `tracked_tokens`
        degil.
        """
        base = self._clob_started_at
        if base is None or not self._clob_tokens:
            return []
        now = time.monotonic()
        silent = []
        for shard in clob_ws.shard_tokens(self._clob_tokens):
            if all(now - max(self._token_seen.get(t, base), base) > threshold_s
                   for t in shard):
                silent.append(shard)
        return silent

    # --- periyodik sonuc toplama -----------------------------------------

    def _resolve_connection_ok(self) -> bool:
        """Sonuc toplama turu kosturulsun mu. Atlanan turlari sayar ve bagirir.

        `_connection_ok`in KARDESI ama AYRI SAYAC: iki dongu ayri
        kadanslarda kosuyor ve "kesif atlandi" ile "sonuc toplama
        atlandi" ayri sonuclara cikiyor - biri yeni market goremiyor,
        oteki bitmis marketin sonucunu alamiyor. Tek sayaca toplansalardi
        sayi iki soruya birden cevap verirdi.

        Olcut `is_healthy()`, `trading_allowed` DEGIL: bu fazda islem
        yok ve kardes dongu de ayni yoklamayi okuyor. Iki dongunun
        "baglanti saglikli mi" sorusuna FARKLI cevap vermesi, tek basina
        bir sessizlik kaynagi olurdu.
        """
        if self.guard is None:
            return True
        if bool(self.guard.is_healthy()):
            if self._resolve_skips:
                log.info("baglanti saglikli, sonuc toplama suruyor "
                         "(atlanan tur: %d)", self._resolve_skips)
            self._resolve_skips = 0
            return True
        self.resolve_runs_skipped_guard += 1
        self._resolve_skips += 1
        if self._resolve_skips % RESOLVE_SKIP_ALERT_EVERY == 0:
            log.error(
                "SONUC TOPLANMIYOR: baglanti %d turdur bozuk (~%.0f sn), "
                "sonuc toplama turu HIC denenmedi. Bitmis marketlerin "
                "sonucu arsive girmiyor; kalibrasyonun tek referansi bu "
                "tablo ve kanit kapisinin kapsamasi bu sure boyunca "
                "sessizce dusuyor.",
                self._resolve_skips,
                self._resolve_skips * self.resolve_interval_s,
            )
        return False

    def _note_resolve_result(self, result) -> None:
        """Tamamlanan bir turun sonucunu kaydeder ve alarmlarini BAGIRIR.

        Elle kosan insan `python -m polybot.resolve`'un ekrana bastigi
        `*** CATISMA ***` satirini gorur; arka planda kosan turun
        ciktisini GOREN KIMSE YOKTUR. Bu yuzden kosullar `resolve`
        modulundeki TEK KOPYADAN (`alarm_reasons` / `rerun_reasons`)
        okunur ve burada yeniden yazilmaz: biri degistirilip oteki
        unutulsaydi otomasyon, elle kosumdan DAHA SESSIZ olurdu.
        """
        alarms = resolve.alarm_reasons(result)
        reruns = resolve.rerun_reasons(result)
        self._resolve_last_at = time.monotonic()
        self._resolve_last = result
        self._resolve_last_alarms = list(alarms)
        self.resolve_conflicts_total += result.conflicts
        if reruns:
            # TUR TAMAMLANDI AMA EKSIK. "Tam kosdu"dan ayri sayilir:
            # butun parcalari patlamis bir tur da `written == 0` doner ve
            # ayni kovaya girseydi pano "az once basariyla kosdu" derken
            # arsiv hicbir satir kazanmamis olurdu.
            self.resolve_runs_partial += 1
            log.warning(
                "sonuc turu EKSIK kaldi (%s): sorulan %d, kontrol "
                "EDILMEYEN %d. Bir sonraki tur tekrar soracak.",
                ", ".join(reruns), result.requested, result.unprocessed)
        else:
            self.resolve_runs_ok += 1
            self._resolve_last_ok_at = self._resolve_last_at
        if result.conflicts:
            # Bilesendeki TEK "insan gercekten harekete gecmeli" sinyali;
            # en sessizi olamaz.
            log.error(
                "SONUC CATISMASI: %d market icin arsivdeki sonuc upstream "
                "ile CELISIYOR (bu turda), surec omrunde toplam %d. "
                "Arsivdeki satirlar KORUNDU. Kalibrasyonun tek referansi "
                "bu tablo; hangisinin dogru olduguna INSAN karar vermeli.",
                result.conflicts, self.resolve_conflicts_total)
        other = [r for r in alarms if r != resolve.ALARM_CONFLICT]
        if other:
            log.error(
                "sonuc turu ALARM uretti: %s - sorulan %d market icin "
                "arsive yeni sonuc girmiyor olabilir (Gamma semasi "
                "degismis?). Tekrar kosmak GECMEZ, insan bakmali.",
                ", ".join(other), result.requested)
        log.info(
            "sonuc turu: sorulan %d, yeni %d, dogrulanan %d, catisan %d, "
            "sonucu eksik bekleyen market %d",
            result.requested, result.written, result.unchanged,
            result.conflicts, result.pending_markets)

    async def run_resolve_once(self):
        """Bir sonuc toplama turu. ISTISNA SIZDIRMAZ, DONGUYU BLOKLAMAZ.

        Arsiv TOPLAYICININ KENDI nesnesidir - yeniden acilmaz: DuckDB
        yazma kolu surec disi ve tekelci, yani ikinci bir `Archive`
        zaten acilamazdi. `polybot.resolve` CLI'i toplayici DURUKKEN
        kosmak zorundaydi tam da bu yuzden; iceriden kosunca kilit
        sorunu ortadan kalkar.

        `call=asyncio.to_thread`: DuckDB yazimi ve `markets` taramasi
        BLOKLAR. Olay dongusunde kossalardi 1 Hz defter ornekleme ve
        saniyede ~900 mesajlik CLOB tuketimi tur boyunca dururdu -
        sunucu yavas tuketiciyi `1013` ile atiyor.
        """
        try:
            if not self._resolve_connection_ok():
                return None
            result = await resolve.backfill(
                self.archive, self.config, client=self.client,
                call=asyncio.to_thread)
            # KAYIT DA `try` ICINDE. Disarida kalsaydi buradan kacan bir
            # istisna turu HICBIR kovaya dusurmezdi: ne `runs_ok` ne
            # `runs_failed` artar, dongunun disardaki `except`i onu
            # yalnizca loglardi ve pano "hic tur olmadi" derdi.
            self._note_resolve_result(result)
            return result
        except asyncio.CancelledError:
            raise
        except Exception:
            self.resolve_runs_failed += 1
            log.exception(
                "sonuc toplama turu BASARISIZ (%d. kez): bu turda arsive "
                "HICBIR sonuc yazilmadi ya da sonuc kaydedilemedi.",
                self.resolve_runs_failed)
            return None

    async def _resolve_loop(self) -> None:
        """Periyodik sonuc toplama. Tur hatasi toplayiciyi dusurmez.

        ONCE BEKLER, sonra kosar - `_discovery_loop` ile ayni desen. Acilista
        kosmak cazip ama muhafiz o an HENUZ sagliksiz (`ConnectionGuard`
        `_healthy = False` ile basliyor ve ilk yoklamayi yeni yapiyor),
        yani ilk tur atlanmis sayilir ve sayaca sahte bir atlama yazardi.
        """
        while True:
            await asyncio.sleep(self.resolve_interval_s)
            try:
                await self.run_resolve_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("sonuc toplama turu basarisiz, toplayici "
                              "devam ediyor")

    def _resolve_status(self) -> dict:
        """Sonuc toplamanin panoya cikan hali.

        HER ALAN AYRI BIR SORU. `None` her yerde OLCULMEDI demek, 0
        DEGIL: "hic kosmadi" ile "kosdu, yeni sonuc yok" ayni sayilarla
        anlatilamaz - olculen iki elle kosum tam da bu ayrimi
        gerektiriyordu (1416 yeni; sonra 48 yeni + 1456 dogrulanmis).
        """
        now = time.monotonic()
        last = self._resolve_last
        return {
            # Panonun "kac turdur kosmuyor" esigini TURETTIGI sayi.
            "resolve_interval_s": self.resolve_interval_s,
            "resolve_runs_ok": self.resolve_runs_ok,
            "resolve_runs_partial": self.resolve_runs_partial,
            "resolve_runs_failed": self.resolve_runs_failed,
            "resolve_runs_skipped_guard": self.resolve_runs_skipped_guard,
            # TAZELIK, SAYIDAN AYRI: kumulatif bir sayac "su an kosuyor
            # mu" sorusuna cevap veremez. Iki yas da ayri: biri "tur
            # tamamlandi mi", oteki "TAM kosdu mu".
            "resolve_last_age_s": (
                None if self._resolve_last_at is None
                else now - self._resolve_last_at),
            "resolve_last_ok_age_s": (
                None if self._resolve_last_ok_at is None
                else now - self._resolve_last_ok_at),
            # SON TURUN SONUCU. `requested` olmasaydi "0 yeni sonuc"
            # cumlesi, 1.500 market kontrol edilen saglikli bir turda da
            # kurulurdu.
            "resolve_last_requested": None if last is None else last.requested,
            "resolve_last_written": None if last is None else last.written,
            "resolve_last_unchanged": None if last is None else last.unchanged,
            "resolve_last_conflicts": None if last is None else last.conflicts,
            # Ag arizasi ile arsiv arizasi AYRI: biri beklemeyi, oteki
            # diske bakmayi gerektirir.
            "resolve_last_failed_batches": (
                None if last is None else last.failed_batches),
            "resolve_last_failed_writes": (
                None if last is None else last.failed_writes),
            # CLI'in ekrana bastigi alarmlarin SEBEP KODLARI (tek kopya:
            # `resolve.alarm_reasons`). Arka planda kosan turun ciktisini
            # kimse gormedigi icin panoya cikar.
            "resolve_last_alarms": self._resolve_last_alarms,
            "resolve_conflicts_total": self.resolve_conflicts_total,
            # KAPSAMANIN ONCU GOSTERGESI: sonucu OLMASI GEREKEN ama
            # olmayan market. Kanit kapisinda ayni gercek `no_resolution`
            # sebep sayacinin derinlerinde, yani kapsama DUSTUKTEN sonra
            # gorunuyor.
            "resolve_pending_markets": (
                None if last is None else last.pending_markets),
        }

    def _twap_window_sources(self) -> tuple[int, int, dict[str, int]]:
        """Izlenen marketlerin penceresi OLCULDU MU, VARSAYILDI MI.

        Bugun tamamen gorunmez olan sey: `twap_window_s` iki bambaska
        gercekligi tek alanda tasiyor - marketin KENDI yayinladigi
        pencere ile `clock.twap_window_for` sabit tablosundan gelen
        VARSAYIM. Ayrimi `twap_lookback_s` (None => varsayim) tasiyor ve
        HICBIR YERDE okunmuyordu.

        Varsayim orani yukselirse -Gamma `cryptoMarketConfig` yayinlamayi
        birakirsa ya da alani yeniden adlandirirsa- her market sessizce
        W=60 ile fiyatlanir, kapsama %100 kalir ve kanit kapisinin
        Brier'i YANLIS fiyatlar uzerinde olculur. Bu sayilar o orani
        gorunur kilar.
        """
        measured = assumed = 0
        by_reason: dict[str, int] = {}
        for market in self.markets.values():
            if market.twap_lookback_s is not None:
                measured += 1
                continue
            assumed += 1
            # Sebep kaydedilmemisse (arsivden kurulmus bir Market)
            # "olculmedi" denir; sessizce bilinen bir kovaya atilmaz.
            reason = market.twap_window_reason or "unrecorded"
            by_reason[reason] = by_reason.get(reason, 0) + 1
        return measured, assumed, dict(sorted(by_reason.items()))

    def _tokens_without_book(self, threshold_s: float) -> list[str]:
        """Abone olunan ama DEFTERI HIC KURULMAMIS token'lar.

        BU OLCU, BU DALGANIN KENDI DUZELTMESININ ACTIGI BOSLUGU KAPATIR.
        M6'dan once `_apply_price_change` snapshot'i gelmemis bir token'i
        canlilik listesine koymuyordu; o token "sessiz" sayiliyor,
        parcasi olu ilan ediliyor ve pano `parca_sessiz` ile
        BAGIRIYORDU - yanlis sebeple ama bagirarak. M6 olcutu "mesaj
        geldi mi"ye cevirince o yanlis alarm sustu ve yerine HICBIR
        alarm gelmedi: mesajlari akan ama snapshot'i hic gelmeyen bir
        token artik CANLI gorunur, oysa `sample_books_once` onun icin
        yazacak hicbir defter bulamaz. Yani duzeltme, insanin gordugu
        surumu SAKINLESTIRMIS olurdu.

        Olcut abonelik acilisindan gecen suredir, token basina degil:
        `_restart_clob` butun defterleri birden dusuruyor (olculdu:
        100,9 dakikada 42 yenileme, 10-11 saniyelik bosluklar) ve yeni
        snapshot'lara zaman tanimak gerekiyor. Pay bitince "henuz" biter.
        """
        base = self._clob_started_at
        if base is None or not self._clob_tokens:
            return []
        if time.monotonic() - base <= threshold_s:
            return []
        return [t for t in self._clob_tokens if t not in self.book_store.books]

    def feed_status(self) -> dict:
        """Panonun ve `/api/health`in gordugu toplayici durumu.

        Arsiv sayaclari tek basina yalan soyleyebiliyor: `last_book_ts`
        butun token'larin MAX'i oldugu icin 48 token'in 8'i tamamen sussa
        bile baslik yesil kalir. Kismi toplama tam toplamadan ayirt
        edilebilmeli. `dropped_rows` da buradan gecer: KALICI kaybi raporlayan
        tek yuzey oydu ve hicbir yerden okunmuyordu.
        """
        silent = self._silent_tokens(TOKEN_SILENCE_S)
        silent_shards = self._silent_shards(TOKEN_SILENCE_S)
        silent_symbols = self._silent_price_symbols(PRICE_SILENCE_S)
        dropped = self.archive.dropped_rows() if hasattr(
            self.archive, "dropped_rows") else {}
        tracked = len(self.tracked_tokens)
        twap_measured, twap_assumed, twap_by_reason = self._twap_window_sources()
        return {
            # ILK ALAN BILEREK: panonun geri kalan her alani dogru
            # OKUYABILDIGINI dogrulamasinin tek yolu (bkz. STATUS_SCHEMA).
            "status_schema": STATUS_SCHEMA,
            "tokens_tracked": tracked,
            "tokens_live": tracked - len(silent),
            # Sessiz token tek basina ariza degil (islem gormeyen market);
            # sessiz PARCA arizadir: o baglanti calismiyor demektir.
            "tokens_silent": len(silent),
            "silent_tokens": silent[:SILENT_TOKEN_SAMPLE],
            "shards_tracked": len(clob_ws.shard_tokens(self._clob_tokens)),
            "shards_silent": len(silent_shards),
            "silence_threshold_s": TOKEN_SILENCE_S,
            # SPOT BESLEMESI AYRI. Defter sayaclari taze dururken bu
            # alanlar sessizligi gosterir; birlestirilselerdi cevap her
            # zaman defterin cevabi olurdu (bkz. PRICE_SILENCE_S).
            "price_symbols_tracked": len(symbols_for(self.config.assets)),
            "price_symbols_silent": len(silent_symbols),
            "silent_price_symbols": silent_symbols[:SILENT_TOKEN_SAMPLE],
            # `None` = hic tick gelmedi (olculmedi), 0.0 = az once geldi.
            # IKI AYRI SORU, IKI AYRI SAYI: `price_silent_s` EN TAZE
            # sembolun yasi ("besleme en son ne zaman konustu"),
            # `price_silent_max_s` EN SESSIZ sembolunki ("en uzun
            # susan kac saniyedir susuyor"). Tek sayiyla gosterilirse
            # "1/4 sembol - 0 sn sessiz" gibi kendi kendini yalanlayan
            # bir satir cikiyordu.
            "price_silent_s": self._price_silent_s(),
            "price_silent_max_s": self._price_silent_max_s(),
            "price_silence_threshold_s": PRICE_SILENCE_S,
            # `price_silent_s` null'inin IKI okumasi vardi: "daha yeni
            # basladik" ve "bu besleme hic konusmadi". Ayrimi bu iki alan
            # tasiyor; null'in kendisi tasiyamaz.
            "price_never_ticked": not self._price_seen,
            "price_startup_grace_s": PRICE_STARTUP_GRACE_S,
            "uptime_s": time.monotonic() - self._started_at,
            # DONMUS DEFTER. Reddedilen her delta, arsivde
            # "defter degismedi"den ayirt EDILEMEYEN bir bosluk uretir
            # (store/schema.py, `books` notundaki DORDUNCU sebep).
            # Eskiden yalnizca 1. ve her 100. olayda loglaniyor,
            # hicbir yuzeye cikmiyordu.
            "book_stale_drops": self.book_store.stale_drops(),
            # KAC TOKEN ICIN DEFTER KURULDU. `tokens_live` "mesaj
            # geliyor mu" sorusunun cevabi; bu, "arsivlenecek bir defter
            # var mi" sorusununki. Ikisi ayri: snapshot'i kesilmis bir
            # token mesajlarini almaya devam eder (canli gorunur) ama
            # `sample_books_once` onun icin yazacak hicbir sey bulamaz.
            "books_open": len(self.book_store.books),
            # ...ve bunun ALARM SEKLI. `books_open` surekli bir olcu
            # (yenilemeden hemen sonra dogal olarak duser); bu ise
            # acilis payini gecmis, yani ARTIK SAVUNULAMAZ hali sayar:
            # mesajlari akan ama defteri hic kurulmamis token icin
            # arsive tek satir yazilmaz.
            "tokens_without_book": len(
                self._tokens_without_book(TOKEN_SILENCE_S)),
            "clob_streaming": self._clob_started_at is not None,
            "clob_restarts": self.clob_restarts,
            # SPOT AKISININ KESINTILERI. `price_silent_s` bunlari
            # GOSTEREMEZ: watchdog her kesintide yeniden bagladigi icin
            # olculen sessizlik hicbir zaman esigi asmaz.
            "rtds_restarts_silence": self.rtds_restarts.get(
                rtds.RESTART_SILENCE, 0),
            "rtds_restarts_error": self.rtds_restarts.get(
                rtds.RESTART_ERROR, 0),
            # HIC KURULAMAMIS BAGLANTI. Ustteki iki sayacin ikisi de
            # "soket acildi" varsayiyor; bunlar acilmadigini sayiyor ve
            # AYRI tutuluyorlar: acilis el sikismasi asimi (kara delik,
            # paket yutuluyor - DPI'nin klasik imzasi) ile reddedilmis
            # baglanti (DNS/TLS/refused) ayri teshisler.
            "rtds_restarts_connect_timeout": self.rtds_restarts.get(
                rtds.RESTART_CONNECT_TIMEOUT, 0),
            "rtds_restarts_connect_error": self.rtds_restarts.get(
                rtds.RESTART_CONNECT_ERROR, 0),
            # Her basarisiz deneme EN AZ bu kadar suruyor; panonun kaybi
            # sure cinsinden yazabilmesi icin burada (sessizlik esiginin
            # yanindaki `rtds_silence_threshold_s` ile ayni gerekce).
            "rtds_connect_timeout_s": rtds.OPEN_TIMEOUT_S,
            # Taninmayan sebeplerin TOPLAMI. Iki bilinen kovanin disinda
            # kalan her sey buraya dusuyor: aksi halde yeni bir yeniden
            # baglanma sebebi eklendiginde pano iki sifir gosterirdi.
            "rtds_restarts_other": sum(
                n for reason, n in self.rtds_restarts.items()
                if reason not in _KNOWN_RESTART_REASONS),
            # ...ve KIRILIMIN KENDISI. Toplam tek basina "uc ayri ariza
            # birer kez mi, tek ariza uc kez mi" sorusunu cevaplayamaz;
            # kirilim zaten bellekte duruyordu ve yalnizca yayinlanmiyordu.
            # YALNIZCA taninmayanlar: bilinen ikisinin ADI panoya
            # gecseydi, iki dilde kopyalanmis ve hicbir seyin zorlamadigi
            # bir sabit daha olurdu.
            "rtds_restarts_other_by_reason": {
                reason: n for reason, n in sorted(self.rtds_restarts.items())
                if reason not in _KNOWN_RESTART_REASONS},
            # Her sessizlik-yeniden-baglanmasi EN AZ bu kadar sessizlik
            # demek; panonun kaybi sure cinsinden yazabilmesi icin burada.
            "rtds_silence_threshold_s": rtds.SILENCE_TIMEOUT_S,
            # SAYACIN YANINDAKI TAZELIK. Yukaridaki sayaclar surec omru
            # boyunca artar; bu alan olmadan pano dunku tek bir olayi
            # "akis kesiliyor" diye SIMDIKI ZAMANDA anlatir.
            "last_rtds_cut_age_s": (
                None if self._rtds_last_cut is None
                else time.monotonic() - self._rtds_last_cut),
            # Ayni gerekce, AYRI olay: "en son ne zaman baglanamadik".
            # Kumulatif sayac tek basina SIMDIKI ZAMAN cumlesi kuramaz.
            "last_rtds_connect_fail_age_s": (
                None if self._rtds_last_connect_fail is None
                else time.monotonic() - self._rtds_last_connect_fail),
            "dropped_rows": dict(dropped),
            "dropped_total": sum(dropped.values()),
            "sink_failures": dict(self.sink_failures),
            # PENCERE OLCULDU MU, VARSAYILDI MI. Ayni sayi iki soruya
            # cevap veremez: `twap_window_s` her markette dolu, ama
            # yarisi marketin kendi konfigurasyonundan yarisi sabit
            # tablodan geliyor olabilir ve bunu soyleyen hicbir yuzey
            # yoktu (bkz. _twap_window_sources).
            "twap_window_measured": twap_measured,
            "twap_window_assumed": twap_assumed,
            # ...ve NEDEN varsayildigi. Toplam tek basina "konfig hic
            # gelmiyor" ile "alan yeniden adlandirilmis"i ayirt edemez;
            # ikincisi sema degisikligidir ve acil.
            "twap_window_assumed_by_reason": twap_by_reason,
            "empty_discovery_cycles": self.empty_discovery_cycles,
            "skipped_discovery_cycles": self.skipped_discovery_cycles,
            # SONUC TOPLAMA. Arsiv sayaclari bunu HIC gosteremez: sonuc
            # tablosu dolu da olsa bos da olsa `last_book_ts` taze kalir
            # ve baslik "arsivliyor" der - kapsama ise sessizce coker.
            **self._resolve_status(),
        }

    def reset_books(self, token_ids) -> None:
        """Verilen token'larin bellekteki defterlerini ve dedup durumunu atar.

        Yeniden baglanmada cagrilir. Sifirlanmazsa yeni `book` snapshot'i
        gelmeden once ulasan `price_change`ler KOPUS ONCESI defterin uzerine
        uygulanir ve ortaya cikan melez defter TAZE bir degisiklik gibi
        arsivlenir. Canlida ~1 snapshot/token/saniye geldigi icin bu kendini
        duzeltir, ama snapshot'i kesilen bir token bozuk birlesimi suresiz
        arsivler.
        """
        for token_id in list(token_ids or ()):
            # `forget`, `books.pop` DEGIL: defterin `stale_drops` sayaci
            # defterle birlikte silinmemeli (bkz. BookStore.forget).
            self.book_store.forget(token_id)
            self._sampled_state.pop(token_id, None)

    # --- sabit kadansli defter ornekleme ---------------------------------

    def sample_books_once(self) -> int:
        """Izlenen her defterin o anki goruntusunu arsivler; yazilan defter sayisi.

        Bos defterler atlanir: henuz snapshot'i gelmemis bir token icin bos
        satir yazmak arsivde "defter bostu" ile "veri yoktu"yu birbirine
        karistirirdi.

        FAZ 2 OKUYUCUSU ICIN: bir token icin ardisik ornekleme anlarinda satir
        OLMAMASI cogu zaman "toplanmadi" degil "DEFTER DEGISMEDI" demektir; o
        araligin gecerli defteri, bosluktan onceki son satirdir. AMA TEK
        ACIKLAMA BU DEGIL: olu bir baglanti parcasi (90 sn'ye kadar) ve her
        abonelik yenilemesi (`reset_books`, olculen ~10-11 sn, butun
        token'lar birden) de tipatip ayni bosluga benzer. Uc sebebin tam
        listesi ve olculen sayilar: polybot/store/schema.py, `books` notu.

        Suresi dolmus marketlerin defterleri bellekten dusurulur; olcut
        defterin canli bir markete ait olmasidir. Dusurulmezse donmus defter
        her turda TAZE bir zaman damgasiyla yazilir, yani bayat veri arsive
        canli veri diye girer - bu projede coken bir surecten daha kotudur.
        Temizligi "kume bos ise atla" diye sinirlamak (onceki hali) tam da C3
        senaryosunda - kesif kalici olarak sifir market donduren etiket
        degisikliginde - temizligi kapatirdi.
        """
        self._forget_dropped_state()
        ts = utc_now()
        written = 0
        # Kumenin tek okumasi: kesif dongusu araya girip yeniden baglayabilir.
        tracked = self.tracked_tokens
        # Liste kopyasi: callback ayni dongude yeni defter ekleyebilir.
        for token_id, book in list(self.book_store.books.items()):
            if token_id not in tracked:
                self.book_store.forget(token_id)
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
        # Bu turun KENDI yazimlari tamponu sinira dayayip satir dusurmus
        # olabilir; o zaman yukarida kurulan durumun bir kismi da yalandir.
        self._forget_dropped_state()
        return written

    def _forget_dropped_state(self) -> bool:
        """Tampondan satir dusurulduyse "defter degismedi" durumunu sifirlar.

        `_write` True donmesi "arsivlendi" DEGIL "tamponlandi" demektir. Sink
        coktugunde tampon `MAX_BUFFERED_ROWS`a dayanir ve `Archive._trim` en
        eski satirlari KALICI olarak siler; `_sampled_state` ise hala o
        satirlarin arsivlendigini soyler. Sonuc, bu dalin ortadan kaldirmak
        icin var oldugu arizanin ta kendisi: defter A'dan B'ye gecer, B'nin
        satirlari dusurulur, defter dakikalarca B'de kalir ve arsivdeki son
        satir A olarak kalir - ustelik hicbir bosluk isareti olmadan, yani
        `schema.py`nin Faz 2 okuyucusuna soyledigi forward-fill A'yi butun B
        donemine yayar. Bayat veri, canli veri diye kaydedilir.

        Bu yuzden kayipta durum tumden atilir: bir sonraki turda her defter
        yeniden yazilir. Fazladan satir yazmak, olmayan satiri var saymaktan
        her zaman iyidir.
        """
        # Sahte/limitli arsivlerde (araclar, testler) sayac olmayabilir; o
        # zaman dusurme de olmuyordur.
        generation = getattr(self.archive, "drop_generation", None)
        if generation is None:
            return False
        current = generation("books")
        if current == self._books_drops:
            return False
        self._books_drops = current
        self._sampled_state.clear()
        log.error(
            "arsiv tamponundan defter satiri DUSURULDU (kalici kayip, %d. "
            "olay): hangi satirin arsive girdigi artik bilinmiyor, bu yuzden "
            "butun defterler bir sonraki turda yeniden yazilacak. Sink "
            "yazmiyor - disk dolu ya da DB kolu kapali olabilir.",
            current,
        )
        return True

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
                # `stream()`in `gather`i ancak BUTUN parcalar donunce doner:
                # alti parcanin biri olmusken ya da 30 saniyelik `1013` geri
                # cekilmesinde parkedilmisken `task.done()` False kalir, yani
                # olu parca buradan GORUNMEZ. Gorunen tek sey o parcanin 8
                # token'inin susmasidir - ve arsivde bu, "defter degismedi"
                # ile ayni sekle burunur.
                silent = self._silent_shards(TOKEN_SILENCE_RESTART_S)
                if wanted and (wanted != current or died or silent):
                    if died:
                        log.error("CLOB akisi kendiliginden sonlandi, "
                                  "yeniden baslatiliyor")
                    elif silent:
                        dead = [t for shard in silent for t in shard]
                        log.error(
                            "CLOB: %d parcanin TAMAMI %.0f saniyedir sessiz "
                            "(%d token, ornek: %s). O baglanti(lar) olmus ya "
                            "da `1013` geri cekilmesinde takilmis olmali; bu "
                            "token'lar arsivde 'defter degismedi' gibi "
                            "gorunuyor - yani sessiz veri kaybi. Abonelik "
                            "yenileniyor.",
                            len(silent), TOKEN_SILENCE_RESTART_S, len(dead),
                            ", ".join(dead[:SILENT_TOKEN_SAMPLE]),
                        )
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
        # Sessizlik saati bu andan isler: yeni acilan bir abonelige ilk
        # snapshot'lari gonderme suresi taninir, yoksa supervizor kendi
        # baslattigi akisi hemen yeniden baslatirdi.
        self._clob_started_at = time.monotonic()
        self._clob_tokens = token_ids
        return asyncio.create_task(
            clob_ws.stream(self.config, token_ids, self.handle_book_message,
                           on_reset=self.reset_books)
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
        await _run_together(
            ("kesif dongusu", self._discovery_loop()),
            ("tampon yazimi", self._flush_loop()),
            ("defter ornekleme", self._sample_books_loop()),
            ("CLOB supervizoru", self._clob_supervisor()),
            ("sonuc toplama", self._resolve_loop()),
            ("RTDS akisi",
             rtds.stream(self.config, self.config.assets, self.handle_price,
                         on_restart=self.handle_rtds_restart)),
        )


async def _run_together(*named_coros) -> None:
    """Verilen dongulerin hepsini kosturur; BIRI biterse otekileri KAPATIR.

    Duz `asyncio.gather` bunu yapmaz: ilk istisnada firlar ama kardes gorevler
    bekleyen degil KOSAN gorevler olarak kalir. Bu, kapanisi kendi kendine
    yalan soyleyen bir sekle sokuyordu: `rtds.stream` patlayinca `_amain`in
    `finally`si arsivi kapatir, hayatta kalan `_flush_loop` ve
    `_sample_books_loop` kapali baglantiya yazmayi dener ve ekrana "arsive
    yazilamadi" traceback'leri duser - yani duzenli bir kapanis, tam da bu
    dalin iki turdur ayirt etmeye calistigi sink arizasi gibi gorunur.

    Ilk istisna cagirana verilir; iptaller yutulur, gercek hatalar loglanir.
    """
    tasks = [asyncio.create_task(coro, name=label) for label, coro in named_coros]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        # Iptalin GERCEKTEN bittigini beklemek sart: beklenmezse gorevler
        # arsiv kapandiktan sonra bir tur daha kosabilir.
        for task, (label, _) in zip(tasks, named_coros):
            await _stop(task, label)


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
            embed.serve_guarded(archive, config.api_host, config.api_port,
                                status=collector.feed_status),
            name="api",
        )
    try:
        # Guard ile toplayici birlikte yasar birlikte oler: biri patlayinca
        # oteki oksuz kalmamali (bkz. _run_together).
        await _run_together(("guard", guard.run()), ("toplayici", collector.run()))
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


def _positive_seconds(raw: str) -> float:
    """Pozitif saniye. 0 ve negatif REDDEDILIR, sessizce yorumlanmaz.

    0'i "kapali" saymak cazip ama bu bilesenin var olma sebebi tam da
    sonuc toplamanin KOSMAMASIYDI: kapatma yolunu, ustelik hicbir sey
    yazmadan acmak, ortadan kaldirilan arizayi bir bayrak arkasina
    saklamak olurdu.
    """
    value = float(raw)
    if value <= 0:
        raise argparse.ArgumentTypeError(
            "periyot POZITIF olmali; 0/negatif deger sonuc toplamayi "
            "SESSIZCE kapatirdi")
    return value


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
    parser.add_argument(
        "--resolve-interval", type=_positive_seconds, default=None,
        help="Periyodik sonuc toplama turlari arasi saniye. Verilmezse "
             "marketlerin ufkundan turetilir (bkz. resolve_interval_for).")
    return parser.parse_args(argv)


def _apply_args(config: Config, args: argparse.Namespace) -> Config:
    """CLI bayraklari ayarlari ezer; verilmeyen alan ortamdan geleni korur."""
    return replace(
        config,
        api_enabled=config.api_enabled or args.api,
        api_host=args.api_host or config.api_host,
        api_port=args.api_port or config.api_port,
        resolve_interval_s=args.resolve_interval or config.resolve_interval_s,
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
