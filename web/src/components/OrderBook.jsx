import { clock, price4, size2 } from "../lib/format";

const DEPTH = 12;

function Level({ level, max, side }) {
  const width = max > 0 ? (level.size / max) * 100 : 0;
  const tone = side === "bid" ? "text-bid" : "text-ask";
  const fill = side === "bid" ? "bg-bid/12" : "bg-ask/12";

  return (
    <li className="relative flex items-center justify-between px-3 py-[3px]">
      <span
        className={`absolute inset-y-0 right-0 ${fill}`}
        style={{ width: `${width}%` }}
        aria-hidden="true"
      />
      <span className={`num relative text-[0.8125rem] ${tone}`}>
        {price4(level.price)}
      </span>
      <span className="num relative text-[0.8125rem] text-dim">
        {size2(level.size)}
      </span>
    </li>
  );
}

export default function OrderBook({ book, loading, tokenLabel, locked }) {
  const bids = (book?.bids ?? []).slice(0, DEPTH);
  const asks = (book?.asks ?? []).slice(0, DEPTH);
  const max = Math.max(
    0,
    ...bids.map((l) => l.size),
    ...asks.map((l) => l.size),
  );
  const spread =
    bids.length && asks.length ? asks[0].price - bids[0].price : null;

  if (!bids.length && !asks.length) {
    // "Yukleniyor" ile "veri yok" ayri seyler: token degisince eski defter
    // ekranda birakilmiyor, ama bu bosluk "arsivde yok" diye okunmamali.
    return (
      <p className="px-4 py-6 text-micro leading-relaxed text-dim">
        {/* UC HAL: yukleniyor / arsiv KILITLI / gercekten yok. Kilitliyken
            "henuz defter anligi yok" demek, ayni anda "arsiv kilitli"
            diyen baslikla CELISIR. */}
        {loading
          ? "Defter alınıyor."
          : locked
            ? "Arşiv kilitli: toplayıcı dosyayı yazarken tutuyor, defter şu an OKUNAMIYOR. Bu boşluk defterin arşivde olmadığı anlamına gelmez."
            : "Bu token için henüz defter anlığı yok. Toplayıcı defteri saniyede bir örnekliyor; market açıldığında ilk anlık birkaç saniye içinde düşer."}
      </p>
    );
  }

  return (
    <div>
      <div className="flex items-baseline justify-between px-3 pb-1 text-micro text-faint">
        <span>Fiyat · {tokenLabel}</span>
        <span>Miktar</span>
      </div>

      {/* Satislar en iyiden uzaga: ortadaki makasa en yakin satir en iyi teklif. */}
      <ul className="flex flex-col-reverse">
        {asks.map((l, i) => (
          <Level key={`a${i}`} level={l} max={max} side="ask" />
        ))}
      </ul>

      <div className="my-1 flex items-center justify-between border-y border-rule px-3 py-1.5">
        <span className="text-micro text-dim">Makas</span>
        <span className="num text-[0.8125rem] text-ink">
          {spread == null ? "—" : price4(spread)}
        </span>
      </div>

      <ul>
        {bids.map((l, i) => (
          <Level key={`b${i}`} level={l} max={max} side="bid" />
        ))}
      </ul>

      <p className="px-3 pt-2 text-micro text-faint">
        Anlık {clock(book?.ts)} UTC
      </p>
    </div>
  );
}
