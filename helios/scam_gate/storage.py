"""Transactional storage for scam-blacklist builder output."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Sequence

from helios.database.core import DbCore

if TYPE_CHECKING:
    from helios.scam_gate.blacklist_builder import BlacklistProvenanceRow


class BlacklistVersionConflictError(RuntimeError):
    """Raised when a blacklist version already exists and replacement is disabled."""


@dataclass(frozen=True)
class BlacklistStorageWriteResult:
    """Summary of one blacklist write transaction."""

    blacklist_version: str
    serving_rows: int
    provenance_rows: int
    replaced_existing_version: bool


class ScamBlacklistStorage:
    """Persist blacklist memberships and provenance rows transactionally."""

    def __init__(self, db_core: DbCore) -> None:
        """Initialize the storage wrapper."""
        self._db_core = db_core

    def write_blacklist_version(
        self,
        *,
        blacklist_version: str,
        memberships: Sequence[str],
        provenance_rows: Sequence["BlacklistProvenanceRow"],
        replace_existing: bool,
    ) -> BlacklistStorageWriteResult:
        """Write one blacklist version into the serving and provenance tables."""
        with self._db_core.transaction() as cur:
            cur.execute(
                """
                SELECT
                    EXISTS (
                        SELECT 1
                        FROM scam_blacklist
                        WHERE blacklist_version = %s
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM scam_blacklist_provenance
                        WHERE blacklist_version = %s
                    )
                """,
                (blacklist_version, blacklist_version),
            )
            row = cur.fetchone()
            version_exists = bool(row[0]) if row else False
            if version_exists and not replace_existing:
                raise BlacklistVersionConflictError(
                    f"Blacklist version already exists: {blacklist_version}. "
                    "Use --replace-version to rebuild it safely."
                )

            if version_exists:
                cur.execute(
                    """
                    DELETE FROM scam_blacklist_provenance
                    WHERE blacklist_version = %s
                    """,
                    (blacklist_version,),
                )
                cur.execute(
                    """
                    DELETE FROM scam_blacklist
                    WHERE blacklist_version = %s
                    """,
                    (blacklist_version,),
                )

            if memberships:
                cur.executemany(
                    """
                    INSERT INTO scam_blacklist (
                        wallet_address,
                        blacklist_version
                    )
                    VALUES (%s, %s)
                    """,
                    [
                        (wallet_address, blacklist_version)
                        for wallet_address in memberships
                    ],
                )

            if provenance_rows:
                cur.executemany(
                    """
                    INSERT INTO scam_blacklist_provenance (
                        wallet_address,
                        source_seed_wallet,
                        hop_distance,
                        propagation_direction,
                        blacklist_version
                    )
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    [
                        (
                            row.wallet_address,
                            row.source_seed_wallet,
                            row.hop_distance,
                            row.propagation_direction,
                            blacklist_version,
                        )
                        for row in provenance_rows
                    ],
                )

        return BlacklistStorageWriteResult(
            blacklist_version=blacklist_version,
            serving_rows=len(memberships),
            provenance_rows=len(provenance_rows),
            replaced_existing_version=version_exists and replace_existing,
        )
