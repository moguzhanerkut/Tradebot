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
from polybot.core.types import Market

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
    return Market(
        market_id=str(inner.get("id") or event.get("slug")),
        slug=event["slug"],
        asset=asset,
        horizon_s=horizon_s,
        range_start=start,
        range_end=start + timedelta(seconds=horizon_s),
        twap_window_s=twap_window_for(horizon_s),
        token_up=tokens[0],
        token_down=tokens[1],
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
