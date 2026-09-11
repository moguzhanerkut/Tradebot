import { useRequest } from "../lib/api";
import { clock, count, pct } from "../lib/format";
import { reasonRows } from "../lib/reasons";

// SVG kutusu. Egri 0-1 x 0-1 bir kare; kenar paylari eksen yazilari icin.
const BOX = 260;
const PAD = 28;
const SPAN = BOX - PAD * 2;

const x = (p) => PAD + p * SPAN;
const y = (p) => BOX - PAD - p * SPAN;

/**
 * Guvenilirlik egrisi.
 *
 * BOS KOVA CIZILMEZ, ISARETLENIR. `observed_rate === null` "bu aralikta
 * hic tahmin yok" demektir; 0.0 ise "bu aralikta hic Up cikmadi", yani
 * OLCULMUS bir sonuc. Bos kovayi 0'a koymak, modelin hic girmedigi
 * bolgeyi olculmus gibi gosterir ve egriyi kose kose asagi ceker.
 */
function Curve({ bins }) {
  const filled = bins.filter((b) => b.count > 0 && b.observed_rate != null);
  const maxCount = Math.max(1, ...filled.map((b) => b.count));
  // Dolu kovalar ARDISIK olduklari surece birlestirilir: aradaki bos kova
  // cizgiyi KOPARIR, yoksa uzerinden atlanan aralik olculmus gibi durur.
  const runs = [];
  let run = [];
  for (const b of bins) {
    if (b.count > 0 && b.observed_rate != null) {
      run.push(b);
    } else {
      if (run.length > 1) runs.push(run);
      run = [];
    }
  }
  if (run.length > 1) runs.push(run);

  return (
    <svg
      viewBox={`0 0 ${BOX} ${BOX}`}
      className="h-64 w-64 shrink-0"
      role="img"
      aria-label="Güvenilirlik eğrisi"
    >
      <rect
        x={PAD}
        y={PAD}
        width={SPAN}
        height={SPAN}
        fill="none"
        stroke="#1D2836"
      />
      {/* Mukemmel kalibrasyon dogrusu */}
      <line
        x1={x(0)}
        y1={y(0)}
        x2={x(1)}
        y2={y(1)}
        stroke="#4E5C72"
        strokeDasharray="3 3"
      />
      {/* Bos kovalar: cizilmeyen bolge kehribar tarama ile isaretlenir */}
      {bins
        .filter((b) => b.count === 0)
        .map((b) => (
          <rect
            key={b.lower}
            x={x(b.lower)}
            y={PAD}
            width={x(b.upper) - x(b.lower)}
            height={SPAN}
            fill="#E8A33D"
            fillOpacity="0.07"
          >
            <title>
              {`${pct(b.lower)}–${pct(b.upper)}: hiç tahmin yok — ölçülmedi`}
            </title>
          </rect>
        ))}
      {runs.map((r) => (
        <polyline
          key={r[0].lower}
          fill="none"
          stroke="#8B7CF6"
          strokeWidth="1.5"
          points={r
            .map((b) => `${x(b.mean_prob)},${y(b.observed_rate)}`)
            .join(" ")}
        />
      ))}
      {filled.map((b) => (
        <circle
          key={b.lower}
          cx={x(b.mean_prob)}
          cy={y(b.observed_rate)}
          r={2.5 + 3.5 * Math.sqrt(b.count / maxCount)}
          fill="#8B7CF6"
          fillOpacity="0.85"
        >
          <title>
            {`${pct(b.lower)}–${pct(b.upper)}: ${count(b.count)} gözlem, ` +
              `gerçekleşen ${pct(b.observed_rate)}`}
          </title>
        </circle>
      ))}
      <text x={x(0)} y={BOX - 8} fill="#4E5C72" fontSize="9">
        0
      </text>
      <text x={x(1) - 8} y={BOX - 8} fill="#4E5C72" fontSize="9">
        1
      </text>
      <text x={4} y={y(1) + 3} fill="#4E5C72" fontSize="9">
        1
      </text>
      <text x={4} y={y(0) + 3} fill="#4E5C72" fontSize="9">
        0
      </text>
    </svg>
  );
}

function Brier({ model, market }) {
  // TEK BASINA BIR BRIER ANLAMSIZDIR: 0.18 iyi mi kotu mu, ancak AYNI
  // marketlerde piyasa fiyatinin skoru yaninda belli olur.
  const beaten = model != null && market != null && model < market;
  return (
    <div className="flex gap-8">
      <div>
        <div className={`num text-[1.5rem] leading-none ${beaten ? "text-pulse" : "text-ink"}`}>
          {model?.toFixed(4) ?? "—"}
        </div>
        <div className="label mt-1">model Brier</div>
      </div>
      <div>
        <div className="num text-[1.5rem] leading-none text-ink">
          {market?.toFixed(4) ?? "—"}
        </div>
        <div className="label mt-1">piyasa Brier</div>
      </div>
      <div className="self-end pb-1 text-micro leading-snug text-dim">
        {model == null || market == null
          ? "karşılaştırma için ikisi de gerekli"
          : beaten
            ? "model bu örnekte piyasayı geçti"
            : "model bu örnekte piyasayı geçmedi"}
      </div>
    </div>
  );
}

