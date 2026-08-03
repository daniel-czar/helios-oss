from __future__ import annotations

import json
from pathlib import Path

import pytest

from helios.scripts.normalize_pool_labels_snapshot import normalize_snapshot


def _write_text(path: Path, s: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(s, encoding="utf-8")


def test_normalize_snapshot_strict_downgrades_scam_without_txids(
    tmp_path: Path,
) -> None:
    pool_list = tmp_path / "pool_list_2218.csv"
    _write_text(pool_list, "pool_address\nP1\nP2\n")

    snapshot = tmp_path / "labels_export.json"
    snapshot_payload = {
        "version": 1,
        "exported_at": "2026-01-21T00:00:00Z",
        "storage_key": "k",
        "state": {
            "P1": {
                "primary": "scam",
                "confidence": "no",
                "reviewed": True,
                "tags": {"wash_trading_or_sybil": True, "unknown_tag": True},
                "notes": "VISUAL_ONLY: looks synthetic\nsecond line",
                "evidence": {"schema_version": 1, "txids": []},
            }
        },
    }
    _write_text(snapshot, json.dumps(snapshot_payload))

    out_dir = tmp_path / "out"
    canonical_snapshot_path, normalized_csv_path, summary_json_path = (
        normalize_snapshot(
            pool_list_path=pool_list,
            labels_snapshot_path=snapshot,
            output_dir=out_dir,
            output_stem="pool_list_2218",
            strict_scam_evidence=True,
            copy_canonical_snapshot=True,
        )
    )

    assert canonical_snapshot_path.exists()
    assert normalized_csv_path.exists()
    assert summary_json_path.exists()

    csv_text = normalized_csv_path.read_text(encoding="utf-8")
    # P1 downgraded to unsure, with strict flag.
    assert "P1,scam,unsure,no,yes,wash_trading_or_sybil," in csv_text
    assert ",yes" in csv_text  # strict_downgraded column contains 'yes' for P1 row
    # P2 exists but is empty (no state).
    assert "P2,,,," in csv_text

    summary = json.loads(summary_json_path.read_text(encoding="utf-8"))
    assert summary["pool_count"] == 2
    assert summary["pools_with_state"] == 1
    assert summary["reviewed_yes"] == 1
    assert summary["strict_downgrades_scam_to_unsure"] == 1
    assert summary["unknown_tags_total"] == 1
    assert "unknown_tag" in summary["unknown_tags_by_id"]


def test_normalize_snapshot_lenient_keeps_scam_without_txids(tmp_path: Path) -> None:
    pool_list = tmp_path / "pool_list_2218.csv"
    _write_text(pool_list, "pool_address\nP1\n")

    snapshot = tmp_path / "labels_export.json"
    _write_text(
        snapshot,
        json.dumps(
            {
                "version": 1,
                "exported_at": "2026-01-21T00:00:00Z",
                "storage_key": "k",
                "state": {
                    "P1": {"primary": "scam", "confidence": "no", "reviewed": True}
                },
            }
        ),
    )

    out_dir = tmp_path / "out"
    _, normalized_csv_path, summary_json_path = normalize_snapshot(
        pool_list_path=pool_list,
        labels_snapshot_path=snapshot,
        output_dir=out_dir,
        output_stem="pool_list_2218",
        strict_scam_evidence=False,
        copy_canonical_snapshot=False,
    )

    csv_text = normalized_csv_path.read_text(encoding="utf-8")
    assert "P1,scam,scam,no,yes" in csv_text
    summary = json.loads(summary_json_path.read_text(encoding="utf-8"))
    assert summary["strict_scam_evidence"] is False


def test_normalize_snapshot_raises_on_bad_pool_list_header(tmp_path: Path) -> None:
    pool_list = tmp_path / "pool_list_bad.csv"
    _write_text(pool_list, "not_pool_address\nP1\n")

    snapshot = tmp_path / "labels_export.json"
    _write_text(
        snapshot,
        json.dumps({"version": 1, "exported_at": "x", "storage_key": "k", "state": {}}),
    )

    with pytest.raises(ValueError, match="Unexpected pool list header"):
        normalize_snapshot(
            pool_list_path=pool_list,
            labels_snapshot_path=snapshot,
            output_dir=tmp_path / "out",
            output_stem="x",
            strict_scam_evidence=True,
            copy_canonical_snapshot=False,
        )
