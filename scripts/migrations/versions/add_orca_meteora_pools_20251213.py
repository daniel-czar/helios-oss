"""Add Orca Whirlpool + Meteora DAMM v2 SOL/USDC pools as reference pools.

Revision ID: add_orca_meteora_pools_20251213
Revises: oracle_pools_fix_20251212, add_pool_reaper_columns_20251126, sol_usd_historical_20251212
Create Date: 2025-12-13
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "add_orca_meteora_pools_20251213"
down_revision = (
    "oracle_pools_fix_20251212",
    "add_pool_reaper_columns_20251126",
    "sol_usd_historical_20251212",
)
branch_labels = None
depends_on = None


ORCA_WHIRLPOOL_SOL_USDC = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"
METEORA_DAMM_V2_SOL_USDC = "8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie"

ORACLE_V2_POOLS = (
    "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2",  # Raydium V4 SOL/USDC
    "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv",  # Raydium CLMM SOL/USDC
    METEORA_DAMM_V2_SOL_USDC,  # Meteora DAMM v2 SOL/USDC
    ORCA_WHIRLPOOL_SOL_USDC,  # Orca Whirlpool SOL/USDC
)


def upgrade() -> None:
    op.execute(
        f"""
        INSERT INTO pools (
            pool_address,
            program_id,
            token1_address,
            token2_address,
            status,
            is_reference_pool,
            potentially_established,
            created_at,
            updated_at,
            status_changed_at
        )
        VALUES
            (
                {repr(METEORA_DAMM_V2_SOL_USDC)},  -- Meteora DAMM v2 SOL/USDC
                'cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG',  -- Meteora DAMM v2 program
                'So11111111111111111111111111111111111111112',  -- WSOL
                'EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v', -- USDC
                'ACTIVE',
                TRUE,
                TRUE,
                NOW(),
                NOW(),
                NOW()
            ),
            (
                {repr(ORCA_WHIRLPOOL_SOL_USDC)},  -- Orca Whirlpool SOL/USDC
                'whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc',  -- Orca Whirlpool program
                'So11111111111111111111111111111111111111112',  -- WSOL
                'EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v', -- USDC
                'ACTIVE',
                TRUE,
                TRUE,
                NOW(),
                NOW(),
                NOW()
            )
        ON CONFLICT (pool_address) DO UPDATE SET
            is_reference_pool = TRUE,
            potentially_established = TRUE,
            updated_at = NOW()
        """
    )

    op.execute(
        f"""
        UPDATE pools
        SET is_reference_pool = TRUE,
            updated_at = NOW()
        WHERE pool_address IN ({", ".join(repr(p) for p in ORACLE_V2_POOLS)})
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        UPDATE pools
        SET is_reference_pool = FALSE
        WHERE pool_address IN ({repr(METEORA_DAMM_V2_SOL_USDC)},
                               {repr(ORCA_WHIRLPOOL_SOL_USDC)})
        """
    )
