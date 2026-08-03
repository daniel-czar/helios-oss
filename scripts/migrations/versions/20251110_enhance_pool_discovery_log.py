"""
Enhance pool_discovery_log with validation fields and indexes.

Revision ID: discovery_20251110
Revises: rpc_support_20251029
Create Date: 2025-11-10 00:00:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = 'discovery_20251110'
down_revision = 'rpc_support_20251029'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE IF EXISTS pool_discovery_log
            ADD COLUMN IF NOT EXISTS base_mint VARCHAR(44),
            ADD COLUMN IF NOT EXISTS quote_mint VARCHAR(44),
            ADD COLUMN IF NOT EXISTS base_vault VARCHAR(44),
            ADD COLUMN IF NOT EXISTS quote_vault VARCHAR(44),
            ADD COLUMN IF NOT EXISTS lp_mint VARCHAR(44),
            ADD COLUMN IF NOT EXISTS market_id VARCHAR(44),
            ADD COLUMN IF NOT EXISTS creator_wallet VARCHAR(44),
            ADD COLUMN IF NOT EXISTS init_base_amount NUMERIC(32, 0),
            ADD COLUMN IF NOT EXISTS init_quote_amount NUMERIC(32, 0),
            ADD COLUMN IF NOT EXISTS creation_fee DECIMAL(10, 9),
            ADD COLUMN IF NOT EXISTS validation_status VARCHAR(20),
            ADD COLUMN IF NOT EXISTS validation_errors JSONB,
            ADD COLUMN IF NOT EXISTS raw_transaction JSONB
        ;
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_discovery_validation ON pool_discovery_log(validation_status, discovered_at DESC)"
    )


def downgrade() -> None:
    # Non-destructive downgrade: keep columns (safe additive migration)
    pass
