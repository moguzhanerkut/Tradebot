# Canlı Uçtan Uca Doğrulama

Bu belge iki katmandır ve ikisi de bilerek duruyor:

1. **Şu an geçerli olan durum** (aşağıdaki ilk bölüm).
2. **2026-09-10 koşumunun ham ölçümleri** - düzeltmeleri tetikleyen kanıt.
   Bu sayılar DÜZELTME ÖNCESİNE aittir ve her biri öyle etiketlenmiştir;
   silinmediler çünkü "neden böyle yazıldı" sorusunun tek cevabı onlar.

Buradaki her sayı ölçülmüştür; hiçbiri tahmin ya da beklenti değildir.
Ölçülemeyen yerde sayı değil "ölçülemedi" yazar.

---

# 1. Şu anki durum (dal başı `df49970` + son düzeltme turu)

**Özet: veri yolları çalışıyor, arşivleme kadansı da çalışıyor.**
2026-09-10 koşumunun üç ana bulgusu (kadans, olay döngüsünün bloke olması,
donmuş defterlerin taze damgayla yazılması) `3f36677` ve `df49970` ile
kapandı; son inceleme turunda çıkan tampon-sınırı varyantı da bu turda
kapatıldı.

| Konu | 2026-09-10 (düzeltme öncesi) | Şimdi |
|---|---|---|
| Defter örnekleme kadansı | **0,069 Hz** ölçüldü | turlar arası medyan boşluk **1,003 s** ölçüldü (bkz. §1.1) |
| Yazma yolu | `executemany`, ~218 satır/sn | pyarrow `INSERT..SELECT`, ~123.000 satır/sn |
| Yazımın koştuğu yer | asyncio olay döngüsü | `asyncio.to_thread` (ayrı iş parçacığı) |
| Donmuş defter | taze `ts` ile tekrar tekrar yazılıyordu | içerik değişmedikçe hiç yazılmıyor |
| Tampon sınırında düşen satır | dedup durumu "arşivlendi" demeye devam ediyordu | düşme görülünce dedup durumu sıfırlanır |
| Ölü CLOB parçası | hiçbir yerden görünmüyordu | parça ve token başına canlılık: log, `/api/health`, pano |
| Kalıcı satır kaybı | yalnızca log | `/api/health` → `collector.dropped_total` ve panoda |
| Pano saati | makinenin yerel saati (UTC+3), etiketsiz | UTC, etiketli |
| Test | 204 geçti | **243 geçti** |

## 1.1 Bu turun canlı koşumları (2026-09-10 23:46 – 23:59 UTC)

`python -m polybot.collector --api` iki kez koşturuldu (ayrı veri
dizinlerinde), sonra iptal ile graceful kapatıldı. GoodbyeDPI mod `-2` ikisi
boyunca da çalıştı (PID 20652). Her iki koşumda da 48 token / 6 bağlantı.

| Ölçüm | Koşum A (170 s) | Koşum B (240 s) |
|---|---|---|
| Örnekleme anı (`count(DISTINCT ts)`) | 158 | 218 |
| Kapsanan süre | 166,6 s | 236,0 s |
| Ortalama | **0,948 Hz** | **0,924 Hz** |
| Turlar arası **medyan** boşluk | **1,003 s** | **1,003 s** |
| 2 saniyeden uzun boşluk | 1 tane (10,1 s) | 2 tane (10,1 s + 10,1 s) |
| Bu boşluklar hariç kadans | — | **0,996 Hz** |
| Düşen satır (`dropped_total`) | 0 | 0 |
| Sessiz **parça** | (kural o koşumda token bazlıydı) | **0 / 6** |
| Sessiz **token** | 8 / 48 (t=45 s), 0 / 48 (t=160 s) | 2 / 48 (t=230 s) |
| `prices` / `books` / `trades` satırı | 669 / 261 627 / 1 026 | 570 / 364 267 / 1 348 |

