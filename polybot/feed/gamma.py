"""Market kesfi.

KRITIK: Gamma'nin endDate ve closed alanlari hizli up/down marketlerinde
guvenilmez (15dk'lik markete 24 saat sonrasi yazabiliyor). Otoriter
zamanlama slug icindeki unix epoch'tur.
"""
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from polybot.core.clock import twap_window_for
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


def _token_ids(raw) -> list[str]:
    """clobTokenIds JSON string ya da liste olarak gelebilir."""
    if isinstance(raw, str):
        return json.loads(raw)
    return list(raw or [])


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
    try:
        tokens = _token_ids(inner.get("clobTokenIds"))
    except (json.JSONDecodeError, TypeError):
        log.warning("token id parse edilemedi: %s", event.get("slug"))
        return None
    if len(tokens) < 2:
        return None
    start = datetime.fromtimestamp(epoch, tz=timezone.utc)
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


async def discover(client, config) -> list[Market]:
    """Acik up/down marketleri kesfeder.

    limit 100'de tavanlanir, offset ile sayfalanir. ascending=false ile
    en yeni baslayanlar once gelir.
    """
    out: list[Market] = []
    seen: set[str] = set()
    for offset in (0, 100, 200):
        resp = await client.get(
            config.gamma_url,
            headers={"User-Agent": config.user_agent},
            params={
                "closed": "false", "limit": 100, "offset": offset,
                "order": "startDate", "ascending": "false",
            },
        )
        resp.raise_for_status()
        events = resp.json()
        if not events:
            break
        for ev in events:
            m = market_from_event(ev)
            if m and m.slug not in seen and m.asset in config.assets \
                    and m.horizon_s in config.horizons:
                seen.add(m.slug)
                out.append(m)
    return out
