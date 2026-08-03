"""Persist both qty_in and qty_out on executed_trades.

Adds ``qty_in`` and ``qty_out`` numeric columns so durable trade rows can
faithfully record both sides of the swap receipt. Existing rows are left
with NULL values; the semantic ``qty`` column is kept unchanged for
backward compatibility.

Also merges the two Alembic heads that diverged on 2026-04-19.

Revision ID: ws2_executed_trades_qty_in_out_20260419
Revises:
    - ws2_executed_trades_mint_identity_20260419
    - ws2_usd1_open_positions_settlement_not_null_20260419
Create Date: 2026-04-19
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "ws2_executed_trades_qty_in_out_20260419"
down_revision: Union[str, Sequence[str], None] = (
    "ws2_executed_trades_mint_identity_20260419",
    "ws2_usd1_open_positions_settlement_not_null_20260419",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "executed_trades",
        sa.Column("qty_in", sa.Numeric(), nullable=True),
    )
    op.add_column(
        "executed_trades",
        sa.Column("qty_out", sa.Numeric(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("executed_trades", "qty_out")
    op.drop_column("executed_trades", "qty_in")
