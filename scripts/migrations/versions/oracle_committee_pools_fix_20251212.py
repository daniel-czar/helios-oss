"""Mark all three oracle committee pools as reference pools (including CLMM).

Revision ID: oracle_pools_fix_20251212
Revises: oracle_committee_pools_20251212
Create Date: 2025-12-12

"""
from alembic import op
import sqlalchemy as sa
from datetime import datetime, timezone

# revision identifiers, used by Alembic.
revision = "oracle_pools_fix_20251212"
down_revision = "oracle_committee_pools_20251212"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Ensure all 3 oracle committee pools exist and are marked as reference pools."""
    
    # Drop the unique constraint that only allows one reference pool
    # This constraint is obsolete now that we have multiple oracle pools
    op.execute("DROP INDEX IF EXISTS one_reference_pool")
    
    # First, insert the missing CLMM pools if they don't exist
    # These are the two CLMM pools that need to be added
    op.execute("""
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
        VALUES 
        (
            '3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv',  -- Raydium CLMM SOL/USDC
            'CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK',  -- Raydium CLMM program
            'So11111111111111111111111111111111111111112',   -- WSOL
            'EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v',  -- USDC
            'ACTIVE',
            FALSE,  -- Will be set to TRUE in the UPDATE below
            NOW(),
            NOW(),
            NOW()
        ),
        (
            'AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS',  -- Raydium CLMM WSOL/USD1
            'CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK',  -- Raydium CLMM program
            'So11111111111111111111111111111111111111112',   -- WSOL
            'USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB',  -- USD1
            'ACTIVE',
            FALSE,  -- Will be set to TRUE in the UPDATE below
            NOW(),
            NOW(),
            NOW()
        )
        ON CONFLICT (pool_address) DO NOTHING
    """)
    
    # Now mark all three oracle committee pools as reference pools
    op.execute("""
        UPDATE pools 
        SET is_reference_pool = TRUE 
        WHERE pool_address IN (
            '58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2',  -- Raydium V4 SOL/USDC (already marked)
            '3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv',  -- Raydium CLMM SOL/USDC
            'AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS'   -- Raydium CLMM WSOL/USD1
        )
    """)


def downgrade() -> None:
    """Unmark the two new CLMM pools as reference pools (V4 pool was already reference)."""
    
    # Only unmark the two NEW pools that we added
    # The V4 SOL/USDC pool was already marked as reference, so we don't touch it
    op.execute("""
        UPDATE pools 
        SET is_reference_pool = FALSE
        WHERE pool_address IN (
            '3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv',  -- Raydium CLMM SOL/USDC
            'AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS'   -- Raydium CLMM WSOL/USD1
        )
    """)
    
    # Recreate the unique constraint (though this is probably not desired anymore)
    op.execute("""
        CREATE UNIQUE INDEX one_reference_pool 
        ON pools (is_reference_pool) 
        WHERE is_reference_pool = TRUE
    """)
    
    # Note: We don't delete the pools in downgrade, as they may have accumulated data
