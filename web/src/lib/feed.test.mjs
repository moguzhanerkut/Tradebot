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
  BOOK_STALE_S, PRICE_STALE_S, clobCell, headerStatus, lossCell,
  rtdsRestartCell, spotCell,
} from "./feed.js";
import { LIVE, ENDED, PENDING, marketState, pickDefault } from "./market.js";

const NOW = Date.parse("2026-09-12T12:00:00Z");
const ago = (s) => new Date(NOW - s * 1000).toISOString();

const healthy = {
  ok: true,
  last_book_ts: ago(1),
  last_price_ts: ago(1),
  collector: { shards_tracked: 6, shards_silent: 0, dropped_total: 0 },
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
    collector: { price_silent_s: 400, price_symbols_silent: 4,
                 shards_tracked: 6, shards_silent: 0 },
  };
  const st = headerStatus(health, true, NOW);
  assert.equal(st.text, "arşiv kilitli");
  // Kilitli arsiv, susan bir spot beslemesini GIZLEMEZ.
  assert.match(st.detail, /spot/i);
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
    collector: { price_silent_s: null, price_never_ticked: true,
                 price_symbols_tracked: 4, price_symbols_silent: 4,
                 shards_tracked: 6, shards_silent: 0 },
  };
  const st = headerStatus(health, true, NOW);
  assert.equal(st.text, "arşiv kilitli");
  assert.match(st.detail, /spot/i);
  assert.match(st.detail, /tick/i);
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
