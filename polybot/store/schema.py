"""DuckDB tablo semasi. Arsiv tek dogruluk kaynagidir."""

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
        token_down    VARCHAR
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
    """
    CREATE TABLE IF NOT EXISTS resolutions (
        market_id    VARCHAR PRIMARY KEY,
        outcome      VARCHAR,
        settled_twap DOUBLE,
        resolved_at  TIMESTAMPTZ
    )
    """,
]
