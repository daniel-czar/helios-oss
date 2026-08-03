"""
Add pool reaper provenance columns and partial index.

Revision ID: add_pool_reaper_columns_20251126
Revises: merge_20251124
Create Date: 2025-11-26 10:00:00.000000
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'add_pool_reaper_columns_20251126'
down_revision = 'merge_20251124'  # Current head at time of creation
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE IF EXISTS pools ADD COLUMN IF NOT EXISTS manual_inactive BOOLEAN NOT NULL DEFAULT false")
    op.execute("ALTER TABLE IF EXISTS pools ADD COLUMN IF NOT EXISTS reaped_at TIMESTAMPTZ")
    op.execute("ALTER TABLE IF EXISTS pools ADD COLUMN IF NOT EXISTS reaped_reason VARCHAR(50)")
    op.execute("ALTER TABLE IF EXISTS pools ADD COLUMN IF NOT EXISTS reaped_meta JSONB")
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_pools_manual_inactive
        ON pools (manual_inactive)
        WHERE manual_inactive = true
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_pools_manual_inactive")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS reaped_meta")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS reaped_reason")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS reaped_at")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS manual_inactive")
