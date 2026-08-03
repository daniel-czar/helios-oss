"""Add trading safety columns for three-phase pattern

Revision ID: add_trading_safety
Create Date: 2025-08-13
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = 'add_trading_safety'
down_revision = 'add_retry_count_001'

def upgrade():
    # Add columns for claim tracking and reservation persistence
    op.add_column('predictions_outbox', 
        sa.Column('in_flight', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column('predictions_outbox',
        sa.Column('claimed_by', sa.String(50), nullable=True))
    op.add_column('predictions_outbox',
        sa.Column('claimed_at', sa.TIMESTAMP(timezone=True), nullable=True))
    op.add_column('predictions_outbox',
        sa.Column('reserved_amount_usd', sa.Numeric(precision=20, scale=8), nullable=True))
    
    # Index for finding stale claims
    op.create_index('ix_predictions_stale_claims', 'predictions_outbox', 
                    ['in_flight', 'claimed_at'],
                    postgresql_where=sa.text("in_flight = true"))
    
    # Index for worker's own claims
    op.create_index('ix_predictions_worker_claims', 'predictions_outbox',
                    ['claimed_by', 'in_flight'])

def downgrade():
    op.drop_index('ix_predictions_worker_claims', 'predictions_outbox')
    op.drop_index('ix_predictions_stale_claims', 'predictions_outbox')
    op.drop_column('predictions_outbox', 'reserved_amount_usd')
    op.drop_column('predictions_outbox', 'claimed_at')
    op.drop_column('predictions_outbox', 'claimed_by')
    op.drop_column('predictions_outbox', 'in_flight')