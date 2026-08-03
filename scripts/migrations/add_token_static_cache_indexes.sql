-- Migration: Add indexes for token_static_cache performance optimization
-- Date: 2025-05-28
-- Purpose: Optimize bulk cache lookups for token timeseries collection

-- Composite index for address + last_verified lookups
CREATE INDEX IF NOT EXISTS idx_token_static_cache_address_verified 
ON token_static_cache(address, last_verified);

-- Index on last_verified for cleanup queries and time-based filtering
CREATE INDEX IF NOT EXISTS idx_token_static_cache_last_verified 
ON token_static_cache(last_verified);

-- Note: The primary key already provides an index on address alone
-- These additional indexes optimize:
-- 1. Bulk lookups with time filtering (address + last_verified)
-- 2. Cleanup operations based on age (last_verified)