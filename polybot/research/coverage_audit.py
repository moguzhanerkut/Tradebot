"""Kapsama tavaninin SORGUSU: dusen her market, NEDEN dustu?

BU DOSYA BIR IDDIAYI DUZYAZIDAN CIKARIP KODA KOYUYOR. "113 marketin
113'u feed boslugu ile aciklandi" cumlesi %57,3'luk kapsama tavaninin
dayanagiydi ve commit edilmis hicbir script'i, sorgusu ya da testi
yoktu. Bir tavan iddiasi, onu ureten kosum kaybolduktan sonra yalnizca
bir cumledir; burada YENIDEN URETILEBILIR hale geliyor.

UC AYRI AILE, UC AYRI SAYAC. "Feed boslugu" tek bir sey degil:

    fiyat_feed : spot akisindaki bosluk (RTDS). `no_ticks`, `stale_spot`,
                 `no_strike`, `sparse_window`, `zero_sigma`, ...
    defter_feed: CLOB defter akisindaki bosluk. `no_book`, `stale_book`,
                 `one_sided_book`, ...
    feed_disi  : akisla ILGISIZ. `no_resolution` (sonuc toplayici),
                 `bad_outcome`, `duplicate_market_id` (sema/Gamma).

Ucu tek "feed boslugu" kovasinda toplansaydi, sonuc toplayicinin
gecikmesi bir ag arizasi gibi okunur ve tavan iddiasi yanlis SEBEBE
baglanirdi. Bu yuzden aile basina ayri sayilir ve `feed_disi` olan her
market ACIKLANAMAMIS sayilir.

OLCU DE RAPORLANIR, yalnizca etiket degil: her dusen marketin KENDI
karar penceresindeki en buyuk spot boslugu saniye cinsinden yazilir.
"fiyat_feed" ailesinden bir sebeple dusen ama penceresinde OLCULEBILIR
bir bosluk BULUNMAYAN market, iddianin TUTMADIGI yerdir ve gurultulu
yazilir.

SURUKLENME KORUMASI. Bu modul sebepleri kapinin kendi yollarindan alir
(`calibration._book_top`, `fair_value_from_inputs`), ama market
dongusunu kendi yurutur. Ikisi ayrilabilir; bu yuzden audit KENDI
sayimini kapinin `ObservationSet.excluded` sayimiyla KARSILASTIRIR ve
uyusmazligi rapora yazar. Sessizce ayrilan iki sayim, bu projenin imza
defektidir.

ARSIV SALT OKUNUR ACILIR. Yazma kolu toplayicinindir; bu bir olcum
aracidir.

    python -m polybot.research.coverage_audit --data-dir data
"""
import argparse
import logging
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

from polybot.core.clock import utc_now
from polybot.feed.rtds import symbols_for
from polybot.pricing.fair_value import FairValueInputs, fair_value_from_inputs
from polybot.pricing.vol import EwmaVolModel
from polybot.research.calibration import (
    _MARKETS_SQL,
    Candidate,
    ExcludeReason,
    ResearchConfig,
    _book_top,
    _FairValueReasons,
    _fair_value_reason,
    load_research_data,
    observations_for,
    ticks_between,
)
from polybot.store.writer import Archive

log = logging.getLogger(__name__)

# Spot akisinda "bosluk" sayilan en kisa sessizlik.
#
# RTDS canli olcumde sembol basina ~1 Hz yayin yapiyor (docs: 91
# saniyede 535 mesaj / 6 sembol). 5 saniye, BES ardisik kayip tick
# demektir: jitter bunu uretemez. Daha kisasi (ornegin 2 sn) normal
# zamanlama dalgalanmasini "bosluk" diye sayar ve iddiayi HER ZAMAN
# dogrularmis gibi gosterirdi - yani araci islevsiz kilardi.
FEED_GAP_S = 5.0

FAMILY_PRICE = "fiyat_feed"
FAMILY_BOOK = "defter_feed"
FAMILY_OTHER = "feed_disi"

