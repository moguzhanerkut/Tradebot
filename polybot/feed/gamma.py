"""Market kesfi.

KRITIK: Gamma'nin endDate ve closed alanlari hizli up/down marketlerinde
guvenilmez (15dk'lik markete 24 saat sonrasi yazabiliyor). Otoriter
zamanlama slug icindeki unix epoch'tur.
"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from polybot.core.clock import twap_window_for, utc_now
from polybot.core.types import Market, Resolution

log = logging.getLogger(__name__)

# Varlik kodu sabit listeye baglanmaz: canli API bnb, zec gibi yeni varliklar
# icin de updown marketi aciyor. Hangi varliklarla ilgilendigimiz config.assets
# ile discover() icinde suzulur.
_SLUG_RE = re.compile(r"^([a-z0-9]+)-updown-(5m|15m)-(\d+)$")
_HORIZONS = {"5m": 300, "15m": 900}


def parse_slug(slug: str) -> tuple[str, int, int] | None:
    """Slug'i (varlik, ufuk_saniye, baslangic_epoch) olarak parse eder.

    Taninmayan format icin None doner.
    """
    m = _SLUG_RE.match(slug or "")
    if not m:
        return None
    asset, horizon, epoch = m.group(1), m.group(2), int(m.group(3))
    return asset, _HORIZONS[horizon], epoch


# Gamma outcome sirasi token sirasiyla eslesir: tokens[0] -> Up, tokens[1] -> Down.
_EXPECTED_OUTCOMES = ["Up", "Down"]


def _json_list(raw) -> list | None:
    """clobTokenIds / outcomes JSON string ya da liste olarak gelebilir.

    Liste disi her sey (ornegin '"ab"') None doner; aksi halde string
    karakterleri token id sanilir.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    return raw if isinstance(raw, list) else None


# TWAP penceresinin NEREDEN geldigi. Her biri AYRI BIR GERCEKLIK ve
# ayri bir insanin isi; eskiden altisi da tek bir `None`a iniyordu.
#
# NEDEN ONEMLI (senaryo): Polymarket bazi event'lerde
# `cryptoMarketConfig` yayinlamayi birakir ya da alani yeniden
# adlandirir. Her market SESSIZCE `twap_window_for(horizon_s)` = 60 ile
# fiyatlanir. Gercek pencere 120 sn ise `decided_at = range_end - 90`
# artik pencerenin ICINDEDIR, `settlement_moments` pencere-ONCESI
# dalini kullanir, `observed_mean_log` hic hesaplanmaz ve varyans
# YANLIS olur. Kapsama %100 kalir, hicbir sayac artmaz, hicbir log
# satiri dusmez - kanit kapisinin Brier'i sistematik olarak YANLIS
# FIYATLAR uzerinde olculur.
TWAP_MEASURED = "measured"          # market kendi penceresini yayinladi
TWAP_NO_CONFIG = "no_config"        # `cryptoMarketConfig` alani HIC yok
TWAP_BAD_CONFIG = "bad_config"      # var ama sozluk degil -> SEMA DEGISMIS
TWAP_NO_FIELD = "no_field"          # sozluk var, alan yok -> SEMA DEGISMIS
TWAP_BAD_TYPE = "bad_type"          # alan var, int degil -> SEMA DEGISMIS
TWAP_NOT_POSITIVE = "not_positive"  # int ama <= 0 -> sifira bolme

# BEKLENMEYEN sebepler: bunlarin biri bile "Gamma'nin semasi degisti"
# demektir ve GURULTULU olmalidir. `TWAP_NO_CONFIG` bu listede DEGIL:
# konfig tasimayan event bugun de olagan, onun sinyali log degil SAYIDIR
# (feed_status.twap_window_assumed).
_UNEXPECTED_TWAP_REASONS = (
    TWAP_BAD_CONFIG, TWAP_NO_FIELD, TWAP_BAD_TYPE, TWAP_NOT_POSITIVE)


def _twap_lookback(inner: dict) -> tuple[int | None, str]:
    """Market'in cryptoMarketConfig'indeki otoriter TWAP penceresi (saniye).

    `(pencere, sebep)` doner. Pencere `None` ise cagiran sabit ufuk
    tablosuna duser - ve SEBEP, bunun hangi gerceklikten geldigini
    soyler. Eskiden dort ayri basarisizlik tek `None`a cokuyordu:
    "konfig yok" (bugun olagan) ile "alan yeniden adlandirilmis" (sema
    degisti) ayirt edilemiyordu.

    Pozitif olmayan bir pencere kabul edilmez: fiyatlama varyansi
    pencereye BOLUYOR, yani 0 sessiz bir sifira bolme demek.
    """
    if "cryptoMarketConfig" not in inner:
        return None, TWAP_NO_CONFIG
    config = inner.get("cryptoMarketConfig")
    if not isinstance(config, dict):
        return None, TWAP_BAD_CONFIG
    if "twapLookbackSeconds" not in config:
        return None, TWAP_NO_FIELD
    raw = config.get("twapLookbackSeconds")
    if isinstance(raw, bool) or not isinstance(raw, int):
        # bool int'tir; True'nun 1 saniyelik pencereye donusmesi engellenir.
        return None, TWAP_BAD_TYPE
    if raw <= 0:
        return None, TWAP_NOT_POSITIVE
    return raw, TWAP_MEASURED


