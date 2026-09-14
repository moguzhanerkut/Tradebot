# Model piyasaya NEREDE kaybediyor? — kenar yok mu, yoksa yakalayamıyor muyuz?

Script: `scripts/arastirma_kayip_teshisi.py`
Koşum: `.venv/Scripts/python.exe scripts/arastirma_kayip_teshisi.py --data-dir <ARŞİV_KOPYASI>` (~5 dk).
Arşiv kopyası: kapı koşumuyla aynı an alınmış 2,1 GB `polybot.duckdb`; **canlı arşive dokunulmadı**,
ürün kodu **değiştirilmedi**. `now = 2026-09-14T09:18:48Z` (kopyanın dosya zamanı).
Mevcut paket yeşil: **922 passed** (`.venv/Scripts/python.exe -m pytest`, 6 dk 12 sn).

**Buradaki her sayı ölçülmüştür.** Ölçtüğüm, brief'te yazılandan ayrıştığı yerde ölçtüğümü yazdım
ve §10'da tek tek listeledim.

---

## HÜKÜM: (a) KENAR YOK — ve kanıt kapının elindekinden çok daha güçlü

Üç sayı:

1. **32 önceden yazılmış kovadan yalnızca 1'i** keşifte kazanıp doğrulamada tuttu.
   Şansa beklenen: **8**. Yani "modelin kazandığı alt küme" sayısı, tesadüfün üreteceğinin
   **sekizde biri**. Hayatta kalan tek kova (σ-Q3) için bile etki (−0,00179) standart hatasının
   (0,00463) **altında** — yani brief'in 4. kuralına göre bulgu DEĞİL.
2. **5 dakikalık ufukta model piyasaya n = 2519 markette 0,00946 Brier ile kaybediyor,
   t = +5,66.** Kapı bu ufku saymıyor (`wrong_horizon`). 15dk'daki 0,00184'lük kayıp
   gürültünün içinde (t = +0,61); 5dk'daki kayıp değil. Yani soru artık "ölçemedik" değil:
   **model ölçülebilir biçimde piyasadan kötü.**
3. **Harmanlamanın örnek dışı optimal ağırlığı sıfıra yakın.** 5dk'da keşifte seçilen
   w\* = 0,00 (yani saf piyasa); 15dk'da keşif w\* = 0,50 seçiyor ve doğrulamada
   **+0,00111 kötüleştiriyor**. Doğrulamanın kendi optimali w = 0,05. Model, piyasanın
   üstüne koyacak bağımsız bilgi taşımıyor.

**Ama kayıp YAYGIN DEĞİL, KUYRUKTA YOĞUN** — ve bu, hükmü değiştirmiyor, sebebini açıklıyor:
model marketlerin **%73,3'ünde piyasayı yeniyor** (medyan eşleşmiş fark −0,000225), fakat
**en kötü %5 (39 market) kayıp kütlesinin %74,7'sini taşıyor.** Bu, aşırı eminliğin imzasıdır ve
kapının kendi ölçüsü doğruluyor: güven − doğruluk tüm örnekte **+0,0206 (t = +1,92)**,
keşif diliminde **+0,0296 (t = +2,17)**. Brief'in "kusursuz kalibre" dediği +0,0000 yalnızca
son %30'luk dilimin sayısıdır.

Kuyruğu düzeltmeyi denedim ve **TUTMADI**: σ'yı ölçekleyip modeli çekingenleştirmek
(p = Φ(z/s)) keşifte s\* = 1,25 seçiyor, kazancı −0,00069 (t = −0,18, gürültü) ve doğrulamada
**+0,00578 kaybediyor**. 5dk'da hiçbir ölçek yardım etmiyor (s\* = 1,00; her ölçekte kaybediyor).

**Bir de kapının bilemediği bir şey:** brief'in "tezin kalbi" dediği 3. eksen —
karar anının TWAP penceresine uzaklığı — **arşivde YOK.** 3956 marketin tamamında
`twap_window_s = 60` ve karar anı her zaman `range_end − 90 s`. Yani ölçülen örnekte
`d`/`c` değişkeni **tek değerli**; kübik çöküş asimetrisi hiçbir zaman VARYE ETTİRİLMEDİ.
Onu ölçmek için süpürüm gerekti; süpürdüm (§3) — model hiçbir `c` değerinde kazanmıyor.

---

## 1. ÖNCEDEN YAZILMIŞ DİLİM PLANI

Aşağıdaki eksenler ve kova sınırları, tek bir sayıya bakılmadan önce
`scripts/arastirma_kayip_teshisi.py` içine sabit olarak yazıldı (`MONEYNESS_EDGES`,
`BOOK_AGE_EDGES`, `SPREAD_EDGES`, `SIGMA_SCALES`, `LEAD_SWEEP_S`, `ASSETS`). Sonradan
hiçbir sınır oynatılmadı.

