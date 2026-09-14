"""Shadow simulator: "bu maker emrini koysaydim ne olurdu", arsiv uzerinde.

EMIR GONDERILMEZ. Bu modul yalnizca gecmis `books`, `trades` ve
`resolutions` satirlarini okur. Polymarket'in testneti yok; bu motor
projenin testnete en yakin seyidir, bu yuzden ciktisinin dogru olmasindan
cok **yanlisken yanlis gorunmesi** onemlidir.


NE MODELLENIYOR VE NEDEN
========================

**Kuyruk pozisyonu.** Bir fiyat seviyesine konan maker emri, onundeki
hacim tukenmeden dolmaz. Kuyrugu modellemeyen bir simulator hic
gerceklesmeyecek dolumlar raporlar; uzerine kurulan her PnL kurgudur.
Kuyruk su iki gozlemden kuruluyor:

  1. Emir anindaki GECERLI defter (o token icin `ts <= placed_at` olan en
     son `books` goruntusu) - seviyemizdeki hacim, onumuzdeki kuyruktur.
  2. Emirden sonraki `trades` satirlari - her biri kuyrugu tuketir, kuyruk
     bittikten sonrasi bizi doldurur (kismi dolum dahil).

**Onumuzdeki kuyruk YALNIZCA islemle azalir.** Onumuzdeki bir emrin IPTAL
edilmesi de kuyrugu kisaltir ama 1 Hz'lik ve icerik-dedup'lu goruntulerden
iptali guvenilir bicimde okuyamayiz. Bu yuzden iptaller yok sayilir: sonuc
KOTUMSERDIR (gercekte olandan az dolum). Yon bilincli - fazladan dolum
uydurulmus kardir, eksik dolum yalnizca kacirilmis firsattir.

**Yalnizca TAM seviyemizde basilan islemler kuyrugumuzu tuketir.**
Seviyemizin icinden gecip orada basilmayan bir islem (fiyat onceligi
geregi bizi doldurmus olmasi gereken bir baski) yok sayilir - yine
kotumser yon.

**Islem yonu TAKER'in yonudur.** `last_trade_price` mesajindaki `side`
alani boyle okunuyor: maker alisi (bid) taker SATISIYLA, maker satisi
(ask) taker ALISIYLA dolar. Bu, bu modulun dogrulanmamis TEK mikroyapi
varsayimidir ve ag dondugunde canli tape'e karsi dogrulanmasi gereken
maddedir.

VARSAYIM TERSSE NE OLUR (olculdu, tahmin degil). Bir bid seviyesinde
gerceklesen islem taker SATISI, bir ask seviyesinde gerceklesen islem
taker ALISI olarak basilir; yani okuma ters cevrilirse iki taraf da
eslesmeyi birakir - "alislar hic dolmaz, satislar hep dolar" gibi
ASIMETRIK bir bozulma DEGIL. Tam ters cevrilmis `_consumes` ile
`tests/shadow` icinde 19 test duser ve iki tarafin dolumu da sifira
iner. Yani ariza sessizlesmez, GORUNUR olur: `status=NO_FILLS`,
`fill_rate` 0. Yanilma yonu de dogru - uydurulmus kar degil, sifir kar.
Etki alani `_consumes` icindeki iki karsilastirmadir.

Yonu okunamayan islem marketi ATLATIR.


NE ZAMAN SIMULE ETMEYI REDDEDIYORUZ
===================================

Bu projede on kez ayni sekilli hata bulundu: **beklenmedik bir sebeple
saglanan bir kosul sistemi sessizlestiriyor.** Bir simulator buna
fazlasiyla aciktir, cunku ciktisi insanin "karar" diye okudugu TEK bir
sayidir. Bu yuzden:

  - Kuyrugu YENIDEN KURAMADIGIMIZ her market atlanir ve sebebiyle SAYILIR
    (`ShadowResult.skipped`). Iyimser dolum uydurulmus kardir.
  - Sonucu (`resolutions`) olmayan market atlanir; "Up degilse Down"
    varsayimi yapilmaz.
  - Sifir PnL TEK BIR SEY anlatir: `ShadowResult.pnl` islem olmadiginda
    `None`'dir ve `status` hangi sifir oldugunu soyler (bkz. ShadowStatus).

**Bir market ya butunuyle simule edilir ya da hic edilmez.** Emirlerden
biri yeniden kurulamiyorsa market komple atlanir; yarim simule edilmis bir
market, eksik kolun kotumser mi iyimser mi oldugu bilinmeden PnL'e girerdi.


DEFTER KAPSAMASI - ARSIVIN IKI OZELLIGI
=======================================

`docs/LIVE_VERIFICATION.md` 1.2:

  - Bir token icin ardisik iki ornekleme aninda satir OLMAMASI
    "toplanmadi" degil **"defter degismedi"** demektir. Yani token bazli
    bosluk BILGIDIR ve atlama sebebi degildir; o boslukta gecerli defter
    bosluktan onceki son satirdir.
  - Ama abonelik yenilemeleri ~10 saniyelik GERCEK bir kor nokta birakir
    ve bu, tek token'in susmasindan ayirt edilebilir: yenileme boslugu
    **tum token'larda ayni anda** olur. O araliklarda defter degismis
    olabilir ve forward-fill YANLIS defteri yayar.

Bu yuzden TABLO GENELI kapsama kontrolu tek bir token'a degil, `books`
tablosunun TAMAMINA bakar: emrin yasadigi aralikta hicbir token'in satir
yazmadigi bir bosluk `max_book_blackout_s`'i asiyorsa market atlanir
(`reason=book_blackout`).

IKI AYRI SORU, IKI AYRI KONTROL
-------------------------------

Yukaridaki "tek token'in susmasi = defter degismedi" cumlesi YARIM
DOGRUDUR ve bu modulun ilk surumundeki TEK iyimser dolum yolu buydu. Tek
token'in susmasinin IKI sebebi var ve yalnizca biri zararsiz:

  (a) defter gercekten degismedi    -> forward-fill DOGRU
  (b) o token'in AKISI OLDU         -> forward-fill UYDURMA

Ikisi `books` tablosundan ayirt EDILEMEZ: yokluk ancak SEBEBI bilindiginde
bilgidir. Ustelik (b), tablo geneli kararma kontrolunden temiz gecer -
baska 47 token yaziyorsa tablo susmus degildir. Somut zarar: TOKEN_UP
T+0'da susuyor, strateji T+600'de 0.40'a emir koyuyor, bayat goruntu o
seviyede 20 hisse gosteriyor ama gercek seviyede 5.000 var; tape'teki 0.40
satisi bizi dolduruyor - arsivin desteklemedigi bir dolum.

Bu yuzden AYRI bir PER-TOKEN kontrol var: `max_book_staleness_s`. Emir
anindaki goruntu bu yastan eskiyse market atlanir (`reason=stale_book`).
Tablo geneli kontrol GENISLETILMEDI - o, tablo geneli sessizligi olcuyor
ve dogru calisiyor. Bunlar iki ayri soru ve iki ayri kontrol istiyor.

Esik varsayilani 30,0 saniye: toplayicinin KENDI per-token sessizlik esigi
de 30,0 s (`collector.TOKEN_SILENCE_S`, `/api/health`'te
`silence_threshold_s` olarak yayinlaniyor). Ayni sayiyi kullanmak, "bir
token ne kadar susarsa dikkate deger" sorusuna sistemde TEK cevap
birakiyor. Bilinen maliyeti: henuz islem gormeyen marketlerin token'lari
mesru olarak dakikalarca susabiliyor (olculdu: 8/48 token, 90 saniye) ve
onlar da atlanir. Yon yine kotumser - o marketlerde zaten anlamli bir
dolum yok ve kayip KAPSAMA, uydurma kar degil.

Esik varsayilani 5.0 saniye: olculen turlar arasi medyan bosluk 1,003 s,
olculen yenileme boslugu 10,1 s - esik ikisinin arasinda duruyor. Cok
sakin bir piyasada 48 token'in HEPSI 5 saniye boyunca degismezse bu
kontrol yanlis alarm verir; maliyeti kapsama kaybidir, dogruluk kaybi
degil - yani yanilma yonu de bilincli.

`trades` icin ayri bir kapsama kontrolu YOK ve olamaz: islem bir OLAYDIR,
yoklugu kendini belgelemez. Toplayicinin o aralikta calistigini gosteren
tek kanit defter satirlaridir; bu yuzden islem kapsamasi defter
kapsamasindan cikarilir. Kararma kontrolu ayni zamanda "toplayici o sirada
kapaliydi" halini de yakalar.
"""
import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from polybot.core.types import Market
from polybot.pricing._guards import require_aware, require_finite, require_positive
from polybot.shadow.fees import (
    fee_rate_for,
    maker_fee,
    maker_rebate,
    rebate_rate_for,
    taker_fee,
)
from polybot.store.schema import MARKET_SELECT, market_from_row
from polybot.store.writer import Archive