# Sebep -> aile. Bilinmeyen bir sebep `feed_disi` sayilir ve ACIKLANAMAZ
# olarak raporlanir: taninmayan bir etiketi "feed boslugu" varsaymak,
# iddiayi kendi kendine dogrulatmak olurdu.
_PRICE_REASONS = frozenset({
    "no_ticks", "no_spot", "stale_spot", "bad_spot_price",
    "no_strike", "bad_strike", "stale_strike",
    "sparse_window", "no_observed_ticks", "bad_observed_price",
    "zero_sigma", "bad_sigma", "vol_unavailable", "sigma_far_from_realized",
    "mixed_symbols", "symbol_mismatch", "unknown_symbol",
})
_BOOK_REASONS = frozenset({
    str(ExcludeReason.NO_BOOK), str(ExcludeReason.STALE_BOOK),
    str(ExcludeReason.ONE_SIDED_BOOK), str(ExcludeReason.BAD_BOOK_PRICE),
})


def reason_family(reason: str) -> str:
    if reason in _BOOK_REASONS:
        return FAMILY_BOOK
    if reason in _PRICE_REASONS:
        return FAMILY_PRICE
    return FAMILY_OTHER


@dataclass(frozen=True)
class DroppedMarket:
    """Dusen tek bir market: sebebi VE kendi penceresindeki spot boslugu."""
    market_id: str
    slug: str
    decided_at: datetime
    reason: str
    family: str
    spot_ticks: int
    max_spot_gap_s: float
    explained: bool

    def line(self) -> str:
        return (f"    {self.slug:<34} {self.reason:<26} "
                f"{self.family:<12} tick={self.spot_ticks:<6} "
                f"en buyuk bosluk={self.max_spot_gap_s:7.1f}s  "
                + ("aciklandi" if self.explained else "ACIKLANAMADI"))


@dataclass(frozen=True)
class CoverageAudit:
    markets_completed: int
    measured: int
    dropped: tuple[DroppedMarket, ...]
    by_reason: Mapping[str, int]
    by_family: Mapping[str, int]
    explained: int
    unexplained: int
    # Kapinin KENDI sayimi (sebep -> adet) ve bu audit ile FARKI.
    gate_counts: Mapping[str, int]
    mismatch: Mapping[str, tuple[int, int]]
    feed_gap_s: float

    @property
    def coverage(self) -> float | None:
        if self.markets_completed <= 0:
            return None
        return self.measured / self.markets_completed

    def describe(self) -> str:
        lines = ["=== KAPSAMA SORGUSU ==="]
        cover = ("olculemedi" if self.coverage is None
                 else f"{self.coverage:.1%}")
        lines.append(
            f"tamamlanmis {self.markets_completed} market: "
            f"{self.measured} olculdu, {len(self.dropped)} dustu "
            f"(kapsama {cover})")
        if self.mismatch:
            # SURUKLENME: audit ile kapi ayni soruya farkli cevap
            # veriyorsa en az biri yanlistir ve okuyan hangisi
            # olduguna karar veremez.
            lines.append("UYUSMAZLIK - audit sayimi kapinin sayimini "
                         "TUTMUYOR (sebep: audit / kapi):")
            for reason, (mine, theirs) in sorted(self.mismatch.items()):
                lines.append(f"    {reason:<26} {mine} / {theirs}")
        else:
            lines.append("audit sayimi kapinin sayimiyla birebir uyusuyor")
        lines.append(f"aile dagilimi (spot bosluk esigi {self.feed_gap_s:g}s):")
        for family in (FAMILY_PRICE, FAMILY_BOOK, FAMILY_OTHER):
            lines.append(f"    {family:<12} {self.by_family.get(family, 0)}")
        lines.append("sebep dagilimi:")
        for reason, count in sorted(self.by_reason.items(),
                                    key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"    {reason:<26} {count}")
        if self.dropped:
            lines.append("dusen marketler:")
            lines.extend(d.line() for d in self.dropped)
        lines.append(
            f"SONUC: {self.explained} / {len(self.dropped)} dusen market "
            f"feed boslugu ile ACIKLANDI")
        if self.unexplained:
            lines.append(
                f"DIKKAT - {self.unexplained} market ACIKLANAMADI. Kapsama "
                f"tavani bu marketler icin feed boslugu ile GEREKCELENDIRILEMEZ; "
                f"iddia bu kosumda TUTMUYOR.")
        elif not self.dropped:
            lines.append("dusen market yok - iddia edilecek bir tavan da yok.")
        else:
            lines.append(
                "aciklanamayan market yok: tavan iddiasi bu kosumda TUTUYOR.")
        return "\n".join(lines)


