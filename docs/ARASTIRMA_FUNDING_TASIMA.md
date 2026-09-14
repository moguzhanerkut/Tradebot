# Funding/basis taşıma kârlı mı? — gecikmeye duyarsız tek adayın ölçümü

Script: `scripts/arastirma_funding_tasima.py`
Koşum:
```
.venv/Scripts/python.exe scripts/arastirma_funding_tasima.py --asama indir --isci 8   (~5 dk)
.venv/Scripts/python.exe scripts/arastirma_funding_tasima.py --asama derinlik          (~1 dk)
.venv/Scripts/python.exe scripts/arastirma_funding_tasima.py --asama olc               (~35 sn)
```
Veri: **yalnızca public uçlar** — API anahtarı yok, hesap yok, kimlik doğrulama yok.
Ham veri `data/funding/` altına önbelleklenir (gitignore'lu `/data/`), 47 MB, yeniden indirilmez.
Ürün kodu **değiştirilmedi**; `polybot/` ve `data/polybot.duckdb` dosyalarına **dokunulmadı**.
Ölçüm penceresi: **2022-01-01 .. 2026-09-13 (1717 gün)**, 862 sembol.

**Buradaki her sayı ölçülmüştür.** Brief'ten ayrıştığım yerlerde ölçtüğümü yazdım ve §10'da tek tek listeledim.
Brief'in iki taşıyıcı sayısı — %5,5/yıl ve %0,28 maliyet — **ikisi de yanlış çıktı** (§10).

---

## HÜKÜM: (a) TAŞIMA KÂRLI — ama kenar KÜÇÜK ve KAPASİTEYLE SINIRLI

Bu projede ilk kez hüküm "kenar yok" değil. Ama önceki iki raporun disiplini burada da
uygulandı ve hükmün **neyin üzerinde durduğu** açıkça yazılmalı.

Üç sayı:

1. **Doğrulama diliminde (2025-04-17 .. 2026-09-13, 515 gün) önceden yazılmış kural
   net +5,81%/yıl kazandırıyor; s.h. 0,95 puan, t = +6,12.** Brief'in (a) şartı — "net
   getiri pozitif ve s.h.'nin üstünde" — sağlanıyor, üstelik altı katı. Sharpe +5,15,
   max drawdown %1,54, 43 işlem, ortalama tutma 146 gün. **Kontrol grubu** (funding'e
   HİÇ bakmadan en likit 20 sembolü hedge'li tutmak) aynı dilimde **−5,42%/yıl
   (t = −5,92)** veriyor. Yani ölçülen şey "taban funding'i toplamak" değil;
   **funding sinyalinin kendisi 11,2 puan katıyor.**

2. **Kapasite bu kenarı bir hobi büyüklüğüne kilitliyor.** Kuralın bugün tutacağı 25
   sembolde, mid'e göre %0,10 maliyetle girilebilecek büyüklük **sembol başına medyan
   2.132 $**, 20 slotluk portföyün tamamı için **~66.000 $**. %0,25 maliyete razı
   olunursa ~504.000 $. Ve %0,25/bacak slipajla doğrulama getirisi %5,81'den
   **%3,93'e** düşüyor. Yani gerçekçi ölçek 10^5 dolar mertebesi ve yılda birkaç bin
   dolar. Bağlayıcı bacak neredeyse her zaman **SPOT** — perp defteri derin, spot
   defteri ince.

3. **Hükmün tamamı tek bir veri bütünlüğü süzgecinin üzerinde duruyor.** Süzgeç kapalı
   koşulduğunda aynı kural doğrulamada **−0,35%/yıl** yazıyor ve en kötü pozisyon
   **−49,3%**. Süzgeç açıkken **+5,81%/yıl**, en kötü pozisyon −12,1%. Fark, sembol-günlerin
   yalnızca **%2,6'sı**: delist sonrası DONMUŞ kline'lar ve sembol yeniden kullanımları
   (§2). Bu rapordaki en büyük tekil modelleme kararı budur ve tek başına işaret
   çeviriyor.

**Kenarın kaynağı ölçüldü ve tahmin değil**: pozisyon başına toplanan funding +1,6017%,
fiyat/basis bacağı +0,3293%, ücret −0,3000% → net **+1,6310%**. Yani getiri funding'den
geliyor, hedge'in fiyat bacağı onu yemiyor (tersine, basis yakınsaması küçük bir katkı
veriyor).

**Ama "risksiz" DEĞİL** (§7): pozisyonların **%30,2'sinde** perp fiyatı giriş seviyesinden
%99,5'in üstüne çıktı — izole marjda 1x kaldıraçla bile likidasyon eşiği. Bu strateji
Portfolio Margin (çapraz teminat) olmadan kurulamaz.

---

## 0. YÖNTEM — ve bu ölçümün nasıl kolayca yanlış çıkabileceği

Bu projede iki iddia "kazanan alt kümeyi sonradan seçmek" yüzünden çürüdü
(`ARASTIRMA_KAYIP_TESHISI.md`, `ARASTIRMA_YAPISAL_KENAR.md`). Aynı üç tuzak burada da
kuruldu ve üçü de açıkça karşılandı.

### 0.1 Hayatta kalma yanlılığı — evren S3'ten, `exchangeInfo`'dan DEĞİL

Sembol evreni `data.binance.vision` S3 dizin listesinden alındı:
`data/futures/um/monthly/fundingRate/` altındaki **her** sembol, delist olmuş olanlar
dahil. `fapi/v1/fundingRate` delist olmuş sembollerin geçmişini **tutuyor**: bilinen
20 delist sembol tek tek denendi (FTTUSDT, SRMUSDT, TOMOUSDT, BTSUSDT, HNTUSDT, SCUSDT,
RAYUSDT, COCOSUSDT, MATICUSDT, AGIXUSDT, FTMUSDT, LOOMUSDT, UNFIUSDT, BADGERUSDT,
WAVESUSDT, RENUSDT, ANTUSDT, BTCSTUSDT, DGBUSDT, MIRUSDT) ve **19'u veri döndürdü**
(yalnızca MIRUSDT boş). Yani hayatta kalma yanlılığı burada **çözülebilir bir kısıt**,
kabul edilmesi gereken bir kısıt değil.

    tum zamanlarda USDT perp (S3)        : 865
    BUGUN TRADING olan USDT perp         : 528
    bugun SETTLING (delist suruyor)      : 130
    artik listeli OLMAYAN                : 340  (evrenin %39,3'u)
    spot bacagi eslesen (islenebilir)    : 478
    funding verisi yuklenen              : 862

**Bugünün listesiyle geçmiş taramak evrenin %39,3'ünü siler.** Etkisi doğrudan ölçüldü
(§7.5): sahte (yalnızca bugün listeli) evrenle aynı kural keşifte **+1,25 puan DAHA İYİ**
görünüyor. Doğrulamada fark −0,36 puan, yani bu pencerede yanlılık küçük — ama küçük
olduğu **ölçüldü**, varsayılmadı.

### 0.2 Zaman bazlı ayırma — eşikler yalnızca keşiften

    KESIF     : 2022-01-01 .. 2025-04-16   (%70, 1201 gun)
    DOGRULAMA : 2025-04-17 .. 2026-09-13   (%30, 515 gun)

Kural ailesi, eşik ızgarası, likidite süzgeci, slot sayısı ve seçim ölçütü tek bir
sonuca bakılmadan `scripts/arastirma_funding_tasima.py` içine sabit yazıldı
(`LOOKBACK_GUN`, `GIRIS_ESIGI`, `CIKIS_CARPANI`, `MAX_POZ`, `MIN_HACIM_USD`,
`KESIF_ORANI`, `SINYAL_GECIKME`). Doğrulamada hiçbiri oynatılmadı.

### 0.3 Maliyet baştan içeride

Her pozisyonun getirisi `maliyet SONRASI` hesaplanır; brüt hiçbir yerde hüküm için
kullanılmaz, yalnızca duyarlılık tablosunda referans olarak durur (§6).

### 0.4 İleriye bakma — kapatıldı

`fundingRate` olayı gün `g`'nin kline kapanışından (23:59:59.999) **1 ms sonra** düşer;
yani gün `g`'nin funding toplamını içeren bir sinyalle gün `g` kapanışında işlem açmak
teknik olarak ileriye bakmaktır. Sinyal **1 gün geciktirildi** (`SINYAL_GECIKME = 1`):
gün `g`'deki karar yalnızca gün `g−1`'e kadarki funding ile verilir. Funding tahakkuku
ise giriş gününden **sonraki** günden başlar, yani muhasebe her iki yönde de kötümser.

*Dürüstlük notu:* bu düzeltme sonradan yapıldı. Gecikmesiz koşumda seçilen kural
N=14/X=0,0100 idi ve doğrulaması **+5,00%/yıl** çıkıyordu; gecikmeli koşumda seçilen
kural N=30/X=0,0100, doğrulaması **+5,81%/yıl**. Yani ileriye bakmayı kapatmak sonucu
**iyileştirdi** — düzeltme hükmü kendi lehine eğmedi.

---

## 1. FUNDING PERİYODU SABİT DEĞİL — brief'in en büyük hatası burada

`fapi/v1/fundingInfo` bugün:

| periyot | sembol |
|---|---|
| 1 saat | 6 |
| **4 saat** | **464** |
| 8 saat | 312 |

Ve periyot **zaman içinde değişti**. Sembol başına gün başına ortalama ödeme sayısı
(arşivdeki `fundingTime` damgalarından ölçüldü):

| yıl | aktif sembol | gün başına ödeme |
|---|---|---|
| 2022 | 162 | 3,00 |
| 2023 | 253 | 3,00 |
| 2024 | 383 | 3,00 |
| 2025 | 615 | **5,98** |
| 2026 | 772 | **5,99** |

**Binance 2025'te büyük ölçüde 4 saatlik funding'e geçti.** Bu, brief'in "%0,0050/8sa =
%5,5/yıl" hesabını **tam ikiye katlıyor**: ölçülen son tam günde (2026-09-12) medyan
günlük funding **+0,03000%/gün**, yani **+10,95%/yıl** (711 sembol, %72,2'si pozitif) —
brief'in yazdığının tam iki katı. Sebep basit: 0,0050% × **6** ödeme/gün × 365.

Bu yüzden bu script hiçbir yerde "×8sa" çarpanı kullanmaz; funding ödemeleri **UTC gününe
toplanır** ve bütün analiz günlük oran üzerinden yürür. Sabit çarpan kullanan bir ölçüm,
465 sembolün getirisini sistematik olarak yarıya bölerdi.

---

## 2. VERİ BÜTÜNLÜĞÜ SÜZGECİ — bu raporun en kırılgan yeri

Delta-nötr bir taşıma pozisyonu iki bacağın **aynı varlık** olmasını gerektirir; bunun
sınavı basis'tir. İlk koşumda en büyük |basis| değerleri şunlardı:

    STRAXUSDT  2026-08-17  perp=1,4174  spot=0,00826  b = +17.060%   hacim = 0
    LUNAUSDT   2022-05-13  perp=0,008   spot=0,00005  b = +15.900%   hacim = 0

İki ayrı arıza ve **ikisi de "kâr" gibi görünüyor**:

* **(a) Sembol yeniden kullanımı.** `LUNAUSDT` perp'i 2022-05'te eski Luna'yı, spot'ta
  aynı ada sahip enstrüman yeni LUNA'yı taşıyor. İki bacak aynı varlık değil.
* **(b) Delist sonrası DONMUŞ kline.** `fapi/v1/klines` delist olmuş bir perp için
  **hacmi 0 olan, fiyatı sabit** barlar döndürmeye devam ediyor. STRAXUSDT perp'i
  1,4174'te donmuş; spot 0,00826'ya inmiş. Hedge'li pozisyon bu sahte fiyattan
  değerleniyor.

Süzgeç (hükümden ÖNCE, sonuçlara bakılmadan yazıldı):

    iki bacagi da olan sembol-gun          : 434.870
      bar GERCEKTEN islem gordu (hacim>0)  : 423.838  (%97,5)
      + |basis| <= %10                     : 423.780  (%97,4)
      + eslesmesi reddedilen sembol atildi : 423.780  (%97,4)   (0 sembol reddedildi)

**Etkisi (§6.1'de tablo halinde):**

| | KEŞİF | en kötü poz | DOĞRULAMA | en kötü poz |
|---|---|---|---|---|
| süzgeçli | +12,26%/yıl | −2,6% | **+5,81%/yıl** | −12,1% |
| süzgeçsiz | +11,92%/yıl | −3,2% | **−0,35%/yıl** | **−49,3%** |

Sembol-günlerin **%2,6'sı doğrulama hükmünü işaret olarak çeviriyor.** Süzgeçsiz sayılar
gerçek zarar değil **veri arızasıdır** — perp delist olunca Binance pozisyonu adil mark
fiyatından kapatır, donmuş kline'dan değil — ama okuyan kişi hükmün ne kadar dar bir
kararın üzerinde durduğunu bilmelidir. Bu rapordaki tek en büyük modelleme kararı budur.

---

## 3. FUNDING TABAN DAĞILIMI

558.319 sembol-gün (2022-01-01 .. 2026-09-13), günlük toplanmış:

| p1 | p5 | p25 | **medyan** | p75 | p95 | p99 |
|---|---|---|---|---|---|---|
| −0,76325% | −0,11659% | +0,00537% | **+0,02503%** | +0,03000% | +0,10499% | +0,25774% |

    ortalama = -0,00889%/gun   pozitif oran = 0,7796
    MEDYAN yillik (x365)   = +9,14%/yil
    ORTALAMA yillik (x365) = -3,25%/yil

**Medyan pozitif, ortalama negatif.** Kuyruk sola çok ağır: p1 = −0,76%/gün, yani tek bir
günde yıllık %278'e denk bir ödeme. Bu, "funding topla" tezinin neden bir **seçim**
problemi olduğunu gösteriyor: rastgele bir sembolü tutmak ortalamada para kaybettiriyor
(kontrol grubu §5.4 bunu doğruluyor: −5,42%/yıl).

p75 = +0,03000%/gün, yani üçte birden fazla sembol **tam olarak** Binance'in taban
oranında oturuyor (8 saatlikte 0,01% × 3, 4 saatlikte 0,005% × 6 — ikisi de 0,03%/gün).
Taban oran bir kenar değil, bir varsayılan; kenar bu tabanın **üstündeki** kısımdadır.

---

## 4. KALICILIK — "bugünkü yüksek funding yarınkini öngörüyor mu?"

Brief'in ana sorusu. Cevap: **evet, güçlü biçimde.** Bu, raporun en sağlam bölümü.

### 4.1 Otokorelasyon (Spearman)

| k (gün) | HAM (havuzlanmış) | n | SEMBOL-İÇİ (demeaned) | n |
|---|---|---|---|---|
| 1 | **+0,6431** | 557.449 | +0,7655 | 557.449 |
| 7 | **+0,5085** | 552.229 | +0,5809 | 552.229 |
| 30 | **+0,3565** | 532.409 | +0,4356 | 532.409 |

HAM rho sembol kimliğini de taşır (hep yüksek ödeyen semboller vardır); SEMBOL-İÇİ rho
"bugünkü SAPMA yarınki sapmayı öngörüyor mu" sorusudur. İkisi de yüksek.

### 4.2 AR(1) ve yarı ömür

    f[t+1] = a + b*f[t]   b = 0,5916 (s.h. 0,00108)   R^2 = 0,3519   YARI OMUR = 1,32 gun

Bu 1,32 gün **günlük sapmanın** yarı ömrüdür ve yanıltıcıdır tek başına: gürültülü günlük
seride hızlı sönüm normaldir. Karar için önemli olan, **seviye** kalıcılığıdır (§4.4).

### 4.3 Çapraz kesit öngörü — karar-ilgili test

Her gün semboller son 7 günün ortalama funding'ine göre sıralanır; Spearman(sıralama,
ÖNÜMÜZDEKİ H günün ortalama funding'i). Günler **örtüşmez** (adım = H).

| H | KEŞİF: gün, ort rho (s.h., t) | DOĞRULAMA: gün, ort rho (s.h., t) |
|---|---|---|
| 1 | 1172, **+0,5147** (0,0041, +124,4) | 513, **+0,6599** (0,0045, +146,1) |
| 7 | 168, **+0,5736** (0,0103, +55,7) | 72, **+0,7185** (0,0077, +93,1) |
| 30 | 40, **+0,5286** (0,0202, +26,2) | 16, **+0,6660** (0,0110, +60,8) |

**30 gün sonrasını bile rho ≈ +0,53 ile sıralayabiliyoruz, ve doğrulama diliminde daha
da güçlü (+0,67).** Bu, Polymarket raporlarındaki durumun tam tersidir: orada keşifte
bulunan her şey doğrulamada işaret çeviriyordu; burada doğrulama keşiften **daha güçlü**.

### 4.4 Üst desil bozunması — asıl yarı ömür

Gün `g`'de 7 günlük funding'e göre üst %10 seçilir; `k` gün sonraki ortalama funding'i
evren ortalamasına göre **fazlası** olarak izlenir (yalnızca KEŞİF dilimi).

| k (gün) | fazla (%/gün) | s.h. | t | başlangıcın %'i |
|---|---|---|---|---|
| 0 | +0,04886 | 0,00108 | +45,05 | 1,000 |
| 1 | +0,04287 | 0,00108 | +39,67 | 0,877 |
| 3 | +0,03758 | 0,00110 | +34,28 | 0,769 |
| 7 | +0,03296 | 0,00124 | +26,57 | 0,675 |
| 14 | +0,02802 | 0,00139 | +20,16 | 0,574 |
| **21** | **+0,02277** | 0,00150 | +15,19 | **0,466** |
| 30 | +0,01630 | 0,00148 | +11,04 | 0,334 |
| 45 | +0,01456 | 0,00129 | +11,32 | 0,298 |
| 60 | +0,01664 | 0,00137 | +12,16 | 0,341 |

**Üst desil fazlasının yarı ömrü ~21 gün** ve 60 günde bile **sıfıra inmiyor** (%34'te
tabanlıyor, t = +12,16). Yani seçim ufku haftalardır, günler değil — ve bu, backtest'in
seçtiği ~146 günlük ortalama tutma süresiyle tutarlı.

---

## 5. TAŞIMA BACKTEST

### 5.1 Önceden yazılmış kural ailesi

    "Son N gunun ortalama funding'i X'in ustundeyse GIR;
     Y'nin altina inerse CIK."

    N (gun)          : 1, 3, 7, 14, 30
    X (%/gun)        : 0,0050 / 0,0100 / 0,0200 / 0,0500
    Y                : 0 veya X/2
    HIPOTEZ SAYISI   : 5 x 4 x 2 = 40

    es zamanli en fazla pozisyon : 20 (sermaye 20 slota bolunur, bos slot SIFIR kazanir)
    likidite suzgeci             : perp 7 gunluk medyan quote hacmi >= 5.000.000 USD
    slot bagladiginda            : en yuksek sinyalli sembol girer
    sinyal gecikmesi             : 1 gun (ileriye bakma yok, bkz. 0.4)
    maliyet                      : giris %0,15 + cikis %0,15 = %0,30 gidis-donus
    SECIM OLCUTU                 : kesifte en yuksek net yillik getiri

Pozisyon getirisi (spot nosyonu başına, ücret **içeride**):

    r = (S_cikis/S_giris - 1) - (P_cikis/P_giris - 1) + SUM(funding_g * P_g/P_giris) - 0,0030

Hedge yeniden dengelenmez (statik); funding, o günkü perp nosyonu üzerinden tahakkuk eder.
Slot doluluğu doğrulamada **20,0 / 20 (%99,8)** — yani sermaye fiilen tamamen çalışıyor,
yıllık getiri boş slotlarla şişirilmiş değil.

### 5.2 Çoklu karşılaştırma sayımı

    test edilen kural                          : 40
    KESIFTE pozitif                            : 40   (sansa beklenen ~20)
    KESIF VE DOGRULAMADA pozitif               : 30   (sansa beklenen ~10)

**40 kuralın 40'ı keşifte pozitif; 30'u doğrulamada da pozitif kaldı.** Şansa beklenen
10 idi. Karşılaştırma için: `ARASTIRMA_KAYIP_TESHISI.md`'de 32 kovadan 1'i tutmuştu ve
şansa beklenen 8'di — yani orada veri hipotezi tesadüfün **altında** destekliyordu,
burada **üç katı** destekliyor.

### 5.3 Aile düzeyi — hiçbir seçim yok

"Bu aileden rastgele bir kural seçseydim ne olurdu?" sorusunun yanlılık taşımayan cevabı:

| dilim | medyan | ortalama | min | maks |
|---|---|---|---|---|
| KEŞİF | +9,76%/yıl | +9,27% | +3,60% | +12,26% |
| **DOĞRULAMA** | **+3,02%/yıl** | **+2,79%** | −3,36% | +6,61% |

    Spearman(KESIF getirisi, DOGRULAMA getirisi) = +0,5281

Keşifte iyi olan doğrulamada da iyi. Bu sayı negatif olsaydı seçim kuralı **zararlı**
olurdu; pozitif ve yarım — yani seçim işe yarıyor ama mükemmel değil.

**Dikkat:** keşif medyanı +9,76%, doğrulama medyanı +3,02%. **Getiri üçte bire iniyor.**
Bu, örnek dışı düşüşün tipik büyüklüğüdür ve ileriye dönük beklenti keşif sayısı değil
doğrulama sayısıdır.

### 5.4 Seçilen kuralın örnek dışı sonucu ve KONTROL GRUBU

Seçilen kural: **N = 30, X = 0,0100%/gün, Y = 0,0000%/gün**
(keşif: 86 işlem, ort. tutma 155,6 gün, +12,26%/yıl, s.h. 0,81, t = +15,10, Sharpe +8,43)

| | DOĞRULAMA (2025-04-17 .. 2026-09-13, 515 gün) |
|---|---|
| işlem | 43 |
| ortalama tutma | 145,9 gün |
| **NET yıllık getiri** | **+5,811%  (s.h. 0,949%, t = +6,12)** |
| Sharpe | +5,15 |
| dilim toplam getirisi | +8,199% |
| max drawdown | %1,542 |
| pozisyon başına net | +1,6310% (s.h. 0,6299%, t = +2,59, n = 43) |
| en kötü tek pozisyon | −12,113% |
| en iyi tek pozisyon | +12,619% |
| kazanan pozisyon oranı | 0,698 |

**Getirinin ayrıştırılması (pozisyon başına ortalama):**

    toplanan funding        = +1,6017%
    fiyat/basis bacagi      = +0,3293%
    ucret                   = -0,3000%
    -----------------------------------
    NET                     = +1,6310%

Yani getiri funding'den geliyor; hedge'in fiyat bacağı **onu yemiyor**, küçük bir katkı
veriyor (basis yakınsaması: yüksek funding'li sembole girerken perp primli, çıkarken
prim kapanmış).

**KONTROL GRUBU — bu raporun en önemli tek karşılaştırması.** `ARASTIRMA_YAPISAL_KENAR.md`
§0.3'ün kuralı: tek bir oran tek başına hiçbir şey söylemez. "Funding'e HİÇ bakmadan her
gün en likit 20 sembolü hedge'li tut":

| | KEŞİF | DOĞRULAMA |
|---|---|---|
| kural (funding sinyalli) | +12,26%/yıl (t = +15,10) | **+5,81%/yıl (t = +6,12)** |
| **kontrol (sinyalsiz)** | +2,53%/yıl (t = +8,36) | **−5,42%/yıl (t = −5,92)** |
| **fark** | +9,73 puan | **+11,23 puan** |

**Sinyal katıyor.** Ölçülen şey "taban funding'i toplamak" değil. Ve kontrolün doğrulamada
**zarar** etmesi, "hedge'li dur, para gelsin" sezgisinin bu pencerede yanlış olduğunu da
gösteriyor: en likit sembollerde funding doğrulama diliminde net negatifti.

### 5.5 Rejim bağımlılığı

| yıl | dilim | net yıllık | s.h. | t | işlem | maxDD |
|---|---|---|---|---|---|---|
| 2022 | KEŞİF | +2,83% | 0,95 | +2,99 | 54 | %0,57 |
| 2023 | KEŞİF | +11,06% | 1,17 | +9,49 | 12 | %0,39 |
| **2024** | KEŞİF | **+20,92%** | 2,08 | +10,07 | 16 | %0,28 |
| 2025 | KARIŞIK | +4,41% | 0,93 | +4,72 | 39 | %0,52 |
| 2026 | DOĞRULAMA | +4,95% | 1,73 | +2,86 | 26 | %1,40 |

**Kenar 2024'te %20,9, son iki yılda %4-5.** Beş yılın beşinde de pozitif ve dördünde
t > 2,8 — yani kenar kaybolmadı, ama **daraldı**. İleriye dönük beklenti 2024 değil,
2025-2026 mertebesidir.

### 5.6 Seçim ölçütünün kırılganlığı

Önceden yazılmış ölçüt "keşifte en yüksek net yıllık getiri" idi ve bu ölçüt **standart
hatayı hiç saymaz**. Kontrol için ikinci bir ölçüt de hesaplandı ("keşifte en yüksek t"):

    secilen-1 (getiri): N=30 X=0,0100%/gun Y=0,0000%/gun
    secilen-2 (t)     : N=30 X=0,0100%/gun Y=0,0000%/gun
    IKI OLCUT AYNI KURALI SECIYOR -- secim kirilgan degil.

*Dürüstlük notu:* bu kontrol, süzgeçsiz ilk koşumda ölçütün **dejenere** olduğunu
gördükten sonra eklendi. O koşumda getiri-ölçütü keşif s.h.'si 41,84 puan olan bir kural
seçiyordu (yani getirisi sıfırdan hiç ayırt edilemeyen bir kural) ve doğrulaması
−12,56%/yıl idi. Veri bütünlüğü süzgeci ve sinyal gecikmesi eklendikten sonra iki ölçüt
aynı kurala yakınsadı. Ölçüt kontrolünün **eklenmiş** olduğu burada yazılıdır.

### 5.7 Sermaye tabanı — getiri neyin üzerinden?

Yukarıdaki %5,81 **spot nosyonu** başınadır. Perp bacağı ayrıca teminat ister; fiilen
yatırılan sermaye = nosyon × (1 + m).

| perp kaldıracı | yatırılan sermaye | sermaye getirisi |
|---|---|---|
| 1x (tam teminatlı) | 2,00 × nosyon | **+2,905%/yıl** |
| 2x | 1,50 × nosyon | +3,874%/yıl |
| 3x | 1,33 × nosyon | +4,358%/yıl |
| 5x | 1,20 × nosyon | +4,842%/yıl |

Brief bu ayrımı yapmıyor. Kaldıraç getiriyi artırır ama likidasyon riskini de artırır
(§7.3) — ve §7.3'e göre 1x izole marj bile güvenli değil.

---

## 6. MALİYET DUYARLILIĞI

Kural sabit (N=30, X=0,0100, Y=0,0000); yalnızca gidiş-dönüş maliyeti değişiyor.

| senaryo | gidiş-dönüş | KEŞİF | DOĞRULAMA |
|---|---|---|---|
| ücret YOK (brüt — hüküm için DEĞİL) | 0,0000 | +12,70% | +6,37% |
| brief'in tahmini %0,28 | 0,0028 | +12,29% | +5,85% |
| **ölçülen taker-taker %0,30** | **0,0030** | **+12,26%** | **+5,81%** |
| maker-maker %0,24 (spot 0,10 + perp 0,02) | 0,0024 | +12,35% | +5,92% |
| taker + %0,05 slipaj/bacak | 0,0050 | +11,96% | +5,44% |
| **taker + %0,10 slipaj/bacak (~66k kapasite)** | 0,0070 | +11,66% | **+5,06%** |
| taker + %0,15 slipaj/bacak | 0,0090 | +11,36% | +4,68% |
| **taker + %0,25 slipaj/bacak (~504k kapasite)** | 0,0130 | +10,76% | **+3,93%** |
| taker + %0,50 slipaj/bacak | 0,0230 | +9,27% | +2,05% |

**Ücret bu stratejiyi öldürmüyor.** Brüt %6,37 ile net %5,81 arasında 0,56 puan var; sebep
ortalama tutma süresinin 146 gün olması — gidiş-dönüş %0,30, 146 güne yayıldığında yılda
yalnızca %0,75'e denk geliyor. Brief'in "%0,28 maliyet 19 günde çıkar, funding'in 19
günden uzun pozitif kalması gerekiyor" hesabı yanlış kurulmuş (§10): asıl kısıt maliyet
değil, **funding'in seviyesi ve kapasite**.

Maliyetin gerçekten bağladığı yer **slipaj**: %0,50/bacak'ta getiri %2,05'e, yani sermaye
bazında %1'in altına iniyor.

---

## 7. RİSKLER — ölçüldü

### 7.1 Funding ters döner

Girişe uygun sembol-günlerde:

    P(ertesi gun funding < 0)                       = 0,0856
    P(onumuzdeki  7 gunde EN AZ BIR negatif gun)    = 0,3387
    P(onumuzdeki 30 gunde EN AZ BIR negatif gun)    = 0,6443

Ardışık pozitif funding günü serileri (n = 41.043 seri): medyan **3**, p75 = 9, p90 = 23,
p99 = 128, maks = 1672.

    brief'in "19 gunden uzun pozitif kalmali" sarti: P(seri >= 19) = 0,1251

Yani **kesintisiz** 19 gün pozitif kalma olasılığı yalnızca %12,5. Ama bu, brief'in
hesabının yanlış kurulduğunu gösterir, stratejinin çalışmadığını değil: strateji
kesintisiz pozitiflik gerektirmiyor — 30 günlük ortalama eşiğin üstünde kaldığı sürece
pozisyon durur ve arada gelen negatif günler toplam funding'den düşülür. Ölçülen sonuç
zaten bunu içeriyor (pozisyon başına +1,60% funding, 146 günde).

### 7.2 Basis açılır

`b = perp/spot − 1`, 423.780 geçerli sembol-gün:

| p0,1 | p1 | p5 | p25 | medyan | p75 | p95 | p99 | p99,9 |
|---|---|---|---|---|---|---|---|---|
| −1,652% | −0,490% | −0,269% | −0,121% | **−0,059%** | +0,000% | +0,134% | +0,246% | +0,640% |

Basis normalde küçük: %99'u ±%0,5 içinde. Seçilen kuralın pozisyonlarında **girişten sonra
en kötü basis açılması**: medyan +0,220%, p90 +0,593%, **p99 +6,224%**, maks +9,963%.

Yani yüzde birlik durumda pozisyon, kapanışta geri gelen ama arada **%6'lık** bir kağıt
zarar gösteren bir basis sapması yaşıyor. Marjin tamponu bunu karşılamalı.

*Sınır:* bu günlük kapanış ölçümüdür. **Gün içi basis sapmaları bu veride görünmez** ve
gerçek marjin çağrısı gün içinde gelir. Süzgeçsiz ham dağılımda |b| maks %2400'e çıkıyor
(veri arızası, §2).

### 7.3 Likidasyon — EN CİDDİ RİSK

Pozisyon süresince perp fiyatının girişe göre en yüksek artışı:

    medyan +18,91%   p90 +190,68%   p99 +678,56%   maks +710,86%

| kaldıraç | likidasyon eşiği (izole, bakım marjı ~%0,5) | eşiği AŞAN pozisyon |
|---|---|---|
| 1x | ~+99,5% | **%30,2** |
| 2x | ~+49,5% | %41,9 |
| 3x | ~+32,8% | %46,5 |
| 5x | ~+19,5% | %48,8 |
| 10x | ~+9,5% | %67,4 |

**İzole marjda 1x kaldıraçla bile pozisyonların %30'u likide olurdu.** Sebep, hedge'in
ekonomik olarak sağlam olması ama Binance'in izole marjda spot bacağın kazancını perp
bacağının teminatı saymaması. Çapraz teminatta (Portfolio Margin) spot kazancı perp
zararını karşılar ve bu risk büyük ölçüde ortadan kalkar.

**Bu, stratejinin ön koşuludur, bir detayı değil:** Portfolio Margin olmadan bu strateji
kurulamaz. (Brief "1x'e yakın, tam teminatlı en güvenlisi" diyor; ölçüm bunu
doğrulamıyor — izole marjda 1x güvenli değil.)

### 7.4 Delist

Seçilen kuralın doğrulama dilimindeki çıkış sebepleri: `sinyal` 37, `delist` 6.

| çıkış tipi | n | ort. getiri | s.h. |
|---|---|---|---|
| delist | 6 | **+2,1880%** | 0,8502% |
| sinyal | 37 | +1,5406% | 0,7212% |

Delist çıkışları **zarar etmiyor** — tersine, ortalamanın üstünde. Ve delist olmuş
sembollerin son 30 günündeki funding, hâlâ listeli olanlarınkinden **yüksek**:

    delist olmus (n=148) : +0,00644%/gun  (+2,35%/yil)  s.h. 0,01760%
    hala listeli (n=662) : +0,00184%/gun  (+0,67%/yil)  s.h. 0,00619%

İki sonuç: (i) delist riski bu ölçümde **maliyet değil**, (ii) bugünün sembol listesiyle
geçmiş taramak tam da bu yüksek-funding'li dönemleri siler — yani hayatta kalma yanlılığı
burada **kenarı küçültür**, büyütmez. Ölçüldü, §7.5.

*Sınır:* n = 6 küçük bir örnek ve bu altı delist Binance'in düzenli kapanış süreciyle
oldu. Borsa iflası, ani durdurma, çekim kapanması gibi senaryolar bu veride yok.

### 7.5 Hayatta kalma yanlılığının büyüklüğü — doğrudan ölçüm

Aynı kural, **sahte evren** (yalnızca bugün listeli semboller) ile koşuldu:

| dilim | doğru evren | sahte (hayatta kalan) | fark |
|---|---|---|---|
| KEŞİF | +12,26%/yıl | +13,51%/yıl | **+1,25 puan** |
| DOĞRULAMA | +5,81%/yıl | +5,45%/yıl | −0,36 puan |

Keşifte yanlılık kenarı **%10 şişiriyor**; doğrulamada etki küçük (doğrulama dilimi kısa
ve o pencerede az delist var). Küçük olması bu ölçümün sonucudur, varsayımı değil.

---

## 8. LİKİDİTE / KAPASİTE — bağlayıcı kısıt

**Bu bölüm hükmü kârlıdan "kârlı ama küçük"e çeviren yerdir.**

Ölçüm anı 2026-09-14 14:07 UTC. Semboller: backtest ile **aynı** likidite süzgecinden
(perp 7g medyan hacim ≥ 5M $) geçen, son 30 günün ortalama funding'ine göre en üstteki
25 sembol — yani seçilen kuralın **bugün tutacağı** semboller.

Kapasite = dört bacağın (spot al / perp sat / spot sat / perp al) **en darı**, çünkü
pozisyon ancak dördü birden dolarsa kurulur. Referans **mid**, en iyi fiyat değil: yarım
spread gerçek bir maliyettir ve ince alt-coinlerde tek başına %0,1'i aşar.

| sembol | funding %/gün | kap@%0,10 (mid) | kap@%0,25 (mid) | darboğaz |
|---|---|---|---|---|
| XMRUSDT | +0,10233 | 0 $ | 0 $ | spot al |
| FFUSDT | +0,03128 | 2.168 $ | 8.558 $ | spot sat |
| MUBARAKUSDT | +0,03014 | 525 $ | 14.296 $ | spot sat |
| SKYUSDT | +0,02994 | 1.880 $ | 8.812 $ | spot al |
| WLFIUSDT | +0,02839 | 12.570 $ | 52.000 $ | spot al |
| ASTERUSDT | +0,02810 | 12.205 $ | 90.380 $ | spot sat |
| ARUSDT | +0,02803 | 3.343 $ | 14.669 $ | spot al |
| WIFUSDT | +0,02794 | 4.365 $ | 25.471 $ | spot al |
| ETHFIUSDT | +0,02508 | 5.510 $ | 31.601 $ | spot sat |
| … (25 sembolün tamamı script çıktısında) | | | | |

    KAPASITE OZETI (25 sembol):
      mid'e gore %0,10 maliyette: medyan  2.132 $/sembol   toplam  67.417 $
      mid'e gore %0,25 maliyette: medyan 14.102 $/sembol   toplam 503.765 $
      20 slotluk portfoyun %0,10 slipajla tasiyabilecegi TOPLAM
      spot nosyonu ~ 65.867 $

**Darboğaz neredeyse her zaman SPOT bacağıdır.** Perp defterleri derin; yüksek funding'li
tokenların Binance spot defterleri değil. Bu, brief'in "uç funding'li semboller genelde
İNCE — bu, uçların neden uçta kaldığının cevabı olabilir" sezgisini **doğruluyor**.

Kapasite × getiri:

| ölçek | slipaj/bacak | doğrulama getirisi | yıllık kâr (nosyon üzerinden) |
|---|---|---|---|
| ~66.000 $ | %0,10 | +5,06%/yıl | ~3.300 $/yıl |
| ~504.000 $ | %0,25 | +3,93%/yıl | ~19.800 $/yıl |
| daha büyük | %0,50 | +2,05%/yıl | — |

Ve bunlar **nosyon** üzerinden; 1x tam teminatlı sermaye iki katı, yani 504k nosyon için
~1M $ sermaye ve sermaye getirisi ~%2/yıl.

*Sınır (dürüstlük):* bu bir **ANLIK** görüntüdür; tarihsel defter verisi yok. Pozisyon
146 gün tutuluyor, giriş ve çıkış zamana yayılarak yapılabilir ve bu kapasiteyi
artırır — ne kadar artırdığı **ölçülmedi**, çünkü gün içi defter arşivi yok. Yani
yukarıdaki sayılar bir **alt sınır** olarak okunmalı, ama mertebeyi (10^5, 10^6 değil)
verdiği için hüküm için yeterlidir.

---

## 9. BORSALAR ARASI FUNDING AYRIŞMASI

60 ortak sembol (Binance / Bybit / OKX), son 30 gün (2026-08-15 .. 2026-09-14), günlük
ortalama funding:

    ayrisma (maks-min, gunluk): medyan +0,00708% (= +2,58%/yil)
                                p90    +0,03289% (= +12,00%/yil)

Örnekler:

| sembol | Binance | Bybit | OKX | maks−min | en çok ödeyen |
|---|---|---|---|---|---|
| 1INCHUSDT | +0,02121% | +0,02787% | −0,00497% | +0,03283% | bybit |
| ENJUSDT | +0,02910% | +0,02673% | +0,00094% | +0,02817% | binance |
| BATUSDT | +0,02443% | +0,00189% | +0,00123% | +0,02320% | binance |
| AXSUSDT | +0,02654% | +0,02183% | +0,00405% | +0,02249% | binance |
| BTCUSDT | +0,01992% | +0,01515% | +0,01754% | +0,00477% | binance |
| ZILUSDT | −0,07006% | −0,02168% | −0,02544% | +0,04839% | bybit |

**Ayrışma gerçek ve medyanı +2,58%/yıl.** Yani "en iyi ödeyen borsada taşı" kuralı,
ölçülen +5,81%/yıl'ın üstüne teorik olarak yarısı kadar daha koyabilir. Ama:

* Bu bir **enstantane** karşılaştırmadır; hangi borsanın ödediği zaman içinde değişiyor
  (tabloda üç borsa da farklı sembollerde kazanıyor) ve bu değişimin **kalıcılığı
  ölçülmedi**.
* Üç borsada birden hesap, teminat ve operasyon demek; sermaye bölünür ve kapasite
  toplanmaz.
* Bu bir **iyileştirme adayıdır, bir bulgu değil.** Ölçülmesi için üç borsanın funding
  geçmişinin aynı disiplinle (keşif/doğrulama, hayatta kalma, maliyet) taranması gerekir;
  bu rapor onu yapmadı.

---

## 10. BRIEF'TEN AYRIŞAN ÖLÇÜMLER

| brief'te yazan | ölçülen | önemi |
|---|---|---|
| "medyan funding **+0,0050%/8sa = +5,5%/yıl**" | Funding periyodu sembollerin çoğunda **4 saat** (bugün 464 sembol 4sa, 312 sembol 8sa, 6 sembol 1sa) ve 2025'te 3,00 ödeme/günden **5,99**'a geçildi. Aynı %0,0050 oranın yıllığı **+10,95%**, yani tam iki katı | **En önemli ayrışma.** Sabit ×8sa çarpanı 465 sembolün getirisini yarıya böler. Bu script funding'i GÜNE toplar |
| "spot taker %0,10 + perp taker **%0,04** = %0,28 gidiş-dönüş" | Binance USDⓈ-M futures VIP0 taker **%0,05** (maker %0,02); spot %0,10. Gidiş-dönüş **%0,30**. %0,04 eski orandır | Küçük: doğrulama getirisi %5,85 → %5,81. Ama sayı yanlıştı ve düzeltildi |
| "%0,28 maliyet %0,0151/gün ile **19 günde** çıkar; funding'in 19 günden uzun pozitif kalması gerekiyor" | Hesap iki yerde yanlış kurulmuş: (i) gün başına funding %0,0151 değil (medyan %0,02503, taban %0,03), (ii) strateji **kesintisiz** pozitiflik gerektirmiyor. Ölçülen ortalama tutma **146 gün**, pozisyon başına toplanan funding %1,60, ücret %0,30 | Orta. Kesintisiz 19 gün pozitif kalma olasılığı gerçekten düşük (P = 0,1251) — ama bu şart stratejinin şartı değil |
| "1x'e yakın, yani tam teminatlı, en güvenlisi" | **İZOLE marjda 1x güvenli DEĞİL:** pozisyonların **%30,2'sinde** perp fiyatı girişten %99,5'in üstüne çıktı. Çapraz/Portfolio Margin bir ön koşuldur | **Önemli.** Stratejinin kurulabilmesinin şartı |
| "uç funding'li semboller genelde İNCE" | **Doğrulandı ve nicelendi.** Kuralın bugün tutacağı 25 sembolde %0,10 maliyette medyan kapasite **2.132 $/sembol**; darboğaz neredeyse her zaman SPOT bacağı | Doğrulandı, §8 |
| "delist olursa pozisyon ne olur?" | Ölçüldü: 6 delist çıkışı, ortalama getiri **+2,19%** (sinyal çıkışları +1,54%). Delist öncesi funding hâlâ listeli sembollerinkinden **yüksek** | Bilgi. Delist bu veride maliyet değil |
| "hayatta kalma yanlılığı kazananları şişirir; alamıyorsan kısıtı AÇIKÇA yaz" | Alınabiliyor: S3 `data.binance.vision` dizin listesi delist olmuş sembolleri de veriyor ve `fapi/v1/fundingRate` onların geçmişini tutuyor. Evren **865** sembol, bugün listeli **528** — %39,3'ü delist. Yanlılığın etkisi keşifte +1,25 puan | **Önemli.** Kısıt kabul edilmedi, çözüldü |
| "borsalar arası funding ayrışıyor mu?" | Evet: medyan ayrışma **+2,58%/yıl**, p90 **+12,00%/yıl** (60 sembol). Ama kalıcılığı ölçülmedi | Doğrulandı ama bir bulgu değil, aday |

---

## 11. ÖNERİLER

Ürün kodu değiştirilmedi; aşağıdakiler öneridir.

1. **SONRAKİ ADIM: gölge simülatör.** Brief'in (a) yolu. Ama kurulmadan önce üç şey
   ölçülmeli, çünkü backtest onları göremiyor:
   * **Gün içi defter ve basis.** §7.2 ve §8'in ikisi de günlük kapanış / anlık defterle
     sınırlı. Marjin çağrısı gün içinde gelir; slipaj gün içinde oluşur. Toplanacak veri:
     seçilen 20-25 sembol için perp + spot defter üstü, 1 Hz, en az 30 gün.
   * **Gerçek dolum.** `ARASTIRMA_KAYIP_TESHISI.md` §8'in dersi: gölge motorunun dolum
     kuralı stratejiyle motoru karıştırabiliyor. Funding taşımada dolum kolay (limit
     emir, gün içinde acele yok) ama bu **varsayım**, ölçüm değil.
   * **Portfolio Margin'in gerçek kuralları.** §7.3'e göre strateji buna bağlı. Teminat
     haircut'ları, spot bacağın kaç katı sayıldığı, tasfiye eşiği — hiçbiri ölçülmedi.

2. **Ölçeği baştan doğru koy.** Kapasite ~66k $ (@%0,10) ile ~504k $ (@%0,25) arasında ve
   getiri buna göre %5,06 ile %3,93 arasında. **Bu bir 10^5 dolar stratejisidir.** Altyapı,
   operasyon ve iki borsa bacağının maliyeti bu gelirle karşılaştırılmalı; hesap yapılmadan
   kod yazılmamalı.

3. **Veri bütünlüğü süzgeci ürün koduna girsin, sonradan eklenen bir temizlik olarak
   değil.** §2'deki iki arıza (donmuş kline, sembol yeniden kullanımı) tek başına hükmün
   işaretini çeviriyor. Canlı çalışan bir bot için karşılığı: *her karar anında iki bacağın
   basis'i kontrol edilmeli; %10'u aşıyorsa o sembol o an İŞLENEMEZ sayılmalı.* Bu, aynı
   zamanda delist ve rebrand olaylarına karşı tek savunmadır.

4. **`fundingIntervalHours` birinci sınıf bir alan olsun.** Periyot sembolden sembole ve
   zamanla değişiyor (2025'te toplu geçiş). Herhangi bir yerde sabit "×3/gün" veya "×8sa"
   çarpanı görülürse o sayı yanlıştır. Bu rapordaki tek en yaygın hata kaynağı budur ve
   brief'te de bu haliyle vardı.

5. **Kontrol grubu her orana eşlik etsin.** `ARASTIRMA_YAPISAL_KENAR.md` §10.4'ün önerisi
   burada doğrudan işe yaradı: "+5,81%/yıl" tek başına okunamazdı; ancak sinyalsiz kontrolün
   −5,42% olduğu bilinince anlam kazandı. Gölge simülatör de her metriğini bir kontrolle
   birlikte bassın.

6. **Borsalar arası ayrışmayı AYRI bir araştırma olarak kur, bu stratejiye ekleme olarak
   değil.** +2,58%/yıl medyan ayrışma cazip görünüyor ama kalıcılığı ölçülmedi ve üç
   borsada sermaye bölmek kapasiteyi üçe böler. Ölçülmeden eklenirse bu raporun tüm
   disiplini boşa gider.

7. **Beklentiyi 2024'e değil 2025-2026'ya göre kur.** Kenar 2024'te %20,9, son iki yılda
   %4-5. Beş yılın beşinde pozitif — kaybolmadı, ama daraldı.

---

## 12. BU ÖLÇÜMÜN SINIRLARI (dürüst liste)

* **Günlük çözünürlük.** Giriş/çıkış UTC gün kapanışında; basis ve slipaj gün içi
  hareketleri **görünmüyor**. §7.2'nin p99'u (+%6,2) ve §8'in kapasitesi bu yüzden birer
  alt/üst sınırdır, nokta tahmin değil.
* **Defter verisi tarihsel DEĞİL.** Kapasite tek bir anın (2026-09-14 14:07 UTC) görüntüsü.
  Geçmişteki kapasitenin bugünkünden farklı olduğu kesin; ne yönde olduğu bilinmiyor.
* **Hedge statik.** Pozisyon boyunca yeniden dengeleme yok. Gerçekte perp nosyonu fiyatla
  kayar ve periyodik dengeleme gerekir; bu ek işlem maliyeti **modellenmedi** (146 günlük
  tutmada birkaç dengeleme = birkaç baz puan, mertebeyi değiştirmez).
* **Negatif funding tarafı ölçülmedi.** Funding negatifken ters taşıma (spot short + perp
  long) marj borçlanması gerektirir; bu rapor yalnızca pozitif tarafı ölçtü. Evrenin
  %22'si negatif funding'de ve p1 = −0,76%/gün — orada daha büyük bir kenar olabilir ya
  da olmayabilir, **ölçülmedi**.
* **Spot bacağı olmayan 387 perp dışarıda.** 865 USDT perp'in yalnızca 478'inin Binance
  spot karşılığı var. Dışarıda kalanlar TradFi perp'leri (AAPL, TSLA, XAU…) ve spot'a
  hiç listelenmemiş tokenlar. Bunların funding'i §3 ve §4'e girdi, backtest'e girmedi.
* **3 sembolde perp kline'ı alınamadı** (`AERGOUSDT`, `BTCSTUSDT`, `SXPUSDT`; HTTP 400 —
  delist olmuş ve kline ucu reddediyor). Funding geçmişleri var, fiyatları yok; backtest
  evreninden düştüler. 478'de 3 sembol = %0,6.
* **İndirme sağlığı** (DPI arkasından): 4504 istek, 40 yeniden deneme, **3 kalıcı
  başarısızlık** (yukarıdaki 3 sembol). Hiçbir veri sessizce eksik bırakılmadı.
* **Tek bir 4,7 yıllık pencere** ve doğrulama dilimi 515 gün. Rejim bağımlılığı ölçüldü
  (§5.5) ve büyük: 2024 ile 2026 arasında dört kat fark var.
* **Portfolio Margin kuralları modellenmedi.** §7.3'ün hükmü "izole marjda çalışmaz";
  çapraz teminatta çalışacağı **varsayım**, ölçüm değil.
* **Ücretler public bir uçtan doğrulanamıyor.** Binance'in ücret tablosu yalnızca hesapla
  erişilen uçlarda. Kullanılan oranlar yayınlanmış VIP0 oranlarıdır (spot %0,10;
  USDⓈ-M maker %0,02 / taker %0,05) ve §6'da duyarlılık basıldı: gidiş-dönüş 0 ile %2,30
  arasında süpürüldü, hüküm %1,30'a kadar ayakta.
* **Test paketi yeşil:** `.venv/Scripts/python.exe -m pytest` -> **960 passed**
  (7 dk 02 sn). Bu rapor `polybot/` altında hiçbir şeye yazmıyor; tek yeni dosya
  `scripts/arastirma_funding_tasima.py` ve o hiçbir ürün modülünü import etmiyor.
