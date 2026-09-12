import { clock, price4, size2 } from "../lib/format";

const ROWS = 18;

export default function Trades({ trades, loading, locked }) {
  if (!trades.length) {
    return (
      <p className="px-4 py-6 text-micro leading-relaxed text-dim">
        {/* Kilitliyken "henuz islem arsivlenmedi" demek, basligin
            "arsiv kilitli" cumlesini yalanlar. */}
        {loading
          ? "İşlemler alınıyor."
          : locked
            ? "Arşiv kilitli: işlemler şu an OKUNAMIYOR."
            : "Bu markette henüz gerçekleşen işlem arşivlenmedi."}
      </p>
    );
  }

  return (
    <table className="w-full">
      <thead>
        <tr className="text-micro text-faint">
          <th className="px-3 pb-1 text-left font-normal">Saat (UTC)</th>
          <th className="px-3 pb-1 text-left font-normal">Yön</th>
          <th className="px-3 pb-1 text-right font-normal">Fiyat</th>
          <th className="px-3 pb-1 text-right font-normal">Miktar</th>
        </tr>
      </thead>
      <tbody>
        {trades.slice(0, ROWS).map((t, i) => {
          const buy = String(t.side).toUpperCase() === "BUY";
          return (
            <tr key={`${t.ts}-${i}`} className="odd:bg-panel/40">
              <td className="num px-3 py-[3px] text-[0.8125rem] text-dim">
                {clock(t.ts)}
              </td>
              {/* Yon yalnizca renkle anlatilmiyor: renk korlugunde alis ile
                  satis ayirt edilemez hale gelirdi. */}
              <td
                className={`px-3 py-[3px] text-micro ${
                  buy ? "text-bid" : "text-ask"
                }`}
              >
                {buy ? "alış" : "satış"}
              </td>
              <td
                className={`num px-3 py-[3px] text-right text-[0.8125rem] ${
                  buy ? "text-bid" : "text-ask"
                }`}
              >
                {price4(t.price)}
              </td>
              <td className="num px-3 py-[3px] text-right text-[0.8125rem] text-dim">
                {size2(t.size)}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
