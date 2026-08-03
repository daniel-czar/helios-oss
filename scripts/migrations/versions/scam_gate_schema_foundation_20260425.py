"""Add scam-gate schema foundation tables.

Revision ID: scam_gate_schema_foundation_20260425
Revises: pair_role_foundation_20260421
Create Date: 2026-04-25
"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "scam_gate_schema_foundation_20260425"
down_revision: Union[str, Sequence[str], None] = "pair_role_foundation_20260421"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pool_labels (
            pool_id TEXT NOT NULL,
            label_type TEXT NOT NULL,
            detected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            meta JSONB,
            PRIMARY KEY (pool_id, label_type)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_pool_labels_label_type_detected_at
        ON pool_labels (label_type, detected_at DESC)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS scam_blacklist (
            wallet_address TEXT NOT NULL,
            blacklist_version TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (wallet_address, blacklist_version)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_scam_blacklist_version_wallet
        ON scam_blacklist (blacklist_version, wallet_address)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS scam_blacklist_provenance (
            wallet_address TEXT NOT NULL,
            source_seed_wallet TEXT NOT NULL,
            hop_distance INTEGER NOT NULL,
            propagation_direction TEXT NOT NULL,
            blacklist_version TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (wallet_address, source_seed_wallet, blacklist_version)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_scam_blacklist_provenance_version_seed
        ON scam_blacklist_provenance (blacklist_version, source_seed_wallet)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_scam_blacklist_provenance_version_seed")
    op.execute("DROP TABLE IF EXISTS scam_blacklist_provenance")

    op.execute("DROP INDEX IF EXISTS idx_scam_blacklist_version_wallet")
    op.execute("DROP TABLE IF EXISTS scam_blacklist")

    op.execute("DROP INDEX IF EXISTS idx_pool_labels_label_type_detected_at")
    op.execute("DROP TABLE IF EXISTS pool_labels")