log = logging.getLogger(__name__)

# Bkz. modul docstring'i, "DEFTER KAPSAMASI".
DEFAULT_MAX_BOOK_BLACKOUT_S = 5.0

# PER-TOKEN bayatlik siniri. Yukaridakinden AYRI bir soruyu cevaplar:
# blackout "tablo sustu mu", bu "BU TOKEN'in goruntusu ne kadar eski"
# diye sorar. 30,0 s, toplayicinin kendi per-token sessizlik esigiyle
# ayni (`collector.TOKEN_SILENCE_S`). Ithal EDILMIYOR: shadow katmaninin
# toplayiciya (httpx, websockets) bagimliligi olmamali; sayinin ayni
# olmasi gerektigi burada yazili.
DEFAULT_MAX_BOOK_STALENESS_S = 30.0

# Dolumdan sonra piyasanin ne kadar aleyhimize gittigini olcerken ileri
# bakilan sure. Market bundan once bitiyorsa isaretleme `range_end`'e
# CEKILIR (uzatilmaz): kapanistan sonra defter yoktur.
DEFAULT_ADVERSE_HORIZON_S = 60.0

# Fiyat seviyesi esitligi. CLOB fiyatlari 0.001 adiminda; 1e-9 ayni string'den
# gelen iki double'i esitler, komsu seviyeleri KARISTIRMAZ.
_PRICE_TOL = 1e-9

_SIDE_BUY = "buy"
_SIDE_SELL = "sell"
_OUTCOME_UP = "Up"
_OUTCOME_DOWN = "Down"


class SkipReason(StrEnum):
    """Bir marketi simule ETMEYI reddetme sebepleri.

    Her sebep ayri sayilir. Tek bir "atlandi" sayaci, "sonuc yok" ile
    "defter kararmasi"ni ayni gosterirdi; ikisi bambaska islerdir (biri
    sonuc toplayicinin, oteki toplayicinin sorunu).
    """
    UNKNOWN_MARKET = "unknown_market"
    AMBIGUOUS_MARKET = "ambiguous_market"
    NO_RESOLUTION = "no_resolution"
    BAD_OUTCOME = "bad_outcome"
    NO_BOOK_BEFORE_ORDER = "no_book_before_order"
    LEVEL_NOT_IN_BOOK = "level_not_in_book"
    BOOK_BLACKOUT = "book_blackout"
    STALE_BOOK = "stale_book"
    TRADE_SIDE_UNKNOWN = "trade_side_unknown"
    BAD_TRADE = "bad_trade"


class ShadowStatus(StrEnum):
    """Bir kosumun SONUC TURU - "sifir PnL" hangi sifir?

    `pnl == 0.0` tek basina uc ayri seyi anlatabilirdi ve insan onu
    "kenar yok" diye okurdu. Bu yuzden `pnl` islem olmadiginda `None`'dir
    ve buradaki deger NEDEN oldugunu soyler.
    """
    NO_MARKETS = "no_markets"        # hicbir market istenmedi
    ALL_SKIPPED = "all_skipped"      # istenen her market atlandi
    NO_ORDERS = "no_orders"          # market simule edildi, strateji emir koymadi
    NO_FILLS = "no_fills"            # emirler kondu, hicbiri dolmadi
    TRADED = "traded"                # gercek dolum var; pnl okunabilir


