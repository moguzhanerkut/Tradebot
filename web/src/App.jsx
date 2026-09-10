import { useMemo, useState } from "react";
import Boundary from "./components/Boundary";
import MarketList from "./components/MarketList";
import OrderBook from "./components/OrderBook";
import PriceChart from "./components/PriceChart";
import Pulse from "./components/Pulse";
import Trades from "./components/Trades";
import { useLiveHealth, useNow, usePoll } from "./lib/api";
import { ageSeconds, clock, count, horizon, mmss, symbolFor, usd } from "./lib/format";

// Toplayici defteri saniyede bir orneklier; daha sik cekmek yeni satir getirmez.
const BOOK_MS = 1000;
const TRADES_MS = 3000;
const PRICES_MS = 5000;
const MARKETS_MS = 15000;
// Son kayit bundan eskiyse akis durmus sayilir (1 Hz kadans + paylar).
const STALE_S = 15;

function status(health, connected, nowMs) {
  if (!connected) {
    return {
      text: "bağlantı yok",
      dot: "bg-ask",
      detail: "Sunucu kapalı. Başlatmak için: uvicorn polybot.api.server:app_factory --factory",
    };
  }
  if (health?.ok === false) {
    return {
      text: "arşiv kilitli",
      dot: "bg-warn",
      detail: "Toplayıcı arşiv dosyasını yazarken tutuyor; okuma kilidi kalkınca bağlanır.",
    };
  }
  const age = ageSeconds(health?.last_book_ts ?? health?.last_price_ts, nowMs);
  if (age == null) return { text: "arşiv boş", dot: "bg-faint", detail: null };
  if (age > STALE_S) {
    return {
      text: "veri durdu",
      dot: "bg-warn",
      detail: `Son kayıt ${Math.round(age)} saniye önce.`,
    };
  }
  return { text: "arşivliyor", dot: "bg-bid", detail: null };
}

function Counter({ label, value, foot }) {
  return (
    <div className="px-4 py-3">
      <div className="num text-[1.375rem] leading-tight text-ink">{value}</div>
      <div className="label mt-0.5">{label}</div>
      {foot && <div className="mt-1 text-micro text-faint">{foot}</div>}
    </div>
  );
}

function Region({ title, aside, children, className = "" }) {
  return (
    <section className={`border-t border-rule ${className}`}>
      <header className="flex items-baseline justify-between gap-3 px-4 py-2.5">
        <h2 className="region-title">{title}</h2>
        {aside}
      </header>
      {children}
    </section>
  );
}

