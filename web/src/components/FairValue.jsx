import FairValueChart from "./FairValueChart";
import { usePoll } from "../lib/api";
import { NOT_APPLICABLE, SKIPPED, coverageShape } from "../lib/coverage";
import { clock, count, pct, points as pointsFmt, secs } from "../lib/format";
import {
  WINDOW_ASSUMED,
  WINDOW_UNKNOWN,
  twapWindowSource,
} from "../lib/market";
import { reasonRows, reasonText } from "../lib/reasons";

// Model yeniden fiyatlaniyor, tick akmaya devam ediyor. 5 sn, fiyat
// serisininkiyle ayni kadans: daha siki cekmek ayni tick'leri tekrar okur.
const FAIRVALUE_MS = 5000;
const SAMPLES = 60;

/**
 * Ornek basina kapsama seridi. UC AYRI HAL, UC AYRI SEKIL:
 *
 *   1. Atlanan an        -> tam boy kehribar blok. Grafikte cizgi orada
 *                           kopar; kopusun kendisi "degisim olmadi" ile
 *                           ayni sekildir, bu serit farki tasir.
 *   2. Pencere acilmadi  -> tabanda ince bir cizgi. `observed_ticks` o
 *                           anda `null`'dur: "sifir kapsama" DEGIL,
 *                           "sorunun henuz anlami yok". Sifir yukseklikte
 *                           bir cubuk ikisini ayni sekle sokardi.
 *   3. Fiyatlanmis an    -> yogunlukla orantili cubuk. Iki tick'ten
 *                           hesaplanmis bir fiyat ile altmis tick'ten
 *                           hesaplanmis bir fiyat ayni yukseklikte
 *                           durmaz.
 */
function Coverage({ rows, gapLimitS }) {
  return (
    <div className="px-4 pb-4">
      <div className="flex items-end gap-px h-6 w-full border-b border-rule">
        {rows.map((p) => {
          // Ayrimin kendisi `lib/coverage.js`te ve SINANIYOR; burada
          // yalnizca sekle cevriliyor.
          const { state, heightPct, wideGap } = coverageShape(p, gapLimitS);
          const t = clock(p.ts);
          if (state === SKIPPED) {
            return (
              <span
                key={p.ts}
                title={`${t} UTC · fiyatlanmadı: ${reasonText(p.model_skipped)}`}
                className="h-full flex-1 bg-warn/25 border-t border-warn/70"
              />
            );
          }
          if (state === NOT_APPLICABLE) {
            return (
              <span
                key={p.ts}
                title={`${t} UTC · kapanış penceresi açılmadı — kapsama ölçülmez`}
                className="h-px flex-1 bg-rule"
              />
            );
          }
          return (
            <span
              key={p.ts}
              title={
                `${t} UTC · ${count(p.observed_ticks)} tick / ` +
                `${secs(p.observed_span_s)} · en büyük boşluk ` +
                `${secs(p.observed_max_gap_s)} (eşik ${secs(gapLimitS)})`
              }
              style={{ height: `${heightPct}%` }}
              className={`flex-1 ${wideGap ? "bg-warn/70" : "bg-pulse/70"}`}
            />
          );
        })}
      </div>
      {/* Efsane de sebepleri TOPLAMAZ: seyrek ama fiyatlanmis bir an ile
          hic fiyatlanmamis bir an ayri satirlardir, cunku ayri seylerdir. */}
      <div className="mt-1.5 flex flex-wrap gap-x-5 gap-y-1 text-micro text-faint">
        <span>kapanış penceresi kapsaması · çubuk = tick/saniye</span>
        <span className="text-warn">kehribar çubuk = eşiğe yakın boşluk</span>
        <span className="text-warn">tam boy blok = fiyatlanmadı</span>
        <span>taban çizgisi = pencere henüz açılmadı</span>
      </div>
    </div>
  );
}

/** Bir taraf olculemediginde sayinin YERINE sebebi yazar. */
function Readout({ label, value, tone, reason, note }) {
  return (
    <div className="min-w-[8rem]">
      <div className={`num text-[1.5rem] leading-none ${tone}`}>{value}</div>
      <div className="label mt-1">{label}</div>
      {reason && (
        <div className="mt-1 max-w-[24ch] text-micro leading-snug text-warn">
          {reasonText(reason)}
        </div>
      )}
      {!reason && note && (
        <div className="mt-1 max-w-[24ch] text-micro leading-snug text-faint">
          {note}
        </div>
      )}
    </div>
  );
}

