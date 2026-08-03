"""Add WS2 USD1 settlement foundation columns.

Revision ID: ws2_usd1_settlement_foundation_20260419
Revises: reintroduce_usd1_oracle_lane_20260419
Create Date: 2026-04-19
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "ws2_usd1_settlement_foundation_20260419"
down_revision: Union[str, None] = "reintroduce_usd1_oracle_lane_20260419"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

USDC_SETTLEMENT_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
WSOL_SETTLEMENT_MINT = "So11111111111111111111111111111111111111112"
USD1_SETTLEMENT_MINT = "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB"


def _pools_has_column(column_name: str) -> bool:
    """Return whether the live pools table already has one column."""

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    return any(
        column["name"] == column_name for column in inspector.get_columns("pools")
    )


def _settlement_expr(pool_alias: str) -> str:
    """Return a SQL expression resolving settlement from the live pools shape."""

    quote_mints_sql = (
        f"'{USDC_SETTLEMENT_MINT}', "
        f"'{WSOL_SETTLEMENT_MINT}', "
        f"'{USD1_SETTLEMENT_MINT}'"
    )
    derived_from_raw = f"""
    CASE
        WHEN {pool_alias}.token1_address IN ({quote_mints_sql})
             AND {pool_alias}.token2_address NOT IN ({quote_mints_sql})
            THEN {pool_alias}.token1_address
        WHEN {pool_alias}.token2_address IN ({quote_mints_sql})
             AND {pool_alias}.token1_address NOT IN ({quote_mints_sql})
            THEN {pool_alias}.token2_address
        ELSE '{USDC_SETTLEMENT_MINT}'
    END
    """
    if _pools_has_column("quote_mint"):
        return f"""
        CASE
            WHEN {pool_alias}.quote_mint IN ({quote_mints_sql})
                THEN {pool_alias}.quote_mint
            ELSE {derived_from_raw}
        END
        """
    return derived_from_raw


def upgrade() -> None:
    op.add_column(
        "execution_intents",
        sa.Column("settlement_mint", sa.String(length=44), nullable=True),
    )
    op.add_column(
        "execution_intents",
        sa.Column(
            "intent_scope",
            sa.String(length=32),
            nullable=False,
            server_default="trade",
        ),
    )
    op.execute(
        """
        UPDATE execution_intents AS ei
        SET settlement_mint = {settlement_expr}
        FROM pools AS p
        WHERE p.pool_address = ei.pool_address
          AND ei.settlement_mint IS NULL
        """.format(settlement_expr=_settlement_expr("p"))
    )
    op.execute(
        """
        UPDATE execution_intents
        SET settlement_mint = '{usdc_mint}'
        WHERE settlement_mint IS NULL
        """.format(usdc_mint=USDC_SETTLEMENT_MINT)
    )
    op.create_index(
        "idx_execution_intents_settlement_mint",
        "execution_intents",
        ["settlement_mint"],
    )

    op.add_column(
        "trading_inventory_log",
        sa.Column(
            "usd1_balance_lamports",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "trading_inventory_log",
        sa.Column("aggregate_stable_nav_usd", sa.Numeric(24, 8), nullable=True),
    )
    op.add_column(
        "trading_inventory_log",
        sa.Column(
            "stablecoin_operational_floor_usd",
            sa.Numeric(24, 8),
            nullable=True,
        ),
    )
    op.add_column(
        "trading_inventory_log",
        sa.Column("usdc_floor_ratio", sa.Numeric(18, 8), nullable=True),
    )
    op.add_column(
        "trading_inventory_log",
        sa.Column("usd1_floor_ratio", sa.Numeric(18, 8), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("trading_inventory_log", "usd1_floor_ratio")
    op.drop_column("trading_inventory_log", "usdc_floor_ratio")
    op.drop_column("trading_inventory_log", "stablecoin_operational_floor_usd")
    op.drop_column("trading_inventory_log", "aggregate_stable_nav_usd")
    op.drop_column("trading_inventory_log", "usd1_balance_lamports")

    op.drop_index(
        "idx_execution_intents_settlement_mint",
        table_name="execution_intents",
    )
    op.drop_column("execution_intents", "intent_scope")
    op.drop_column("execution_intents", "settlement_mint")
