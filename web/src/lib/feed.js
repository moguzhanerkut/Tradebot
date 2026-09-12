/**
 * Baslik durumu: toplayici HALA topluyor mu, ve neyi toplamiyor?
 *
 * IKI BESLEME, IKI AYRI CEVAP. Bu dosyanin var olma sebebi tek bir
 * olculmus ariza: 2026-09-11 kosumunda spot beslemesi 29 dakika 23 saniye
 * sustu, defterler 0,8-2,7 saniye taze kaldi ve baslik yesil kaldi -
 * cunku tek bir satir vardi ve `last_book_ts ?? last_price_ts` yaziyordu,
 * yani fiyat damgasina defter damgasi YOKKEN bakiliyordu. Iki durum tek
 * duruma cokmustu ve insanin gordugu SAKIN olandi.
 *
 * Arsiv sonraki kosumda daha buyugunu gosterdi: dort sembol birden
 * 6.990 saniyeye varan sessizliklere girdi, kosumun %30,4'u boyle gecti.
 * Kanit kapisinin kapsamasinda 316 tamamlanmis marketin 94'u yalnizca bu
 * sessizlikten dustu (54 `no_ticks`, 23 `no_strike`, 17 `stale_spot`).
 * Yani bu satir kozmetik degil: projenin baglayici kisitini gosteren tek
 * yuzey.
 */
import { ageSeconds } from "./format.js";

// Defter 1 Hz orneklenir; 15 saniye kadans + pay.
export const BOOK_STALE_S = 15;
// Spot beslemesi sembol basina ~1 Hz yayinlaniyor. Esik toplayicinin
// kendi esigiyle (collector.PRICE_SILENCE_S) AYNI sayidir: pano ile
// toplayici ayni olayi farkli anlarda "sessiz" ilan etmemeli.
//
// ESITLIGI BIR TEST ZORLUYOR, yorum DEGIL: iki dilde kopyalanmis bir
// sayinin yanina "bunlar eslesir" yazmak, biri degistiginde hicbir sey
// soylemez. Bkz. tests/test_collector.py,
// `test_the_dashboard_price_threshold_matches_the_collectors`.
export const PRICE_STALE_S = 30;

/** Saniyeyi insan olcusune cevirir: 89 -> "89 saniye", 1763 -> "29 dakika". */
function span(seconds) {
  const s = Math.round(seconds);
  if (s < 120) return `${s} saniye`;
  return `${Math.round(s / 60)} dakika`;
}

/**
 * Iki beslemenin yasi. `null` = OLCULMEDI (damga yok), 0 degil.
 *
 * Arsiv damgasi tercih edilir cunku `nowMs` ile saniye saniye ilerler;
 * toplayicinin kendi olcusu (`price_silent_s`) yalnizca arsiv
 * okunamadiginda devreye girer - o an tek bilgi kaynagi odur.
 */
export function feedAges(health, nowMs) {
  const col = health?.collector;
  const bookAge = ageSeconds(health?.last_book_ts, nowMs);
  const priceAge = ageSeconds(health?.last_price_ts, nowMs);
  return {
    bookAge,
    priceAge: priceAge ?? (typeof col?.price_silent_s === "number"
      ? col.price_silent_s : null),
  };
}

/**
 * Spot beslemesi hucresi: `{live, tracked, note, warn}`.
 *
 * OLCULMEMIS BESLEME AKAN BESLEME DEGILDIR. Eski hal `tracked - silent`
 * yaziyordu ve hic tick gelmemis bir beslemede `silent` 0 oldugu icin
 * "4/4 sembol · henüz tick yok" cikiyordu: sayi dort sembolun de aktigini
 * soyluyor, ayni nefeste hic tick olmadigini yaziyordu. Bir sayi iki
 * soruya cevap vermemeli - `price_silent_s` null iken akan sembol sayisi
 * bilinmiyor DEGIL, SIFIR.
 *
 * "Henuz" da sonsuza kadar surmez: toplayici acilis payini gecmisse
 * (`collector.price_symbols_silent` dolar, bkz. PRICE_STARTUP_GRACE_S)
 * bu artik baslangic degil ARIZADIR ve hucre uyarir.
 */
