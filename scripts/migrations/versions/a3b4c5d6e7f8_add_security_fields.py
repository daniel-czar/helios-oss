"""Add security check fields to predictions_outbox

Adds TokenSniffer security validation fields to the predictions_outbox table
to track security check results, status, and reasons for blocking predictions.

Revision ID: a3b4c5d6e7f8
Revises: a2b3c4d5e6f7
Create Date: 2025-08-12 10:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'a3b4c5d6e7f8'
down_revision = 'a2b3c4d5e6f7'
branch_labels = None
depends_on = None


def upgrade() -> None:
    """
    Add security check fields to predictions_outbox table.
    
    Fields added:
    - security_check_result: JSONB field storing full TokenSniffer API response
    - security_check_status: Status of the security check (pending/passed/failed/error)
    - blocked_reason: Reason why a prediction was blocked (e.g., 'honeypot', 'low_score')
    """
    # Add columns to predictions_outbox
    op.add_column('predictions_outbox', 
        sa.Column('security_check_result', postgresql.JSONB, nullable=True,
                  comment='TokenSniffer API response stored as JSONB'))
    
    op.add_column('predictions_outbox',
        sa.Column('security_check_status', sa.String(20), nullable=True,
                  comment='Status: pending, passed, failed, error'))
    
    op.add_column('predictions_outbox',
        sa.Column('blocked_reason', sa.String(100), nullable=True,
                  comment='Reason for blocking: honeypot, low_score, etc.'))
    
    # Add index for blocked predictions to optimize queries for blocked tokens
    op.create_index('ix_predictions_blocked',
        'predictions_outbox', ['blocked_reason'],
        postgresql_where=sa.text('blocked_reason IS NOT NULL'))
    
    # Add index for security check status to optimize pending checks
    op.create_index('ix_predictions_security_status',
        'predictions_outbox', ['security_check_status'],
        postgresql_where=sa.text("security_check_status = 'pending'"))


def downgrade() -> None:
    """
    Remove security check fields from predictions_outbox table.
    """
    # Drop indexes first
    op.drop_index('ix_predictions_security_status', 'predictions_outbox')
    op.drop_index('ix_predictions_blocked', 'predictions_outbox')
    
    # Drop columns
    op.drop_column('predictions_outbox', 'blocked_reason')
    op.drop_column('predictions_outbox', 'security_check_status')
    op.drop_column('predictions_outbox', 'security_check_result')