def _max_gap_s(
    ticks: Sequence, lo: datetime, hi: datetime
) -> tuple[int, float]:
    """Pencerede EN BUYUK kesintisiz spot boslugu (uclar DAHIL).

    Uclar sayilmazsa, penceresinde tek tick olan bir market "bosluk yok"
    gorunurdu - yani tam da olcmek istedigimiz epizot gorunmez olurdu.
    """
    inside = ticks_between(ticks, lo, hi)
    edges = [lo, *(t.ts for t in inside), hi]
    biggest = max((b - a).total_seconds() for a, b in zip(edges, edges[1:]))
    return len(inside), biggest


def audit_coverage(
    archive: Archive, config: ResearchConfig | None = None
) -> CoverageAudit:
    """Dusen her marketi SEBEBIYLE ve kendi spot boslugu ile listeler."""
    config = config or ResearchConfig()
    now = config.now or utc_now()
    data = load_research_data(archive, config)
    candidate = Candidate(config.conventions[0], config.vol_halflife_s)
    obs_set = observations_for(data, candidate, config)
    measured_ids = {o.market_id for o in obs_set.observations}

    rows = archive.query(_MARKETS_SQL)
    seen: dict[str, int] = {}
    for row in rows:
        seen[row[0]] = seen.get(row[0], 0) + 1
    resolutions = {
        market_id: outcome for market_id, outcome
        in archive.query("SELECT market_id, outcome FROM resolutions")
    }
    markets_by_id = {m.market_id: m for m in data.markets}

    capture = _FairValueReasons()
    fv_log = logging.getLogger("polybot.pricing.fair_value")
    fv_log.addHandler(capture)
    previous_level, previous_propagate = fv_log.level, fv_log.propagate
    fv_log.setLevel(logging.WARNING)
    fv_log.propagate = False

    vol_model = EwmaVolModel(halflife_s=candidate.vol_halflife_s)
    dropped: list[DroppedMarket] = []
    by_reason: dict[str, int] = {}
    completed = 0
    try:
        for row in rows:
            market_id, slug, asset, horizon_s, range_start, range_end = row[:6]
            if horizon_s != config.horizon_s:
                continue                       # kapinin ufku disinda
            if range_end > now:
                continue                       # henuz bitmemis
            completed += 1
            if market_id in measured_ids:
                continue

            reason = _reason_for(
                market_id, seen, resolutions, data, markets_by_id,
                archive, config, capture, vol_model,
                candidate.convention)
            decided = data.decisions.get(
                market_id,
                range_end - timedelta(seconds=config.decision_lead_s))
            symbols = symbols_for([asset])
            ticks = data.ticks.get(symbols[0], ()) if symbols else ()
            count, gap = _max_gap_s(
                ticks, decided - timedelta(seconds=config.vol_lookback_s),
                decided)
            family = reason_family(reason)
            # ACIKLANDI = sebep bir feed ailesinden VE penceresinde
            # olculebilir bir bosluk var. Yalnizca etikete bakmak,
            # iddiayi kendi kendine dogrulatirdi.
            explained = family != FAMILY_OTHER and gap >= FEED_GAP_S
            by_reason[reason] = by_reason.get(reason, 0) + 1
            dropped.append(DroppedMarket(
                market_id=market_id, slug=slug, decided_at=decided,
                reason=reason, family=family, spot_ticks=count,
                max_spot_gap_s=gap, explained=explained))
    finally:
        fv_log.removeHandler(capture)
        fv_log.setLevel(previous_level)
        fv_log.propagate = previous_propagate

    by_family: dict[str, int] = {}
    for d in dropped:
        by_family[d.family] = by_family.get(d.family, 0) + 1

    gate_counts = dict(obs_set.excluded)
    mismatch = {
        reason: (by_reason.get(reason, 0), gate_counts.get(reason, 0))
        for reason in set(by_reason) | set(gate_counts)
        if by_reason.get(reason, 0) != gate_counts.get(reason, 0)
    }
    return CoverageAudit(
        markets_completed=completed,
        measured=len(measured_ids),
        dropped=tuple(dropped),
        by_reason=MappingProxyType(by_reason),
        by_family=MappingProxyType(by_family),
        explained=sum(1 for d in dropped if d.explained),
        unexplained=sum(1 for d in dropped if not d.explained),
        gate_counts=MappingProxyType(gate_counts),
        mismatch=MappingProxyType(mismatch),
        feed_gap_s=FEED_GAP_S,
    )


