CREATE TABLE IF NOT EXISTS token_static_cache (
    address       TEXT      PRIMARY KEY,
    name          TEXT,
    symbol        TEXT,
    decimals      SMALLINT,
    icon          TEXT,
    creator       TEXT,
    metadata_uri  TEXT,
    static_hash   TEXT,
    last_verified TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX idx_token_static_cache_last_verified ON token_static_cache(last_verified);