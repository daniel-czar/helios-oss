"""Shared test fixtures for prod-like test DB script tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.db.prod_like_test_db_common import normalized_dsn_hash


def baseline_seed_payload() -> dict[str, object]:
    """Return a canonical seed payload fixture."""

    return {
        "tokens": [
            {
                "address": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                "symbol": "USDC",
                "name": "USDC",
                "decimals": 6,
            },
            {
                "address": "So11111111111111111111111111111111111111112",
                "symbol": "WSOL",
                "name": "Wrapped SOL",
                "decimals": 9,
            },
        ],
        "reference_pools": [
            {
                "pool_address": "pool-a",
                "program_id": "program-a",
                "token1_address": "So11111111111111111111111111111111111111112",
                "token2_address": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
                "status": "ACTIVE",
                "potentially_established": True,
            }
        ],
        "trading_bankroll": {"id": 1, "balance_usd": "100"},
        "model_registry": [
            {
                "artifact_name": "frontier_model_xgb_buy_v1",
                "artifact_version": "v1.0",
                "file_path": "frontier_model_xgb_buy_v1.joblib",
                "file_checksum_sha256": "3" * 64,
                "notes": "ok",
            }
        ],
    }


def baseline_metadata_payload() -> dict[str, object]:
    """Return a canonical metadata payload fixture."""

    return {
        "captured_at_utc": "2026-04-19T00:00:00Z",
        "source_git_sha": "deadbeef",
        "production_fingerprint": {
            "host": "prod.example.com",
            "port": 5432,
            "database": "helios_prod_db",
            "user": "helios",
            "normalized_dsn_hash": normalized_dsn_hash(
                "postgresql://helios@prod.example.com:5432/helios_prod_db"
            ),
        },
        "postgres_contract": {"target_major_version": 16},
        "safe_db_name_patterns": ["*test*", "*smoke*"],
        "schema_catalog_snapshot": {
            "tables": [{"table_name": "alembic_version"}],
            "columns": [],
            "indexes": [],
            "constraints": [],
        },
        "schema_catalog_fingerprint_sha256": "a" * 64,
        "reference_pool_order": ["pool-a"],
        "expected_counts": {
            "tokens": 2,
            "reference_pools": 1,
            "model_registry": 1,
        },
        "prod_model_registry_snapshot": [
            {
                "artifact_name": "frontier_model_xgb_buy_v1",
                "artifact_version": "v1.0",
                "file_path": "frontier_model_xgb_buy_v1.joblib",
                "file_checksum_sha256": "3" * 64,
                "notes": "ok",
            }
        ],
        "smoke_model_registry_included": [
            {
                "artifact_name": "frontier_model_xgb_buy_v1",
                "artifact_version": "v1.0",
                "file_path": "frontier_model_xgb_buy_v1.joblib",
                "file_checksum_sha256": "3" * 64,
                "notes": "ok",
            }
        ],
        "smoke_model_registry_excluded": [],
    }


def write_baseline_artifacts(
    base_dir: Path,
    *,
    seed_payload: dict[str, object] | None = None,
    metadata_payload: dict[str, object] | None = None,
    schema_sql: str = "-- schema\nCREATE TABLE alembic_version (version_num text primary key);\n",
    schema_state_sql: str = (
        "INSERT INTO alembic_version (version_num)\n"
        "VALUES\n"
        "    ('dense_frame_pool_ts_idx_20260120')\n"
        "ON CONFLICT (version_num) DO NOTHING;\n"
    ),
) -> None:
    """Write a full baseline artifact set under a temp directory."""

    base_dir.mkdir(parents=True, exist_ok=True)
    (base_dir / "prod_like_schema.sql").write_text(schema_sql, encoding="utf-8")
    (base_dir / "prod_like_schema_state.sql").write_text(
        schema_state_sql, encoding="utf-8"
    )
    (base_dir / "prod_like_seed.json").write_text(
        json.dumps(seed_payload or baseline_seed_payload(), indent=2) + "\n",
        encoding="utf-8",
    )
    (base_dir / "prod_like_seed_metadata.json").write_text(
        json.dumps(metadata_payload or baseline_metadata_payload(), indent=2) + "\n",
        encoding="utf-8",
    )


class FakeCursor:
    """Simple configurable cursor for flow tests."""

    def __init__(self, fetchall_rows: list[tuple[object, ...]] | None = None):
        self.fetchall_rows = fetchall_rows or []
        self.fetchone_row: tuple[object, ...] | None = None
        self.executed: list[tuple[str, tuple[Any, ...] | None]] = []

    def execute(self, query: object, params: tuple[Any, ...] | None = None) -> None:
        self.executed.append((str(query), params))

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.fetchall_rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self.fetchone_row

    def close(self) -> None:
        return None


class FakeConnection:
    """Simple configurable connection for flow tests."""

    def __init__(self, cursor: FakeCursor | None = None):
        self.cursor_obj = cursor or FakeCursor()
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> FakeCursor:
        return self.cursor_obj

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def set_client_encoding(self, encoding: str) -> None:
        del encoding

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb
        return None
