"""Cozulmus marketlerin sonuclarini arsivler.

Kalibrasyonun tek gercek referansi budur: modelin %70 dedigi marketlerin
gercekten %70'i "Up" kapandi mi sorusu ancak bu tablo doluysa sorulabilir.

Bu modul IKI yerden kosar ve mantigi TEK KOPYADIR:

  - `python -m polybot.resolve` (elle): kendi arsivini acar, yani toplayici
    DURUKKEN calisir - DuckDB yazma kolu surec disi ve tekelcidir.
  - `Collector._resolve_loop` (periyodik): toplayicinin ZATEN acik olan
    arsivini kullanir, yani kilit sorunu yoktur.

Tek fark arsiv cagrilarinin NEREDE kostugudur ve onu `call` parametresi
tasir (bkz. `collect_resolutions`).
"""
import argparse
import asyncio
import logging
import sys
from dataclasses import dataclass, replace

import duckdb
import httpx

from polybot.core.clock import utc_now
from polybot.core.config import Config, load_config
from polybot.feed.gamma import _RESOLVED_STATUS, parse_resolution
from polybot.store.writer import Archive, ResolutionWrite

log = logging.getLogger(__name__)

# Tek istekte sorulan slug sayisi. Gamma tekrarli `slug` parametresini kabul
# eder; yuzlerce slug'i tek URL'ye sigdirmaya calismak yerine parcalanir.
# Bir parcanin patlamasi yalnizca o parcayi dusurur.
BATCH_SIZE = 50

# UMA cozumu market bitiminden ~1 dakika sonra geliyor (canlida gozlendi).
# 30 dakikalik pay guvenli taraf: erken sorulan market "cozulmedi" gorunur ve
# bir sonraki turda tekrar sorulur, yani zarari yok - ama bosuna istek olur.
DEFAULT_BACKFILL_DELAY_S = 1800

# Sonucu ZATEN KAYITLI bir market ne kadar sure daha tekrar sorulur.
# UMA bir marketi itiraz uzerine TERSINE cozebiliyor; kayitli satir bir daha
# hic sorulmasaydi `Archive.write_resolution`'daki catisma tespiti normal
# akista hic tetiklenmezdi. Sonsuza kadar sormak ise sorguyu arsivle birlikte
# sinirsiz buyuturdu ve hicbir sey kazandirmazdi: itirazlar saatler icinde
# kapanir, haftalar sonra degil. 0 verilirse yeniden kontrol KAPANIR.
DEFAULT_RECHECK_WINDOW_S = 24 * 3600

# Bir market bittikten sonra bu kadar sure gecip HALA cozulmemisse bu artik
# "UMA biraz gecikti" ile aciklanamaz. SECILMIS bir sinirdir (uydurulmamis
# demiyorum): UMA cozumu canlida market bitiminden ~1 dakika sonra geliyor,
# yani 6 saat iki mertebe buyuk. Tek isi SOGUK BASLANGICI ayirt etmek:
# yeni bir arsivde henuz cozulmemis birkac market olmasi NORMALDIR ve
# ilk kosuda alarm uretmemelidir - her kosuda oten bir alarm, operatore
# alarmlari yok saymayi ogretir ve kazandirdigindan cogunu goturur.
STALE_PENDING_S = 6 * 3600

# Canli veride GERCEKTEN GORULMUS durum degerleri. Liste tahminle
# GENISLETILMEZ: buraya yalnizca kaydedilmis veride gorulen bir deger
# eklenir. Amaci anlam atamak degil - hangi degerin "bekliyor" demek
# oldugunu hala bilmiyoruz - yalnizca DAHA ONCE HIC GORULMEMIS bir degerin
# ortaya ciktigini fark etmek. Gamma "resolved" yerine baska bir deger
# yaymaya baslarsa (kismi gecis dahil) bu sessizce degil gurultuyle olur.
KNOWN_STATUSES = frozenset({"resolved"})



