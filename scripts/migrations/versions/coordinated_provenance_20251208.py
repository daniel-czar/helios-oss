"""
Add coordinated kill provenance columns.

Revision ID: add_coordinated_provenance_20251208
Revises: add_pool_labeller_columns_20251208
Create Date: 2025-12-08
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'coordinated_20251208'
down_revision = 'labels_20251208'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Coordinated kill provenance (set by Reaper when killing for coordinated patterns)
    op.add_column(
        'pools',
        sa.Column('coordinated_pattern', sa.String(32), nullable=True)
    )
    op.add_column(
        'pools',
        sa.Column('coordinated_reason', sa.String(48), nullable=True)
    )
    op.add_column(
        'pools',
        sa.Column('coordinated_detected_at', sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        'pools',
        sa.Column('coordinated_meta', postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )


def downgrade() -> None:
    op.drop_column('pools', 'coordinated_meta')
    op.drop_column('pools', 'coordinated_detected_at')
    op.drop_column('pools', 'coordinated_reason')
    op.drop_column('pools', 'coordinated_pattern')