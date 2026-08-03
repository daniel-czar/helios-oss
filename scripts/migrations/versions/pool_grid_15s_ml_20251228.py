"""Create pool_grid_15s_ml derived table for ML 15s grid features.

Revision ID: pool_grid_15s_ml_20251228
Revises: swap_tx_reserve_after_20251228
Create Date: 2025-12-28
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "pool_grid_15s_ml_20251228"
down_revision = "swap_tx_reserve_after_20251228"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pool_grid_15s_ml (
          dataset_id TEXT NOT NULL,
          pool_id VARCHAR(44) NOT NULL,
          grid_ts TIMESTAMPTZ NOT NULL,

          source_mode TEXT NOT NULL,
          has_swap BOOLEAN NOT NULL DEFAULT FALSE,
          is_imputed_no_swap BOOLEAN NOT NULL DEFAULT FALSE,

          swap_count_15s INTEGER NOT NULL DEFAULT 0,
          price_last_swap DECIMAL(20, 8),

          price_state DECIMAL(20, 8),
          price_source TEXT NOT NULL,

          liquidity_usd DECIMAL(20, 4),
          liquidity_source TEXT NOT NULL,

          volume_15s_usd DECIMAL(20, 4) NOT NULL DEFAULT 0,
          buy_volume_15s_usd DECIMAL(20, 4) NOT NULL DEFAULT 0,
          sell_volume_15s_usd DECIMAL(20, 4) NOT NULL DEFAULT 0,

          tx_count_15s INTEGER NOT NULL DEFAULT 0,
          unique_traders_15s INTEGER NOT NULL DEFAULT 0,

          seconds_since_last_swap INTEGER,
          seconds_since_last_state_update INTEGER,
          last_swap_ts TIMESTAMPTZ,
          state_ts TIMESTAMPTZ,
          quality_flags JSONB,

          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

          PRIMARY KEY (dataset_id, pool_id, grid_ts)
        );
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_pool_grid_15s_ml_pool_time
          ON pool_grid_15s_ml(pool_id, grid_ts DESC);
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_pool_grid_15s_ml_dataset_pool_time
          ON pool_grid_15s_ml(dataset_id, pool_id, grid_ts DESC);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pool_grid_15s_ml CASCADE")
