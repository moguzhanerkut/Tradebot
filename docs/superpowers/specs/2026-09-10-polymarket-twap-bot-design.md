# Polymarket TWAP Dijital Opsiyon Botu — Tasarım Dokümanı

**Tarih:** 2026-09-10
**Durum:** Onaylandı, uygulama planı bekliyor
**Önceki proje:** Binance Futures botu (`legacy/` altına taşınacak)

---

## 1. Amaç

Polymarket'in 15 dakikalık kripto "Up or Down" marketlerinde, **TWAP ile kapanan dijital opsiyonun koşullu olasılığını** hesaplayıp piyasa fiyatıyla arasındaki farktan yararlanan bir sistem kurmak.

Sistem üç şeyi yapar:
1. Canlı veriyi kaybetmeden arşivler
2. Arşivden fiyatlama modelini kalibre eder ve doğrular
3. Model kanıtlanırsa canlı işlem açar

Kanıtlanmazsa canlıya çıkmaz. Bu bir tercih değil, tasarımın kapısıdır (bkz. Bölüm 8).

## 2. Neden bu strateji

Eski proje bir LSTM'e "BTC yükselecek mi?" diye sordu ve `-0.0022` gürültüsü aldı. Bu soru çözülmemiş bir sorudur.

Bu proje farklı bir soru soruyor: **"TWAP penceresinin bir kısmı zaten gerçekleşmişken, bu binary opsiyonun teorik fiyatı nedir?"** Bu soru kapalı formda çözülür.

15 dakikalık market son **60 saniyenin ortalamasıyla** kapanır. Pencerenin 40 saniyesi geçtiğinde kapanış değerinin üçte ikisi kilitlenmiştir. Grafiğe bakan bir insan "hâlâ her şey olabilir" görür; hesap yapan bir bot kalan varyansı tam olarak bilir. Edge'in kaynağı budur — tahmin değil, mekanik.

**Neden 15dk, 5dk değil:** 5 dakikalık marketler daha kalabalık ve daha çok latency yarışı. Ev interneti + GoodbyeDPI katmanıyla o yarışa giremeyiz. 15 dakika daha uzun ufuk demek, latency'nin ağırlığı azalır, matematiğin ağırlığı artar. Günde ~96 market açılır — model doğrulaması için haftalar değil günler yeter.

## 3. Kapsam dışı (YAGNI)

Aşağıdakiler bilinçli olarak **yapılmayacak**:

| Dışarıda | Neden |
|---|---|
| Binance entegrasyonu | Chainlink zaten resolution kaynağı. Vekil feed sapma riski ekler, iş yükü artırır. |
| VPS / uzak deployment | Laptop + GoodbyeDPI ile erişim doğrulandı. |
| Redis | Tek asyncio process yeterli. Profil ölçümü gerektirirse eklenir. |
| MySQL / XAMPP | Analitik iş yükü; DuckDB doğru araç. |
| LSTM / Transformer sinyal üretimi | Fiyatlama kapalı formda. GPU volatilite kalibrasyonunda kullanılır. |
| İstatistiksel arbitraj, pairs trading | Farklı proje. Odağı dağıtır. |
| Latency arbitrajı | Türkiye'den kazanılamaz. |
| 5dk marketlerde işlem | Arşivlenir (bedava, aynı WS), işlem yapılmaz. |
| Rust / C++ | 15dk ufukta Python fazlasıyla yeterli. |

## 4. Mimari

Tek makine, üç bağımsız çalışan süreç:

```
┌─────────────────────────────────────────────────────────────┐
│  net/  Bağlantı Muhafızı (GoodbyeDPI süpervizör + sağlık)   │
│        Kopma → tüm alt sistemlere "TRADE YASAK" sinyali      │
└────────────────────────┬────────────────────────────────────┘
                         │
     ┌───────────────────┼───────────────────┐
     ▼                   ▼                   ▼
┌─────────┐      ┌──────────────┐    ┌──────────────┐
│ COLLECT │      │   RESEARCH   │    │   LIVE       │
│ (7/24)  │      │ (elle, GPU)  │    │ (Faz 4+)     │
├─────────┤      ├──────────────┤    ├──────────────┤
│ gamma   │      │ kalibrasyon  │    │ quoting      │
│ rtds    │─────▶│ walk-forward │───▶│ risk/kill    │
│ clob_ws │ arşiv│ vol modeller │kanıt│ mutabakat    │
└────┬────┘      └──────────────┘    └──────────────┘
     │                   ▲                   │
     ▼                   │                   ▼
┌──────────────────────────────────────────────────┐
│  store/  DuckDB + Parquet (tek doğruluk kaynağı) │
└──────────────────────┬───────────────────────────┘
                       ▼
        ┌──────────────────────────┐
        │  api/ FastAPI  →  web/   │
        │  React + lightweight-charts│
        └──────────────────────────┘
```