**Kadans düzeltmesi tutuyor:** turlar arası medyan boşluk iki koşumda da
1,003 saniye. Ortalamayı 1 Hz'in altına çeken şey kadans değil, **abonelik
yenilemeleri**: her yenilemede örnekleme ~10,1 saniye satır üretmiyor.
Nedeni ölçüldü - yenileme önce eski akışı durduruyor (`_restart_clob` ->
`_stop`) ve `websockets` kapanış el sıkışması için varsayılan olarak 10
saniye bekliyor; o sırada hiçbir defter değişmediği için (doğru olarak)
hiçbir satır yazılmıyor. Koşum B'deki iki boşluk, keşfin token kümesini
değiştirdiği iki ana denk geliyor (23:55:54 ve 23:57:56). 5 dakikalık
marketler sürekli yenilendiği için bu, koşum başına birkaç kez oluyor:
**açık iş** (bkz. §4, madde 8).

**Token sessizliği arıza değil, parça sessizliği arıza.** Koşum A'da 48
token'ın 8'i 90 saniye boyunca tek mesaj üretmedi ama aynı parçadaki
kardeşleri akıyordu; o koşumdaki token bazlı kural bu yüzden aboneliği
yeniledi ve yenilemeden sonra 48 token'ın 48'i canlı göründü - yani sebep
ölü parça değil, **henüz işlem görmeyen market**: gelecek pencerelerin
token'ları abonelikte bir snapshot gönderip susuyor, defterleri gerçekten
değişmiyor ve arşiv doğru. Ölçüt bu yüzden parçaya çevrildi (bir bağlantının
TAMAMI susuyorsa açıklama tek: o bağlantı çalışmıyor). Koşum B bu kuralla
koştu: sessiz parça 0, sessizlik yüzünden yenileme 0, yenilemelerin üçü de
token kümesi değişikliğinden.

`/api/health` artık toplayıcı durumunu da taşıyor. Koşum B, t=230 s'deki
gerçek yanıt:

```json
{"ok":true,"markets":52,"prices":1154,"books":613821,"trades":2890,
 "last_price_ts":"2026-09-10T23:57:16Z",
 "last_book_ts":"2026-09-10T23:58:38.682455Z",
 "last_trade_ts":"2026-09-10T23:58:39.296000Z",
 "collector":{"tokens_tracked":48,"tokens_live":46,"tokens_silent":2,
  "silent_tokens":["38579974...","43307706..."],
  "shards_tracked":6,"shards_silent":0,"silence_threshold_s":30.0,
  "clob_streaming":true,"clob_restarts":3,"dropped_rows":{},
  "dropped_total":0,"sink_failures":{},"empty_discovery_cycles":0,
  "skipped_discovery_cycles":0}}
```

Kapanış her iki koşumda da temiz: `kapanis istendi (iptal)` ->
`arsiv kapatildi`, arada tek bir `arsive yazilamadi` satırı yok (öksüz
döngülerin kapalı arşive yazma arızası).

## 1.2 `books` tablosunu okuyacaklar için

- **Bir token için ardışık iki örnekleme anında satır olmaması "toplanmadı"
  değil, "defter değişmedi" demektir.** Toplayıcı defteri yalnızca içeriği
  (fiyat/boyut seviyeleri) en son arşivlenen görüntüden farklıysa yazar; bir
  boşluk boyunca geçerli defter, boşluktan önceki son satırdır. "Her saniye
  her token için satır olmalı" varsayan bir kapsama kontrolü yanlış sonuç
  verir; forward-fill gerekir. Ölçülen etki (`3f36677` sonrası, 150 saniyelik
  bir koşumda): 7.056
  olası örneğin 3.169'u yazıldı, 3.887'si (%55) değişmediği için atlandı.
- **Her boşluk "değişmedi" demek DEĞİLDİR: abonelik yenilemesi ~10 saniyelik
  gerçek bir kör nokta bırakır.** Toplayıcı token kümesi değiştiğinde CLOB
  aboneliğini yeniler; WebSocket kapanış el sıkışması yüzünden bu geçiş
  sırasında ~10,1 saniye boyunca hiçbir defter örneği alınmaz (§4 açık madde 8).
  O aralıkta defter gerçekten değişmiş olabilir ve forward-fill **yanlış**
  defteri yayar. 30 saniyelik bir TWAP penceresine karşı bu, pencerenin üçte
  birine kadar çıkabilir.

  **Ayırt etmenin yolu var:** "değişmedi" boşluğu tek bir token'da olur,
  yenileme boşluğu **tüm token'larda aynı anda**. Faz 2 okuyucusu, birden çok
  token'ın aynı `ts` aralığında birlikte sustuğu pencereleri tespit edip o
  aralıkları forward-fill etmek yerine **bilinmiyor** saymalıdır.