function Skips({ title, counts, sampled }) {
  const rows = reasonRows(counts);
  if (!rows.length) return null;
  const total = rows.reduce((sum, r) => sum + r.count, 0);
  return (
    <div className="mt-3">
      <div className="text-micro text-dim">
        {title} · <span className="num text-warn">{count(total)}</span>/
        <span className="num">{count(sampled)}</span> an
      </div>
      <ul className="mt-1 space-y-0.5">
        {rows.map((r) => (
          <li key={r.key} className="flex gap-2 text-micro text-dim">
            <span className="num w-6 shrink-0 text-right text-ink">
              {count(r.count)}
            </span>
            <span>{r.text}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Modelin fiyati ile piyasanin fiyati yan yana.
 *
 * FARK BU PROJENIN TUM IDDIASIDIR; bu yuzden ust satirda sayi olarak da
 * durur. Ama yalnizca IKISI DE olculduyse: eksik tarafi son bilinen
 * degerle doldurmak, olculmemis bir farki olculmus gibi gosterirdi.
 */
export default function FairValue({ market, convention, onConvention }) {
  const path = market
    ? `/api/fairvalue/${encodeURIComponent(market.market_id)}` +
      `?convention=${convention}&points=${SAMPLES}`
    : null;
  const { data, error, loading } = usePoll(path, FAIRVALUE_MS, null);

  const rows = data?.points ?? [];
  const last = rows.length ? rows[rows.length - 1] : null;

  // FIYATLANAN MARKET, SECILEN SATIR DEGIL. `data.market` bu yanittaki
  // fiyatlarin HANGI markete ait oldugunu soyleyen tek yer; soldaki
  // liste satiri baska bir ucun (`/api/markets`) cevabidir. Ikisi
  // ayrisabilir - ucta `duplicate_market_id` icin 409 dali bile var - ve
  // ayrismayi yalnizca bu bloga BAKAN bir yuzey gorebilir. Blok uzun
  // sure sessizce yanlis kaldi cunku hicbir yuzey ona bakmiyordu.
  const priced = data?.market ?? null;
  const wrongMarket =
    priced && market && priced.market_id !== market.market_id;
  const pricedWindow = twapWindowSource(priced);

  return (
    <section className="border-t border-rule">
      <header className="flex flex-wrap items-baseline justify-between gap-3 px-4 py-2.5">
        <h2 className="region-title">Fair value ve piyasa</h2>
        {/* Iki konvansiyon IKI AYRI fiyat uretir ve hangisinin dogru
            oldugu bilinmiyor (bkz. pricing/conventions.py). Cizilen
            okumanin adi ekranda durmak zorunda. */}
        <div className="flex gap-1" role="group" aria-label="Strike konvansiyonu">
          {[
            ["twap_at_open", "TWAP açılışta"],
            ["spot_at_open", "Spot açılışta"],
          ].map(([key, text]) => (
            <button
              key={key}
              type="button"
              onClick={() => onConvention(key)}
              aria-pressed={convention === key}
              className={
                "px-2 py-0.5 text-micro transition-colors " +
                (convention === key
                  ? "bg-pulse/20 text-ink"
                  : "text-dim hover:text-ink")
              }
            >
              {text}
            </button>
          ))}
        </div>
      </header>

      {/* FIYATLANAN MARKETIN KENDI CUMLESI. Bu satir `data.market`tan
          okunuyor - soldaki liste satirindan DEGIL. Ayni uyari listede
          de var, ama oradaki BASKA bir ucun cevabi: bu yanittaki
          fiyatlarin varsayima dayanip dayanmadigini yalnizca bu blok
          soyleyebilir. */}
      {wrongMarket && (
        <p className="px-4 pb-2 text-micro leading-relaxed text-warn">
          UYUŞMAZLIK: seçilen market {market.slug}, fiyatlanan market{" "}
          {priced.slug}. Aşağıdaki seri seçilen markete ait DEĞİL.
        </p>
      )}
      {!wrongMarket && pricedWindow === WINDOW_ASSUMED && (
        <p className="px-4 pb-2 max-w-[62ch] text-micro leading-relaxed text-warn">
          Bu seri VARSAYILMIŞ bir TWAP penceresiyle fiyatlandı: market
          kendi penceresini yayınlamadı, sabit ufuk tablosundan
          dolduruldu. Varsayım yanlışsa buradaki fiyatların tamamı
          yanlıştır.
        </p>
      )}
      {!wrongMarket && priced && pricedWindow === WINDOW_UNKNOWN && (
        <p className="px-4 pb-2 text-micro leading-relaxed text-faint">
          Fiyatlanan marketin pencere kaynağı bilinmiyor — “ölçülmüş”
          DEĞİL.
        </p>
      )}

      {error ? (
        <p className="px-4 pb-5 text-micro leading-relaxed text-warn">
          Fair value okunamadı: {String(error.message ?? error)}. Arşiv
          kilitliyse toplayıcı yazmayı bitirince bir sonraki yoklama düzelir.
        </p>
      ) : data?.detail ? (
        <p className="px-4 pb-5 max-w-[62ch] text-micro leading-relaxed text-dim">
          {data.detail === "aralik henuz acilmadi"
            ? "Aralık henüz açılmadı: strike oluşmadan fiyatlanacak bir şey yok. Bu market açıldığında seri buradan başlar."
            : data.detail}
        </p>
      ) : !rows.length ? (
        <p className="px-4 pb-5 text-micro leading-relaxed text-dim">
          {loading ? "Örnekleniyor…" : "Bu market için örneklenecek an yok."}
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-start gap-x-10 gap-y-4 px-4 pb-4">
            <Readout
              label="model P(yukarı)"
              value={pct(last?.prob_up)}
              tone={last?.prob_up == null ? "text-faint" : "text-pulse"}
              reason={last?.model_skipped}
              // Pencere KAPANDIYSA varyans sifirdir ve olasilik tam 0 ya
              // da 1 cikar. O sayi bir TAHMIN degil, kapanmis bir hesabin
              // raporu; "model %100 emin" diye okunmamali.
              note={
                last?.window_progress >= 1
                  ? "pencere kapandı — belirsizlik kalmadı, bu bir tahmin değil"
                  : null
              }
            />
            <Readout
              label="piyasa ortası"
              value={pct(last?.mid)}
              tone={last?.mid == null ? "text-faint" : "text-ink"}
              reason={last?.market_skipped}
              // IKI AYRI NOT, IKI AYRI GERCEK - ve ikisi de sayinin
              // yaninda durmali.
              //
              // 1. TEK TARAFLI DEFTER. `book_sides` "two_sided" degilse
              //    eksik taraf IZGARA SINIRIDIR (bid_only -> satis 1.0,
              //    ask_only -> alis 0.0), yani gozlenmis bir emir DEGIL.
              //    Alan yayinlaniyordu ama pano onu OKUMUYORDU: 1.0'lik
              //    uydurma bir satistan cikan orta, gercek iki tarafli
              //    bir ortayla AYNI sayiyi basiyordu ve gorunen sakin
              //    olandi.
              // 2. Esigi gecmeyen ama taze de olmayan bir defter,
              //    hicbir iz birakmadan "su anki fiyat" gibi okunurdu.
              note={
                [
                  last?.mid != null && last?.book_sides &&
                  last.book_sides !== "two_sided"
                    ? (last.book_sides === "bid_only"
                        ? "tek taraflı defter: satış ızgara sınırı (1,0) — gözlenmiş emir değil"
                        : "tek taraflı defter: alış ızgara sınırı (0,0) — gözlenmiş emir değil")
                    : null,
                  last?.book_age_s > 5
                    ? `defter ${secs(last.book_age_s)} önce görüldü`
                    : null,
                ].filter(Boolean).join(" · ") || null
              }
            />
            <Readout
              label="fark (puan)"
              value={pointsFmt(last?.gap)}
              tone={last?.gap == null ? "text-faint" : "text-ink"}
            />
            <div className="ml-auto text-right text-micro leading-relaxed text-dim">
              <div>
                <span className="num text-ink">{count(data.priced)}</span>/
                <span className="num">{count(data.sampled)}</span> an fiyatlandı
              </div>
              <div>
                <span className="num text-ink">{count(data.quoted)}</span>/
                <span className="num">{count(data.sampled)}</span> an kotasyonlu
              </div>
              {/* OLCUMUN KENDI ESIKLERI SAYININ YANINDA DURUR. Ucu de
                  yayinlaniyordu ama yalnizca yari omur okunuyordu:
                  okuyan, sigma'nin hangi pencereden ve ortanin hangi
                  bayatlik esigi altinda cikttigini soramiyordu. */}
              <div className="text-faint">
                {data.convention === "twap_at_open"
                  ? "strike = açılıştaki TWAP"
                  : "strike = açılıştaki spot"}{" "}
                · σ yarı ömrü {count(data.vol_halflife_s)} sn · σ penceresi{" "}
                {count(data.vol_lookback_s)} sn · defter tazelik eşiği{" "}
                {count(data.book_staleness_s)} sn
              </div>
              {/* Kotasyonun HANGI token'dan okundugu yazili durmali:
                  yandaki emir defteri "Asagi" secilmisken bu sayinin da
                  ona ait oldugu sanilirdi. */}
              <div className="text-faint">
                {data.quote_basis === "token_up"
                  ? "kotasyon: yukarı token"
                  : "kotasyon: aşağı token, 1 − fiyat ile çevrildi"}
              </div>
            </div>
          </div>

          <FairValueChart points={rows} gapLimitS={data.gap_limit_s} />
          <Coverage rows={rows} gapLimitS={data.gap_limit_s} />

          <div className="px-4 pb-5">
            {/* MODEL TARAFI ILE PIYASA TARAFI AYRI LISTELER. "Fiyatlanamadi"
                ile "kotasyon yok" bambaska arizalardir; tek listede
                toplanirlarsa hangisinin bozuk oldugu kaybolur. */}
            <Skips
              title="Model fiyatlamadı"
              counts={data.model_skipped}
              sampled={data.sampled}
            />
            <Skips
              title="Piyasa fiyatı okunamadı"
              counts={data.market_skipped}
              sampled={data.sampled}
            />
          </div>
        </>
      )}
    </section>
  );
}