**COLLECT** ile **LIVE** ayrı süreçler. Collector'ın çökmesi işlem motorunu düşürmez; işlem motorunun çökmesi veri kaybettirmez.

## 5. Bileşenler

Her bileşen: *ne yapar / arayüzü / bağımlılığı*.

### 5.1 `net/` — Bağlantı Muhafızı
- **Ne yapar:** GoodbyeDPI'ı mod `-2` ile çalışır tutar, ölürse yeniden başlatır. Bilinen endpoint'lere periyodik sağlık yoklaması yapar. Bağlantı bozulduğunda global `trading_allowed = False` bayrağı çeker.
- **Arayüz:** `ConnectionGuard.is_healthy() -> bool`, `await guard.wait_healthy()`
- **Bağımlılık:** yok (en alt katman)
- **Neden kritik:** Sistemin tek hata noktası burası. Sessizce kopan bir DPI katmanı, açık pozisyonla kör kalmak demektir.

### 5.2 `feed/gamma.py` — Market Keşfi
- **Ne yapar:** Yeni açılan 15dk/5dk marketleri bulur, `clobTokenIds`, aralık başlangıç/bitişini çıkarır.
- **Kritik detay:** Gamma'nın `endDate` ve `closed` alanları bu marketlerde **güvenilmez**. Otoriter zamanlama slug'daki unix epoch'tur: `btc-updown-15m-1789152300`. Kod bunu slug'dan parse eder, `endDate`'e güvenmez.
- **Arayüz:** `discover_markets(assets, horizons) -> list[Market]`

### 5.3 `feed/rtds.py` — Chainlink Fiyat Akışı
- **Ne yapar:** `wss://ws-live-data.polymarket.com` üzerinden `crypto_prices` topic'ine abone olur. Bu **resolution kaynağının kendisidir** — vekil değil.
- **Arayüz:** `async for tick in rtds.stream("BTC/USD")`
- **Faz 1'de ölçülecek açık soru:** Feed'in güncelleme frekansı. 60 saniyelik TWAP penceresi için saniyede ~1 tick yeterli; daha seyrekse alternatif kaynak gerekir. Bu yüzden feed arayüzü **soyut tutulur** (`PriceFeed` protokolü) — ikinci bir kaynak eklemek gerekirse maliyeti düşük olsun, ama şimdi eklenmeyecek.

### 5.4 `feed/clob_ws.py` — Emir Defteri
- **Ne yapar:** `wss://ws-subscriptions-clob.polymarket.com/ws/market` üzerinden abone olunan token'ların defterini canlı tutar. Snapshot + delta birleştirme, sıra numarası boşluğu tespiti.
- **Arayüz:** `book.best_bid()`, `book.best_ask()`, `book.depth(n)`

### 5.5 `store/` — Arşiv
- **Ne yapar:** Her şeyi kaybetmeden yazar. Sıcak yol Parquet'e append, sorgu katmanı DuckDB.
- **Şema (üç tablo):**
  - `markets` — market_id, slug, asset, horizon, range_start, range_end, twap_window_s, token_up, token_down
  - `prices` — ts, source, symbol, price
  - `books` — ts, token_id, side, price, size, seq
  - `resolutions` — market_id, outcome, settled_twap, resolved_at
- **Neden bu kadar erken:** Polymarket geçmiş emir defteri verisi satmıyor. Bugün toplamazsak yarın backtest edecek verimiz yok.

### 5.6 `pricing/` — Fiyatlama Motoru

Projenin kalbi. TWAP penceresinin `w` kadarı geçmişken:

```
locked  = pencerede şimdiye kadar gözlenen ortalama       (kesin bilinen)
strike  = aralık başındaki Chainlink fiyatı               (kesin bilinen)
τ_eff   = kalan belirsizliğin etkin varyans süresi

P(Up) = Φ( (w·locked + (1-w)·E[S_kalan] − strike) / ((1-w)·σ·√τ_eff) )
```

Tahmin edilen **tek** girdi `σ`. Üç aday model karşılaştırılır:
1. EWMA gerçekleşen volatilite
2. Gün-içi volatilite mevsimselliği (saat bazlı profil)
3. GARCH(1,1)

- **Arayüz:** `price_up(market, now, price_history) -> float`  (0–1 arası olasılık)
- **Bağımlılık:** sadece `store` (geçmiş) ve saat. Ağ bağımlılığı yok → saf fonksiyon, birim testi kolay.
- **GPU'nun yeri:** Volatilite modeli seçimi ve hiperparametre taraması. Canlı yolda tensör yok.

### 5.7 `shadow/` — Simülatör
- **Ne yapar:** Polymarket'in testnet'i **olmadığı için** bizim testnet'imiz. Arşivi replay eder, "şu anda şu emri koysaydım ne olurdu" sorusunu cevaplar.
- **Modellenenler:** ücret formülü `fee = shares × feeRate × p × (1−p)`, maker kuyruk pozisyonu, kısmi dolum, adverse selection (kotanın bayatlaması).
- **Arayüz:** `ShadowEngine.replay(strategy, date_range) -> ShadowResult`

### 5.8 `api/` + `web/` — Arayüz
- FastAPI backend, WebSocket ile canlı push. React + Vite + Tailwind + `lightweight-charts`.
- **Ekranlar:** canlı emir defteri, fair value ve piyasa fiyatı üst üste, TWAP penceresi geri sayımı, kalibrasyon grafiği, shadow PnL, bağlantı sağlık durumu.
- Terminal log izleme yok.

## 6. Veri akışı

```
Gamma (5 dk'da bir)  ──▶ yeni market keşfi ──▶ store.markets
                                │
                                ▼
                        CLOB WS aboneliği ──▶ store.books
                                                    │
RTDS (sürekli) ──────────────────────────▶ store.prices
                                                    │
                                                    ▼
                                          pricing.price_up()
                                                    │
                              ┌─────────────────────┴──────────────┐
                              ▼                                    ▼
                     shadow (Faz 2-3)                       live (Faz 4)
```

## 7. Hata yönetimi

Prensip: **belirsizlik = işlem yok.**

| Durum | Davranış |
|---|---|
| GoodbyeDPI öldü | `trading_allowed=False`, yeniden başlat, kotaları çek |
| RTDS feed bayat (>5sn tick yok) | Fiyatlama durur, açık kotalar iptal |
| CLOB WS seq boşluğu | Defter geçersiz, snapshot yeniden çek |
| Gamma 403 / rate limit | Üstel geri çekilme; keşif dursa da mevcut marketler etkilenmez |
| Cloudflare 403 | Tarayıcı User-Agent header'ı zorunlu (bilinen tuzak) |
| Süreç çöktü | Collector ve Live bağımsız; biri diğerini düşürmez |

Eski projenin `RuntimeError: no running event loop` hatası, kapanışta async temizliğin senkron bağlamda yapılmasından geliyordu. Yeni kod her süreçte tek bir `asyncio.run()` ve düzgün `try/finally` kapanış kullanır.

## 8. Kanıt kapısı — canlıya çıkış şartları

Faz 4 (gerçek para) **ancak** şunlar sağlanırsa başlar:

1. **Kalibrasyon:** Brier skoru piyasa fiyatının Brier skorunu yenmeli. Model %70 dediğinde gerçekten ~%70 olmalı.
2. **Örneklem:** En az **500 tamamlanmış 15dk market** üzerinde ölçüm.
3. **Maliyet sonrası:** Shadow PnL, ücretler ve slippage düşüldükten sonra pozitif.
4. **Walk-forward:** Eğitim penceresi dışında da tutmalı — geçmişe uydurma olmamalı.

Bu şartlar tutmazsa canlıya çıkılmaz ve bu bir başarısızlık değil, sistemin doğru çalışmasıdır. Eski proje bu kapıyı hiç kurmadığı için para riskine girdi.