- **`seq` ile bayat satır ayıklanamaz.** Bu belgenin eski hali "Faz 2
  tüketicisi `ts - seq` farkına bakarak bayat satırları ayıklayabilir"
  diyordu; **bu yöntem her iki yönde de yanlıştır** ve artık geçersizdir:
  - `seq`, kaynağın (CLOB) kendi ms damgasıdır, bizim sayacımız değil.
    `OrderBook._accept_delta` zaman damgası **olmayan** bir güncellemeyi
    uygular ama `last_ts_ms`'i ilerletmez; ayrıca canlıda `snapshot esigi
    geri cekti` satırları görüldü. Yani **tazeyken de** `seq` geride
    kalabilir: gerçek bir değişikliği taşıyan satır "bayat" diye elenir.
  - Ters yönde: aynı milisaniyeli güncellemeler defteri değiştirir ama
    `seq`'i ilerletmez, yani küçük bir `ts - seq` farkı tazeliğin kanıtı
    değildir.
  - Düzeltme öncesi yazılmış satırların doğru çaresi filtre değil,
    **arşivi silmektir** (bkz. §1.3).

## 1.3 `data/polybot.duckdb` KARIŞIK DÖNEMLİ

Bu makinedeki mevcut arşiv dosyasında düzeltme öncesi ~24.000 satır (donmuş
defterler, taze zaman damgasıyla - [Bulgu 3](#bulgu-3)) ile düzeltme sonrası
satırlar bir arada duruyor ve ikisini güvenilir biçimde ayırmanın bir yolu
yok (§1.2). Dosya `.gitignore`'da olduğu için merge edilmiyor, ama Faz 2'nin
üzerine yazmaya devam edeceği dosya bu. **Gerçek toplamaya başlamadan önce
silinmelidir.**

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

# 2. 2026-09-10 koşumunun ölçümleri (düzeltme ÖNCESİ)

**Koşum tarihi:** 2026-09-10 22:25 – 22:40 UTC (yerel 2026-09-11 01:25 – 01:40, UTC+3)
**Commit:** `0eb6ded` + `scripts/verify_live.py`
**Makine:** Windows 11 Pro 26200, Python 3.13, proje venv'i
**Ağ önkoşulu:** GoodbyeDPI mod `-2` çalışıyordu (PID 20652), **koşum boyunca hiç durmadı.**

Bu bölümün tamamı `0eb6ded` üzerinde ölçülmüştür. a/b/c/d adımları (veri
yolları) o gün de geçti ve bugün de geçerli; **arşiv bölümü ve Bulgu 1/2/3
ise artık geçmiştir** - düzeltilmiş durum §1'dedir.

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
5 dakikalık bir markette TWAP penceresinin (30 sn) %1'idir. **Bu madde hâlâ
açıktır.**

Binance 1 dakikalık mum kapanışı karşılaştırması **bu koşumda yeniden
yapılmadı**: proje kısıtı gereği Binance'e istek atılmıyor. "RTDS değerleri
Binance 1dk mum kapanışlarıyla birebir eşiyor" ifadesi **daha önceki elle
yapılmış bir ölçümdür**, bu belgede yeniden doğrulanmamıştır.

## 2.1 Toplayıcı koşumu ve arşiv (düzeltme ÖNCESİ)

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

### Defter örnekleme kadansı — O KOŞUMDA KALDI (Bulgu 1, sonradan düzeltildi)

| Ölçüm | Beklenen | **O gün ölçülen** | Bugün (koşum B) |
|---|---|---|---|
| Farklı `ts` sayısı | ~247 | **17** | 218 |
| Örnek/sn | 1,000 Hz | **0,069 Hz** | **0,924 Hz** (yenileme boşlukları hariç 0,996) |
| Turlar arası **medyan** boşluk | 1,00 s | **15,42 s** | **1,003 s** |
| Kapsanan süre | — | 246,7 s | 236,0 s |
| Farklı token | — | 48 | 48 |

Turlar arası boşluklar (o gün): `8,2 / 19,5 / 17,9 / 17,7 / 17,3 / 15,7 /
15,5 / 15,2 / 15,9 / 15,0 / 15,5 / 15,8 / 15,5 / 15,6 / 15,7 / 10,8` saniye.

Yani o gün: **mesaj başına yazılmıyordu** (iyi haber, on binlerce `ts` yok)
ama **1 Hz'de de yazılmıyordu** — 15 kat yavaş.

## 2.2 Arayüz — GEÇTİ

**Toplayıcı içinde barındırılmış (`--api`), arşiv canlı yazılırken:** tüm
endpoint'ler `HTTP 200` ve dolu JSON döndü.

```json
{"ok":true,"markets":24,"prices":944,"books":54306,"trades":223,
 "last_price_ts":"2026-09-10T22:33:07Z",
 "last_book_ts":"2026-09-10T22:33:07.560766Z",
 "last_trade_ts":"2026-09-10T22:30:00.521000Z"}
