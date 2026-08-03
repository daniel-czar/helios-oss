"""Persist durable input/output mint identity on executed_trades.

Revision ID: ws2_executed_trades_mint_identity_20260419
Revises: ws2_usd1_open_positions_settlement_20260419
Create Date: 2026-04-19
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "ws2_executed_trades_mint_identity_20260419"
down_revision: Union[str, None] = "ws2_usd1_open_positions_settlement_20260419"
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


def _open_positions_token_column() -> str:
    """Return the live token mint column name on open_positions."""

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    column_names = {
        column["name"] for column in inspector.get_columns("open_positions")
    }
    if "token_address" in column_names:
        return "token_address"
    if "token_mint_address" in column_names:
        return "token_mint_address"
    raise RuntimeError(
        "open_positions is missing both token_address and token_mint_address; "
        "cannot backfill executed_trades mint identity safely."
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
    open_positions_token_column = _open_positions_token_column()
    op.add_column(
        "executed_trades",
        sa.Column("input_mint", sa.String(length=44), nullable=True),
    )
    op.add_column(
        "executed_trades",
        sa.Column("output_mint", sa.String(length=44), nullable=True),
    )

    op.execute(
        """
        UPDATE executed_trades AS et
        SET
            input_mint = CASE
                WHEN et.side = 'BUY' THEN COALESCE(opos.settlement_mint, {settlement_expr})
                WHEN et.side = 'SELL' THEN opos.{open_positions_token_column}
                ELSE et.input_mint
            END,
            output_mint = CASE
                WHEN et.side = 'BUY' THEN opos.{open_positions_token_column}
                WHEN et.side = 'SELL' THEN COALESCE(opos.settlement_mint, {settlement_expr})
                ELSE et.output_mint
            END
        FROM open_positions AS opos
        LEFT JOIN pools AS p
          ON p.pool_address = opos.pool_address
        WHERE opos.id = et.position_id
          AND (et.input_mint IS NULL OR et.output_mint IS NULL)
        """.format(
            settlement_expr=_settlement_expr("p"),
            open_positions_token_column=open_positions_token_column,
        )
    )


def downgrade() -> None:
    op.drop_column("executed_trades", "output_mint")
    op.drop_column("executed_trades", "input_mint")
