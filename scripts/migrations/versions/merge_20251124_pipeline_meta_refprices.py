"""
Merge heads: reference_prices_20250120 + pipeline_write_meta_20251124

This resolves the multiple-head situation introduced by adding the
pipeline_write_meta migration off reference_pool_20251120.

Revision ID: merge_20251124
Revises: reference_prices_20250120, pipeline_write_meta_20251124
Create Date: 2025-11-24 00:10:00.000000
"""

from alembic import op  # noqa: F401  (kept for consistency)


# revision identifiers, used by Alembic.
revision = 'merge_20251124'
down_revision = ('reference_prices_20250120', 'pipeline_write_meta_20251124')
branch_labels = None
depends_on = None


def upgrade() -> None:
    # No-op merge; schema state is the union of both parents
    pass


def downgrade() -> None:
    # Merge revisions are generally not downgraded; leave as no-op.
    pass

