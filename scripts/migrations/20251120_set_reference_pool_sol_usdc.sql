-- Reference pool flag migration (fallback SQL helper)
-- Marks SOL/USDC pool as the reference pool to prevent downsampling.
-- Safe to run multiple times.

BEGIN;

UPDATE pools
SET is_reference_pool = TRUE
WHERE pool_address = '58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2';

COMMIT;

-- Revert helper (optional):
-- BEGIN;
-- UPDATE pools
-- SET is_reference_pool = FALSE
-- WHERE pool_address = '58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2';
-- COMMIT;

-- Usage:
--   psql "$DATABASE_URL" -f scripts/migrations/20251120_set_reference_pool_sol_usdc.sql

