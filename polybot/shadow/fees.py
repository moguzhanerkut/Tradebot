"""Polymarket ucret modeli - canli dogrulanmis kapali form.

    fee = shares * feeRate * p * (1 - p)

Egri 50 sentte tepe yapar, uclarda sifira yaklasir ve 0.5 etrafinda
simetriktir. Kripto kategorisinde OLCULEN tavan 100 hisse basina 1.75
dolardir; `100 * rate * 0.25 = 1.75` denkleminden `rate = 0.07` cikar.
Sabit tahmin degil, olcumden turetilmistir.

MAKER SIFIR ODER. Ustelik toplanan taker ucretlerinin bir payini geri alir;
kripto icin bu oran %20'dir.

TASARIM KURALI - SESSIZ SIFIR YOK. Bir ucret fonksiyonunun uydurabilecegi
en tehlikeli cevap sifirdir: sifir ucret her stratejiyi karli gosterir ve
hicbir sey hata firlatmaz. Bu yuzden

  - bilinmeyen kategori `KeyError` firlatir, 0.0 DONMEZ (`fee_rate_for`),
  - dejenere girdi (NaN fiyat, negatif hisse, 1'in ustunde olasilik)
    `ValueError` firlatir - `p*(1-p)` bu degerlerde NEGATIF ya da NaN ucret
    uretir ve negatif bir ucret PnL'e gelir gibi girer,
  - `maker_fee` sabit 0.0 dondurur ama girdisini yine de DOGRULAR: ayni
    bozuk emrin taker tarafinda patlayip maker tarafinda temiz gorunmesi,
    hatanin hangi tarafta oldugunu gizlerdi,
  - ucret tablolari salt okunurdur; degistirilebilir olsalardi bir cagiran
    butun shadow sonuclarini sessizce yeniden fiyatlandirabilirdi.

`trades.fee_rate_bps` BILEREK KULLANILMIYOR. Arsivde bu alan var ama
anlami dogrulanmadi: `p*(1-p)` carpanindan ONCEKI taban oran mi, yoksa
dogrudan lineer bir oran mi? Ikisi 0.5 disinda her fiyatta farkli sonuc
verir. Dogrulanmamis bir alani kullanmak her ucreti sessizce degistirirdi;
bu yuzden model olculmus kategori oranini kullanir ve alan, anlami
dogrulanana kadar okunmaz.
"""
from collections.abc import Mapping
from types import MappingProxyType

from polybot.pricing._guards import require_finite

# Kategori -> `feeRate`. Kripto: olculen 1.75 $ / 100 hisse tavanindan.
FEE_RATES: Mapping[str, float] = MappingProxyType({
    "crypto": 0.07,
})

# Kategori -> toplanan taker ucretlerinin maker'lara dagitilan payi.
MAKER_REBATE_RATES: Mapping[str, float] = MappingProxyType({
    "crypto": 0.20,
})


def _require_probability(value: float, name: str) -> float:
    """0 ile 1 arasinda, NaN olmayan bir olasilik."""
    value = float(value)
    require_finite(value, name)
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{name} 0 ile 1 arasinda olmali: {value}")
    return value


def _require_non_negative(value: float, name: str) -> float:
    value = float(value)
    require_finite(value, name)
    if value < 0.0:
        raise ValueError(f"{name} negatif olamaz: {value}")
    return value


def fee_rate_for(category: str) -> float:
    """Kategorinin `feeRate`'i. Bilinmeyen kategori KeyError.

    `FEE_RATES.get(category, 0.0)` yazmak ayartici ve yanlistir: olculmemis
    bir kategori ucretsiz gorunur, yani en karli gorunen cevap ayni zamanda
    en az bilinen cevap olur.
    """
    try:
        return FEE_RATES[category]
    except KeyError:
        raise KeyError(
            f"ucret orani olculmemis kategori: {category!r} "
            f"(bilinenler: {sorted(FEE_RATES)})"
        ) from None


def rebate_rate_for(category: str) -> float:
    """Kategorinin maker rebate orani. Bilinmeyen kategori KeyError."""
    try:
        return MAKER_REBATE_RATES[category]
    except KeyError:
        raise KeyError(
            f"rebate orani olculmemis kategori: {category!r} "
            f"(bilinenler: {sorted(MAKER_REBATE_RATES)})"
        ) from None


def taker_fee(shares: float, price: float, fee_rate: float) -> float:
    """Taker'in odedigi ucret, dolar.

        fee = shares * fee_rate * price * (1 - price)

    `price` hisse basina dolar (0-1 arasi olasilik fiyati), `shares` hisse
    adedi, `fee_rate` kategorinin taban orani (`FEE_RATES`).
    """
    shares = _require_non_negative(shares, "shares")
    price = _require_probability(price, "price")
    fee_rate = _require_non_negative(fee_rate, "fee_rate")
    return shares * fee_rate * price * (1.0 - price)


def maker_fee(shares: float, price: float) -> float:
    """Maker'in odedigi ucret: TAM SIFIR (kripto kategorisi, canli dogrulandi).

    Girdi yine dogrulanir; bkz. modul docstring'i.
    """
    _require_non_negative(shares, "shares")
    _require_probability(price, "price")
    return 0.0


def maker_rebate(taker_fees_collected: float, rebate_rate: float) -> float:
    """Toplanan taker ucretlerinden maker'a donen pay, dolar.

    `rebate_rate` 0 ile 1 arasindadir. Negatif bir "toplanan ucret"
    reddedilir: gecseydi rebate PnL'den DUSER ve isaret hatasi kar gibi
    degil zarar gibi gorunup dikkat cekmezdi.
    """
    collected = _require_non_negative(taker_fees_collected,
                                      "taker_fees_collected")
    rate = _require_probability(rebate_rate, "rebate_rate")
    return collected * rate