export function spotCell(collector) {
  const tracked = collector?.price_symbols_tracked ?? 0;
  const silent = collector?.price_symbols_silent ?? 0;
  // AYRIMI TASIYAN ALAN OKUNUR, ayrimi TURETEN sinyal degil.
  // `feed_status` bu alani tam da bunun icin ekledi ("null'in kendisi
  // tasiyamaz") ama pano hala `price_silent_s == null`'a bakiyordu:
  // biri `_price_silent_s()`'i "None yerine 0.0 donsun" diye
  // sadelestirdiginde -MAKUL bir sadelestirme- pano "4/4 sembol ·
  // akiyor" yazmaya geri doner ve hicbir test dusmezdi. Alan yoksa
  // (eski bir yanit) eski turetime dusulur.
  const never = collector?.price_never_ticked
    ?? (collector?.price_silent_s == null);
  const live = never ? 0 : Math.max(tracked - silent, 0);
  // "HENUZ" SONSUZA KADAR SURMEZ. Payi gecmis bir toplayicida hic tick
  // gelmemis olmasi baslangic degil ARIZADIR (yanlis RTDS URL'i, DNS
  // engeli) ve toplayici bunu iki alanla soyluyor.
  const uptime = typeof collector?.uptime_s === "number"
    ? collector.uptime_s : null;
  const grace = typeof collector?.price_startup_grace_s === "number"
    ? collector.price_startup_grace_s : null;
  // Olculer eksikse eski olcute dusulur: pay bitince toplayici butun
  // sembolleri sessiz sayar, yani `silent > 0` da ayni seyi soyler.
  const starting = never && uptime != null && grace != null
    ? uptime <= grace : silent === 0;
  // SESSIZLIGI EN SESSIZ SEMBOL ANLATIR. `price_silent_s` EN TAZE
  // sembolun yasidir: uc sembol akarken dorduncusu bir saattir olu olsa
  // bile 0'a yakin kalir ve etiket onu "kac saniyedir sessiz" diye
  // okutuyordu - "1/4 sembol · 0 sn sessiz". Bir sayi, etiketinin
  // sordugu sorudan baskasini cevaplamamali.
  const silentAge = typeof collector?.price_silent_max_s === "number"
    ? collector.price_silent_max_s : null;
  const note = never
    ? (starting ? "henüz tick yok" : "hiç tick gelmedi")
    : silent > 0
      // Olcu yayinlanmamissa SAYI UYDURULMAZ; kac sembolun sustugu yine yazilir.
      ? (silentAge == null ? `${silent} sembol sessiz`
        : `en sessizi ${span(silentAge)}dır sessiz`)
      : "akıyor";
  return {
    live, tracked, note, never, silentAge,
    warn: silent > 0 || (never && !starting),
  };
}

/**
 * RTDS yeniden baglanmalarinin panoya cikan hali: `{text, warn}`.
 *
 * IKI SAYI, TEK HUCRE AMA TEK SAYI DEGIL. Sessizlik yeniden baglanmasi
 * ("soket acik kaldi, sunucu yayini kesti") ile baglanti hatasi ("ag ya da
 * sunucu dustu") ayri arizalar ve ayri yazilirlar. Sessizlik olani
 * BASKA HICBIR YERDE gorunmuyor: watchdog her kesintide yeniden
 * bagladigi icin `price_silent_s` esigi hic asmaz, `price_symbols_silent`
 * 0 kalir ve arsiv tick kaybederken her yuzey "akiyor" der.
 */
