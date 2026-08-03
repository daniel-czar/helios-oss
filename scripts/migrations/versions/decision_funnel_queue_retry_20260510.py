"""Add decision funnel queue disposition and retry state.

Revision ID: decision_funnel_queue_retry_20260510
Revises: scam_gate_schema_foundation_20260425
Create Date: 2026-05-10
"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "decision_funnel_queue_retry_20260510"
down_revision: Union[str, Sequence[str], None] = "scam_gate_schema_foundation_20260425"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_constraint_if_missing(name: str, table: str, definition: str) -> None:
    """Create a check constraint only when it is not already present."""

    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = '{name}'
            ) THEN
                ALTER TABLE {table}
                ADD CONSTRAINT {name}
                {definition};
            END IF;
        END$$;
        """
    )


def upgrade() -> None:
    """Apply the decision funnel queue and retry-state substrate."""

    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox ADD COLUMN IF NOT EXISTS queue_disposition TEXT"
    )
    op.execute(
        "UPDATE predictions_outbox "
        "SET queue_disposition = 'trading_claimable' "
        "WHERE queue_disposition IS NULL"
    )
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox "
        "ALTER COLUMN queue_disposition SET DEFAULT 'trading_claimable'"
    )
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox "
        "ALTER COLUMN queue_disposition SET NOT NULL"
    )
    _add_constraint_if_missing(
        "ck_predictions_outbox_queue_disposition",
        "predictions_outbox",
        "CHECK (queue_disposition IN ('trading_claimable', 'audit_only'))",
    )

    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox ALTER COLUMN buy_probability DROP NOT NULL"
    )
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox ALTER COLUMN frontier_model_version TYPE TEXT"
    )
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox ALTER COLUMN frontier_model_version DROP NOT NULL"
    )
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox ALTER COLUMN feature_hash_t15 TYPE TEXT"
    )
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox ALTER COLUMN feature_hash_t15 DROP NOT NULL"
    )
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox ALTER COLUMN exit_model_version TYPE TEXT"
    )
    op.execute(
        "ALTER TABLE IF EXISTS predictions_outbox ALTER COLUMN feature_hash_t30 TYPE TEXT"
    )

    for column_sql in (
        "decision_funnel_version TEXT",
        "decision_route TEXT",
        "decision_reason TEXT",
        "decision_trace JSONB",
        "sidecar_versions JSONB",
        "sidecar_provenance JSONB",
        "exit_policy_id TEXT",
        "exit_policy_version TEXT",
        "exit_target_multiple NUMERIC",
        "exit_max_hold_seconds INTEGER",
    ):
        op.execute(
            "ALTER TABLE IF EXISTS predictions_outbox "
            f"ADD COLUMN IF NOT EXISTS {column_sql}"
        )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS prediction_funnel_attempts (
            pool_address TEXT NOT NULL,
            runtime_family TEXT NOT NULL,
            funnel_version TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            first_failure_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_failure_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            next_eligible_at TIMESTAMPTZ NOT NULL,
            last_failure_code TEXT NOT NULL,
            last_failure_class TEXT NOT NULL,
            alert_state TEXT NOT NULL DEFAULT 'tracking',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (pool_address, runtime_family, funnel_version)
        )
        """
    )
    _add_constraint_if_missing(
        "ck_prediction_funnel_attempts_alert_state",
        "prediction_funnel_attempts",
        "CHECK (alert_state IN ('tracking', 'alert_due', 'alerted'))",
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_prediction_funnel_attempts_due
        ON prediction_funnel_attempts (next_eligible_at)
        WHERE alert_state IN ('tracking', 'alert_due')
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_predictions_outbox_trading_claimable
        ON predictions_outbox (ts_utc)
        WHERE processed = false
          AND skipped IS NOT TRUE
          AND in_flight = false
          AND queue_disposition = 'trading_claimable'
        """
    )


def downgrade() -> None:
    """Remove the decision funnel queue and retry-state substrate."""

    op.execute("DROP INDEX IF EXISTS idx_predictions_outbox_trading_claimable")
    op.execute("DROP INDEX IF EXISTS idx_prediction_funnel_attempts_due")
    op.execute("DROP TABLE IF EXISTS prediction_funnel_attempts")
    for column_name in (
        "exit_max_hold_seconds",
        "exit_target_multiple",
        "exit_policy_version",
        "exit_policy_id",
        "sidecar_provenance",
        "sidecar_versions",
        "decision_trace",
        "decision_reason",
        "decision_route",
        "decision_funnel_version",
        "queue_disposition",
    ):
        op.execute(
            "ALTER TABLE IF EXISTS predictions_outbox "
            f"DROP COLUMN IF EXISTS {column_name}"
        )