## 9. Test stratejisi

TDD uygulanır. Kritik test alanları:

- **`pricing/`** — saf fonksiyonlar, bilinen girdilerle analitik doğrulama. `w=0` (pencere başlamamış) ve `w=1` (tamamen kilitli) uç durumları. `w=1`'de olasılık 0 veya 1 olmalı.
- **`feed/gamma.py`** — slug parse'ı; bozuk/eksik `endDate`'e rağmen doğru zamanlama çıkarımı.
- **`feed/clob_ws.py`** — snapshot+delta birleştirme, seq boşluğu tespiti (kaydedilmiş mesaj dizileriyle).
- **`shadow/`** — ücret formülü bilinen değerlerle; `p=0.5`'te tepe, uçlarda sıfıra yaklaşma.
- **`net/`** — sağlık yoklaması başarısızlığında `trading_allowed` bayrağının düştüğü.

Ağ bağımlı testler kaydedilmiş fixture'larla çalışır; CI canlı API'ye bağlanmaz.

## 10. Fazlar

| Faz | İçerik | Para riski | Çıktı |
|---|---|---|---|
| **0** | GoodbyeDPI kalıcı kurulum + servis, bağlantı muhafızı, proje iskeleti, `legacy/` taşıma | Yok | Kararlı temel |
| **1** | Veri omurgası: gamma + rtds + clob_ws → store. Frontend'in ilk hali (canlı izleme) | Yok | Biriken arşiv |
| **2** | Fiyatlama motoru + shadow simülatör | Yok | Fair value hesabı |
| **3** | Kalibrasyon, walk-forward, GPU vol taraması → **kanıt kapısı** | Yok | Geç/kal kararı |
| **4** | Hesap açma, fonlama, canlı quoting, risk motoru, kill-switch | **Var** | Canlı sistem |

Faz 1 bir an önce başlamalı: arşiv birikmeden Faz 3 yapılamaz.

## 11. Açık riskler

| Risk | Etki | Azaltma |
|---|---|---|
| RTDS feed frekansı yetersiz çıkarsa | Fiyatlama hassasiyeti düşer | Faz 1'de ölçülür; `PriceFeed` soyut arayüzü alternatif kaynağı ucuzlatır |
| GoodbyeDPI katmanı 7/24 kırılgan | Açık pozisyonla kör kalma | Bağlantı muhafızı + "belirsizlik = işlem yok" prensibi |
| Bu marketler bot-yoğun | Edge ince olabilir | 15dk seçimi latency ağırlığını azaltır; kanıt kapısı gerçeği söyler |
| Adverse selection | Rebate gelirini silebilir | Shadow'da açıkça modellenir; Faz 4 öncesi ölçülür |
| Polymarket ülke kısıtı uygulayabilir | Faz 4 bloke olur | Faz 4'te hesap açılırken netleşir; Faz 0-3 etkilenmez |
| Market tipleri değişebilir (saatlikler kapandı) | Strateji geçersizleşir | Arşiv ve fiyatlama ufuktan bağımsız; parametre değişikliğiyle uyarlanır |
| Mevzuat / hukuki | Kullanıcı sorumluluğunda | Teknik kapsam dışı, kullanıcıya bildirildi |

## 12. Teknoloji yığını

- **Python 3.13** (kurulu), proje-içi venv
- `httpx` (REST), `websockets` (WS), `duckdb` + `pyarrow` (depolama), `numpy`/`scipy` (fiyatlama), `pytest` (test)
- `torch` — sadece `research/` içinde, GPU volatilite kalibrasyonu için
- **Frontend:** FastAPI + React + Vite + Tailwind + `lightweight-charts`
- **Ağ:** GoodbyeDPI 0.2.2 mod `-2`

## 13. Eski koddan ne kalıyor

Mimari fikirler kalıyor: asenkron feed handler yaklaşımı, ayrı risk motoru, kill-switch kavramı. **Kod kalmıyor.**

`tradebot_model.pth` (31MB) ve `training_cache.npz` (35MB) kullanılmıyor — gürültü öğrenmiş bir modelin ağırlıkları. Eski kod silinmez, `legacy/` altına taşınır ve referans olarak durur.