class FillChance(StrEnum):
    """Bir emrin dolmama SEBEBI - "dolum orani=0.000" HANGI sifir?

    OLCULEN KUSUR: canli bir kosumda 455 emrin 229'unda (%50,3) piyasa
    bizim seviyemizin ICINDEN gecti - yani gercekte DOLARDIK - ama motor
    yalnizca TAM seviyede basilan islemle doldurdugu icin `dolum
    orani=0.000` yazdi. Ayni sifir, birbirinden bagimsiz gerceklikleri
    tek satira cokuyordu (tam kume: `FILL_CHANCES`):

        "kimse gelmedi"        -> gercekten rekabetci degildik
        "herkes ustumuzden gecti" -> dolardik, motor saymadi
        "hic akis yoktu"       -> soru hic sorulmadi

    MOTORUN KARAMSARLIGI BILINCLI VE DEGISMIYOR (bkz. modul
    docstring'i, "Yalnizca TAM seviyemizde basilan islemler"): fazladan
    dolum uydurulmus kardir. Degisen tek sey, karamsarligin HANGI
    durumdan geldiginin GORUNMESI. Bu kovalar dolum modelini hicbir
    sekilde etkilemez.

    ONCELIK SIRASI - bir emir TAM OLARAK BIR kovaya duser ve kovalar
    yukaridan asagi denenir:
      AT_LEVEL        motorun dolum icin aradigi TEK durum olustu
      LEVEL_CROSSED   olusmadi ama seviyemizin ICINDEN gecen baski var
      NOT_COMPETITIVE bizi doldurabilecek yonde baski var, ama YANLIS
                      tarafta (fiyat bize gore kotu)
      WRONG_SIDE_FLOW o token'da islem var, ama hicbiri bizi
                      doldurabilecek YONDE degil
      NO_FLOW         emirden sonra o token'da HIC islem yok
    """
    AT_LEVEL = "tam_seviyemizde_baski"
    LEVEL_CROSSED = "seviyemiz_asildi"
    NOT_COMPETITIVE = "rekabetci_degildik"
    WRONG_SIDE_FLOW = "akis_var_yonu_yanlis"
    NO_FLOW = "hic_akis_yok"


# KOVALARIN TAM KUMESI VE RAPOR SIRASI - prosaya bir SAYI yerine bu demet
# yazilir. Bir `FillChance` uyesi eklenip buraya yazilmazsa test duser ve
# o kova hicbir raporda gorunmezdi.
FILL_CHANCES = (
    FillChance.AT_LEVEL,
    FillChance.LEVEL_CROSSED,
    FillChance.NOT_COMPETITIVE,
    FillChance.WRONG_SIDE_FLOW,
    FillChance.NO_FLOW,
)


@dataclass(frozen=True)
class OrderFillChance:
    """Tek bir emrin dolum SANSI - siniflama ve onu ureten iki olcu.

    IKI OLCU KOVADAN BAGIMSIZ VE HER ZAMAN HAM:
      `crossed_shares` seviyemizin ICINDEN gecen toplam hisse, yani
      gercekte doldurulabilecegimiz buyukluk; `nearest_gap` bizi
      doldurabilecek yondeki EN YAKIN baskinin YANLIS taraftaki fiyat
      uzakligi (dolar), boyle bir baski yoksa None.

    KENDI DIFFIMDE BULUNAN SESSIZLIK: ilk yazimda bu iki alan "kendi
    kovalarinin disinda" sifirlaniyordu. Kova `AT_LEVEL` oncelikli
    oldugu icin, hem tam seviyede baski goren HEM DE seviyesi asilan bir
    emrin asilan hacmi SESSIZCE DUSUYORDU ve alan `0.0` yaziyordu -
    yani olculmus bir buyukluk, olculmus bir SIFIR gibi gorunuyordu.
    Kova artik yalnizca BOLER; olculer ham durur.
    """
    market_id: str
    token_id: str
    side: str
    price: float
    chance: str
    crossed_shares: float
    nearest_gap: float | None


def fill_chance_counts(
    chances: Sequence[OrderFillChance]
) -> dict[str, int]:
    """Kova -> emir sayisi. HER kova doner, BOS OLANLAR DA.

    Bos kovanin atlanmasi, raporu okuyan icin en degerli bilgiyi silerdi:
    olculen arsivde `AT_LEVEL` (motorun dolum icin aradigi TEK durum)
    455 emrin SIFIRINDA olusmustu ve o sifir, kuralin fiilen BAGLAYICI
    oldugunun kanitiydi.
    """
    counts = {str(name): 0 for name in FILL_CHANCES}
    for chance in chances:
        # Taninmayan bir kova SESSIZCE dusmez; `n`lerin toplami emir
        # sayisini tutmak zorunda.
        counts[chance.chance] = counts.get(chance.chance, 0) + 1
    return counts


@dataclass
class _Flow:
    """Tek bir emrin onunden gecen akisin biriktirilmis hali."""
    any_trade: bool = False
    at_level: bool = False
    crossed_shares: float = 0.0
    nearest_gap: float | None = None


@dataclass(frozen=True)
class MakerOrder:
    """Simule edilecek maker emri. GONDERILMEZ, yalnizca yeniden kurulur."""
    market_id: str
    token_id: str
    side: str                 # "buy" (bid) | "sell" (ask)
    price: float              # 0 < price < 1, hisse basina dolar
    size: float               # hisse
    placed_at: datetime       # timezone-aware


@dataclass(frozen=True)
class ShadowFill:
    """Gerceklesmis kismi ya da tam dolum.

    `queue_ahead_at_placement` DENETIM icindir: bir dolum sasirtici
    geldiginde kuyrugun ne kadar oldugunu tekrar hesaplamadan gormek
    gerekir.
    """
    ts: datetime
    market_id: str
    token_id: str
    side: str
    price: float
    shares: float
    queue_ahead_at_placement: float


