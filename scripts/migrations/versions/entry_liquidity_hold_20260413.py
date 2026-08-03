"""Align runtime strategy schema with canonical entry liquidity and 6h hold.

Revision ID: entry_liquidity_hold_20260413
Revises: dense_frame_pool_ts_idx_20260120
Create Date: 2026-04-13 00:00:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "entry_liquidity_hold_20260413"
down_revision = "dense_frame_pool_ts_idx_20260120"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the canonical entry-liquidity column and set the 6h hold default."""
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox "
        "ADD COLUMN IF NOT EXISTS entry_liquidity_usd NUMERIC"
    )
    op.execute(
        "ALTER TABLE IF EXISTS open_positions "
        "ALTER COLUMN max_hold_hours SET DEFAULT 6"
    )


def downgrade() -> None:
    """Revert the canonical runtime schema alignment."""
    op.execute(
        "ALTER TABLE IF EXISTS open_positions "
        "ALTER COLUMN max_hold_hours SET DEFAULT 4"
    )
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox "
        "DROP COLUMN IF EXISTS entry_liquidity_usd"
    )
