from __future__ import annotations

from contextlib import contextmanager

import pytest

from helios.scam_gate.blacklist_builder import BlacklistProvenanceRow
from helios.scam_gate.storage import (
    BlacklistVersionConflictError,
    ScamBlacklistStorage,
)


class _FakeCursor:
    def __init__(self, *, version_exists: bool) -> None:
        self.version_exists = version_exists
        self.execute_calls: list[tuple[str, tuple[object, ...] | None]] = []
        self.executemany_calls: list[tuple[str, list[tuple[object, ...]]]] = []

    def execute(self, query: str, params=None) -> None:
        normalized = " ".join(query.split())
        self.execute_calls.append((normalized, params))

    def executemany(self, query: str, params) -> None:
        normalized = " ".join(query.split())
        self.executemany_calls.append((normalized, list(params)))

    def fetchone(self):
        return (self.version_exists,)


class _FakeDbCore:
    def __init__(self, *, version_exists: bool) -> None:
        self.cursor = _FakeCursor(version_exists=version_exists)

    @contextmanager
    def transaction(self):
        yield self.cursor


def test_storage_raises_when_version_exists_without_replace() -> None:
    storage = ScamBlacklistStorage(_FakeDbCore(version_exists=True))

    with pytest.raises(BlacklistVersionConflictError):
        storage.write_blacklist_version(
            blacklist_version="2026-04-25-v1",
            memberships=("wallet_a",),
            provenance_rows=(BlacklistProvenanceRow("wallet_a", "seed_a", 0, "seed"),),
            replace_existing=False,
        )


def test_storage_replaces_existing_version_and_writes_both_tables() -> None:
    db_core = _FakeDbCore(version_exists=True)
    storage = ScamBlacklistStorage(db_core)

    result = storage.write_blacklist_version(
        blacklist_version="2026-04-25-v1",
        memberships=("wallet_a", "wallet_b"),
        provenance_rows=(
            BlacklistProvenanceRow("wallet_a", "seed_a", 0, "seed"),
            BlacklistProvenanceRow("wallet_b", "seed_a", 1, "downstream"),
        ),
        replace_existing=True,
    )

    assert result.replaced_existing_version is True
    assert result.serving_rows == 2
    assert result.provenance_rows == 2

    delete_queries = [
        query
        for query, _params in db_core.cursor.execute_calls
        if query.startswith("DELETE")
    ]
    assert delete_queries == [
        "DELETE FROM scam_blacklist_provenance WHERE blacklist_version = %s",
        "DELETE FROM scam_blacklist WHERE blacklist_version = %s",
    ]

    serving_insert = db_core.cursor.executemany_calls[0]
    provenance_insert = db_core.cursor.executemany_calls[1]
    assert serving_insert[1] == [
        ("wallet_a", "2026-04-25-v1"),
        ("wallet_b", "2026-04-25-v1"),
    ]
    assert provenance_insert[1] == [
        ("wallet_a", "seed_a", 0, "seed", "2026-04-25-v1"),
        ("wallet_b", "seed_a", 1, "downstream", "2026-04-25-v1"),
    ]