/** Esigin altinda: SAYI, grafik degil. */
function Insufficient({ data }) {
  const share = Math.min(1, data.sample_size / Math.max(1, data.required_markets));
  return (
    <div className="px-4 pb-6">
      <div className="num text-[1.75rem] leading-none text-warn">
        yetersiz veri: {count(data.sample_size)} / {count(data.required_markets)}
      </div>
      <div className="mt-3 h-1 w-full max-w-md bg-rule">
        <div className="h-full bg-warn/70" style={{ width: `${share * 100}%` }} />
      </div>
      <p className="mt-3 max-w-[64ch] leading-relaxed text-dim">
        Güvenilirlik eğrisi bu örnekle çizilmiyor. Yirmi gözlemden çizilmiş bir
        eğri seyrek görünür ama yine de bir eğridir; bakan kişi onu kanıt sayar.
        Kapının istediği sayı{" "}
        <span className="num text-ink">{count(data.required_markets)}</span>{" "}
        tamamlanmış {Math.round(data.horizon_s / 60)} dakikalık market — model
        ile piyasa arasındaki 0,02’lik bir Brier farkının gürültüden ayrılabildiği
        büyüklük.
      </p>
    </div>
  );
}

function Dropped({ title, counts, note }) {
  const rows = reasonRows(counts);
  if (!rows.length) return null;
  return (
    <div className="min-w-[16rem] flex-1">
      <div className="text-micro text-dim">{title}</div>
      <ul className="mt-1 space-y-0.5">
        {rows.map((r) => (
          <li key={r.key} className="flex gap-2 text-micro text-dim">
            <span className="num w-8 shrink-0 text-right text-ink">
              {count(r.count)}
            </span>
            <span>{r.text}</span>
          </li>
        ))}
      </ul>
      {note && <p className="mt-1 text-micro leading-snug text-faint">{note}</p>}
    </div>
  );
}

/**
 * Kalibrasyon: model olasiliklari gercekten ne kadar sik dogru cikti?
 *
 * Ölcum butun arsivi tarar, bu yuzden kendiliginden tekrarlanmaz; tarih
 * ekranda durur ve yenilemeyi okuyan ister.
 */
export default function Calibration({ convention }) {
  const { data, error, loading, reload } = useRequest(
    `/api/calibration?convention=${convention}`,
  );

  return (
    <section className="border-t border-rule">
      <header className="flex flex-wrap items-baseline justify-between gap-3 px-4 py-2.5">
        <h2 className="region-title">Kalibrasyon</h2>
        <div className="flex items-baseline gap-3">
          <span className="text-micro text-faint">
            {data
              ? `ölçüm ${clock(data.measured_at)} UTC · ${
                  data.convention === "twap_at_open"
                    ? "TWAP açılışta"
                    : "spot açılışta"
                }`
              : ""}
          </span>
          <button
            type="button"
            onClick={reload}
            disabled={loading}
            className="px-2 py-0.5 text-micro text-dim transition-colors hover:text-ink disabled:text-faint"
          >
            {loading ? "ölçülüyor…" : "yeniden ölç"}
          </button>
        </div>
      </header>

      {error ? (
        <p className="px-4 pb-6 text-micro leading-relaxed text-warn">
          Kalibrasyon okunamadı: {String(error.message ?? error)}.
        </p>
      ) : !data ? (
        <p className="px-4 pb-6 text-micro leading-relaxed text-dim">
          {loading ? "Arşiv taranıyor…" : "Ölçüm yok."}
        </p>
      ) : (
        <>
          {data.sufficient ? (
            <div className="flex flex-wrap items-start gap-8 px-4 pb-6">
              <Curve bins={data.bins} />
              <div className="flex-1 space-y-4">
                <Brier model={data.model_brier} market={data.market_brier} />
                <p className="max-w-[56ch] text-micro leading-relaxed text-dim">
                  Eğrinin her noktası bir olasılık aralığı: yatay eksende modelin
                  dediği, dikey eksende gerçekleşen oran. Kesikli çizgi mükemmel
                  kalibrasyon. Kehribar şeritler modelin hiç tahmin üretmediği
                  aralıklardır —{" "}
                  <span className="text-warn">ölçülmemiş</span>, sıfır değil.
                </p>
                {/* Iyi bir egri, kanit kapisinin GECTIGI anlamina gelmez.
                    Tek sartin ekranda tek basina durmasi, kalan uc sartin
                    saglanmis gibi okunmasina yol acardi. */}
                <p className="max-w-[56ch] text-micro leading-relaxed text-faint">
                  Bu, kanıt kapısının dört şartından yalnızca birincisidir.
                  Ücret ve slippage sonrası shadow PnL ile walk-forward şartı
                  burada ölçülmez; iyi bir eğri tek başına “para riskine değer”
                  demek değildir.
                </p>
              </div>
            </div>
          ) : (
            <Insufficient data={data} />
          )}

          <div className="flex flex-wrap gap-x-10 gap-y-4 px-4 pb-6">
            <div className="min-w-[12rem]">
              <div className="text-micro text-dim">Örnek</div>
              <ul className="mt-1 space-y-0.5 text-micro text-dim">
                <li>
                  <span className="num text-ink">
                    {count(data.markets_seen)}
                  </span>{" "}
                  tamamlanmış market
                </li>
                <li>
                  <span className="num text-ink">{count(data.sample_size)}</span>{" "}
                  gözleme dönüştü
                </li>
                <li>
                  kapsama{" "}
                  <span className="num text-ink">
                    {data.coverage == null ? "—" : pct(data.coverage)}
                  </span>
                </li>
              </ul>
            </div>
            {/* IKI AYRI SAYAC, IKI AYRI SORU: "eksik veri" ile "bu olcumun
                sorusu disinda" ayni kovaya girseydi kapsama orani sessizce
                ve HER ZAMAN iyi yonde yanlis cikardi. */}
            <Dropped
              title="Gözleme dönüşmeyen market"
              counts={data.excluded}
              note="eksik ya da güvenilmez veri"
            />
            <Dropped
              title="Bu ölçümün dışında kalan satır"
              counts={data.filtered}
              note="eksik veri değil — bekleyen ya da başka ufuktaki market"
            />
          </div>
        </>
      )}
    </section>
  );
}
