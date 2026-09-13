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

/**
 * Panonun OKUDUGU toplayici durum semasinin surumu.
 *
 * NEDEN BIR SURUM NUMARASI. `/api/health`e baglanan toplayici, panonun
 * derlendigi commit'ten ESKI olabilir - ve canlida tam olarak oyleydi:
 * kosan surec `rtds_restarts_silence`, `price_never_ticked`, `uptime_s`
 * gibi anahtarlari HIC yayinlamiyordu. Her hucre o alanlari `?? 0` ile
 * okudugu icin pano "0 sessizlik · 0 hata" diye SAKIN GRI bir satir
 * ciziyor, "spot akisi kesiliyor" dali hic atesleyemiyordu: YAYINLANMAMIS
 * ALAN ile OLCULMUS SIFIR tek duruma cokmustu ve insanin gordugu sakin
 * olandi.
 *
 * Alan adlarini burada LISTELEMIYORUZ bilerek: liste, "bu alan panoda
 * geciyor" diye tarayan `test_every_published_feed_status_field_is_read_
 * by_a_surface` testini, alani hicbir yerde GOSTERMEDEN gecirirdi - yani
 * gorunurluk IZLENIMI yaratan tam da o kusuru geri getirirdi. Tek bir
 * numara, iki dilde ve BIR TESTLE baglanir (bkz. tests/test_collector.py,
 * `test_the_dashboard_status_schema_matches_the_collectors`).
 */
export const EXPECTED_STATUS_SCHEMA = 7;

/**
 * Sayisal bir saglik alani: alan YOKSA `null` ("olculmedi"), 0 DEGIL.
 *
 * `?? 0` yazmak bir olcuyu uydurmaktir. `spotCell` bu ayrimi
 * `price_silent_s == null` ile zaten yapiyordu; ayni disiplin diger
 * hucrelere uygulanmamisti.
 */
export function measured(collector, key) {
  const value = collector?.[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** Olculmemis sayi "—", olculmus sifir "0". Ikisi ayni karaktere cokmez. */
function shown(value) {
  return value == null ? "—" : String(value);
}

/**
 * Toplayicinin yayinladigi sema surumu panonun bekledigiyle uyusuyor mu?
 *
 * `present:false` = toplayici durumu HIC yok (API ayri surecte kosuyor,
 * bkz. `create_app`). Bu bir surum uyusmazligi DEGILDIR ve oyle
 * okunmamali: "olcu aleti baska surecte" ile "olcu aleti eski surum"
 * ayri gercekler.
 */
export function versionCell(collector) {
  if (collector == null) {
    return { present: false, schema: null, expected: EXPECTED_STATUS_SCHEMA,
             ok: true, text: "—" };
  }
  const schema = measured(collector, "status_schema");
  const ok = schema === EXPECTED_STATUS_SCHEMA;
  return {
    present: true, schema, expected: EXPECTED_STATUS_SCHEMA, ok,
    text: ok ? `şema ${schema}`
      : schema == null ? "şema bildirmiyor"
        : `şema ${schema} ≠ ${EXPECTED_STATUS_SCHEMA}`,
  };
}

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
  // OLCU YAYINLANMAMISSA UYDURULMAZ. `?? 0` burada "0 sembol izleniyor,
  // 0'i sessiz" diye okunur ve hucre sakin bir "0/0 sembol · akiyor"
  // cizerdi (bkz. measured).
  const tracked = measured(collector, "price_symbols_tracked");
  const silentRaw = measured(collector, "price_symbols_silent");
  if (tracked == null || silentRaw == null) {
    return {
      live: null, tracked, note: "ölçülmedi", never: null, silentAge: null,
      unmeasured: true, warn: false,
    };
  }
  const silent = silentRaw;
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
    live, tracked, note, never, silentAge, unmeasured: false,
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
  // `?? 0` BU HUCREDEYDI ve canlida yanlis cevap veriyordu: bu
  // commit'lerden once baslatilmis toplayici bu anahtarlari hic
  // yayinlamiyor, hucre "0 sessizlik · 0 hata" yazip griye donuyordu.
  const silence = measured(collector, "rtds_restarts_silence");
  const error = measured(collector, "rtds_restarts_error");
  // Taninmayan sebep de GORUNUR: toplayiciya yeni bir yeniden baglanma
  // sebebi eklendiginde bu hucre iki sifir gostermemeli.
  const other = measured(collector, "rtds_restarts_other");
  const unmeasured = silence == null && error == null;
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
    unmeasured,
    text: `${shown(silence)} sessizlik · ${shown(error)} hata`
      // Kirilim varsa ADLARLA, yoksa toplamla: yayinlanmamis bir kirilim
      // sayiyi da yutmamali. Toplam da YAYINLANMAMISSA "—": bu alan
      // eklenmeden once baslatilmis bir toplayicida "0 bilinmeyen"
      // demek, bilinmeyen sebep olmadigini IDDIA etmektir.
      + (named ? ` · ${named}`
        : other == null ? " · bilinmeyen —"
          : other ? ` · ${other} bilinmeyen` : ""),
    // Sessizlik SAYILDIGI anda anlatilir; baglanti hatasi olagan bir ag
    // olayidir ve kendi basina uyari degildir. Olculmemis sayi uyari
    // uretmez - onu `surum_uyusmazligi` durumu ADIYLA anlatir.
    warn: (silence ?? 0) > 0 || (other ?? 0) > 0,
  };
}