@dataclass(frozen=True)
class CollectResult:
    """Bir toplama turunun sonucu.

    HER ALAN AYRI BIR SORUYU cevaplar. Bu siniftaki her sadelestirme girisimi
    ayni arizayi uretti: tek bir sayi iki farkli durumu ayni gosterdiginde,
    insanin okudugu her zaman gonul rahatlatan olani oluyor. Ornekler:
      - `written == 0`: bekleyen yoktu MU, her istek 403 mu aldi, disk mi
        doldu, yoksa hepsi kontrol edilip mutabik mi cikti?
      - `requested` olmasaydi "is yoktu" mesaji, 1.500 market kontrol edilen
        saglikli bir turda da basilirdi.
      - `conflicts` olmasaydi arsivin upstream ile CELISTIGI - yani insanin
        harekete gecmesi gereken TEK durum - hic sayilmaz, yalnizca loglanirdi.
    """
    requested: int           # bu turda kac slug soruldu (0 -> gercekten is yoktu)
    written: int             # yeni arsivlenen sonuc
    unchanged: int           # kayitli sonuc dogrulandi, degismedi
    conflicts: int           # kayitli sonuc CELISTI - insan karar vermeli
    failed_batches: int      # HTTP istegi / cevabi kullanilamadi
    failed_writes: int       # sonuc ayristirildi ama arsive yazilamadi
    # Gamma "resolved" diyor ama sonuc OKUNAMADI. parse_resolution dogru
    # davranip None donuyor; sayilmasaydi Gamma sema degistirdiginde butun
    # marketler okunamaz hale gelir, tur yine 0 ile cikar ve arsiv bir daha
    # hic satir kazanmazdi - Faz 1'deki slug semasi arizasinin aynisi.
    unparseable: int
    # Upstream henuz cozmemis. NORMAL durum; yukaridakiyle ayni sayilirsa
    # ya gercek ariza gurultuye karisir ya da her tur bosuna alarm uretir.
    not_resolved_yet: int
    # Sorulan ama Gamma'nin HIC cevap vermedigi slug. Sayilmasaydi hicbir
    # kovaya dusmezdi ve "sorulan 1500, yeni 0, dogrulanan 0" saglikli
    # gorunurdu - Faz 1'de slug semasi degisince olan tam olarak buydu.
    missing: int
    # Basarisiz parcalardaki market sayisi. `failed_batches` PARCA sayar,
    # bu MARKET sayar: okuyan kisi BATCH_SIZE'i bilmek zorunda kalmasin ve
    # muhasebe KOSULSUZ kapansin.
    unprocessed: int
    # Bu turda gorulen, KNOWN_STATUSES'te olmayan durum degerleri.
    unknown_statuses: tuple[str, ...] = ()
    # Sonucu olmayan EN ESKI marketin bitiminden bu yana gecen sure.
    # Soguk baslangic ("arsiv daha yeni") ile gercek ariza ("sema bozuldu")
    # ayrimi buna dayanir.
    oldest_pending_s: float = 0.0
    # Tur BASINDA olculen: sonucu OLMASI GEREKEN (bitisinin uzerinden
    # `older_than_s` gecmis) ama OLMAYAN market sayisi.
    #
    # BIR KOVA DEGILDIR, muhasebeye girmez: `requested` bunun ustune bir de
    # yeniden kontrol penceresindeki (sonucu ZATEN olan) marketleri sayar.
    # Ayri durmasinin sebebi ayri bir soruya cevap vermesi: `written`
    # "bu turda ne topladim", bu ise "arsivde ne EKSIK". Kapsama kanit
    # kapisinda `no_resolution` sebep sayacinin derinlerinde gorunur,
    # yani DUSTUKTEN sonra; bu sayi dusmeden once gorunur.
    pending_markets: int = 0

    def accounted(self) -> int:
        """Bir kovaya dusen slug sayisi. `requested` ile ayni olmali.

        `accounted() + unprocessed == requested` beklenen esitliktir ve
        BOZULMASI GURULTULUDUR (CLI alarm basar, cikis biti 4). "Her zaman
        dogru" DEGIL: ornegin Gamma ayni slug'i bir cevapta iki kez
        dondururse olay basina sayaclar iki kez artar ve esitlik bozulur -
        ama sessizce degil. Amac esitligin hic bozulmamasi degil,
        bozuldugunda fark edilmesi; sayilmayan yeni bir dal da boyle
        yakalanir.
        """
        return (self.written + self.unchanged + self.conflicts
                + self.unparseable + self.not_resolved_yet
                + self.failed_writes + self.missing)


async def _here(fn, *args):
    """Arsiv cagrisini OLAY DONGUSUNDE kosturur - `call`in varsayilani.

    `python -m polybot.resolve` donguyu kimseyle paylasmaz, yani bloklamak
    serbesttir. Toplayici surecinde DEGILDIR: orada `asyncio.to_thread`
    gecilir (imzasi birebir ayni, bkz. `Collector.run_resolve_once`).
    """
    return fn(*args)


