# Tahmin gerektirmeyen YAPISAL kenar var mı? — arşivde arbitraj araması

Script: `scripts/arastirma_yapisal_kenar.py`
Koşum: `.venv/Scripts/python.exe scripts/arastirma_yapisal_kenar.py --data-dir <ARŞİV_KOPYASI> --work-dir <TEMP>` (~9 dk).
Arşiv kopyası: 2,1 GB `polybot.duckdb`, **salt okunur** açıldı; canlı arşive dokunulmadı, **ürün kodu değiştirilmedi**.
Kapsam: `2026-09-11T22:50:57+03` .. `2026-09-14T12:17:13+03` = **61,44 saat**, 3956 market, 2.087.128 market-saniye, 323.159.800 defter satırı, 1.410.095 işlem.
Test paketi: `.venv/Scripts/python.exe -m pytest` -> **925 passed, 2 failed**; iki başarısızlık
paralel bir ajanın yarım kalmış `proof_gate` değişikliğinden geliyor, ayrıntısı §9'da.

**Buradaki her sayı ölçülmüştür.** Brief'ten ayrıştığım yerlerde ölçtüğümü yazdım ve §8'de tek tek listeledim.

---

## HÜKÜM: (a) YAPISAL KENAR YOK

Arbitraj adayları **var** — ama bunların tamamı, birbirinden bağımsız beş ölçünün beşinde de
"gerçek fırsat" değil "bizim veri hattımızın ürettiği hayalet" imzası taşıyor. Saf piyasa
yapıcılık da ters seçime yeniliyor ve kaybı ölçülebilir.

Üç sayı:

1. **Fırsat oranı, defterin ne kadar bayat olduğunun fonksiyonu.** Çapraz olmayan, iki
   taraflı anlarda: görüntü o saniye yazılmışsa arbitraj oranı **%0,1909**; görüntü 3-10 sn
   eskiyse **%10,11**; 10-30 sn eskiyse **%26,22**; 90 sn'den eskiyse **%41,39**. Monoton.
   Fırsat piyasada değil, **ölçüm gecikmesinde** yaşıyor.
2. **En sıkı adaylar bile işlem görmüyor — kontrol grubunun ÜÇTE BİRİ kadar.** 1777 alım
   adayının yalnızca **33'ünde (%1,86)** sonraki 2 saniyede iki bacakta da o seviyeden
   işlem geçti. Aynı tazelik ve iki-taraflılık şartını sağlayan **fırsatsız** anlarda
   (kontrol, n = 17.607) bu oran **%6,96**. Riskisiz kâr sunduğu iddia edilen seviyeler,
   tam da kimsenin işlem yapmadığı seviyeler.
3. **Saf piyasa yapıcılık sonuca kadar hisse başına −0,00577 $ kaybediyor (t = −16,60).**
   35,0 milyon hisse, toplam **−40.833 $**. Sadece dokunmada basılan işlemlerle sınırlandığında
   **−0,00458 $/hisse (t = −9,22)**. Modellenmiş (ölçülmemiş) maker rebate'i en iyimser hâlde
   +0,00212 $/hisse; açığı **kapatmıyor**.

Sayıların gidişi:

| kademe | AL adayı | SAT adayı | en iyi seviye $ | tam derinlik $ | $/saat |
|---|---|---|---|---|---|
| ücret ÖNCESİ brüt pozitif | 12.327 | 12.571 | — | — | — |
| **ücret sonrası (ham)** | 7.496 | 7.352 | — | — | — |
| çapraz defter (`ask<=bid`) elendi | 6.262 | 6.089 | — | — | — |
| **+ iki bacak da o saniye yazılmış** | **1.777** | **1.802** | **6.709,64** | 38.567,85 | 109,2 / 627,7 |
| **+ işlemle teyitli (2 sn, iki bacak)** | **33** | **60** | **64,18** | 106,54 | **1,045 / 1,734** |

Yani "ham" okumanın vaat ettiği **saatte 628 dolar**, hayalet elemeleri uygulandığında
**saatte 1,73 dolara** düşüyor — ve o 1,73 dolar da bir üst sınırdır, bir kâr değil (§2.3).

---

## 0. YÖNTEM — ve neden bu ölçüm kolayca yanlış çıkabilirdi

### 0.1 `books` saniyede bir satır YAZMAZ

Brief "her 1 Hz anlık görüntüde" diyor; arşiv öyle çalışmıyor. Toplayıcı bir defteri
**yalnızca içeriği son arşivlenen görüntüden farklıysa** yazar
(`polybot/collector.py::sample_books_once`). Sonuç:

    323.159.800 defter satırı  ->  4.278.331 ayrı (token, ts) görüntüsü
                               ->  2.087.128 (market, ts) olayı

İki bacağı `ts` eşitliğiyle birleştiren bir sorgu, **bir bacağın değişip ötekinin
değişmediği anları** — yani fırsatın doğduğu anları — göremezdi. Bu yüzden birleştirme
**ASOF (ileri doldurmalı)**: her olay anında her bacağın o ana kadarki **son** görüntüsü
alınır ve o görüntünün **yaşı** (`ts − görüntü_ts`) ayrı bir sütun olarak taşınır.