def _reason_for(
    market_id, seen, resolutions, data, markets_by_id,
    archive, config, capture, vol_model, convention,
) -> str:
    """Tek bir marketin dusme sebebi - KAPININ KENDI yollarindan.

    Metadata kontrolleri burada tekrarlanir (ucu de tek satirlik), ama
    iki PAHALI ve ince karar - defter ustu ve fair value - kapinin
    kullandigi fonksiyonlarin ta kendisiyle verilir. Kopyalansalardi
    audit, kapinin olctugunden baska bir seyi olcmeye baslardi.
    """
    if seen.get(market_id, 0) > 1:
        return str(ExcludeReason.DUPLICATE_MARKET_ID)
    outcome = resolutions.get(market_id)
    if outcome is None:
        return str(ExcludeReason.NO_RESOLUTION)
    if outcome not in ("Up", "Down"):
        return str(ExcludeReason.BAD_OUTCOME)

    market = markets_by_id.get(market_id)
    at = data.decisions[market_id]
    if market is None:
        # Defter asamasinda dustu; sebebi kapinin kendi fonksiyonundan
        # yeniden sorulur (yalnizca DUSEN marketler icin, yani saglam
        # yolda maliyeti yok).
        full = _full_market(archive, market_id)
        if full is None:
            return str(ExcludeReason.DUPLICATE_MARKET_ID)
        _, reason, _ = _book_top(
            archive, full.token_up, at, config.max_book_staleness_s)
        return str(reason) if reason is not None else "bilinmeyen_defter"

    symbols = symbols_for([market.asset])
    ticks = data.ticks.get(symbols[0], ()) if symbols else ()
    window_s = float(market.twap_window_s or 0)
    lo = min(market.range_start - timedelta(seconds=window_s),
             at - timedelta(seconds=config.vol_lookback_s))
    capture.take()
    fair = fair_value_from_inputs(
        FairValueInputs(market=market, at=at, convention=convention,
                        ticks=ticks_between(ticks, lo, at),
                        vol_lookback_s=config.vol_lookback_s),
        vol_model,
    )
    if fair is None:
        return _fair_value_reason(capture.take())
    # Fiyat URETILDI ama gozlem yok: kapi bu marketi baska bir asamada
    # dusurmus demektir ve bu bir SURUKLENME isareti - sessiz kalmaz.
    return "audit_ile_kapi_ayristi"


def _full_market(archive: Archive, market_id: str):
    from polybot.core.types import Market

    rows = archive.query_params(
        "SELECT market_id, slug, asset, horizon_s, range_start, range_end, "
        "twap_window_s, token_up, token_down, twap_lookback_s, "
        "resolution_source FROM markets WHERE market_id = ?",
        [market_id])
    if not rows:
        return None
    row = rows[0]
    return Market(
        market_id=row[0], slug=row[1], asset=row[2], horizon_s=row[3],
        range_start=row[4], range_end=row[5], twap_window_s=row[6],
        token_up=row[7], token_down=row[8], twap_lookback_s=row[9],
        resolution_source=row[10] or "",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m polybot.research.coverage_audit`.

    Arsivi SALT-OKUNUR acar. Aciklanamayan market varsa SIFIR DISI doner:
    bir CI adimi tavan iddiasinin hala tuttugunu ciktiyi ayristirmadan
    gorebilmeli.
    """
    parser = argparse.ArgumentParser(
        description="Kapsama tavani iddiasini yeniden uretir.")
    parser.add_argument("--data-dir", default="data", type=Path)
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    logging.basicConfig(level=logging.ERROR)
    archive = Archive(args.data_dir, read_only=True)
    try:
        audit = audit_coverage(archive)
        print(audit.describe())
    finally:
        archive.close()
    return 1 if audit.unexplained else 0


if __name__ == "__main__":
    raise SystemExit(main())
