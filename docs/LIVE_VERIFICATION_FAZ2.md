# Canlı Uçtan Uca Doğrulama — Faz 2

Bu belge `docs/LIVE_VERIFICATION.md` ile aynı kuralı izler:

**Buradaki her sayı ölçülmüştür; hiçbiri tahmin ya da beklenti değildir.
Ölçülemeyen yerde sayı değil "ölçülemedi" yazar.** Bir adım beklenenden
farklı çıktıysa ne olduğu aynen yazılır; "geçti" demek için düzeltilmez.

Koşum: **2026-09-11 22:50 – 2026-09-12 00:52 (+03)** = 2026-09-11 19:50 –
21:52 UTC. Dal `feat/polybot-veri-omurgasi`, HEAD `99dbed9`.
GoodbyeDPI koşum boyunca ayakta (PID 19908).

> **BU BELGE TARİHLİDİR — §9'u okumadan §1-§8'e güvenmeyin.**
> §1-§8 `99dbed9` ve sonrasındaki ölçümleri anlatır. Bulgu A ve Bulgu B o zamandan
> beri **düzeltildi**, Bulgu A'nın gerçek boyutu benim ölçtüğümün
> **neredeyse dört katı** çıktı ve `resolve`'un elle koşturulma zorunluluğu
> kalktı. Düzeltilmiş hâl §9'da; eski bölümler kanıt olarak duruyor.

---

# 1. Şu anki durum

**Özet: veri omurgası çalışıyor, arayüz çalışıyor, kanıt kapısı HAKLI
OLARAK reddediyor — ve koşum, testlerin görmediği iki yeni kusur
gösterdi (§4 Bulgu A ve Bulgu B).**

| Konu | Durum | Kanıt |
|---|---|---|
| Toplayıcı kadansı | 5.363 / 5.398 aralık **tam 1 saniye** | §2.2 |
| Bayat düşüş (`stale_drops`) | 120.590 / 80 s → **ölçülen 0,30 / 80 s** (üst sınır 30) | §2.1 |
| Kalıcı satır kaybı (`dropped_total`) | **0** | §2.1 |
| Arşiv | 8,9 M defter satırı, 132 market, 100,9 dakikada | §2.2 |
| `python -m polybot.resolve` | **çıkış 0** (temiz tur), 76 market, 76 yeni sonuç | §2.3 |
| Kanıt kapısı | **çıkış 1 — GEÇMEDİ**, dört sebep, üç karar da "ölçülemedi" | §2.4 |
| Pano (tarayıcıda) | **çizildi** — grafik, kapsama şeridi, kalibrasyon paneli | §3 |
| Konsol hatası / hata sınırı | **0 istisna, hata sınırı tetiklenmedi** | §3.2 |
| Test | **698 geçti** (3 dk 40 sn) | — |
| **Bulgu A** | Spot beslemesi sustu, pano **yeşil kaldı** — ölçtüğüm 29 dk, gerçeği **1 sa 56 dk / koşumun %30,4'ü**. **DÜZELTİLDİ** (`5cc74a2`) | §4, §9 |
| **Bulgu B** | Açılmamış market listede **"bitti"** yazıyor. **DÜZELTİLDİ** (`16dd228`) | §4, §9 |

## 1.1 Kanıt kapısının şu anki cevabı

Kapı **geçmiyor ve geçmemeli**. Önemli olan hangi sebeple geçmediği:

```
ornek buyuklugu : 3 / 500 market
tamamlanmis     : 28 market, kapsama 10.7%
```

Yani sorun yalnızca "yeterince uzun koşmadı" değil. Tamamlanmış 28
marketin **25'i ölçülemedi**. Sebepler tek tek sayılıyor:

| Sebep | Adet | Daha uzun koşmak çözer mi? |
|---|---|---|
| `no_resolution` | 8 | **Evet** — `resolve` gecikmesi; bir sonraki turda gelir |
| `no_strike` | 7 | **Evet** — arşiv market penceresinden sonra başladı |
| `one_sided_book` | 6 | **Hayır** — piyasanın kendi hali |
| `stale_book` | 4 | **Hayır** — besleme/karar anı hizalanması |

Kapının üç kararının hiçbiri veriye bakıp konuşamıyor; üçü de
"ÖLÇÜLEMEDİ" diyor ve nedenini adıyla söylüyor (§2.4). Bu doğru
davranıştır: n=3 ile çizilmiş bir eğri de eğridir ve bakan kişi onu
kanıt sayar.

## 1.2 Ölçüm penceresinin kendi kusurları

Bu koşum iki kesinti içeriyor ve ikisi de yukarıdaki sayılara karışıyor:

1. **Ağ kesintisi 23:27:44 – 23:32:50 (+03), 306 saniye.** DNS çözümü
   patladı (`WinError 11001`), `polybot.net.guard` bağlantıyı bozuk ilan
   etti, keşif duraklatıldı. Bu bizim değil makinenin/ağın arızası. Sonucu
   arşivde 321,8 saniyelik tek bir defter boşluğu.
2. **Arşiv kilidi için toplayıcı durduruldu: 00:31:5x – 00:34:46 (+03),
   ~170 saniye.** `python -m polybot.resolve` DuckDB yazma kolunu ister ve
   o kol süreç dışı ve tekelcidir. Durdurma `taskkill /F` ile yapıldı,
   yani **graceful kapanış yolu koşmadı**; tamponda en fazla
   `FLUSH_INTERVAL_S = 2` saniyelik satır kaybolmuş olabilir.

---

# 2. Ölçümler

