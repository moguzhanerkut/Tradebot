# Canlı Uçtan Uca Doğrulama

**Koşum tarihi:** 2026-09-10 22:25 – 22:40 UTC (yerel 2026-09-11 01:25 – 01:40, UTC+3)
**Commit:** `0eb6ded` + `scripts/verify_live.py`
**Makine:** Windows 11 Pro 26200, Python 3.13, proje venv'i
**Ağ önkoşulu:** GoodbyeDPI mod `-2` çalışıyordu (PID 20652), **koşum boyunca hiç durmadı.**

Bu belge Faz 2'nin başlangıç noktasıdır. Buradaki her sayı ölçülmüştür; hiçbiri
tahmin ya da beklenti değildir. Ölçülemeyen yerde sayı değil "ölçülemedi" yazar.

**Özet sonuç: veri yolları çalışıyor, arşivleme kadansı ÇALIŞMIYOR.**
Keşif, RTDS, CLOB ve arayüz beklendiği gibi; ancak defter örnekleme kadansı
1 Hz yerine **0,065 Hz** ölçüldü ve bunun sonucunda arşive **donmuş defterler
taze zaman damgasıyla** yazıldı. Ayrıntı: [Bulgu 1](#bulgu-1) ve
[Bulgu 3](#bulgu-3).

---

## Nasıl tekrar koşulur

```bash
# a, b, c, d adımları (canlı ağ, ~2,5 dakika)
./.venv/Scripts/python.exe scripts/verify_live.py --seconds 60

# Toplayıcıyı kendiniz koşturduktan SONRA arşiv özeti
./.venv/Scripts/python.exe scripts/verify_live.py --archive
```

`--archive` toplayıcı **kapalıyken** koşturulmalı: DuckDB dosya kilidi süreç
dışı ve tekelcidir.

---

## a) Keşif — GEÇTİ

`gamma.discover()` tek turda **0,73 saniyede 24 market** döndürdü
(4 varlık x 2 ufuk x 3 pencere).

| Ölçüm | Değer |
|---|---|
| Bulunan market | 24 |
| `range_end` **gelecekte** olan | **24 / 24** |
| **Şu an işlem gören** (`range_start <= now < range_end`) | **8 / 24** |
| Keşif süresi | 0,73 s |

Kalan 16 market `gelecek` durumunda ve bu **doğru**: `_WINDOW_COUNT = 3`
gereği şimdiki pencere + sonraki 2 pencere önceden alınıyor.

Örnek (bitişe kalan süreyle):

```
btc-updown-15m-1789078500    900s     245.2s  ISLEMDE
btc-updown-5m-1789079100     300s     245.2s  ISLEMDE
...
btc-updown-5m-1789079400     300s     545.2s  gelecek
btc-updown-15m-1789080300    900s    2045.2s  gelecek
```

**`discover()`'ın ~24 saat ileriyi döndürme arızası tekrarlamıyor.** Marketler
sayılmakla kalmadı, pencerelerinin gerçekten açık olduğu ayrıca doğrulandı.

Gamma `limit` kırpması da doğru ele alınmış: istekler varlık başına
gruplanıyor ve her istek `limit=6` ile 6 slug soruyor, yani sessiz 20'de
kırpma sınırına hiç yaklaşılmıyor.

## b) RTDS fiyat akışı — GEÇTİ

60 saniye dinlendi. Abonelik `filters` alanı **göndermeden** yapıldı.

| Ölçüm | Değer |
|---|---|
| Ham WS frame | 361 |
| Tick üreten frame | 360 (**%99,7**) |
| Ayrıştırılan toplam tick | 360 |
| Toplam hız | **6,00 tick/sn** |
| Sembol sayısı | 6 |

Sembol başına **tam olarak 1,00 tick/sn** — altı sembolün altısı da:

| sembol | tick | tick/sn | son fiyat |
|---|---|---|---|
| btcusdt | 60 | 1,00 | 77114,0100 |
| ethusdt | 60 | 1,00 | 2454,7000 |
| solusdt | 60 | 1,00 | 99,8900 |
| xrpusdt | 60 | 1,00 | 1,3531 |
| bnbusdt | 60 | 1,00 | 714,6500 |
| dogeusdt | 60 | 1,00 | 0,0841 |

Ayrıştırılamayan tek frame, sunucunun abonelikten hemen sonra gönderdiği boş
frame; `parse_price_message` onu beklendiği gibi sessizce boş liste olarak
geçiyor.

Not: toplayıcı yalnızca `config.assets` içindeki 4 sembolü arşivliyor
(`btc/eth/sol/xrp`); `bnb` ve `doge` akışta geliyor ama istemci tarafında
süzülüyor. Arşivdeki `prices` tablosunda 4 farklı sembol görülmesi bu yüzden
doğrudur.

## c) CLOB emir defteri — GEÇTİ

Şu an işlem gören 4 marketin **8 token**'ına tek bağlantıdan abone olundu
(ölçülmüş `1013 slow consumer` sınırı), 60 saniye dinlendi.

| Ölçüm | Değer |
|---|---|
| Ham WS frame | 54 121 |
| Toplam mesaj | **54 128** |
| Hız | **902,1 mesaj/sn** |
| `1013 slow consumer` | **görülmedi** |

Mesaj tipi dağılımı:

| event_type | adet | oran |
|---|---|---|
| `price_change` | 53 143 | %98,2 |
| `book` | 674 | %1,2 |
| `last_trade_price` | 311 | %0,6 |
| `tick_size_change` | **0** | — |

`tick_size_change` bu pencerede **hiç gelmedi**; kodda ele alınıyor ama bu
koşumda canlı olarak doğrulanamadı.

8 token'ın **8'inde de** defter oluştu ve en iyi alış/satış üretildi.
Up/Down çiftlerinin tümleyen olması ayrıca doğruladı (ör. `0,76 / 0,24` ve
`0,77 / 0,23` — ikisi de 1,00'e tamamlanıyor, ikili market için beklenen):

```
token (ilk 20)          seviye         best_bid         best_ask   bayat
91720157013952264694   76b/23a   0.7600 x 4945.3   0.7700 x 96.8       0
77969232450518405973   23b/76a     0.2300 x 96.8 0.2400 x 4945.3       0
40175138977307641384   23b/76a    0.2300 x 562.3   0.2400 x 112.8       0
50332307228431468840   76b/23a    0.7600 x 112.8   0.7700 x 562.3       0
```

Bu 60 saniyelik pencerede `stale_drops` **sıfır**. (Toplayıcı koşumunda,
6 bağlantı x 48 token yükü altında sıfır değildi — bkz. [Bulgu 5](#bulgu-5).)

Önceki ölçüm 2 token için ~252 mesaj/sn demişti; buradaki 8 token için
902 mesaj/sn, token başına ~113 mesaj/sn ile aynı büyüklük sırasında.

## d) Kaynak kimliği — ÖLÇÜLDÜ, BİR SORU AÇIK

Arşivlenen kaynak etiketi: `polymarket_rtds` (doğru: `chainlink` değil).

| sembol | son değer | `payload.timestamp` (UTC) | gecikme |
|---|---|---|---|
| btcusdt | 77114,0100 | 2026-09-10T22:28:06.000Z | **-0,172 s** |
| ethusdt | 2454,7000 | 2026-09-10T22:28:06.000Z | -0,017 s |
| solusdt | 99,8900 | 2026-09-10T22:28:06.000Z | -0,230 s |
| xrpusdt | 1,3531 | 2026-09-10T22:28:06.000Z | -0,286 s |
| bnbusdt | 714,6500 | 2026-09-10T22:28:06.000Z | -0,073 s |
| dogeusdt | 0,0841 | 2026-09-10T22:28:06.000Z | -0,046 s |

İki gözlem:

1. **`payload.timestamp` her zaman tam saniye sınırında** (`:06.000`). RTDS
   değerleri saniye başına damgalıyor.
2. **Gecikme NEGATİF** (-0,017 s ile -0,286 s arası): mesaj, kendi zaman
   damgasının işaret ettiği andan *önce* bu makineye ulaşıyor.

Negatif gecikme iki şeyden biri olabilir ve **bu koşum ikisini ayırt
edemez**: (a) yerel saat ~0,3 sn ileri, ya da (b) sunucu değeri bir sonraki
saniye sınırına önceden damgalıyor. Ayırmak için bir NTP referansı gerekir.
**Faz 2 strike karşılaştırması yapmadan önce bu çözülmelidir**; 0,3 saniye,
5 dakikalık bir markette TWAP penceresinin (30 sn) %1'idir.

Binance 1 dakikalık mum kapanışı karşılaştırması **bu koşumda yeniden
yapılmadı**: proje kısıtı gereği Binance'e istek atılmıyor. "RTDS değerleri
Binance 1dk mum kapanışlarıyla birebir eşiyor" ifadesi **daha önceki elle
yapılmış bir ölçümdür**, bu belgede yeniden doğrulanmamıştır.

---

## 2. Toplayıcı koşumu ve arşiv

`python -m polybot.collector --api` **180 saniye** koşturuldu, sonra graceful
(iptal -> `archive.close()`) kapatıldı. 24 market, **48 token**, 6 bağlantı
(8'erli parçalar).

### Dört tablonun satır sayısı — GEÇTİ

| tablo | satır |
|---|---|
| `markets` | **24** |
| `prices` | **1 028** |
| `books` | **56 861** |
| `trades` | **223** |

`trades` sıfır değil — o pencerede gerçek işlem geçti, ayrıca doğrulandı.

### Defter örnekleme kadansı — **KALDI** (Bulgu 1)

| Ölçüm | Beklenen | **Ölçülen** |
|---|---|---|
| Farklı `ts` sayısı | ~247 | **17** |
| Örnek/sn | 1,000 Hz | **0,069 Hz** |
| Turlar arası ortalama boşluk | 1,00 s | **15,42 s** |
| Kapsanan süre | — | 246,7 s |
| Farklı token | — | 48 |

Turlar arası boşluklar: `8,2 / 19,5 / 17,9 / 17,7 / 17,3 / 15,7 / 15,5 / 15,2 /
15,9 / 15,0 / 15,5 / 15,8 / 15,5 / 15,6 / 15,7 / 10,8` saniye.

Yani: **mesaj başına yazılmıyor** (iyi haber, on binlerce `ts` yok) ama
**1 Hz'de de yazılmıyor** — 15 kat yavaş.

## 3. Arayüz — GEÇTİ

**Toplayıcı içinde barındırılmış (`--api`), arşiv canlı yazılırken:** tüm
endpoint'ler `HTTP 200` ve dolu JSON döndü.

```json
{"ok":true,"markets":24,"prices":944,"books":54306,"trades":223,
 "last_price_ts":"2026-09-10T22:33:07Z",
 "last_book_ts":"2026-09-10T22:33:07.560766Z",
 "last_trade_ts":"2026-09-10T22:30:00.521000Z"}
```

`/api/book/<token>` canlı olarak **48 bid / 47 ask** döndürdü.

**Ayrı süreçte (`uvicorn ... app_factory --factory`), arşiv boştayken:**
brief'teki imza **çalıştı**, beş endpoint de `HTTP 200`:

| endpoint | sonuç |
|---|---|
| `/api/health` | 200, `markets:24 prices:1028 books:56861 trades:223` |
| `/api/markets?limit=2` | 200, 2 market, token id'leriyle |
| `/api/prices?symbol=btcusdt&limit=3` | 200, 3 tick |
| `/api/trades?limit=2` | 200, 2 işlem (`0.48 x 20.65 BUY`) |
| `/api/book/<token>` | 200, **47 bid / 47 ask** |

**Frontend derlemesi:** `npm run build` başarılı — 30 modül, 402,91 kB JS
(gzip 128,45 kB), 709 ms.

Tarayıcı ekran görüntüsü alınmadı; endpoint çıktıları kanıt olarak kullanıldı.

**Test suite:** `pytest -q` -> **204 passed**, 2 uyarı (üçüncü parti
deprecation), 18,39 s.

---

# Beklenenden farklı çıkanlar

## Bulgu 1

### Defter örnekleme kadansı 1 Hz değil, 0,065 Hz — kök neden `executemany`

**Belirti:** 246,7 saniyede 1 Hz'de ~247 örnekleme anı olmalıydı; 17 oldu.

**Kök neden — ağ olmadan, çevrimdışı kanıtlandı.** Bir örnekleme turu
48 token x ~70 seviye = **3 360 satır** yazıyor. `Archive` yazma yolunun
maliyeti izole olarak ölçüldü:

```
tur  1   15.629s   3360 satır
tur  2   15.615s   3360 satır
...
tur 10   15.345s   3360 satır

tur başına ortalama: 15.455s
ulaşılabilen kadans: 0.065 Hz
```

Canlı arşivde ölçülen 0,069 Hz ile çevrimdışı ölçülen 0,065 Hz **birbirini
doğruluyor**. Kadans döngüsü çalışıyor; tek bir turu bitiremiyor.

**Yavaşlık nerede?** Disk değil, OneDrive değil, antivirüs değil:

```
A)  :memory:  executemany                          9.278s (      362 satır/s)
A2) :memory:  INSERT..SELECT (bağlama yok)         0.004s (  748 213 satır/s)
B)  TEMP disk executemany                         15.398s (      218 satır/s)
B2) TEMP disk INSERT..SELECT (bağlama yok)         0.003s (1 169 224 satır/s)
C)  PROJE dizini (OneDrive) executemany           15.609s (      215 satır/s)
```

Aynı dosyaya `INSERT..SELECT` **saniyede 1,17 milyon satır** yazıyor;
`executemany` **saniyede 218 satır**. Fark 5000 kat ve tamamen DuckDB'nin
**parametre bağlama** yolunda. `polybot/store/writer.py::flush()` tam olarak
bu yolu kullanıyor:

```python
self._con.executemany("INSERT INTO books VALUES (?,?,?,?,?,?)", self._books)
```

`writer.py`'deki tasarım yorumu "1 Hz'de ~50 token x ~100 seviye = ~5.000
satır/sn" diyor. Ölçülen kapasite **218 satır/sn** — varsayım ~23 kat
iyimser çıkmış.

**Çözüm mevcut ve ucuz.** Aynı 3 360 satır, temiz bağlantıda:

| yol | süre | hız |
|---|---|---|
| `executemany` (mevcut) | 15,724 s | 214 satır/s |
| tek `INSERT`, çok satırlı `VALUES` | 7,840 s | 429 satır/s |
| **`pyarrow` register + `INSERT..SELECT`** | **0,143 s** | **23 485 satır/s** |

pyarrow yolu **110 kat** hızlı ve `pyarrow>=18` zaten `pyproject.toml`'da
bağımlılık olarak duruyor. (Bu bir öneridir; bu görevde **kod
değiştirilmemiştir**.)

**Ölçek notu:** arıza market sayısıyla büyüyor. 8 token'da tur ~560 satır
(~2,6 sn, yine 1 sn bütçesinin üstünde); yapılandırmadaki 48 token'da 15 kat
aşım.

## Bulgu 2

### Yazma yolu olay döngüsünde koştuğu için tüm süreci durduruyor

`sample_books_once()` ve `Archive.flush()` senkron ve **asyncio olay
döngüsünde** çalışıyor. Bulgu 1'deki 15,5 saniye, o süre boyunca **her şeyi**
durduruyor. 180 saniyelik koşumda gözlenen sonuçlar:

- **`127.0.0.1`'e `httpx.ConnectTimeout`.** t=110 sn'deki endpoint yoklaması
  *localhost'a* bağlanamadı. Ağ değil; döngü bloke.
- **Gamma keşif istekleri `httpx.ConnectTimeout`** — dört varlığın dördü de
  (`btc` 01:30:47, `eth` 01:31:34, `sol` 01:32:04, `xrp` 01:33:06). Bir keşif
  turu **sıfır market** döndürdü ve C3 ERROR'u tetikledi:
  `kesif hicbir market dondurmedi (ardisik 1 tur)`.
- **Guard sağlık yoklaması iki kez düştü** ->
  `ERROR polybot.net.guard: baglanti bozuldu - islem yasak`.
- **CLOB parçaları tekrar tekrar koptu**, hep `~31 sn` ayakta kaldıktan
  sonra: `ConnectionClosedError: no close frame received or sent`. Bu,
  `ping_interval=20` + `ping_timeout=20` keepalive'ının döngü bloke olunca
  patlaması.

**Bu bulgunun en tehlikeli yanı: loglar suçu ağa atıyor.** GoodbyeDPI koşum
boyunca kesintisiz çalıştı ve doğrudan koşturulan `verify_live.py` aynı
dakikalarda Gamma'dan 0,73 sn'de cevap aldı. "Bağlantı bozuldu" satırlarının
hiçbiri gerçek bir ağ arızası değildi.

## Bulgu 3

### Donmuş defterler arşive TAZE zaman damgasıyla yazıldı

`collector.py` docstring'inin "bayat veri arşive canlı veri diye girer - bu
projede çöken bir süreçten daha kötüdür" diye uyardığı senaryo **gerçekleşti.**

Bulgu 2 yüzünden CLOB bağlantıları koparken defterler bellekte dondu, ama
1 Hz döngüsü onları yazmaya devam etti. 22:31:03 – 22:32:51 arası **7 ardışık
örnekleme turu**:

| kontrol | sonuç |
|---|---|
| İncelenen örnekleme anı | 7 |
| Farklı defter içeriği | **1** |
| Defterler birebir aynı mı | **Evet** |
| Her turda satır sayısı | 3 479 (değişmedi) |
| `seq` (kaynağın ms damgası) | **1789079401066** (hiç değişmedi) |

`seq` sabit 1789079401066 = **22:30:01 UTC**. Yani 22:32:51'de yazılan satır,
22:30:01'deki defteri taşıyor ama `ts` alanı 22:32:51 diyor.

**Arşivde ~24 000 satır bayat veri, taze zaman damgasıyla duruyor.**

**Tek kurtarıcı ayrıntı:** `seq` alanı gerçeği söylüyor. Faz 2 tüketicisi
`ts - seq` farkına bakarak bayat satırları ayıklayabilir. Faz 2'ye giren her
sorgu bunu yapmalı; `books` tablosu **olduğu gibi güvenilir değildir.**

## Bulgu 4

### RTDS zaman damgası gecikmesi negatif — çözülmemiş

Bkz. [d) Kaynak kimliği](#d-kaynak-kimliği). -0,017 ile -0,286 saniye arası
negatif gecikme ölçüldü. Yerel saat kayması mı sunucu ön-damgalaması mı
olduğu **bu koşumla ayırt edilemedi**; NTP referansı gerekiyor. Faz 2'nin
strike karşılaştırması için çözülmesi gerekir.

## Bulgu 5

### `price_change` zaman damgaları token başına monoton değil

Toplayıcı koşumunda 234 uyarı satırının neredeyse tamamı
`bayat guncelleme atildi`. Örnek:
`ts=1789079351836 < esik 1789079351853` — 17 milisaniye geriye gitmiş.

Bu, `OrderBook._accept_delta`'nın **tasarlandığı gibi çalıştığını** gösteriyor
(`seq` alanı olmadığı için tek koruma bu). Ancak sıklık, CLOB zaman
damgalarının normal işleyişte bile token başına monoton **olmadığını**
söylüyor. Sayaçlar tek tokende 1000'i aştı. Faz 2'de sıralama bu alana
güvenmemeli.

Ayrıca `snapshot esigi geri cekti` satırları da görüldü (ör.
`1789079368081 -> 1789079363370`), yani `apply_snapshot`'ın eşiği geri çekme
yolu da canlıda gerçekten tetikleniyor.

## Bulgu 6

### `tick_size_change` canlı olarak görülmedi

60 saniyelik CLOB penceresinde hiç gelmedi. Kod bu tipi ele alıyor ve önceki
yakalamalarda görüldüğü not edilmiş, ama **bu koşumda doğrulanamadı.**

---

# Faz 2'ye devredilen işler

| # | İş | Öncelik |
|---|---|---|
| 1 | `Archive.flush()`'ı `executemany`'den pyarrow `INSERT..SELECT`'e taşı (110x) | **Yüksek** |
| 2 | Arşiv yazımını olay döngüsünden çıkar (`asyncio.to_thread` / ayrı yazıcı) | **Yüksek** |
| 3 | Defterin gerçekten değiştiğini kontrol et; `seq` değişmediyse yazma | **Yüksek** |
| 4 | Mevcut `books` satırlarını `ts - seq` ile bayat/taze diye ayıkla | **Yüksek** |
| 5 | RTDS negatif gecikmesini NTP referansıyla çöz | Orta |
| 6 | Kadans için regresyon testi (N token -> tur süresi bütçesi) | Orta |
| 7 | `tick_size_change`'i canlı doğrula | Düşük |

**1 ve 2 çözülmeden arşivlenen veri fiyatlama için kullanılamaz.** Şu anki
haliyle `books` tablosu 15 saniyede bir örneklenmiş ve bir kısmı donmuş
defter içeriyor; TWAP kalibrasyonu bu veriyle sessizce yanlış sonuç verir.


---

# Arşivi okuyacaklar için: `books` tablosunda boşluk ne demek

> Bu not, Bulgu 1/2/3 düzeltildikten sonra (commit `3f36677`) eklendi.

`books` tablosunda bir token için **ardışık iki örnekleme anında satır
olmaması "toplanmadı" değil, "defter değişmedi" demektir.** Toplayıcı defteri
yalnızca içeriği (fiyat/boyut seviyeleri) en son arşivlenen görüntüden
farklıysa yazar; bir boşluk boyunca geçerli defter, boşluktan önceki son
satırdır.

Yani:

- "her saniye her token için satır olmalı" varsayan bir kapsama kontrolü
  **yanlış sonuç verir**; okurken forward-fill gerekir.
- Ölçülen etki: 150 saniyelik canlı koşumda 7 056 olası örneğin 3 169'u
  yazıldı, 3 887'si (%55) değişmediği için atlandı.

Bu, Bulgu 3'ün (donmuş defterin taze `ts` ile tekrar tekrar yazılması)
düzeltmesidir. Kural `polybot/collector.py::Collector.sample_books_once`
içinde, aynı uyarı `polybot/store/schema.py` ve `Archive.write_book`
docstring'inde de duruyor.