| # | Eksen | Kovalar |
|---|---|---|
| 1 | Ufuk | 5dk (`horizon_s=300`), 15dk (`horizon_s=900`) |
| 2 | Varlık | btc, eth, sol, xrp |
| 3 | Karar anının pencereye uzaklığı | önce ARŞİVDEKİ dağılım ölçülür; değişken değilse `decision_lead_s` süpürümü: 30 / 60 / 120 / 240 / 480 s |
| 4 | Moneyness \|p_model − 0,5\| | [0; 0,05) [0,05; 0,15) [0,15; 0,30) [0,30; 0,50] |
| 5 | Volatilite rejimi (σ) | **yalnızca keşif diliminden** hesaplanan çeyreklikler; sınırlar doğrulamaya AYNEN taşınır |
| 6a | Defter tarafı | two_sided / bid_only / ask_only |
| 6b | Defter yaşı | [0;1) [1;5) [5;30] s |
| 6c | Spread (ask − bid) | ≤0,01 / (0,01; 0,03] / (0,03; 0,10] / >0,10 |
| + | Harmanlama | w ∈ {0; 0,05; …; 1,00}, w\* keşiften |
| + | σ ölçeği (eklenen eksen) | s ∈ {0,8; 0,9; 1,0; 1,1; 1,25; 1,5; 1,75; 2,0; 2,5; 3,0}, s\* keşiften |

**Örnek dışı kural.** Gözlemler `decided_at`'e göre sıralanır; ilk **%70 KEŞİF**, son **%30
DOĞRULAMA**. 15dk'da keşif 2026-09-11T20:13Z .. 2026-09-13T16:13Z (n = 545), doğrulama
2026-09-13T16:13Z .. 2026-09-14T08:13Z (n = 234).

**Etki büyüklüğü ve standart hata.** Her kova için **eşleşmiş** fark ölçülür:

    d_i = (p_model,i − y_i)^2 − (p_piyasa,i − y_i)^2      (pozitif = model KAYBEDİYOR)
    etki = ort(d),   s.h. = ss(d)/sqrt(n),   t = etki / s.h.

İki Brier'i ayrı ayrı standart hatalandırmak, aynı marketlerde ölçüldükleri için korelasyonu
yok sayar ve hatayı şişirirdi.

