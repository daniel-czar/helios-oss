"""
Add pipeline_write_meta side-meta table for provenance of swaps/volume windows.

Revision ID: pipeline_write_meta_20251124
Revises: reference_pool_20251120
Create Date: 2025-11-24 00:00:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = 'pipeline_write_meta_20251124'
down_revision = 'reference_pool_20251120'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Create table
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pipeline_write_meta (
            table_name TEXT NOT NULL,
            key_hash TEXT NOT NULL,
            key_components JSONB NOT NULL,
            source TEXT NOT NULL,
            backfill_run_id TEXT,
            price_provenance TEXT,
            lp_parsing_status TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW(),
            updated_at TIMESTAMPTZ DEFAULT NOW(),
            PRIMARY KEY (table_name, key_hash)
        );
        """
    )
    # Indexes
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pipeline_write_meta_components ON pipeline_write_meta USING GIN (key_components)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pipeline_write_meta_created ON pipeline_write_meta (created_at DESC)"
    )
    # Update trigger function
    op.execute(
        """
        CREATE OR REPLACE FUNCTION update_pipeline_write_meta_updated_at()
        RETURNS TRIGGER AS $$
        BEGIN
            NEW.updated_at = NOW();
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    # Trigger
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_trigger WHERE tgname = 'trigger_update_pipeline_write_meta_updated_at'
            ) THEN
                CREATE TRIGGER trigger_update_pipeline_write_meta_updated_at
                BEFORE UPDATE ON pipeline_write_meta
                FOR EACH ROW
                EXECUTE FUNCTION update_pipeline_write_meta_updated_at();
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    # Drop trigger and function first (safe if exist)
    op.execute(
        "DROP TRIGGER IF EXISTS trigger_update_pipeline_write_meta_updated_at ON pipeline_write_meta"
    )
    op.execute("DROP FUNCTION IF EXISTS update_pipeline_write_meta_updated_at()")
    # Drop indexes and table
    op.execute("DROP INDEX IF EXISTS idx_pipeline_write_meta_components")
    op.execute("DROP INDEX IF EXISTS idx_pipeline_write_meta_created")
    op.execute("DROP TABLE IF EXISTS pipeline_write_meta CASCADE")

