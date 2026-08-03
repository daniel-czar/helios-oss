"""Add pool_timeseries index to support dense 15s as-of joins.

Revision ID: dense_frame_pool_ts_idx_20260120
Revises: price_precision_20260107
Create Date: 2026-01-20 00:00:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "dense_frame_pool_ts_idx_20260120"
down_revision = "price_precision_20260107"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # `CONCURRENTLY` cannot run inside a transaction block.
    with op.get_context().autocommit_block():
        op.execute(
            """
            CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_pool_timeseries_pool_addr_ts_desc
            ON pool_timeseries (pool_address, timestamp DESC);
            """
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_pool_timeseries_pool_addr_ts_desc;")
