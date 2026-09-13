/**
 * Atlama sebeplerinin insan karsiliklari.
 *
 * HER SEBEP AYRI SATIR. Sunucu sebepleri ayri ayri sayiyor; arayuz onlari
 * "veri yok" diye tek satirda toplasaydi ayrim tam da okunacagi yerde
 * kaybolurdu - "aralik acilmadi" (beklenen, gecici) ile "sigma sifir"
 * (donmus feed, mudahale ister) ayni cumleye duserdi.
 *
 * Anahtarlar sunucunun etiketleridir: `pricing/fair_value.py::_skip` ve
 * `research/calibration.py::ExcludeReason` / `FilterReason`.
 */
const TEXT = {
  // --- fiyatlama (model tarafi)
  before_open: "aralık açılmadı — strike henüz oluşmadı",
  bad_window: "TWAP penceresi arşivde yok ya da bozuk",
  no_ticks: "bu aralıkta hiç fiyat tick'i yok",
  no_strike: "açılış fiyatı okunamadı",
  bad_strike: "açılış fiyatı geçersiz",
  no_spot: "anlık fiyat yok",
  stale_spot: "anlık fiyat bayat — feed durmuş",
  bad_spot_price: "anlık fiyat geçersiz",
  vol_unavailable: "volatilite tahmin edilemedi",
  bad_sigma: "volatilite geçersiz",
  zero_sigma: "volatilite sıfır — donmuş feed kesin fiyat üretirdi",
  // MUTLAK taban, bir ORAN DEĞİL. Eski sebep (`sigma_far_from_realized`)
  // sigma'yı GERİYE dönük gerçekleşmiş sigma'ya oranlıyordu ve yanlış
  // eksendeydi: kümelenme varken o referans, fiyatlamanın ihtiyacı olanı
  // 1,13-1,78 kat şişiriyor, yani guard tam da sıçrama sonrası sakinleşmiş
  // marketleri düşürüyordu. Bkz. `fair_value.MIN_SIGMA_PER_SQRT_S`.
  sigma_below_floor:
    "volatilite mutlak tabanın altında (yıllık %1) — akış düz, piyasa değil",
  sparse_window: "kapanış penceresi seyrek örneklendi",
  no_observed_ticks: "kapanış penceresi açık ama içinde tek gözlem yok",
  bad_observed_price: "kapanış penceresinde geçersiz fiyat",
  symbol_mismatch: "tick'ler başka bir varlığa ait",
  mixed_symbols: "tick'ler karışık sembollerden geldi",
  unknown_symbol: "bu varlık için sembol tanımlı değil",
  // "Akış sustu" DEĞİL: bu varlığın RTDS karşılığı hiç yok. İkisi tek
  // satıra çökerse bir yapılandırma hatası, geçici bir kesinti gibi okunur.
  sembol_eslenmemis: "bu varlığın RTDS sembolü yok — yapılandırma hatası",
  vol_model_unmarked: "vol modeli düzensiz tick beyanı taşımıyor",
  no_fair_value: "atlandı — sebep okunamadı",

  // --- defter (piyasa tarafi)
  no_book: "bu token için hiç defter satırı yok",
  stale_book: "defter bayat — akış durmuş",
  // Tek taraflilik TEK BASINA atlama sebebi DEGIL: bayatlik penceresinde
  // iki tarafli bir goruntu varsa o kullanilir, eksik taraf izgarada
  // imkansizsa (alis 0,999) kotasyon tek tick genisligindedir. Bu etiket
  // artik yalnizca GERIYE KALANI anlatiyor.
  one_sided_book: "defterin tek tarafı dolu — eksik taraf geniş bir aralık bırakıyor",
  bad_book_price: "defter fiyatı 0-1 dışında ya da çapraz",

  // --- kalibrasyon: gozleme donusmeyen marketler
  duplicate_market_id: "aynı market_id iki satırda",
  no_resolution: "sonuç henüz arşivde yok",
  bad_outcome: "sonuç \"Up\"/\"Down\" dışında",

  // --- kalibrasyon: aday bile olmayan satirlar (eksik veri DEGIL)
  not_ended: "aralık henüz bitmedi",
  wrong_horizon: "bu ölçümün ufku dışında",
};

/** Etiketin insan karsiligi; taninmayan etiket OLDUGU GIBI gosterilir. */
export const reasonText = (key) => TEXT[key] ?? key;

/**
 * `{sebep: sayi}` sozlugunu cok-az sirali listeye cevirir.
 * Bos sozluk bos liste doner - "atlanan yok" ile "sayilmadi" ayri seyler
 * ve ikisini cagiran ayirir.
 */
export function reasonRows(counts) {
  return Object.entries(counts ?? {})
    .map(([key, count]) => ({ key, count, text: reasonText(key) }))
    .sort((a, b) => b.count - a.count || a.key.localeCompare(b.key));
}
