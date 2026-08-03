# helios/migrations/versions/a2b3c4d5e6f7_add_skipped_column_to_predictions_outbox.py
"""
Adds the 'skipped' column to the predictions_outbox table.

This column is required by the TradingWorker (WP-T2) to track predictions
that were evaluated by the DecisionAndRiskEngine but rejected. This provides a
clear audit trail and prevents the worker from re-evaluating rejected
predictions in every cycle.

Revision ID: a2b3c4d5e6f7
Revises: a1b2c3d4e5f6
Create Date: 2025-08-01 15:00:00.123456
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'a2b3c4d5e6f7'
down_revision = 'a1b2c3d4e5f6'
branch_labels = None
depends_on = None


def upgrade() -> None:
    """
    Adds the nullable boolean `skipped` column to `predictions_outbox`.
    """
    op.add_column(
        'predictions_outbox',
        sa.Column(
            'skipped',
            sa.BOOLEAN(),
            nullable=True,
            server_default=sa.text('false')
        )
    )
    op.drop_index('idx_predictions_outbox_unprocessed', table_name='predictions_outbox')
    op.create_index(
        'idx_predictions_outbox_unprocessed',
        'predictions_outbox',
        ['ts_utc'],
        unique=False,
        postgresql_where=sa.text("processed = false AND skipped IS NOT TRUE")
    )


def downgrade() -> None:
    """
    Removes the `skipped` column from `predictions_outbox`.
    """
    op.drop_index('idx_predictions_outbox_unprocessed', table_name='predictions_outbox')
    op.create_index(
        'idx_predictions_outbox_unprocessed',
        'predictions_outbox',
        ['ts_utc'],
        unique=False,
        postgresql_where=sa.text('processed = false')
    )
    op.drop_column('predictions_outbox', 'skipped')