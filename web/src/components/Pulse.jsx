import { useEffect, useRef, useState } from "react";
import { count } from "../lib/format";
import { measured } from "../lib/feed";

// Sunucu durumu 2 saniyede bir itiyor; 72 dilim ~2,5 dakikalik gecmis.
const SLOTS = 72;

/**
 * Arsivin KAYNAKLARI, sabit sirada.
 *
 * NEDEN KAYNAK BASINA. Eskiden tek bir "satir/sn" sayisi vardi ve
 * `books` toplami eziyordu: canli olcumde `books` 117 milyon satirken
 * `prices` yaninda kalir, yani SPOT BESLEMESI TAMAMEN OLSE serit gozle
 * gorulur bicimde degismezdi. Bir sayi, etiketinin sordugu sorudan
 * baskasini cevaplamamali: "arsive kac satir iniyor" sorusunun cevabi
 * toplamdir, ama "hangi besleme akiyor" sorusunun cevabi DEGILDIR ve
 * insan o sayiya bakarken ikincisini soruyordu.
 */
const SOURCES = [
  ["books", "defter"],
  ["prices", "fiyat"],
  ["trades", "işlem"],
  ["markets", "market"],
];

/** Saniyede kac satir: negatif olamaz, olculmemisse null. */
function rate(now, before, seconds) {
  if (now == null || before == null) return null;
  return Math.max(0, (now - before) / seconds);
}

/**
 * Ardisik iki durum itmesi arasindaki satir farkini saniyeye boler.
 * Sayaclarin ARTIYOR olmasi toplayicinin yasadiginin tek dogrudan kanitidir;
 * bu yuzden sayfanin en buyuk ogesi bu serit.
 *
 * `bars` TOPLAMIN gecmisi (serit), `parts` son olcumun KAYNAK BASINA
 * kirilimi. Ikisi ayri soru ve ayri sayi.
 */
function useThroughput(health) {
  // TEK durum nesnesi: iki ayri `setState` cagrisi ardisik iki render
  // turu uretirdi ve seridin dilimleri kirilimla ayni ANA ait olmazdi.
  const [series, setSeries] = useState(
    () => ({ bars: Array(SLOTS).fill(null), parts: null }));
  const prev = useRef(null);

  useEffect(() => {
    if (!health) return;
    // `?? 0` YOK: alan yayinlanmamissa (ya da arsiv kilitliyken null
    // geldiyse) "0 satir" demek, olculmemis bir seyi olculmus gibi
    // gostermek olurdu.
    const counts = {};
    for (const [key] of SOURCES) counts[key] = measured(health, key);
    const stamp = Date.now();
    const before = prev.current;
    prev.current = { counts, stamp, ok: health.ok };
    // Ilk orneklem yalnizca referans; kilitliyken de fark anlamsiz.
    if (!before || !health.ok || !before.ok) return;
    const dt = Math.max(0.001, (stamp - before.stamp) / 1000);
    const next = {};
    for (const [key] of SOURCES) {
      next[key] = rate(counts[key], before.counts[key], dt);
    }
    // Toplam, YALNIZCA olculmus kaynaklardan kurulur; hicbiri
    // olculmediyse serit ilerlemez - uydurma bir sifir dilimi
    // "satir gelmedi" diye okunurdu.
    const known = SOURCES.map(([key]) => next[key]).filter((v) => v != null);
    const total = known.length ? known.reduce((a, b) => a + b, 0) : null;
    setSeries((s) => ({
      bars: total == null ? s.bars : [...s.bars.slice(1), total],
      parts: next,
    }));
  }, [health]);

  return series;
}

/** "12,3" / "—". Olculmemis ile sifir ayni karaktere cokmez. */
const oneDp = (v) => (v == null ? "—" : v.toFixed(1).replace(".", ","));

export default function Pulse({ health }) {
  const { bars, parts } = useThroughput(health);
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
          satır/sn · toplam
        </span>
      </div>

      {/* KAYNAK BASINA KIRILIM. Toplam `books` tarafindan domine ediliyor
          (117M satir); bu satir olmadan spot beslemesi tamamen olse bile
          yukaridaki sayi ve asagidaki serit gozle gorulur bicimde
          degismezdi. Sifir akan bir kaynak SAKIN GRI degil, kendi
          tonunda yazilir - ama alarmi yine de baslik ve FeedStrip
          tasir: burasi bir olcu, bir uyari degil. */}
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-micro">
        {SOURCES.map(([key, label]) => (
          <span key={key} className={parts?.[key] ? "text-dim" : "text-faint"}>
            {label}{" "}
            <span className="num text-ink">{oneDp(parts?.[key] ?? null)}</span>
          </span>
        ))}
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
        {bars.map((r, i) => (
          <span
            key={i}
            className={
              "min-w-[2px] flex-1 rounded-[1px] transition-[height] duration-500 " +
              // Henuz orneklenmemis dilim ile "satir gelmedi" ayri okunmali:
              // ikisi de kisa, ama bos dilim cizgi tonunda, sifir olcum daha
              // belirgin. Alarmi serit degil, basliktaki durum tasir.
              (r == null ? "bg-rule" : r > 0 ? "bg-pulse" : "bg-faint")
            }
            style={{
              height:
                r == null || r === 0
                  ? "3px"
                  : `${Math.max(4, (r / peak) * 100)}%`,
            }}
          />
        ))}
      </div>
    </div>
  );
}
