"""Create pool_stage2_labels table for tick-derived stage 2 targets.

Revision ID: pool_stage2_labels_20251228
Revises: pool_grid_15s_ml_20251228
Create Date: 2025-12-28
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "pool_stage2_labels_20251228"
down_revision = "pool_grid_15s_ml_20251228"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pool_stage2_labels (
          dataset_id TEXT NOT NULL,
          pool_id VARCHAR(44) NOT NULL,

          created_time TIMESTAMPTZ NOT NULL,
          t_entry TIMESTAMPTZ NOT NULL,
          t_horizon TIMESTAMPTZ NOT NULL,

          baseline_price_state DECIMAL(20, 8),
          baseline_price_source TEXT NOT NULL,

          stop_loss_pct DECIMAL(6, 4) NOT NULL,
          stop_loss_hit BOOLEAN NOT NULL,
          stop_loss_hit_ts TIMESTAMPTZ,
          stop_loss_hit_signature VARCHAR(88),

          max_multiple DECIMAL(20, 8),
          max_multiple_ts TIMESTAMPTZ,
          max_multiple_signature VARCHAR(88),

          label TEXT NOT NULL,
          label_meta JSONB,

          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

          PRIMARY KEY (dataset_id, pool_id, t_entry)
        );
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_pool_stage2_labels_label
          ON pool_stage2_labels(label);
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_pool_stage2_labels_pool_entry
          ON pool_stage2_labels(pool_id, t_entry DESC);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pool_stage2_labels CASCADE")

