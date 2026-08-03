"""
Add pool labeller columns for heuristic detection.

Revision ID: add_pool_labeller_columns_20251208
Revises: add_pool_reaper_columns_20251126
Create Date: 2025-12-08 20:45:00.000000
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'labels_20251208'
down_revision = 'reaper_20251126'  # Most recent migration
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add heuristic label columns (NULL = not evaluated or not applicable)
    op.add_column(
        'pools',
        sa.Column('label_same_block_coordination', sa.Boolean(), nullable=True)
    )
    op.add_column(
        'pools',
        sa.Column('label_supply_drain', sa.Boolean(), nullable=True)
    )
    op.add_column(
        'pools',
        sa.Column('label_supply_outside_pool', sa.Boolean(), nullable=True)
    )
    op.add_column(
        'pools',
        sa.Column('label_high_initial_liquidity', sa.Boolean(), nullable=True)
    )
    op.add_column(
        'pools',
        sa.Column('label_post_inception_lp_add', sa.Boolean(), nullable=True)
    )
    
    # Add label metadata columns
    op.add_column(
        'pools',
        sa.Column('labels_evaluated_at', sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        'pools',
        sa.Column('labels_meta', postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )
    
    # Add index for Labeller queries (young, active, not yet evaluated)
    op.create_index(
        'idx_pools_labeller_candidates',
        'pools',
        ['created_at', 'status', 'labels_evaluated_at'],
        unique=False,
        postgresql_where=sa.text("status = 'ACTIVE'")
    )


def downgrade() -> None:
    # Drop index first
    op.drop_index('idx_pools_labeller_candidates', table_name='pools')
    
    # Drop columns in reverse order
    op.drop_column('pools', 'labels_meta')
    op.drop_column('pools', 'labels_evaluated_at')
    op.drop_column('pools', 'label_post_inception_lp_add')
    op.drop_column('pools', 'label_high_initial_liquidity')
    op.drop_column('pools', 'label_supply_outside_pool')
    op.drop_column('pools', 'label_supply_drain')
    op.drop_column('pools', 'label_same_block_coordination')