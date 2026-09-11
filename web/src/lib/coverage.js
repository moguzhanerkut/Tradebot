/**
 * Bir ornegin KAPSAMA HALI - panonun uzerine kuruldugu ayrim.
 *
 * Uc hal var ve ucu de ayri:
 *
 *   skipped         fiyat URETILMEDI. Sebebi var ve adi var.
 *   not_applicable  fiyat var, ama kapanis penceresi HENUZ ACILMADI.
 *                   `observed_ticks` o anda `null`'dur - "sifir tick
 *                   gorduk" DEGIL, "sorunun daha anlami yok".
 *   measured        fiyat var ve kapanis penceresinin gozlenen kismi
 *                   orneklendi; `ticks` ve `maxGapS` ne kadar
 *                   orneklendigini soyler.
 *
 * BU FONKSIYON AYRI BIR DOSYADA CUNKU SINANIYOR. Ayrim JSX'in icinde bir
 * `if` zinciri olarak kalsaydi, null ile 0'in ayni sekle dusup dusmedigini
 * yalnizca goz denetleyebilirdi - ve bu projede on uc kez bulunan defektin
 * sekli tam olarak "iki sey tek sey oldu, kimse fark etmedi"dir.
 *
 * SIRA ONEMLI: once `model_skipped`. Atlanan bir anin `observed_ticks`i de
 * `null`'dur; once yogunluga bakilsaydi atlanan an "pencere acilmadi" gibi
 * gorunur ve tabanda sessiz bir cizgiye donusurdu.
 */
export const SKIPPED = "skipped";
export const NOT_APPLICABLE = "not_applicable";
export const MEASURED = "measured";

/** Gozlenen tick / gozlenen saniye. RTDS ~1 Hz yayin yapiyor, yani 1.0
 *  "pencerenin her saniyesi orneklenmis" demek. Olculemezse null. */
export function density(point) {
  const ticks = point?.observed_ticks;
  const span = point?.observed_span_s;
  if (typeof ticks !== "number" || typeof span !== "number" || span <= 0) {
    return null;
  }
  return Math.min(1, ticks / span);
}

// Cubugun EN AZ yuksekligi. Sifir olamaz: "pencere acilmadi" hali tabanda
// 1px'lik bir cizgi ve sifir yukseklikli bir cubuk ondan ayirt edilemezdi.
export const MIN_BAR_PCT = 14;

/**
 * @returns {{state: string, heightPct: number|null, wideGap: boolean}}
 */
export function coverageShape(point, gapLimitS) {
  if (point?.model_skipped) {
    return { state: SKIPPED, heightPct: 100, wideGap: false };
  }
  const d = density(point);
  if (d == null) {
    return { state: NOT_APPLICABLE, heightPct: null, wideGap: false };
  }
  const wideGap =
    typeof point.observed_max_gap_s === "number" &&
    gapLimitS > 0 &&
    point.observed_max_gap_s > gapLimitS / 2;
  return {
    state: MEASURED,
    heightPct: Math.max(MIN_BAR_PCT, d * 100),
    wideGap,
  };
}
