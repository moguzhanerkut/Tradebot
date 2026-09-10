import { useEffect, useRef, useState } from "react";
import { count } from "../lib/format";

// Sunucu durumu 2 saniyede bir itiyor; 72 dilim ~2,5 dakikalik gecmis.
const SLOTS = 72;

/**
 * Ardisik iki durum itmesi arasindaki satir farkini saniyeye boler.
 * Sayaclarin ARTIYOR olmasi toplayicinin yasadiginin tek dogrudan kanitidir;
 * bu yuzden sayfanin en buyuk ogesi bu serit.
 */
function useThroughput(health) {
  const [bars, setBars] = useState(() => Array(SLOTS).fill(null));
  const prev = useRef(null);

  useEffect(() => {
    if (!health) return;
    const total =
      (health.markets ?? 0) + (health.prices ?? 0) +
      (health.books ?? 0) + (health.trades ?? 0);
    const stamp = Date.now();
    const before = prev.current;
    prev.current = { total, stamp, ok: health.ok };
    // Ilk orneklem yalnizca referans; kilitliyken de fark anlamsiz.
    if (!before || !health.ok || !before.ok) return;
    const dt = Math.max(0.001, (stamp - before.stamp) / 1000);
    const rate = Math.max(0, (total - before.total) / dt);
    setBars((b) => [...b.slice(1), rate]);
  }, [health]);

  return bars;
}

export default function Pulse({ health }) {
  const bars = useThroughput(health);
  const seen = bars.filter((b) => b != null);
  const peak = Math.max(1, ...seen);
  const latest = seen.length ? seen[seen.length - 1] : null;

  return (
    <div>
      <div className="num text-[2.5rem] leading-none text-ink sm:text-[3rem]">
        {latest == null ? (
          <span className="text-dim">·</span>
        ) : (
          latest.toFixed(1)
        )}
        <span className="ml-2 font-sans text-[0.9375rem] font-normal text-dim">
          satır/sn
        </span>
      </div>
      <p className="label mt-2">
        {seen.length
          ? `Arşive inen satırlar. Şerit son ${Math.round((SLOTS * 2) / 60)} dakika, tepe ${count(Math.round(peak))}.`
          : "Arşive inen satırlar. İlk ölçüm için iki durum güncellemesi gerekiyor."}
      </p>

      <div
        className="mt-4 flex h-16 items-end gap-[2px] sm:h-20"
        aria-hidden="true"
      >
        {bars.map((rate, i) => (
          <span
            key={i}
            className={
              "min-w-[2px] flex-1 rounded-[1px] transition-[height] duration-500 " +
              // Henuz orneklenmemis dilim ile "satir gelmedi" ayri okunmali:
              // ikisi de kisa, ama bos dilim cizgi tonunda, sifir olcum daha
              // belirgin. Alarmi serit degil, basliktaki durum tasir.
              (rate == null ? "bg-rule" : rate > 0 ? "bg-pulse" : "bg-faint")
            }
            style={{
              height:
                rate == null || rate === 0
                  ? "3px"
                  : `${Math.max(4, (rate / peak) * 100)}%`,
            }}
          />
        ))}
      </div>
    </div>
  );
}