/**
 * TWAP penceresi OLCULDU MU, VARSAYILDI MI: `{measured, assumed, ...}`.
 *
 * `market.twap_window_s` her markette DOLU ve o yuzden sakin okunuyor -
 * ama degerin yarisi marketin kendi `cryptoMarketConfig`inden, yarisi
 * `clock.twap_window_for` sabit tablosundan gelmis olabilir. Ayrimi
 * tasiyan alan (`twap_lookback_s`) semada vardi, yaziliyordu, uc yerde
 * OKUNUYORDU ve HICBIR YERDE KULLANILMIYORDU.
 *
 * Varsayim orani yukselirse (Gamma konfig yayinlamayi birakirsa) her
 * market sessizce W=60 ile fiyatlanir, kapsama %100 kalir ve kanit
 * kapisinin Brier'i YANLIS fiyatlar uzerinde olculur.
 *
 * `unexpected`: varsayimin sebebi "konfig yok" degil de "alan yeniden
 * adlandirilmis / tip yanlis / <= 0" ise SEMA DEGISMISTIR - bu ayri ve
 * daha acil bir gercektir, toplamin icinde kaybolmamali.
 */
export function twapWindowCell(collector) {
  const measuredCount = measured(collector, "twap_window_measured");
  const assumed = measured(collector, "twap_window_assumed");
  const reasons = Object.entries(collector?.twap_window_assumed_by_reason ?? {})
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const unexpected = reasons.filter(([reason]) => reason !== "no_config");
  if (measuredCount == null || assumed == null) {
    return { measured: null, assumed: null, reasons, unexpected,
             unmeasured: true, text: "—", warn: false };
  }
  const total = measuredCount + assumed;
  return {
    measured: measuredCount, assumed, reasons, unexpected, unmeasured: false,
    text: total === 0 ? "market yok"
      : assumed === 0 ? `${measuredCount} ölçülmüş`
        : `${measuredCount} ölçülmüş · ${assumed} varsayım`
          + (reasons.length ? ` (${reasons.map(([r, n]) => `${n} ${r}`).join(" · ")})` : ""),
    // IKI ESIK, IKI AYRI GERCEK: sema degismisse (beklenmeyen sebep)
    // TEK market bile yeter; "konfig hic gelmiyor" ise ancak COGUNLUK
    // varsayimla fiyatlaniyorsa alarmdir.
    warn: unexpected.length > 0 || (total > 0 && assumed > measuredCount),
  };
}

/**
 * HIC KURULAMAMIS RTDS baglantilari: `{timeout, error, total, text, warn}`.
 *
 * AYRI HUCRE, CUNKU AYRI ARIZA. `rtdsRestartCell`in iki sayaci da
 * "soket acildi" varsayar: sessizlik "acildi ama yayin kesildi",
 * hata "akiyordu, koptu". Acilis el sikismasi hic tamamlanmadiysa
 * ORTADA AKIS YOKTUR ve akisi suclamak YANLIS TESHISTIR - `rtds.stream`
 * ikisini ayni `except TimeoutError` dalina dusurdugu icin pano tam da
 * bunu yapiyordu: DPI ile engellenmis bir surece "Soket acik kalip
 * yayin kesildiginde tek belirti budur" diyordu.
 *
 * Iki sayac ayri: zaman asimi = kara delik (paket yutuluyor, DPI'nin
 * klasik imzasi), hata = konusan ama reddeden bir taraf (DNS/TLS).
 */
