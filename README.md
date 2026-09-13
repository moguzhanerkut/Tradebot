# polybot

Polymarket'in 5 ve 15 dakikalık kripto **"Up or Down"** marketlerini
arşivleyen toplayıcı. Emir defteri, fiyat akışı ve gerçekleşen işlemler
boşluksuz biçimde yerel bir DuckDB dosyasına yazılır.

Amaç, bu marketleri **daha sonraki bir fazda** TWAP ile kapanan dijital
opsiyonlar olarak fiyatlayabilmek için gereken veriyi biriktirmektir.

## Bu fazın kapsamı

**Yapar:**

- Gamma API'den açık 5/15dk market pencerelerini keşfeder (`markets`).
- Polymarket RTDS'ten varlık fiyat tick'lerini arşivler (`prices`).
- CLOB WebSocket'inden emir defterini bellekte tutar ve sabit **1 Hz**
  kadansla arşivler (`books`), gerçekleşen işlemleri de yazar (`trades`).
- İsteğe bağlı, salt okunur bir pano sunar (`--api`).

**YAPMAZ - ve bilerek yapmaz:**

- **Emir göndermez.** Kod tabanında emir gönderen, imzalayan ya da cüzdan
  bağlayan hiçbir yol yoktur; bu fazda eklenmemelidir.
- Sinyal üretmez, model eğitmez, backtest koşmaz, pozisyon/risk yönetmez.
- Redis, MySQL, ccxt, PyTorch kullanmaz. (Projenin terk edilmiş ilk halinin
  mimarisi `legacy/` altındadır; oradaki hiçbir modül `polybot` tarafından
  import edilmez.)

## Kurulum

Python 3.13+ ve proje venv'i:

```bash
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -e ".[dev]"
```

## Ön koşul: GoodbyeDPI

Türkiye'den Polymarket'e erişim SNI tabanlı DPI ile engelli; GoodbyeDPI
çalışmadan bu makineden **hiçbir istek ulaşmaz** (toplayıcı çalışıyor
görünür ama arşiv boş kalır).

- Kullanılan mod **`-2`**: ölçümde %100 başarılı. `-1`, `-3`, `-6` da %100
  ölçüldüğü için izin listesindedir. **`-5` kullanılmaz** (%58 başarı,
  `INVALID_SESSION_ID`), `-4` ve `-9` tamamen başarısızdır.
- Toplayıcı açılışta `tools/goodbyedpi/x86_64/goodbyedpi.exe`'yi kendisi
  başlatmayı dener, ama WinDivert sürücüsü yönetici yetkisi ister: ekranda
  bir **UAC istemi** belirir ve cevaplanmadan bağlantı açılmaz. Zaten çalışan
  bir örnek varsa yenisi başlatılmaz.
- Çalışıp çalışmadığı: `Get-Process goodbyedpi`.

## Çalıştırma

```bash
# yalnızca toplayıcı
./.venv/Scripts/python.exe -m polybot.collector

# toplayıcı + salt okunur pano (http://127.0.0.1:8000)
./.venv/Scripts/python.exe -m polybot.collector --api
```

Kapatmak için Ctrl+C: tamponda bekleyen satırlar diske yazılır. UAC istemi
ekranda duruyorsa kapanış bir süre asılabilir (bkz. kapanış logu).

Ortam değişkenleri: `POLYBOT_DATA_DIR` (varsayılan `data`), `POLYBOT_API`,
`POLYBOT_API_HOST`, `POLYBOT_API_PORT`. Bozuk bir port değeri toplayıcıyı
öldürmez; uyarı basılıp varsayılana düşülür.

### Pano

Pano toplayıcı **sürecinin içinde** barınır (`--api`): DuckDB dosya kilidi
süreç dışı ve tekelcidir, canlı arşivi okumanın başka yolu yoktur.
Toplayıcı kapalıyken boşta duran arşiv ayrı bir süreçten de okunabilir:

```bash
./.venv/Scripts/python.exe -m uvicorn polybot.api.server:app_factory --factory
```

Arayüz kaynağı `web/` altındadır (`npm run dev` / `npm run build`).
Panodaki bütün saatler **UTC**'dir.

