# File: helios/migrations/script.py.mako
"""Add execution_intents table for crash recovery

Revision ID: db2bd96a8beb
Revises: 8039d3c3cdc0
Create Date: 2025-08-28 23:47:35.640026

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = 'db2bd96a8beb'
down_revision = '8039d3c3cdc0'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'execution_intents',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('intent_id', sa.String(64), unique=True, nullable=False),
        sa.Column('pool_address', sa.String(44), nullable=False),
        sa.Column('token_address', sa.String(44), nullable=False),
        sa.Column('worker_id', sa.String(32), nullable=False),
        sa.Column('trade_type', sa.String(10), nullable=False),  # 'BUY' or 'SELL'
        sa.Column('amount_usd', sa.Numeric(20, 8), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('NOW()'), nullable=False),
        sa.Column('tx_signature', sa.String(88)),  # Set after execution
        sa.Column('execution_status', sa.String(20)),  # 'pending', 'executed', 'failed', 'reconciled'
        sa.Column('reconciled_at', sa.DateTime(timezone=True)),
        sa.Column('reconciliation_notes', sa.Text()),
    )
    
    # Create indexes for efficient querying
    op.create_index('idx_execution_intents_pool', 'execution_intents', ['pool_address'])
    op.create_index('idx_execution_intents_status', 'execution_intents', ['execution_status'])
    op.create_index('idx_execution_intents_created', 'execution_intents', ['created_at'])


def downgrade() -> None:
    op.drop_index('idx_execution_intents_created')
    op.drop_index('idx_execution_intents_status')
    op.drop_index('idx_execution_intents_pool')
    op.drop_table('execution_intents')