export function rtdsRestartCell(collector) {
  const silence = collector?.rtds_restarts_silence ?? 0;
  const error = collector?.rtds_restarts_error ?? 0;
  // Taninmayan sebep de GORUNUR: toplayiciya yeni bir yeniden baglanma
  // sebebi eklendiginde bu hucre iki sifir gostermemeli.
  const other = collector?.rtds_restarts_other ?? 0;
  // ...ve KAC SEBEP oldugu da gorunur. "3 bilinmeyen" tek bir sebebin uc
  // kez mi yoksa uc ayri arizanin birer kez mi oldugunu soylemez - iki
  // ayri gerceklik, tek bir sayi. Kirilim toplayicida zaten duruyordu.
  const unknown = Object.entries(collector?.rtds_restarts_other_by_reason ?? {})
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const named = unknown.map(([reason, n]) => `${n} ${reason}`).join(" · ");
  return {
    silence,
    error,
    other,
    unknown,
    text: `${silence} sessizlik · ${error} hata`
      // Kirilim varsa ADLARLA, yoksa toplamla: yayinlanmamis bir kirilim
      // sayiyi da yutmamali.
      + (named ? ` · ${named}` : (other ? ` · ${other} bilinmeyen` : "")),
    // Sessizlik SAYILDIGI anda anlatilir; baglanti hatasi olagan bir ag
    // olayidir ve kendi basina uyari degildir.
    warn: silence > 0 || other > 0,
  };
}

/**
 * CLOB abonelik hucresi: `{live, tracked, streaming, text, warn}`.
 *
 * "0/0 canli" ILE "6/6 canli" AYNI SAKINLIKTA OKUNUYORDU. Abonelik hic
 * acilmadiysa `shards_tracked` 0'dir ve bolme "hepsi canli" gibi gorunur;
 * ayrimi tasiyan alan (`clob_streaming`) hicbir yerde okunmuyordu.
 */
export function clobCell(collector) {
  const streaming = collector?.clob_streaming !== false;
  const tracked = collector?.shards_tracked ?? 0;
  const silent = collector?.shards_silent ?? 0;
  const live = Math.max(tracked - silent, 0);
  // IKI AYRI ARIZA, IKI AYRI CUMLE: soketin hic acilmamasi ile kesfin
  // hic market dondurmemesi ayni sey degil ve ayri insanlarin isi.
  if (!streaming) {
    return { live: 0, tracked, streaming, text: "abonelik açılmadı", warn: true };
  }
  if (tracked === 0) {
    return { live: 0, tracked, streaming, text: "izlenecek market yok", warn: true };
  }
  return {
    live, tracked, streaming,
    text: `${live}/${tracked}` + (silent > 0 ? " · biri ölü" : " canlı"),
    warn: silent > 0,
  };
}

/**
 * Arsive giremeyen veri: `{total, tables, failing, text, warn}`.
 *
 * IKI AYRI ARIZA, IKISI DE KALICI KAYIP: tampondan DUSEN satirlar
 * (`dropped_rows`, tablo basina) ve ARDISIK basarisiz yazimlar
 * (`sink_failures`, sink basina - yazim toparlaninca sifirlanir).
 * Ikisinin de kirilimi toplayicida duruyor ve hicbiri okunmuyordu;
 * "1240 satir" hangi tablodan kaybedildigini soylemiyordu ve suregelen
 * bir yazim hatasi -tampon henuz tasmadiysa- panoda HIC gorunmuyordu.
 */
export function lossCell(collector) {
  const total = collector?.dropped_total ?? 0;
  const tables = Object.entries(collector?.dropped_rows ?? {})
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const failing = Object.entries(collector?.sink_failures ?? {})
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const parts = [];
  if (total > 0) {
    parts.push(tables.length
      ? tables.map(([table, n]) => `${n} ${table}`).join(" · ")
      : `${total} satır`);
  }
  if (failing.length) {
    parts.push(failing
      .map(([sink, n]) => `${sink} yazımı ${n} kez üst üste başarısız`)
      .join(" · "));
  }
  return {
    total, tables, failing,
    text: parts.length ? parts.join(" · ") : "yok",
    warn: total > 0 || failing.length > 0,
  };
}

