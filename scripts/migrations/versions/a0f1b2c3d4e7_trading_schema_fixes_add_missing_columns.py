"""
Trading schema fixes: add missing columns used by runtime code.

- Add quote_slippage_bps, slot, block_time to executed_trades (if missing)
- Add updated_at to open_positions with auto-update trigger (if missing)

Revision ID: a0f1b2c3d4e7
Revises: 9062a5cfb5f1
Create Date: 2025-09-01 00:20:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = 'a0f1b2c3d4e7'
down_revision = '9062a5cfb5f1'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # executed_trades: add missing columns if not exist
    op.execute(
        """
        ALTER TABLE executed_trades
        ADD COLUMN IF NOT EXISTS quote_slippage_bps INTEGER,
        ADD COLUMN IF NOT EXISTS slot BIGINT,
        ADD COLUMN IF NOT EXISTS block_time BIGINT
        """
    )
    op.execute("COMMENT ON COLUMN executed_trades.quote_slippage_bps IS 'Slippage in basis points from Jupiter quote'")
    op.execute("COMMENT ON COLUMN executed_trades.slot IS 'Solana slot number where transaction was included'")
    op.execute("COMMENT ON COLUMN executed_trades.block_time IS 'Unix timestamp of the block'")

    # open_positions: add updated_at and trigger if missing
    op.execute(
        "ALTER TABLE open_positions ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ DEFAULT NOW()"
    )

    # Create or replace trigger function
    op.execute(
        """
        CREATE OR REPLACE FUNCTION update_updated_at_column() RETURNS TRIGGER AS $$
        BEGIN
            NEW.updated_at = NOW();
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    # Create trigger if not exists (use DO block for idempotency)
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_trigger WHERE tgname = 'update_open_positions_updated_at'
            ) THEN
                CREATE TRIGGER update_open_positions_updated_at
                BEFORE UPDATE ON open_positions
                FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
            END IF;
        END$$;
        """
    )


def downgrade() -> None:
    # Drop trigger (if exists) and updated_at column (if exists)
    op.execute("DROP TRIGGER IF EXISTS update_open_positions_updated_at ON open_positions")
    # Note: Leave the function in place if used elsewhere; otherwise drop it too
    op.execute("ALTER TABLE open_positions DROP COLUMN IF EXISTS updated_at")

    # Remove columns from executed_trades
    op.execute(
        """
        ALTER TABLE executed_trades
        DROP COLUMN IF EXISTS quote_slippage_bps,
        DROP COLUMN IF EXISTS slot,
        DROP COLUMN IF EXISTS block_time
        """
    )

