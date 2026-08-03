"""Add reference_prices table for SOL/USD feed

Revision ID: reference_prices_20250120
Revises: reference_pool_20251120
Create Date: 2025-01-20
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'reference_prices_20250120'
down_revision = 'reference_pool_20251120'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'reference_prices',
        sa.Column('ts', sa.DateTime(timezone=True), primary_key=True),  # 1-min buckets
        sa.Column('external_price', sa.Float, nullable=True),
        sa.Column('canary_price', sa.Float, nullable=True),
        sa.Column('diff_pct', sa.Float, nullable=True),
        sa.Column('external_stale', sa.Boolean, server_default=sa.text('false'), nullable=False),
        sa.Column('canary_stale', sa.Boolean, server_default=sa.text('false'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index('idx_reference_prices_ts', 'reference_prices', ['ts'])


def downgrade():
    op.drop_index('idx_reference_prices_ts', table_name='reference_prices')
    op.drop_table('reference_prices')

