"""DuckDB tablo semasi. Arsiv tek dogruluk kaynagidir.

MIGRATION YOK - dikkat: `CREATE TABLE IF NOT EXISTS` var olan bir dosyaya YENI
KOLON EKLEMEZ. Buraya bir kolon eklendiginde eski bir `polybot.duckdb` sessizce
eski semayla acilmaya devam eder ve yazim "kolon yok" diye patlar. Sema
degistiginde arsiv dosyasi silinip bastan toplanir (README, Arsiv basligi).
"""
from polybot.core.types import Market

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
    # bir token icin ARDISIK iki ornekleme aninda satir olmamasi DORT AYRI
    # SEYDEN BIRI olabilir ve ARSIVDE DORDU DE AYNI GORUNUR:
    #   (1) defter degismedi (asagidaki kural),
    #   (2) o token'in BAGLANTI PARCASI olmustu ve sessizlik alarmi henuz
    #       yeniden abone olmadi. Her baglanti yalnizca kendi token'larini
    #       isliyor (parca basina suzgec), yani olu bir parca 8 token'i
    #       birden susturur; yeniden abonelik ancak parcanin TAMAMI
    #       TOKEN_SILENCE_RESTART_S = 90 saniye sessiz kalinca tetiklenir
    #       (polybot/collector.py). O 90 saniye arsivde HICBIR iz birakmaz.
    #   (3) ABONELIK YENILENDI. `_restart_clob` `reset_books` ile butun
    #       defterleri bellekten siler; yeni snapshot'lar gelene kadar
    #       `sample_books_once` yazacak hicbir defter bulamaz. Bu (2) gibi
    #       tek bir parcayi degil, BUTUN token'lari ayni anda susturur.
    #       2026-09-12 canli kosumunda olculdu: 100,9 dakikada 42 yenileme
    #       (ortalama ~2,4 dakikada bir; yenileme token kumesi degisince
    #       olur, sabit araliklarla degil) ve bunlarin 33'u ~10-11
    #       saniyelik, arsivde tamamen isaretsiz bir bosluk uretti -
    #       toplam ~346 s, yani kosumun ~%5,7'si. NADIR DEGIL.
    #   (4) DEFTER DONDU. Bir token'in snapshot'i kesilip delta'lari
    #       eskilik esigine (`OrderBook._accept_delta`) takilirsa defter
    #       o ana donar: guncelleme reddedilir, dedup "degismedi" der ve
    #       `sample_books_once` yeni satir yazmaz. Ileri kaymis TEK bir
    #       `price_change` damgasi (saat kaymasi, baska bir servis)
    #       esigi gercek zamanin onune atarsa BUTUN sonraki
    #       guncellemeler reddedilir ve defter ancak bir sonraki
    #       snapshot'la duzelir. Sayaci `feed_status.book_stale_drops`;
    #       arsivde HICBIR izi yok.
    # Forward-fill eden bir okuyucu dordunu de "defter ayni kaldi" diye
    # yorumlar; (2), (3) ve (4) halinde bu YANLIS ve okuyucu bunu veriden
    # anlayamaz. (3) ayrica butun token'lari birlikte vurdugu icin
    # "kac token canli" gibi enine bir kontrole de yakalanmaz.
    # Canliligi ayirt etmek gerekiyorsa toplayicinin `feed_status`
    # sayaclarina ya da gunlugundeki sessizlik/yeniden abone satirlarina
    # bakilmali; `books` tek basina yetmez.
    #
    # (1) icin kural: Toplayici defteri yalnizca icerigi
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


# `markets` TABLOSUNUN TAM SATIRI - TEK KAYNAK.
#
# OLCULEN KUSUR: dort ayri yer (`api/server.py`, `research/calibration.py`,
# `research/coverage_audit.py`, `shadow/engine.py`) sutun listesini ELLE
# yaziyor ve satiri KONUMLA (`row[7]`, `row[8]`, ...) acıyordu. Biri
# duzeltildiginde siralari AYRISTI: duzeltilmis uc `twap_lookback_s`i
# token'lardan ONCE sayiyordu, otekiler SONRA. "Duzeltilmis" sirayi
# kopyalayan biri otekini bozardi - ve kayma zaten tam boyle olmustu:
# `/api/fairvalue`nun market blogunda `twap_lookback_s` bir token id'si
# tasidi.
#
# ELLE SENKRON COZUM DEGIL. SELECT buradan turer ve satir ADLARLA
# cozulur; bir sutun eklendiginde ya da yeri degistiginde dort ucun
# dordu de ayni anda dogru kalir.
#
# SIRA `CREATE TABLE markets` ILE AYNI OLMAK ZORUNDA: `write_market`
# sutun adlarini bu listeden yaziyor, yani liste DDL'den ayrisirsa yazim
# baska bir sutuna duser. Bag bir testle zorlaniyor
# (`test_the_market_column_list_matches_the_DDL`).
MARKET_COLUMNS = (
    "market_id", "slug", "asset", "horizon_s", "range_start", "range_end",
    "twap_window_s", "token_up", "token_down", "twap_lookback_s",
    "resolution_source",
)

# Tam satiri getiren SELECT'in GOVDESI. Cagiran kendi `WHERE` / `ORDER BY`
# kismini ekler; sutun listesi ASLA elle yazilmaz.
MARKET_SELECT = f"SELECT {', '.join(MARKET_COLUMNS)} FROM markets"


def market_row(row) -> dict:
    """`MARKET_SELECT` satirini ADLARLA cozer.

    Konum yerine ad: sutun sirasi degistiginde sessizce baska bir alani
    okumak yerine iki uc da ayni ada baglanir.
    """
    if len(row) != len(MARKET_COLUMNS):
        # SESSIZ KALMAZ: kisa bir satiri `zip` sessizce KIRPAR ve eksik
        # alan "yok" degil "hic sorulmamis" gibi gorunurdu.
        raise ValueError(
            f"markets satiri {len(MARKET_COLUMNS)} sutun bekliyordu, "
            f"{len(row)} geldi")
    return dict(zip(MARKET_COLUMNS, row))


def market_from_row(row) -> Market:
    """`MARKET_SELECT` satirindan `Market`.

    `resolution_source` NULL ise bos dize: `Market` alani `str` ve
    `None` tasimasi, "kaynak yok" ile "kaynak bilinmiyor"u ayni sekle
    sokardi.
    """
    values = market_row(row)
    return Market(
        market_id=values["market_id"], slug=values["slug"],
        asset=values["asset"], horizon_s=values["horizon_s"],
        range_start=values["range_start"], range_end=values["range_end"],
        twap_window_s=values["twap_window_s"],
        token_up=values["token_up"], token_down=values["token_down"],
        twap_lookback_s=values["twap_lookback_s"],
        resolution_source=values["resolution_source"] or "",
    )
