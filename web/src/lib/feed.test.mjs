/**
 * Baslik durumunun ve market hallerinin testi. `node --test` ile kosar.
 *
 * IKI CUMLE SINANIYOR:
 *   1. Susan bir SPOT beslemesi, akan defterlerin arkasina saklanamaz.
 *   2. Acilmamis bir market "bitti" demez - uc hal vardir, ucu de gorunur.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  BOOK_STALE_S, EXPECTED_STATUS_SCHEMA, HEADER_SEVERITY, PRICE_STALE_S,
  bookFreezeCell, clobCell, headerStatus, lossCell, resolveAlarms,
  resolveCell, resolveConflictCell, resolvePendingCell, rtdsConnectCell,
  rtdsRestartCell, spotCell, twapWindowCell,
} from "./feed.js";
import { LIVE, ENDED, PENDING, marketState, pickDefault } from "./market.js";

const NOW = Date.parse("2026-09-12T12:00:00Z");
const ago = (s) => new Date(NOW - s * 1000).toISOString();

const healthy = {
  ok: true,
  last_book_ts: ago(1),
  last_price_ts: ago(1),
  collector: {
    // Sema surumu HER fixture'da: panonun bekledigi semayi yayinlamayan
    // bir toplayici `surum_uyusmazligi` durumunu atesler ve o durum
    // buradaki her senaryonun onune gecerdi.
    status_schema: EXPECTED_STATUS_SCHEMA,
    shards_tracked: 6, shards_silent: 0, dropped_total: 0,
  },
};

test("saglikli akista baslik arsivliyor der", () => {
  assert.equal(headerStatus(healthy, true, NOW).text, "arşivliyor");
});

test("SPOT beslemesi sustugunda defterler taze olsa bile baslik bunu soyler", () => {
  // Bulgu A'nin tam sekli: defterler 1 saniye taze, spot 29 dakika sessiz.
  const health = { ...healthy, last_price_ts: ago(29 * 60 + 23) };
  const st = headerStatus(health, true, NOW);
  assert.equal(st.text, "spot beslemesi sustu");
  assert.match(st.detail, /29/);
  // Defter tarafi SAGLIKLI oldugu soylenmeli: iki besleme iki ayri sey.
  assert.match(st.detail, /defter/i);
});

test("defter akisi durdugunda spot taze olsa bile baslik bunu soyler", () => {
  const health = { ...healthy, last_book_ts: ago(120) };
  assert.equal(headerStatus(health, true, NOW).text, "defter akışı durdu");
});

test("iki besleme birden sustugunda ikisi de anilir", () => {
  const health = { ...healthy, last_book_ts: ago(120), last_price_ts: ago(120) };
  const st = headerStatus(health, true, NOW);
  assert.equal(st.text, "veri durdu");
  assert.match(st.detail, /spot/i);
  assert.match(st.detail, /defter/i);
});

test("esikler ayri: spot esigi defter esiginden gevsek", () => {
  // Defter 1 Hz orneklenir, spot ~1 Hz yayinlanir ama jitter'i daha genis.
  assert.ok(PRICE_STALE_S > BOOK_STALE_S);
  const health = { ...healthy, last_price_ts: ago(BOOK_STALE_S + 1) };
  assert.equal(headerStatus(health, true, NOW).text, "arşivliyor");
});

test("hic fiyat yazilmamissa bu SESSIZLIK degil BOSLUKTUR", () => {
  const health = { ...healthy, last_price_ts: null, last_book_ts: null };
  assert.equal(headerStatus(health, true, NOW).text, "arşiv boş");
});

test("yalnizca defter varken eksik fiyat damgasi taze sayilmaz", () => {
  // Eski hal `last_book_ts ?? last_price_ts` idi: fiyat damgasina HIC
  // bakilmiyordu. Fiyat damgasi yokken de baslik yesil kalirdi.
  const health = { ...healthy, last_price_ts: null };
  const st = headerStatus(health, true, NOW);
  assert.equal(st.text, "spot beslemesi sustu");
});

test("arsiv kilitliyken toplayicinin kendi olcusu okunur", () => {
  const health = {
    ok: false,
    detail: "kilitli",
    collector: { status_schema: EXPECTED_STATUS_SCHEMA,
                 price_silent_s: 400, price_symbols_silent: 4,
                 shards_tracked: 6, shards_silent: 0 },
  };
  const st = headerStatus(health, true, NOW);
  // KILIT ARTIK BASLIGI KAPATMIYOR. DuckDB tek yazarli oldugu icin
  // `ok:false` sistemin EN SIK bulundugu durum; 400 saniyedir susan bir
  // spot beslemesi ondan daha ciddidir ve basligi O yazar. Kilit cumlesi
  // yine de kaybolmaz - detay HEPSINI anlatir.
  assert.equal(st.text, "spot beslemesi sustu");
  assert.match(st.detail, /spot/i);
  assert.match(st.detail, /kilid|kilit/i);
});

// --------------------------------------------------------- uc market hali

const market = (startS, endS) => ({
  slug: `m-${startS}`,
  range_start: new Date(NOW + startS * 1000).toISOString(),
  range_end: new Date(NOW + endS * 1000).toISOString(),
});

test("acilmamis market BITMIS degildir", () => {
  assert.equal(marketState(market(60, 960), NOW), PENDING);
});

test("suren market canlidir", () => {
  assert.equal(marketState(market(-60, 840), NOW), LIVE);
});

test("araligi gecmis market bitmistir", () => {
  assert.equal(marketState(market(-960, -60), NOW), ENDED);
});

test("varsayilan secim acilmamis bir markete DUSMEZ", () => {
  // Bulgu B: pano acilir acilmaz gorunen sey bos bir grafik ve "bitti"
  // yazisiydi, cunku ilk secim "bitisi gelecekte" olan ilk markete
  // dusuyordu - ve o market henuz ACILMAMISTI.
  const rows = [market(60, 960), market(-60, 840), market(-960, -60)];
  assert.equal(pickDefault(rows, NOW).slug, rows[1].slug);
});

test("suren market yoksa en yakin acilacak market secilir", () => {
  const rows = [market(-960, -60), market(600, 1500), market(60, 960)];
  assert.equal(pickDefault(rows, NOW).slug, rows[2].slug);
});

test("hicbiri yoksa en son biten market secilir", () => {
  const rows = [market(-1900, -1000), market(-960, -60)];
  assert.equal(pickDefault(rows, NOW).slug, rows[1].slug);
});

test("bos listede secim YOKTUR - bos bir nesne uydurulmaz", () => {
  assert.equal(pickDefault([], NOW), null);
});


// --- RTDS yeniden baglanmalari: watchdog'un hafiflettigi ariza gorunur mu

test("sessizlik kaynakli yeniden baglanma, baglanti hatasindan AYRI okunur", () => {
  // Iki ayri ariza: "soket acik ama yayin kesildi" ile "ag/sunucu dustu".
  // Tek sayiya indirgenselerdi pano hangisini gordugunu soyleyemezdi.
  const cell = rtdsRestartCell({ rtds_restarts_silence: 3, rtds_restarts_error: 1 });
  assert.match(cell.text, /3/);
  assert.match(cell.text, /1/);
  assert.equal(cell.warn, true);
});

test("hic yeniden baglanma yoksa hucre sakin", () => {
  const cell = rtdsRestartCell({ rtds_restarts_silence: 0, rtds_restarts_error: 0 });
  assert.equal(cell.warn, false);
});

test("her 61 saniyede kesilen akis, yesil basligin arkasina saklanamaz", () => {
  // Bulgunun tam sekli: watchdog her seferinde yeniden bagladigi icin
  // `price_silent_s` ~60 saniyeyi asmaz, `price_symbols_silent` 0 kalir
  // ve butun sessizlik olculeri TAZE gorunur - arsiv tick kaybederken.
  const health = {
    ...healthy,
    collector: { ...healthy.collector, rtds_restarts_silence: 7, rtds_restarts_error: 0 },
  };
  const st = headerStatus(health, true, NOW);
  assert.notEqual(st.text, "arşivliyor");
  assert.match(st.detail, /7/);
});


// --- spot hucresi: olculmemis besleme AKAN besleme degildir --------------

test("hic tick gelmemisken serit 4/4 DEMEZ", () => {
  // Eski hal: `price_symbols_silent` 0 oldugu icin 4 - 0 = 4 yaziliyor,
  // ayni nefeste "henuz tick yok" deniyordu. Sayi dort sembolun de
  // aktigini soyluyordu; bir sayi iki soruya cevap vermemeli.
  const cell = spotCell({
    price_symbols_tracked: 4, price_symbols_silent: 0,
    price_silent_s: null, price_never_ticked: true,
  });
  assert.equal(cell.live, 0);
  assert.equal(cell.tracked, 4);
  assert.match(cell.note, /tick/i);
});

test("acilis payi bitince hic tick getirmemis besleme UYARI olur", () => {
  const cell = spotCell({
    price_symbols_tracked: 4, price_symbols_silent: 4,
    price_silent_s: null, price_never_ticked: true,
  });
  assert.equal(cell.live, 0);
  assert.equal(cell.warn, true);
});

test("akan beslemede hucre dolu ve sakin", () => {
  const cell = spotCell({
    price_symbols_tracked: 4, price_symbols_silent: 0, price_silent_s: 1.2,
  });
  assert.equal(cell.live, 4);
  assert.equal(cell.warn, false);
});

test("arsiv kilitliyken HIC tick gelmemis besleme de gorunur", () => {
  // `price_silent_s` null oldugu icin kilit satiri eskiden hicbir sey
  // yazmiyordu: arsiv kilitli + feed hic baslamamis = tamamen sessiz pano.
  const health = {
    ok: false,
    detail: "kilitli",
    collector: { status_schema: EXPECTED_STATUS_SCHEMA,
                 price_silent_s: null, price_never_ticked: true,
                 price_symbols_tracked: 4, price_symbols_silent: 4,
                 shards_tracked: 6, shards_silent: 0 },
  };
  const st = headerStatus(health, true, NOW);
  // Baslik en ciddi durumu yazar (dort sembolun dordu de sessiz), kilit
  // cumlesi detayda durur: hicbiri otekini yutmaz.
  assert.equal(st.id, "spot_kismi_sessiz");
  assert.match(st.detail, /spot/i);
  assert.match(st.detail, /tick/i);
  assert.match(st.detail, /kilid|kilit/i);
});

test("taninmayan bir yeniden baglanma sebebi de hucrede gorunur", () => {
  const cell = rtdsRestartCell({
    rtds_restarts_silence: 0, rtds_restarts_error: 0, rtds_restarts_other: 2,
  });
  assert.match(cell.text, /2/);
  assert.equal(cell.warn, true);
});

test("taninmayan sebeplerin KIRILIMI hucrede ADIYLA gorunur", () => {
  // "3 bilinmeyen" tek bir sebebin uc kez mi, uc ayri arizanin birer kez
  // mi oldugunu SOYLEYEMEZ. Kirilim toplayicida zaten duruyordu.
  const cell = rtdsRestartCell({
    rtds_restarts_silence: 0, rtds_restarts_error: 0, rtds_restarts_other: 3,
    rtds_restarts_other_by_reason: { "proxy-reset": 2, "sunucu-kapatti": 1 },
  });
  assert.match(cell.text, /proxy-reset/);
  assert.match(cell.text, /sunucu-kapatti/);
  assert.deepEqual(cell.unknown, [["proxy-reset", 2], ["sunucu-kapatti", 1]]);
  assert.equal(cell.warn, true);
});

test("kirilim yoksa hucre yine de toplami yazar", () => {
  const cell = rtdsRestartCell({
    rtds_restarts_silence: 0, rtds_restarts_error: 0, rtds_restarts_other: 2,
  });
  assert.match(cell.text, /2/);
  assert.equal(cell.warn, true);
});

test("bir sembol olurken serit '0 sn sessiz' YAZAMAZ", () => {
  // `price_silent_s` EN TAZE sembolun yasi. Uc sembol akarken dorduncusu
  // bir saattir olu olsa bile o sayi 0'dir; etiket ise sessizlik suresi
  // diye okutuyordu. Sessizligi EN SESSIZ sembol anlatir.
  const cell = spotCell({
    price_symbols_tracked: 4, price_symbols_silent: 3,
    price_silent_s: 0.0, price_silent_max_s: 3600,
  });
  assert.equal(cell.live, 1);
  assert.equal(cell.warn, true);
  assert.doesNotMatch(cell.note, /^0 sn/);
  assert.match(cell.note, /3600|60 dakika|1 saat/);
});

test("en sessiz sembol olcusu yoksa hucre sayi UYDURMAZ", () => {
  const cell = spotCell({
    price_symbols_tracked: 4, price_symbols_silent: 3, price_silent_s: 0.0,
  });
  assert.equal(cell.warn, true);
  assert.doesNotMatch(cell.note, /0 sn/);
});

// --- ayrimi TASIYAN alan, ayrimi TURETEN sinyalin yerine gecer --------

test("'hic tick gelmedi' ayrimi YETKILI alandan okunur, null'dan degil", () => {
  // `feed_status`in kendi yorumu "null'in kendisi tasiyamaz" diyor ve
  // ayrimi tasisin diye `price_never_ticked` eklenmisti - ama pano hala
  // `price_silent_s == null`'a bakiyordu. Somut sonuc: biri
  // `_price_silent_s()`'i "None yerine 0.0 donsun" diye sadelestirirse
  // pano "4/4 sembol · akiyor" yazmaya GERI DONERDI ve hicbir test
  // dusmezdi.
  const cell = spotCell({
    price_symbols_tracked: 4, price_symbols_silent: 0,
    price_silent_s: 0.0, price_never_ticked: true,
    uptime_s: 5, price_startup_grace_s: 60,
  });
  assert.equal(cell.never, true);
  assert.equal(cell.live, 0);
});

test("tick gelmis bir besleme, olcu eksik diye 'hic tick yok' SAYILMAZ", () => {
  const cell = spotCell({
    price_symbols_tracked: 4, price_symbols_silent: 1,
    price_silent_s: null, price_never_ticked: false,
  });
  assert.equal(cell.never, false);
  assert.equal(cell.live, 3);
});

test("acilis payi BITMISSE 'henuz' biter: hucre ariza der", () => {
  // "Henuz tick yok" sonsuza kadar surmez. Payi gecmis bir toplayicida
  // bu artik baslangic degil ARIZADIR (yanlis RTDS URL'i, DNS engeli).
  const cell = spotCell({
    price_symbols_tracked: 4, price_symbols_silent: 0,
    price_silent_s: null, price_never_ticked: true,
    uptime_s: 600, price_startup_grace_s: 60,
  });
  assert.equal(cell.warn, true);
  assert.match(cell.note, /hiç/);
});

test("acilis payi SURERKEN yeni toplayici olmus gibi gorunmez", () => {
  const cell = spotCell({
    price_symbols_tracked: 4, price_symbols_silent: 0,
    price_silent_s: null, price_never_ticked: true,
    uptime_s: 5, price_startup_grace_s: 60,
  });
  assert.equal(cell.warn, false);
  assert.match(cell.note, /henüz/);
});

// --- `feed_status`a eklenen alanlar OKUNUR ya da SILINIR ---------------

test("abonelik hic acilmadiysa CLOB hucresi '0/0 canli' DEMEZ", () => {
  // `shards_tracked` abonelik acilmadan once 0'dir; "0/0 canli" ile
  // "6/6 canli" ayni sakinlikta okunuyordu. Ayrimi tasiyan alan
  // `clob_streaming` idi ve hicbir yerde okunmuyordu.
  const cell = clobCell({ clob_streaming: false, shards_tracked: 0, shards_silent: 0 });
  assert.equal(cell.warn, true);
  assert.doesNotMatch(cell.text, /canlı/);
});

test("abonelik acikken CLOB hucresi parcalari sayar", () => {
  const cell = clobCell({ clob_streaming: true, shards_tracked: 6, shards_silent: 1 });
  assert.equal(cell.live, 5);
  assert.equal(cell.warn, true);
});

test("kayip hucresi HANGI tablonun satir kaybettigini yazar", () => {
  // `dropped_rows` kirilimi toplayicida duruyordu ve okunmuyordu:
  // "1240 satir" defterden mi fiyattan mi kaybedildigini soylemez.
  const cell = lossCell({ dropped_total: 1240, dropped_rows: { books: 1200, prices: 40 } });
  assert.match(cell.text, /books/);
  assert.match(cell.text, /prices/);
  assert.equal(cell.warn, true);
});

test("ARDISIK yazim hatasi, hic satir dusmemis olsa bile gorunur", () => {
  // `sink_failures` "su anda yazamiyorum" demek ve panoda HICBIR
  // karsiligi yoktu: tampon henuz tasmadiysa `dropped_total` 0 kalir.
  const cell = lossCell({ dropped_total: 0, sink_failures: { price: 7 } });
  assert.equal(cell.warn, true);
  assert.match(cell.text, /price/);
  assert.match(cell.text, /7/);
});

test("saglikli arsivde kayip hucresi sakin", () => {
  const cell = lossCell({ dropped_total: 0, dropped_rows: {}, sink_failures: {} });
  assert.equal(cell.warn, false);
});

// --- baslik durumlari TEK BIR SIRALI SIDDET LISTESIDIR ----------------
//
// Olculen kusur: yeni bir baslik dali, KENDISINDEN DAHA CIDDI iki durumu
// maskeliyordu. `dropped_total:1240` (kalici kayip, bg-ask) ve
// `shards_silent:2` (olu CLOB parcasi), `rtds_restarts_silence:1` ile
// birlikteyken tamamen gorunmez oluyordu - ve sayac MONOTON oldugu icin
// maskeleme surec omru boyunca geri donmuyordu. Dagilmis bir if zinciri,
// hangi durumun hangisinden once geldigini hicbir yerde YAZMIYOR.
//
// Bu setup tablosu listenin AYNASIDIR: feed.js'e yeni bir durum eklemek,
// buraya da bir kurulum yazmaya ve SIRALAMADA YER SECMEYE mecbur birakir.

const base = () => ({
  connected: true,
  health: {
    ok: true,
    last_book_ts: ago(1),
    last_price_ts: ago(1),
    collector: {
      status_schema: EXPECTED_STATUS_SCHEMA,
      clob_streaming: true, shards_tracked: 6, shards_silent: 0,
      dropped_total: 0, dropped_rows: {}, sink_failures: {},
      price_symbols_tracked: 4, price_symbols_silent: 0,
      price_silent_s: 1, price_silent_max_s: 1, price_never_ticked: false,
      uptime_s: 3600, price_startup_grace_s: 60,
      rtds_restarts_silence: 0, rtds_restarts_error: 0, rtds_restarts_other: 0,
      rtds_silence_threshold_s: 60, last_rtds_cut_age_s: null,
      rtds_restarts_connect_timeout: 0, rtds_restarts_connect_error: 0,
      rtds_connect_timeout_s: 20, last_rtds_connect_fail_age_s: null,
      twap_window_measured: 12, twap_window_assumed: 0,
      twap_window_assumed_by_reason: {},
      book_stale_drops: 0, books_open: 6, tokens_without_book: 0,
      // SONUC TOPLAMA saglikli: son tur 2 dakika once TAM kosdu, 1504
      // market soruldu (48 yeni + 1456 dogrulandi) - olculen ikinci
      // elle kosumun sayilari.
      resolve_interval_s: 900, resolve_runs_ok: 4, resolve_runs_partial: 0,
      resolve_runs_failed: 0, resolve_runs_skipped_guard: 0,
      resolve_last_age_s: 120, resolve_last_ok_age_s: 120,
      resolve_last_requested: 1504, resolve_last_written: 48,
      resolve_last_unchanged: 1456, resolve_last_conflicts: 0,
      resolve_last_failed_batches: 0, resolve_last_failed_writes: 0,
      resolve_last_alarms: [], resolve_conflicts_total: 0,
      resolve_pending_markets: 12,
    },
  },
});

const SETUPS = {
  baglanti_yok: (c) => { c.connected = false; return c; },
  surum_uyusmazligi: (c) => { delete c.health.collector.status_schema; return c; },
  veri_durdu: (c) => {
    c.health.last_book_ts = ago(600); c.health.last_price_ts = ago(600); return c;
  },
  satir_kaybi: (c) => {
    c.health.collector.dropped_total = 1240;
    c.health.collector.dropped_rows = { books: 1240 };
    return c;
  },
  sonuc_catismasi: (c) => {
    c.health.collector.resolve_conflicts_total = 3;
    c.health.collector.resolve_last_conflicts = 3;
    c.health.collector.resolve_last_alarms = ["conflict"];
    return c;
  },
  sonuc_alarmi: (c) => {
    c.health.collector.resolve_last_alarms = ["unparseable"];
    return c;
  },
  twap_varsayim: (c) => {
    c.health.collector.twap_window_measured = 0;
    c.health.collector.twap_window_assumed = 12;
    c.health.collector.twap_window_assumed_by_reason = { no_config: 12 };
    return c;
  },
  sonuc_toplanmiyor: (c) => {
    c.health.collector.resolve_last_ok_age_s = 6 * 3600;
    c.health.collector.resolve_last_age_s = 6 * 3600;
    return c;
  },
  spot_sustu: (c) => { c.health.last_price_ts = ago(600); return c; },
  defter_durdu: (c) => { c.health.last_book_ts = ago(600); return c; },
  spot_kismi_sessiz: (c) => {
    c.health.collector.price_symbols_silent = 3;
    c.health.collector.price_silent_max_s = 3600;
    return c;
  },
  parca_sessiz: (c) => { c.health.collector.shards_silent = 2; return c; },
  defter_kurulmadi: (c) => {
    c.health.collector.tokens_without_book = 4;
    return c;
  },
  defter_dondu: (c) => { c.health.collector.book_stale_drops = 17; return c; },
  spot_baglanamiyor: (c) => {
    c.health.collector.rtds_restarts_connect_timeout = 9;
    c.health.collector.last_rtds_connect_fail_age_s = 3;
    return c;
  },
  spot_baglanamamisti: (c) => {
    c.health.collector.rtds_restarts_connect_error = 1;
    c.health.collector.last_rtds_connect_fail_age_s = 9 * 3600;
    return c;
  },
  spot_kesiliyor: (c) => {
    c.health.collector.rtds_restarts_silence = 7;
    c.health.collector.last_rtds_cut_age_s = 5;
    return c;
  },
  spot_kesilmisti: (c) => {
    c.health.collector.rtds_restarts_silence = 1;
    c.health.collector.last_rtds_cut_age_s = 9 * 3600;
    return c;
  },
  arsiv_kilitli: (c) => {
    c.health.ok = false;
    c.health.last_book_ts = null; c.health.last_price_ts = null;
    return c;
  },
  arsiv_bos: (c) => {
    c.health.last_book_ts = null; c.health.last_price_ts = null;
    c.health.collector.price_silent_s = null;
    c.health.collector.price_silent_max_s = null;
    c.health.collector.price_never_ticked = true;
    c.health.collector.uptime_s = 5;
    return c;
  },
  arsivliyor: (c) => c,
};

const of = (ctx) => headerStatus(ctx.health, ctx.connected, NOW);

test("her baslik durumunun sıralamada bir yeri VAR", () => {
  // Listeye yeni bir durum eklemek, siddet sirasinda yer secmeyi ZORUNLU
  // kilar: aksi halde yeni dal, kendisinden ciddi olanlarin onune
  // sessizce gecebilir - olculen kusurun tam sekli.
  assert.deepEqual(Object.keys(SETUPS), HEADER_SEVERITY);
});

test("her durum TEK BASINA kuruldugunda basligi kendisi yazar", () => {
  for (const id of HEADER_SEVERITY) {
    assert.equal(of(SETUPS[id](base())).id, id, `tek basina: ${id}`);
  }
});

test("daha ciddi durum, daha hafifiyle BIRLIKTEYKEN de basligi yazar", () => {
  for (let i = 0; i < HEADER_SEVERITY.length; i += 1) {
    for (let j = i + 1; j < HEADER_SEVERITY.length; j += 1) {
      // Once HAFIF olani kur, sonra CIDDI olani: maskeleme ancak bu
      // yonde olur.
      const ctx = SETUPS[HEADER_SEVERITY[i]](SETUPS[HEADER_SEVERITY[j]](base()));
      const rank = HEADER_SEVERITY.indexOf(of(ctx).id);
      assert.ok(rank <= i,
        `${HEADER_SEVERITY[j]} + ${HEADER_SEVERITY[i]} -> ${of(ctx).id}`);
    }
  }
});

test("hicbir durum, kendisinden hafif bir durumun DETAYINI yutmaz", () => {
  // Basligi tek bir durum yazar ama detay HEPSINI anlatir: 1240 kalici
  // satir kaybi, dunku tek bir yeniden baglanmanin arkasinda kaybolmaz.
  const ctx = SETUPS.spot_kesiliyor(SETUPS.satir_kaybi(base()));
  const st = of(ctx);
  assert.equal(st.id, "satir_kaybi");
  assert.match(st.detail, /1240/);
  assert.match(st.detail, /7/);
});

test("nokta rengi de sirayla UYUMLU: liste asagi indikce sakinlesir", () => {
  // Siddet sirasi ile renk sirasi ayrisirsa, listede yukari tasinan bir
  // durum basligi SAKINLESTIREBILIR (olculen: bg-ask -> bg-warn).
  const rank = { "bg-ask": 0, "bg-warn": 1, "bg-faint": 2, "bg-bid": 3 };
  let previous = -1;
  for (const id of HEADER_SEVERITY) {
    const dot = rank[of(SETUPS[id](base())).dot];
    assert.ok(dot >= previous, `${id} rengi sirayi bozuyor`);
    previous = dot;
  }
});

test("KISMI spot sessizligi basligi yesil birakamaz", () => {
  // Olculen: btcusdt akarken eth/sol/xrp BIR SAATTIR olu iken baslik
  // "arsivliyor"/bg-bid idi - hepsi saglikliyken uretilen satirla BAYT
  // BAYT AYNI. Serit "1/4 sembol" diye uyarirken en sakin okuma yesildi.
  const st = of(SETUPS.spot_kismi_sessiz(base()));
  assert.notEqual(st.text, "arşivliyor");
  assert.notEqual(st.dot, "bg-bid");
  assert.match(st.detail, /3/);
});

test("DUNKU tek bir kesinti, SIMDIKI ZAMAN cumlesi kurduramaz", () => {
  const now = of(SETUPS.spot_kesiliyor(base()));
  const old = of(SETUPS.spot_kesilmisti(base()));
  assert.notEqual(now.text, old.text);
  // Ama eski olay da KAYBOLMAZ: sayac hala yaziliyor.
  assert.match(old.detail, /1/);
});

test("arsiv kilitliyken kesinti sayaci HALA sorulur", () => {
  // Olculen: `ok:false` dali erken donup `rtdsRestartCell`'i hic
  // cagirmiyordu. DuckDB tek yazarli, yani bu sistemin EN SIK bulundugu
  // durum - ve 40 kesintiden tek kelime cikmiyordu.
  const st = of(SETUPS.spot_kesiliyor(SETUPS.arsiv_kilitli(base())));
  assert.match(st.detail, /7/);
  assert.match(st.detail, /kilid|kilit/i);
});

test("'abonelik acilmadi' ile 'izlenecek market yok' AYRI yazilir", () => {
  // Bu dalganin kendi diffinde cikan cokusme: `clob_streaming:false`
  // (soket hic acilmadi) ile `shards_tracked:0` (kesif hic market
  // dondurmedi) tek bir cumleye cokuyordu. Iki ayri ariza, iki ayri
  // insanin isi.
  const kapali = clobCell({ clob_streaming: false, shards_tracked: 0 });
  const marketsiz = clobCell({ clob_streaming: true, shards_tracked: 0 });
  assert.notEqual(kapali.text, marketsiz.text);
  assert.equal(kapali.warn, true);
  assert.equal(marketsiz.warn, true);
});

// --- ALANI OLMAYAN bir toplayici, OLCULMUS SIFIR gibi okunamaz ---------
//
// SU AN CANLIDA OLAN kusur: `rtdsRestartCell` uc alani da `?? 0` ile
// okuyordu. Bu commit'lerden ONCE baslatilmis toplayici o anahtarlari
// hic yayinlamiyor, yani pano ona baglandiginda "0 sessizlik · 0 hata"
// diye SAKIN GRI bir hucre ciziyor ve `headerStatus`'un "spot akisi
// kesiliyor" dali HIC atesleyemiyordu. Yani pano, eski bir toplayiciya
// bakarken "her sey yolunda" diyordu.

test("yayinlanmamis yeniden baglanma sayaclari SIFIR diye okunamaz", () => {
  const cell = rtdsRestartCell({ clob_streaming: true });
  assert.equal(cell.silence, null);
  assert.equal(cell.error, null);
  assert.equal(cell.unmeasured, true);
  assert.match(cell.text, /—/);
  assert.doesNotMatch(cell.text, /0 sessizlik/);
});

test("yayinlanmamis parca sayaclari '0/0' diye okunamaz", () => {
  const cell = clobCell({ clob_streaming: true });
  assert.equal(cell.unmeasured, true);
  assert.match(cell.text, /—/);
});

test("yayinlanmamis kayip sayaci 'yok' diye okunamaz", () => {
  const cell = lossCell({ clob_streaming: true });
  assert.equal(cell.unmeasured, true);
  assert.notEqual(cell.text, "yok");
});

test("yayinlanmamis spot sayaclari '0/0 sembol' diye okunamaz", () => {
  const cell = spotCell({ clob_streaming: true });
  assert.equal(cell.unmeasured, true);
  assert.equal(cell.tracked, null);
  assert.equal(cell.live, null);
});

test("beklenen alanlari yayinlamayan toplayici GORUNUR olur", () => {
  // Sayilar tek tek "—" demek YETMEZ: bir insan bunu "veri henuz
  // gelmedi" diye okur. Panonun, KENDI bekledigi semayi yayinlamayan
  // bir toplayiciya baktigini ADIYLA soylemesi gerekir - surum
  // uyusmazliginin tek belirtisi budur.
  const health = {
    ok: true, last_book_ts: ago(1), last_price_ts: ago(1),
    collector: { clob_streaming: true },
  };
  const st = headerStatus(health, true, NOW);
  assert.equal(st.id, "surum_uyusmazligi");
  assert.match(st.detail, /sürüm|sema|şema/i);
});

test("toplayici durumu HIC yoksa bu surum uyusmazligi DEGILDIR", () => {
  // API ayri bir surecte kosuyorsa `collector` null doner (bkz.
  // create_app). "Olcu aleti baska surecte" ile "olcu aleti eski surum"
  // ayri gerceklerdir.
  const health = { ok: true, last_book_ts: ago(1), last_price_ts: ago(1) };
  assert.notEqual(headerStatus(health, true, NOW).id, "surum_uyusmazligi");
});

// --- HIC KURULAMAMIS baglanti, "akis oldu" diye anlatilamaz -----------

test("hic acilamamis soket, 'yayin kesiliyor' diye anlatilamaz", () => {
  // Olculen kusur: `open_timeout` asimi `ws.recv()` sessizligiyle ayni
  // `except TimeoutError` dalina dusuyordu, sayac `silence` oluyordu ve
  // pano "Soket acik kalip yayin kesildiginde tek belirti budur"
  // yaziyordu. Bu proje DPI arkasindan kosuyor: "hic baglanamadim"
  // burada YAYGIN, yani EN SIK ariza EN YANLIS cumleyle anlatiliyordu.
  const health = {
    ok: true, last_book_ts: ago(1), last_price_ts: ago(1),
    collector: {
      status_schema: EXPECTED_STATUS_SCHEMA,
      shards_tracked: 6, shards_silent: 0, dropped_total: 0,
      rtds_restarts_silence: 0, rtds_restarts_error: 0,
      rtds_restarts_other: 0, rtds_silence_threshold_s: 60,
      last_rtds_cut_age_s: null,
      rtds_restarts_connect_timeout: 9, rtds_restarts_connect_error: 0,
      last_rtds_connect_fail_age_s: 3,
    },
  };
  const st = headerStatus(health, true, NOW);
  assert.equal(st.id, "spot_baglanamiyor");
  assert.doesNotMatch(st.detail, /kesil/i);
  assert.match(st.detail, /açılmadı|açılamadı/i);
  assert.match(st.detail, /9/);
});

test("acilis asimi ile reddedilen baglanti AYRI sayilir", () => {
  const cell = rtdsConnectCell({
    rtds_restarts_connect_timeout: 4, rtds_restarts_connect_error: 2,
  });
  assert.equal(cell.total, 6);
  assert.match(cell.text, /4/);
  assert.match(cell.text, /2/);
  assert.equal(cell.warn, true);
});

test("yayinlanmamis baglanamama sayaclari 'yok' diye okunamaz", () => {
  const cell = rtdsConnectCell({ clob_streaming: true });
  assert.equal(cell.unmeasured, true);
  assert.equal(cell.total, null);
  assert.notEqual(cell.text, "yok");
});


// --- OLCULMUS pencere ile VARSAYILMIS pencere AYRI okunur --------------

test("cogunlugu varsayim pencereyle fiyatlanan bir arsiv yesil kalamaz", () => {
  // SENARYO: Gamma `cryptoMarketConfig` yayinlamayi birakir. Her market
  // SESSIZCE W=60 ile fiyatlanir, kapsama %100 kalir, hicbir sayac
  // artmaz - ve kapinin Brier'i YANLIS fiyatlar uzerinde olculur.
  const cell = twapWindowCell({
    twap_window_measured: 0, twap_window_assumed: 36,
    twap_window_assumed_by_reason: { no_config: 36 },
  });
  assert.equal(cell.warn, true);
  assert.match(cell.text, /36/);
  assert.match(cell.text, /varsayım/);
});

test("TEK bir beklenmeyen sebep bile alarm: sema degismis demektir", () => {
  // "konfig hic gelmiyor" olagan olabilir; "alan yeniden adlandirilmis"
  // olamaz. Ikisi tek sayida toplanirsa ikincisi birincinin icinde
  // kaybolur.
  const cell = twapWindowCell({
    twap_window_measured: 35, twap_window_assumed: 1,
    twap_window_assumed_by_reason: { no_field: 1 },
  });
  assert.equal(cell.warn, true);
  assert.deepEqual(cell.unexpected, [["no_field", 1]]);
});

test("hepsi olculmus pencereyse hucre sakin", () => {
  const cell = twapWindowCell({
    twap_window_measured: 36, twap_window_assumed: 0,
    twap_window_assumed_by_reason: {},
  });
  assert.equal(cell.warn, false);
});

test("yayinlanmamis pencere sayaclari 'hepsi olculmus' diye okunamaz", () => {
  const cell = twapWindowCell({ clob_streaming: true });
  assert.equal(cell.unmeasured, true);
  assert.equal(cell.measured, null);
  assert.equal(cell.warn, false);
  assert.equal(cell.text, "—");
});


// --- DONMUS DEFTER: arsivde "degismedi" ile ayni sekle burunur --------

test("reddedilen bayat delta, panoda GORUNUR", () => {
  const cell = bookFreezeCell({ book_stale_drops: 17 });
  assert.equal(cell.warn, true);
  assert.match(cell.text, /17/);
});

test("hic bayat delta yoksa hucre sakin", () => {
  assert.equal(bookFreezeCell({ book_stale_drops: 0 }).warn, false);
});

test("yayinlanmamis bayat delta sayaci 'yok' diye okunamaz", () => {
  const cell = bookFreezeCell({ clob_streaming: true });
  assert.equal(cell.unmeasured, true);
  assert.notEqual(cell.text, "yok");
});

// --- KILIT: iki panel ASLA celismesin ----------------------------------

test("market ucundan gelen 503, basligi da 'arsiv kilitli' yapar", () => {
  // Olculen celiski: `/api/health` 2 saniyede bir WS'ten, `/api/markets`
  // 15 saniyede bir yoklamayla geliyor. Baslik yalnizca birincisine
  // bakiyordu; market paneli ikincisinin bos listesine bakip "Henuz
  // market arsivlenmedi" yaziyordu - ve arsiv kilitliyken bu cumle
  // SPESIFIK, SAKIN ve YANLIS.
  const health = { ok: true, last_book_ts: ago(1), last_price_ts: ago(1),
                   collector: { status_schema: EXPECTED_STATUS_SCHEMA } };
  const st = headerStatus(health, true, NOW, { locked: true });
  assert.match(st.detail, /kilid|kilit/i);
});

test("kilit sinyali yoksa baslik kilit CUMLESI kurmaz", () => {
  const health = { ok: true, last_book_ts: ago(1), last_price_ts: ago(1),
                   collector: { status_schema: EXPECTED_STATUS_SCHEMA } };
  const st = headerStatus(health, true, NOW, { locked: false });
  assert.equal(st.id, "arsivliyor");
  assert.equal(st.detail, null);
});

// --- SONUC TOPLAMA: kapsamanin sessizce coktugu yer -------------------
//
// Olculdu: iki elle kosumdan ONCE arsivde 1548 markete karsilik yalnizca
// 76 sonuc vardi ve kanit kapisinin kapsamasi 296 markette
// `no_resolution` yuzunden dusuyordu. Arsiv sayaclari bunu HIC
// gosteremez - defter ve fiyat akarken baslik "arsivliyor" der.

const resolving = (over = {}) => ({
  resolve_interval_s: 900, resolve_runs_ok: 4, resolve_runs_partial: 0,
  resolve_runs_failed: 0, resolve_runs_skipped_guard: 0,
  resolve_last_age_s: 120, resolve_last_ok_age_s: 120,
  resolve_last_requested: 1504, resolve_last_written: 48,
  resolve_last_unchanged: 1456, resolve_last_conflicts: 0,
  resolve_last_failed_batches: 0, resolve_last_failed_writes: 0,
  resolve_last_alarms: [], resolve_conflicts_total: 0,
  resolve_pending_markets: 12, uptime_s: 7200,
  ...over,
});

test("'hic kosmadi' ile 'kosdu, yeni sonuc yok' AYNI CUMLEYI kurmaz", () => {
  // Ucu de "0 yeni sonuc" uretir; ayni cumleye cokerlerse insanin
  // gordugu surum en sakin olani olur.
  const never = resolveCell(resolving({
    resolve_runs_ok: 0, resolve_last_age_s: null,
    resolve_last_ok_age_s: null, resolve_last_requested: null,
    resolve_last_written: null, resolve_last_unchanged: null,
    resolve_pending_markets: null, uptime_s: 7200,
  }));
  const idle = resolveCell(resolving({
    resolve_last_requested: 0, resolve_last_written: 0,
    resolve_last_unchanged: 0,
  }));
  const confirmed = resolveCell(resolving({ resolve_last_written: 0 }));

  assert.notEqual(never.text, idle.text);
  assert.notEqual(idle.text, confirmed.text);
  assert.equal(never.never, true);
  assert.equal(never.warn, true, "pay bitmisken 'hic kosmadi' sakin olamaz");
  assert.equal(idle.warn, false);
  assert.match(idle.text, /sorulacak market yoktu/);
  // "1504 market kontrol edildi, hepsi dogrulandi" bir SAGLIK isaretidir.
  assert.match(confirmed.text, /1456/);
  assert.equal(confirmed.warn, false);
});

test("yeni ayaga kalkmis toplayici 'hic kosmadi' diye suclanmaz", () => {
  // Dongu ONCE bekler sonra kosar: ilk periyot boyunca tur olmamasi
  // NORMALDIR. Pay bitince "henuz" biter.
  const starting = resolveCell(resolving({
    resolve_runs_ok: 0, resolve_last_age_s: null,
    resolve_last_ok_age_s: null, resolve_last_requested: null,
    uptime_s: 60,
  }));
  assert.equal(starting.warn, false);
  assert.match(starting.text, /henüz/);
});

test("kosuyor ama TAM kosmuyor: bayatlik yasa BAGLI, sayiya degil", () => {
  // Kumulatif `resolve_runs_ok` "su an kosuyor mu" sorusuna cevap
  // veremez: 9 saat once 4 kez kosmus bir toplayici da 4 gosterir.
  const stale = resolveCell(resolving({
    resolve_last_age_s: 6 * 3600, resolve_last_ok_age_s: 6 * 3600,
  }));
  assert.equal(stale.stale, true);
  assert.equal(stale.warn, true);
  // Esik toplayicinin KENDI periyodundan turer: periyot buyurse ayni
  // yas artik bayat sayilmaz.
  const slow = resolveCell(resolving({
    resolve_interval_s: 8 * 3600,
    resolve_last_age_s: 6 * 3600, resolve_last_ok_age_s: 6 * 3600,
  }));
  assert.equal(slow.stale, false);
});

test("atlanan ve patlayan turlar, kosmus turlarin arkasina saklanmaz", () => {
  // UC AYRI SEBEP, UC AYRI CUMLE - hicbiri "4 tur kosdu"nun icinde
  // erimez.
  assert.match(resolveCell(resolving({ resolve_runs_skipped_guard: 7 })).text,
    /7 tur atlandı/);
  assert.match(resolveCell(resolving({ resolve_runs_failed: 2 })).text,
    /2 tur başarısız/);
  assert.match(resolveCell(resolving({ resolve_runs_partial: 3 })).text,
    /3 tur eksik/);
});

test("GECMISTEKI tek bir ariza, SIMDIKI ZAMAN cumlesini yanik birakamaz", () => {
  // KENDI DIFFIMDE BULUNAN SESSIZLIK. Sayaclar MONOTON: `resolve_runs_
  // failed: 2` bir kez olustuktan sonra surec omru boyunca duruyor.
  // Hucre bu sayiya uyari baglasaydi baslik "sonuç toplanmıyor" diye
  // - SIMDIKI ZAMAN - sonsuza kadar yazardi ve o cumle yanikken
  // GERCEK bir durus ondan ayirt edilemezdi.
  const recovered = resolving({
    resolve_runs_failed: 2, resolve_runs_skipped_guard: 7,
    resolve_runs_partial: 3, resolve_last_ok_age_s: 30,
    resolve_last_age_s: 30,
  });
  assert.equal(resolveCell(recovered).warn, false);
  const ctx = base();
  Object.assign(ctx.health.collector, recovered);
  assert.equal(of(ctx).id, "arsivliyor");
  // ...ama sayilar KAYBOLMAZ: uyarinin sebebi onlarda.
  assert.match(resolveCell(recovered).text, /7 tur atlandı/);

  // Ariza SURUYORSA tazelik zaten vurur: atlamalar birikince
  // `resolve_last_ok_age_s` buyur.
  const stuck = resolving({
    resolve_runs_skipped_guard: 40, resolve_last_ok_age_s: 6 * 3600,
    resolve_last_age_s: 6 * 3600,
  });
  assert.equal(resolveCell(stuck).warn, true);
});

test("yayinlanmamis sonuc sayaclari 'hic kosmadi' diye okunamaz", () => {
  // Bu alanlari HIC bilmeyen (eski) bir toplayici ile GERCEKTEN hic
  // kosmamis bir toplayici AYRI gerceklikler.
  const cell = resolveCell({ status_schema: EXPECTED_STATUS_SCHEMA });
  assert.equal(cell.unmeasured, true);
  assert.equal(cell.text, "—");
  assert.equal(cell.warn, false);
});

test("CATISMA gurultuludur ve bir sonraki temiz turda KAYBOLMAZ", () => {
  const cell = resolveConflictCell(resolving({
    resolve_conflicts_total: 3, resolve_last_conflicts: 3,
  }));
  assert.equal(cell.warn, true);
  assert.match(cell.text, /3/);
  // Temiz bir tur sonrasi: tur sayaci 0 ama KUMULATIF duruyor.
  const after = resolveConflictCell(resolving({
    resolve_conflicts_total: 3, resolve_last_conflicts: 0,
  }));
  assert.equal(after.warn, true, "catisma sessizce kayboldu");
  assert.match(after.text, /3/);
});

test("catisma basligi yazar ve CUMLESI insan isi oldugunu soyler", () => {
  const st = of(SETUPS.sonuc_catismasi(base()));
  assert.equal(st.id, "sonuc_catismasi");
  assert.equal(st.dot, "bg-ask");
  assert.match(st.detail, /insan/i);
});

test("sema alarmi CATISMANIN icinde kaybolmaz, ayri sayilir", () => {
  // `conflict` kendi durumunu atesler; sema alarmlari listesi onu
  // TASIMAZ, yoksa catisma siradan bir sebep kodu gibi gorunurdu.
  assert.deepEqual(resolveAlarms({ resolve_last_alarms: ["conflict"] }), []);
  assert.deepEqual(
    resolveAlarms({ resolve_last_alarms: ["conflict", "unparseable"] }),
    ["unparseable"]);
  assert.deepEqual(resolveAlarms({}), []);
});

test("sonucu eksik market SAYISI tek basina alarm degildir", () => {
  // Tur arasinda biten marketler birikir; "sifirdan buyuk" normaldir.
  const cell = resolvePendingCell(resolving({ resolve_pending_markets: 12 }));
  assert.equal(cell.warn, false);
  assert.match(cell.text, /12/);
});

test("bekleyen market VAR ama son tur HIC sormadi: bu olamaz", () => {
  // Ikisi de ayni olcutten (`older_than_s`) turuyor, yani ayni anda
  // dogru olamazlar. Oluyorsa bir invariant kirilmistir ve bunu
  // soyleyen baska hicbir yuzey yok.
  const cell = resolvePendingCell(resolving({
    resolve_pending_markets: 40, resolve_last_requested: 0,
  }));
  assert.equal(cell.warn, true);
});

test("sonuc toplama durdugunda baslik bunu SOYLER", () => {
  const st = of(SETUPS.sonuc_toplanmiyor(base()));
  assert.equal(st.id, "sonuc_toplanmiyor");
  assert.notEqual(st.text, "arşivliyor");
  assert.notEqual(st.dot, "bg-bid");
  // Sonucu adiyla anar: "tur kacirildi" degil, "kapsama dusuyor".
  assert.match(st.detail, /kapsam/i);
});
