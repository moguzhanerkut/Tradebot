import { horizon, mmss } from "../lib/format";

/**
 * Bir marketin zaman cizgisi. Dolgu range_start'tan bu ana kadar ilerler;
 * sagdaki isaretli bant TWAP penceresidir - yerlesim, marketin son N
 * saniyesinin fiyati belirledigini dogrudan gosterir.
 */
function Timeline({ startMs, endMs, twapS, nowMs }) {
  const span = Math.max(1, endMs - startMs);
  const done = Math.min(1, Math.max(0, (nowMs - startMs) / span));
  const twapPct = Math.min(100, ((twapS * 1000) / span) * 100);

  return (
    <div className="relative mt-2 h-[3px] w-full overflow-hidden rounded-[1px] bg-rule">
      <div
        className="absolute inset-y-0 right-0 bg-pulse/25"
        style={{ width: `${twapPct}%` }}
      />
      <div
        className="absolute inset-y-0 left-0 bg-ink/60"
        style={{ width: `${done * 100}%` }}
      />
    </div>
  );
}

function MarketRow({ market, selected, onSelect, nowMs }) {
  const startMs = new Date(market.range_start).getTime();
  const endMs = new Date(market.range_end).getTime();
  const remaining = (endMs - nowMs) / 1000;
  const live = nowMs >= startMs && nowMs < endMs;
  const inTwap = live && remaining <= market.twap_window_s;

  return (
    <button
      type="button"
      onClick={() => onSelect(market)}
      aria-current={selected ? "true" : undefined}
      className={
        "block w-full border-l-2 px-4 py-3 text-left transition-colors " +
        (selected
          ? "border-pulse bg-raise"
          : "border-transparent hover:bg-panel/80")
      }
    >
      <div className="flex items-baseline justify-between gap-3">
        <span className="num text-[0.8125rem] font-medium uppercase text-ink">
          {market.asset}
        </span>
        <span
          className={
            "num text-[0.8125rem] " +
            (!live ? "text-faint" : inTwap ? "text-pulse" : "text-dim")
          }
        >
          {live ? mmss(remaining) : "bitti"}
        </span>
      </div>

      <div className="mt-1 flex items-baseline justify-between gap-3 text-micro text-dim">
        <span>
          {horizon(market.horizon_s)} · TWAP {market.twap_window_s}sn
        </span>
        <span className="num text-faint">
          {market.slug.split("-").pop()}
        </span>
      </div>

      <Timeline
        startMs={startMs}
        endMs={endMs}
        twapS={market.twap_window_s}
        nowMs={nowMs}
      />
    </button>
  );
}

export default function MarketList({ markets, selected, onSelect, nowMs }) {
  if (!markets.length) {
    return (
      <p className="px-4 py-6 text-micro leading-relaxed text-dim">
        Henüz market arşivlenmedi. Toplayıcı ilk keşif turunu tamamlayınca
        buraya düşer.
      </p>
    );
  }

  return (
    <div className="divide-y divide-rule/60">
      {markets.map((m) => (
        <MarketRow
          key={m.slug}
          market={m}
          selected={selected?.slug === m.slug}
          onSelect={onSelect}
          nowMs={nowMs}
        />
      ))}
    </div>
  );
}
