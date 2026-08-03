"""
Mark SOL/USDC pool as the reference pool (is_reference_pool = TRUE).

Revision ID: reference_pool_20251120
Revises: traders_20251110
Create Date: 2025-11-20 00:00:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = 'reference_pool_20251120'
down_revision = 'traders_20251110'
branch_labels = None
depends_on = None


REFERENCE_POOL_ADDRESS = '58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2'  # SOL/USDC (Raydium)


def upgrade() -> None:
    # Idempotent data migration: mark the SOL/USDC pricing canary as the single reference pool.
    # Assumes a unique constraint or application-level enforcement prevents multiple TRUE values.
    op.execute(
        f"""
        UPDATE pools
        SET is_reference_pool = TRUE
        WHERE pool_address = '{REFERENCE_POOL_ADDRESS}';
        """
    )


def downgrade() -> None:
    # Revert the flag for the specific pool only.
    op.execute(
        f"""
        UPDATE pools
        SET is_reference_pool = FALSE
        WHERE pool_address = '{REFERENCE_POOL_ADDRESS}';
        """
    )

