"""Cozulmus marketlerin sonuclarini arsivler.

Kalibrasyonun tek gercek referansi budur: modelin %70 dedigi marketlerin
gercekten %70'i "Up" kapandi mi sorusu ancak bu tablo doluysa sorulabilir.

Toplayici sureciyle ayni arsiv dosyasini paylasmaz - `python -m polybot.resolve`
toplayici DURUKKEN calisir (DuckDB yazma kolu surec disi ve tekelcidir).
"""
import argparse
import asyncio
import logging

import httpx

from polybot.core.clock import utc_now
from polybot.core.config import Config, load_config
from polybot.feed.gamma import parse_resolution
from polybot.store.writer import Archive

log = logging.getLogger(__name__)

# Tek istekte sorulan slug sayisi. Gamma tekrarli `slug` parametresini kabul
# eder; yuzlerce slug'i tek URL'ye sigdirmaya calismak yerine parcalanir.
# Bir parcanin patlamasi yalnizca o parcayi dusurur.
BATCH_SIZE = 50

# UMA cozumu market bitiminden ~1 dakika sonra geliyor (canlida gozlendi).
# 30 dakikalik pay guvenli taraf: erken sorulan market "cozulmedi" gorunur ve
# bir sonraki turda tekrar sorulur, yani zarari yok - ama bosuna istek olur.
DEFAULT_BACKFILL_DELAY_S = 1800


async def collect_resolutions(client, config: Config, archive: Archive,
                              slugs: list[str],
                              batch_size: int = BATCH_SIZE) -> int:
    """Verilen slug'larin sonuclarini Gamma'dan alip arsivler.

    Yazilan sonuc sayisini doner. Henuz cozulmemis ya da belirsiz marketler
    sessizce atlanir (bkz. `gamma.parse_resolution`). Bir istegin ya da tek
    bir event'in patlamasi digerlerini dusurmez.
    """
    written = 0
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
            log.warning("sonuc istegi basarisiz (%d slug)", len(batch),
                        exc_info=True)
            continue
        if not isinstance(events, list):
            log.warning("beklenmeyen cevap tipi: %s", type(events))
            continue
        wanted = set(batch)
        for ev in events:
            if not isinstance(ev, dict):
                continue
            r = parse_resolution(ev)
            # Sorulmayan event de gelebiliyor (kesif tarafinda olculdu):
            # istenmemis bir sonucu yazmak arsive sessizce yabanci satir
            # koyardi.
            if r is None or r.slug not in wanted:
                continue
            try:
                archive.write_resolution(r)
            except Exception:
                # Tek satirin yazimi patlarsa geri kalan sonuclar yazilsin.
                log.warning("sonuc yazilamadi: %s", r.slug, exc_info=True)
                continue
            written += 1
    return written


def _pending_slugs(archive: Archive, older_than_s: int) -> list[str]:
    """Sonucu olmayan ve yeterince eskimis marketlerin slug'lari."""
    cutoff = utc_now().timestamp() - older_than_s
    rows = archive.query_params(
        "SELECT m.slug FROM markets m "
        "WHERE NOT EXISTS (SELECT 1 FROM resolutions r "
        "                  WHERE r.market_id = m.market_id) "
        "  AND epoch(m.range_end) <= ? "
        "ORDER BY m.range_end DESC",
        [cutoff],
    )
    return [r[0] for r in rows]


async def backfill(archive: Archive, config: Config,
                   older_than_s: int = DEFAULT_BACKFILL_DELAY_S,
                   client=None) -> int:
    """Arsivde sonucu eksik kalan marketleri tamamlar. Yazilan sayiyi doner.

    `client` verilmezse kendi HTTP istemcisini acar; test ve cagiran taraf
    kendi istemcisini gecirebilir.
    """
    slugs = _pending_slugs(archive, older_than_s)
    if not slugs:
        return 0
    log.info("sonucu eksik %d market bulundu", len(slugs))
    if client is not None:
        return await collect_resolutions(client, config, archive, slugs)
    async with httpx.AsyncClient(timeout=25) as owned:
        return await collect_resolutions(owned, config, archive, slugs)


def main() -> None:
    """`python -m polybot.resolve` - bir backfill turu kosar."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Market sonuclarini arsivler")
    parser.add_argument("--older-than", type=int, default=DEFAULT_BACKFILL_DELAY_S,
                        help="market bitiminden sonra beklenecek saniye")
    args = parser.parse_args()
    config = load_config()
    archive = Archive(config.data_dir)
    try:
        written = asyncio.run(backfill(archive, config, args.older_than))
    finally:
        archive.close()
    print(f"yazilan sonuc: {written}")


if __name__ == "__main__":
    main()
