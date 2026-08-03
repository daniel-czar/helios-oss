"""
Mark all SOL/USD oracle committee pools as reference pools (is_reference_pool = TRUE).

Revision ID: oracle_committee_pools_20251212
Revises: 303de0c61002_fixed
Create Date: 2025-12-12 00:00:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "oracle_committee_pools_20251212"
down_revision = "303de0c61002_fixed"
branch_labels = None
depends_on = None


ORACLE_COMMITTEE_POOLS = (
    "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2",  # Raydium V4 SOL/USDC (existing reference pool)
    "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv",  # Raydium CLMM SOL/USDC
    "AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS",  # Raydium CLMM WSOL/USD1
)


def upgrade() -> None:
    # Idempotent data migration: mark all oracle committee pools as reference pools.
    op.execute(
        f"""
        UPDATE pools
        SET is_reference_pool = TRUE
        WHERE pool_address IN ({", ".join(repr(p) for p in ORACLE_COMMITTEE_POOLS)});
        """
    )


def downgrade() -> None:
    # Only unmark the two CLMM pools; the V4 SOL/USDC reference pool remains protected
    clmm_pools = ORACLE_COMMITTEE_POOLS[1:]
    op.execute(
        f"""
        UPDATE pools
        SET is_reference_pool = FALSE
        WHERE pool_address IN ({", ".join(repr(p) for p in clmm_pools)});
        """
    )