async def collect_resolutions(client, config: Config, archive: Archive,
                              slugs: list[str],
                              batch_size: int = BATCH_SIZE,
                              call=None) -> CollectResult:
    """Verilen slug'larin sonuclarini Gamma'dan alip arsivler.

    Yazilan sonucu, patlayan parca sayisini VE yazilamayan satir sayisini
    doner. Henuz cozulmemis ya da
    belirsiz marketler sessizce atlanir (bkz. `gamma.parse_resolution`). Bir
    istegin ya da tek bir event'in patlamasi digerlerini dusurmez - ama
    sayilir, cunku sifir sonuc tek basina bir ariza isareti degildir.

    `call`: arsiv cagrisini saran await edilebilir (`call(fn, *args)`).
    DuckDB yazimi BLOKLAR; bu modul tek basina kostugunda bloklamak
    serbesttir ama toplayici surecinde AYNI dongude saniyede ~900 CLOB
    mesaji ve 1 Hz defter ornekleme var. Varsayilan `_here` (dongude),
    toplayicinin gectigi `asyncio.to_thread` (ayri is parcaciginda).
    """
    call = call or _here
    written = 0
    unchanged = 0
    conflicts = 0
    failed = 0
    failed_writes = 0
    unparseable = 0
    not_resolved_yet = 0
    missing = 0
    unprocessed = 0
    seen_statuses: set[str] = set()
    for start in range(0, len(slugs), batch_size):
        batch = slugs[start:start + batch_size]
        # limit sart: canli API varsayilani 20 ve fazlasini sessizce kirpiyor.
        params = [("slug", s) for s in batch] + [("limit", str(len(batch)))]
        try:
            resp = await client.get(
                config.gamma_url,
                headers={"User-Agent": config.user_agent},
                params=params,
            )
            resp.raise_for_status()
            events = resp.json()
        except Exception:
            failed += 1
            unprocessed += len(batch)
            log.warning("sonuc istegi basarisiz (%d slug)", len(batch),
                        exc_info=True)
            continue
        if not isinstance(events, list):
            failed += 1
            unprocessed += len(batch)
            log.warning("beklenmeyen cevap tipi: %s", type(events))
            continue
        wanted = set(batch)
        answered = set()
        for ev in events:
            if not isinstance(ev, dict):
                continue
            if ev.get("slug") in wanted:
                answered.add(ev["slug"])
            else:
                # Sorulmayan event de gelebiliyor (kesif tarafinda olculdu):
                # istenmemis bir sonucu yazmak arsive sessizce yabanci satir
                # koyardi.
                continue
            _note_status(ev, seen_statuses)
            r = parse_resolution(ev)
            if r is None:
                # Neden ayristirilamadigi ONEMLI: "upstream heniz cozmedi"
                # sikici ve normaldir, "cozdu ama okuyamadik" ise sessiz bir
                # veri kaybidir. Ayni sayaca gitmeleri ikincisini gizlerdi.
                if _is_recognised_pending(ev):
                    not_resolved_yet += 1
                else:
                    unparseable += 1
                continue
            try:
                inserted = await call(archive.write_resolution, r)
            except Exception:
                # Tek satirin yazimi patlarsa geri kalan sonuclar yazilsin -
                # ama sayilsin: hepsi patlarsa tur sessizce "0 yazildi" derdi.
                failed_writes += 1
                log.warning("sonuc yazilamadi: %s", r.slug, exc_info=True)
                continue
            # Yeniden kontrol penceresi ayni marketi tekrar getirir. Uc
            # sonuc UC AYRI sayaca gider: yeni satir, dogrulanan satir ve
            # CELISEN satir bambaska seylerdir.
            if inserted is ResolutionWrite.INSERTED:
                written += 1
            elif inserted is ResolutionWrite.UNCHANGED:
                unchanged += 1
            else:
                conflicts += 1
        missing += len(wanted - answered)
    if failed:
        log.warning("%d/%d parca basarisiz oldu; bu turda eksik sonuc var",
                    failed, (len(slugs) + batch_size - 1) // batch_size)
    if failed_writes:
        log.error("%d sonuc ayristirildi ama ARSIVE YAZILAMADI", failed_writes)
    if conflicts:
        log.error("%d market icin arsivdeki sonuc upstream ile CELISIYOR; "
                  "insan karari gerekiyor", conflicts)
    if unparseable:
        log.error("%d market 'resolved' oldugu halde sonucu OKUNAMADI; "
                  "Gamma alan bicimi degismis olabilir", unparseable)
    if missing:
        log.warning("%d slug icin Gamma hic event dondurmedi", missing)
    unknown = tuple(sorted(seen_statuses - KNOWN_STATUSES))
    if unknown:
        log.error("DAHA ONCE GORULMEMIS durum degeri: %s - Gamma 'resolved' "
                  "yerine baska bir deger yayiyor olabilir", ", ".join(unknown))
    result = CollectResult(
        requested=len(slugs), written=written, unchanged=unchanged,
        conflicts=conflicts, failed_batches=failed,
        failed_writes=failed_writes, unparseable=unparseable,
        not_resolved_yet=not_resolved_yet, missing=missing,
        unprocessed=unprocessed, unknown_statuses=unknown)
    if result.accounted() + result.unprocessed != result.requested:
        # Calisma zamani kontrolu: sayilmayan bir dal eklenmis demektir.
        # Bu bilesenin yedi kez urettigi ariza tam olarak buydu.
        log.error("MUHASEBE TUTMUYOR: sorulan %d, kovalar %d, islenmeyen %d",
                  result.requested, result.accounted(), result.unprocessed)
    return result


def _note_status(event: dict, seen: set) -> None:
    """Event'in durum degerini kaydeder (metin ise)."""
    markets = event.get("markets") or []
    if markets and isinstance(markets[0], dict):
        status = markets[0].get("umaResolutionStatus")
        if isinstance(status, str) and status:
            seen.add(status)


def _is_recognised_pending(event: dict) -> bool:
    """Bu event'i POZITIF olarak "upstream heniz cozmedi" diye taniyor muyuz?

    SINIFLANDIRMA YONU BU FONKSIYONUN TEK MESELESI. Taninmayan her sey
    `unparseable` kovasina - yani GURULTULU olana - gider. Sessiz kova
    yalnizca semanin saglam oldugunu GOREBILDIGIMIZ durumlar icindir.

    Neden: eski surum `umaResolutionStatus == "resolved"` degilse sessiz
    kovaya atiyordu. Gamma o alani yeniden adlandirsa BUTUN marketler
    sessiz kovaya duser, tur 0 ile cikar ve arsiv bir daha hic buyumezdi -
    tam da bu ayrimin engellemek icin var oldugu ariza. Birkac normal
    bekleyen marketin gurultu uretmesi telafi edilebilir; sessizce olen
    bir arsiv edilemez.

    "Sema saglam" olcutu: `markets[0]` okunabiliyor VE durum alani METIN
    olarak MEVCUT. Alan silinirse, sozluk sekli degisirse ya da deger metin
    olmazsa taninmaz sayilir.
    """
    markets = event.get("markets") or []
    if not markets or not isinstance(markets[0], dict):
        return False
    status = markets[0].get("umaResolutionStatus")
    if not isinstance(status, str) or not status:
        return False
    # Alan duruyor ve "cozuldu" demiyor: sema saglam, market gercekten bekliyor.
    # _RESOLVED_STATUS gamma'dan ITHAL edilir, kopyalanmaz - iki taraf
    # sessizce ayrisamasin.
    return status != _RESOLVED_STATUS


def _pending_slugs(archive: Archive, older_than_s: int,
                   recheck_window_s: int = DEFAULT_RECHECK_WINDOW_S) -> list[str]:
    """Sorulacak marketlerin slug'lari.

    Iki kume: (1) hic sonucu olmayanlar, (2) sonucu `recheck_window_s`
    icinde kaydedilmis olanlar. Ikincisi SINIRLI bir yeniden kontrol
    penceresidir - bkz. DEFAULT_RECHECK_WINDOW_S.

    Her ikisi de yalnizca bitisinin uzerinden `older_than_s` gecmisse.
    """
    now = utc_now().timestamp()
    rows = archive.query_params(
        "SELECT m.slug FROM markets m "
        "LEFT JOIN resolutions r ON r.market_id = m.market_id "
        "WHERE epoch(m.range_end) <= ? "
        "  AND (r.market_id IS NULL OR epoch(r.resolved_at) >= ?) "
        "ORDER BY m.range_end DESC",
        [now - older_than_s, now - recheck_window_s],
    )
    return [r[0] for r in rows]


def _oldest_pending_age_s(archive: Archive) -> float:
    """Sonucu olmayan EN ESKI marketin bitiminden bu yana gecen saniye.

    Hic bekleyen yoksa 0. "Marketlerin hepsi cozulmemis gorunuyor" alarmi
    bunu kullanir: yeni bir arsivde bu deger kucuktur (soguk baslangic,
    normal), sema bozulmusken ise surekli buyur.
    """
    rows = archive.query_params(
        "SELECT min(epoch(m.range_end)) FROM markets m "
        "WHERE NOT EXISTS (SELECT 1 FROM resolutions r "
        "                  WHERE r.market_id = m.market_id)", [])
    if not rows or rows[0][0] is None:
        return 0.0
    return max(0.0, utc_now().timestamp() - rows[0][0])


def _pending_count(archive: Archive, older_than_s: int) -> int:
    """Sonucu OLMASI GEREKEN ama olmayan market sayisi.

    Olcut `_pending_slugs`in ILK kumesiyle AYNI: bitisinin uzerinden
    `older_than_s` gecmis ve hic sonucu olmayan marketler. Heniz sirasi
    gelmemis (UMA payi dolmamis) market BU SAYIYA GIRMEZ - girseydi sayi
    hicbir zaman sifir olmaz ve "kapsama dusuyor" isareti olarak
    kullanilamazdi.

    `_pending_slugs`in DONDURDUGU liste bu sayidan BUYUKTUR: o liste
    yeniden kontrol penceresindeki (sonucu ZATEN olan) marketleri de
    icerir. Ikisi ayri soru, bu yuzden ayri sorgu.
    """
    now = utc_now().timestamp()
    rows = archive.query_params(
        "SELECT count(*) FROM markets m "
        "WHERE epoch(m.range_end) <= ? "
        "  AND NOT EXISTS (SELECT 1 FROM resolutions r "
        "                  WHERE r.market_id = m.market_id)",
        [now - older_than_s])
    return int(rows[0][0]) if rows and rows[0][0] is not None else 0


async def backfill(archive: Archive, config: Config,
                   older_than_s: int = DEFAULT_BACKFILL_DELAY_S,
                   client=None, batch_size: int = BATCH_SIZE,
                   recheck_window_s: int = DEFAULT_RECHECK_WINDOW_S,
                   call=None) -> CollectResult:
    """Sonucu eksik marketleri tamamlar, yakin gecmistekileri yeniden kontrol eder.

    `collect_resolutions`'in sonucunu OLDUGU GIBI gecirir: ariza sayaclari
    cagirana kadar kaybolmamali.

    `client` verilmezse kendi HTTP istemcisini acar; test ve cagiran taraf
    kendi istemcisini gecirebilir.

    `call`: arsiv cagrilarini saran await edilebilir (bkz.
    `collect_resolutions`). SORGULAR da bloklar - `_pending_slugs` butun
    `markets` tablosunu tariyor - yani yalnizca yazimi sarmalamak
    yetmezdi.
    """
    call = call or _here
    oldest_pending_s = await call(_oldest_pending_age_s, archive)
    # TUR BASINDA olculur, sonunda DEGIL: turun kendi yazimlari sayiyi
    # dusurseydi "arsivde ne eksik" ile "bu turda ne topladim" ayni alana
    # yazilmis olurdu ve eksigin BUYUDUGU hic gorunmezdi.
    pending_markets = await call(_pending_count, archive, older_than_s)
    slugs = await call(_pending_slugs, archive, older_than_s, recheck_window_s)
    if not slugs:
        # OLCULER BU YOLDA DA TASINIR. Eskiden `oldest_pending_s`
        # hesaplanip ATILIYORDU: bitisi UMA payinin icinde kalan bir
        # bekleyen market varken tur "0" diyordu - olculmemis degil,
        # SIFIR. Iki gerceklik, tek sayi.
        return CollectResult(requested=0, written=0, unchanged=0,
                             conflicts=0, failed_batches=0, failed_writes=0,
                             unparseable=0, not_resolved_yet=0, missing=0,
                             unprocessed=0,
                             oldest_pending_s=oldest_pending_s,
                             pending_markets=pending_markets)
    # "sonucu eksik" DEMEZ: bu liste sonucu olmayanlar ILE yeniden kontrol
    # penceresindeki (sonucu ZATEN olan) marketlerin toplamidir.
    log.info("sorulacak market: %d (sonucu olmayanlar + yeniden kontrol "
             "penceresi)", len(slugs))
    if client is not None:
        result = await collect_resolutions(client, config, archive, slugs,
                                           batch_size, call=call)
    else:
        async with httpx.AsyncClient(timeout=25) as owned:
            result = await collect_resolutions(owned, config, archive, slugs,
                                               batch_size, call=call)
    return replace(result, oldest_pending_s=oldest_pending_s,
                   pending_markets=pending_markets)


# Alarm SEBEP KODLARI. Kod, CLI'in bastigi cumleden AYRI durur: cumleyi
# elle kosan insan okur, kodu panoda arka planda kosan tur gosterir.
ALARM_CONFLICT = "conflict"              # arsiv upstream ile CELISIYOR
ALARM_UNPARSEABLE = "unparseable"        # "resolved" ama sonuc OKUNAMADI
ALARM_NO_ANSWER = "no_answer"            # HICBIR slug cevap almadi
ALARM_UNKNOWN_STATUS = "unknown_status"  # daha once GORULMEMIS durum degeri
ALARM_ALL_PENDING = "all_pending"        # hepsi cozulmemis VE en eskisi bayat
ALARM_ACCOUNTING = "accounting"          # sayilmayan bir dal var
RERUN_FAILED_BATCHES = "failed_batches"
RERUN_FAILED_WRITES = "failed_writes"


def alarm_reasons(result: CollectResult) -> tuple[str, ...]:
    """INSAN ISI olan durumlarin sebep kodlari (CLI cikis biti 4).

    KOSULLAR TEK YERDE. `resolve` artik iki yerden kosuyor - elle ve
    toplayicinin icindeki periyodik gorevden - ve elle kosan insan
    `*** CATISMA ***` satirini ekranda gorur, arka planda kosan turun
    ciktisini ise kimse gormez. Kosullar iki yere kopyalansaydi biri
    degistiginde oteki sessizce eski kurala gore karar verirdi; panonun
    "sessiz" demesi icin CLI'in "alarm" demesi yetmezdi.

    `result.requested` sarti olan dallar BILEREK oyle: sorulan market
    yokken "hicbiri cevap vermedi" ya da "hepsi cozulmemis" demek,
    bosta gecen bir turu ariza gibi gostermek olurdu.
    """
    reasons = []
    if result.conflicts:
        reasons.append(ALARM_CONFLICT)
    if result.unparseable:
        reasons.append(ALARM_UNPARSEABLE)
    # SINIR alarmlari. Esik uydurulmuyor: "hepsi" bir sinirdir ve Faz 1'de
    # gercekten yasanmis arizanin imzasidir.
    if result.requested and result.missing == result.requested:
        reasons.append(ALARM_NO_ANSWER)
    if result.unknown_statuses:
        reasons.append(ALARM_UNKNOWN_STATUS)
    # HEPSI cozulmemis + bekleyenlerin en eskisi COKTAN gecmis: bu artik
    # gecikme degil. Yas kontrolu SOGUK BASLANGICI disarida birakir.
    if (result.requested and result.not_resolved_yet == result.requested
            and result.oldest_pending_s >= STALE_PENDING_S):
        reasons.append(ALARM_ALL_PENDING)
    if result.accounted() + result.unprocessed != result.requested:
        reasons.append(ALARM_ACCOUNTING)
    return tuple(reasons)


def rerun_reasons(result: CollectResult) -> tuple[str, ...]:
    """Turu TEKRAR KOSTURMAK gereken durumlarin sebep kodlari (cikis biti 1).

    Alarmdan AYRI: burada yapilacak sey beklemek ve tekrar denemektir,
    orada bir insanin karar vermesi. Tek listeye toplansalardi otomasyon
    "tekrar kos" ile "tekrar kosmak gecmez"i ayirt edemezdi - cikis
    kodunun bit maskesi olmasinin sebebi de bu.
    """
    reasons = []
    if result.failed_batches:
        reasons.append(RERUN_FAILED_BATCHES)
    if result.failed_writes:
        reasons.append(RERUN_FAILED_WRITES)
    return tuple(reasons)


def main() -> None:
    """`python -m polybot.resolve` - bir backfill turu kosar.

    Cikis kodu BIT MASKESIDIR - tek bir sayi iki durumu gizlemesin diye:
        0  temiz tur
        1  tur EKSIK kaldi, tekrar kosulmali
        4  CATISMA / sema alarmi: insan karari gerekir, tekrar kosmak gecmez
        5  ikisi birden
        2  arsiv hic acilamadi (erken cikis, hicbir sey kosmadi)
    Onceden catisma erken donuyordu ve "tekrar kos" sinyalini yutuyordu;
    otomasyon yalnizca bu sayiyi okudugu icin kontrol edilmemis marketler
    bir daha sorulmazdi.
    Sessizce 0 ile bitmek, UA regresyonu (her istek 403) ya da dolu disk
    (hicbir satir yazilamiyor) gibi arizalari "yapacak is yoktu" diye
    gosterirdi ve hicbir otomasyon bunu yakalayamazdi. Bu yuzden UC durum
    ayri ayri yazilir.
    """
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Market sonuclarini arsivler")
    parser.add_argument("--older-than", type=int, default=DEFAULT_BACKFILL_DELAY_S,
                        help="market bitiminden sonra beklenecek saniye")
    parser.add_argument("--recheck-window", type=int,
                        default=DEFAULT_RECHECK_WINDOW_S,
                        help="sonucu bu saniye icinde kaydedilmis marketler "
                             "yeniden sorulur (0: yeniden kontrol kapali)")
    args = parser.parse_args()
    config = load_config()
    try:
        archive = Archive(config.data_dir)
    except duckdb.IOException as exc:
        # DuckDB yazma kolu surec disi ve TEKELCIDIR. Belgelenmis bir durumu
        # ham traceback'le cevaplamak, kullaniciyi bozuk bir kurulum aramaya
        # gonderirdi; oysa yapilacak sey yalnizca toplayiciyi durdurmak.
        print(f"arsiv acilamadi: {config.data_dir}", file=sys.stderr)
        print("En olasi neden: TOPLAYICI calisiyor ve yazma kolunu tutuyor "
              "(DuckDB yazma kolu surec disi ve tekelcidir). Toplayiciyi "
              "durdurup tekrar deneyin.", file=sys.stderr)
        print(f"Ayrinti: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    try:
        result = asyncio.run(backfill(
            archive, config, args.older_than,
            recheck_window_s=args.recheck_window))
        # Bos arsiv "yapacak is yok" DEGILDIR - bkz. asagisi.
        known_markets = archive.query("SELECT count(*) FROM markets")[0][0]
    finally:
        archive.close()
    # "Is yoktu" SORULAN MARKET SAYISINDAN karar verilir, yazilan satirdan
    # DEGIL: yeniden kontrol penceresiyle saglikli bir tur binlerce marketi
    # kontrol edip hicbirini yazmaz. `written == 0` bunu "is yoktu" diye
    # gosterirdi - dogru degil, kontrol edildiler ve mutabik ciktilar.
    if not known_markets:
        # Yazma kolu arsiv dosyasini YARATIR: yanlis bir calisma dizini ya da
        # POLYBOT_DATA_DIR bos bir arsiv uydurur. "Bekleyen market yok" demek
        # bunu saglikli bir bosta turdan ayirt edilemez hale getirirdi -
        # Archive'in salt-okunur kolunda ayni ariza zaten engellenmisti.
        print(f"*** ARSIVDE HIC MARKET YOK: {config.data_dir} ***")
        print("    Toplayici hic calismamis ya da calisma dizini / "
              "POLYBOT_DATA_DIR yanlis olabilir. Sonuc toplanamaz.")
        print("(ayrinti icin loglara bakin)")
        raise SystemExit(4)
    if not result.requested:
        print("(yapilacak is yoktu: sorulacak market bulunmadi)")
    else:
        print(f"sorulan market  : {result.requested}")
        print(f"yeni sonuc      : {result.written}")
        print(f"dogrulanan      : {result.unchanged} (kayitli sonucla ayni)")
        if result.missing:
            print(f"cevap gelmeyen  : {result.missing} slug icin Gamma hic "
                  "event dondurmedi")
        if result.not_resolved_yet:
            print(f"heniz cozulmemis: {result.not_resolved_yet} (normal, "
                  "sonraki turda tekrar sorulur)")
        if result.unprocessed:
            print(f"kontrol EDILMEYEN: {result.unprocessed} market "
                  f"({result.failed_batches} parca cevap alamadi)")

    # KOSULLAR BURADA DEGIL: `alarm_reasons`/`rerun_reasons` tek kopyadir
    # ve ayni karari toplayicinin periyodik turu da okur. Burada yalnizca
    # o kararin INSAN CUMLESI yazilir.
    alarms = alarm_reasons(result)
    reruns = rerun_reasons(result)
    rerun = bool(reruns)     # bit 0: tur eksik, tekrar kosulmali
    alarm = bool(alarms)     # bit 2: insan bakmali, tekrar kosmak gecmez
    # HANGI SEBEP ICIN CUMLE KURULDUGU SAYILIR. Kosullar ayri bir
    # fonksiyona tasinmakla bir risk acildi: `alarm_reasons`a yeni bir
    # kod eklenip buraya cumle yazilmazsa arac sifir DISI bir kodla
    # cikar ve EKRANA HICBIR SEY YAZMAZDI - "bir sey yanlis ama ne
    # oldugunu soylemiyorum" en kotu alarm seklidir. Kosul ile cumlenin
    # birlikte durdugu eski halde bu mumkun degildi.
    explained = set()

    if ALARM_CONFLICT in alarms:
        explained.add(ALARM_CONFLICT)
        # Bilesendeki TEK "insan gercekten harekete gecmeli" sinyali; en
        # sessizi olamaz.
        print(f"*** CATISMA: {result.conflicts} market icin arsivdeki sonuc "
              "upstream ile CELISIYOR ***")
        print("    Arsivdeki satirlar KORUNDU. Kalibrasyonun tek referansi "
              "bu tablo; hangisinin dogru olduguna insan karar vermeli "
              "(slug ve iki sonuc icin loglara bakin).")
    if ALARM_UNPARSEABLE in alarms:
        explained.add(ALARM_UNPARSEABLE)
        print(f"OKUNAMAYAN SONUC: {result.unparseable} market'in sonucu "
              "cikarilamadi (beklenmeyen bicim)")
        print("    Gamma alan bicimi degismis olabilir; bu haliyle arsive "
              "yeni sonuc GIRMIYOR.")
    if ALARM_NO_ANSWER in alarms:
        explained.add(ALARM_NO_ANSWER)
        print("*** HICBIR SLUG CEVAP ALMADI: slug semasi degismis olabilir, "
              "arsiv bu haliyle hic buyumez ***")
    if ALARM_UNKNOWN_STATUS in alarms:
        explained.add(ALARM_UNKNOWN_STATUS)
        # Hangi degerin "bekliyor" demek oldugunu hala BILMIYORUZ; bilmedigimizi
        # iddia da etmiyoruz. Yalnizca DAHA ONCE GORULMEMIS bir deger ortaya
        # cikti: kismi bir yeniden adlandirma boylece sessiz kalamaz.
        print("*** GORULMEMIS DURUM DEGERI: "
              f"{', '.join(result.unknown_statuses)} ***")
        print("    Gamma 'resolved' yerine baska bir deger yayiyor olabilir. "
              "Normalse KNOWN_STATUSES'e eklenmeli (once dogrulanarak).")
    if ALARM_ALL_PENDING in alarms:
        explained.add(ALARM_ALL_PENDING)
        hours = result.oldest_pending_s / 3600
        print("*** MARKETLERIN HEPSI 'heniz cozulmemis' gorunuyor ve en "
              f"eskisi {hours:.1f} saattir bekliyor: 'resolved' durum degeri "
              "degismis olabilir ***")
    if RERUN_FAILED_BATCHES in reruns:
        explained.add(RERUN_FAILED_BATCHES)
        print(f"BASARISIZ PARCA: {result.failed_batches} istek Gamma'dan "
              "cevap alamadi - bu turda eksik sonuc var, tekrar kosulmali")
    if RERUN_FAILED_WRITES in reruns:
        explained.add(RERUN_FAILED_WRITES)
        # Parca arizasindan AYRI bildirilir: biri agi, digeri arsivi isaret
        # eder ve yapilacak sey farklidir.
        print(f"YAZILAMAYAN SATIR: {result.failed_writes} sonuc ayristirildi "
              "ama arsive yazilamadi - disk ya da sema sorunu olabilir")
    if ALARM_ACCOUNTING in alarms:
        explained.add(ALARM_ACCOUNTING)
        print(f"*** MUHASEBE TUTMUYOR: sorulan {result.requested}, "
              f"kovalar {result.accounted()}, islenmeyen {result.unprocessed} "
              "- sayilmayan bir dal var ***")
    unexplained = [r for r in (*alarms, *reruns) if r not in explained]
    if unexplained:
        print("*** CUMLESI YAZILMAMIS ALARM SEBEBI: "
              f"{', '.join(unexplained)} ***")
        print("    Bu kod `alarm_reasons`/`rerun_reasons` icinde var ama "
              "burada aciklanmiyor; sebep kodunu ekleyen degisiklik "
              "insan cumlesini yazmayi unutmus.")
    if rerun or alarm:
        print("(ayrinti icin loglara bakin)")
        raise SystemExit((1 if rerun else 0) | (4 if alarm else 0))


if __name__ == "__main__":
    main()