/**
 * Baslik durumlarinin TEK SIRALI SIDDET LISTESI - en ciddi en ustte.
 *
 * NEDEN LISTE, NEDEN IF ZINCIRI DEGIL. Dagilmis bir if zincirinde
 * siralama hicbir yerde YAZILI DEGILDIR: yeni bir dal, kendisinden daha
 * ciddi iki durumun onune konabilir ve bunu soyleyen hicbir sey olmaz.
 * Olculen sekli: `rtds_restarts_silence:1` + `dropped_total:1240` ->
 * "spot akisi kesiliyor"/bg-warn, yani 1240 kalici satir kaybindan TEK
 * KELIME yok ve baslik bg-ask'tan bg-warn'a DUSUYOR. Sayac monoton
 * oldugu icin de maskeleme surec omru boyunca geri donmuyordu.
 *
 * IKI KURAL BU LISTEYE BAGLI ve ikisini de test zorluyor:
 *   1. Bir durum, listede kendisinden YUKARIDAKI hicbir durumu
 *      maskeleyemez (bkz. feed.test.mjs, siddet sirasi testleri).
 *   2. BASLIGI tek bir durum yazar ama DETAYI hepsi yazar: daha ciddi
 *      olanin kazanmasi, daha hafif olanin cumlesini SILMEZ.
 *
 * Nokta rengi de sirayla uyumlu olmali (ask -> warn -> faint -> bid):
 * ayrisirlarsa listede yukari tasinan bir durum basligi SAKINLESTIRIR.
 */
