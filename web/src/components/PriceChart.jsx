import { useEffect, useRef } from "react";
import { AreaSeries, createChart } from "lightweight-charts";

const INK = "#E2E8F1";
const DIM = "#7D8CA3";
const RULE = "#1D2836";
const PULSE = "#8B7CF6";

/**
 * Seriyi grafigin bekledigi bicime cevirir: saniye cozunurlugunde, artan
 * sirada ve tekrarsiz. RTDS saniyede birden cok tick verebiliyor; ayni
 * saniyenin son degeri kazanir, yoksa kutuphane "duplicate time" atar.
 */
function toSeries(rows) {
  const bySecond = new Map();
  for (const r of rows) {
    const t = Math.floor(new Date(r.ts).getTime() / 1000);
    if (Number.isFinite(t)) bySecond.set(t, r.price);
  }
  return [...bySecond.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([time, value]) => ({ time, value }));
}

export default function PriceChart({ rows, symbol }) {
  const holder = useRef(null);
  const series = useRef(null);
  const chart = useRef(null);

  useEffect(() => {
    if (!holder.current) return undefined;
    chart.current = createChart(holder.current, {
      autoSize: true,
      layout: {
        background: { color: "transparent" },
        textColor: DIM,
        fontFamily: "'IBM Plex Mono', ui-monospace, monospace",
        fontSize: 11,
        attributionLogo: false,
      },
      grid: {
        vertLines: { color: RULE, style: 1 },
        horzLines: { color: RULE, style: 1 },
      },
      rightPriceScale: { borderColor: RULE },
      timeScale: {
        borderColor: RULE,
        timeVisible: true,
        secondsVisible: true,
      },
      crosshair: {
        vertLine: { color: PULSE, labelBackgroundColor: PULSE },
        horzLine: { color: PULSE, labelBackgroundColor: PULSE },
      },
      handleScale: false,
      handleScroll: false,
    });
    series.current = chart.current.addSeries(AreaSeries, {
      lineColor: PULSE,
      lineWidth: 2,
      topColor: "rgba(139,124,246,0.22)",
      bottomColor: "rgba(139,124,246,0.00)",
      priceLineVisible: false,
      lastValueVisible: true,
      crosshairMarkerBorderColor: PULSE,
      crosshairMarkerBackgroundColor: INK,
    });
    return () => {
      chart.current?.remove();
      chart.current = null;
      series.current = null;
    };
  }, []);

  useEffect(() => {
    if (!series.current) return;
    series.current.setData(toSeries(rows ?? []));
    chart.current?.timeScale().fitContent();
  }, [rows]);

  return (
    <div className="relative">
      <div ref={holder} className="h-56 w-full sm:h-64" />
      {!rows?.length && (
        <p className="absolute inset-0 flex items-center justify-center px-6 text-center text-micro leading-relaxed text-dim">
          {symbol} için fiyat tick&apos;i arşivlenmedi. RTDS akışı bağlandığında
          seri buradan dolmaya başlar.
        </p>
      )}
    </div>
  );
}