@dataclass(frozen=True)
class ShadowResult:
    """Bir replay kosumunun tam muhasebesi.

    SAYILAR AYRI SORULARI CEVAPLAR, bilerek:
      - `pnl` yalnizca DOLUM VARSA bir sayidir; yoksa `None`.
      - `gross_pnl` ucret ve rebate ICERMEZ; `pnl` icerir. Rebate
        modellenmis bir buyukluktur (asagiya bkz.), ayri durdugu icin
        okuyucu onu sifirlayip sonuca tekrar bakabilir.
      - `fill_rate` hic emir konmadiysa `None`; 0.0 "kondu ve dolmadi"
        demektir.
      - `adverse_selection_bps` hicbir dolum isaretlenemediyse `None`;
        0.0 "aleyhte hareket yok" demektir.
      - `skipped` sebep -> sayi. Karli bir kosumda da doludur ve okunmali.
    """
    trades: tuple[ShadowFill, ...]
    markets_requested: int
    markets_simulated: int
    markets_without_orders: int
    skipped: Mapping[str, int]
    orders_placed: int
    orders_filled: int
    shares_placed: float
    shares_filled: float
    gross_pnl: float
    fees_paid: float
    rebates: float
    pnl: float | None
    fill_rate: float | None
    adverse_selection_bps: float | None
    adverse_marks_missing: int
    # EMIR BASINA DOLUM SANSI - `fill_rate`in YANINDA, yerine DEGIL.
    # `fill_rate=0.000` tek basina "kimse gelmedi" ile "herkes
    # ustumuzden gecti"yi ayni gosterir; bkz. `FillChance`. Yalnizca
    # SIMULE EDILEN marketlerin emirleri buraya girer: atlanan bir
    # marketin emrine hukum vermek, hic bakilmamis bir markete hukum
    # vermek olurdu.
    fill_chances: tuple[OrderFillChance, ...] = ()

    @property
    def skipped_total(self) -> int:
        return sum(self.skipped.values())

    @property
    def status(self) -> ShadowStatus:
        """Bkz. ShadowStatus. Sifirin hangi sifir oldugunu soyler."""
        if self.markets_requested == 0:
            return ShadowStatus.NO_MARKETS
        if self.shares_filled > 0.0:
            return ShadowStatus.TRADED
        if self.orders_placed > 0:
            return ShadowStatus.NO_FILLS
        if self.markets_simulated + self.markets_without_orders > 0:
            return ShadowStatus.NO_ORDERS
        return ShadowStatus.ALL_SKIPPED

    def describe(self) -> str:
        """Insanin tek satirda "bu sifir hangi sifir" diyebilecegi ozet."""
        pnl = "yok" if self.pnl is None else f"{self.pnl:+.4f}"
        skips = ", ".join(f"{k}={v}" for k, v in sorted(self.skipped.items()))
        return (
            f"status={self.status.value} pnl={pnl} "
            f"market={self.markets_simulated}/{self.markets_requested} simule "
            f"(emirsiz={self.markets_without_orders}, "
            f"atlanan={self.skipped_total}"
            + (f": {skips}" if skips else "")
            + f") emir={self.orders_filled}/{self.orders_placed} dolan "
            f"hisse={self.shares_filled:g}/{self.shares_placed:g}"
            # SIFIRIN HANGI SIFIR OLDUGU HER ZAMAN YAZILIR, dolum olsa
            # da olmasa da: bir "kar" kosumunda da emirlerin cogunun
            # ustunden gecilmis olabilir ve bu, olculen PnL'in hangi alt
            # kumeden geldigini soyler.
            + " dolum sansi: "
            + ", ".join(f"{k}={v}"
                        for k, v in fill_chance_counts(
                            self.fill_chances).items())
        )


@runtime_checkable
class Strategy(Protocol):
    """Market basina maker emri ureten strateji.

    Arsiv VERILMEZ: motorun isi doldurmak, stratejinin isi karar vermek.
    Fiyatlamaya ihtiyaci olan bir strateji kendi `Archive` referansini
    tutar (bkz. `pricing.fair_value.compute_fair_value`).
    """

    def orders_for(self, market: Market) -> Sequence[MakerOrder]:
        ...


class _SkipMarket(Exception):
    """Ic kontrol akisi: bu market simule edilemez."""

    def __init__(self, reason: SkipReason, detail: str = "") -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.detail = detail


@dataclass
class _Level:
    """Bir defter tarafi: fiyat -> hacim."""
    sizes: dict[float, float]

    def best(self, side: str) -> float | None:
        if not self.sizes:
            return None
        return max(self.sizes) if side == _SIDE_BUY else min(self.sizes)

    def size_at(self, price: float) -> float | None:
        for level_price, size in self.sizes.items():
            if abs(level_price - price) <= _PRICE_TOL:
                return size
        return None


# SUTUN LISTESI TEK KAYNAKTAN (`store.schema.MARKET_SELECT`). Elle
# yazilmis dort kopya siralari AYRISMISTI; bkz. `MARKET_COLUMNS` yorumu.
_MARKET_SQL = f"{MARKET_SELECT} WHERE market_id = ?"

_BOOK_AT_SQL = (
    "SELECT ts, side, price, size FROM books "
    "WHERE token_id = ? AND ts = ("
    "SELECT max(ts) FROM books WHERE token_id = ? AND ts <= ?)"
)

_TRADES_SQL = (
    "SELECT ts, token_id, price, size, side FROM trades "
    "WHERE token_id IN (?, ?) AND ts >= ? AND ts <= ? ORDER BY ts"
)


