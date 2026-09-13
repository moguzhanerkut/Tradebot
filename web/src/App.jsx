import { useMemo, useState } from "react";
import Boundary from "./components/Boundary";
import Calibration from "./components/Calibration";
import FairValue from "./components/FairValue";
import MarketList from "./components/MarketList";
import OrderBook from "./components/OrderBook";
import PriceChart from "./components/PriceChart";
import Pulse from "./components/Pulse";
import Trades from "./components/Trades";
import { useLiveHealth, useNow, usePoll } from "./lib/api";
import {
  bookFreezeCell, clobCell, headerStatus, lossCell, measured,
  resolveCell, resolveConflictCell, resolvePendingCell,
  rtdsConnectCell, rtdsRestartCell, spotCell, twapWindowCell, versionCell,
} from "./lib/feed";
import { clock, count, horizon, mmss, symbolFor, usd } from "./lib/format";
import {
  ENDED,
  LIVE,
  PENDING,
  WINDOW_ASSUMED,
  WINDOW_UNKNOWN,
  marketState,
  pickDefault,
  secondsTo,
  twapWindowSource,
} from "./lib/market";

// Toplayici defteri saniyede bir orneklier; daha sik cekmek yeni satir getirmez.
const BOOK_MS = 1000;
const TRADES_MS = 3000;
const PRICES_MS = 5000;
const MARKETS_MS = 15000;

// Baslik durumu `lib/feed.js`e tasindi: iki beslemenin AYRI sorulmasi bir
// karar ve bu dosyada sinanamiyordu (JSX'i `node --test` kosmuyor).
// Bkz. web/src/lib/feed.test.mjs.

