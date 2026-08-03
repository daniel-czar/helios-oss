"""
Convert pools.created_time from BIGINT (epoch seconds) to TIMESTAMPTZ.

Rationale:
- Aligns with prediction DAL which compares created_time to NOW() ± INTERVAL.
- Standardizes timestamp semantics across tables (token_timeseries, pool_timeseries already use TIMESTAMPTZ).
- Enables time-based indexes and avoids per-query casts.

Revision ID: 9062a5cfb5f1
Revises: 8039d3c3cdc0
Create Date: 2025-09-01 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '9062a5cfb5f1'
# Place this migration after the latest head in the existing chain to avoid branching
down_revision = '3a4d265419d2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    print("--- HELIOS-090: Converting pools.created_time BIGINT -> TIMESTAMPTZ ---")
    # Drop index BEFORE batch operation
    op.execute("DROP INDEX IF EXISTS idx_pools_status_created_time")

    # Convert column with USING to_timestamp(created_time) inside batch_alter_table
    with op.batch_alter_table('pools') as batch_op:
        batch_op.alter_column(
            'created_time',
            type_=sa.TIMESTAMP(timezone=True),
            existing_type=sa.BIGINT(),
            postgresql_using="to_timestamp(created_time)",
        )

    # Recreate index AFTER batch operation
    op.execute(
        "CREATE INDEX idx_pools_status_created_time "
        "ON pools (status, created_time DESC)"
    )
    
    print("Conversion complete.")


def downgrade() -> None:
    print("--- HELIOS-090: Reverting pools.created_time TIMESTAMPTZ -> BIGINT (epoch) ---")
    # Drop index BEFORE batch operation
    op.execute("DROP INDEX IF EXISTS idx_pools_status_created_time")

    with op.batch_alter_table('pools') as batch_op:
        batch_op.alter_column(
            'created_time',
            type_=sa.BIGINT(),
            existing_type=sa.TIMESTAMP(timezone=True),
            postgresql_using="EXTRACT(EPOCH FROM created_time)::BIGINT",
        )

    # Recreate index AFTER batch operation
    op.execute(
        "CREATE INDEX idx_pools_status_created_time "
        "ON pools (status, created_time DESC)"
    )
    print("Reversion complete.")
