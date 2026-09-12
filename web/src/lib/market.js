/**
 * Bir marketin UC hali - ve ucunun de gorunur olmasi.
 *
 * Once IKI hal vardi: `remaining > 0` ise "canli", degilse "bitti". Bu,
 * HENUZ ACILMAMIS bir marketi (range_start gelecekte) "bitti" diye
 * gosteriyordu; ustelik panonun varsayilan secimi "bitisi gelecekte olan
 * ilk market" oldugu icin tam da o markete dusuyordu. Acilis ekraninda
 * gorunen sey bos bir grafik ve altinda "bitti" yazisiydi - iki bambaska
 * hal (baslamadi / bitti) tek sekle cokmustu ve gorunen, aciklamasi en
 * sakin olandi.
 */
export const PENDING = "pending";   // aralik henuz acilmadi
export const LIVE = "live";         // aralik suruyor
export const ENDED = "ended";       // aralik bitti

const ms = (iso) => new Date(iso).getTime();

/** Marketin `nowMs` anindaki hali. */
export function marketState(market, nowMs) {
  if (!market) return null;
  const start = ms(market.range_start);
  const end = ms(market.range_end);
  if (Number.isNaN(start) || Number.isNaN(end)) return null;
  if (nowMs < start) return PENDING;
  if (nowMs < end) return LIVE;
  return ENDED;
}

/** Acilisa kalan saniye (PENDING), bitise kalan saniye (LIVE), yoksa null. */
export function secondsTo(market, nowMs) {
  const state = marketState(market, nowMs);
  if (state === PENDING) return (ms(market.range_start) - nowMs) / 1000;
  if (state === LIVE) return (ms(market.range_end) - nowMs) / 1000;
  return null;
}

/**
 * Pano acildiginda secili gelecek market.
 *
 * SIRA BIR KARARDIR: once GERCEKTEN SUREN market (grafigi dolu, defteri
 * akiyor), yoksa en yakinda ACILACAK olan, yoksa EN SON biten. Onceki
 * kural "bitisi gelecekte olan ilk market" idi ve acilmamis bir markete
 * dusuyordu: ilk bakista bos bir grafik.
 */
export function pickDefault(markets, nowMs) {
  const rows = markets ?? [];
  if (!rows.length) return null;
  const live = rows.filter((m) => marketState(m, nowMs) === LIVE);
  if (live.length) {
    // Birden fazla varlik ayni anda canli olabilir; en once bitecek olan
    // en cok bilgi tasiyandir (TWAP penceresine en yakin).
    return live.reduce((a, b) => (ms(a.range_end) <= ms(b.range_end) ? a : b));
  }
  const pending = rows.filter((m) => marketState(m, nowMs) === PENDING);
  if (pending.length) {
    return pending.reduce(
      (a, b) => (ms(a.range_start) <= ms(b.range_start) ? a : b));
  }
  return rows.reduce((a, b) => (ms(a.range_end) >= ms(b.range_end) ? a : b));
}

/**
 * Marketin TWAP penceresinin KAYNAGI - UC hal, uc ayri gercek.
 *
 *   MEASURED -> market kendi penceresini yayinladi (`twap_lookback_s` dolu)
 *   ASSUMED  -> yayinlamadi, sabit ufuk tablosuna dusuldu (alan null)
 *   UNKNOWN  -> alan yanitta HIC yok (eski sunucu) - "olculmus" DEGIL
 *
 * Ucuncusu ikincisiyle birlestirilemez: "kaynak bilinmiyor" ile "varsayim"
 * ayri gerceklerdir ve varsayim yanlissa fiyatin TAMAMI yanlistir.
 *
 * TEK KOPYA. Ayrim once uc yerde ayri ayri yaziliydi (App, MarketList, ve
 * hicbiri `/api/fairvalue` yanitina bakmiyordu); uc kopyadan biri
 * degistiginde otekiler sessizce eski kurala gore cizerdi.
 */
export const WINDOW_MEASURED = "measured";
export const WINDOW_ASSUMED = "assumed";
export const WINDOW_UNKNOWN = "unknown";

export function twapWindowSource(market) {
  if (!market || !("twap_lookback_s" in market)) return WINDOW_UNKNOWN;
  return market.twap_lookback_s == null ? WINDOW_ASSUMED : WINDOW_MEASURED;
}
