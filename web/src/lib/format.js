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