/** Toplayıcının kendi sayaçları: arşivden okunamayan, ama en çok önemli olanlar. */
function FeedStrip({ collector }) {
  if (!collector) return null;
  // "0/0 canli" ile "6/6 canli" ayni sakinlikta okunmasin diye abonelik
  // durumu da soruluyor (bkz. clobCell).
  const clob = clobCell(collector);
  // Tampondan DUSEN satirlar ve ARDISIK basarisiz yazimlar ayri arizalar,
  // ikisi de kalici kayip (bkz. lossCell).
  const loss = lossCell(collector);
  // Spot akisinin KESINTILERI. Sessizlik yeniden baglanmalari baska hicbir
  // hucrede gorunmez: watchdog her kesintide yeniden bagladigi icin
  // `price_silent_s` esigi asmaz ve yandaki hucre "akiyor" demeye devam eder.
  const rtds = rtdsRestartCell(collector);
  // HIC KURULAMAMIS baglantilar AYRI HUCRE: yukaridakinin iki sayaci da
  // "soket acildi" varsayar. Acilis el sikismasi hic tamamlanmadiysa
  // ortada akis yoktur ve akisi suclamak yanlis teshistir.
  const connects = rtdsConnectCell(collector);
  // Pencere OLCULDU MU, VARSAYILDI MI. `twap_window_s` her markette dolu
  // oldugu icin bu ayrim hicbir yerde gorunmuyordu.
  const twap = twapWindowCell(collector);
  // DONMUS DEFTER: arsivde "defter degismedi" ile ayni sekle burunuyor,
  // yani bu sayac o arizanin TEK insan-okunur belirtisi.
  const freeze = bookFreezeCell(collector);
  // `price_silent_s == null` "hic tick gelmedi" demek, "az once geldi"
  // degil - ve olculmemis bir besleme AKIYOR sayilmaz (bkz. spotCell).
  const spot = spotCell(collector);
  // Toplayici panonun OKUDUGU semayi yayinliyor mu? Yayinlamiyorsa
  // asagidaki her hucre eksik alanlari "—" gosterir ve bu satir, o
  // "—"larin NEDENINI adiyla soyler (bkz. versionCell).
  const version = versionCell(collector);
  // OLCULMEMIS SAYI UYDURULMAZ: `count(null)` zaten "—" basiyor, ama
  // `collector.tokens_live` alani yoksa `undefined` gelir ve bir
  // `?? 0` eklenmesi "0 token akiyor" diye okunurdu.
  const tokensLive = measured(collector, "tokens_live");
  const tokensTracked = measured(collector, "tokens_tracked");
  const tokensSilent = measured(collector, "tokens_silent");
  const quiet = (tokensSilent ?? 0) > 0;
  // SONUC TOPLAMA. Arsiv sayaclarinin HIC gosteremedigi sey: defter ve
  // fiyat akarken sonuc tablosu bosalabilir, baslik "arsivliyor" der ve
  // kanit kapisinin kapsamasi sessizce coker (olculdu: 1548 markete
  // karsilik 76 sonuc).
  const resolve = resolveCell(collector);
  const resolvePending = resolvePendingCell(collector);
  // CATISMA insanin harekete gecmesi gereken TEK durum; kumulatif,
  // cunku tur basina sayac bir sonraki temiz turda 0'a doner.
  const resolveConflicts = resolveConflictCell(collector);
  return (
    <div className="flex flex-wrap gap-x-6 gap-y-1 border-b border-rule px-4 py-2 text-micro">
      {/* SURUM SATIRI EN BASTA: uyusmazlik varsa yanindaki her sayinin
          "—" olmasinin sebebi budur. */}
      <span className={version.ok ? "text-faint" : "text-warn"}>
        Toplayıcı <span className="num text-ink">{version.text}</span>
        {version.ok ? "" : " · pano bu sürümün alanlarını okuyamıyor"}
      </span>
      <span className={clob.warn || clob.unmeasured ? "text-warn" : "text-dim"}>
        CLOB bağlantısı <span className="num text-ink">{clob.text}</span>
      </span>
      {/* Sessiz token alarm değil: işlem görmeyen market güncelleme üretmez. */}
      <span className="text-dim">
        Akan token{" "}
        <span className="num text-ink">
          {count(tokensLive)}/{count(tokensTracked)}
        </span>
        {quiet ? ` · ${count(tokensSilent)} sessiz` : ""}
      </span>
      {/* IKI AYRI SORU. Yukaridaki "mesaj geliyor mu", bu "arsivlenecek
          defter var mi". Snapshot'i kesilmis bir token mesaj almaya
          devam eder -yani canli gorunur- ama onun icin yazilacak
          hicbir defter yoktur. */}
      <span className="text-dim">
        Açık defter{" "}
        <span className="num text-ink">
          {count(measured(collector, "books_open"))}/{count(tokensTracked)}
        </span>
        {/* ...ve bunun ALARM SEKLI: acilis payini gecmis, yani artik
            savunulamaz hali. Yukaridaki oran her abonelik yenilemesinde
            dogal olarak dusuyor; bu sayi dusmuyor. */}
        {(measured(collector, "tokens_without_book") ?? 0) > 0
          ? ` · ${count(measured(collector, "tokens_without_book"))} snapshot bekliyor`
          : ""}
      </span>
      {/* SPOT BESLEMESI AYRI BIR HUCRE. Defter sayaçları taze dururken bu
          besleme ölebiliyor (ölçüldü: 6.990 saniye) ve modelin strike'ı,
          spot'u ve sigma'sı yalnızca buradan geliyor — yani susarsa
          hiçbir market fiyatlanamaz. */}
      <span className={spot.warn || spot.unmeasured ? "text-warn" : "text-dim"}>
        Spot beslemesi{" "}
        <span className="num text-ink">
          {count(spot.live)}/{count(spot.tracked)}
        </span>
        {" sembol · "}
        {spot.note}
      </span>
      <span className={freeze.warn || freeze.unmeasured ? "text-warn" : "text-dim"}>
        Bayat defter güncellemesi{" "}
        <span className="num text-ink">{freeze.text}</span>
        {freeze.warn ? " · defter donmuş olabilir" : ""}
      </span>
      <span className={twap.warn || twap.unmeasured ? "text-warn" : "text-dim"}>
        TWAP penceresi <span className="num text-ink">{twap.text}</span>
      </span>
      <span className={loss.warn ? "text-ask" : loss.unmeasured ? "text-warn" : "text-dim"}>
        Arşive giremeyen <span className="num text-ink">{loss.text}</span>
        {loss.warn ? " · kalıcı kayıp" : ""}
      </span>
      <span className="text-dim">
        CLOB yeniden bağlanma{" "}
        <span className="num text-ink">
          {count(measured(collector, "clob_restarts"))}
        </span>
      </span>
      <span className={rtds.warn || rtds.unmeasured ? "text-warn" : "text-dim"}>
        Spot yeniden bağlanma{" "}
        <span className="num text-ink">{rtds.text}</span>
        {rtds.warn ? " · o süre arşive yazılmadı" : ""}
      </span>
      <span className={connects.warn || connects.unmeasured ? "text-warn" : "text-dim"}>
        Spot soketi açılamadı{" "}
        <span className="num text-ink">{connects.text}</span>
        {connects.warn ? " · akış hiç başlamadı" : ""}
      </span>
      {/* SONUC TOPLAMA AYRI BIR HUCRE. Bu satırın ölçtüğü şey başka
          hiçbir sayaçta görünmüyor: defter ve fiyat akarken sonuç
          tablosu bomboş kalabilir ve kalibrasyonun tek referansı odur. */}
      <span className={resolve.warn || resolve.unmeasured ? "text-warn" : "text-dim"}>
        Sonuç toplama <span className="num text-ink">{resolve.text}</span>
      </span>
      {/* KAPSAMANIN ÖNCÜ GÖSTERGESİ: aynı gerçek kanıt kapısında da var
          ama `no_resolution` sebep sayacının derinlerinde, yani kapsama
          DÜŞTÜKTEN sonra. */}
      <span className={resolvePending.warn ? "text-warn" : "text-dim"}>
        Sonucu eksik market{" "}
        <span className="num text-ink">{resolvePending.text}</span>
        {resolvePending.impossible
          ? " · son tur hiçbir şey sormadı"
          : ""}
      </span>
      <span className={resolveConflicts.warn ? "text-ask"
        : resolveConflicts.unmeasured ? "text-warn" : "text-dim"}>
        Sonuç çakışması{" "}
        <span className="num text-ink">{resolveConflicts.text}</span>
        {resolveConflicts.warn ? " · insan kararı gerekiyor" : ""}
      </span>
    </div>
  );
}

