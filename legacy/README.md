# Pure Python Advanced Crypto Trading & Statistical Arbitrage System

## 1. Mimari Felsefe ve Kısıtlamalar
Bu proje, yüksek frekanslı veri akışını ve ağır makine öğrenimi modellerini tamamen Python ekosisteminde, yerel donanım üzerinde çalıştıracak şekilde tasarlanmıştır.
* **Asenkron I/O:** Borsalarla olan tüm WebSocket ve REST API haberleşmeleri `asyncio` ve `aiohttp` kullanılarak non-blocking (bloke etmeyen) yapıda kurgulanmıştır.
* **İşlemci İzolasyonu:** Piyasayı dinleme, sinyal üretme ve emir iletme süreçleri `multiprocessing` ile farklı CPU çekirdeklerine dağıtılarak Python'ın GIL (Global Interpreter Lock) darboğazı aşılmıştır.
* **Donanım Optimizasyonu:** Model çıkarımları (inference) ve eğitim süreçleri CUDA üzerinden RTX 3060 GPU'suna devredilirken, 16GB RAM limitini korumak için veri akışı chunk (parçalı) mimarisiyle Redis üzerinden yönetilir.

## 2. Teknoloji Yığını (Tech Stack)
* **Ağ & API:** `asyncio`, `websockets`, `aiohttp`, `ccxt` (pro/async versiyonu).
* **Veri İçi Haberleşme (IPC):** `Redis` (Pub/Sub mimarisi ile modüller arası mikrosaniyelik veri aktarımı).
* **Veri Analizi & ML:** `Pandas`, `NumPy`, `PyTorch` (CUDA-enabled).
* **Veritabanı:** `MySQL` (XAMPP üzerinden yerel veri depolama).

## 3. Sistem Bileşenleri (Core Modules)

### 3.1. Market Feed Handler (Veri Toplayıcı) - `Asyncio`
Borsaların WebSocket kanallarına bağlanır. CPU'nun bir çekirdeğini tamamen bu işe ayırırız.
* **L2 Order Book Stream:** Binance, OKX gibi borsalardan anlık emir defteri güncellemelerini alır.
* **Veri Yayını:** Gelen JSON verilerini hızlıca parse edip doğrudan yerel Redis sunucusuna (Pub/Sub) fırlatır. Asla veriyi kendi içinde tutmaz, sadece ileticidir.

### 3.2. Arbitraj Motoru (Statistical Arbitrage) - `Multiprocessing`
Fiziksel ping (gecikme) dezavantajını ekarte eden, zekaya dayalı arbitraj stratejileri yürütür:
* **Funding Rate / Basis Arbitrage:** Sürekli vadeli işlem (Perp) ile Spot piyasa arasındaki fiyat farklarını ve fonlama oranlarını anlık tarar. Makas açıldığında risksiz delta-neutral (Örn: Spot al, Perp sat) pozisyonlar kurgular.
* **Pairs Trading (İkili Ticaret):** Koinler arasındaki tarihsel korelasyonu (örn: BTC/ETH) takip eder. Korelasyon geçici olarak bozulduğunda istatistiksel dönüş (mean-reversion) bekleyerek işlem açar.

### 3.3. Prediktif Alpha (ML/Trade) Motoru - `PyTorch + CUDA`
Sistemin yönsel ticaret (directional trade) yapan zeka katmanıdır. Doğrudan RTX 3060 6GB VRAM limitlerine göre optimize edilmiştir:
* **Model:** Zaman serisi tahmini için hafifletilmiş `LSTM` veya `Transformer` tabanlı ağlar. (VRAM'i taşırmamak için Batch Size değerleri düşük tutulur).
* **Feature Engineering:** Redis'ten akan canlı verilerden anlık RSI, MACD, Order Book Imbalance (Emir Defteri Dengesizliği) gibi özellikleri hesaplar ve GPU'ya tensör (tensor) olarak besler.
* **Sinyal Üretimi:** Model bir yükseliş veya düşüş öngördüğünde (threshold aşıldığında) eyleme geçilebilir bir AL/SAT sinyali üretir.

### 3.4. Execution & Risk Manager (OEMS) - `Asyncio`
Strateji ve Arbitraj motorlarından gelen sinyalleri toplayıp borsaya ileten nihai karargâhtır.
* **Concurrency:** Emirleri borsaya gönderirken asenkron REST API veya WebSocket kullanır, böylece bot diğer işlemleri yaparken emrin sonucunu beklemez.
* **Lokal Risk Kontrolü:** Maksimum açık pozisyon sayısı, günlük drawdown (düşüş) limiti ve donanımsal çökme ihtimaline karşı "Kill-Switch" (tüm pozisyonları acil kapatma) mekanizması içerir.

## 4. Donanım Kaynak Dağılımı (Hardware Utilization Plan)
* **CPU (8 Çekirdek / 16 Thread):**
  * Core 0-1: İşletim sistemi ve arka plan işlemleri.
  * Core 2: WebSocket Feed Handler (Piyasayı dinleme).
  * Core 3-4: Arbitraj Motoru hesaplamaları.
  * Core 5-6: Veri ön işleme ve Redis yönetimi.
  * Core 7: Order Execution (Emir iletimi ve risk yönetimi).
* **RAM (16GB):** Redis in-memory cache için ~2GB ayrılır. Geri kalanı işletim sistemi, Python işlemleri ve anlık Pandas DataFrame'leri arasında dinamik paylaştırılır.
* **GPU (RTX 3060 6GB):** PyTorch modellerinin canlı çıkarımı (inference) ve backtest sırasındaki model eğitimi için tam kapasite rezerve edilir.

## 5. Başlangıç Adımları
1. **Ortam Kurulumu:** Python 3.11+, Redis Server, CUDA Toolkit ve PyTorch kurulumu.
2. **Faz 1:** `asyncio` ve `websockets` kullanarak Binance Testnet L2 veri akışını Redis'e yazan scriptin kodlanması.
3. **Faz 2:** Redis'ten veriyi okuyup istatistiksel arbitraj hesaplayan fonksiyonların yazılması.
4. **Faz 3:** Toplanan verilerle PyTorch üzerinden model eğitimi.
5. **Faz 4:** Emir iletimi ve canlı test.