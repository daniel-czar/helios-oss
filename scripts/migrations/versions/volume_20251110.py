"""
Add swap transactions and 15s volume windows; extend pool_timeseries with 15s USD columns.

Revision ID: volume_20251110
Revises: discovery_20251110
Create Date: 2025-11-10 00:00:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = 'volume_20251110'
down_revision = 'discovery_20251110'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Swap transactions table
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS swap_transactions (
            id SERIAL PRIMARY KEY,
            signature VARCHAR(88) UNIQUE NOT NULL,
            pool_id VARCHAR(44) NOT NULL,
            slot BIGINT NOT NULL,
            timestamp TIMESTAMPTZ NOT NULL,
            instruction_type SMALLINT NOT NULL,
            direction SMALLINT NOT NULL,
            input_amount_raw NUMERIC(32, 0) NOT NULL,
            output_amount_raw NUMERIC(32, 0) NOT NULL,
            input_token VARCHAR(10) NOT NULL,
            output_token VARCHAR(10) NOT NULL,
            volume_usd DECIMAL(20, 4),
            price_per_token DECIMAL(20, 8),
            trader_wallet VARCHAR(44),
            fee_amount DECIMAL(10, 8),
            created_at TIMESTAMPTZ DEFAULT NOW()
        );
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_swap_tx_pool_time ON swap_transactions(pool_id, timestamp DESC)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_swap_tx_slot ON swap_transactions(slot DESC)")

    # 15s volume windows
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS volume_windows_15s (
            pool_id VARCHAR(44) NOT NULL,
            window_start TIMESTAMPTZ NOT NULL,
            window_end TIMESTAMPTZ NOT NULL,
            swap_count INTEGER NOT NULL DEFAULT 0,
            unique_traders INTEGER NOT NULL DEFAULT 0,
            volume_base_raw NUMERIC(32, 0),
            volume_quote_raw NUMERIC(32, 0),
            volume_usd DECIMAL(20, 4),
            buy_volume_usd DECIMAL(20, 4),
            sell_volume_usd DECIMAL(20, 4),
            closing_price DECIMAL(20, 8),
            created_at TIMESTAMPTZ DEFAULT NOW(),
            PRIMARY KEY (pool_id, window_start)
        );
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_volume_15s_time ON volume_windows_15s(window_start DESC)")

    # Extend pool_timeseries
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS volume_15s_usd DECIMAL(20, 4)")
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS buy_volume_15s_usd DECIMAL(20, 4)")
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS sell_volume_15s_usd DECIMAL(20, 4)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS swap_transactions CASCADE")
    op.execute("DROP TABLE IF EXISTS volume_windows_15s CASCADE")
    # Leave new columns in pool_timeseries (non-destructive)

