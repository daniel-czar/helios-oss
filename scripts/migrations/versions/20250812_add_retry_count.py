"""Add retry_count to open_positions for limiting exit retries

Revision ID: add_retry_count_001
Revises: a3b4c5d6e7f8
Create Date: 2025-08-12
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers
revision = 'add_retry_count_001'
down_revision = 'a3b4c5d6e7f8'  # This should be your TokenSniffer migration ID
branch_labels = None
depends_on = None

def upgrade():
    # Add retry_count column with default 0
    op.add_column('open_positions',
        sa.Column('retry_count', sa.SmallInteger(), nullable=False, server_default='0')
    )
    
    # Add index for finding positions that need retry
    op.create_index('ix_open_positions_error_retry',
        'open_positions', 
        ['status', 'retry_count'],
        postgresql_where=sa.text("status = 'ERROR'")
    )

def downgrade():
    op.drop_index('ix_open_positions_error_retry', 'open_positions')
    op.drop_column('open_positions', 'retry_count')