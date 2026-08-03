"""Reintroduce the chosen WSOL/USD1 oracle lane into the live committee.

Revision ID: reintroduce_usd1_oracle_lane_20260419
Revises: entry_liquidity_hold_20260413
Create Date: 2026-04-19 00:00:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "reintroduce_usd1_oracle_lane_20260419"
down_revision = "entry_liquidity_hold_20260413"
branch_labels = None
depends_on = None


RAYDIUM_CLMM_WSOL_USD1 = "AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS"

ORACLE_V21_POOLS = (
    "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2",  # Raydium V4 SOL/USDC
    "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv",  # Raydium CLMM SOL/USDC
    "8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie",  # Meteora DAMM v2 SOL/USDC
    "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE",  # Orca Whirlpool SOL/USDC
    RAYDIUM_CLMM_WSOL_USD1,  # Raydium CLMM WSOL/USD1
)


def upgrade() -> None:
    """Ensure the chosen WSOL/USD1 pool is present and committee rows stay live."""
    op.execute(
        f"""
        INSERT INTO pools (
            pool_address,
            program_id,
            token1_address,
            token2_address,
            status,
            is_reference_pool,
            created_at,
            updated_at,
            status_changed_at
        )
        VALUES (
            {repr(RAYDIUM_CLMM_WSOL_USD1)},  -- Raydium CLMM WSOL/USD1
            'CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK',  -- Raydium CLMM program
            'So11111111111111111111111111111111111111112',  -- WSOL
            'USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB',  -- USD1
            'ACTIVE',
            FALSE,
            NOW(),
            NOW(),
            NOW()
        )
        ON CONFLICT (pool_address) DO NOTHING
        """
    )

    op.execute(
        f"""
        UPDATE pools
        SET is_reference_pool = TRUE,
            status = 'ACTIVE',
            updated_at = NOW()
        WHERE pool_address IN ({", ".join(repr(pool) for pool in ORACLE_V21_POOLS)})
        """
    )


def downgrade() -> None:
    """Unmark the reintroduced WSOL/USD1 oracle lane as a reference pool."""
    op.execute(
        f"""
        UPDATE pools
        SET is_reference_pool = FALSE,
            updated_at = NOW()
        WHERE pool_address = {repr(RAYDIUM_CLMM_WSOL_USD1)}
        """
    )
