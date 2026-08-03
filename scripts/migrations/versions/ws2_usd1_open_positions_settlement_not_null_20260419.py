"""Enforce non-null settlement rail identity on open_positions.

Revision ID: ws2_usd1_open_positions_settlement_not_null_20260419
Revises: ws2_usd1_open_positions_settlement_20260419
Create Date: 2026-04-19
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "ws2_usd1_open_positions_settlement_not_null_20260419"
down_revision: Union[str, None] = "ws2_usd1_open_positions_settlement_20260419"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "open_positions",
        "settlement_mint",
        existing_type=sa.String(length=44),
        nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "open_positions",
        "settlement_mint",
        existing_type=sa.String(length=44),
        nullable=True,
    )
