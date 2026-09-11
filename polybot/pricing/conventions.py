"""Strike'in iki okumasi - hangisinin dogru oldugu veriyle secilecek.

Resolution metni marketi "aralik basindaki fiyat" ile karsilastirir, ama
resolution kaynagi 60 saniyelik TWAP stream'idir. Iki okuma da savunulabilir
ve API bunu netlestirmiyor:

    SPOT_AT_OPEN : K = range_start anindaki (ya da oncesindeki son) nokta fiyat
    TWAP_AT_OPEN : K = [range_start - W, range_start] araliginin ortalamasi

Bu yuzden ikisi de uygulanir ve KODDA FAVORI SECILMEZ; varsayilan konvansiyon
da yoktur - sessiz bir varsayilan tahmini koda gomerdi. Gorev 7 hangisinin
gerceklesen sonuclari daha iyi acikladigini olcer.

VERI YETERLILIGI ESIKLERI. Iki konvansiyon da girdi seyreldiginde sessizce
bozulur, ustelik tam olarak Gorev 7'nin ayrima ihtiyac duydugu epizotlarda:

- Bayat spot: RTDS 40 dakika susarsa, `SPOT_AT_OPEN` 40 dakikalik fiyati
  guvenle strike diye doner ve o marketin tum `prob_up` degerleri ayni yonde
  yanlis cikar.
- Kapsamasiz TWAP: 60 saniyelik pencerede tek tick varsa uretilen "TWAP",
  `SPOT_AT_OPEN` ile SAYISAL OLARAK AYNIDIR. Gorev 7 bunu "iki konvansiyon
  ayni sonucu veriyor" diye kaydeder - oysa orada veri yoktur.

Bu yuzden `max_staleness_s` ve `min_ticks` acik PARAMETRELERDIR (config degil):
fiyatlama katmani saf kalir, politika cagirana aittir. Esik ihlalinde `None`
doner - strike uretmemek, kendinden emin yanlis bir strike uretmekten her zaman
iyidir; uydurma strike ondan turetilen her fiyati bozar.
"""
from collections.abc import Sequence
from datetime import datetime, timedelta
from enum import Enum

from polybot.core.types import PriceTick
from polybot.pricing._guards import require_aware, require_positive

# Ortalamanin gercekten bir ortalama olmasi icin gereken en az gozlem sayisi.
# 1 tick'lik bir "TWAP" tanimi geregi spot ile ayni sayidir; 2 en zayif esiktir
# ve yalnizca bu dejenerasyonu keser. Daha sikisi (ornegin %50 kapsama)
# kalibrasyon kararidir ve cagiran tarafindan verilir.
DEFAULT_MIN_TICKS = 2


class StrikeConvention(Enum):
    """Resolution metninin iki savunulabilir okumasi."""

    SPOT_AT_OPEN = "spot_at_open"
    TWAP_AT_OPEN = "twap_at_open"


def strike_from_ticks(
    ticks: Sequence[PriceTick],
    range_start: datetime,
    window_s: float,
    convention: StrikeConvention,
    *,
    max_staleness_s: float | None = None,
    min_ticks: int = DEFAULT_MIN_TICKS,
) -> float | None:
    """Verilen tick'lerden strike fiyatini cikarir.

    `convention` zorunlu ve pozisyoneldir - varsayilani yoktur.

    `max_staleness_s`: `range_start`'a en yakin tick bundan daha eskiyse strike
    uretilmez. `None` (varsayilan) "pencere kadar", yani `window_s` demektir:
    TWAP dali zaten kendi penceresiyle sinirlidir, ayni siniri spot dalina da
    koymak iki konvansiyonu karsilastirilabilir kilar ve buyulu bir sabit
    getirmez (15dk market icin 60s, 5dk market icin 30s). Sinir istemeyen
    cagiran `math.inf` verir - sessiz bir sinirsizlik yolu yoktur.

    `min_ticks`: yalnizca ORTALAMA ALAN dali baglar (`TWAP_AT_OPEN`);
    `SPOT_AT_OPEN` tanimi geregi tek tick kullanir.

    TWAP dali [range_start - window_s, range_start] KAPALI araligindaki
    tick'lerin duz aritmetik ortalamasini alir; tick'ler duzenli araliklarla
    geldigi icin zaman agirlikli ortalamaya yakindir. Fark Gorev 7'de
    olculecek; `min_ticks` bu yaklasimin dejenere oldugu hali keser.

    Kullanilabilir tick yoksa ya da esikler saglanmiyorsa `None`.
    """
    require_positive(window_s, "window_s")
    staleness_s = window_s if max_staleness_s is None else max_staleness_s
    require_positive(staleness_s, "max_staleness_s", allow_inf=True)
    if min_ticks < 1:
        raise ValueError(f"min_ticks en az 1 olmali: {min_ticks}")
    require_aware(range_start, "range_start")
    for tick in ticks:
        require_aware(tick.ts, "tick.ts")

    # Girdi sirasiz gelebilir; ts'e gore sirala (kararli sort, esit ts'lerde
    # girdi sirasi korunur).
    ordered = sorted(ticks, key=lambda tick: tick.ts)
    before = [tick for tick in ordered if tick.ts <= range_start]
    if not before:
        return None

    # Bayatlik kontrolu iki dal icin de ayni: aralik acilirken feed canli
    # olmali. Varsayilan esikte TWAP dali icin bu zaten saglanir (pencere
    # icindeki en yeni tick en fazla window_s eskidir), ama daha sikisini
    # isteyen cagiran ikisini birden sikilastirabilir.
    # total_seconds() ile karsilastirmak math.inf'i dogal olarak destekler;
    # timedelta(seconds=inf) OverflowError verirdi.
    if (range_start - before[-1].ts).total_seconds() > staleness_s:
        return None

    if convention is StrikeConvention.SPOT_AT_OPEN:
        return before[-1].price

    # Enum iki uyeli: geriye TWAP_AT_OPEN kalir. Ucuncu bir okuma eklenirse
    # kendi dalini burada acmali.
    window_start = range_start - timedelta(seconds=window_s)
    inside = [tick.price for tick in before if tick.ts >= window_start]
    if len(inside) < min_ticks:
        return None
    return sum(inside) / len(inside)