Yaşı taşımak zorunlu, çünkü arşivde bir boşluk **dört ayrı şeye** işaret edebilir ve dördü
de aynı görünür (`polybot/store/schema.py`, `books` notu): defter gerçekten değişmedi /
bağlantı parçası öldü (90 sn'ye kadar) / abonelik yenilendi (ölçülmüş: ~10-11 sn, bütün
token'lar birden) / defter dondu. **Yaş sütunu olmadan bu ölçüm, arıza süresini fırsat
diye sayardı** — ve §6.1 tam olarak bunun ne kadar büyük olduğunu gösteriyor.

### 0.2 Kenar tanımı

    kenar_al  = 1 − (ask_up + ask_down) − 0,07·[ask_up·(1−ask_up) + ask_down·(1−ask_down)]
    kenar_sat = (bid_up + bid_down) − 1 − 0,07·[bid_up·(1−bid_up) + bid_down·(1−bid_down)]

Ücret `polybot/shadow/fees.py`'nin ölçülmüş kripto oranıdır (0,07) ve **iki bacak için AYRI**
hesaplanır — `p` her bacakta farklı. Script açılışta oranı ürün kodundan okuyup `assert` ile
karşılaştırıyor; ayrışırsa sessiz kalmıyor, patlıyor.

Bir bacağın ilgili tarafı **yoksa** o yön o anda **tanımsızdır** (NULL), sıfır değil: eksik
tarafı 0 ya da 1 varsaymak kenarı uydururdu. Fiyat ızgarası 0,001 olduğu için tek taraflı
defterlerin bir kısmı meşrudur (`calibration.quote_from_snapshot`), ama meşru olması onları
arbitraja uygun yapmaz.

**Ücretin etkisi ölçüldü:** brüt pozitif 12.327 alım anının **4.831'ini (%39,2)** ücret
siliyor; satışta 12.571'in **5.219'unu (%41,5)**. Yani ücret, kenarın yaklaşık %40'ının tek
başına katilidir — ama görüleceği gibi kalan %60 da gerçek değil.

### 0.3 KONTROL GRUBU — bu raporun tek en önemli yöntemsel kararı

Her hayalet testinin yanında, **adaylarla aynı süzgeçten geçmiş** (çapraz değil + iki bacak
da o saniye yazılmış + dört fiyatın dördü de mevcut) fakat **kenarı pozitif olmayan** 20.000
anlık bir kontrol grubu var.

Sebep `docs/LIVE_VERIFICATION_FAZ2.md` §9.3.1'de yazılı: bir iddia, paydayı kendi lehine
seçerek yanlış çıkmıştı ("113'ünün 113'ü"). Tek başına bir oran — "adayların %1,86'sında iki
bacakta da işlem geçti" — hiçbir şey söylemez. Ancak aynı şartlardaki fırsatsız anlarda bu
oranın **%6,96** olduğu bilinirse anlam kazanır, ve o zaman işaret **tersine** döner.

---

## 1. FIRSAT VAR MI, NE SIKLIKTA

| | AL | SAT |
|---|---|---|
| ölçülebilir market-saniye | 1.916.488 | 1.916.409 |
| brüt kenar > 0 | 12.327 | 12.571 |
| **ücret sonrası kenar > 0** | **7.496** | **7.352** |
| ayrı market | 1.346 | 1.323 |
| çapraz defter elendikten sonra | 6.262 (1.209 market) | 6.089 (1.173 market) |
| **+ iki bacak da o saniye yazılmış** | **1.777 (867 market)** | **1.802 (817 market)** |
| ayrı fırsat PENCERESİ (ardışık saniyeler tek sayılır) | 1.272 | 1.214 |

Sıkı aday kümesi toplam **3.579 market-saniye / 1.349 ayrı market**. Dört fiyatın da mevcut
olduğu ve aynı tazelik şartını sağlayan 1.849.581 anda arbitraj oranı **%0,1909** (§6.1).

AL ve SAT kümeleri **kesişmez** (cebirsel olarak: `ask > bid` ise her iki koşul birden
sağlanamaz); ikisinin sayılarının bu kadar yakın olması (7.496 / 7.352) bir kontrol değil,
simetrik bir arıza mekanizmasının ilk işaretidir.

---

## 2. FIRSAT NE KADAR BÜYÜK

### 2.1 En iyi seviye

| yön | n | market | kenar medyan | kenar p90 | kenar p99 | kenar max | boy medyan | boy p90 | toplam $ |
|---|---|---|---|---|---|---|---|---|---|
| AL | 1.777 | 867 | 0,0199 | 0,1097 | 0,4914 | **0,7770** | 12,0 | 85,0 | 3.148,31 |
| SAT | 1.802 | 817 | 0,0249 | 0,1205 | 0,3136 | **0,5827** | 12,4 | 88,0 | 3.561,33 |

**Bu tablo kendi hükmünü veriyor.** 78 sentlik riskisiz bir kenar, günde 40 milyon hisselik
işlem gören bir piyasada var olamaz. Medyan boyut **12 hisse**: medyan fırsat, medyan kenarla
**24 sent** kâr eder. Brief'in dediği gibi — bu bir iş değildir.

### 2.2 Dolarlar nerede duruyor, ve kaçı işlemle teyitli?

| yön | kenar kovası | n | $ | işlemle teyitli | teyitli $ |
|---|---|---|---|---|---|
| AL | >0,20 | 80 | 1.391,0 | **0** | 0,0 |
| AL | 0,05–0,20 | 366 | 1.064,1 | 4 | 7,7 |
| AL | 0,02–0,05 | 437 | 403,6 | 8 | 8,9 |
| AL | 0,005–0,02 | 691 | 275,8 | 16 | 10,2 |
| AL | ≤0,005 | 203 | 13,8 | 5 | 0,6 |
| SAT | >0,20 | 76 | 1.211,5 | **0** | 0,0 |
| SAT | 0,05–0,20 | 373 | 1.524,8 | 4 | 16,8 |
| SAT | 0,02–0,05 | 517 | 595,3 | 13 | 8,2 |
| SAT | 0,005–0,02 | 613 | 212,9 | 24 | 10,1 |
| SAT | ≤0,005 | 223 | 16,8 | 19 | 1,6 |

**Toplam 6.709,64 doların 2.602,5'i (%38,8) tek başına ">0,20" kovasında; o kovadaki 156
fırsatın SIFIRI işlemle teyitli.** Yirmi sentin üzerinde riskisiz bir kâr 156 kez ortaya
çıkıyor ve hiçbirinde iki bacakta da o fiyattan işlem geçmiyor. Bu tek satır, kalan tabloyu
da okumanın anahtarıdır: **dolarlar, en imkânsız kovada.**

### 2.3 Dürüst üst sınır

| | n | en iyi seviye $ | tam derinlik $ | $/saat |
|---|---|---|---|---|
| sıkı aday (hepsi) | 3.579 | 6.709,64 | 38.567,85 | 109,2 / 627,7 |
| **+ işlemle teyitli** | **93** | **64,18** | **106,54** | **1,045 / 1,734** |

93 fırsat / 61,44 saat = **saatte 1,5 fırsat, fırsat başına ortalama 0,69 dolar.** Ve bu bir
kâr tahmini DEĞİL, üst sınırdır: "teyitli" yalnızca *o seviyede birilerinin işlem yaptığını*
söyler; bizim iki bacakta da **ilk** olacağımızı, kuyruğu geçeceğimizi ya da iki emrin de
dolacağını söylemez.

---

## 3. DERİNLİK — en iyi seviyenin ötesi

Defterin tamamı yürütülerek, kenar pozitif kalırken alınabilecek toplam boyut hesaplandı
(iki bacak birlikte tüketilir; bağlayıcı olan her seviyede minimumdur).

| yön | teyitli | n | medyan hisse | p90 hisse | max hisse | toplam $ |
|---|---|---|---|---|---|---|
| AL | hayır | 1.744 | 34,0 | 283,2 | 4.593,2 | 20.521,99 |
| AL | **evet** | **33** | 26,7 | 195,0 | 547,7 | **47,48** |
| SAT | hayır | 1.742 | 30,4 | 330,0 | 7.444,0 | 18.045,86 |
| SAT | **evet** | **60** | 32,5 | 203,6 | 323,3 | **59,06** |

Derinlik, en iyi seviyenin kapasitesini yaklaşık **2,8 katına** çıkarıyor (medyan 34 hisse'e
karşı 12). Yani fırsat "gerçek olsaydı" kapasitesi en iyi seviyenin gösterdiğinden büyüktü.
Ama teyitli alt kümede toplam **106,54 dolar** — 61,44 saatte.

---

## 4. NE KADAR DAYANIYOR — yakalanabilir mi?

1 Hz örnekleme altında ölçülen süre bir **ALT SINIRDIR**: bir görüntüde parlayıp kaybolan
bir fırsat 1 ms de sürmüş olabilir, 999 ms de.

| yön / kademe | pencere | görüntü | **tek görüntülük** | süre medyan | süre p90 | süre max |
|---|---|---|---|---|---|---|
| AL / ham | 2.058 | 7.129 | 1.481 (%72,0) | 0,0 s | 6,03 s | 95,47 s |
| AL / çapraz elendi | 1.803 | 5.895 | 1.383 (%76,7) | 0,0 s | 5,02 s | 95,47 s |
| **AL / + taze** | **1.272** | **1.752** | **1.076 (%84,6)** | **0,0 s** | **1,01 s** | **17,09 s** |
| SAT / ham | 1.992 | 7.042 | 1.433 (%71,9) | 0,0 s | 8,02 s | 103,39 s |
| SAT / çapraz elendi | 1.736 | 5.779 | 1.337 (%77,0) | 0,0 s | 6,02 s | 103,39 s |
| **SAT / + taze** | **1.214** | **1.778** | **1.028 (%84,7)** | **0,0 s** | **1,01 s** | **18,11 s** |

Okuma: **tazelik şartı uygulandığında en uzun fırsat 95-103 saniyeden 17-18 saniyeye
düşüyor.** Uzun süren fırsatlar, tam da bayat defterlerin ürettiği fırsatlardı. Kalanların
**%85'i tek bir görüntüde parlayıp kayboluyor**.

**İki bacak da dolmak zorunda.** Tek bacak dolarsa elde çıplak bir pozisyon kalır ve bu
risksiz değildir — 5 dakikalık bir dijital opsiyonda çıplak bir bacağın varyansı, kovalanan
2 sentlik kenardan mertebe olarak büyüktür.

*Varsayım (açıkça varsayımdır, ölçülmemiştir):* Polymarket CLOB'a Türkiye'den tek yön
gecikme 100-200 ms (erişim DPI ile engelli ve GoodbyeDPI üzerinden sağlanıyor).
İki emrin gidiş-dönüşü **≥ 200-400 ms**. Buna, 1 Hz örneklemeyle fırsatı ortalama 500 ms
gecikmeyle öğrenmemiz eklenir. **Medyan fırsat süresi 0 saniye (tek görüntü) olduğuna göre,
yakalanabilirlik sorusunun cevabı gecikme varsayımına duyarlı bile değil.**

---

## 5. ZAMAN İÇİNDEKİ DAĞILIM

### 5.1 Arşivin başında yoğunlaşmıyor — ama iki saatte patlıyor

Brief'in 5. maddesi "başta yoğunlaşıyorsa şüphelen" diyordu (o dönem spot beslemesi
arızalıydı). **Ölçüm: yoğunlaşmıyor.** İlk 6 saatte saatte 13-58 aday, arşiv ortalaması
saatte ~58. Ama iki saat diğerlerinden ayrılıyor:

| saat (UTC) | aday |
|---|---|
| 2026-09-13 18:00 | **545** |
| 2026-09-12 19:00 | **459** |
| 2026-09-12 15:00 | 166 |
| 2026-09-12 20:00 | 156 |
| (tipik saat) | 10–60 |

Bu iki saatte defter beslemesi sağlıklı görünüyor (saatlik görüntü sayısı 67-73 bin, canlı
token 176 — bütün arşiv boyunca sabit) ve BTC oynaklığı en yüksek saatler bunlar **değil**.
Sebebi §6.6 veriyor: o saatlerin adayları **dört varlığa aynı anda** düşüyor.

*Spot beslemesi arızası bu ölçümü doğrudan etkilemez:* burada hiç spot fiyat kullanılmıyor,
yalnızca `books` ve `trades`. Yine de arşivin ilk bölümünün "temiz" çıkması, o arızanın
defter tarafına bulaşmadığının bir işareti.

### 5.2 Marketin ömrünün neresinde

| | aday (n = 3.579) | taban (aynı tazelikteki tüm anlar, n = 2.011.941) |
|---|---|---|
| açılıştan önce | **29 (%0,81)** | 451.089 (%22,4) |
| son 90 saniye | **729 (%20,4)** | 292.886 (%14,6) |
| `ts − range_start` medyan (5dk) | 145,0 s | 89,9 s |
| `ts − range_start` medyan (15dk) | 484,7 s | 365,7 s |

