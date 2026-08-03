"""
Add unique trader window tables and extend pool_timeseries with unique trader columns.

Revision ID: traders_20251110
Revises: volume_20251110
Create Date: 2025-11-10 00:00:00.000000
"""

from alembic import op


revision = 'traders_20251110'
down_revision = 'volume_20251110'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Unique traders windows
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS unique_traders_windows (
            pool_id VARCHAR(44) NOT NULL,
            window_start TIMESTAMPTZ NOT NULL,
            window_end TIMESTAMPTZ NOT NULL,
            window_type VARCHAR(10) NOT NULL,
            unique_traders_count INTEGER NOT NULL,
            new_traders_count INTEGER DEFAULT 0,
            processed_transactions INTEGER DEFAULT 0,
            top_traders JSONB,
            created_at TIMESTAMPTZ DEFAULT NOW(),
            updated_at TIMESTAMPTZ DEFAULT NOW(),
            PRIMARY KEY (pool_id, window_start, window_type)
        );
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_unique_traders_time ON unique_traders_windows(window_start DESC)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_unique_traders_pool ON unique_traders_windows(pool_id, window_type)")

    # Extend pool_timeseries with 24h and new traders (15s) columns
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS unique_traders_24h INTEGER DEFAULT 0")
    op.execute("ALTER TABLE IF EXISTS pool_timeseries ADD COLUMN IF NOT EXISTS new_traders_15s INTEGER DEFAULT 0")

    # Optional: Individual trader tracking
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pool_traders (
            pool_id VARCHAR(44) NOT NULL,
            trader_address VARCHAR(44) NOT NULL,
            first_seen TIMESTAMPTZ NOT NULL,
            last_seen TIMESTAMPTZ NOT NULL,
            transaction_count INTEGER DEFAULT 1,
            PRIMARY KEY (pool_id, trader_address)
        );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS unique_traders_windows CASCADE")
    op.execute("DROP TABLE IF EXISTS pool_traders CASCADE")
    # Keep additional pool_timeseries columns (non-destructive downgrade)

