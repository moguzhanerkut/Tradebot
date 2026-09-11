"""Strike'in iki okumasi - hangisinin dogru oldugu veriyle secilecek.

Resolution metni marketi "aralik basindaki fiyat" ile karsilastirir, ama
resolution kaynagi 60 saniyelik TWAP stream'idir. Iki okuma da savunulabilir
ve API bunu netlestirmiyor:

    SPOT_AT_OPEN : K = range_start anindaki (ya da oncesindeki son) nokta fiyat
    TWAP_AT_OPEN : K = [range_start - W, range_start] araliginin ortalamasi

Bu yuzden ikisi de uygulanir ve KODDA FAVORI SECILMEZ; varsayilan konvansiyon
da yoktur - sessiz bir varsayilan tahmini koda gomerdi. Gorev 7 hangisinin
gerceklesen sonuclari daha iyi acikladigini olcer.

Kullanilabilir tick yoksa None doner: uydurma strike, ondan turetilen her
fiyati bozar; fiyatlamayi atlamak dogru davranistir.
"""
from collections.abc import Sequence
from datetime import datetime, timedelta
from enum import Enum

from polybot.core.types import PriceTick


class StrikeConvention(Enum):
    """Resolution metninin iki savunulabilir okumasi."""

    SPOT_AT_OPEN = "spot_at_open"
    TWAP_AT_OPEN = "twap_at_open"


def strike_from_ticks(
    ticks: Sequence[PriceTick],
    range_start: datetime,
    window_s: float,
    convention: StrikeConvention,
) -> float | None:
    """Verilen tick'lerden strike fiyatini cikarir.

    `convention` zorunlu ve pozisyoneldir - varsayilani yoktur.

    TWAP dali [range_start - window_s, range_start] KAPALI araligindaki
    tick'lerin duz aritmetik ortalamasini alir; tick'ler duzenli araliklarla
    geldigi icin zaman agirlikli ortalamaya yakindir. Fark Gorev 7'de
    olculecek.

    Kullanilabilir tick yoksa None.
    """
    if window_s <= 0:
        raise ValueError(f"TWAP penceresi pozitif olmali: {window_s}")

    # Girdi sirasiz gelebilir; ts'e gore sirala (kararli sort, esit ts'lerde
    # girdi sirasi korunur).
    ordered = sorted(ticks, key=lambda tick: tick.ts)

    if convention is StrikeConvention.SPOT_AT_OPEN:
        before = [tick for tick in ordered if tick.ts <= range_start]
        return before[-1].price if before else None

    if convention is StrikeConvention.TWAP_AT_OPEN:
        window_start = range_start - timedelta(seconds=window_s)
        inside = [
            tick.price
            for tick in ordered
            if window_start <= tick.ts <= range_start
        ]
        return sum(inside) / len(inside) if inside else None

    raise ValueError(f"bilinmeyen strike konvansiyonu: {convention!r}")