## 2.1 Toplayıcı sağlığı

Koşum 1: `python -m polybot.collector`, 22:50:55 → 00:31:49 (+03) =
**6.054 saniye**. Günlük 10.308 satır.

| Seviye | Adet |
|---|---|
| INFO | 1.470 |
| WARNING | 213 |
| ERROR | 10 |

On ERROR'ın tamamı adlandırılabilir:

| ERROR | Adet | Ne demek |
|---|---|---|
| `CLOB 1013 slow consumer` | 5 | Bağlantı başına 8 token üst sınıra yakın; 30 s geri çekilme |
| `6 parçanın TAMAMI 90 saniyedir sessiz` | 3 | **Sessizlik alarmı çalıştı** — üçü de ağ kesintisi penceresinde |
| `bağlantı bozuldu - işlem yasak` | 1 | Guard, DNS kesintisinde |
| `keşif hiçbir market döndürmedi` | 1 | Aynı kesinti |

**Sıfır market döndüren keşif turu: 1** (ağ kesintisinde, 23:27:51).
Kesinti bitince kendiliğinden düzeldi; `empty_discovery_cycles` şu an 0.

### Bayat düşüş — çapraz-parça düzeltmesinin iddiası

Düzeltmenin iddiası: 80 saniyede 120.590 bayat düşüşten neredeyse sıfıra.

Ölçülen (iki koşumun toplamı, 10.309 satırlık günlük):

* **30 bayat-düşüş satırı**, **28 farklı token**.
* **Hepsi `(toplam 1)`.** `OrderBook._accept_delta` ilkini ve sonra her
  100'de birini basıyor; hiçbir sayaç 100'e ulaşmadı, yani her defterin
  gerçek sayacı **1 ile 99 arasında**.

Koşum 1 için (6.054 s, 23 satır):

| | Düşüş / 80 s |
|---|---|
| Düzeltmeden önce (ölçülmüş) | **120.590** |
| Şimdi — alt sınır (her sayaç 1) | **0,30** |
| Şimdi — üst sınır (her sayaç 99) | **30** |

Kötümser üst sınırda bile **~4.000 kat** azalma; ölçülen alt sınırda
~400.000 kat. **İddia tutuyor.** Tam sayı verilemiyor çünkü günlük
kısıtlaması sayacı 1-99 aralığında görünmez bırakıyor; "1 ile 99 arası"
yazmak, uydurulmuş tek bir sayıdan dürüsttür.

### Koşum 2 (00:34:46 → 00:52, `--api` ile)

278 günlük satırı: 270 INFO, 7 WARNING (hepsi bayat düşüş, `(toplam 1)`),
1 ERROR (`1013 slow consumer`). `/api/health` anlık:

```
tokens_tracked 64, tokens_live 64, tokens_silent 0
shards_tracked  8, shards_silent 0
dropped_rows {}, dropped_total 0, sink_failures {}
empty_discovery_cycles 0, skipped_discovery_cycles 0
```

**Kalıcı satır kaybı sıfır.**

## 2.2 Arşiv büyümesi

