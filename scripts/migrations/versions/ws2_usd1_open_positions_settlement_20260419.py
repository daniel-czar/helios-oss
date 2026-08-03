"""Persist settlement rail on open_positions for WS2-2 trading-path exits.

Revision ID: ws2_usd1_open_positions_settlement_20260419
Revises: ws2_usd1_settlement_foundation_20260419
Create Date: 2026-04-19
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "ws2_usd1_open_positions_settlement_20260419"
down_revision: Union[str, None] = "ws2_usd1_settlement_foundation_20260419"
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
        "open_positions",
        sa.Column("settlement_mint", sa.String(length=44), nullable=True),
    )

    op.execute(
        """
        UPDATE open_positions AS op
        SET settlement_mint = {settlement_expr}
        FROM pools AS p
        WHERE p.pool_address = op.pool_address
          AND op.settlement_mint IS NULL
        """.format(
            settlement_expr=_settlement_expr("p"),
        )
    )
    op.execute(
        """
        UPDATE open_positions
        SET settlement_mint = '{usdc_mint}'
        WHERE settlement_mint IS NULL
        """.format(
            usdc_mint=USDC_SETTLEMENT_MINT,
        )
    )


def downgrade() -> None:
    op.drop_column("open_positions", "settlement_mint")