/**
 * Marketin TWAP penceresinin KAYNAGI: UC hal, uc ayri cumle.
 *
 * Ayrimin KENDISI `lib/market.js`te ve SINANIYOR (`twapWindowSource`);
 * burada yalnizca cumleye cevriliyor. Uc yuzey ayni ayrimi kendi
 * icinde yeniden yazsaydi biri degistiginde otekiler sessizce eski
 * kurala gore cizerdi.
 */
function twapNote(market) {
  const source = twapWindowSource(market);
  if (source === WINDOW_UNKNOWN) {
    return <span className="text-faint"> · penceresinin kaynağı bilinmiyor</span>;
  }
  if (source === WINDOW_ASSUMED) {
    return (
      <span className="text-warn">
        {" "}· bu pencere VARSAYIM: market kendi TWAP penceresini
        yayınlamadı, sabit ufuk tablosundan dolduruldu
      </span>
    );
  }
  return null;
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
  const { data: markets, error: marketsError } = usePoll(
    "/api/markets", MARKETS_MS, []);
  const [slug, setSlug] = useState(null);
  const [side, setSide] = useState("up");
  // Strike konvansiyonu SAYFA duzeyinde tutulur: fair value grafigi ile
  // kalibrasyon olcumu AYNI okumayi gostermeli, yoksa biri "TWAP acilista"
  // digeri "spot acilista" cizer ve ikisi ayni modelin iki yuzu sanilir.
  const [convention, setConvention] = useState("twap_at_open");

  const rows = useMemo(() => markets ?? [], [markets]);

  // Secim slug uzerinden tutulur: liste 15 saniyede bir tazelenir ve nesne
  // kimligi degisir, secim kaymamali. Secili slug listeden dustuyse (ya da
  // henuz secim yoksa) GERCEKTEN SUREN markete duser - render sirasinda
  // turetilir, efektle degil, yoksa her tazelemede fazladan bir render
  // turu olurdu. Onceki kural "bitisi gelecekte olan ilk market" idi ve
  // HENUZ ACILMAMIS markete dusuyordu: acilista bos grafik (bkz.
  // lib/market.js).
  const market =
    rows.find((m) => m.slug === slug) ?? pickDefault(rows, nowMs);
  const token = market ? (side === "up" ? market.token_up : market.token_down) : null;
  const symbol = market ? symbolFor(market.asset) : null;

  const { data: book, loading: bookLoading, error: bookError } = usePoll(
    token ? `/api/book/${encodeURIComponent(token)}` : null, BOOK_MS, null);
  const { data: trades, loading: tradesLoading, error: tradesError } = usePoll(
    token ? `/api/trades?limit=50&token_id=${encodeURIComponent(token)}` : null,
    TRADES_MS, []);
  const { data: prices } = usePoll(
    symbol ? `/api/prices?limit=900&symbol=${encodeURIComponent(symbol)}` : null,
    PRICES_MS, []);

  // KILIT TEK YERDE HESAPLANIR ve HER PANELE ayni deger gider. Baslik
  // `/api/health`i (2 sn, WS) okuyor, market listesi `/api/markets`i
  // (15 sn, yoklama); yalnizca kendi kaynagina bakan paneller AYNI ANDA
  // "arsiv kilitli" ve "henuz market arsivlenmedi" yazabiliyordu. Iki
  // panel ASLA celismesin diye ikisi de bu tek degeri okur.
  const locked = health?.ok === false
    || marketsError?.status === 503
    || bookError?.status === 503
    || tradesError?.status === 503;
  const st = headerStatus(health, connected, nowMs, { locked });
  // UC HAL, UC AYRI GORUNUM. `live`/`degil` ikilisi acilmamis marketi
  // "bitti" diye gosteriyordu.
  const state = marketState(market, nowMs);
  const remaining = secondsTo(market, nowMs);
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
          {/* IKI DAMGA, IKI BESLEME. Tek bir damga (ve ustelik
              `defter ?? fiyat` gibi bir yedekleme) fiyat beslemesinin
              sustugunu HIC gosteremiyordu. */}
          <span className="num text-micro text-faint">
            defter {clock(health?.last_book_ts)} · spot{" "}
            {clock(health?.last_price_ts)} UTC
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

      <FeedStrip collector={health?.collector} />

      <div className="grid grid-cols-2 divide-x divide-y divide-rule border-b border-rule sm:grid-cols-4 sm:divide-y-0">
        <Counter label="Market" value={count(health?.markets)} />
        <Counter
          label="Fiyat tick’i"
          value={count(health?.prices)}
          foot={`son ${clock(health?.last_price_ts)} UTC`}
        />
        <Counter
          label="Defter satırı"
          value={count(health?.books)}
          foot={`son ${clock(health?.last_book_ts)} UTC`}
        />
        <Counter
          label="İşlem"
          value={count(health?.trades)}
          foot={`son ${clock(health?.last_trade_ts)} UTC`}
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
                locked={locked}
                error={marketsError && marketsError.status !== 503
                  ? marketsError.message : null}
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
                      {/* PENCERE NEREDEN GELIYOR. `twap_window_s` her
                          markette dolu, ama degeri marketin KENDI
                          konfigurasyonundan da sabit ufuk tablosundaki
                          VARSAYIMDAN da gelmis olabilir - ve varsayim
                          yanlissa fiyatin tamami yanlistir. */}
                      {twapNote(market)}
                    </p>
                  </div>
                  <div className="text-right">
                    <div
                      className={`num text-[1.75rem] leading-none ${
                        state === ENDED ? "text-faint" : "text-ink"
                      }`}
                    >
                      {state === ENDED ? "kapandı" : mmss(remaining)}
                    </div>
                    <div className="label mt-1">
                      {state === LIVE
                        ? "bitişe kalan"
                        : state === PENDING
                          ? "açılışa kalan"
                          : "arşivde"}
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
                      locked={locked}
                      tokenLabel={side === "up" ? "yukarı" : "aşağı"}
                    />
                  </Region>

                  <div className="min-w-0">
                    {/* KENDI siniri: fair value grafigi tek canvas
                        kutuphanesine dayanan tek bolge, ve bir cizim
                        hatasi paylasilan sinira dusseydi emir defteri,
                        fiyat serisi ve islemler de birlikte kaybolurdu -
                        yani cizilemeyen bir panel yuzunden CALISAN uc
                        panel kararirdi. */}
                    <Boundary key={`fv-${market.slug}-${convention}`}>
                      <FairValue
                        market={market}
                        convention={convention}
                        onConvention={setConvention}
                      />
                    </Boundary>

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
                      <Trades trades={trades ?? []} loading={tradesLoading}
                        locked={locked} />
                    </Region>
                  </div>
                </div>
              </Boundary>
            )}
          </main>
        </div>
      )}

      {/* Kalibrasyon MARKETE bagli degil: butun tamamlanmis marketlerin
          uzerinde olculur, bu yuzden detay bolgesinin disinda ve tam
          genislikte durur. */}
      {!empty && (
        <Boundary>
          <Calibration convention={convention} />
        </Boundary>
      )}

      <footer className="border-t border-rule px-4 py-4 text-micro leading-relaxed text-faint">
        Salt okunur arşiv görünümü. Bu fazda emir gönderilmez; arayüz yalnızca
        toplayıcının yazdığı DuckDB arşivini okur.
      </footer>
    </div>
  );
}