Koşum 1 sonunda (00:31:49'da toplayıcı durdurulduktan sonra ölçüldü):

| Tablo | Satır |
|---|---|
| `markets` | 132 |
| `prices` | 22.862 |
| `books` | **8.903.210** |
| `trades` | 38.330 |
| `resolutions` | **0** (o an; `resolve` henüz koşmamıştı) |

`books` içinde 264 farklı token.

### Defter örnekleme kadansı — 1 Hz tutuyor, ama üç delikle

| Ölçüm | Değer |
|---|---|
| Farklı `ts` (örnekleme anı) | **5.399** |
| Kapsanan süre | **6.052 s** |
| Ham ortalama | **0,892 Hz** |
| Aralıkların dağılımı | **1 s: 5.363** · 10 s: 20 · 11 s: 13 · 322 s: 1 |

**5.398 aralığın 5.363'ü tam 1 saniye.** Kadans sağlam. Ortalamayı
düşüren şey 34 boşluk (toplam 668 s):

| Boşluk | Adet | Toplam | Sebep |
|---|---|---|---|
| 321,8 s | 1 | 322 s | Ağ kesintisi (§1.2) |
| ~10-11 s | 33 | ~346 s | **Abonelik yenilemesi** |

Yenileme boşlukları ölçülerek doğrulandı: 42 yenilemenin zaman damgaları
boşluk başlangıçlarıyla birebir örtüşüyor (22:56:12 ↔ 22:56:02→22:56:13,
23:00:17 ↔ 23:00:07→23:00:18, …). Sebep `_restart_clob`'un
`on_reset=reset_books` çağrısı: bütün defterler bellekten silinir, yeni
snapshot'lar gelene kadar `sample_books_once` yazacak defter bulamaz.

**Bu boşluk `books` tablosunda hiçbir iz bırakmaz** ve forward-fill eden
bir okuyucuya "defter değişmedi" gibi görünür. Bu turda
`polybot/store/schema.py` içindeki okuyucu notu üç sebebi de sayacak
şekilde genişletildi (§5).

Kesinti hariç kadans: 5.399 an / 5.730 s = **0,942 Hz**.

### Tamamlanmış 15 dakikalık market

| | Adet |
|---|---|
| `horizon_s = 900` toplam | 40 |
| Penceresi kapanmış | **28** |
| `horizon_s = 300` | 92 |

Koşum 2 sırasında bu sayı 32'ye çıktı (panoda görüldü).

## 2.3 `python -m polybot.resolve`

Toplayıcı durdurulduktan sonra, 00:33 (+03). **Çıktı aynen:**

```
sorulan market  : 76
yeni sonuc      : 76
dogrulanan      : 0 (kayitli sonucla ayni)
```

**Çıkış kodu: 0** — dört çıkış durumundan **temiz tur**.

Yani: çatışma yok (bit 2 yanmadı), eksik tur yok (bit 0 yanmadı), arşiv
açılamaması yok (2 değil). 76 slug'ın hepsi Gamma'dan cevap aldı;
`cevap gelmeyen`, `henüz çözülmemiş`, `kontrol EDİLMEYEN`,
`OKUNAMAYAN SONUÇ` satırlarının hiçbiri basılmadı — bunlar yalnızca
sıfırdan büyük olduklarında basılıyor.

Sonrası: `resolutions` 0 → **76 satır** (20'si 15 dakikalık, 56'sı 5
dakikalık). Örnek satır:

```
('4451547', 'btc-updown-15m-1789156800', 'Up',
 2026-09-11 23:15:54+03, 'https://data.chain.link/streams/btc-usd-twap-60s-streams')
```

## 2.4 Kanıt kapısı

`python -m polybot.research.proof_gate --data-dir data`, **çıkış kodu 1**.
Tam çıktı `.superpowers/sdd/…/live-verification-report.md` içinde; burada
hükümler:

**Dört sebep:**

1. `GECMEDI - YETERSIZ VERI: 3 / 500 market`
2. `KAPSAMA DUSUK: tamamlanmis 28 marketin yalnizca 3'u olculebildi
   (10.7% < 80%); dusenler: no_resolution=8, no_strike=7,
   one_sided_book=6, stale_book=4`
3. `shadow PnL yok: hicbir emir dolmadi (status=no_orders, emir=0)`
4. `walk-forward KURULAMADI: 3 gozlem, 4 dilim icin en az 150 gozlem
   gerekiyor`

Dördüncüsünün cümlesi özellikle doğru: *"Bu, modelin örnek dışında
tutmadığı anlamına GELMEZ - hiç sınanmadığı anlamına gelir."*

**Üç karar, üç kez "ölçülemedi":**

| Karar | Sonuç |
|---|---|
| 1 — strike konvansiyonu | `AYIRT EDILEMEZ: yalnizca 3 market ayrisiyor (en az 30 gerekiyor); bu buyuklukte bir Brier farki gurultudur` |
| 2 — log-fiyat yaklaşımı | `OLCULEMEDI: yon degisimi gorulmedi ama BILGI VEREN ornek yetersiz (3 < 30 market)` |
| 3 — sigma vs besleme yoğunluğu | `OLCULEMEDI: gozlem sayisi yetersiz (3 < 30) ve yogunluk araligi cok dar (1.00x < 2.00x)` |

**Yani üç kararın hiçbiri şu an bir şey söyleyemiyor** — ama üçü de
*neden* söyleyemediğini sayıyla veriyor. Kapının işi bu.

Dikkat çeken bir yan ölçüm: `Brier model 0.00000 (n=3)` ve güvenilirlik
eğrisi kovalarının yalnızca uçları dolu (`[0.0,0.1) n=2`, `[0.9,1.0] n=1`).
Model karar anında zaten **doymuş** olasılık üretiyor (σ ~1e-5 mertebesi).
Üç gözlemle bu bir bulgu değil, ama §6'da açık madde olarak duruyor.

---

# 3. Pano — GERÇEKTEN TARAYICIDA ÇİZİLDİ

Bu, projede ilk kez yapıldı. Önceki her kontrol endpoint seviyesindeydi;
çizim hatası hata sınırına düşer ve hiçbirinde görünmezdi.

## 3.1 Nasıl açıldı — ve bir engel

`python -m polybot.collector --api` koşuyor ve `http://127.0.0.1:8000/`
açıldığında **HTTP 404** veriyor.

Sebep kusur değil, eksik bilgi: **arka uç `web/dist`'i hiç sunmuyor.**
`polybot/api/server.py` içinde `StaticFiles` montajı yok; `--api` yalnızca
`/api/*` ve `/ws/live` sunuyor. Ön yüz de bunu varsayıyor:

* `web/src/lib/api.js` → `API = import.meta.env.VITE_API_URL ?? "http://localhost:8000"` (mutlak adres)
* `server.py` → `DEV_ORIGINS = [… :5173, … :4173]` — yani Vite dev ve preview sunucuları

Doğru açılış yolu ikidir ve **ikisi de iki süreç ister**:

```bash
# 1) Toplayıcı + API
python -m polybot.collector --api          # :8000

# 2) Pano (ayrı kabuk)
cd web && npm run preview -- --port 4173   # :4173  (ya da npm run dev -> :5173)
```

Bu doğrulamada `npm run preview` (:4173) kullanıldı; `web/dist` güncel
(hiçbir `web/src` dosyası derlemeden yeni değil).

## 3.2 Ne ölçüldü

Tarayıcı otomasyonu MCP aracı bu oturumda **yoktu**; playwright/selenium
da kurulu değil. Onun yerine kurulu Chrome 153 başsız modda
`--remote-debugging-port=9222` ile açılıp **CDP** üzerinden sürüldü
(`Page.navigate`, `Runtime.evaluate`, `Page.captureScreenshot`).
Sayfa gerçekten yüklendi, market gerçekten tıklandı.

Seçilen market: `btc-updown-15m-1789160400` (bitmiş, verisi dolu —
API'de 60 örnek / 56 fiyatlanmış / 59 kotasyonlu).

| Kontrol | Sonuç |
|---|---|
| `document.title` | `polybot arşivi` |
| Sayfa metni | 7.190 karakter |
| **`<canvas>` adedi** | **14** |
| **Canvas'lar gerçekten çizili mi** | `getImageData` ile saydam olmayan piksel sayıldı: fair value grafiği **110.657 px**, fiyat grafiği **40.148 px**, eksenler 2.849 / 2.453 / 2.827 / 2.426 px |
| **Hata sınırı tetiklendi mi** | **Hayır** (`'çizilemedi'` metni sayfada yok) |
| **Kapsama şeridi** | Efsane metni var; **60 çubuk** DOM'da |
| **Kapsama şeridi şekil dağılımı** | `{atlanan: 4, pencere-açılmadı: 52, fiyatlanmış: 4}` |
| Kalibrasyon paneli | Çizildi, metni okundu |
| **Konsol istisnası / ağ hatası** | **0** |

Kapsama şeridinin üç şekli **API ile birebir tutuyor**: `/api/fairvalue`
o market için `model_skipped {before_open: 4}` ve `observed_ticks` dolu 4
nokta döndürüyor. 52 "pencere açılmadı" çubuğu da doğru — TWAP kapanış
penceresi 60 saniyelik ve 15 dakikalık markette 60 örnekten yalnızca
sonunu kapsıyor. **Üç hal, üç ayrı şekil, hiçbiri diğerine çökmüyor.**

### Güvenilirlik eğrisi çizilmiyor — ve bu doğru

`document.querySelectorAll('svg').length` = **0**. Yani
`Calibration.jsx`'in `aria-label="Güvenilirlik eğrisi"` SVG'si DOM'da yok.

Sebep veri: `/api/calibration?convention=spot_at_open` →
`{"sufficient": false, "bins": null, "sample_size": 3, "markets_seen": 28,
"coverage": 0.107}`. Panel bunun yerine sayfaya şunu yazıyor:

> yetersiz veri: 3 / 500
>
> Güvenilirlik eğrisi bu örnekle çizilmiyor. Yirmi gözlemden çizilmiş bir
> eğri seyrek görünür ama yine de bir eğridir; bakan kişi onu kanıt sayar.

**Panel çizdi; eğri bilerek çizilmedi.** Bu ikisi ayrı şeydir ve bu
raporda ayrı yazılıyor — eğrinin kendisi bu koşumda **doğrulanmadı**,
çünkü çizecek veri yok (§6).

### Fair value paneli — okunan metin

```
%100,0  model P(yukarı)   pencere kapandı — belirsizlik kalmadı, bu bir tahmin değil
—       piyasa ortası     defterin tek tarafı dolu — orta fiyat yok
—       fark (puan)
56/60 an fiyatlandı · 59/60 an kotasyonlu
strike = açılıştaki TWAP · σ yarı ömrü 60 sn · kotasyon: yukarı token
```

Faz 2'nin asıl iddiası burada çalışıyor: **fiyatlanamayan an, sayı
uydurmak yerine ADIYLA görünüyor.**

Ekran görüntüleri oturumun scratchpad dizininde
(`01-ilk-yukleme.png`, `04-verili-market.png`, `05-verili-market-tam.png`);
depoya konmadılar.

---

# 4. Beklenenden farklı çıkanlar

## Bulgu A — Spot beslemesi 29 dakika sustu, `/api/health` `ok: true` dedi, pano YEŞİL kaldı

**AÇIK. Bu koşumun en ciddi bulgusu.**

21:38:22Z'den sonra `prices` tablosuna **tek tick girmedi**. Ölçüm anı
21:51:31Z:

```
last_price_ts   2026-09-11T21:38:22Z   yas=  789.8s
last_book_ts    2026-09-11T21:51:30.975161Z   yas=    0.8s
last_trade_ts   2026-09-11T21:51:30.733000Z   yas=    1.1s
ok: True
```

**13 dakika 10 saniye.** Aynı anda defter ve işlem akışı 1 saniyenin
altında taze.

**Suskunluk sürdü ve büyüdü.** 16 dakika sonra, 22:07:45Z:

```
last_price_ts   yas = 1.763,2 s   (29 dakika 23 saniye)
last_book_ts    yas =     2,7 s
shards 6, sessiz 0 | dropped_total 0 | clob_restarts 15 | ok: True
```

Yani **yarım saate yaklaşan** bir spot kesintisi boyunca toplayıcının
hiçbir sayacı, `/api/health`in hiçbir alanı ve panonun başlığı kıpırdamadı.

Bu bir dedup yanılsaması değil: `Collector.handle_price` her tick'i
koşulsuz yazıyor (`books` gibi içerik karşılaştırması yok). Satır yoksa
tick yok.

Bağlantı da kopmadı: son `RTDS koptu` satırı 00:34:50'deki
`RTDS baglandi`'dan **önce**. `rtds.stream` `ping_interval=20` ile
bağlı, yani soket protokol seviyesinde canlı — **bağlı ama sessiz**.

Neden hiçbir yerde görünmüyor, iki yerde:

1. **Toplayıcıda RTDS için sessizlik denetimi yok.** CLOB'un
   `TOKEN_SILENCE_S` / `TOKEN_SILENCE_RESTART_S` alarmları var;
   `feed_status()` yalnızca CLOB token/parça sayar. RTDS'in karşılığı yok.
2. **Panoda `??` iki koşulu tek koşula çeviriyor.** `web/src/App.jsx:39`:

   ```js
   const age = ageSeconds(health?.last_book_ts ?? health?.last_price_ts, nowMs);
   ```

   `last_book_ts` doluyken `last_price_ts` **hiç bakılmıyor**. Defter
   tazeyse başlık yeşil kalır, fiyat beslemesi ölü olsa bile.

Yani "iki besleme de canlı" ile "defter canlı, spot 13 dakikadır ölü"
**aynı ekranı** üretiyor — ve insanın okuduğu, sakin olanı. Bu, projenin
on beş kez bulduğu şeklin ta kendisi.

Sonucu ölçülebilir, kozmetik değil: spot modelin tek girdisidir. İki
markette `model_skipped` dağılımı `{before_open: 8, stale_spot: 16}` ve
`{before_open: 10, stale_spot: 20, sparse_window: 2}` — yani
**`stale_spot` en büyük atlama sebebi.** Kapının kapsaması bu sırada
%10,7'den %9,4'e düştü (panoda okundu).

Not: 13 dakikalık suskunluk bu koşumda `prices` için **eşi görülmemiş**;
koşum 1'de 6.052 saniyede 5.720 farklı fiyat damgası vardı (defterden
daha sürekli). Sebebin upstream mi yerel mi olduğu **ölçülmedi**; bulgu
sebep değil, **görünmezlik**.

## Bulgu B — Açılmamış market listede "bitti" yazıyor

**AÇIK.**

Ekran görüntüsü zamanı 21:45:38Z. `…-15m-1789164000` penceresi
**22:00-22:15Z**, yani 14 dakika sonra açılacak. Market listesinde
yazan: **`bitti`**.

`web/src/components/MarketList.jsx`:

```js
const live = nowMs >= startMs && nowMs < endMs;
…
{live ? mmss(remaining) : "bitti"}
```

`live` üç halin ikisini birden reddediyor: *henüz açılmadı* ve *kapandı*.
Etiket ikisine de "bitti" diyor. Aynı ekranda 1789163100 (21:45-22:00Z)
doğru şekilde `14:19` geri sayıyor, yani hata yalnızca **gelecek**
pencerelerde.

Somut sonucu var: pano açılışta ilk marketi seçiyor
(`rows.find(range_end > now)`) ve bu **gelecekteki** market oluyor;
`/api/fairvalue` o market için **0 nokta** döndürüyor. Yani panonun
varsayılan görünümü boş bir fair value grafiği — ve yanındaki etiket
"bitti" dediği için bu boşluk "market bitmiş, veri bu kadarmış" diye
okunur.

Bu turda **düzeltilmedi**: görev çıktısı kanıttır, özellik değil; ayrıca
düzeltme `web/dist`'in yeniden derlenmesini gerektirir.

## Bulgu C — Toplayıcıyı durdurmanın nazik yolu Windows'ta çalışmıyor

**AÇIK, düşük öncelikli.**

`kill -INT` (Git Bash PID'i ve Windows PID'i, ikisi de denendi) toplayıcıyı
durdurmadı; `taskkill /F` gerekti. `_amain`'in `KeyboardInterrupt` yolu ve
`_log_shutdown_wait()` + `archive.close()` **koşmadı**. `FLUSH_INTERVAL_S`
2 saniye olduğu için kayıp en fazla ~2 saniyelik tampon; yine de
"toplayıcıyı durdurup `resolve` koş" talimatının Windows'ta belgelenmiş
bir yolu yok.

## Bulgu D — Panoyu açmanın tek komutu yok

**AÇIK, belge kusuru.** §3.1. `--api` panoyu sunmuyor ve bu hiçbir yerde
yazmıyor; `http://127.0.0.1:8000/` sessizce 404 veriyor. Panonun bu
koşuma kadar hiç açılmamış olmasının en olası sebebi budur.

## Bulgu E — `1013 slow consumer` hâlâ görülüyor

**BİLİNEN, açık.** İki koşumda 6 kez. Bağlantı başına 8 token üst sınıra
yakın. Günlük satırı zaten `max_per_conn dusurulmeli` diyor. Veri kaybına
yol açmıyor (30 s geri çekilme + yeniden abonelik), ama her olayı
~10 saniyelik bir örnekleme boşluğuna çeviriyor (§2.2).

---

# 5. Bu turda yapılan düzeltmeler (hepsi belge/yorum düzeyinde)

1. **`polybot/api/server.py` — `_implied_prob_up` docstring'i tersti.**
   "aşağı token'ı 0,40'tan SATABİLMEK, yukarının 0,60'tan ALINABİLMESİ"
   yazıyordu; 0,40 **ask**'tir, yani cümle hem tarafı hem yönü ters
   çeviriyordu. Kod doğruydu (`down` → `(1-ask, 1-bid)`). Cümle düzeltildi
   ve dönüşün neden `ask`'i `bid` ucuna taşıdığı açıkça yazıldı.

2. **`polybot/api/server.py` — `_ReasonCapture` logger yarışı.**
   Koşul (`getEffectiveLevel() > WARNING`) iki eşzamanlı `_ReasonCapture`
   arasında **doğru** çalışıyor; kapsamadığı hal `calibration`'ın
   koşulsuz set/restore'u. Yarışın beş adımı adıyla yazıldı. Koşulu
   kaldırmak bunu **çözmez** (4. adım yine aynı yere döner); bu da yazıldı.
   Bugün hiçbir giriş noktası tetikleyici koşulu sağlamıyor.

3. **`polybot/store/schema.py` — `books` okuyucu notu.** Artık **üç**
   sebep sayıyor: (1) defter değişmedi, (2) ölü bağlantı parçası (90 s'ye
   kadar), (3) **abonelik yenilemesi** — bu koşumda ölçüldü, 33 boşluk /
   ~346 s, bütün token'ları birden vuruyor. `collector.py`'deki
   `sample_books_once` docstring'i de artık tek sebep iddia etmiyor.

4. **`scripts/verify_live.py` — süzgeçsiz `store.handle(msg)`.** Artık
   üretimdeki gibi parça süzgeci geçiriyor. Sebep: betik `stale_drops`
   sütununu basıyor ve süzgeçsiz ölçülen o sayı üretimdekiyle
   **karşılaştırılamaz** (abone olunmayan token'ların girdileri sayaca
   girer). `BookStore.handle` docstring'i de güncellendi.

---

# 6. Açık maddeler

| # | Madde | Durum |
|---|---|---|
| A | Spot beslemesi sessizce ölüyor; alarm yok, pano yeşil | **DÜZELTİLDİ** `5cc74a2` — §9.1 |
| B | Açılmamış market "bitti" görünüyor; varsayılan seçim boş grafik | **DÜZELTİLDİ** `16dd228` — §9.2 |
| C | Toplayıcının Windows'ta nazik durdurma yolu yok | **AÇIK** (ama artık `resolve` için durdurmak gerekmiyor — §9.4) |
| D | Panoyu açmanın tek komutu yok; `--api` `/` için 404 | **AÇIK** — §9.4 |
| E | `1013 slow consumer` (6 olay), her biri ~10 s örnekleme boşluğu | **AÇIK** |
| F | **Güvenilirlik eğrisinin kendisi hiç çizilmedi** — veri yok (§8'de 331/500) | **HÂLÂ DOĞRULANMADI** |
| G | Shadow PnL yolu hiç emir doldurmadı (`status=no_orders`) | **DOĞRULANMADI** |
| H | Walk-forward hiç kurulmadı (3 gözlem / 150 gerek) | **DOĞRULANMADI** |
| I | Kapsamanın %80'e çıkması | **CEVAPLANDI — §9.3: darboğazın tamamı Bulgu A'ydı** |
| J | Model karar anında doymuş olasılık üretiyor (σ ~1e-5); n=3 ile hüküm yok | **AÇIK SORU** |
| K | Bayat düşüşün tam sayısı bilinmiyor (günlük kısıtı: 1-99 arası görünmez) | **KABUL EDİLMİŞ** |

F, G ve H aynı kökten: **kapının istediği 500 tamamlanmış 15 dakikalık
market için ~125 saat kesintisiz koşum gerekir** (saatte 4 pencere ×
4 varlık = 16 market/saat; %80 kapsama şartıyla daha fazla). Bu koşum
1,7 saat sürdü.

---

# 7. Nasıl tekrar koşulur

```bash
# 1) Toplayıcı + API (uzun süre koşmalı)
nohup ./.venv/Scripts/python.exe -u -m polybot.collector --api > logs/collector.log 2>&1 &

# 2) Pano — AYRI kabuk, AYRI port (arka uç web/dist'i sunmuyor)
cd web && npm run preview -- --port 4173     # http://127.0.0.1:4173

# 3) Sonuçlar — TOPLAYICI DURMALI (DuckDB yazma kolu tekelci)
taskkill /PID <collector-pid> /T /F          # Windows'ta SIGINT çalışmıyor
./.venv/Scripts/python.exe -m polybot.resolve ; echo "cikis=$?"

# 4) Kanıt kapısı — toplayıcı yine durmalı
./.venv/Scripts/python.exe -m polybot.research.proof_gate --data-dir data ; echo "cikis=$?"

# 5) Toplayıcıyı geri başlat
```

`resolve` çıkış kodu **bit maskesidir**: `0` temiz, `1` tur eksik,
`4` çatışma/şema alarmı, `5` ikisi, `2` arşiv hiç açılamadı. Tek sayı
olarak okunmamalı.

---

# 8. Ek ölçüm — 2026-09-13 02:14 UTC (~28 saat kesintisiz koşum)

Toplayıcı ilk rapordan sonra durdurulmadı. Aşağıdakiler **canlı
endpoint'ten** okundu (arşiv kilidi toplayıcıda olduğu için doğrudan
sorgu yapılmadı); `python -m polybot.resolve` ve kanıt kapısı bu turda
**koşturulmadı**, çünkü ikisi de kilidi ister.

## 8.1 Spot beslemesi kendi kendine döndü — ama iz kalıcı

```
last_price_ts  2026-09-13T02:14:16Z   yas = 2,9 s
last_book_ts   2026-09-13T02:14:16Z   yas = 2,1 s
prices 349.111 | books 157.978.927 | dropped_total 0 | clob_restarts 29
```

Bulgu A'nın kesintisi **kendiliğinden** kapandı; müdahale edilmedi.
**Bu bulguyu geçersiz kılmaz, tersine tamamlar:** kesinti geçiciydi ve
tam da bu yüzden hiç kimse fark etmeden geçti. Kalıcı sonucu kanıt
kapısının dışlama sayacında duruyor — `stale_spot: 20` (§8.2). Yani
"görünmeyen" kesinti, ölçülebilir bir veri kaybına dönüştü ve o kayıp
artık geri alınamaz.

~28 saatte `dropped_total` hâlâ **0**.

## 8.2 Kanıt kapısının girdileri — 28 saat sonra

`/api/calibration?convention=twap_at_open`:

| | İlk rapor (1,7 saat) | Şimdi (~28 saat) |
|---|---|---|
| Tamamlanmış 15dk market | 28 | **484** |
| Ölçülebilen gözlem | 3 | **331** / 500 |
| **Kapsama** | **%10,7** | **%68,4** (gereken %80) |
| `sufficient` | false | **false** |
| `bins` | null | **null** |

Dışlama sebepleri (toplam 153):

| Sebep | İlk rapor | Şimdi | Şimdiki pay |
|---|---|---|---|
| `no_ticks` | — (yoktu) | **66** | %13,6 |
| `no_strike` | 7 | 27 | %5,6 |
| `one_sided_book` | 6 | 23 | %4,8 |
| `stale_spot` | — (yoktu) | **20** | %4,1 |
| `no_resolution` | 8 | 8 | %1,7 |
| `sigma_far_from_realized` | — (yoktu) | 5 | %1,0 |
| `stale_book` | 4 | 4 | %0,8 |

## 8.3 İlk okumam fazla kötümserdi — düzeltiyorum

§1.1'de `one_sided_book` (6) ve `stale_book` (4) için "uzun koşumla
çözülmez, 10/28 tek başına %80 şartını tehdit ediyor" yazmıştım.
**Oran olarak yanlış çıktı.** İkisi de mutlak sayıda ya sabit kaldı
(`stale_book` 4 → 4) ya da örnekten çok daha yavaş büyüdü
(`one_sided_book` %21 → %4,8). Kapsama %10,7'den %68,4'e çıktı.

Doğru olan kısım: bunlar **sıfırlanmadı**. Yanlış olan kısım: 28
marketlik bir örnekten oran çıkarmıştım — kapının kendi kararlarında
reddettiği şeyin aynısını yapmışım. Kaydı burada düzeltmek, ilk
cümleyi silmekten yeğdir.

**Yeni darboğaz başka:** `no_ticks` (66) tek başına en büyük sebep ve
ilk raporda **hiç görünmüyordu**. `stale_spot` (20) da öyle — o da
Bulgu A'nın kalıcı izi. İkisi birlikte 86, yani dışlananların %56'sı.
Kapsamayı %80'e çıkarmak için asıl bakılacak yer burası; `no_ticks`'in
kök nedeni bu turda **ölçülmedi**.

## 8.4 Hâlâ doğrulanmayanlar

F, G, H değişmedi: `bins` hâlâ `null` (331 < 500), yani **güvenilirlik
eğrisi bu turda da hiç çizilmedi**. Shadow PnL ve walk-forward için
kapı koşturulmadı. Bu satırlar "geçti" diye yazılamaz.

Kalan yol: 500 gözlem için ~%68 kapsamada kabaca 731 tamamlanmış market
gerekiyor; 484'teyiz ve saatte ~16 market geliyor. Yani **~15 saat daha**
kesintisiz koşum — kapsama düşmezse.

---

# 9. Düzeltme turu — 2026-09-12/13 (bu raporun sonrası)

§1-§8 `99dbed9` anındaki durumu anlatır. Aşağıdakiler o raporun
**üzerine** yapılan işin sonucudur; bu belgenin kendisi bir gün boyunca
bayat kaldı ve şimdi düzeltiliyor.

## 9.1 Bulgu A düzeltildi — ve boyutu ölçtüğümden çok daha büyüktü

`5cc74a2`. Benim raporladığım **29 dakika 23 saniye** bir **alt sınırdı**:
iki nokta örneğinden çıkarılmıştı. Arşivin tamamı taranınca gerçek boyut:

| | Benim ölçtüğüm | Arşivden ölçülen |
|---|---|---|
| En uzun suskunluk | 29 dk 23 sn | **6.990 s = 1 sa 56 dk** |
| Etkilenen sembol | (bakılmadı) | **dördü birden** |
| Koşumun ne kadarı | (hesaplanmadı) | **%30,4** (71.392 s'nin 21.690'ı) |

Kök neden de benim tahminimden keskin çıktı: sunucu ping'lere **cevap
veriyordu**, bu yüzden `ping_interval` hiç ateşlenemedi; akış ancak
sunucu bağlantıyı **iki saatte bir** kapatınca geri geldi (loglardaki
`RTDS baglandi` damgaları tam iki saat arayla).

Üç yerde düzeltildi — üçü de aynı şeklin ("iki durum tek duruma çöküyor,
görünen sakin olanı") ayrı bir kopyasıydı:

1. `rtds.stream`: `recv` artık `SILENCE_TIMEOUT_S` (60 sn) zaman aşımıyla
   bekleniyor. **Sessizlik de bir kopuştur** ve KENDİ log satırını yazar
   ("soket AÇIK ama akış ÖLÜ") — `RTDS koptu` ile aynı cümleye düşseydi
   log ağı suçlar, gerçek arıza hiç adlandırılmazdı.
2. `feed_status()`: fiyat tarafının hiçbir ölçüsü yoktu. Artık
   `price_symbols_silent`, `silent_price_symbols`, `price_silent_s` ve
   eşiği ayrı alanlar. `price_silent_s = None` "hiç tick gelmedi"
   demektir, "az önce geldi" (`0.0`) değil.
3. Pano başlığı: `last_book_ts ?? last_price_ts` — benim işaret ettiğim
   satır. Karar `lib/feed.js`e taşındı (JSX'i `node --test` koşmuyordu,
   yani orada sınanamıyordu) ve iki besleme **ayrı** soruluyor: "spot
   beslemesi sustu" / "defter akışı durdu" / ikisi birden için "veri
   durdu". FeedStrip'e spot hücresi eklendi.

**Kapsamayı geriye dönük kurtarmaz:** ölü bir beslemenin yazmadığı tick
yoktur. §8.2'deki `stale_spot: 20` o kaybın kalıcı izidir.

## 9.2 Bulgu B düzeltildi

`16dd228`. Üç hal (açılmadı / sürüyor / bitti) vardı, kod ikisini
tanıyordu. Varsayılan seçim de düzeltildi — liste `range_end`e göre
sıralı olduğu için "bitişi gelecekte olan ilk market" tam da açılmamış
olana düşüyordu.

## 9.3 Açık madde I cevaplandı: darboğazın TAMAMI Bulgu A'ydı

§8.3'te "yeni darboğaz `no_ticks` (66) + `stale_spot` (20), kök nedeni
bu turda ölçülmedi" demiştim. Ölçüldü:

> 316 marketin 113'ü (66 `no_ticks`, 27 `no_strike`, 20 `stale_spot`)
> düşüyor ve **113'ünün 113'ü** kendi karar penceresinde 60 saniyeden
> uzun bir besleme boşluğuyla açıklanıyor — **açıklanmayan SIFIR.**

Yani ayrı sebepler sandığım üç kalem tek bir arızaydı: susan spot
beslemesi. §8.3'te "yeni darboğaz başka" yazmıştım; **değildi.**

### 9.3.1 DÜZELTME — yukarıdaki "113'ünün 113'ü" DÜZYAZIYDI ve ÇÜRÜDÜ

Yukarıdaki alıntı bu belgeye yazıldığında **commit edilmiş hiçbir
sorguya dayanmıyordu.** Sonradan `polybot/research/coverage_audit.py`
yazıldı, commit edildi ve canlı arşive karşı koşturuldu. İddia
tutmadı:

> Birinci koşum (384 market, 234 ölçüldü, kapsama %60,9):
> **113 / 150** düşüş feed boşluğuyla açıklandı. 31 market bir
> kesintiden GELMEYEN bir sebeple düştü, 6 market kesinti ailesinden
> geldi ama kendi akışında boşluk BULUNMADI.

Yani orijinal iddia **paydayı kendi lehine seçmişti**: açıklayabildiği
113'ü sayıp "113'ün 113'ü" demişti. Açıklanamayan 37 market
sayılmamıştı.

Denetim aracının kendisinde de aynı sınıftan bir kusur çıktı: boşluğu
`[karar - vol_lookback_s, karar]` aralığında ölçüyordu, oysa
`no_strike` **`range_start`'tan ÖNCEKİ** tick'lere bağlıdır
(`strike_from_ticks`). 15dk markette bu iki aralık ~5 dakika ayrıdır.
Yani araç **bir aralığı ölçüp başka bir aralığın sorusunu
cevaplıyordu.** Düzeltildikten sonra (`REASON_WINDOWS` tablosu: her
sebep kendi bağlı olduğu aralıkta ölçülür):

> İkinci koşum (392 market, 245 ölçüldü, kapsama %62,5):
> **117 / 147** açıklandı. `no_strike` açıklanamayan **4 → 0**.
> "İddia tutmuyor" **6 → 2**.
> Kalan 30 açıklanamayanın TAMAMININ adı olan bir sebebi var:
> 20 gerçek tek taraflı defter (market mikroyapısı, kusur değil),
> 8 zamanlama kaynaklı `no_resolution`, 2 σ guard'ı.

**Sonuç:** darboğazın BÜYÜK KISMI Bulgu A'ydı, ama **TAMAMI değildi**.
§9.3'ün başlığı ("darboğazın TAMAMI") fazla iddialıdır; doğrusu
"%78'i" (117/150). Ayrıca bu iddiaya dayanan **%57,3 kapsama tavanı
geçersizdir** — kapsama zaten %62,5'e, sonra %67,6'ya çıktı.

Ders, bu belgenin kendi konusuyla aynı: **bir sayı, onu üreten sorgu
commit edilmeden iddia edilmemeli.** Tavan iddiası bir gün boyunca
düzyazıya dayandı ve yanlıştı.

## 9.4 `resolve` artık toplayıcıyı durdurmayı gerektirmiyor

`b3b7856` + `9720460`. `resolutions` tablosunu artık **toplayıcının
kendisi** periyodik dolduruyor (varsayılan periyot marketlerin en uzun
ufkundan türüyor: 900 sn, `--resolve-interval`). Elle koşturma yolu
kapanmadı, yalnızca **zorunlu olmaktan çıktı** — ve elle yol hâlâ
toplayıcı dururken koşar, çünkü DuckDB yazma kolu tekelci.

Bu, §1.2'deki "arşiv kilidi için toplayıcı 170 saniye durduruldu"
adımını ve §7'deki koşum talimatını **geçersiz kılar**. Doğrusu
`README.md`de.

Ölçülen gerekçe: elle koşumdan önce **1548 markete karşılık 76 sonuç**
vardı — yani kapsama `no_resolution` yüzünden sessizce düşüyordu.

## 9.5 Bu belgenin kendi kusuru

Bu rapor `99dbed9`'da doğruydu ve bir gün boyunca öyle kaldı yazdığı
için değil, kimse ona bakmadığı için. §8'i düzeltmelerin **üzerine**
ekledim ve "Bulgu A AÇIK — en öncelikli" satırını, o bulgu çoktan
kapanmışken tazeledim.

Projenin kuralının belgelere de işlediği yer burası: **düzeltilmiş bir
arıza ile açık bir arıza aynı cümleye düşerse, okuyan kişi sakin olanı
değil YANLIŞ olanı alır.** Başa konan uyarı bunun içindir.
