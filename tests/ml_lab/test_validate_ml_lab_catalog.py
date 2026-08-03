"""Tests for the ML lab catalog validator."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

from dev.ml_lab.scripts.validate_ml_lab_catalog import (
    validate_catalog_file,
    validate_catalog_tree,
)


REPO_ROOT = Path(__file__).resolve().parents[2]


def _valid_payload(path: str) -> dict[str, object]:
    """Return one valid catalog payload."""

    return {
        "schema_version": "v1",
        "catalog_kind": "test_catalog",
        "updated": "2026-05-31",
        "description": "Fixture catalog.",
        "entries": [
            {
                "surface_id": "fixture_surface",
                "title": "Fixture Surface",
                "status": "canon",
                "summary": "Fixture summary.",
                "paths": [
                    {
                        "kind": "fixture",
                        "path": path,
                        "exists": True,
                    }
                ],
                "counts": {"rows": 1},
                "owner_notes": ["Fixture owner note."],
            }
        ],
    }


def _write_yaml(path: Path, payload: dict[str, object]) -> None:
    """Write a YAML payload."""

    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


@pytest.mark.requires_private_ml_lab_data
def test_current_catalog_validates() -> None:
    """The checked-in catalog should validate cleanly."""

    issues = validate_catalog_tree(
        REPO_ROOT / "dev" / "ml_lab" / "catalog",
        repo_root=REPO_ROOT,
    )

    assert issues == []


def test_rejects_invalid_status(tmp_path: Path) -> None:
    """Unknown status values should fail validation."""

    payload = _valid_payload("existing.txt")
    entry = payload["entries"][0]  # type: ignore[index]
    assert isinstance(entry, dict)
    entry["status"] = "mostly_canon"
    (tmp_path / "existing.txt").write_text("ok", encoding="utf-8")
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert [issue.code for issue in issues] == ["STATUS_INVALID"]


def test_rejects_missing_required_entry_field(tmp_path: Path) -> None:
    """Missing required entry fields should fail validation."""

    payload = _valid_payload("existing.txt")
    entry = payload["entries"][0]  # type: ignore[index]
    assert isinstance(entry, dict)
    del entry["owner_notes"]
    (tmp_path / "existing.txt").write_text("ok", encoding="utf-8")
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert [issue.code for issue in issues] == [
        "ENTRY_FIELD_MISSING",
        "OWNER_NOTES_INVALID",
    ]


def test_rejects_negative_counts(tmp_path: Path) -> None:
    """Negative count values should fail validation."""

    payload = _valid_payload("existing.txt")
    entry = payload["entries"][0]  # type: ignore[index]
    assert isinstance(entry, dict)
    entry["counts"] = {"rows": -1}
    (tmp_path / "existing.txt").write_text("ok", encoding="utf-8")
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert [issue.code for issue in issues] == ["COUNT_NEGATIVE"]


def test_rejects_fractional_counts(tmp_path: Path) -> None:
    """Fractional count values should fail validation."""

    payload = _valid_payload("existing.txt")
    entry = payload["entries"][0]  # type: ignore[index]
    assert isinstance(entry, dict)
    entry["counts"] = {"rows": 1.5}
    (tmp_path / "existing.txt").write_text("ok", encoding="utf-8")
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert [issue.code for issue in issues] == ["COUNT_INVALID"]


def test_rejects_empty_entries(tmp_path: Path) -> None:
    """Catalog registries should not be empty."""

    payload = _valid_payload("existing.txt")
    payload["entries"] = []
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert [issue.code for issue in issues] == ["ENTRIES_EMPTY"]


def test_rejects_duplicate_yaml_keys(tmp_path: Path) -> None:
    """Duplicate YAML keys should fail before values are overwritten."""

    catalog_path = tmp_path / "catalog.yaml"
    catalog_path.write_text(
        "\n".join(
            [
                "schema_version: v1",
                "catalog_kind: test_catalog",
                "updated: '2026-05-31'",
                "description: Fixture catalog.",
                "entries:",
                "  - surface_id: fixture_surface",
                "    surface_id: duplicate_surface",
                "    title: Fixture Surface",
                "    status: canon",
                "    summary: Fixture summary.",
                "    paths: []",
                "    owner_notes:",
                "      - Fixture owner note.",
            ]
        ),
        encoding="utf-8",
    )

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert [issue.code for issue in issues] == ["YAML_INVALID"]


def test_rejects_absolute_path_without_external_scope(tmp_path: Path) -> None:
    """Absolute paths should require external_tooling scope."""

    absolute_file = tmp_path / "external.txt"
    absolute_file.write_text("ok", encoding="utf-8")
    payload = _valid_payload(str(absolute_file))
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert [issue.code for issue in issues] == ["ABSOLUTE_PATH_SCOPE_INVALID"]


def test_rejects_path_level_scope_override(tmp_path: Path) -> None:
    """Path-level storage scope cannot override entry-level scope."""

    absolute_file = tmp_path / "external.txt"
    absolute_file.write_text("ok", encoding="utf-8")
    payload = _valid_payload(str(absolute_file))
    entry = payload["entries"][0]  # type: ignore[index]
    assert isinstance(entry, dict)
    paths = entry["paths"]
    assert isinstance(paths, list)
    path_entry = paths[0]
    assert isinstance(path_entry, dict)
    path_entry["storage_scope"] = "external_tooling"
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert "PATH_SCOPE_MISMATCH" in {issue.code for issue in issues}


def test_rejects_repo_relative_path_escape(tmp_path: Path) -> None:
    """Repo-scoped relative paths should not escape the repository."""

    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("ok", encoding="utf-8")
    payload = _valid_payload("../outside.txt")
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=repo_root)

    assert [issue.code for issue in issues] == ["PATH_ESCAPES_REPO"]


def test_allows_external_absolute_path_with_scope(tmp_path: Path) -> None:
    """External Tooling paths may be absolute when scoped explicitly."""

    absolute_file = tmp_path / "external.txt"
    absolute_file.write_text("ok", encoding="utf-8")
    payload = _valid_payload(str(absolute_file))
    entry = payload["entries"][0]  # type: ignore[index]
    assert isinstance(entry, dict)
    entry["storage_scope"] = "external_tooling"
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert issues == []


def test_allows_optional_local_untracked_path(tmp_path: Path) -> None:
    """Local-untracked entries may record non-required local paths."""

    payload = _valid_payload("local-only.txt")
    entry = payload["entries"][0]  # type: ignore[index]
    assert isinstance(entry, dict)
    entry["status"] = "local_untracked"
    paths = entry["paths"]
    assert isinstance(paths, list)
    path_entry = paths[0]
    assert isinstance(path_entry, dict)
    path_entry["required"] = False
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert issues == []


def test_rejects_unplanned_missing_path(tmp_path: Path) -> None:
    """Nonexistent paths must be marked as planned."""

    payload = _valid_payload("planned.txt")
    entry = payload["entries"][0]  # type: ignore[index]
    assert isinstance(entry, dict)
    paths = entry["paths"]
    assert isinstance(paths, list)
    path_entry = paths[0]
    assert isinstance(path_entry, dict)
    path_entry["exists"] = False
    catalog_path = tmp_path / "catalog.yaml"
    _write_yaml(catalog_path, payload)

    issues = validate_catalog_file(catalog_path, repo_root=tmp_path)

    assert [issue.code for issue in issues] == ["PATH_NONEXISTENT_NOT_PLANNED"]
