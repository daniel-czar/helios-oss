"""
Add RPC support tables and pool_timeseries columns (Helius RPC pipeline).

Revision ID: rpc_support_20251029
Revises: a0f1b2c3d4e7
Create Date: 2025-10-29 00:00:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = 'rpc_support_20251029'
down_revision = 'a0f1b2c3d4e7'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) RPC Sync State
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS rpc_sync_state (
            id SERIAL PRIMARY KEY,
            latest_slot BIGINT NOT NULL,
            latest_timestamp TIMESTAMPTZ NOT NULL,
            estimated_slot_duration_ms DOUBLE PRECISION NOT NULL,
            is_synced BOOLEAN NOT NULL DEFAULT FALSE,
            lag_slots INTEGER NOT NULL DEFAULT 0,
            last_update TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_rpc_sync_state_latest ON rpc_sync_state(latest_slot DESC)"
    )

    # 2) pool_timeseries extensions (additive)
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS slot BIGINT")
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS tx_count_15s INTEGER DEFAULT 0")
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS unique_traders_15s INTEGER DEFAULT 0")
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS base_reserve_raw NUMERIC(32, 0)")
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS quote_reserve_raw NUMERIC(32, 0)")
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS collection_method VARCHAR(20) DEFAULT 'solscan'")
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pool_timeseries_slot ON pool_timeseries(slot DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pool_timeseries_method ON pool_timeseries(collection_method)"
    )

    # 3) Token Holder Snapshots
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS token_holder_snapshots (
            mint VARCHAR(44) NOT NULL,
            snapshot_time TIMESTAMPTZ NOT NULL,
            slot BIGINT NOT NULL,
            holder_count INTEGER NOT NULL,
            top_10_concentration DECIMAL(5, 2),
            top_100_concentration DECIMAL(5, 2),
            median_balance NUMERIC(32, 0),
            mean_balance NUMERIC(32, 0),
            total_supply NUMERIC(32, 0),
            PRIMARY KEY (mint, snapshot_time)
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_holder_snapshots_mint ON token_holder_snapshots(mint)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_holder_snapshots_time ON token_holder_snapshots(snapshot_time DESC)"
    )

    # 4) RPC Collection Metadata
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS rpc_collection_metadata (
            id SERIAL PRIMARY KEY,
            run_id UUID NOT NULL,
            pipeline_phase VARCHAR(20) NOT NULL,
            start_time TIMESTAMPTZ NOT NULL,
            end_time TIMESTAMPTZ,
            pools_discovered INTEGER DEFAULT 0,
            pools_collected INTEGER DEFAULT 0,
            snapshots_written INTEGER DEFAULT 0,
            errors_count INTEGER DEFAULT 0,
            error_details JSONB,
            avg_latency_ms DOUBLE PRECISION,
            success_rate DECIMAL(5, 4),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_rpc_metadata_run ON rpc_collection_metadata(run_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_rpc_metadata_time ON rpc_collection_metadata(start_time DESC)"
    )

    # 5) Pool Discovery Log
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pool_discovery_log (
            pool_id VARCHAR(44) NOT NULL,
            discovered_at TIMESTAMPTZ NOT NULL,
            discovery_slot BIGINT NOT NULL,
            discovery_method VARCHAR(20) NOT NULL,
            program_id VARCHAR(44) NOT NULL,
            init_tx VARCHAR(88),
            processed BOOLEAN DEFAULT FALSE,
            PRIMARY KEY (pool_id, discovered_at)
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_discovery_log_time ON pool_discovery_log(discovered_at DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_discovery_log_processed ON pool_discovery_log(processed)"
    )


def downgrade() -> None:
    # Drop new tables
    op.execute("DROP TABLE IF EXISTS rpc_sync_state CASCADE")
    op.execute("DROP TABLE IF EXISTS token_holder_snapshots CASCADE")
    op.execute("DROP TABLE IF EXISTS rpc_collection_metadata CASCADE")
    op.execute("DROP TABLE IF EXISTS pool_discovery_log CASCADE")

    # Optional: remove added columns (commented out to avoid destructive changes by default)
    # op.execute("ALTER TABLE IF EXISTS pool_timeseries DROP COLUMN IF EXISTS slot")
    # op.execute("ALTER TABLE IF EXISTS pool_timeseries DROP COLUMN IF EXISTS tx_count_15s")
    # op.execute("ALTER TABLE IF EXISTS pool_timeseries DROP COLUMN IF EXISTS unique_traders_15s")
    # op.execute("ALTER TABLE IF EXISTS pool_timeseries DROP COLUMN IF EXISTS base_reserve_raw")
    # op.execute("ALTER TABLE IF EXISTS pool_timeseries DROP COLUMN IF EXISTS quote_reserve_raw")
    # op.execute("ALTER TABLE IF EXISTS pool_timeseries DROP COLUMN IF EXISTS collection_method")

