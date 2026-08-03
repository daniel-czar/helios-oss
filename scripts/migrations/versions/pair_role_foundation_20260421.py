"""Add phase-0 canonical pool-role columns and invariants.

Revision ID: pair_role_foundation_20260421
Revises: ws2_executed_trades_qty_in_out_20260419
Create Date: 2026-04-21
"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "pair_role_foundation_20260421"
down_revision: Union[str, Sequence[str], None] = (
    "ws2_executed_trades_qty_in_out_20260419"
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_constraint_if_missing(name: str, definition: str) -> None:
    """Create a constraint only when it is not already present."""

    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = '{name}'
            ) THEN
                ALTER TABLE pools
                ADD CONSTRAINT {name}
                {definition};
            END IF;
        END$$;
        """
    )


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "ADD COLUMN IF NOT EXISTS main_token_mint VARCHAR(44)"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "ADD COLUMN IF NOT EXISTS settlement_mint VARCHAR(44)"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "ADD COLUMN IF NOT EXISTS main_token_side VARCHAR(6)"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "ADD COLUMN IF NOT EXISTS settlement_side VARCHAR(6)"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "ADD COLUMN IF NOT EXISTS pair_role_version SMALLINT DEFAULT 0"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools " "ADD COLUMN IF NOT EXISTS base_mint VARCHAR(44)"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools " "ADD COLUMN IF NOT EXISTS quote_mint VARCHAR(44)"
    )

    op.execute("UPDATE pools SET pair_role_version = 0 WHERE pair_role_version IS NULL")
    op.execute(
        "ALTER TABLE IF EXISTS pools ALTER COLUMN pair_role_version SET DEFAULT 0"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools ALTER COLUMN pair_role_version SET NOT NULL"
    )

    _add_constraint_if_missing(
        "ck_pools_pair_role_version_domain",
        "CHECK (pair_role_version IN (0, 1))",
    )
    _add_constraint_if_missing(
        "ck_pools_main_token_side_domain",
        "CHECK (main_token_side IS NULL OR main_token_side IN ('token1', 'token2'))",
    )
    _add_constraint_if_missing(
        "ck_pools_settlement_side_domain",
        "CHECK (settlement_side IS NULL OR settlement_side IN ('token1', 'token2'))",
    )
    _add_constraint_if_missing(
        "ck_pools_main_token_side_raw_match",
        """
        CHECK (
            (main_token_side IS NULL AND main_token_mint IS NULL)
            OR (main_token_side = 'token1' AND main_token_mint = token1_address)
            OR (main_token_side = 'token2' AND main_token_mint = token2_address)
        )
        """,
    )
    _add_constraint_if_missing(
        "ck_pools_settlement_side_raw_match",
        """
        CHECK (
            (settlement_side IS NULL AND settlement_mint IS NULL)
            OR (settlement_side = 'token1' AND settlement_mint = token1_address)
            OR (settlement_side = 'token2' AND settlement_mint = token2_address)
        )
        """,
    )
    _add_constraint_if_missing(
        "ck_pools_pair_role_v1_shape",
        """
        CHECK (
            pair_role_version = 0
            OR (
                (
                    main_token_mint IS NULL
                    AND settlement_mint IS NULL
                    AND main_token_side IS NULL
                    AND settlement_side IS NULL
                    AND base_mint IS NULL
                    AND quote_mint IS NULL
                )
                OR (
                    main_token_mint IS NOT NULL
                    AND settlement_mint IS NOT NULL
                    AND main_token_side IS NOT NULL
                    AND settlement_side IS NOT NULL
                    AND main_token_side <> settlement_side
                    AND base_mint = main_token_mint
                    AND quote_mint = settlement_mint
                )
            )
        )
        """,
    )

    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pools_status_settlement_mint "
        "ON pools (status, settlement_mint)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pools_status_main_token_mint "
        "ON pools (status, main_token_mint)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pools_pair_role_version_status "
        "ON pools (pair_role_version, status)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_pools_pair_role_version_status")
    op.execute("DROP INDEX IF EXISTS idx_pools_status_main_token_mint")
    op.execute("DROP INDEX IF EXISTS idx_pools_status_settlement_mint")

    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "DROP CONSTRAINT IF EXISTS ck_pools_pair_role_v1_shape"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "DROP CONSTRAINT IF EXISTS ck_pools_settlement_side_raw_match"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "DROP CONSTRAINT IF EXISTS ck_pools_main_token_side_raw_match"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "DROP CONSTRAINT IF EXISTS ck_pools_settlement_side_domain"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "DROP CONSTRAINT IF EXISTS ck_pools_main_token_side_domain"
    )
    op.execute(
        "ALTER TABLE IF EXISTS pools "
        "DROP CONSTRAINT IF EXISTS ck_pools_pair_role_version_domain"
    )

    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS quote_mint")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS base_mint")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS pair_role_version")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS settlement_side")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS main_token_side")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS settlement_mint")
    op.execute("ALTER TABLE IF EXISTS pools DROP COLUMN IF EXISTS main_token_mint")