export function rtdsConnectCell(collector) {
  const timeout = measured(collector, "rtds_restarts_connect_timeout");
  const error = measured(collector, "rtds_restarts_connect_error");
  const unmeasured = timeout == null && error == null;
  const total = unmeasured ? null : (timeout ?? 0) + (error ?? 0);
  return {
    timeout, error, total, unmeasured,
    text: unmeasured ? "—"
      : total === 0 ? "yok"
        : `${shown(timeout)} el sıkışması aşımı · ${shown(error)} reddedildi`,
    warn: (total ?? 0) > 0,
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
  const tracked = measured(collector, "shards_tracked");
  const silent = measured(collector, "shards_silent");
  // IKI AYRI ARIZA, IKI AYRI CUMLE: soketin hic acilmamasi ile kesfin
  // hic market dondurmemesi ayni sey degil ve ayri insanlarin isi.
  if (!streaming) {
    return { live: 0, tracked, streaming, unmeasured: false,
             text: "abonelik açılmadı", warn: true };
  }
  // ...ve UCUNCU bir ariza: toplayici bu olculeri HIC yayinlamiyor.
  // `?? 0` ile okunsaydi bu da "izlenecek market yok" diye okunur, yani
  // eski bir toplayici KESIF ARIZASI gibi gorunurdu. Iki ayri ariza.
  if (tracked == null) {
    return { live: null, tracked, streaming, unmeasured: true,
             text: "—", warn: false };
  }
  if (tracked === 0) {
    return { live: 0, tracked, streaming, unmeasured: false,
             text: "izlenecek market yok", warn: true };
  }
  if (silent == null) {
    // Parca sayisi biliniyor ama KACININ oldugu bilinmiyor: "hepsi
    // canli" demek olculmemis bir seyi iddia etmek olurdu.
    return { live: null, tracked, streaming, unmeasured: true,
             text: `—/${tracked}`, warn: false };
  }
  const live = Math.max(tracked - silent, 0);
  return {
    live, tracked, streaming, unmeasured: false,
    text: `${live}/${tracked}` + (silent > 0 ? " · biri ölü" : " canlı"),
    warn: silent > 0,
  };
}

/**
 * DONMUS DEFTER: `{drops, text, warn}`.
 *
 * Zaman damgasi geri giden bir delta reddedilir (`OrderBook._accept_delta`)
 * ve defter o ana DONAR. Dedup "degismedi" der, arsive satir yazilmaz ve
 * ortaya, `store/schema.py`nin `books` notundaki DORDUNCU bosluk sebebi
 * cikar - arsivde ucunden de ayirt EDILEMEZ. Eskiden yalnizca 1. ve her
 * 100. olayda loglaniyor, hicbir yuzeye cikmiyordu.
 *
 * Sifirdan buyuk her deger uyaridir: capraz-parca kopyalari suzuldukten
 * sonra (bkz. clob_ws modul docstring'i) bu sayacin artmasi GERCEK bir
 * zaman damgasi arizasi demektir.
 */
export function bookFreezeCell(collector) {
  const drops = measured(collector, "book_stale_drops");
  return {
    drops,
    unmeasured: drops == null,
    text: drops == null ? "—" : drops === 0 ? "yok" : `${drops} bayat delta`,
    warn: (drops ?? 0) > 0,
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
  // `?? 0` "arsive giremeyen: yok" demekti - yayinlamayan bir toplayici
  // icin SAKIN ve YANLIS bir iddia.
  const total = measured(collector, "dropped_total");
  const tables = Object.entries(collector?.dropped_rows ?? {})
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const failing = Object.entries(collector?.sink_failures ?? {})
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  if (total == null && !tables.length && !failing.length) {
    return { total: null, tables, failing, unmeasured: true, text: "—",
             warn: false };
  }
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
    total, tables, failing, unmeasured: false,
    text: parts.length ? parts.join(" · ") : "yok",
    warn: (total ?? 0) > 0 || failing.length > 0,
  };
}

/**
 * Sonuc toplayicinin KAC TURDUR kosmadigi "kosmuyor" sayilir.
 *
 * Esik panoda TANIMLANMAZ, toplayicinin KENDI periyodundan
 * (`resolve_interval_s`) turer: ikinci bir sayi olsaydi periyot
 * degistiginde pano ile toplayici ayni olayi farkli anlarda "durdu"
 * ilan ederdi - `PRICE_STALE_S`in bir testle baglanmasinin sebebi de
 * buydu. Bes tur: art arda bes kacirilmis tur jitter degildir
 * (varsayilan periyotta ~75 dakika hic sonuc toplanmamis demek).
 */
export const RESOLVE_STALE_PERIODS = 5;

/**
 * Sonuc toplama hucresi: `{text, warn, ...}`.
 *
 * NEDEN VAR. `resolve` ELLE kosturuluyordu ve unutuldugunda kapsama
 * SESSIZCE cokuyordu: olculdu, iki elle kosumdan once arsivde 1548
 * markete karsilik yalnizca 76 sonuc vardi ve kanit kapisinin
 * kapsamasi 296 markette `no_resolution` yuzunden dusuyordu. Arsiv
 * sayaclari bunu HIC gosteremez - defter ve fiyat akarken `last_book_ts`
 * taze kalir, baslik "arsivliyor" der ve kalibrasyonun referans tablosu
 * bosalmaya devam eder.
 *
 * DORT AYRI GERCEKLIK, DORT AYRI CUMLE:
 *   - "henuz sirasi gelmedi" (toplayici yeni ayaga kalkti)
 *   - "hic kosmadi" (pay bitti, hala tur yok)
 *   - "kosdu, yeni sonuc yok" (sorulan 1504, dogrulanan 1456)
 *   - "kosuyor ama TAM kosmuyor" (tur tamamlaniyor, parcalari patliyor)
 */
export function resolveCell(collector) {
  const interval = measured(collector, "resolve_interval_s");
  const runsOk = measured(collector, "resolve_runs_ok");
  const partial = measured(collector, "resolve_runs_partial");
  const failed = measured(collector, "resolve_runs_failed");
  const skipped = measured(collector, "resolve_runs_skipped_guard");
  const okAge = measured(collector, "resolve_last_ok_age_s");
  const lastAge = measured(collector, "resolve_last_age_s");
  const requested = measured(collector, "resolve_last_requested");
  const written = measured(collector, "resolve_last_written");
  const unchanged = measured(collector, "resolve_last_unchanged");
  const failedBatches = measured(collector, "resolve_last_failed_batches");
  const failedWrites = measured(collector, "resolve_last_failed_writes");
  // OLCU YAYINLANMAMISSA UYDURULMAZ: `?? 0` burada "0 tur kosdu" diye
  // okunur ve hucre, sonuc toplamayi HIC bilmeyen eski bir toplayiciyi
  // "hic kosmadi" diye SUCLARDI - ayri bir gerceklik.
  if (runsOk == null) {
    return {
      interval, runsOk: null, partial, failed, skipped, okAge, lastAge,
      requested, written, unchanged, failedBatches, failedWrites,
      never: null, starting: null, stale: null, unmeasured: true,
      text: "—", warn: false,
    };
  }
  // ESIK TOPLAYICIDAN TURER; yayinlanmamissa "bayat" IDDIA EDILMEZ.
  const staleAfter = interval == null ? null : interval * RESOLVE_STALE_PERIODS;
  const never = lastAge == null;
  // "HENUZ" SONSUZA KADAR SURMEZ. Dongu once bekler sonra kosar, yani
  // ilk periyot boyunca tur olmamasi NORMALDIR; payi gecince artik
  // baslangic degil ARIZADIR.
  const uptime = measured(collector, "uptime_s");
  const starting = never && uptime != null && interval != null
    ? uptime <= interval : null;
  // `okAge` null VE tur tamamlanmis: kosuyor ama hicbiri TAM kosmadi.
  const stale = staleAfter == null ? null
    : okAge == null ? !starting : okAge > staleAfter;
  const parts = [];
  if (never) {
    parts.push(starting === true ? "henüz sırası gelmedi" : "hiç koşmadı");
  } else {
    parts.push(`${span(lastAge)} önce`);
    parts.push(requested === 0
      // "0 yeni sonuc" cumlesi, 1504 market kontrol edilen SAGLIKLI bir
      // turda da kurulurdu; `requested` bu yuzden okunur.
      ? "sorulacak market yoktu"
      : `${shown(written)} yeni · ${shown(unchanged)} doğrulandı`);
  }
  // Atlanan ve patlayan turlar, KOSMUS turlarin yaninda ayri ayri yazilir.
  if (skipped) parts.push(`${skipped} tur atlandı (bağlantı)`);
  if (failed) parts.push(`${failed} tur başarısız`);
  if (partial) parts.push(`${partial} tur eksik`);
  // UYARI YALNIZCA TAZELIKTEN TURER, KUMULATIF SAYACTAN DEGIL.
  //
  // KENDI DIFFIMDE BULUNAN SESSIZLIK. Ilk hali `skipped > 0 ||
  // failed > 0` ile de uyariyordu; bu sayaclar surec omru boyunca
  // MONOTON artiyor, yani tek bir gecici arizadan sonra hucre - ve
  // ona bagli `sonuc_toplanmiyor` basligi - SONSUZA KADAR yanik
  // kalirdi. Baslik SIMDIKI ZAMAN cumlesi kuruyor ("sonuc
  // toplanmiyor") ve o cumle yanik kaldigi surece GERCEK bir durus
  // ondan ayirt EDILEMEZ olurdu: tam da `spot_kesiliyor` /
  // `spot_kesilmisti` ayriminin var olma sebebi.
  //
  // Ve `rtds` kesintisinden farkli olarak burada KALICI KAYIP YOK:
  // patlayan ya da atlanan bir tur ayni marketleri bir sonraki turda
  // yeniden sorar (bkz. `resolve.rerun_reasons`). KALICI bir ariza
  // zaten tazelige vurur - atlamalar surerse `okAge` buyur ve
  // `stale` atesler. Sayilar METINDE kalir: uyarinin SEBEBINI onlar
  // anlatir.
  return {
    interval, runsOk, partial, failed, skipped, okAge, lastAge, requested,
    written, unchanged, failedBatches, failedWrites,
    never, starting, stale, unmeasured: false,
    text: parts.join(" · "),
    warn: stale === true || (never && starting !== true),
  };
}

/**
 * SONUCU EKSIK MARKET: `{pending, text, warn}`.
 *
 * KAPSAMANIN ONCU GOSTERGESI. Ayni gercek kanit kapisinda da var ama
 * `no_resolution` sebep sayacinin derinlerinde, yani kapsama DUSTUKTEN
 * sonra gorunuyor. Bir miktar bekleyen market NORMALDIR: tur arasinda
 * biten marketler birikir ve bir sonraki turda sorulur - bu yuzden
 * "sifirdan buyuk" tek basina uyari DEGIL.
 *
 * Uyari SEKLI baska: bekleyen market VAR ama son tur HICBIR SEY
 * sormadi. Ikisi ayni olcutten (`older_than_s`) turedigi icin bu ikisi
 * AYNI ANDA dogru olamaz; oluyorsa arada bir invariant kirilmistir ve
 * bunu soyleyen baska hicbir yuzey yok.
 */
export function resolvePendingCell(collector) {
  const pending = measured(collector, "resolve_pending_markets");
  const requested = measured(collector, "resolve_last_requested");
  const impossible = (pending ?? 0) > 0 && requested === 0;
  return {
    pending, requested, impossible, unmeasured: pending == null,
    text: pending == null ? "—" : pending === 0 ? "yok" : `${pending} market`,
    warn: impossible,
  };
}

/**
 * SONUC CATISMASI: `{total, last, text, warn}`.
 *
 * Arsivdeki sonuc upstream ile CELISIYOR - bu bilesendeki TEK "insan
 * gercekten harekete gecmeli" sinyali. Tur basina sayac bir sonraki
 * temiz turda 0'a doner ve yeniden kontrol penceresi (24 saat) dolunca
 * catisan market bir daha hic sorulmaz; kumulatif sayac olmasaydi
 * catisma sessizce KAYBOLUR, arsivdeki yanlis satir ise kalirdi.
 */
export function resolveConflictCell(collector) {
  const total = measured(collector, "resolve_conflicts_total");
  const last = measured(collector, "resolve_last_conflicts");
  return {
    total, last, unmeasured: total == null,
    text: total == null ? "—" : total === 0 ? "yok"
      : `${total} çakışma` + (last ? ` · son turda ${last}` : " · son turda yok"),
    warn: (total ?? 0) > 0,
  };
}

/**
 * Sonuc turunun SEMA ALARMLARI - catisma HARIC.
 *
 * Sebep kodlari toplayicidan gelir ve `resolve.alarm_reasons` TEK
 * KOPYADIR: `python -m polybot.resolve` elle kosturuldugunda bu
 * kosullar ekrana `*** ... ***` diye basilir ve cikis kodunun 4 bitini
 * yakar. Arka planda kosan turun ciktisini GOREN KIMSE YOK; kodlar
 * panoya cikmasaydi otomasyon, elle kosumdan DAHA SESSIZ olurdu.
 *
 * Catisma DISARIDA: kendi durumu var ve daha ciddi. Ikisi tek listede
 * olsaydi catisma, bir sema alarminin arkasinda siradan bir kod gibi
 * gorunurdu.
 */
export function resolveAlarms(collector) {
  const raw = collector?.resolve_last_alarms;
  if (!Array.isArray(raw)) return [];
  return raw.filter((reason) => reason !== "conflict");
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
    id: "surum_uyusmazligi",
    dot: "bg-ask",
    text: () => "toplayıcı sürümü uyuşmuyor",
    // EN USTE YAKIN, BILEREK. Bu durum "olculer yanlis" demiyor;
    // "asagidaki butun olculer DOGRULANMAMIS" diyor. Altindaki her
    // durum, okuyamadigi bir alani sessizce 0 sayarak sakin kalabilir -
    // canlida tam olarak bu oldu. Sirali listenin en tepesindeki
    // "baglanti yok"tan sonra gelir: sunucuya hic ulasilamiyorsa
    // toplayicinin semasini sormanin anlami yok.
    when: (c) => c.connected && c.version.present && !c.version.ok,
    detail: (c) => `Pano ${c.version.expected} numaralı durum şemasını`
      + ` okuyor, toplayıcı ${c.version.schema == null
        ? "şema numarası yayınlamıyor"
        : c.version.schema + " yayınlıyor"}.`
      + " Bu toplayıcıda panonun beklediği sayaçların bir kısmı YOK;"
      + " eksik alan ölçülmüş sıfır DEĞİLDİR ve \"—\" olarak gösterilir."
      + " Toplayıcı bu commit'lerden önce başlatılmış olabilir:"
      + " yeniden başlatılana kadar buradaki sessizlik ölçüleri eksik.",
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
    id: "sonuc_catismasi",
    dot: "bg-ask",
    text: () => "sonuç çakışması",
    // "SATIR KAYBI"NIN HEMEN ARDINDA, BILEREK. Ikisi de arsivin
    // BUTUNLUGU hakkinda ve ikisi de kendi kendine duzelmiyor; fark su
    // ki dusen satir EKSIK veri, catisan sonuc YANLIS veridir ve
    // kalibrasyonun TEK referans tablosunda duruyor. Asagidaki her
    // durum bir BESLEME ya da OLCUM arizasi; bu ise zaten yazilmis bir
    // satirin upstream ile celismesi ve kapanmasi icin bir INSANIN
    // karar vermesi gerekiyor - bekleyerek gecmez.
    when: (c) => c.connected && c.resolveConflicts.warn,
    detail: (c) => `Arşivdeki sonuç upstream ile ÇELİŞİYOR:`
      + ` ${c.resolveConflicts.text}.`
      + " Arşivdeki satırlar KORUNDU. Kalibrasyonun tek referansı bu"
      + " tablo; hangisinin doğru olduğuna insan karar vermeli"
      + " (slug ve iki sonuç için toplayıcı loglarına bakın).",
  },
  {
    id: "sonuc_alarmi",
    dot: "bg-ask",
    text: () => "sonuç şeması değişmiş olabilir",
    // Catismanin ALTINDA: orada YANLIS bir satir var, burada YENI satir
    // GIRMIYOR. Yine de besleme durumlarinin USTUNDE, cunku sonuc
    // toplama sessizce durdugunda hicbir sayac artmaz - `written == 0`
    // saglikli bir bosta turla BIREBIR ayni gorunur.
    when: (c) => c.connected && c.resolveAlarms.length > 0,
    detail: (c) => `Sonuç turu alarm üretti: ${c.resolveAlarms.join(", ")}.`
      + " Gamma'nın alan biçimi ya da slug şeması değişmiş olabilir;"
      + " bu haliyle arşive yeni sonuç GİRMİYOR olabilir. Tekrar koşmak"
      + " geçmez: `python -m polybot.resolve` ile bakın.",
  },
  {
    id: "twap_varsayim",
    dot: "bg-warn",
    text: () => "TWAP penceresi varsayım",
    // BU BIR BESLEME ARIZASI DEGIL, OLCUM ARIZASI - ve bu yuzden
    // besleme durumlarinin USTUNDE degil ALTINDA degil, tam
    // "satir kaybi"nin ardinda duruyor: susan bir besleme HIC olcum
    // uretmez (gorunur), yanlis pencere ise YANLIS olcum uretir ve
    // hicbir sayac artmaz. Kapsama %100 kalirken kapinin Brier'i
    // sistematik olarak yanlis fiyatlar uzerinde olculur.
    when: (c) => c.connected && c.twap.warn,
    detail: (c) => (c.twap.unexpected.length
      ? "Gamma'nın cryptoMarketConfig ŞEMASI DEĞİŞMİŞ olabilir:"
        + ` ${c.twap.unexpected.map(([r, n]) => `${n} market ${r}`).join(", ")}.`
      : `${c.twap.assumed}/${c.twap.measured + c.twap.assumed} marketin`
        + " TWAP penceresi market konfigürasyonundan değil sabit ufuk"
        + " tablosundan geliyor.")
      + " Varsayılan pencere yanlışsa fiyat da yanlıştır ve bunu"
      + " söyleyen başka hiçbir ölçü yok: kapsama %100 kalır.",
  },
  {
    id: "sonuc_toplanmiyor",
    dot: "bg-warn",
    text: () => "sonuç toplanmıyor",
    // "TWAP VARSAYIM"IN HEMEN ALTINDA, BILEREK. Ikisi de OLCUM arizasi
    // (besleme arizasi degil) ve ikisi de kendi kendine duzelmiyor;
    // fark su ki yanlis pencere YANLIS fiyat uretir - kapsama %100
    // kalir ve hicbir sayac artmaz - sonuc toplamanin durmasi ise
    // EKSIK olcum uretir ve kapsamayi dusurur, yani kapi raporunda
    // (gec de olsa) gorunur. Yanlis, eksikten once gelir.
    //
    // Besleme durumlarinin USTUNDE: onlar SU AN olan ve birkac hucrede
    // birden gorunen seyler; bu, baska hicbir yerde gorunmeyen ve
    // zarari BIRIKEN bir sessizlik. Olculdu: iki elle kosumdan once
    // arsivde 1548 markete karsilik 76 sonuc vardi.
    when: (c) => c.connected && c.resolve.warn,
    detail: (c) => `Sonuç toplama: ${c.resolve.text}`
      + (c.resolve.interval == null ? ""
        : ` (periyot ${span(c.resolve.interval)})`)
      + `. Sonucu eksik market: ${c.resolvePending.text}.`
      + " Kalibrasyonun tek referansı sonuç tablosu; bu süre boyunca"
      + " kanıt kapısının kapsaması sessizce düşüyor."
      + (c.resolve.failedBatches || c.resolve.failedWrites
        ? ` Son turda ${shown(c.resolve.failedBatches)} parça cevap`
          + ` alamadı, ${shown(c.resolve.failedWrites)} sonuç arşive`
          + " yazılamadı."
        : ""),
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
      && measured(c.col, "price_symbols_silent") > 0,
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
    when: (c) => c.connected && measured(c.col, "shards_silent") > 0,
    detail: (c) => `${c.col.shards_tracked} CLOB bağlantısının ${c.col.shards_silent} tanesi `
      // Esik OLCUSU yayinlanmamissa sayi uydurulmaz: "30 saniyedir"
      // diye yazmak, olculmemis bir esigi olculmus gibi gostermekti.
      + `${measured(c.col, "silence_threshold_s") == null
        ? "eşiği aşan süredir"
        : Math.round(c.col.silence_threshold_s) + " saniyedir"} tek mesaj getirmiyor. `
      + "O token'lar arşivde \"defter değişmedi\" ile aynı şekle bürünür; "
      + "toplayıcı aboneliği yeniliyor.",
  },
  {
    id: "defter_kurulmadi",
    dot: "bg-warn",
    text: () => "defter kurulmadı",
    // BU DALGANIN KENDI DUZELTMESININ ACTIGI BOSLUK. M6'dan once
    // snapshot'i gelmemis token "sessiz" sayilir, parcasi olu ilan
    // edilir ve pano YANLIS SEBEPLE ama BAGIRARAK uyarirdi. Olcut
    // "mesaj geldi mi"ye cevrilince o yanlis alarm sustu; yerine bu
    // dogru alarm konmasaydi duzeltme, insanin gordugu surumu
    // SAKINLESTIRMIS olurdu.
    when: (c) => c.connected && measured(c.col, "tokens_without_book") > 0,
    detail: (c) => `${c.col.tokens_without_book} token'dan mesaj geliyor`
      + " ama snapshot'ı hiç gelmedi: o token'lar için arşive TEK SATIR"
      + " yazılmıyor. Akan bir token ile arşivlenen bir token ayrı"
      + " şeylerdir.",
  },
  {
    id: "defter_dondu",
    dot: "bg-warn",
    text: () => "defter dondu",
    // ARSIVDE IZI YOK. Reddedilen delta, "defter degismedi" ile BIREBIR
    // ayni sekle burunur: satir yazilmaz, dedup sessiz kalir ve arsivi
    // okuyan bosluğu forward-fill ile "ayni kaldi" diye yorumlar.
    // Bunu soyleyen tek yuzey bu sayac.
    when: (c) => c.connected && c.freeze.warn,
    detail: (c) => `${c.freeze.drops} defter güncellemesi zaman damgası`
      + " geri gittiği için uygulanmadı; o token'ların defteri DONMUŞ"
      + " olabilir. Arşivde bu boşluk \"defter değişmedi\" ile aynı"
      + " görünür (store/schema.py, books notundaki dördüncü sebep).",
  },
  {
    id: "spot_baglanamiyor",
    dot: "bg-warn",
    text: () => "spot soketi açılamıyor",
    // KESINTIDEN AYRI BIR DURUM. Kesilmek icin once AKMIS olmak gerekir;
    // burada akis hic baslamadi. Eskiden acilis el sikismasi asimi
    // `silence` kovasina dusuyordu ve baslik "spot akisi kesiliyor"
    // diyordu - bu proje DPI arkasindan kostugu icin EN SIK gorulen
    // ariza, EN YANLIS cumleyle anlatiliyordu.
    when: (c) => c.connected && c.connects.warn && c.connectFresh === true,
    detail: (c) => connectSentence(c)
      + " Akışta sorun YOK: soket hiç açılmadı, yani sebep bağlantının"
      + " kendisinde (DPI/DNS/TLS engeli).",
  },
  {
    id: "spot_baglanamamisti",
    dot: "bg-warn",
    text: () => "spot soketi açılamamıştı",
    // Sayac MONOTON: taze bir basarisizlik yoksa olay GECMISTE kalmistir
    // ama KAYBOLMAZ - o sure boyunca arsive tick yazilmadi.
    when: (c) => c.connected && c.connects.warn && c.connectFresh !== true,
    detail: (c) => connectSentence(c),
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

/** Baglanamama cumlesi: SAYAC + TAZELIK, kesintininkinden AYRI. */
function connectSentence(c) {
  const each = measured(c.col, "rtds_connect_timeout_s");
  return `Spot soketi ${c.connects.total} kez hiç açılamadı`
    + (c.connects.timeout ? `, ${c.connects.timeout} kez açılış el`
      + " sıkışması zaman aşımına uğradı" : "")
    + (c.connects.error ? `, ${c.connects.error} kez bağlantı reddedildi`
      : "")
    + (each == null ? "" : ` (deneme başına ${Math.round(each)} saniye)`)
    + (c.connectAge == null
      ? "; son denemenin ne zaman olduğu ölçülmedi."
      : `; sonuncusu ${span(c.connectAge)} önce.`);
}

/** Kesinti cumlesi: SAYAC + TAZELIK. Ikisi ayri sorudur. */
function cutSentence(c) {
  // Esik yayinlanmamissa CUMLE KURULMAZ, sayi uydurulmaz: "her kesinti
  // en az 60 saniye" olculmus gibi okunuyordu.
  const each = measured(c.col, "rtds_silence_threshold_s");
  return `Spot beslemesi sessizlikten ${c.cuts.silence} kez yeniden bağlandı`
    + (c.cuts.other ? `, ${c.cuts.other} kez tanınmayan bir sebeple` : "")
    + (each == null ? " (kesinti başına kayıp süresi ölçülmedi)"
      : ` (her kesinti en az ${Math.round(each)} saniye veri kaybı)`)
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
function headerContext(health, connected, nowMs, opts) {
  const col = health?.collector;
  // KILIT IKI YERDEN OLCULUR ve BASLIK IKISINI DE GORUR. `/api/health`
  // 2 saniyede bir WS'ten, `/api/markets` 15 saniyede bir yoklamayla
  // geliyor; yalnizca birine bakan bir baslik, oteki panelle
  // CELISEBILIRDI - olculen kusur tam olarak buydu (baslik "arsiv
  // kilitli" derken market paneli "henuz market arsivlenmedi" yaziyordu).
  const locked = health?.ok === false || opts?.locked === true;
  const { bookAge, priceAge } = feedAges(health, nowMs);
  const empty = !locked && bookAge == null && priceAge == null;
  const unknownIsStopped = !locked;
  const cutAge = measured(col, "last_rtds_cut_age_s");
  // AYRI OLAY, AYRI TAZELIK: "en son ne zaman kesildi" ile "en son ne
  // zaman baglanamadik" ayni alandan okunsaydi, hic baglanamamis bir
  // toplayici "yayin kesiliyor" diye anlatilirdi.
  const connectAge = measured(col, "last_rtds_connect_fail_age_s");
  // TAZELIK PENCERESI kesintinin kendi olcusunden turer: art arda gelen
  // kesintiler en az bir sessizlik esigi arayla olur; bes periyot boyunca
  // yenisi gelmediyse akis SU AN kesilmiyordur.
  const recent = (measured(col, "rtds_silence_threshold_s") ?? 60) * 5;
  return {
    connected, col, locked, bookAge, priceAge, empty, cutAge, connectAge,
    // Panonun okudugu semayi yayinlamayan bir toplayici, asagidaki her
    // olcuyu sessizce sifirlastirabilir; ayrimi tasiyan hucre bu.
    version: versionCell(col),
    bookStopped: !empty && (bookAge == null
      ? unknownIsStopped : bookAge > BOOK_STALE_S),
    priceStopped: !empty && (priceAge == null
      ? unknownIsStopped : priceAge > PRICE_STALE_S),
    // Serit hucreleriyle AYNI fonksiyonlardan okunur: iki yuzey ayni
    // sayaca farkli cevap vermemeli.
    spot: spotCell(col),
    loss: lossCell(col),
    cuts: rtdsRestartCell(col),
    twap: twapWindowCell(col),
    freeze: bookFreezeCell(col),
    connects: rtdsConnectCell(col),
    // SONUC TOPLAMA. Ucu de ayri soru: "kosuyor mu", "ne kadari eksik",
    // "arsiv upstream ile celisiyor mu".
    resolve: resolveCell(col),
    resolvePending: resolvePendingCell(col),
    resolveConflicts: resolveConflictCell(col),
    resolveAlarms: resolveAlarms(col),
    // `null` = OLCULMEDI. Olculmemis tazelik TAZE sayilmaz: simdiki
    // zaman cumlesi olculmemis bir veriden kurulamaz.
    cutFresh: cutAge == null ? null : cutAge <= recent,
    connectFresh: connectAge == null ? null : connectAge <= recent,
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
export function headerStatus(health, connected, nowMs, opts) {
  const ctx = headerContext(health, connected, nowMs, opts);
  const matched = HEADER_STATES.filter((state) => state.when(ctx));
  const top = matched[0] ?? HEADER_STATES[HEADER_STATES.length - 1];
  const detail = matched
    .map((state) => state.detail(ctx))
    .filter(Boolean)
    .join(" ");
  return { id: top.id, text: top.text(ctx), dot: top.dot, detail: detail || null };
}