def market_from_event(event: dict) -> Market | None:
    """Gamma event sozlugunu Market'e cevirir. Parse edilemezse None."""
    parsed = parse_slug(event.get("slug", ""))
    if parsed is None:
        return None
    asset, horizon_s, epoch = parsed
    markets = event.get("markets") or []
    if not markets:
        return None
    inner = markets[0]
    tokens = _json_list(inner.get("clobTokenIds"))
    if tokens is None or len(tokens) < 2:
        log.warning("token id okunamadi: %s", event.get("slug"))
        return None
    outcomes = _json_list(inner.get("outcomes"))
    if outcomes != _EXPECTED_OUTCOMES:
        # Sira tersse token_up/token_down sessizce ters yazilir ve arsivde bunu
        # sonradan tespit edecek bir alan yok. Sessiz ters kayit yerine reddet.
        log.warning("beklenmeyen outcomes %r: %s", outcomes, event.get("slug"))
        return None
    try:
        start = datetime.fromtimestamp(epoch, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        # Ornegin milisaniye epoch'lu slug. Tek bozuk event tum kesfi durdurmamali.
        log.warning("gecersiz epoch: %s", event.get("slug"))
        return None
    lookback, twap_reason = _twap_lookback(inner)
    if twap_reason in _UNEXPECTED_TWAP_REASONS:
        # BEKLENMEYEN = sema degismis. Sessiz kalirsa her market
        # varsayilan pencereyle fiyatlanir ve hicbir yuzey bunu
        # soylemez; sayac da artmis olur ama sayaci OKUYAN insana
        # nedenini ancak bu satir verir.
        log.warning(
            "TWAP penceresi okunamadi (%s): %s - market sabit ufuk "
            "tablosundaki VARSAYIM pencereyle fiyatlanacak. Bu, "
            "cryptoMarketConfig semasinin degistigi anlamina gelir.",
            twap_reason, event.get("slug"),
        )
    return Market(
        market_id=str(inner.get("id") or event.get("slug")),
        slug=event["slug"],
        asset=asset,
        horizon_s=horizon_s,
        range_start=start,
        range_end=start + timedelta(seconds=horizon_s),
        # Market'in kendi konfigurasyonu sabit tabloyu EZER: pencere market
        # basina yayinlaniyor ve tablo yalnizca bugunku varsayilanlari
        # biliyor. Konfig yoksa ufuk tablosuna dusulur.
        twap_window_s=lookback if lookback is not None else twap_window_for(horizon_s),
        token_up=tokens[0],
        token_down=tokens[1],
        twap_lookback_s=lookback,
        resolution_source=str(inner.get("resolutionSource") or ""),
        twap_window_reason=twap_reason,
    )


_RESOLVED_STATUS = "resolved"


def _parse_ts(raw) -> datetime:
    """Gamma zaman damgasini UTC'ye cevirir.

    Canli veride AYNI yukte iki bicim birden gorulur:
    closedTime "2026-09-11 02:30:57+00", umaEndDate "2026-09-11T02:30:57Z".
    Python 3.13'un fromisoformat'i ikisini de okur.

    Ofsetsiz (naive) bir damga REDDEDILIR: hangi saat diliminde oldugu
    bilinmeden UTC sanilirsa sonuc zamani sessizce saatlerce kayar.
    """
    if not isinstance(raw, str):
        raise TypeError(f"zaman damgasi metin degil: {type(raw)}")
    value = datetime.fromisoformat(raw.strip())
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError(f"zaman damgasinda saat dilimi yok: {raw!r}")
    return value.astimezone(timezone.utc)


def parse_resolution(event: dict) -> Resolution | None:
    """Cozulmus bir Gamma event'inden sonucu cikarir.

    Sonuc `outcomePrices` icinde tam olarak BIR tane "1" olmasindan okunur.
    Belirsiz ya da henuz cozulmemis marketlerde None doner - yanlis bir
    sonuc arsivlemektense hic arsivlememek dogrudur, cunku kalibrasyon
    dogrudan bu degere dayanir.
    """
    markets = event.get("markets") or []
    if not markets:
        return None
    m = markets[0]
    if m.get("umaResolutionStatus") != _RESOLVED_STATUS:
        return None
    outcomes = _json_list(m.get("outcomes"))
    prices = _json_list(m.get("outcomePrices"))
    if not outcomes or not prices or len(outcomes) != len(prices):
        return None
    winners = [i for i, p in enumerate(prices) if str(p).strip() == "1"]
    if len(winners) != 1:
        log.warning("belirsiz sonuc, atlaniyor: %s -> %s", event.get("slug"), prices)
        return None
    stamp = m.get("closedTime") or m.get("umaEndDate") or m.get("endDate")
    try:
        resolved_at = _parse_ts(stamp)
    except (TypeError, ValueError):
        log.warning("cozum zamani okunamadi, atlaniyor: %s -> %r",
                    event.get("slug"), stamp)
        return None
    return Resolution(
        market_id=str(m.get("id") or event.get("slug")),
        slug=event.get("slug", ""),
        outcome=outcomes[winners[0]],
        resolved_at=resolved_at,
        source=str(m.get("resolutionSource") or ""),
    )


_HORIZON_TAG = {v: k for k, v in _HORIZONS.items()}

# Simdiki pencere + sonraki 2. Sonrakiler onceden abone olunabilsin diye alinir;
# daha uzagi almanin anlami yok, marketler ~1 gun oncesinden aciliyor ama
# yalnizca kendi penceresinde islem goruyor.
_WINDOW_COUNT = 3


def _window_slugs(asset: str, horizon_s: int, now_epoch: int) -> list[str]:
    """Bir varlik/ufuk icin simdiki ve sonraki pencerelerin slug'lari."""
    tag = _HORIZON_TAG.get(horizon_s)
    if tag is None:
        log.warning("slug semasinda karsiligi olmayan ufuk atlandi: %ss", horizon_s)
        return []
    start = (now_epoch // horizon_s) * horizon_s
    return [
        f"{asset}-updown-{tag}-{start + i * horizon_s}" for i in range(_WINDOW_COUNT)
    ]


async def discover(client, config) -> list[Market]:
    """Acik up/down marketleri slug hesaplayarak kesfeder.

    Sayfalama (closed=false + order=startDate) kullanilmaz: canli olcumde o
    yol yalnizca ~24 saat sonrasi icin on-acilmis marketleri donduruyor, su an
    islem goren pencereye hicbir zaman ulasmiyordu. Slug semasi
    ({varlik}-updown-{5m|15m}-{pencere epoch'u}) tamamen deterministik oldugu
    icin dogrudan hesaplanir.

    Istekler varlik basina gruplanir: tek bir istegin patlamasi diger
    varliklarin marketlerini goturmez.
    """
    now_epoch = int(utc_now().timestamp())
    out: list[Market] = []
    seen: set[str] = set()
    for asset in config.assets:
        slugs = [
            s
            for horizon_s in config.horizons
            for s in _window_slugs(asset, horizon_s, now_epoch)
        ]
        if not slugs:
            continue
        wanted = set(slugs)
        # limit sart: canli API varsayilani 20 ve fazlasini sessizce kirpiyor.
        params = [("slug", s) for s in slugs] + [("limit", str(len(slugs)))]
        try:
            resp = await client.get(
                config.gamma_url,
                headers={"User-Agent": config.user_agent},
                params=params,
            )
            resp.raise_for_status()
            events = resp.json()
        except Exception:
            # Tek varligin istegi patlarsa digerleri arsivlenmeye devam etsin.
            log.warning("%s kesif istegi basarisiz", asset, exc_info=True)
            continue
        if not isinstance(events, list):
            log.warning("%s icin beklenmeyen cevap tipi: %s", asset, type(events))
            continue
        before = len(out)
        for ev in events:
            m = market_from_event(ev) if isinstance(ev, dict) else None
            if m is None or m.slug not in wanted or m.slug in seen:
                continue
            seen.add(m.slug)
            out.append(m)
        if len(out) == before:
            log.warning(
                "%s icin hicbir market bulunamadi (%d slug soruldu, hepsi bos "
                "dondu); varlik listeden kaldirilmis ya da bu varligin slug "
                "bicimi degismis olabilir",
                asset, len(slugs),
            )
    if not out:
        # Slug semasi degisirse (ornegin -5m- yerine -5min-) her istek 200 +
        # [] doner, hicbir hata olusmaz ve toplayici calisiyor gorunurken
        # arsive hicbir sey yazilmaz. Bu rewrite'in ortadan kaldirmak icin
        # var oldugu ariza tam olarak budur; sessiz kalmamali.
        log.warning(
            "kesif dongusu hicbir market dondurmedi: slug semasi degismis "
            "(ornegin -5m- yerine -5min-) ya da Gamma erisilemiyor olabilir. "
            "Bu haliyle arsive hicbir market yazilmaz."
        )
    return out
