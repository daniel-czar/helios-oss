-- Index for efficient querying of potentially_established pools
CREATE INDEX IF NOT EXISTS idx_pools_potentially_established 
ON pools(potentially_established) 
WHERE potentially_established IS NOT NULL;

-- Compound index for status + potentially_established queries
CREATE INDEX IF NOT EXISTS idx_pools_status_established 
ON pools(status, potentially_established);