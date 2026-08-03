"""Add reserve-after evidence columns to swap_transactions.

Revision ID: swap_tx_reserve_after_20251228
Revises: merge_20251228_ml_grid
Create Date: 2025-12-28
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "swap_tx_reserve_after_20251228"
down_revision = "merge_20251228_ml_grid"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS swap_transactions "
        "ADD COLUMN IF NOT EXISTS base_reserve_after_raw NUMERIC(32, 0)"
    )
    op.execute(
        "ALTER TABLE IF EXISTS swap_transactions "
        "ADD COLUMN IF NOT EXISTS quote_reserve_after_raw NUMERIC(32, 0)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE IF EXISTS swap_transactions DROP COLUMN IF EXISTS base_reserve_after_raw")
    op.execute("ALTER TABLE IF EXISTS swap_transactions DROP COLUMN IF EXISTS quote_reserve_after_raw")