**Eklenen eksenler (brief'te yoktu, eklendiği burada yazılı):** σ ölçek süpürümü (§6),
kaybın yoğunluk dağılımı (§5), konvansiyon × yarı ömür ızgarası (§10.1).

---

## 2. TABAN — kapının sayıları yeniden üretildi

| | n | model | piyasa | eşleşmiş fark | s.h. | t |
|---|---|---|---|---|---|---|
| 15dk TÜM | 779 | 0,09030 | 0,08846 | **+0,00184** | 0,00303 | +0,61 |
| 15dk KEŞİF | 545 | 0,10179 | 0,10140 | +0,00038 | 0,00393 | +0,10 |
| 15dk DOĞRULAMA | 234 | 0,06356 | 0,05833 | +0,00523 | 0,00429 | +1,22 |

Kapının teşhis satırları da birebir çıktı:

| kova | n | piyasa | model |
|---|---|---|---|
| çift taraflı taze | **629** | **0,10767** | **0,10881** |
| çift taraflı bayat | 72 | 0,01654 | 0,02645 |
| tek taraflı taze | 69 | 0,0 | 0,0 |
| tek taraflı bayat | 9 | 0,0 | 0,0 |

Defter yaşı medyanı 0,62 s; ileriye dönük σ oranı medyanı **1,196** (n = 760, p25 = 0,874,
p75 = 1,740). Düşen marketler: `one_sided_book` 65, `no_resolution` 16, `stale_book` 5.

**779 gözlemin tamamı aynı; yani bu rapordaki her dilim kapının ölçtüğü örneğin ta kendisi.**

### 2.1 Karşılaştırmanın kendisi tek sayıyla özetlenemiyor (brief, eksen 6)

Piyasa Brier'i kovaya göre 0,0 ile 0,10767 arasında değişiyor. Sebep basit ve ölçüldü:
**tek taraflı defterli 78 marketin hepsinde hem model hem piyasa TAM 0,0000 üretiyor** —
sonucu belli marketler, ikisi de biliyor. Bu 78 market toplam örneğin %10'u ve
**her ikisinin de Brier'ini eşit miktarda aşağı çekiyor**; eşleşmiş farka katkıları TAM SIFIR
(kayıp kütlesi two_sided altkümesinde de aynen 13,6754). Yani:

- Tek sayılık "0,09030 vs 0,08846" karşılaştırması **çarpık değil** (fark eşleşmiş ölçülüyor),
- ama **seviyesi yanıltıcı**: gerçek yarışma 701 two_sided markette 0,10035 vs 0,09831.

---

## 3. EKSEN 3 — tezin kalbi: karar anının pencereye uzaklığı

### 3.1 Bu eksen arşivde YOK

    twap_window_s degerleri : [60]
    range_end - karar ani   : [90.0] saniye

3956 marketin (996 adet 15dk + 2960 adet 5dk) **tamamında** TWAP penceresi 60 saniye ve
`decided_at = range_end − (60 + 30)`. Yani `c` (pencere açılmasına kalan süre) örnekte
**tek değerli: 30 s**, τ = c + W/3 = 50 s. Kübik çöküş asimetrisi 779 gözlemin hiçbirinde
varye ettirilmedi — **kapı, tezin taşıyıcı özelliğini hiç sınamadı.**

### 3.2 Süpürüm: model pencereye uzaklaştıkça DAHA ÇOK kaybediyor

Her `c` için defter ve tick'ler O ANDAN okunur; model ve piyasa AYNI anda ölçülür.

| c (s) | τ (s) | kapsama | n | model | piyasa | fark | s.h. | t |
|---|---|---|---|---|---|---|---|---|
| 30 | 50 | 0,792 | 779 | 0,09030 | 0,08846 | +0,00184 | 0,00303 | +0,61 |
| 60 | 80 | 0,808 | 795 | 0,10508 | 0,10352 | +0,00156 | 0,00309 | +0,51 |
| 120 | 140 | 0,826 | 813 | 0,11609 | 0,10977 | **+0,00632** | 0,00268 | **+2,36** |
| 240 | 260 | 0,846 | 832 | 0,13720 | 0,13350 | +0,00371 | 0,00267 | +1,39 |
| 480 | 500 | 0,862 | 848 | 0,18133 | 0,17728 | +0,00405 | 0,00229 | +1,77 |

Doğrulama dilimi her `c` için ayrıca ölçüldü ve **beş değerin beşinde de pozitif**
(+0,00523 / +0,00845 / +0,00582 / +0,00300 / +0,00864). Keşif diliminde yalnızca c = 60'ta
küçük bir negatif var (−0,00140, t = −0,36) ve doğrulamada **tutmuyor** (+0,00845).

**Sonuç:** model pencereye yakın da uzak da olsa kazanmıyor; kaybın işareti beş `c` değerinin
**ve on dilimin onunda da** aynı yönde. Tezin dayandığı asimetri, piyasanın zaten
fiyatlamadığı bir şey değil.

*Uyarı (dürüstlük):* `c` büyüdükçe kapsama 0,792'den 0,862'ye çıkıyor (market belirsizken
defter daha sık iki taraflı), yani beş satırın örneği birebir aynı değil. Karşılaştırma her
satırın KENDİ içinde eşleşmiş olduğu için hüküm bundan etkilenmez; satırlar arası Brier
SEVİYESİ kıyaslanırken bu akılda tutulmalı.

---

## 4. EKSEN 1, 2, 4, 5, 6 — dilim dilim

Aşağıda her kova için TÜM / KEŞİF / DOĞRULAMA üçlüsü var. `n < 20` olan kovalar
hipotez sayımına alınmadı.

### 4.1 Eksen 1 — Ufuk (5dk, kapının saymadığı ufuk)

    markets_seen=2948  gozlem=2519  kapsama=0.8545

| | n | model | piyasa | fark | s.h. | t |
|---|---|---|---|---|---|---|
| 5dk TÜM | 2519 | 0,10596 | 0,09650 | **+0,00946** | 0,00167 | **+5,66** |
| 5dk KEŞİF | 1763 | 0,11123 | 0,09920 | +0,01203 | 0,00221 | +5,45 |
| 5dk DOĞRULAMA | 756 | 0,09367 | 0,09020 | +0,00347 | 0,00213 | +1,63 |

**Bu raporun en güçlü tek sayısı.** Üç yan not:

- 5dk örneğinin **kapsaması %85,5**, yani 15dk'nın kıl payı kaçırdığı %80 eşiğini rahat geçiyor.
- Kayıp **dört varlıkta da** aynı yönde ve keşifte dördü de anlamlı
  (btc +0,01611 t=+3,24; eth +0,00833 t=+2,66; sol +0,00569 t=+2,19; xrp +0,00779 t=+3,97).
- Kayıp doğrulamada küçülüyor (+0,01203 → +0,00347). **Etki durağan değil**; yönü değişmiyor
  ama büyüklüğü üçte birine iniyor. Bunu "düzeliyor" diye okumak için sebep yok — aynı model,
  farklı rejim.

5dk moneyness kırılımı (hepsi TÜM): [0; 0,05) +0,01908 (n=127); [0,05; 0,15) +0,01567 (n=254);
[0,15; 0,30) **+0,02189 t=+4,54** (n=431); [0,30; 0,50] +0,00469 (n=1707).
**Model en çok, piyasanın kararsız olduğu yerde kaybediyor.**

### 4.2 Eksen 2 — Varlık (15dk)

| varlık | n | TÜM fark | KEŞİF fark (t) | DOĞRULAMA fark (t) | hüküm |
|---|---|---|---|---|---|
| btc | 200 | +0,01083 | +0,00710 (+0,57) | +0,01954 (+1,35) | keşifte kaybetti |
| eth | 193 | −0,00026 | +0,00223 (+0,41) | −0,00605 (−1,30) | keşifte kaybetti |
| sol | 198 | −0,00328 | −0,00779 (−1,53) | +0,00734 (+1,63) | **tutmadı** |
| xrp | 188 | −0,00019 | −0,00281 (−0,48) | +0,00598 (+1,53) | **tutmadı** |

sol ve xrp keşifte kazandı, doğrulamada **işaret çevirdi**. eth doğrulamada kazandı ama
keşifte kaybetmişti — yani önceden seçilmiş olsaydı seçilmezdi. Hiçbir varlık iki dilimde
birden kazanmıyor.

### 4.3 Eksen 4 — Moneyness (15dk)

| kova | n | TÜM | KEŞİF (t) | DOĞRULAMA (t) | hüküm |
|---|---|---|---|---|---|
| [0; 0,05) | 21 | +0,02494 | +0,03783 (+1,39) | −0,00729 (−0,15) | küçük kova (n<20 test) |
| [0,05; 0,15) | 62 | −0,02278 | −0,03791 (−1,88) | +0,01149 (+0,44) | **tutmadı** |
| [0,15; 0,30) | 79 | −0,01519 | −0,03625 (−2,17) | +0,03306 (+1,52) | **tutmadı** |
| [0,30; 0,50] | 617 | +0,00571 | +0,00688 (+1,88) | +0,00296 (+0,71) | keşifte kaybetti |

Bu, raporun en öğretici satırı: orta moneyness'te keşifte **t = −2,17** çıkıyor —
tek başına alıntılansa "model kararsız marketlerde piyasayı yeniyor" denirdi. Doğrulamada
işaret **tersine dönüyor** (+0,03306). 5dk'nın 431 marketlik aynı kovası ise aynı anda
**+0,02189 (t = +4,54)** ile modelin kaybettiğini söylüyor. Keşif-tek bulgu, daha büyük
örnekte tam ters yönde.

### 4.4 Eksen 5 — Volatilite rejimi (σ çeyreklikleri, sınırlar YALNIZCA keşiften)

Sınırlar: q1 = 2,250e−05, q2 = 4,290e−05, q3 = 5,800e−05 (s^−0,5).

| kova | n | TÜM | KEŞİF (t) | DOĞRULAMA (t) | hüküm |
|---|---|---|---|---|---|
| Q1 (en sakin) | 165 | +0,01192 | +0,00933 (+0,68) | +0,01787 (+1,09) | keşifte kaybetti |
| Q2 | 178 | +0,00285 | +0,00435 (+0,60) | −0,00068 (−0,07) | keşifte kaybetti |
| Q3 | 183 | −0,00556 | −0,00718 (−1,21) | **−0,00179 (−0,39)** | **TEK HAYATTA KALAN** |
| Q4 (en çalkantılı) | 253 | −0,00010 | −0,00443 (−1,06) | +0,00998 (+1,94) | tutmadı |

**Q3 kovası 32 hipotezden doğrulamada tutan TEK kova.** Ama brief'in 4. kuralına göre
**bulgu değil**: doğrulamadaki etki (−0,00179) standart hatasının (0,00463) **altında**,
t = −0,39. Keşifte de t = −1,21. Bu kovanın var olması tam olarak "32 denemede 1 tesadüf"ün
tarifidir; şansa beklenen 8 idi.

### 4.5 Eksen 6 — Defter tarafı, yaşı, spread (15dk)

| kova | n | TÜM | KEŞİF (t) | DOĞRULAMA (t) | hüküm |
|---|---|---|---|---|---|
| two_sided | 701 | +0,00204 | +0,00025 (+0,06) | +0,00624 (+1,26) | keşifte kaybetti |
| bid_only | 38 | −0,0000000 | ~0 | ~0 | ikisi de TAM 0,0 |
| ask_only | 40 | −0,0000000 | ~0 | ~0 | ikisi de TAM 0,0 |
| yaş [0;1) s | 677 | +0,00107 | −0,00165 (−0,38) | +0,00741 (+1,47) | tutmadı |
| yaş [1;5) s | 38 | −0,00017 | −0,00023 (−1,76) | −0,00003 (−1,49) | küçük kova |
| yaş [5;30] s | 64 | +0,01120 | +0,01603 (+1,16) | −0,00024 (−3,85) | keşifte kaybetti |
| spread ≤0,01 | 508 | +0,00213 | +0,00092 (+0,20) | +0,00497 (+0,86) | keşifte kaybetti |
| spread (0,01;0,03] | 155 | +0,00719 | +0,00769 (+0,87) | +0,00603 (+1,16) | keşifte kaybetti |
| spread (0,03;0,10] | 98 | −0,01238 | −0,01894 (−1,71) | +0,00321 (+0,24) | **tutmadı** |
| spread >0,10 | 18 | +0,02484 | — | — | küçük kova |

Tek taraflı defterli 78 markette model ve piyasa **tam olarak aynı** (fark 1e−15
mertebesinde; t sütunundaki dev sayılar bu yüzden anlamsız, kayıt için bırakıldı).
Bu marketler eşleşmiş farka hiçbir şey katmıyor — kayıp kütlesi two_sided altkümesinde
de aynen 13,6754.

**Geniş spread kovası (0,03–0,10) keşifte t = −1,71 ile "modelin kazandığı yer" gibi
duruyordu; doğrulamada işaret çevirdi.** Bu, brief'in uyardığı tuzağın bu veri setindeki
somut hâli.

---

## 5. KAYIP YOĞUN MU YAYGIN MI?

| örnek | n | NET kayıp | kayıp kütlesi (d>0) | kazanç kütlesi (d<0) | modelin kazandığı market oranı | medyan d |
|---|---|---|---|---|---|---|
| 15dk tüm | 779 | +1,4313 | 13,6754 | 12,2440 | **0,733** | −0,000225 |
| 15dk two_sided | 701 | +1,4313 | 13,6754 | 12,2440 | 0,705 | −0,000225 |
| 5dk tüm | 2519 | +23,8398 | 58,3857 | 34,5459 | 0,557 | −0,000211 |

Kayıp kütlesinin ne kadarı en kötü k markette:

| en kötü | 15dk | 5dk |
|---|---|---|
| %1 | %28,3 (8 market) | %21,9 (25 market) |
| %5 | **%74,7** (39 market) | %54,3 (126 market) |
| %10 | %92,2 (78 market) | %72,7 (252 market) |
| %25 | %100,0 (195 market) | %96,1 (630 market) |

**Okuma:** kayıp bir EKSENDE yoğun değil, bir KUYRUKTA yoğun. Model marketlerin dörtte
üçünde piyasadan biraz daha iyi, ama nadiren çok kötü — ve o nadir marketler tüm farkı
tek başına üretiyor. Bu, "σ fazla küçük" (aşırı eminlik) arızasının tanımıdır ve iki
bağımsız ölçü destekliyor:

    guven - dogruluk  TUM        n=779  guven=0.9038 dogruluk=0.8832 bosluk=+0.0206 s.h.=0.0107 t=+1.92
    guven - dogruluk  KESIF      n=545  guven=0.8956 dogruluk=0.8661 bosluk=+0.0296 s.h.=0.0136 t=+2.17
    guven - dogruluk  DOGRULAMA  n=234  guven=0.9229 dogruluk=0.9231 bosluk=-0.0001 s.h.=0.0165 t=-0.01

Brier ayrışımında güvenilirlik terimi yaklaşık boşluğun karesidir: 0,0206^2 ≈ 0,00042 —
ölçülen kaybın (0,00184) yaklaşık **dörtte biri**. Yani aşırı eminlik kaybın *bir kısmını*
açıklıyor, tamamını değil.

**Çelişen iki referans (rapora yazılması gereken bir şey):** aynı 779 markette
`sigma_forward_ratio` medyanı **1,196** ("model fazla ÇEKİNGEN"), güven−doğruluk boşluğu ise
**+0,0206** ("model fazla EMİN"). İkisi zıt yönde. Sebep muhtemelen ileriye dönük referansın
gürültüsü: tek market için 90 saniyelik bir kuadratik varyasyon, ve çeyreklikler 0,874–1,740
(orana Jensen yanlılığı bindiriyor: gürültülü bir paydanın ortanca oranı 1'in üstüne kayar).
**Ölçek sorusunu σ referansı değil, hiçbir referans gerektirmeyen güven−doğruluk özdeşliği
cevaplıyor** (`docs/ARASTIRMA_SECIM_YANLILIGI.md` §5(3) de bunu söylüyordu).
`proof_gate` boşluğu **standart hatasız** basıyor; bu rapordaki +0,0206 / t = +1,92 ile
son dilimin −0,0001'i, s.h. olmadan aynı güvenle okunur görünüyor ve öyle değiller.

---

## 6. DÜZELTME DENENDİ: σ ölçeği — TUTMADI

Model p = Φ(z) ve Var ∝ σ^2 olduğu için σ'yı s ile çarpmak z'yi s'e bölmektir; dönüşüm TAM,
yeniden fiyatlama gerekmez.

15dk, KEŞİF dilimi (n = 545; piyasa = 0,10140):

| s | model Brier | fark | t |
|---|---|---|---|
| 0,80 | 0,10404 | +0,00264 | +0,64 |
| 1,00 | 0,10179 | +0,00038 | +0,10 |
| 1,10 | 0,10115 | −0,00025 | −0,06 |
| **1,25** | **0,10071** | **−0,00069** | **−0,18** |
| 1,50 | 0,10101 | −0,00039 | −0,10 |
| 2,00 | 0,10413 | +0,00273 | +0,65 |
| 3,00 | 0,11433 | +0,01292 | +2,60 |

Keşifte en iyi ölçek **s\* = 1,25** ve kazancı **standart hatasının dörtte biri** —
zaten bulgu değil. **Doğrulamada s = 1,25 ile model 0,06411, piyasa 0,05833,
fark +0,00578 (s.h. 0,00394, t = +1,47): s = 1,00'den (+0,00523) DAHA KÖTÜ.**

5dk'da (n = 1763 keşif) **hiçbir ölçek yardım etmiyor**: s\* = 1,00 ve s büyüdükçe kayıp
monoton artıyor (s = 3,0'da +0,04170, t = +15,04). Yani "σ'yı büyüt, kuyruğu kapat"
düzeltmesi, kaybın asıl ölçüldüğü örnekte **ters yönde çalışıyor**.

**Okuma:** kayıp kuyrukta yoğun, ama kuyruğu kapatmanın bedeli merkezde ödeniyor ve net
kazanç yok. Aşırı eminlik gerçek, düzeltilmesi kâr getirmiyor.

---

## 7. MODEL PİYASAYA BİR ŞEY KATIYOR MU? — Harmanlama

p = w·model + (1−w)·piyasa; w\* YALNIZCA keşiften seçilir, doğrulamada sınanır.

| örnek | keşifte w\* | keşif Brier (w\*) | keşif Brier (w=0) | DOĞRULAMA w\* | DOĞRULAMA w=0 | fark | s.h. | t |
|---|---|---|---|---|---|---|---|---|
| 15dk tüm | 0,50 | 0,09949 | 0,10140 | 0,05943 | 0,05833 | **+0,00111** | 0,00220 | +0,50 |
| 15dk two_sided | 0,50 | 0,10420 | 0,10639 | 0,08079 | 0,07942 | **+0,00138** | 0,00254 | +0,54 |
| 5dk tüm | **0,00** | 0,09920 | 0,09920 | 0,09020 | 0,09020 | 0,00000 | — | — |

Doğrulamanın KENDİ optimal ağırlıkları (seçim değil, referans): 15dk'da **w = 0,05**,
5dk'da w = 0,15 — ve 5dk'da w = 0,15'in kazancı 0,09020 → 0,09011, yani **0,00009**.

**Hüküm:** 15dk'da keşifte 0,50 çıkan ağırlık doğrulamada kazanç üretmiyor (işaret ters).
5dk'da keşif doğrudan **w\* = 0,00** seçiyor: 2519 marketlik en büyük örnekte harmanlama
kuralı modele **sıfır ağırlık** veriyor. Model piyasanın üstüne koyacak bağımsız bilgi
taşımıyor.

---

## 8. SIFIR DOLUM NEDEN? — strateji mi, motor mu?

Kapı 438 emir verdi ve `dolum orani = 0.000` yazdı. Gözlemlerden emirleri yeniden kurdum
(`quote_for`, aynı marj 0,02 / tick 0,001 / size 10): **455 emir** (212 alış, 243 satış).
Aradaki 17, gölge motorunun market atladığı emirlerdir (`book_blackout=7`,
`level_not_in_book=10`) — sayı tutuyor.

Her emir için, emir anı ile `range_end` arası o token'da basılan işlemler okundu:

| kategori | adet | oran | ne anlama geliyor |
|---|---|---|---|
| A: hiç işlem yok | 60 | %13,2 | akış yok, dolum imkânsız |
| B: bizim yönümüzü tüketen taker yok | 51 | %11,2 | akış var, yönü yanlış |
| C: rekabetçi değil | 115 | %25,3 | en yakın karşı-taraf baskısı bizim fiyatımızın **yanlış** tarafında, medyan **61 tick** uzakta (p90 = 601) |
| D: **seviyemiz aşıldı** | **229** | **%50,3** | piyasa bizim fiyatımızın **içinden geçti** (medyan 113 hisse, toplam 123.717 hisse) — gerçekte **dolardık** |
| E: tam seviyemizde baskı | **0** | %0 | motorun dolum için aradığı TEK durum |

**Cevap: ikisi birden, ama bağlayıcı olan MOTOR.** `ShadowEngine._consumes` yalnızca fiyatı
**tam bizim seviyemizde** basılan bir işlemle doldurur; seviyenin içinden geçen süpürmeyi yok
sayar (modül docstring'inde bilinçli ve kötümser olarak yazılı). Ölçülen büyüklük:
**emirlerin yarısı (229/455) gerçekte dolardı, motor sıfır dolum yazdı.** Yani
`dolum orani = 0.000`, "strateji hiç rekabetçi değil"in kanıtı DEĞİLDİR; %25'i gerçekten
rekabetçi değil (C), %24'ünde akış yok (A+B), %50'sinde motorun kuralı bağlıyor.

**Ama dolumlar para kaybettirirdi.** D kovasındaki 229 emir dolsaydı (10 hisse, brüt,
ücret/rebate yok):

    ortalama = -0.04541 $/hisse   s.h. = 0.02861   t = -1.59
    toplam   = -103.98 $

Bu sayı bir üst sınır değil, **ters seçimin ölçüsüdür**: seviyeniz ancak piyasa size karşı
hareket ettiğinde aşılır. İşareti negatif ve büyüklüğü hisse başına 4,5 sent — kotasyon
marjının (0,02) iki katından fazla. Yani motorun karamsarlığı düzeltilse bile 3. şart
geçmezdi; yalnızca **"sıfır dolum" yerine "negatif PnL" yazardı** ve bu daha bilgilendirici
olurdu.

---

## 9. ÇOKLU KARŞILAŞTIRMA SAYIMI

    test edilen kova (n>=20)                       : 32
    kesifte modelin kazandigi kova                 : 12
    DOGRULAMADA TUTAN kova                         :  1
    sansa beklenen (kesif, p=0.5)                  : 15..16
    sansa beklenen (kesif VE dogrulama, p=0.25)    :  8

Sayılan 32 kova: 15dk varlık (4), 15dk moneyness (3 — keşifte n≥20 olanlar),
σ çeyreklik (4), defter tarafı (3), defter yaşı (3), spread (3), two_sided tekrarı (1),
5dk toplam (1), 5dk varlık (4), 5dk moneyness (4), σ ölçek süpürümü (2).
Harmanlama ayrı tabloda; eksen 3 süpürümünün 5 satırı sayaca girmedi
(§3'te ayrıca raporlandı — beşinin de doğrulaması pozitif, yani sayaca girselerdi
sonucu GÜÇLENDİRİRLERDİ).

12 keşif kazancının akıbeti tek tek:

| akıbet | adet | kovalar |
|---|---|---|
| doğrulamada TUTTU | **1** | σ-Q3 (etkisi s.h.'nin altında) |
| doğrulamada işaret ÇEVİRDİ | 7 | yaş[0;1), spread(0,03;0,10], moneyness[0,15;0,30), sol, xrp, σ-Q4, σ-ölçek(s\*=1,25) |
| doğrulama örneği çok küçük (n<20) | 4 | bid_only(11), ask_only(12), yaş[1;5)(11), moneyness[0,05;0,15)(19) |

Küçük kalan 4'ün üçü (bid_only, ask_only, yaş[1;5)) zaten model ve piyasanın **tam olarak
aynı** olduğu, farkın 1e−15 mertebesinde kaldığı kovalardır — yani "kazanç" değil
yuvarlama gürültüsüdür.

**Bu sayım hükmün kendisidir.** Keşifte 12 kova kazandı — şansa beklenen 15-16, yani
keşif kazançları bile tesadüfün ALTINDA. Doğrulamada tutan 1 kova var — şansa beklenen 8.
Ve o 1 kovanın etkisi standart hatasının altında. **Veri, "modelin kazandığı bir alt küme"
hipotezini tesadüfün üreteceğinden daha az destekliyor.**

---

## 10. BRIEF'TEN AYRIŞAN ÖLÇÜMLER

| brief'te yazan | ölçülen | önemi |
|---|---|---|
| "güven − doğruluk test diliminde **+0,0000** (kusursuz kalibre)" | Doğrulama diliminde −0,0001 (t=−0,01) **DOĞRU**; ama TÜM örnekte **+0,0206 (t=+1,92)**, keşif diliminde **+0,0296 (t=+2,17)** | Önemli. "Model bozuk değil" tek bir dilimin sayısından çıkarılmış. Model örneğin %70'inde **aşırı emin** ve §5'teki kuyruk yoğunlaşması tam da bu |
| "kapsama %79,5" | 779 / 984 = **%79,17** | Küçük. Gözlem sayısı birebir aynı (779); fark, benim `now`umun kapınınkinden bir 15dk dilimi sonra olması (984 vs 980 tamamlanmış market) |
| "438 emir" | 455 emir yeniden kuruldu | Tutarlı: 455 − 438 = 17 = `book_blackout`(7) + `level_not_in_book`(10) |
| "sıfır dolum … strateji mi rekabetçi değil, motor mu karamsar?" | **Motor.** 455 emrin **229'unda (%50,3)** piyasa seviyemizin içinden geçti; motorun aradığı "tam seviyede baskı" **0 emirde** oluştu | Önemli, §8 |
| eksen 3: "karar anının pencereye uzaklığı" bir eksen olarak veriliyor | **Arşivde tek değerli** (`twap_window_s=60`, `range_end−karar=90 s`, 3956/3956 market). Dilimlenemez, ancak süpürülebilir | **En önemli ayrışma.** Tezin taşıyıcı özelliği ölçülen örnekte hiç varye ettirilmemiş |
| "ileriye dönük σ oranı medyanı 1,196 (hafif ÇEKİNGEN, fazla emin DEĞİL)" | Medyan **1,196 doğru** (n=760), ama IQR 0,874–1,740 ve aynı örnekte güven−doğruluk **+0,0206** diyor. İki referans **zıt yönde** | Önemli. Bu cümledeki "fazla emin DEĞİL" hükmü, referansın gürültüsünü hesaba katmıyor |
| "konvansiyon seçimi 0,009 fark ediyor, kaybın beş katı" | **Doğrulandı:** `spot_at_open/hl=120` 0,09944, `twap_at_open/hl=120` 0,09030, fark **0,00914** | Doğru ve altı çizilmeli: `spot_at_open` piyasaya **t = +2,25** ile anlamlı kaybediyor; `twap_at_open` t = +0,61 ile kaybetmiyor sayılır. Ölçülen "kayıp" bir modelleme seçiminin gürültü bandının içinde |
| "dilim 0 geçti (tek)" | Yeniden üretilmedi (kapının fold'ları ile benim %70/%30 ayrımım farklı) | — |

### 10.1 Konvansiyon × yarı ömür ızgarası (eklenen eksen, aynı yüklemeden)

| aday | n | model | piyasa | fark | s.h. | t |
|---|---|---|---|---|---|---|
| spot_at_open/hl=30 | 754 | 0,10294 | 0,08892 | +0,01403 | 0,00529 | +2,65 |
| spot_at_open/hl=60 | 774 | 0,10058 | 0,08847 | +0,01211 | 0,00507 | +2,39 |
| spot_at_open/hl=120 | 779 | 0,09944 | 0,08846 | +0,01097 | 0,00488 | +2,25 |
| twap_at_open/hl=30 | 754 | 0,09138 | 0,08892 | +0,00246 | 0,00311 | +0,79 |
| twap_at_open/hl=60 | 774 | 0,09011 | 0,08847 | +0,00165 | 0,00305 | +0,54 |
| **twap_at_open/hl=120 (seçilen)** | 779 | 0,09030 | 0,08846 | +0,00184 | 0,00303 | +0,61 |

Walk-forward'ın seçtiği aday, altı adayın **ikinci en iyisi** (hl=60 marjinal olarak daha iyi,
fark 0,00019 — standart hatanın onda biri). Seçim kuralı doğru çalışıyor; ama tablo şunu
gösteriyor: **konvansiyon ekseni kaybın 6 katı kadar oynatıyor.** 0,00184'lük bir kaybı
"kenar yok"un kanıtı saymak, ancak modelleme seçimlerinin bu kadar büyük oynattığı bilinerek
yapılırsa dürüst olur — ve tam da bu yüzden 5dk'nın t = +5,66'sı bu raporun taşıyıcı sayısıdır.

---

## 11. ÖNERİLER

Ürün kodu değiştirilmedi; aşağıdakiler öneridir.

1. **Tezi kapat.** 15dk'daki 0,00184 tek başına gürültü (t = +0,61), ama 5dk'daki 0,00946
   (t = +5,66, n = 2519) gürültü değil ve **aynı model, aynı fiyatlama, aynı karar anı**.
   Harmanlamanın örnek dışı ağırlığı 0,00. Kapı haklı olarak reddetti; reddin sebebi
   "yeterince veri yok" değil, **kenarın olmaması.**

2. **Kapı 5dk'yı da ölçsün (ayrı bir sayı olarak, aynı sayaca KARIŞMADAN).**
   `wrong_horizon=2960` satırı şu an bir filtre sayacı; oysa oradaki örnek 15dk'nın üç katı,
   kapsaması daha iyi (%85,5) ve cevabı daha net. En az bir teşhis satırı hak ediyor.
   *Uyarı:* iki ufku tek Brier'de toplamak YANLIŞ olur — τ aynı (50 s) ama `|spot−strike|`
   dağılımı farklı (5dk'da karar anı aralığın 210. saniyesinde, 15dk'da 810. saniyesinde),
   yani moneyness dağılımları farklı örneklerdir.

3. **`confidence_gap` standart hatasıyla basılsın.** Şu an rapor "+0,0000" yazıp
   "kusursuz kalibre" izlenimi veriyor; aynı modelin tüm örnekteki boşluğu +0,0206
   (t = +1,92). Tek satırlık düzeltme: `gap ± s.h. (t)`.

4. **Gölge motoru "seviyemizin içinden geçen baskı"yı AYRI SAYSIN.** Kuralı gevşetmeyi
   önermiyorum — kötümser yön doğru. Ama `ShadowResult`'a bir sayaç eklenmeli:
   *"emirlerin %50,3'ünde piyasa seviyemizi geçti; bu motor kuralı gereği dolum sayılmadı."*
   Şu an `dolum orani=0.000` iki bambaşka gerçeği aynı gösteriyor ("kimse bize gelmedi" ve
   "herkes üstümüzden geçti") — bu projenin imza defekti, tam olarak bu biçimde.
   Ölçülen hipotetik PnL (−0,045 $/hisse, t = −1,59) de rapora girmeli: dolum olsaydı
   **zarar** yazacaktı.

5. **`twap_window_s`in tek değerli olduğu rapora yazılsın.** Kapı, tezin taşıyıcı
   özelliğini (kübik çöküş) sınamıyor ve sınayamaz: arşivdeki her market aynı `c`de
   fiyatlanıyor. Kapı raporu `c` dağılımını bassın; tek değerliyse "bu eksen sınanmadı"
   desin. Şu an rapor sessiz ve okuyan insan tezin sınandığını sanıyor.

6. **İleriye dönük σ oranı tek başına hüküm için kullanılmasın.** Medyan 1,196, IQR
   0,874–1,740 ve aynı örnekte güven−doğruluk zıt işaret veriyor. `docs/ARASTIRMA_SECIM_YANLILIGI.md`
   §5(3)'ün dediği gibi ölçek sorusunun referanssız cevabı güven−doğruluk boşluğudur;
   iki sayı yan yana ve **s.h.'leriyle** durmalı.

---

## 12. BU ÖLÇÜMÜN SINIRLARI (dürüst liste)

- **Tek bir 2,6 günlük pencere** (2026-09-11 .. 2026-09-14), tek rejim. Doğrulama dilimi
  16 saat. Etkinin durağan olmadığı ölçüldü (5dk kaybı 0,01203 → 0,00347); daha uzun veri
  bu oynaklığı azaltır ama yönü değiştireceğine dair bir işaret yok.
- **Keşif/doğrulama ayrımı zaman sıralı, tek kesim.** Rolling walk-forward yapılmadı;
  kapı zaten yapıyor (4 dilimin 3'ünde model kaybetti) ve bu rapor onu tekrarlamıyor.
- **Eksen 3 süpürümünde örnek kompozisyonu `c` ile değişiyor** (kapsama 0,792 → 0,862);
  §3.2'de yazılı.
- **Pencere İÇİNDE karar ölçülmedi.** `ResearchConfig.decision_lead_s` pozitif olmak
  zorunda, yani karar anı her zaman pencere açılmadan önce. Kübik dalın (`d^3/(3W^2)`)
  kendisi bu veriyle sınanmadı — ürün koduna dokunmadan sınanamıyor.
- **Hipotetik dolum PnL'i ters seçimlidir ve bir üst sınır değildir** (§8'de yazılı).
  Gerçek bir maker stratejisi hem kuyruk sırası hem de iptal/yeniden kotasyon taşır;
  burada ikisi de yok.
- **Ücret/rebate hipotetik PnL'e girmedi** (maker ücreti zaten 0; rebate modellenmiş,
  ölçülmemiş — `shadow/engine.py::_settle`).
- 5dk ve 15dk marketlerinin kapanış kuralı **kontrol edildi ve aynı**: her iki ufkun
  4 varlığında da `resolution_source` aynı Chainlink akışı
  (`…/<varlik>-usd-twap-60s-streams`), `twap_window_s=60`, `twap_lookback_s=60`.
  Yani 5dk sayıları 15dk ile aynı fiyatlama sorusunu ölçüyor.