export default function App() {
  const { health, connected } = useLiveHealth();
  const nowMs = useNow(1000);
  const { data: markets } = usePoll("/api/markets", MARKETS_MS, []);
  const [slug, setSlug] = useState(null);
  const [side, setSide] = useState("up");

  const rows = useMemo(() => markets ?? [], [markets]);

  // Secim slug uzerinden tutulur: liste 15 saniyede bir tazelenir ve nesne
  // kimligi degisir, secim kaymamali. Secili slug listeden dustuyse (ya da
  // henuz secim yoksa) suren ilk markete duser - render sirasinda turetilir,
  // efektle degil, yoksa her tazelemede fazladan bir render turu olurdu.
  const fallback = rows.find(
    (m) => new Date(m.range_end).getTime() > nowMs) ?? rows[0];
  const market =
    rows.find((m) => m.slug === slug) ?? fallback ?? null;
  const token = market ? (side === "up" ? market.token_up : market.token_down) : null;
  const symbol = market ? symbolFor(market.asset) : null;

  const { data: book, loading: bookLoading } = usePoll(
    token ? `/api/book/${encodeURIComponent(token)}` : null, BOOK_MS, null);
  const { data: trades, loading: tradesLoading } = usePoll(
    token ? `/api/trades?limit=50&token_id=${encodeURIComponent(token)}` : null,
    TRADES_MS, []);
  const { data: prices } = usePoll(
    symbol ? `/api/prices?limit=900&symbol=${encodeURIComponent(symbol)}` : null,
    PRICES_MS, []);

  const st = status(health, connected, nowMs);
  const remaining = market
    ? (new Date(market.range_end).getTime() - nowMs) / 1000
    : null;
  const live = remaining != null && remaining > 0;
  const lastPrice = prices?.length ? prices[prices.length - 1].price : null;
  const empty = health?.ok && !health.markets && !health.prices;

  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-x-6 gap-y-2 border-b border-rule bg-void/95 px-4 py-3 backdrop-blur">
        <div className="flex items-baseline gap-3">
          <span className="text-[0.9375rem] font-semibold tracking-tight text-ink">
            polybot
          </span>
          <span className="text-micro text-dim">arşiv görünümü</span>
        </div>
        <div className="flex items-center gap-2">
          <span className={`h-1.5 w-1.5 rounded-full ${st.dot}`} aria-hidden="true" />
          <span className="text-micro text-ink">{st.text}</span>
          <span className="num text-micro text-faint">
            {clock(health?.last_book_ts ?? health?.last_price_ts)}
          </span>
        </div>
      </header>

      {st.detail && (
        <p className="border-b border-rule bg-panel px-4 py-2 text-micro text-dim">
          {st.detail}
        </p>
      )}

      <div className="border-b border-rule px-4 pb-5 pt-6">
        <Pulse health={health} />
      </div>

      <div className="grid grid-cols-2 divide-x divide-y divide-rule border-b border-rule sm:grid-cols-4 sm:divide-y-0">
        <Counter label="Market" value={count(health?.markets)} />
        <Counter
          label="Fiyat tick’i"
          value={count(health?.prices)}
          foot={`son ${clock(health?.last_price_ts)}`}
        />
        <Counter
          label="Defter satırı"
          value={count(health?.books)}
          foot={`son ${clock(health?.last_book_ts)}`}
        />
        <Counter
          label="İşlem"
          value={count(health?.trades)}
          foot={`son ${clock(health?.last_trade_ts)}`}
        />
      </div>

      {empty ? (
        <div className="px-4 py-10">
          <h2 className="text-[0.9375rem] font-medium text-ink">Arşiv boş.</h2>
          <p className="mt-2 max-w-[62ch] leading-relaxed text-dim">
            Toplayıcıyı başlatın; market keşfi, fiyat akışı ve emir defteri
            birkaç saniye içinde buraya düşmeye başlar.
          </p>
          <code className="num mt-4 inline-block border border-rule bg-panel px-3 py-2 text-[0.8125rem] text-ink">
            python -m polybot.collector
          </code>
        </div>
      ) : (
        <div className="lg:grid lg:grid-cols-[17rem_minmax(0,1fr)]">
          <aside className="border-b border-rule lg:sticky lg:top-[3.25rem] lg:h-[calc(100vh-3.25rem)] lg:overflow-y-auto lg:border-b-0 lg:border-r">
            <header className="flex items-baseline justify-between gap-3 px-4 py-2.5">
              <h2 className="region-title">Marketler</h2>
              <span className="num text-micro text-faint">{rows.length}</span>
            </header>
            <div className="max-h-[19rem] overflow-y-auto border-t border-rule lg:max-h-none">
              <MarketList
                markets={rows}
                selected={market}
                onSelect={(m) => setSlug(m.slug)}
                nowMs={nowMs}
              />
            </div>
          </aside>

          <main className="min-w-0">
            {!market ? (
              <p className="px-4 py-10 leading-relaxed text-dim">
                Market listesi dolduğunda soldan bir market seçin.
              </p>
            ) : (
              <Boundary key={market.slug}>
                <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-2 px-4 py-4">
                  <div className="min-w-0">
                    <h1 className="num truncate text-[1.0625rem] text-ink">
                      {market.slug}
                    </h1>
                    <p className="mt-1 text-micro text-dim">
                      {horizon(market.horizon_s)} ufuk · son{" "}
                      {market.twap_window_s} saniyenin TWAP’ı ile kapanır
                    </p>
                  </div>
                  <div className="text-right">
                    <div
                      className={`num text-[1.75rem] leading-none ${
                        live ? "text-ink" : "text-faint"
                      }`}
                    >
                      {live ? mmss(remaining) : "kapandı"}
                    </div>
                    <div className="label mt-1">
                      {live ? "bitişe kalan" : "arşivde"}
                    </div>
                  </div>
                </div>

                <div className="xl:grid xl:grid-cols-[minmax(0,20rem)_minmax(0,1fr)]">
                  <Region
                    title="Emir defteri"
                    className="xl:border-r"
                    aside={
                      <div className="flex gap-1" role="group" aria-label="Token seçimi">
                        {[
                          ["up", "Yukarı"],
                          ["down", "Aşağı"],
                        ].map(([key, text]) => (
                          <button
                            key={key}
                            type="button"
                            onClick={() => setSide(key)}
                            aria-pressed={side === key}
                            className={
                              "px-2 py-0.5 text-micro transition-colors " +
                              (side === key
                                ? "bg-pulse/20 text-ink"
                                : "text-dim hover:text-ink")
                            }
                          >
                            {text}
                          </button>
                        ))}
                      </div>
                    }
                  >
                    <OrderBook
                      book={book}
                      loading={bookLoading}
                      tokenLabel={side === "up" ? "yukarı" : "aşağı"}
                    />
                  </Region>

                  <div className="min-w-0">
                    <Region
                      title={`${market.asset.toUpperCase()} fiyatı`}
                      aside={
                        <span className="num text-[0.8125rem] text-ink">
                          {usd(lastPrice)}
                        </span>
                      }
                    >
                      <PriceChart rows={prices ?? []} symbol={symbol} />
                    </Region>

                    <Region
                      title="Son işlemler"
                      aside={
                        <span className="text-micro text-faint">
                          {side === "up" ? "yukarı" : "aşağı"} token
                        </span>
                      }
                    >
                      <Trades trades={trades ?? []} loading={tradesLoading} />
                    </Region>
                  </div>
                </div>
              </Boundary>
            )}
          </main>
        </div>
      )}

      <footer className="border-t border-rule px-4 py-4 text-micro leading-relaxed text-faint">
        Salt okunur arşiv görünümü. Bu fazda emir gönderilmez; arayüz yalnızca
        toplayıcının yazdığı DuckDB arşivini okur.
      </footer>
    </div>
  );
}
