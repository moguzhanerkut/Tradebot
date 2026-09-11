"""DuckDB tablo semasi. Arsiv tek dogruluk kaynagidir.

MIGRATION YOK - dikkat: `CREATE TABLE IF NOT EXISTS` var olan bir dosyaya YENI
KOLON EKLEMEZ. Buraya bir kolon eklendiginde eski bir `polybot.duckdb` sessizce
eski semayla acilmaya devam eder ve yazim "kolon yok" diye patlar. Sema
degistiginde arsiv dosyasi silinip bastan toplanir (README, Arsiv basligi).
"""

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS markets (
        market_id     VARCHAR,
        slug          VARCHAR PRIMARY KEY,
        asset         VARCHAR,
        horizon_s     INTEGER,
        range_start   TIMESTAMPTZ,
        range_end     TIMESTAMPTZ,
        twap_window_s INTEGER,
        token_up      VARCHAR,
        token_down    VARCHAR,
        -- twap_lookback_s: market'in KENDI cryptoMarketConfig'inden okunan
        -- otoriter pencere. Konfig tasimayan event'lerde NULL kalir;
        -- twap_window_s ise o durumda sabit ufuk tablosundan doldurulur.
        -- Ikisi ayri tutulur ki kalibrasyon bir marketin penceresinin
        -- olculmus mu yoksa varsayilmis mi oldugunu ayirt edebilsin.
        twap_lookback_s   INTEGER,
        resolution_source VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS prices (
        ts     TIMESTAMPTZ,
        source VARCHAR,
        symbol VARCHAR,
        price  DOUBLE
    )
    """,
    # BU TABLOYU SORGULAYACAKLAR ICIN - veri kumesinin en sasirtici ozelligi:
    # bir token icin ARDISIK iki ornekleme aninda satir olmamasi "toplanmadi"
    # DEGIL, "defter degismedi" demektir. Toplayici defteri yalnizca icerigi
    # (fiyat/boyut seviyeleri) en son arsivlenen goruntuden farkliysa yazar;
    # bir bosluk boyunca gecerli defter, bosluktan onceki son satirdir.
    # Bu yuzden "her saniye satir olmali" varsayan bir sorgu (ornegin sayim
    # tabanli bir kapsama kontrolu) yanlis sonuc verir; forward-fill gerekir.
    # Gerekce: donmus bir defterin taze `ts` ile tekrar tekrar yazilmasi
    # olculmus bir arizaydi (docs/LIVE_VERIFICATION.md Bulgu 3, ~24.000 bayat
    # satir). Kural: polybot/collector.py::Collector.sample_books_once.
    #
    # `seq` kaynagin (CLOB) kendi ms zaman damgasidir, bizim sayacimiz degil;
    # token basina monoton OLMAYABILIR (ayni ms'li guncellemeler geliyor).
    """
    CREATE TABLE IF NOT EXISTS books (
        ts       TIMESTAMPTZ,
        token_id VARCHAR,
        side     VARCHAR,
        price    DOUBLE,
        size     DOUBLE,
        seq      BIGINT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS trades (
        ts           TIMESTAMPTZ,
        token_id     VARCHAR,
        price        DOUBLE,
        size         DOUBLE,
        side         VARCHAR,
        fee_rate_bps DOUBLE
    )
    """,
    # Kalibrasyonun TEK gercek referansi. Buradaki yanlis bir satir butun
    # kanit kapisini sessizce bozar, bu yuzden belirsiz bir sonuc yazilmaz:
    # `gamma.parse_resolution` emin olamadiginda satir uretmez (None doner).
    # settled_twap ONCEDEN buradaydi ama hicbir zaman yazilmadi ve Gamma
    # kapanis TWAP'ini yayinlamiyor; uydurma bir sutun tasimak yerine
    # kaldirildi - kapanis degeri Faz 2'de arsivlenmis fiyatlardan hesaplanir.
    """
    CREATE TABLE IF NOT EXISTS resolutions (
        market_id   VARCHAR PRIMARY KEY,
        slug        VARCHAR,
        outcome     VARCHAR,        -- "Up" veya "Down"
        resolved_at TIMESTAMPTZ,
        source      VARCHAR
    )
    """,
]