Adaylar **açılış öncesinde neredeyse hiç yok** (%0,81'e karşı %22,4) ve marketin **hızlandığı
son bölümde** fazladan var (%20,4'e karşı %14,6). Açılış öncesi defter sakin ve yavaş
değişiyor; son 90 saniye ise iki bacağın da saniyede birkaç kez yeniden fiyatlandığı bölüm.
Bu dağılım "arbitraj" hipoteziyle değil, **"iki defterin görüntüsü birbirine göre kayıyor"**
hipoteziyle uyumlu.

---

## 6. HAYALET BATARYASI — bu raporun omurgası

Brief'in zorunlu kıldığı iki testi (işlem teyidi, kalıcılık) koştum ve **dört test daha**
ekledim. Altısının altısı aynı yöne işaret ediyor.

### 6.1 Defter yaşı gradyanı — EN GÜÇLÜ TEK ÖLÇÜ

Çapraz olmayan, dört fiyatın da mevcut olduğu anlar; iki bacağın görüntü yaşının büyüğüne
göre:

| görüntü yaşı | n | AL | SAT | **arbitraj oranı** |
|---|---|---|---|---|
| 0 (o saniye yazıldı) | 1.849.581 | 1.752 | 1.778 | **%0,1909** |
| (0; 1] s | 1 | 0 | 0 | — |
| (1; 3] s | 29.372 | 285 | 253 | **%1,8317** |
| (3; 10] s | 10.546 | 560 | 506 | **%10,1081** |
| (10; 30] s | 14.723 | 2.032 | 1.828 | **%26,2175** |
| (30; 90] s | 6.016 | 937 | 950 | **%31,3664** |
| > 90 s | 1.916 | 329 | 464 | **%41,3883** |

**217 kat.** Bir görüntü 90 saniye bayatladığında "riskisiz kâr" gösterme olasılığı 217
katına çıkıyor. Piyasa bir fırsatı ancak bizim ölçüm gecikmemiz kadar açık bırakabiliyorsa,
o fırsat piyasada değil ölçümdedir.

Bu gradyan, §0.1'de sayılan dört boşluk sebebinin (ölü parça / abonelik yenilemesi / donmuş
defter / gerçekten değişmemiş defter) **hepsini birden** cezalandırıyor ve hiçbirini ayırt
etmesi gerekmiyor — gradyanın kendisi kanıt.

### 6.2 Çapraz defter (`ask ≤ bid`)

| yön | ham aday | çapraz defterli | oran |
|---|---|---|---|
| AL | 7.496 | 1.234 | %16,5 |
| SAT | 7.352 | 1.263 | %17,2 |

Bir defterde alışın satıştan yüksek olması mümkün değildir; `calibration.quote_from_snapshot`
bunu `BAD_BOOK_PRICE` sayar. Ham adayların **altıda biri** bu hâlde. Bunlar hayalet olduğu
kanıtlanmış adaylardır — ama dikkat: bu **eleme**, kalanların temiz olduğunu göstermez,
yalnızca arızanın bu veri setinde ölçülebilir büyüklükte olduğunu.

### 6.3 İşlem süpürme testi — aday vs KONTROL

Fırsat anından sonraki 2 saniyede, **iki bacakta da** o seviyeden ya da daha iyisinden işlem
geçti mi?

| grup | n | tek bacak (up) | tek bacak (down) | **İKİ BACAK** | oran |
|---|---|---|---|---|---|
| ADAY-AL | 1.777 | 465 | 381 | **33** | **%1,86** |
| KONTROL-AL | 17.607 | 3.081 | 2.968 | **1.225** | **%6,96** |
| ADAY-SAT | 1.802 | 511 | 489 | **60** | **%3,33** |
| KONTROL-SAT | 17.607 | 3.513 | 3.299 | **1.375** | **%7,81** |

**Adaylar, fırsatsız anlardan DAHA AZ süpürülüyor: alımda 3,7 kat, satışta 2,3 kat az.**
Beklenti tam tersiydi: risksiz bir kâr varsa piyasanın onu ortalamadan *daha hızlı* alması
gerekir.

Kırılım ayrıca mekanizmayı söylüyor: adaylarda **tek bacak** işlem oranı kontrolden YÜKSEK
(846/3554 = %23,8'e karşı 6049/35214 = %17,2), **iki bacak** oranı ise çok düşük. Yani fırsat anlarında bacaklardan
**biri hareketli, öteki ölü**. Bu, "iki defter aynı ana ait değil" demenin başka bir yoludur.

### 6.4 Önceki 2 saniyedeki mid hareketi

| grup | n | up bacağı (medyan / p90) | down bacağı (medyan / p90) |
|---|---|---|---|
| ADAY | 3.579 | **0,030 / 0,180** | **0,030 / 0,179** |
| KONTROL | 17.576 | **0,000 / 0,030** | **0,000 / 0,030** |

Aday anlarında her bacağın mid'i önceki 2 saniyede medyan **3 sent**, p90'da **18 sent**
hareket etmiş. Kontrolde medyan **0 sent**, p90 **3 sent**. Yani **her aday, en az bir bacağın
sıçradığı bir anın içinde doğuyor.** Bu ölçü kenarın kendisinden bağımsızdır (geçmişe bakar)
ve mekanizmayı adlandırır: iki defterin görüntüsü, hızlı hareket sırasında birbirine göre
kayıyor.

### 6.5 Çift mid toplamı — ve burada kendimi yakaladığım yer

Yapısal olarak `mid_up + mid_down = 1` olmalıdır.

| grup | n | ortalama toplam | ortalama \|sapma\| |
|---|---|---|---|
| ADAY | 3.579 | 0,99711 | **0,0920** |
| KONTROL | 17.607 | 1,00001 | **0,000469** |

**UYARI — bu tablo iki yarısıyla iki farklı şey söyler ve yalnızca biri kanıttır.**
Adayın sapması kenarın kendisiyle **cebirsel olarak bağlıdır**:
`toplam − 1 = (brüt_sat − brüt_al)/2`, yani bir alım adayı için sapma **zorunlu olarak**
kenarın yarısı kadardır. Adayın 0,0920'sini "bağımsız bir hayalet kanıtı" diye sunmak,
tam olarak `LIVE_VERIFICATION_FAZ2.md` §9.3.1'deki hatanın bu rapordaki hâli olurdu:
kendi lehine seçilmiş bir istatistik.

**Bağımsız olan KONTROL satırıdır:** piyasa, arbitraj göstermediği anlarda tamamlayıcılık
kısıtını **0,047 sent** hassasiyetle tutuyor. Bu, bu marketlerde tamamlayıcı fiyatlamanın
ne kadar sıkı olduğunun ölçüsüdür — ve 9 sentlik bir sapmanın "piyasanın bıraktığı bir
boşluk" olamayacağının çerçevesidir.

### 6.6 Varlıklar arası eş zamanlılık — bağımsız ve kesin

btc, eth, sol ve xrp ayrı piyasalardır. Aynı saniyede ikisinde birden gerçek bir arbitraj
doğması için iki bağımsız olayın çakışması gerekir.

| aynı saniyede kaç varlık | saniye | aday |
|---|---|---|
| 1 | 1.989 | 2.097 |
| 2 | 447 | 969 |
| 3 | 123 | 389 |
| **4 (hepsi)** | **27** | **124** |

**597 saniyede (2.586'nın %23,1'i) en az iki varlık aynı anda "arbitraj" gösteriyor; bu
saniyeler adayların %41,4'ünü taşıyor.** Bağımsızlık altında beklenen iki-varlıklı saniye
sayısı, aynı veriden hesaplandığında **18,08**. Gözlenen / beklenen = **33 kat.**

27 saniyede **dört varlığın dördü birden** riskisiz kâr sunuyor. Dört ayrı kripto piyasasının
aynı saniyede birden aynı yapısal kusuru göstermesinin piyasa açıklaması yoktur; **tek bir
besleme olayının** açıklaması vardır (abonelik yenilemesi bütün token'ları birden düşürür —
`_restart_clob`/`reset_books`, ölçülmüş: 100,9 dakikada 42 yenileme, 10-11 saniyelik
boşluklar). §5.1'in iki tepe saati de tam olarak böyle: `btc/eth/sol/xrp-updown-5m-1789324200`
dördü birden.

---

## 7. EK SORU — SAF PİYASA YAPICILIK

Hiçbir tahmin yapmadan iki taraflı kote edip spread toplamak kârlı mı?

### 7.1 Spread

Taze, iki taraflı, çapraz olmayan görüntülerde bacak başına `ask − bid` (n = 3.700.639):

| p10 | p25 | **medyan** | p75 | p90 | p99 | ortalama |
|---|---|---|---|---|---|---|
| 0,010 | 0,010 | **0,010** | 0,020 | **0,030** | 0,110 | 0,0179 |

Yarım spread **0,0071 $/hisse**. *Ücret maker için TAM SIFIR* (`fees.maker_fee`), yani
"ücretler düşüldükten sonra spread'in ne kadarı kalıyor?" sorusunun cevabı: **tamamı.**
Piyasa yapıcının düşmanı ücret değil, ters seçimdir.

### 7.2 Ters seçim — mid'e göre (kısa ufuk)

Her işlem, o andaki geçerli deftere göre sınıflandırıldı (fiyat mid'in üstündeyse taker
kaldırdı = biz sattık; altındaysa taker vurdu = biz aldık). `trades.side` kolonu **bilerek
kullanılmadı**: arşivde 1.279.550 "BUY" / 130.545 "SELL" var, yani alan taker yönünü değil
emrin hangi token üzerinden girildiğini taşıyor (YES satmak = NO almak).

| N | n | maker PnL $/hisse | s.h. | t | toplam $ | yarım spread |
|---|---|---|---|---|---|---|
| 5 sn | 1.305.392 | **+0,000472** | 0,0000634 | +7,45 | 44.694 | 0,00711 |
| 15 sn | 1.229.383 | +0,000257 | 0,000113 | +2,28 | 73.706 | 0,00684 |
| 30 sn | 1.126.667 | +0,000290 | 0,000157 | +1,85 | 90.979 | 0,00655 |

**Okuma:** 5 saniye sonraki mid'e göre maker hisse başına 0,047 sent kazanıyor — yarım
spread'in **%6,6'sı**. Ters seçim yarım spread'in **%93,4'ünü** yiyor. Ve bu sayı, aşağıdaki
asıl ölçüye göre hâlâ fazla iyimser.

### 7.3 ASIL ÖLÇÜ — sonuca kadar

Bu marketler 0 ya da 1'de kapanıyor. "30 saniye sonraki mid" bir ara değerlemedir; asıl PnL
kapanışta belli olur.

| örnek | n | hisse | **PnL $/hisse** | s.h. | t | toplam $ |
|---|---|---|---|---|---|---|
| tüm işlemler | 1.325.939 | 35,0 M | **−0,005771** | 0,000348 | **−16,60** | **−40.833** |
| 5dk | 1.043.737 | 26,1 M | **−0,007184** | 0,000382 | −18,80 | −55.565 |
| 15dk | 282.202 | 8,9 M | −0,000546 | 0,000819 | −0,67 | +14.731 |
| **yalnızca dokunmada basılanlar** | **594.401** | **14,7 M** | **−0,004578** | 0,000496 | **−9,22** | **−19.145** |

**Piyasanın TAMAMINDA pasif taraf olsaydık 61,44 saatte 40.833 dolar kaybederdik.** Kayıp
5 dakikalık markette yoğun (−0,0072 $/hisse, t = −18,8); 15 dakikalıkta gürültünün içinde
(t = −0,67) — bu, `ARASTIRMA_KAYIP_TESHISI.md`'deki ufuk asimetrisinin aynısı ve iki
bağımsız ölçümün aynı yöne işaret etmesi.

Mid'e göre **+0,00047** ile sonuca göre **−0,00577** arasındaki fark, ters seçimin
**30 saniyede henüz fiyata girmemiş** olmasıdır. Kısa ufuklu mark-to-mid, bu marketlerde
piyasa yapıcılığı mertebe olarak **on kat fazla iyi** gösteriyor (+0,00047 vs −0,00577).

### 7.4 Rebate — modellenmiş, ölçülmemiş

`fees.maker_rebate` toplanan taker ücretlerinin %20'sini maker'a döndürüyor. Ölçülen taker
ücreti hacmi 378.981 $; **tek maker biz olsaydık** rebate 75.796 $ = **0,00212 $/hisse**.

Bu sayı **ölçülmedi, modellendi** (modülün kendi docstring'i `trades.fee_rate_bps`'i
"anlamı doğrulanmadı" diye kullanmıyor; rebate oranı da aynı kategoride). Üstelik "tek maker
biz olsaydık" varsayımı gerçekçi değil — rebate bütün maker'lara pay edilir. **En iyimser
hâliyle bile** 0,00212, dokunmadaki −0,00458'i kapatmıyor: net **−0,00246 $/hisse**.

**Hüküm (ek soru):** saf piyasa yapıcılık bu veri setinde kârlı DEĞİL. Ayrı bir tez olarak
kurulacak bir umut vaat etmiyor. `ARASTIRMA_KAYIP_TESHISI.md` §8'deki −0,045 $/hisse
(bilgilendirilmiş kotasyonlar, t = −1,59) ile buradaki −0,0046 (saf, dokunmada, t = −9,22)
aynı yönde ve bu rapordaki ölçüm **çok daha büyük örnekle** anlamlı.

---

## 8. BRIEF'TEN AYRIŞAN ÖLÇÜMLER

| brief'te yazan | ölçülen | önemi |
|---|---|---|
| "her 1 Hz anlık görüntüde" | `books` saniyede bir satır YAZMAZ; yalnızca defter değişince yazar. 323 M satır → 4,28 M ayrı (token, ts) görüntüsü | **Önemli.** `ts` eşitliğiyle birleştiren bir sorgu fırsatın doğduğu anları göremezdi; ASOF + yaş sütunu zorunlu (§0.1) |
| "kabul edilen çift taraflı spread medyanı 0,010, p90 **0,060**, max 0,190" | Medyan **0,010 DOĞRU**; ama p90 **0,030**, p99 0,110 | Orta. Payda farklı: kapının p90'ı 779 marketin **karar anındaki** görüntülerinden, benimki 3,7 M bacak-görüntüsünden. İkisi aynı sayı değil ve aynı cümlede kullanılmamalı |
| §5: "fırsatlar arşivin **başında** yoğunlaşıyorsa şüphelen" | Başta yoğunlaşmıyor (ilk 6 saat saatte 13-58, ortalama ~58). Ama **iki saatte** patlıyor (545 ve 459) ve o saatlerde **dört varlık birden** | Önemli. Uyarının **mantığı** doğruydu, **zamanı** yanlıştı. Şüphenin doğru testi "arşivin başı" değil, "varlıklar arası eş zamanlılık" (§6.6) |
| "işlem teyidi … defter iddia ediyor ama kimse o fiyattan işlem yapmıyorsa şüphelen" | Doğru ve ölçüldü — **ama tek başına okunamaz.** Adaylarda %1,86, KONTROL grubunda %6,96 | **Önemli.** Kontrol grubu olmadan "%1,86 düşük mü?" sorusunun cevabı yoktu. Payda seçimi hatası bu projede daha önce yapıldı (`LIVE_VERIFICATION_FAZ2.md` §9.3.1) |
| "`bid_up + bid_down − ücret > 1` → İKİSİNİ DE SAT" | Formül doğru, ama mekanik eksik: iki bacağı satabilmek için önce **1 dolara tam takım basmak** gerekir. Kenar aynı, sermaye gereksinimi farklı | Küçük. Ölçüm etkilenmedi (kenar per-hisse ölçülüyor) |
| ücret modeli iki bacak için ayrı | Uygulandı. **Ölçülen etkisi:** brüt pozitif anların %39,2'sini (AL) / %41,5'ini (SAT) ücret siliyor | Doğrulandı ve nicelendi |
| "0,001 altında ve 0,999 üstünde geçerli fiyat YOK — tek taraflı defterlerin bir kısmı bu yüzden meşrudur" | Doğru; ama arbitraj için ilgisiz: bir bacağın satış tarafı yoksa o anda ALIM arbitrajı **tanımsızdır** (NULL), sıfır değil | Küçük ama koda girdi |
| gölge motoru karamsar; "dolum olmadı ≠ fırsat yoktu" | Bu rapor gölge motorunu **hiç kullanmadı** — arbitraj testi motordan bağımsız, doğrudan defter/işlem üzerinden | Bilgi. Motorun karamsarlığı bu ölçümü etkilemiyor |

---

## 9. DOĞRULAMA

    .venv/Scripts/python.exe -m pytest
        ->  925 passed, 2 failed (6 dk 20 sn)
    .venv/Scripts/python.exe scripts/arastirma_yapisal_kenar.py \
        --data-dir <ARŞİV_KOPYASI> --work-dir <TEMP>

**Iki basarisizlik bu rapora ait DEGIL - ama bunu iddia degil, gerekce olarak yaziyorum.**
Basarisiz olanlar `tests/research/test_proof_gate.py::test_no_numeric_module_constant_escapes_BOTH_lists`
ve `::test_the_stamp_scope_exemption_list_cannot_rot`. Kosum aninda calisma agacinda paralel
bir ajan `polybot/research/proof_gate.py` (+265 satir) ve `tests/research/test_proof_gate.py`
(+126 satir) uzerinde **yarim kalmis bir degisiklik** tasiyordu (`git diff --stat`); toplam
test sayisi da taban 922'den 927'ye cikmis. Iki test yalnizca
`polybot.research.proof_gate._THRESHOLD_MODULES`'un adlandirdigi modulleri tarar; bu raporun
tek yeni kod dosyasi `scripts/arastirma_yapisal_kenar.py` o listede degil ve `polybot`
altinda hicbir seye yazmiyor. **Kesin ayrim, paralel degisiklik bittikten sonra temiz bir
agacta kosulacak `pytest` ile yapilir.**

Ürün kodu değiştirilmedi; `polybot/research/proof_gate.py` ve `polybot/shadow/engine.py`
dosyalarına dokunulmadı. Script arşivi **salt okunur** açar ve ara tablolarını ayrı bir
DuckDB dosyasına yazar.

Script açılışta `polybot.shadow.fees`'ten `FEE_RATES["crypto"]` ve
`MAKER_REBATE_RATES["crypto"]` okuyup kendi sabitleriyle `assert` eder: oranlar ayrışırsa
rapordaki her kenar sessizce yeniden fiyatlanmış olurdu.

---

## 10. ÖNERİLER

Aşağıdakiler öneridir; hiçbiri uygulanmadı.

1. **Arbitraj tezini kapat.** Emir verme kodu yazma. Ölçülen dürüst üst sınır 61,44 saatte
   **106,54 dolar** (saatte 1,73 $), ve o da bir üst sınır: iki bacakta da ilk olma, kuyruk
   sırası ve tek-bacak riski hesaba katılmadı. Altyapı, gecikme ve operasyon maliyeti bunun
   mertebelerce üstünde.

2. **"Defter yaşı" birinci sınıf bir alan olsun.** Bu raporun en güçlü sayısı
   (%0,19 → %41,39) yalnızca yaşı açıkça taşıdığımız için çıktı. Defteri okuyan **her**
   analiz yüzeyi — `proof_gate` teşhis satırları, pano, gölge motoru — kullandığı görüntünün
   yaşını **basmalı**. Şu an `_book_top` yaşı biliyor ama dışarıya vermiyor; "taze defter"
   ile "30 saniyelik defter" aynı sayıya çöküyor ve insanın gördüğü sürüm sakin olanı.

3. **Varlıklar arası eş zamanlılık, besleme sağlığı için kalıcı bir alarm olsun.**
   btc/eth/sol/xrp'nin aynı saniyede aynı anomaliyi göstermesinin piyasa açıklaması yok.
   Bu ölçü (§6.6) `_restart_clob` boşluklarını, ölü parçaları ve donmuş defterleri **tek bir
   sayıyla** yakalıyor ve bunu arşivde hiçbir iz bırakmadıkları hâlde yapıyor. 33 kat, tesadüf
   eşiğinin çok üstünde.

4. **Her orana bir kontrol grubu.** Bu rapordaki hiçbir tekil oran tek başına bir şey
   söylemiyordu; hepsi ancak aynı süzgeçten geçmiş fırsatsız anlarla yan yana anlam kazandı.
   `proof_gate`'in teşhis satırları da aynı disiplinden geçmeli: "dolum oranı 0,000" bir
   kontrol grubu olmadan iki bambaşka gerçeği aynı gösteriyor.

5. **Saf MM'i ayrı bir tez olarak KURMA.** Ölçüldü ve kaybediyor: −0,00458 $/hisse
   (dokunmada, t = −9,22), −0,00577 (tümü, t = −16,60). Modellenmiş rebate en iyimser hâlde
   açığın yarısını kapatıyor. Eğer bu yön yine de araştırılacaksa, **önce rebate ölçülmeli**
   (`trades.fee_rate_bps`'in anlamı doğrulanmalı) — çünkü tezin tamamı o ölçülmemiş sayının
   üstünde duruyor ve şu hâliyle yetmiyor.

6. **15dk ile 5dk'yı ayrı ölç.** Saf MM kaybı 5dk'da −0,00718 (t = −18,8), 15dk'da −0,00055
   (t = −0,67). İkisini tek sayıda toplamak, 5dk'nın hacmi üç katı olduğu için 15dk'yı
   görünmez kılar. Bu, `ARASTIRMA_KAYIP_TESHISI.md` §11.2'nin söylediğinin bu bölümdeki hâli.

---

## 11. BU ÖLÇÜMÜN SINIRLARI (dürüst liste)

- **Tek bir 61,44 saatlik pencere**, tek rejim (2026-09-11 .. 2026-09-14). İki tepe saati
  (§5.1) örneğin %28'ini taşıyor; daha uzun veri bu oynaklığı azaltırdı.
- **1 Hz örnekleme bir ALT SINIRDIR.** Örneklemeler arasında doğup ölen bir fırsatı bu veri
  hiç göremez. Bu, hükmü **hayaletler lehine değil aleyhine** eğer: göremediğimiz fırsatlar
  daha da kısa ömürlüdür.
- **"İşlemle teyitli" bir dolum kanıtı DEĞİLDİR.** Yalnızca o seviyede birilerinin işlem
  yaptığını söyler; kuyruk sırası, iptal ve yeniden kotasyon modellenmedi.
- **Gecikme varsayımdır** (100-200 ms tek yön), ölçülmedi. §4'teki hüküm bu varsayıma duyarlı
  değil, ama bir emir gönderme kararı verilecekse ölçülmeli.
- **Maker rebate modellenmiş, ölçülmemiş** (§7.4). §7'nin hükmü rebate'in en iyimser
  değerinde bile ayakta, ama bu sayı bir ölçüm değil.
- **Ters seçim ölçümünde biz piyasada yokuz.** Kotasyonumuz spread'i daraltır ve akışın
  bileşimini değiştirir; ölçülen −0,00458, *mevcut* maker'ların kaderidir, bizimkinin
  tahmini değil.
- **Aynı marketin iki bacağı dışındaki tamamlayıcılıklar sınanmadı** (örneğin aynı varlığın
  5dk ve 15dk marketleri arasındaki ilişki). Brief bunu sormuyordu; ayrı bir sorudur ve
  tahmin gerektirir — yani "yapısal kenar" başlığına girmez.