```

(Yanıt o gün `collector` alanını taşımıyordu; bugünkü hali §1.1'de.)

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

**Test suite (o gün):** `pytest -q` -> **204 passed**, 2 uyarı (üçüncü parti
deprecation), 18,39 s. **Bugün: 243 passed.**

---

# 3. Beklenenden farklı çıkanlar

## Bulgu 1

### Defter örnekleme kadansı 1 Hz değil, 0,065 Hz — kök neden `executemany`

> **DURUM: ÇÖZÜLDÜ** (`3f36677`). Yazma yolu pyarrow `INSERT..SELECT`'e
> taşındı; bugün ölçülen kadans 1,003 Hz. Aşağıdaki sayılar düzeltme öncesine
> aittir ve değişikliğin gerekçesidir.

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
doğruluyor**. Kadans döngüsü çalışıyordu; tek bir turu bitiremiyordu.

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
**parametre bağlama** yolunda. O günkü `flush()` tam olarak bu yolu
kullanıyordu:

```python
self._con.executemany("INSERT INTO books VALUES (?,?,?,?,?,?)", self._books)
```

O günkü tasarım yorumu "1 Hz'de ~50 token x ~100 seviye = ~5.000 satır/sn"
diyordu. Ölçülen kapasite **218 satır/sn** — varsayım ~23 kat iyimser çıkmış.

**Çözüm ölçülerek seçildi.** Aynı 3 360 satır, temiz bağlantıda:

| yol | süre | hız |
|---|---|---|
| `executemany` (o günkü) | 15,724 s | 214 satır/s |
| tek `INSERT`, çok satırlı `VALUES` | 7,840 s | 429 satır/s |
| **`pyarrow` register + `INSERT..SELECT`** | **0,143 s** | **23 485 satır/s** |

pyarrow yolu **110 kat** hızlı ve `pyarrow>=18` zaten `pyproject.toml`'da
bağımlılık olarak duruyordu; `3f36677` bu yolu uyguladı.

**Ölçek notu:** arıza market sayısıyla büyüyordu. 8 token'da tur ~560 satır
(~2,6 sn, yine 1 sn bütçesinin üstünde); yapılandırmadaki 48 token'da 15 kat
aşım.

## Bulgu 2

### Yazma yolu olay döngüsünde koştuğu için tüm süreci durduruyor

> **DURUM: ÇÖZÜLDÜ** (`3f36677`). `Archive.flush()` artık
> `asyncio.to_thread` ile ayrı bir iş parçacığında koşuyor ve otomatik flush
> sıcak yoldan kaldırıldı (`flush_every=0`).

`sample_books_once()` ve `Archive.flush()` senkron ve **asyncio olay
döngüsünde** çalışıyordu. Bulgu 1'deki 15,5 saniye, o süre boyunca **her şeyi**
durduruyordu. 180 saniyelik koşumda gözlenen sonuçlar:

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

**Bu bulgunun en tehlikeli yanı: loglar suçu ağa atıyordu.** GoodbyeDPI koşum
boyunca kesintisiz çalıştı ve doğrudan koşturulan `verify_live.py` aynı
dakikalarda Gamma'dan 0,73 sn'de cevap aldı. "Bağlantı bozuldu" satırlarının
hiçbiri gerçek bir ağ arızası değildi.

## Bulgu 3

### Donmuş defterler arşive TAZE zaman damgasıyla yazıldı

> **DURUM: ÇÖZÜLDÜ** (`3f36677`, `df49970` ve son turdaki tampon-sınırı
> düzeltmesi). Defter yalnızca **içeriği** değiştiyse yazılır; `seq`'e
> bakılmaz. Tampon sınırında satır düşerse dedup durumu sıfırlanır, yani
> "düşürülmüş bir değişiklik" bir daha "defter değişmedi" diye okunamaz.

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

**O koşumun arşivinde ~24 000 satır bayat veri, taze zaman damgasıyla
duruyor** ve bu satırlar hâlâ `data/polybot.duckdb` içinde (§1.3).

**Bu belgenin eski hali burada `ts - seq` ile ayıklama öneriyordu; o öneri
GERİ ÇEKİLDİ** — neden yanlış olduğu §1.2'de. Düzeltme öncesi satırların
çaresi arşivi silmektir.

## Bulgu 4

### RTDS zaman damgası gecikmesi negatif — **HÂLÂ AÇIK**

Bkz. [d) Kaynak kimliği](#d-kaynak-kimliği). -0,017 ile -0,286 saniye arası
negatif gecikme ölçüldü. Yerel saat kayması mı sunucu ön-damgalaması mı
olduğu **bu koşumla ayırt edilemedi**; NTP referansı gerekiyor. Faz 2'nin
strike karşılaştırması için çözülmesi gerekir. Bu faz veri topladığı için
engelleyici değil.

## Bulgu 5

### `price_change` zaman damgaları token başına monoton değil — TASARIM GEREĞİ

Toplayıcı koşumunda 234 uyarı satırının neredeyse tamamı
`bayat guncelleme atildi`. Örnek:
`ts=1789079351836 < esik 1789079351853` — 17 milisaniye geriye gitmiş.

Bu, `OrderBook._accept_delta`'nın **tasarlandığı gibi çalıştığını** gösteriyor
(`seq` alanı olmadığı için tek koruma bu). Ancak sıklık, CLOB zaman
damgalarının normal işleyişte bile token başına monoton **olmadığını**
söylüyor. Sayaçlar tek tokende 1000'i aştı. **Faz 2'de sıralama bu alana
güvenmemeli** - `ts` kullanılmalı (§1.2).

Ayrıca `snapshot esigi geri cekti` satırları da görüldü (ör.
`1789079368081 -> 1789079363370`), yani `apply_snapshot`'ın eşiği geri çekme
yolu da canlıda gerçekten tetikleniyor.

## Bulgu 6

### `tick_size_change` canlı olarak görülmedi — HÂLÂ DOĞRULANMADI

60 saniyelik CLOB penceresinde hiç gelmedi. Kod bu tipi ele alıyor ve önceki
yakalamalarda görüldüğü not edilmiş, ama **bu koşumda doğrulanamadı.**

---

# 4. Faz 2'ye devredilen işler

| # | İş | Durum |
|---|---|---|
| 1 | `Archive.flush()`'ı pyarrow `INSERT..SELECT`'e taşı | **BİTTİ** (`3f36677`) |
| 2 | Arşiv yazımını olay döngüsünden çıkar | **BİTTİ** (`3f36677`) |
| 3 | Defterin gerçekten değiştiğini kontrol et, değişmediyse yazma | **BİTTİ** (`3f36677`, içerik karşılaştırması - `seq` değil) |
| 4 | Mevcut `books` satırlarını bayat/taze diye ayıkla | **İPTAL** - `ts - seq` yöntemi yanlış (§1.2); doğrusu arşivi silmek (§1.3) |
| 5 | RTDS negatif gecikmesini NTP referansıyla çöz | **AÇIK** (Orta) |
| 6 | Kadans için regresyon testi (N token -> tur süresi bütçesi) | **AÇIK** (Orta) |
| 7 | `tick_size_change`'i canlı doğrula | **AÇIK** (Düşük) |
| 8 | Abonelik yenilemesinin ~10 saniyelik maliyetini kaldır (eskiyi durdurmadan yenisini aç, ya da `close_timeout`u kıs) | **AÇIK** (Orta, §1.1'de ölçüldü) |

Arşivlenen veri artık fiyatlama için kullanılabilir durumda; tek şart, **§1.3
gereği karışık dönemli mevcut dosyanın silinmiş olması.**
