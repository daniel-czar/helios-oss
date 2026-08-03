"""Create sol_usd_historical table for historical SOL/USD prices.

Revision ID: sol_usd_historical_20251212
Revises: reference_prices_20250120
Create Date: 2025-12-12 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "sol_usd_historical_20251212"
down_revision = "reference_prices_20250120"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sol_usd_historical",
        sa.Column("ts", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("price", sa.Numeric(18, 8), nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("idx_sol_usd_historical_ts", "sol_usd_historical", ["ts"])


def downgrade() -> None:
    op.drop_index("idx_sol_usd_historical_ts", table_name="sol_usd_historical")
    op.drop_table("sol_usd_historical")

