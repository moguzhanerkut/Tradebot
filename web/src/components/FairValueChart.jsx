import { useEffect, useRef } from "react";
import { HistogramSeries, LineSeries, createChart } from "lightweight-charts";

// tailwind.config.js ile ayni degerler; kutuphane CSS degiskeni okumuyor.
const INK = "#E2E8F1";
const DIM = "#7D8CA3";
const RULE = "#1D2836";
const PULSE = "#8B7CF6";
const WARN = "#E8A33D";
// Ince orneklenmis bir kapanis penceresinden cikan fiyat: AYNI cizgi, ama
// doygunlugu dusuk. Ayri bir renk "baska bir seri" gibi okunurdu; ayni
// renkte cizmek ise altmis tick'lik bir fiyatla iki tick'lik fiyati ayni
// sey yapardi.
const THIN = "#5F53A6";
const GAP = "rgba(139,124,246,0.40)";
// Atlanan anlarin bandi. Cizgi orada KOPAR; kopus tek basina "degisim
// olmadi" ile ayni sekildir, bu yuzden altina isaretli bir bant konur.
const SKIP_BAND = "rgba(232,163,61,0.13)";

const SKIP_SCALE = "skip";
const GAP_SCALE = "gap";

/**
 * Ayni saniyeye dusen noktalar tek anahtar altinda toplanir; kutuphane
 * tekrar eden zamanda "duplicate time" atar.
 *
 * CAKISMADA ATLANAN AN KAZANIR. Sunucu artik saniyede birden fazla
 * ornek uretmiyor (izgara `int(span_s) + 1` ile sinirli), yani bu dal
 * normalde hic calismaz. Yine de "son kazanir" birakilmadi: fiyatlanmis
 * bir komsu, atlanmis bir ani sessizce yutabilirdi - ve bu dosyada
 * kaybolan sey tam olarak grafigin gostermek icin var oldugu sey olurdu.
 */
function bySecond(points) {
  const m = new Map();
  for (const p of points ?? []) {
    const t = Math.floor(new Date(p.ts).getTime() / 1000);
    if (!Number.isFinite(t)) continue;
    const held = m.get(t);
    if (held && held.model_skipped && !p.model_skipped) continue;
    m.set(t, p);
  }
  return [...m.entries()].sort((a, b) => a[0] - b[0]);
}

/** Kapsama yeterli mi: en buyuk bosluk esigin yarisini gectiyse degil. */
function thin(p, gapLimitS) {
  return (
    p.observed_max_gap_s != null &&
    gapLimitS > 0 &&
    p.observed_max_gap_s > gapLimitS / 2
  );
}

/**
 * Fair value ile piyasa ortasi TEK eksende; altta ikisinin FARKI.
 *
 * Fiyatlanamayan anlar `{time}` (whitespace) olarak verilir: cizgi orada
 * gercekten KOPAR, komsu iki nokta birlestirilmez. Interpolasyon,
 * olculmemis bir ani olculmus gibi gosterirdi - ve duz bir cizgi parcasi
 * "degismedi" diye okunurdu.
 */
export default function FairValueChart({ points, gapLimitS }) {
  const holder = useRef(null);
  const chart = useRef(null);
  const model = useRef(null);
  const market = useRef(null);
  const gap = useRef(null);
  const skip = useRef(null);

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
      rightPriceScale: {
        borderColor: RULE,
        scaleMargins: { top: 0.06, bottom: 0.32 },
      },
      timeScale: {
        borderColor: RULE,
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 0,
      },
      crosshair: {
        vertLine: { color: PULSE, labelBackgroundColor: PULSE },
        horzLine: { color: PULSE, labelBackgroundColor: PULSE },
      },
      handleScale: false,
      handleScroll: false,
    });

    // Once bant: seriler olusturma sirasina gore ustuste ciziliyor.
    skip.current = chart.current.addSeries(HistogramSeries, {
      priceScaleId: SKIP_SCALE,
      color: SKIP_BAND,
      base: 0,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    chart.current.priceScale(SKIP_SCALE).applyOptions({
      scaleMargins: { top: 0, bottom: 0 },
    });

    gap.current = chart.current.addSeries(HistogramSeries, {
      priceScaleId: GAP_SCALE,
      color: GAP,
      base: 0,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    chart.current.priceScale(GAP_SCALE).applyOptions({
      scaleMargins: { top: 0.72, bottom: 0.02 },
    });
    gap.current.createPriceLine({
      price: 0,
      color: RULE,
      lineWidth: 1,
      lineStyle: 2,
      axisLabelVisible: false,
    });

    market.current = chart.current.addSeries(LineSeries, {
      color: INK,
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: true,
      priceFormat: { type: "price", precision: 3, minMove: 0.001 },
    });
    model.current = chart.current.addSeries(LineSeries, {
      color: PULSE,
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: true,
      priceFormat: { type: "price", precision: 3, minMove: 0.001 },
      crosshairMarkerBorderColor: PULSE,
      crosshairMarkerBackgroundColor: INK,
    });

    return () => {
      chart.current?.remove();
      chart.current = null;
      model.current = null;
      market.current = null;
      gap.current = null;
      skip.current = null;
    };
  }, []);

  useEffect(() => {
    if (!model.current) return;
    const rows = bySecond(points);
    model.current.setData(
      rows.map(([time, p]) =>
        p.prob_up == null
          ? { time }
          : { time, value: p.prob_up, color: thin(p, gapLimitS) ? THIN : PULSE },
      ),
    );
    market.current.setData(
      rows.map(([time, p]) => (p.mid == null ? { time } : { time, value: p.mid })),
    );
    gap.current.setData(
      rows.map(([time, p]) => (p.gap == null ? { time } : { time, value: p.gap })),
    );
    skip.current.setData(
      rows.map(([time, p]) =>
        p.prob_up == null && p.model_skipped ? { time, value: 1 } : { time },
      ),
    );
    chart.current?.timeScale().fitContent();
  }, [points, gapLimitS]);

  return (
    <div className="relative">
      <div ref={holder} className="h-60 w-full sm:h-72" />
      {!points?.length && (
        <p className="absolute inset-0 flex items-center justify-center px-6 text-center text-micro leading-relaxed text-dim">
          Bu market için örneklenecek an yok.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 px-4 pb-3 text-micro text-dim">
        <Key color={PULSE}>
          model
        </Key>
        <Key color={INK} thinLine>
          piyasa ortası
        </Key>
        <Key color={THIN}>
          ince örneklem
        </Key>
        <Key color={GAP}>
          fark (model − piyasa)
        </Key>
        <Key color={WARN} band>
          fiyatlanamayan an
        </Key>
      </div>
    </div>
  );
}

function Key({ color, thinLine, band, children }) {
  return (
    <span className="flex items-center gap-1.5">
      <span
        aria-hidden="true"
        className="inline-block"
        style={
          band
            ? { width: 10, height: 10, background: color, opacity: 0.25 }
            : { width: 12, height: thinLine ? 1 : 2, background: color }
        }
      />
      {children}
    </span>
  );
}