## Arşiv

Dosya: **`data/polybot.duckdb`** (git'e girmez). Tablolar: `markets`,
`prices`, `books`, `trades`, `resolutions`.

`resolutions` tablosunu **toplayıcının kendisi** periyodik olarak doldurur
(varsayılan periyot marketlerin en uzun ufkundan türer: 900 saniye,
`--resolve-interval` ile değiştirilir). Elle koşturmaya gerek YOKTUR;
panodaki **Sonuç toplama** hücresi son turun ne yaptığını yazar.

Elle koşturma yolu kapanmadı — ama toplayıcı DURURKEN koşar, çünkü DuckDB
yazma kolu süreç dışı ve tekelcidir:

```bash
./.venv/Scripts/python.exe -m polybot.resolve     # toplayıcı DURURKEN
```

UMA çözümü market bitiminden ~1 dakika sonra geldiği için tur, bitişinin
üzerinden 30 dakika geçmemiş marketleri sormaz. İki yol AYNI kodu koşar
(`polybot/resolve.py`); tek fark arşiv çağrılarının nerede koştuğudur.

Bu tablo kalibrasyonun tek referansıdır: dolmazsa kanıt kapısının
kapsaması `no_resolution` yüzünden sessizce düşer (ölçüldü: elle koşumdan
önce 1548 markete karşılık 76 sonuç vardı).

Bu arşivi okuyacaklar için iki kritik nokta:

1. **`books` tablosundaki boşluk "toplanmadı" değil, "defter değişmedi"
   demektir.** Toplayıcı defteri yalnızca içeriği (fiyat/boyut seviyeleri)
   en son arşivlenen görüntüden farklıysa yazar; bir boşluk boyunca geçerli
   defter, boşluktan önceki son satırdır. Okurken forward-fill gerekir.
2. **Ama her boşluk "değişmedi" demek değildir.** Abonelik yenilendiğinde
   (token kümesi değişince) WebSocket kapanış el sıkışması ~10 saniyelik
   gerçek bir kör nokta bırakır ve o aralıkta defter gerçekten değişmiş
   olabilir. Ayırt etmek mümkün: "değişmedi" boşluğu tek token'da olur,
   yenileme boşluğu tüm token'larda aynı anda. Birlikte susan pencereleri
   forward-fill etmeyin. Ayrıntı: `docs/LIVE_VERIFICATION.md` §1.2.
3. **`seq` bizim sayacımız değil**, kaynağın (CLOB) kendi milisaniye zaman
   damgasıdır ve token başına monoton olmayabilir. Sıralama için `ts`
   kullanın.

> **Mevcut `data/polybot.duckdb` dosyası KARIŞIK DÖNEMLİDİR.** İçinde
> düzeltmelerden önce yazılmış ~24.000 satır (donmuş defterler, taze zaman
> damgasıyla) ile düzeltme sonrası satırlar bir arada duruyor ve ikisini
> birbirinden ayırmanın güvenilir bir yolu yok. **Gerçek toplamaya
> başlamadan önce bu dosya silinmelidir**; toplayıcı yeni ve boş bir arşiv
> yaratır.

## Testler

```bash
./.venv/Scripts/python.exe -m pytest -q
```

Ağ kullanılmaz. Canlı doğrulama ayrı ve **elle** koşturulur (GoodbyeDPI
gerektirir):

```bash
./.venv/Scripts/python.exe scripts/verify_live.py --seconds 60
./.venv/Scripts/python.exe scripts/verify_live.py --archive   # toplayıcı KAPALIYKEN
```

Son canlı koşumun ölçümleri: `docs/LIVE_VERIFICATION.md`.

## Dizin düzeni

```
polybot/      toplayıcı (feed/, store/, net/, api/, core/)
web/          salt okunur pano (React + Vite)
scripts/      elle koşturulan canlı doğrulama
docs/         spec, plan, canlı doğrulama ölçümleri
tests/        pytest (ağsız)
legacy/       projenin terk edilmiş ilk hali - hiçbir yerden import edilmez
```
