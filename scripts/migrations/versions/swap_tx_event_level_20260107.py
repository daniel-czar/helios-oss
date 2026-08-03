"""Migrate swap_transactions to event-level uniqueness (signature collisions fix).

Revision ID: swap_tx_event_level_20260107
Revises: pool_stage2_labels_20251228
Create Date: 2026-01-07
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "swap_tx_event_level_20260107"
down_revision = "pool_stage2_labels_20251228"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add deterministic event identity fields.
    op.execute(
        "ALTER TABLE IF EXISTS swap_transactions "
        "ADD COLUMN IF NOT EXISTS instruction_index SMALLINT NOT NULL DEFAULT 0"
    )
    op.execute(
        "ALTER TABLE IF EXISTS swap_transactions "
        "ADD COLUMN IF NOT EXISTS inner_instruction_index SMALLINT NOT NULL DEFAULT -1"
    )

    # Drop signature-only uniqueness (generated name may vary across environments).
    op.execute(
        "ALTER TABLE IF EXISTS swap_transactions "
        "DROP CONSTRAINT IF EXISTS swap_transactions_signature_key"
    )
    op.execute("DROP INDEX IF EXISTS swap_transactions_signature_key")

    # Best-effort: drop any remaining UNIQUE(signature) constraint by introspection.
    op.execute(
        """
        DO $$
        DECLARE
            c_name TEXT;
        BEGIN
            SELECT c.conname INTO c_name
            FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            WHERE t.relname = 'swap_transactions'
              AND c.contype = 'u'
              AND pg_get_constraintdef(c.oid) ILIKE '%UNIQUE (signature)%'
            LIMIT 1;
            IF c_name IS NOT NULL THEN
                EXECUTE format('ALTER TABLE swap_transactions DROP CONSTRAINT %I', c_name);
            END IF;
        END $$;
        """
    )

    # Enforce event-level uniqueness and enable ON CONFLICT composite upserts.
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_swap_tx_event_key
          ON swap_transactions(signature, pool_id, instruction_index, inner_instruction_index);
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ux_swap_tx_event_key")

    # Restore signature-only uniqueness (will fail if duplicates exist).
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint c
                JOIN pg_class t ON t.oid = c.conrelid
                WHERE t.relname = 'swap_transactions'
                  AND c.contype = 'u'
                  AND pg_get_constraintdef(c.oid) ILIKE '%UNIQUE (signature)%'
            ) THEN
                ALTER TABLE swap_transactions
                  ADD CONSTRAINT swap_transactions_signature_key UNIQUE (signature);
            END IF;
        END $$;
        """
    )

    op.execute(
        "ALTER TABLE IF EXISTS swap_transactions DROP COLUMN IF EXISTS instruction_index"
    )
    op.execute(
        "ALTER TABLE IF EXISTS swap_transactions DROP COLUMN IF EXISTS inner_instruction_index"
    )
