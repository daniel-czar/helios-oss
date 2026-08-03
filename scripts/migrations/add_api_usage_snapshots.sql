-- Migration: Add API Usage Snapshots Table
-- Description: Creates table to track API usage consumption and burn rates over time
-- Date: 2025-01-06
-- HELIOS Issue: API Usage Tracking Enhancement

-- Create the api_usage_snapshots table
CREATE TABLE IF NOT EXISTS api_usage_snapshots (
    ts TIMESTAMPTZ PRIMARY KEY,
    remaining_cus BIGINT NOT NULL,
    burn_rate_hph NUMERIC,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Create performance index for time-based queries
CREATE INDEX IF NOT EXISTS idx_api_usage_ts_desc 
ON api_usage_snapshots (ts DESC);

-- Add comment for documentation
COMMENT ON TABLE api_usage_snapshots IS 'Tracks API usage consumption snapshots for monitoring and alerting';
COMMENT ON COLUMN api_usage_snapshots.ts IS 'Timestamp of the usage snapshot';
COMMENT ON COLUMN api_usage_snapshots.remaining_cus IS 'Remaining compute units at snapshot time';
COMMENT ON COLUMN api_usage_snapshots.burn_rate_hph IS 'Hourly burn rate in compute units per hour';
COMMENT ON COLUMN api_usage_snapshots.created_at IS 'When this record was inserted';