class ShadowEngine:
    """Arsivi yeniden oynatip maker dolumlarini simule eder."""

    def __init__(
        self,
        archive: Archive,
        *,
        category: str = "crypto",
        max_book_blackout_s: float = DEFAULT_MAX_BOOK_BLACKOUT_S,
        max_book_staleness_s: float = DEFAULT_MAX_BOOK_STALENESS_S,
        adverse_horizon_s: float = DEFAULT_ADVERSE_HORIZON_S,
        fee_rate: float | None = None,
        rebate_rate: float | None = None,
    ) -> None:
        """`category` bilinmiyorsa KURULUSTA KeyError - sessiz sifir ucret yok.

        `fee_rate` / `rebate_rate` yalnizca duyarlilik analizi icindir
        (ornegin rebate'i 0 yapip sonuca tekrar bakmak). Verilmezlerse
        olculmus kategori oranlari kullanilir.
        """
        self._archive = archive
        self._category = category
        self._fee_rate = fee_rate_for(category) if fee_rate is None else fee_rate
        self._rebate_rate = (
            rebate_rate_for(category) if rebate_rate is None else rebate_rate)
        require_positive(max_book_blackout_s, "max_book_blackout_s")
        require_positive(max_book_staleness_s, "max_book_staleness_s")
        require_positive(adverse_horizon_s, "adverse_horizon_s")
        # Oranlar `taker_fee`/`maker_rebate` icinde de dogrulanir; burada
        # erken patlamalari icin: bozuk oranla kosan bir replay'in sonucu
        # yalnizca sayilarda gorunurdu.
        require_finite(self._fee_rate, "fee_rate")
        require_finite(self._rebate_rate, "rebate_rate")
        if self._fee_rate < 0.0:
            raise ValueError(f"fee_rate negatif olamaz: {self._fee_rate}")
        if not 0.0 <= self._rebate_rate <= 1.0:
            raise ValueError(
                f"rebate_rate 0 ile 1 arasinda olmali: {self._rebate_rate}")
        self._max_book_blackout_s = float(max_book_blackout_s)
        self._max_book_staleness_s = float(max_book_staleness_s)
        self._adverse_horizon_s = float(adverse_horizon_s)

    # ------------------------------------------------------------- public

    def replay(
        self,
        strategy: Strategy,
        market_ids: Sequence[str],
    ) -> ShadowResult:
        """Verilen marketleri sirayla simule eder.

        Atlanan market SAYILIR ve loglanir; PnL'e hicbir sey katmaz.
        """
        ids = list(market_ids)
        seen: set[str] = set()
        for market_id in ids:
            if market_id in seen:
                # Ayni market iki kez simule edilseydi PnL'i de iki kez
                # sayardi ve toplam gercekten iki kat gorunurdu.
                raise ValueError(f"market_ids tekrar iceriyor: {market_id!r}")
            seen.add(market_id)

        fills: list[ShadowFill] = []
        chances: list[OrderFillChance] = []
        skipped: dict[str, int] = {}
        markets_simulated = 0
        markets_without_orders = 0
        orders_placed = 0
        shares_placed = 0.0
        gross_pnl = 0.0
        fees_paid = 0.0
        rebates = 0.0
        adverse_weighted = 0.0
        adverse_weight = 0.0
        marks_missing = 0

        for market_id in ids:
            try:
                market = self._load_market(market_id)
                outcome = self._load_outcome(market)
                orders = tuple(strategy.orders_for(market))
                self._validate_orders(market, orders)
                if not orders:
                    # VERI SORUNU DEGIL, KARAR. Ayri sayilir; atlama
                    # sayacina karissaydi "veri yoktu" diye okunurdu.
                    markets_without_orders += 1
                    continue
                market_fills, market_chances = self._simulate(market, orders)
            except _SkipMarket as skip:
                skipped[skip.reason.value] = skipped.get(skip.reason.value, 0) + 1
                log.warning(
                    "shadow market simule EDILMEDI [reason=%s] market=%s%s",
                    skip.reason.value, market_id,
                    f" {skip.detail}" if skip.detail else "",
                )
                continue

            markets_simulated += 1
            orders_placed += len(orders)
            shares_placed += sum(o.size for o in orders)
            fills.extend(market_fills)
            chances.extend(market_chances)
            cash, market_fees, market_rebates = self._settle(
                market, outcome, market_fills)
            gross_pnl += cash
            fees_paid += market_fees
            rebates += market_rebates
            weighted, weight, missing = self._adverse_selection(
                market, market_fills)
            adverse_weighted += weighted
            adverse_weight += weight
            marks_missing += missing

        shares_filled = sum(f.shares for f in fills)
        filled_orders = len({(f.market_id, f.token_id, f.side, f.price)
                             for f in fills})
        # OLCULEMEYEN METRIK SAYI DONDURMEZ. 0.0 "aleyhte hareket yok"
        # demektir; isaretlenebilen hicbir dolum yokken bunu yazmak
        # olculmemis bir iyi haber uydurmak olurdu.
        adverse = (None if adverse_weight <= 0.0
                   else adverse_weighted / adverse_weight)
        return ShadowResult(
            trades=tuple(fills),
            markets_requested=len(ids),
            markets_simulated=markets_simulated,
            markets_without_orders=markets_without_orders,
            skipped=MappingProxyType(dict(skipped)),
            orders_placed=orders_placed,
            orders_filled=filled_orders,
            shares_placed=shares_placed,
            shares_filled=shares_filled,
            gross_pnl=gross_pnl,
            fees_paid=fees_paid,
            rebates=rebates,
            # DOLUM YOKSA SAYI YOK. 0.0 donseydi "islem oldu, sifirda
            # kapandi" ile "hic islem olmadi" ayni gorunurdu.
            pnl=None if shares_filled <= 0.0
            else gross_pnl - fees_paid + rebates,
            # EMIR YOKSA ORAN YOK. 0.0 "kondu ve dolmadi" demektir.
            fill_rate=None if shares_placed <= 0.0
            else shares_filled / shares_placed,
            adverse_selection_bps=adverse,
            adverse_marks_missing=marks_missing,
            fill_chances=tuple(chances),
        )

    # ------------------------------------------------------- arsiv okuma

    def _load_market(self, market_id: str) -> Market:
        rows = self._archive.query_params(_MARKET_SQL, [market_id])
        if not rows:
            raise _SkipMarket(SkipReason.UNKNOWN_MARKET)
        if len(rows) > 1:
            # `markets`'in PK'si slug; ayni market_id iki slug altinda
            # durabilir. Birini secmek hangi araligin dogru oldugunu TAHMIN
            # etmek olurdu ve yanlis secim PnL'i sessizce degistirirdi.
            raise _SkipMarket(
                SkipReason.AMBIGUOUS_MARKET,
                f"{len(rows)} satir: {sorted(r[1] for r in rows)}")
        # SATIR ADLARLA COZULUR, konumla DEGIL.
        return market_from_row(rows[0])

    def _load_outcome(self, market: Market) -> str:
        """`resolutions.outcome`. Yoksa ya da taninmiyorsa market ATLANIR.

        "Up degilse Down'dur" yazmak ayartici ve yanlistir: taninmayan bir
        deger o zaman sessizce bir bahse donusur ve yarisi dogru cikardi.
        """
        rows = self._archive.query_params(
            "SELECT outcome FROM resolutions WHERE market_id = ?",
            [market.market_id])
        if not rows:
            raise _SkipMarket(SkipReason.NO_RESOLUTION, f"slug={market.slug}")
        outcome = rows[0][0]
        if outcome not in (_OUTCOME_UP, _OUTCOME_DOWN):
            raise _SkipMarket(SkipReason.BAD_OUTCOME, f"outcome={outcome!r}")
        return outcome

    def _book_at(
        self, token_id: str, at: datetime
    ) -> tuple[datetime, _Level, _Level] | None:
        """`at` aninda GECERLI defter: (goruntu_ts, bids, asks); yoksa None.

        GORUNTUNUN ZAMAN DAMGASI DA DONER ve bu zorunludur: forward-fill'in
        mesru olup olmadigi goruntunun YASINA baglidir ve bu fonksiyon o
        karari VERMEZ - cagirani verir, cunku iki cagiranin dogru cevabi
        farkli. Kuyruk okumasi bayat goruntude MARKETI ATLAR; isaretleme
        (adverse selection) yalnizca O DOLUMU olculemedi sayar.

        Bilinmeyen bir `side` degeri ValueError'dir, sessizce bir tarafa
        YONLENDIRILMEZ. Bugun bu kolonu yalnizca `writer.py` yaziyor ve
        "bid"/"ask" yaziyor; ama beklenmedik bir deger asks'e dusseydi ALIS
        tarafi bos gorunur, her alis emri "defteri iyilestiriyor" sayilir ve
        her bid bedava on sira alirdi - yani bir sema degisikligi kendini
        KAR olarak gosterirdi.
        """
        rows = self._archive.query_params(_BOOK_AT_SQL, [token_id, token_id, at])
        if not rows:
            return None
        bids: dict[float, float] = {}
        asks: dict[float, float] = {}
        snapshot_ts = rows[0][0]
        for ts, side, price, size in rows:
            if side == "bid":
                bids[float(price)] = float(size)
            elif side == "ask":
                asks[float(price)] = float(size)
            else:
                raise ValueError(
                    f"books.side taninmiyor: {side!r} (token={token_id!r}, "
                    f"ts={ts}); beklenen 'bid' ya da 'ask'"
                )
        return snapshot_ts, _Level(bids), _Level(asks)

    def _book_blackout_s(self, start: datetime, end: datetime) -> float | None:
        """[start, end] icinde TUM token'larin ayni anda sustugu en uzun bosluk.

        Esigi asan bir bosluk varsa suresini, yoksa None doner. Tek token'in
        susmasi buraya GIRMEZ - o "defter degismedi" demektir (docs 1.2).
        """
        anchor_rows = self._archive.query_params(
            "SELECT max(ts) FROM books WHERE ts <= ?", [start])
        anchor = anchor_rows[0][0] if anchor_rows else None
        if anchor is None:
            # Emir anindan once hicbir defter satiri yok: kapsama HIC
            # kurulmamis. "Bosluk yok" demek, veri olmayan yeri temiz
            # saymak olurdu.
            return math.inf
        points = [anchor]
        points.extend(row[0] for row in self._archive.query_params(
            "SELECT DISTINCT ts FROM books WHERE ts > ? AND ts <= ? ORDER BY ts",
            [start, end]))
        worst = 0.0
        for prev, cur in zip(points, points[1:], strict=False):
            worst = max(worst, (cur - prev).total_seconds())
        # Son satirdan market kapanisina kadar olan sure de bir bosluktur:
        # arsiv market bitmeden tukeniyorsa kalan sure BILINMIYORDUR.
        worst = max(worst, (end - points[-1]).total_seconds())
        return worst if worst > self._max_book_blackout_s else None

    # ----------------------------------------------------- emir dogrulama

    def _validate_orders(
        self, market: Market, orders: Sequence[MakerOrder]
    ) -> None:
        """Bozuk emir VERI eksigi degil KOD hatasidir -> ValueError.

        Atlanip sayilsaydi bir strateji hatasi "veri yoktu" diye
        raporlanirdi: sayac o zaman sorulmayan soruyu cevaplardi.
        """
        levels: set[tuple[str, str, float]] = set()
        for order in orders:
            if order.market_id != market.market_id:
                raise ValueError(
                    f"emir market_id {order.market_id!r} simule edilen "
                    f"market {market.market_id!r} ile eslesmiyor")
            if order.token_id not in (market.token_up, market.token_down):
                raise ValueError(
                    f"emir token_id {order.token_id!r} bu markete ait degil "
                    f"({market.token_up!r} / {market.token_down!r})")
            if order.side not in (_SIDE_BUY, _SIDE_SELL):
                raise ValueError(
                    f"emir side {order.side!r} olamaz: "
                    f"{_SIDE_BUY!r} ya da {_SIDE_SELL!r}")
            price = float(order.price)
            require_finite(price, "emir fiyati")
            if not 0.0 < price < 1.0:
                raise ValueError(
                    f"emir fiyati 0 ile 1 arasinda olmali (uclar haric): {price}")
            require_positive(float(order.size), "emir size")
            require_aware(order.placed_at, "emir placed_at")
            if order.placed_at > market.range_end:
                raise ValueError(
                    f"emir placed_at market range_end'inden sonra: "
                    f"{order.placed_at.isoformat()} > "
                    f"{market.range_end.isoformat()}")
            key = (order.token_id, order.side, price)
            if key in levels:
                # Bagimsiz simule edilselerdi ikisi de AYNI hacimle dolardi -
                # kuyruk modelinin engellemek icin var oldugu cift sayim.
                raise ValueError(
                    f"ayni seviyede iki emir var: token={order.token_id!r} "
                    f"side={order.side!r} price={price}")
            levels.add(key)

    # ----------------------------------------------------------- simulasyon

    def _simulate(
        self, market: Market, orders: Sequence[MakerOrder]
    ) -> tuple[list[ShadowFill], list[OrderFillChance]]:
        """Tek marketin dolumlari VE emir basina dolum sansi siniflamasi.

        IKI CIKTI, IKI AYRI SORU: birincisi "ne doldu", ikincisi
        "dolmadiysa NEDEN dolmadi" (bkz. `FillChance`). Ikinci cikti
        birincisini hicbir sekilde ETKILEMEZ - siniflama ayri bir
        biriktiricide toplanir ve dolum dali ona bakmaz. Yeniden
        kurulamiyorsa `_SkipMarket`.
        """
        start = min(o.placed_at for o in orders)
        blackout = self._book_blackout_s(start, market.range_end)
        if blackout is not None:
            raise _SkipMarket(
                SkipReason.BOOK_BLACKOUT,
                f"tum token'lar {blackout:.1f}s sustu "
                f"(esik {self._max_book_blackout_s:.1f}s)")

        # ASAGIDAKI `break`IN DAYANDIGI DEGISMEZ. Bir islem en fazla TEK
        # emri ilgilendirir; bu yalnizca ayni (token, side, price) uclusunde
        # iki emir OLMADIGI icin dogrudur. `_validate_orders` bunu zorunlu
        # kiliyor ama bagimlilik uzaktan ve sessiz: kural gevsetilse ikinci
        # emrin kuyrugu azalmayi birakir ve o emir ERKEN dolar - yani
        # dogrulamanin gevsemesi kendini KAR olarak gosterirdi. Bu yuzden
        # degismez, ona GUVENEN yerde de kontrol ediliyor.
        levels = {(o.token_id, o.side, float(o.price)) for o in orders}
        if len(levels) != len(orders):
            raise ValueError(
                "ayni seviyede birden cok emir var; kuyruk tuketimi "
                f"emir basina tekildir (emir={len(orders)}, "
                f"seviye={len(levels)})")
        queue = {id(o): self._queue_ahead(o) for o in orders}
        # Kuyruk tuketildikce azaliyor; baslangic degeri AYRICA saklanir.
        # Dolum kaydinda "kuyruk bastan 0'di" ile "kuyruk bu ana kadar
        # tukendi" ayni gorunmemeli - denetimin tek ipucu bu alan.
        initial_queue = dict(queue)
        remaining = {id(o): float(o.size) for o in orders}
        fills: list[ShadowFill] = []
        # SINIFLAMA AYRI DEFTERDE. Dolum dali buraya bakmaz ve buradan
        # hicbir sey okumaz; boylece "gorunurluk ekledik" cumlesi bir
        # iddia degil, kodun sekli olur.
        flow = {id(o): _Flow() for o in orders}

        rows = self._archive.query_params(
            _TRADES_SQL,
            [market.token_up, market.token_down, start, market.range_end])
        for ts, token_id, price, size, side in rows:
            taker = self._taker_side(side)
            trade_price, trade_size = float(price), float(size)
            if (not math.isfinite(trade_price) or not math.isfinite(trade_size)
                    or trade_size <= 0.0):
                raise _SkipMarket(
                    SkipReason.BAD_TRADE,
                    f"ts={ts} price={price!r} size={size!r}")
            for order in orders:
                if order.token_id != token_id or ts < order.placed_at:
                    continue
                self._note_flow(order, taker, trade_price, trade_size,
                                flow[id(order)])
            for order in orders:
                if order.token_id != token_id or ts < order.placed_at:
                    continue
                if not self._consumes(order, taker, trade_price):
                    continue
                key = id(order)
                left = trade_size
                if queue[key] > 0.0:
                    eaten = min(queue[key], left)
                    queue[key] -= eaten
                    left -= eaten
                if left <= 0.0 or remaining[key] <= 0.0:
                    break
                shares = min(left, remaining[key])
                remaining[key] -= shares
                fills.append(ShadowFill(
                    ts=ts, market_id=market.market_id, token_id=token_id,
                    side=order.side, price=float(order.price), shares=shares,
                    queue_ahead_at_placement=initial_queue[key],
                ))
                break
        return fills, [self._classify(o, flow[id(o)]) for o in orders]

    @staticmethod
    def _note_flow(
        order: MakerOrder, taker_side: str, trade_price: float,
        trade_size: float, flow: _Flow,
    ) -> None:
        """Bu islemi emrin dolum sansi defterine isler. DOLUMU ETKILEMEZ.

        `_consumes` ile AYNI YON KURALI (maker alisi taker SATISIYLA,
        maker satisi taker ALISIYLA dolar) ama fiyat karsilastirmasi
        GENISTIR: `_consumes` yalnizca TAM seviyeye bakar, burasi
        seviyenin ICINDEN gecen baskiyi da goruyor. Iki fonksiyonun ayri
        durmasi bilincli - biri motorun dolum KURALI, oteki o kuralin
        NEYI ATTIGININ olcusu.
        """
        flow.any_trade = True
        price = float(order.price)
        if order.side == _SIDE_BUY and taker_side != _SIDE_SELL:
            return
        if order.side == _SIDE_SELL and taker_side != _SIDE_BUY:
            return
        # Buraya gelen her islem bizi doldurabilecek YONDE.
        if abs(trade_price - price) <= _PRICE_TOL:
            flow.at_level = True
            return
        # Alis emrinde DAHA DUSUK, satis emrinde DAHA YUKSEK fiyatta
        # basilan bir islem, fiyat onceligi geregi bizi doldurmus
        # olmaliydi: seviyemiz ASILDI.
        crossed = (trade_price < price if order.side == _SIDE_BUY
                   else trade_price > price)
        if crossed:
            flow.crossed_shares += trade_size
            return
        gap = abs(trade_price - price)
        if flow.nearest_gap is None or gap < flow.nearest_gap:
            flow.nearest_gap = gap

    @staticmethod
    def _classify(order: MakerOrder, flow: _Flow) -> OrderFillChance:
        """Emrin dolum sansi kovasi. Oncelik sirasi `FillChance`ta yazili.

        KOVA SECIMI OLCULERI ETKILEMEZ: `crossed_shares` ve
        `nearest_gap` ham olarak tasinir (bkz. `OrderFillChance`).
        """
        if flow.at_level:
            chance = FillChance.AT_LEVEL
        elif flow.crossed_shares > 0.0:
            chance = FillChance.LEVEL_CROSSED
        elif flow.nearest_gap is not None:
            chance = FillChance.NOT_COMPETITIVE
        elif flow.any_trade:
            chance = FillChance.WRONG_SIDE_FLOW
        else:
            chance = FillChance.NO_FLOW
        return OrderFillChance(
            market_id=order.market_id,
            token_id=order.token_id,
            side=order.side,
            price=float(order.price),
            chance=str(chance),
            # KOVA BOLER, OLCUYU KIRPMAZ: bkz. `OrderFillChance`.
            crossed_shares=flow.crossed_shares,
            nearest_gap=flow.nearest_gap,
        )

    def _queue_ahead(self, order: MakerOrder) -> float:
        """Emrin onundeki hacim. Okunamiyorsa `_SkipMarket`.

        BES AYRI DURUM, BES AYRI CEVAP:
          - defteri hic goremedik            -> ATLA (0 demek iyimserlik)
          - gordugumuz goruntu COK ESKI      -> ATLA (bkz. asagisi)
          - emir defteri IYILESTIRIYOR       -> 0 (cikarim degil, tanim)
          - seviye defterde var              -> o seviyenin hacmi
          - seviye defterde YOK ve daha kotu -> ATLA (bedava on sira olurdu)

        BAYATLIK SINIRI, TABLO GENELI KARARMA KONTROLUNDEN AYRIDIR ve ayri
        olmak ZORUNDADIR. Kararma kontrolu "hicbir token yazmadi mi" diye
        sorar; bu, "BU token'in goruntusu ne kadar eski" diye sorar. Tek bir
        token'in akisi oldugunde birincisi temiz gecer (oteki 47 token
        yaziyor) ve forward-fill keyfi yasta bir goruntuyu canli defter gibi
        sunar - bu modulun arsivin desteklemedigi bir dolum uretebildigi TEK
        yoluydu.
        """
        book = self._book_at(order.token_id, order.placed_at)
        if book is None:
            raise _SkipMarket(
                SkipReason.NO_BOOK_BEFORE_ORDER,
                f"token={order.token_id} at={order.placed_at.isoformat()}")
        snapshot_ts, bids, asks = book
        age_s = (order.placed_at - snapshot_ts).total_seconds()
        if age_s > self._max_book_staleness_s:
            raise _SkipMarket(
                SkipReason.STALE_BOOK,
                f"token={order.token_id} goruntu {age_s:.1f}s eski "
                f"(esik {self._max_book_staleness_s:.1f}s), "
                f"ts={snapshot_ts}")
        side_levels = bids if order.side == _SIDE_BUY else asks
        price = float(order.price)
        best = side_levels.best(order.side)
        improves = best is None or (
            price > best + _PRICE_TOL if order.side == _SIDE_BUY
            else price < best - _PRICE_TOL)
        if improves:
            return 0.0
        size = side_levels.size_at(price)
        if size is None:
            raise _SkipMarket(
                SkipReason.LEVEL_NOT_IN_BOOK,
                f"token={order.token_id} side={order.side} price={price}")
        return size

    @staticmethod
    def _taker_side(raw: object) -> str:
        """Islem tape'indeki `side`, TAKER'in yonu olarak okunur.

        Okunamayan tek bir yon butun tape'i yorumlanamaz kilar: o islem ya
        kuyrugumuzu tuketti ya tuketmedi ve ikisi arasinda secim yapmak ya
        dolum uydurmak ya dolum saklamaktir. Bu yuzden market ATLANIR -
        "yon bilinmiyorsa yok say" dali tam olarak sessizlesen bir daldir.
        """
        if isinstance(raw, str):
            normal = raw.strip().upper()
            if normal == "BUY":
                return _SIDE_BUY
            if normal == "SELL":
                return _SIDE_SELL
        raise _SkipMarket(SkipReason.TRADE_SIDE_UNKNOWN, f"side={raw!r}")

    @staticmethod
    def _consumes(order: MakerOrder, taker_side: str, trade_price: float) -> bool:
        """Bu islem bizim seviyemizi tuketir mi?

        Maker alisi (bid) ancak taker SATISIYLA, maker satisi (ask) ancak
        taker ALISIYLA dolar. Fiyat TAM seviyemizde olmali: seviyemizin
        icinden gecen ama orada basilmayan bir baski yok sayilir (kotumser
        yon, bkz. modul docstring'i).
        """
        if order.side == _SIDE_BUY and taker_side != _SIDE_SELL:
            return False
        if order.side == _SIDE_SELL and taker_side != _SIDE_BUY:
            return False
        return abs(trade_price - float(order.price)) <= _PRICE_TOL

    # ------------------------------------------------------------ muhasebe

    def _settle(
        self, market: Market, outcome: str, fills: Sequence[ShadowFill]
    ) -> tuple[float, float, float]:
        """(nakit, odenen ucret, alinan rebate).

        Kapanista pozisyon hisse basina 1 ya da 0 oder; hangi TOKEN'in
        odedigi sonuca gore belirlenir. Maker ucreti tam sifirdir ama
        `maker_fee` ile URETILIR, sabit yazilmaz: ucret politikasi
        degistiginde tek yerde degissin.

        REBATE MODELLENMISTIR, OLCULMEMISTIR. Gercekte toplanan taker
        ucretlerinin %20'si gun sonunda maker'lar arasinda hacme gore
        dagitiliyor; burada her dolum icin KARSI TARAFIN odedigi ucretin
        %20'si bize yazilir. Havuz payimiz gercekte bundan buyuk de kucuk
        de olabilir, yani hatanin YONU bilinmiyor - bu yuzden rebate
        `gross_pnl`'e karismaz, ayri alanda durur ve sifirlanabilir.
        """
        winner = market.token_up if outcome == _OUTCOME_UP else market.token_down
        cash = 0.0
        position: dict[str, float] = {}
        fees = 0.0
        rebates = 0.0
        for fill in fills:
            notional = fill.shares * fill.price
            if fill.side == _SIDE_BUY:
                cash -= notional
                position[fill.token_id] = position.get(fill.token_id, 0.0) + fill.shares
            else:
                cash += notional
                position[fill.token_id] = position.get(fill.token_id, 0.0) - fill.shares
            fees += maker_fee(fill.shares, fill.price)
            rebates += maker_rebate(
                taker_fee(fill.shares, fill.price, self._fee_rate),
                self._rebate_rate)
        for token_id, qty in position.items():
            cash += qty * (1.0 if token_id == winner else 0.0)
        return cash, fees, rebates

    def _adverse_selection(
        self, market: Market, fills: Sequence[ShadowFill]
    ) -> tuple[float, float, int]:
        """Dolumdan sonra piyasanin ALEYHIMIZE hareketi, bps (hacim agirlikli).

        Isaretleme: dolumdan `adverse_horizon_s` sonra (market daha once
        bitiyorsa `range_end`'de) o token'in defterinin ORTA fiyati. Bir
        taraf bossa orta fiyat YOKTUR: o dolum metrige girmez ve
        `adverse_marks_missing` ile SAYILIR. 0 bps yazmak "aleyhte hareket
        olmadi" demek olurdu - olculemeyenle olculmus sifiri ayni gosterirdi.

        Birim: 1 dolarlik nominal uzerinden bps, yani 0.01 dolarlik fiyat
        farki 100 bps. Isaret: POZITIF = aleyhte.

        (hacim*bps toplami, hacim toplami, isaretlenemeyen dolum sayisi)
        doner; ortalamayi `replay` butun marketler uzerinden alir.
        """
        weighted = 0.0
        weight = 0.0
        missing = 0
        for fill in fills:
            mid = self._mid_after(market, fill)
            if mid is None:
                missing += 1
                continue
            direction = 1.0 if fill.side == _SIDE_BUY else -1.0
            weighted += fill.shares * (-(mid - fill.price) * direction * 10_000.0)
            weight += fill.shares
        return weighted, weight, missing

    def _mid_after(self, market: Market, fill: ShadowFill) -> float | None:
        mark_at = min(fill.ts + timedelta(seconds=self._adverse_horizon_s),
                      market.range_end)
        book = self._book_at(fill.token_id, mark_at)
        if book is None:
            return None
        snapshot_ts, bids, asks = book
        # Burada market ATLANMAZ: dolum zaten olmus bitmis, geriye donup onu
        # yok saymak gecmisi degistirmek olurdu. Bayat bir goruntuden orta
        # fiyat uretmek ise olculmemis bir sayiyi olculmus gibi gostermek
        # olurdu - bu yuzden isaretleme YOK sayilir ve
        # `adverse_marks_missing` ile SAYILIR.
        if (mark_at - snapshot_ts).total_seconds() > self._max_book_staleness_s:
            return None
        best_bid = bids.best(_SIDE_BUY)
        best_ask = asks.best(_SIDE_SELL)
        if best_bid is None or best_ask is None:
            return None
        return (best_bid + best_ask) / 2.0