export const HEADER_STATES = [
  {
    id: "baglanti_yok",
    dot: "bg-ask",
    text: () => "bağlantı yok",
    when: (c) => !c.connected,
    detail: () => "Sunucu kapalı. Başlatmak için:"
      + " uvicorn polybot.api.server:app_factory --factory",
  },
  {
    id: "veri_durdu",
    dot: "bg-ask",
    text: () => "veri durdu",
    // ONCE IKISI BIRDEN. Ayri ayri sorulsaydi tam kesintide yalnizca
    // ilki gorunur ve oteki beslemenin de olmus oldugu hic yazilmazdi.
    when: (c) => c.connected && c.bookStopped && c.priceStopped,
    detail: (c) => `Defter akışı ${c.bookAge == null ? "hiç yazmadı" : span(c.bookAge) + " önce"}`
      + `, spot beslemesi ${c.priceAge == null ? "hiç yazmadı" : span(c.priceAge) + " önce"}`
      + " kayıt yazdı.",
  },
  {
    id: "satir_kaybi",
    dot: "bg-ask",
    text: () => "satır kaybı",
    // Dusen satir KALICI kayiptir: arsivde iz birakmaz, sadece burada
    // gorunur. Ardisik yazim hatasi da ayni sonucu verir (bkz. lossCell).
    when: (c) => c.connected && c.loss.warn,
    detail: (c) => `Arşive giremeyen veri: ${c.loss.text}.`
      + " Sink yazmıyor: disk dolu ya da DB kolu kapalı olabilir.",
  },
  {
    id: "spot_sustu",
    dot: "bg-warn",
    text: () => "spot beslemesi sustu",
    when: (c) => c.connected && c.priceStopped,
    detail: (c) => `Son fiyat tick'i ${c.priceAge == null ? "hiç gelmedi" : span(c.priceAge) + " önce"}`
      + (c.bookAge == null ? "" : `; defter akışı sağlıklı (${Math.round(c.bookAge)} sn)`)
      + "."
      + " Model bu süre boyunca fiyatlanamaz: strike, spot ve sigma"
      + " bu beslemeden gelir.",
  },
  {
    id: "defter_durdu",
    dot: "bg-warn",
    text: () => "defter akışı durdu",
    when: (c) => c.connected && c.bookStopped,
    detail: (c) => `Son defter satırı ${c.bookAge == null ? "hiç yazılmadı" : span(c.bookAge) + " önce"}`
      + (c.priceAge == null ? "." : `; spot beslemesi sağlıklı (${Math.round(c.priceAge)} sn).`),
  },
  {
    id: "spot_kismi_sessiz",
    dot: "bg-warn",
    text: () => "spot sembolleri susuyor",
    // KISMI SESSIZLIGIN BASLIKTA HIC DALI YOKTU. `last_price_ts` butun
    // sembollerin MAX'i, `price_silent_s` de EN TAZE sembolun yasi:
    // btcusdt akarken eth/sol/xrp bir saattir olu olsa bile yukaridaki
    // iki durum da sakin kalir ve baslik, hepsi saglikliyken uretilen
    // satirla BAYT BAYT AYNI cikiyordu.
    when: (c) => c.connected && c.spot.tracked > 0
      && (c.col?.price_symbols_silent ?? 0) > 0,
    detail: (c) => `Spot sembollerinin ${c.col.price_symbols_silent}/`
      + `${c.spot.tracked} tanesi susuyor (${c.spot.note}).`
      + " O sembollerdeki hiçbir market fiyatlanamaz.",
  },
  {
    id: "parca_sessiz",
    dot: "bg-warn",
    text: () => "kısmi arşivleme",
    // Olcut token degil PARCA: tek bir token'in susmasi olagandir (henuz
    // islem gormeyen market hic guncelleme uretmez). Bir baglanti
    // parcasinin TAMAMEN susmasi ise olu baglanti demektir.
    when: (c) => c.connected && (c.col?.shards_silent ?? 0) > 0,
    detail: (c) => `${c.col.shards_tracked} CLOB bağlantısının ${c.col.shards_silent} tanesi `
      + `${Math.round(c.col.silence_threshold_s ?? 30)} saniyedir tek mesaj getirmiyor. `
      + "O token'lar arşivde \"defter değişmedi\" ile aynı şekle bürünür; "
      + "toplayıcı aboneliği yeniliyor.",
  },
  {
    id: "spot_kesiliyor",
    dot: "bg-warn",
    text: () => "spot akışı kesiliyor",
    // BESLEME SESSIZLIGININ IKINCI SEKLI: watchdog tarafindan
    // HAFIFLETILMIS sessizlik. Yukaridaki olculer bunu goremez, cunku her
    // kesintide yeniden baglanildigi icin olculen sessizlik esigi hic
    // asmaz.
    //
    // SIMDIKI ZAMAN, SIMDIKI ZAMANA AIT VERIDEN kurulur: sayac surec omru
    // boyunca artar, tazeligi ayri bir alan tasir.
    when: (c) => c.connected && c.cuts.warn && c.cutFresh === true,
    detail: (c) => cutSentence(c) + " Soket açık kalıp yayın kesildiğinde"
      + " tek belirti budur: anlık sessizlik ölçüsü her yeniden"
      + " bağlanmada sıfırlanır.",
  },
  {
    id: "spot_kesilmisti",
    dot: "bg-warn",
    text: () => "spot akışı kesilmişti",
    // Sayac MONOTON: taze bir kesinti yoksa olay GECMISTE kalmistir ama
    // KAYBOLMAZ - o sure boyunca arsive tick yazilmadi ve arsivi okuyan
    // bunu baska hicbir yerden ogrenemez.
    when: (c) => c.connected && c.cuts.warn && c.cutFresh !== true,
    detail: (c) => cutSentence(c),
  },
  {
    id: "arsiv_kilitli",
    dot: "bg-warn",
    text: () => "arşiv kilitli",
    // DuckDB tek yazarli: toplayici dosyayi tutarken `/api/health`
    // `ok:false` doner, yani bu sistemin EN SIK bulundugu durumdur. Tam
    // da bu yuzden erken donen bir dal olamaz: oyleyken yukaridaki butun
    // toplayici olculerini yutuyordu (40 kesintiden tek kelime yok).
    when: (c) => c.connected && c.locked,
    detail: () => "Toplayıcı arşiv dosyasını yazarken tutuyor;"
      + " okuma kilidi kalkınca bağlanır.",
  },
  {
    id: "arsiv_bos",
    dot: "bg-faint",
    text: () => "arşiv boş",
    when: (c) => c.connected && c.empty,
    detail: () => null,
  },
  {
    id: "arsivliyor",
    dot: "bg-bid",
    text: () => "arşivliyor",
    // SON DURUM her zaman eslesir: eslesmeyen bir baslik, durumu olmayan
    // bir pano demektir.
    when: (c) => c.connected,
    detail: () => null,
  },
];

