"""Increase price column precision to avoid 0E-8 rounding.

Revision ID: price_precision_20260107
Revises: swap_tx_event_level_20260107
Create Date: 2026-01-07
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "price_precision_20260107"
down_revision = "swap_tx_event_level_20260107"
branch_labels = None
depends_on = None


def _alter_numeric_scale_if_present(
    *, table: str, column: str, new_type: str, using_expr: str
) -> None:
    # Note: Postgres does not support ALTER COLUMN IF EXISTS, so we guard via
    # information_schema and execute dynamic SQL.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = '{table}'
                  AND column_name = '{column}'
            ) THEN
                EXECUTE 'ALTER TABLE {table} ALTER COLUMN {column} TYPE {new_type} USING {using_expr}';
            END IF;
        END $$;
        """
    )


def upgrade() -> None:
    # Primary price fields (directly observed rounding-to-zero risk).
    _alter_numeric_scale_if_present(
        table="swap_transactions",
        column="price_per_token",
        new_type="NUMERIC(38, 18)",
        using_expr="price_per_token::numeric",
    )
    _alter_numeric_scale_if_present(
        table="volume_windows_15s",
        column="closing_price",
        new_type="NUMERIC(38, 18)",
        using_expr="closing_price::numeric",
    )

    # Derived/consumer price fields where 8dp can truncate small values.
    _alter_numeric_scale_if_present(
        table="pool_grid_15s_ml",
        column="price_last_swap",
        new_type="NUMERIC(38, 18)",
        using_expr="price_last_swap::numeric",
    )
    _alter_numeric_scale_if_present(
        table="pool_grid_15s_ml",
        column="price_state",
        new_type="NUMERIC(38, 18)",
        using_expr="price_state::numeric",
    )
    _alter_numeric_scale_if_present(
        table="pool_stage2_labels",
        column="baseline_price_state",
        new_type="NUMERIC(38, 18)",
        using_expr="baseline_price_state::numeric",
    )
    _alter_numeric_scale_if_present(
        table="pool_stage2_labels",
        column="max_multiple",
        new_type="NUMERIC(38, 18)",
        using_expr="max_multiple::numeric",
    )


def downgrade() -> None:
    # Downgrade reintroduces 8dp rounding. We round instead of a raw cast so the
    # downgrade does not fail when values have >8 decimals.
    _alter_numeric_scale_if_present(
        table="swap_transactions",
        column="price_per_token",
        new_type="NUMERIC(20, 8)",
        using_expr="ROUND(price_per_token::numeric, 8)",
    )
    _alter_numeric_scale_if_present(
        table="volume_windows_15s",
        column="closing_price",
        new_type="NUMERIC(20, 8)",
        using_expr="ROUND(closing_price::numeric, 8)",
    )

    _alter_numeric_scale_if_present(
        table="pool_grid_15s_ml",
        column="price_last_swap",
        new_type="NUMERIC(20, 8)",
        using_expr="ROUND(price_last_swap::numeric, 8)",
    )
    _alter_numeric_scale_if_present(
        table="pool_grid_15s_ml",
        column="price_state",
        new_type="NUMERIC(20, 8)",
        using_expr="ROUND(price_state::numeric, 8)",
    )
    _alter_numeric_scale_if_present(
        table="pool_stage2_labels",
        column="baseline_price_state",
        new_type="NUMERIC(20, 8)",
        using_expr="ROUND(baseline_price_state::numeric, 8)",
    )
    _alter_numeric_scale_if_present(
        table="pool_stage2_labels",
        column="max_multiple",
        new_type="NUMERIC(20, 8)",
        using_expr="ROUND(max_multiple::numeric, 8)",
    )

