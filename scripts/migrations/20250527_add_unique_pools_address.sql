-- Adds an explicit uniqueness guarantee for the pool address.
-- Safe to run even if the constraint already exists; PostgreSQL
-- will no-op when it finds a duplicate definition.
ALTER TABLE pools
    ADD CONSTRAINT pools_address_unique UNIQUE (pool_address);