/** Siddet sirasi, yalnizca kimlikler: testin gezdigi liste. */
export const HEADER_SEVERITY = HEADER_STATES.map((state) => state.id);

/** Kesinti cumlesi: SAYAC + TAZELIK. Ikisi ayri sorudur. */
function cutSentence(c) {
  const each = Math.round(c.col?.rtds_silence_threshold_s ?? 60);
  return `Spot beslemesi sessizlikten ${c.cuts.silence} kez yeniden bağlandı`
    + (c.cuts.other ? `, ${c.cuts.other} kez tanınmayan bir sebeple` : "")
    + ` (her kesinti en az ${each} saniye veri kaybı)`
    + (c.cutAge == null ? ", son kesintinin ne zaman olduğu ölçülmedi."
      : `; sonuncusu ${span(c.cutAge)} önce.`);
}

/**
 * Durumlarin sordugu butun olculer TEK YERDE hesaplanir.
 *
 * `null` yasin IKI okumasi var ve ayrimi arsivin okunabilirligi tasir:
 * arsiv okunabiliyorken damga YOKLUGU "hic satir yazilmadi"dir (yani
 * sessizlik), kilitliyken "OLCULMEDI"dir.
 */
function headerContext(health, connected, nowMs) {
  const col = health?.collector;
  const locked = health?.ok === false;
  const { bookAge, priceAge } = feedAges(health, nowMs);
  const empty = !locked && bookAge == null && priceAge == null;
  const unknownIsStopped = !locked;
  const cutAge = typeof col?.last_rtds_cut_age_s === "number"
    ? col.last_rtds_cut_age_s : null;
  // TAZELIK PENCERESI kesintinin kendi olcusunden turer: art arda gelen
  // kesintiler en az bir sessizlik esigi arayla olur; bes periyot boyunca
  // yenisi gelmediyse akis SU AN kesilmiyordur.
  const recent = (col?.rtds_silence_threshold_s ?? 60) * 5;
  return {
    connected, col, locked, bookAge, priceAge, empty, cutAge,
    bookStopped: !empty && (bookAge == null
      ? unknownIsStopped : bookAge > BOOK_STALE_S),
    priceStopped: !empty && (priceAge == null
      ? unknownIsStopped : priceAge > PRICE_STALE_S),
    // Serit hucreleriyle AYNI fonksiyonlardan okunur: iki yuzey ayni
    // sayaca farkli cevap vermemeli.
    spot: spotCell(col),
    loss: lossCell(col),
    cuts: rtdsRestartCell(col),
    // `null` = OLCULMEDI. Olculmemis tazelik TAZE sayilmaz: simdiki
    // zaman cumlesi olculmemis bir veriden kurulamaz.
    cutFresh: cutAge == null ? null : cutAge <= recent,
  };
}

/**
 * Basligin tek satirlik durumu: `{id, text, dot, detail}`.
 *
 * BASLIGI EN CIDDI DURUM YAZAR, DETAYI HEPSI YAZAR. Ikinci yari en az
 * birincisi kadar onemli: bir durumun basligi kazanmasi digerlerinin
 * cumlesini SILMEZ - yoksa her yeni dal, altindaki her seyi
 * sessizlestiren bir kapak olur. Olculen kusur tam olarak buydu.
 */
export function headerStatus(health, connected, nowMs) {
  const ctx = headerContext(health, connected, nowMs);
  const matched = HEADER_STATES.filter((state) => state.when(ctx));
  const top = matched[0] ?? HEADER_STATES[HEADER_STATES.length - 1];
  const detail = matched
    .map((state) => state.detail(ctx))
    .filter(Boolean)
    .join(" ");
  return { id: top.id, text: top.text(ctx), dot: top.dot, detail: detail || null };
}
