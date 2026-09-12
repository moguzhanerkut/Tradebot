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
  if (!streaming || tracked === 0) {
    return {
      live: 0, tracked, streaming,
      text: "abonelik açılmadı",
      warn: true,
    };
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
 * Basligin tek satirlik durumu: `{text, dot, detail}`.
 *
 * SIRALAMA BIR POLITIKADIR: once baglanti, sonra arsivin okunabilirligi,
 * sonra BESLEMELER, sonra kalici satir kaybi, en sonda kismi arsivleme.
 * Besleme sessizligi satir kaybinin ONUNDE: susmus bir besleme hicbir
 * satir dusurmez, yani sessiz kalirsa hicbir sayac onu ele vermez.
 */
export function headerStatus(health, connected, nowMs) {
  if (!connected) {
    return {
      text: "bağlantı yok",
      dot: "bg-ask",
      detail: "Sunucu kapalı. Başlatmak için: uvicorn polybot.api.server:app_factory --factory",
    };
  }
  const col = health?.collector;
  const { bookAge, priceAge } = feedAges(health, nowMs);

  if (health?.ok === false) {
    // Arsiv kilitli: sayaclar okunamaz ama TOPLAYICI kendi beslemesini
    // biliyor. Kilit satiri sessizligi gizlememeli.
    // IKI SESSIZLIK, IKI CUMLE. Olculmus sessizlik (`price_silent_s` bir
    // sayi) ile HIC OLCULMEMIS besleme ayri seyler; eskiden ikincisi
    // `typeof === "number"` kosuluna takilip HICBIR SEY yazdirmiyordu,
    // yani "arsiv kilitli + feed hic baslamadi" tamamen sessiz bir
    // panoydu - ve o pano dururken her market `no_ticks` ile duser.
    const quiet = typeof col?.price_silent_s === "number"
      && col.price_silent_s > PRICE_STALE_S;
    const cell = spotCell(col);
    const symbols = col?.price_symbols_silent
      ? ` (${col.price_symbols_silent} sembol)` : "";
    let spot = "";
    if (quiet) spot = ` Spot beslemesi ${span(col.price_silent_s)}dır sessiz${symbols}.`;
    else if (cell.never && cell.warn) spot = ` Spot beslemesi hiç tick getirmedi${symbols}.`;
    return {
      text: "arşiv kilitli",
      dot: "bg-warn",
      detail: "Toplayıcı arşiv dosyasını yazarken tutuyor; okuma kilidi kalkınca bağlanır."
        + spot,
    };
  }

  if (bookAge == null && priceAge == null) {
    return { text: "arşiv boş", dot: "bg-faint", detail: null };
  }

  // ONCE IKISI BIRDEN. Ayri ayri sorulsaydi tam kesintide yalnizca ilki
  // gorunur ve oteki beslemenin de olmus oldugu hic yazilmazdi.
  const bookStopped = bookAge == null || bookAge > BOOK_STALE_S;
  const priceStopped = priceAge == null || priceAge > PRICE_STALE_S;
  if (bookStopped && priceStopped) {
    return {
      text: "veri durdu",
      dot: "bg-ask",
      detail: `Defter akışı ${bookAge == null ? "hiç yazmadı" : span(bookAge) + " önce"}`
        + `, spot beslemesi ${priceAge == null ? "hiç yazmadı" : span(priceAge) + " önce"}`
        + " kayıt yazdı.",
    };
  }
  if (priceStopped) {
    return {
      text: "spot beslemesi sustu",
      dot: "bg-warn",
      detail: `Son fiyat tick'i ${priceAge == null ? "hiç gelmedi" : span(priceAge) + " önce"}`
        + `; defter akışı sağlıklı (${Math.round(bookAge)} sn).`
        + " Model bu süre boyunca fiyatlanamaz: strike, spot ve sigma"
        + " bu beslemeden gelir.",
    };
  }
  if (bookStopped) {
    return {
      text: "defter akışı durdu",
      dot: "bg-warn",
      detail: `Son defter satırı ${span(bookAge)} önce`
        + `; spot beslemesi sağlıklı (${Math.round(priceAge)} sn).`,
    };
  }

  // BESLEME SESSIZLIGININ IKINCI SEKLI: watchdog tarafindan HAFIFLETILMIS
  // sessizlik. Yukaridaki iki kontrol de bunu goremez, cunku her kesintide
  // yeniden bağlanılıyor ve ölçülen sessizlik eşiği hiç aşmıyor. Sayaç
  // sıfırdan büyükse akış KESİLİYOR demektir ve o süre arşive yazılmamıştır.
  // Serit hucresiyle AYNI fonksiyondan okunur: iki yuzey ayni sayaca
  // farkli cevap vermemeli.
  const cuts = rtdsRestartCell(col);
  if (cuts.warn) {
    const each = Math.round(col?.rtds_silence_threshold_s ?? 60);
    return {
      text: "spot akışı kesiliyor",
      dot: "bg-warn",
      detail: `Spot beslemesi sessizlikten ${cuts.silence} kez yeniden bağlandı`
        + (cuts.other ? `, ${cuts.other} kez tanınmayan bir sebeple` : "")
        + ` (her kesinti en az ${each} saniye veri kaybı).`
        + " Soket açık kalıp yayın kesildiğinde tek belirti budur:"
        + " anlık sessizlik ölçüsü her yeniden bağlanmada sıfırlanır.",
    };
  }
  // Düşen satır KALICI kayıptır: arşivde iz bırakmaz, sadece burada görünür.
  if (col?.dropped_total > 0) {
    return {
      text: "satır kaybı",
      dot: "bg-ask",
      detail: `Arşiv tamponu ${col.dropped_total} satırı kalıcı olarak düşürdü.`
        + " Sink yazmıyor: disk dolu ya da DB kolu kapalı olabilir.",
    };
  }
  // "Kısmi" ile "tam" toplama ayırt edilebilmeli: son kayıt zamanı bütün
  // token'ların MAX'ı olduğu için 48 token'ın 8'i tamamen sussa bile taze
  // kalır ve bu satır yeşil görünürdü.
  //
  // Ölçüt token değil PARÇA: tek bir token'ın susması olağandır (henüz işlem
  // görmeyen market hiç güncelleme üretmez, defteri gerçekten değişmiyordur).
  // Bir bağlantı parçasının TAMAMEN susması ise ölü bağlantı demektir.
  if (col?.shards_silent > 0) {
    return {
      text: "kısmi arşivleme",
      dot: "bg-warn",
      detail: `${col.shards_tracked} CLOB bağlantısının ${col.shards_silent} tanesi `
        + `${Math.round(col.silence_threshold_s ?? 30)} saniyedir tek mesaj getirmiyor. `
        + `O token'lar arşivde "defter değişmedi" ile aynı şekle bürünür; `
        + "toplayıcı aboneliği yeniliyor.",
    };
  }
  return { text: "arşivliyor", dot: "bg-bid", detail: null };
}
