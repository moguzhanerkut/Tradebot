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
