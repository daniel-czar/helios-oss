-- Create reference_prices table if migration hasn't run
CREATE TABLE IF NOT EXISTS reference_prices (
    ts TIMESTAMP WITH TIME ZONE PRIMARY KEY,
    external_price DOUBLE PRECISION,
    canary_price DOUBLE PRECISION,
    diff_pct DOUBLE PRECISION,
    external_stale BOOLEAN DEFAULT FALSE,
    canary_stale BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_reference_prices_ts ON reference_prices(ts);

