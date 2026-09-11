const NUM = new Intl.NumberFormat("tr-TR");

export const count = (n) => (n == null ? "—" : NUM.format(n));

// Saatler HER ZAMAN UTC. Arsivdeki her damga UTC ve dogrulama belgelerindeki
// her sayi da oyle; yerel saate cevirmek (bu makinede UTC+3) panoyu kendi
// verisiyle uc saat cakisir hale getiriyordu. Bolgeyi gosteren etiket
// cagiranda durur (ornegin "son 12:33:07 UTC"), boylece tablo satirlarinda
// her hucreye "UTC" yazmak gerekmez.
export const clock = (iso) =>
  iso
    ? new Date(iso).toLocaleTimeString("tr-TR", {
        hour12: false,
        timeZone: "UTC",
      })
    : "—";

/** Saniyeyi mm:ss'e cevirir; negatifse "00:00". */
export function mmss(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

/** "15dk" / "5dk" - market ufku. */
export const horizon = (s) => `${Math.round(s / 60)}dk`;

/** Kac saniye once? Bilinmiyorsa null. */
export function ageSeconds(iso, now = Date.now()) {
  if (!iso) return null;
  const t = new Date(iso).getTime();
  return Number.isNaN(t) ? null : (now - t) / 1000;
}

/** RTDS sembolu borsa cifti bicimindedir: "btc" → "btcusdt". */
export const symbolFor = (asset) => `${asset}usdt`;

// Sayi bekleyen her yer once turu dogrular: tek bozuk deger salt-okunur bir
// panoyu bastan asagi cokertmemeli (React kok bilesende hata yakalayici yok).
const isNum = (v) => typeof v === "number" && Number.isFinite(v);

export const price4 = (p) => (isNum(p) ? p.toFixed(4) : "—");
export const size2 = (s) => (isNum(s) ? s.toFixed(2) : "—");

export const usd = (p) =>
  isNum(p) ? p.toLocaleString("tr-TR", { maximumFractionDigits: 2 }) : "—";

const PCT = new Intl.NumberFormat("tr-TR", {
  style: "percent",
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

/** Olasilik: 0.528 -> "%52,8". Olculmemisse "—". */
export const pct = (p) => (isNum(p) ? PCT.format(p) : "—");

/**
 * Iki olasilik arasindaki fark PUAN cinsinden, isaretiyle: 0.038 -> "+3,8".
 * Yuzde ile puan bilerek ayri bicimleniyor: "%3,8 fark" ile "3,8 puan fark"
 * ayni sey degil ve panoda ikisi yan yana duruyor.
 */
export const points = (d) =>
  isNum(d)
    ? `${d >= 0 ? "+" : "−"}${Math.abs(d * 100).toFixed(1).replace(".", ",")}`
    : "—";

/** Saniye: 1.25 -> "1,2 sn". */
export const secs = (s) =>
  isNum(s) ? `${s.toFixed(1).replace(".", ",")} sn` : "—";
