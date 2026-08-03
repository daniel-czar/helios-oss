#!/usr/bin/env python3
"""Validate the ML lab catalog registry files."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys
from typing import TypeAlias, cast

import yaml  # type: ignore[import-untyped]

YamlScalar: TypeAlias = str | int | float | bool | None
YamlValue: TypeAlias = YamlScalar | list["YamlValue"] | dict[str, "YamlValue"]
YamlMapping: TypeAlias = dict[str, YamlValue]

ALLOWED_STATUSES: frozenset[str] = frozenset(
    {
        "canon",
        "canon_candidate",
        "near_canon",
        "evidence",
        "partial_ground_truth",
        "frozen_eval",
        "diagnostic",
        "control",
        "historical",
        "local_untracked",
    }
)
ALLOWED_STORAGE_SCOPES: frozenset[str] = frozenset({"repo", "external_tooling"})
REQUIRED_TOP_LEVEL_FIELDS: tuple[str, ...] = (
    "schema_version",
    "catalog_kind",
    "updated",
    "description",
    "entries",
)
REQUIRED_ENTRY_FIELDS: tuple[str, ...] = (
    "surface_id",
    "title",
    "status",
    "summary",
    "paths",
    "owner_notes",
)
REQUIRED_PATH_FIELDS: tuple[str, ...] = ("kind", "path", "exists")


class UniqueKeySafeLoader(yaml.SafeLoader):
    """YAML loader that rejects duplicate mapping keys."""


def _construct_unique_mapping(
    loader: UniqueKeySafeLoader,
    node: yaml.Node,
    deep: bool = False,
) -> dict[object, object]:
    """Construct a YAML mapping while rejecting duplicate keys."""

    loader.flatten_mapping(node)
    mapping: dict[object, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


@dataclass(frozen=True)
class CatalogValidationIssue:
    """A single catalog validation issue."""

    file_path: Path
    location: str
    code: str
    message: str

    def format(self) -> str:
        """Return a readable one-line issue."""

        return f"{self.file_path}:{self.location}: [{self.code}] {self.message}"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments.

    Args:
        argv: Optional argument list for tests.

    Returns:
        argparse.Namespace: Parsed CLI options.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--catalog-root",
        type=Path,
        default=Path("dev/ml_lab/catalog"),
        help="Catalog directory containing YAML registry files.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="Repository root used to resolve repo-relative paths.",
    )
    return parser.parse_args(argv)


def validate_catalog_tree(
    catalog_root: Path,
    *,
    repo_root: Path,
) -> list[CatalogValidationIssue]:
    """Validate all catalog YAML files in one directory.

    Args:
        catalog_root: Directory containing catalog YAML files.
        repo_root: Repository root used for repo-relative path checks.

    Returns:
        list[CatalogValidationIssue]: Validation issues.
    """

    issues: list[CatalogValidationIssue] = []
    if not catalog_root.exists():
        return [
            CatalogValidationIssue(
                catalog_root,
                "$",
                "CATALOG_ROOT_MISSING",
                "catalog root does not exist",
            )
        ]

    yaml_paths = sorted(
        path for suffix in ("*.yaml", "*.yml") for path in catalog_root.glob(suffix)
    )
    if not yaml_paths:
        return [
            CatalogValidationIssue(
                catalog_root,
                "$",
                "CATALOG_FILES_MISSING",
                "catalog root contains no YAML registry files",
            )
        ]

    seen_surface_ids: dict[str, Path] = {}
    for yaml_path in yaml_paths:
        issues.extend(
            validate_catalog_file(
                yaml_path,
                repo_root=repo_root,
                seen_surface_ids=seen_surface_ids,
            )
        )
    return issues


def validate_catalog_file(
    file_path: Path,
    *,
    repo_root: Path,
    seen_surface_ids: dict[str, Path] | None = None,
) -> list[CatalogValidationIssue]:
    """Validate one catalog YAML file.

    Args:
        file_path: YAML file to validate.
        repo_root: Repository root used for repo-relative path checks.
        seen_surface_ids: Optional mutable map used to detect duplicates across files.

    Returns:
        list[CatalogValidationIssue]: Validation issues.
    """

    issues: list[CatalogValidationIssue] = []
    try:
        raw_payload: object = yaml.load(
            file_path.read_text(encoding="utf-8"),
            Loader=UniqueKeySafeLoader,
        )
    except yaml.YAMLError as exc:
        return [
            CatalogValidationIssue(
                file_path,
                "$",
                "YAML_INVALID",
                f"could not parse catalog YAML: {exc}",
            )
        ]
    if not isinstance(raw_payload, dict):
        return [
            CatalogValidationIssue(
                file_path,
                "$",
                "TOP_LEVEL_NOT_MAPPING",
                "catalog YAML must contain a top-level mapping",
            )
        ]

    payload = cast(YamlMapping, raw_payload)
    for field_name in REQUIRED_TOP_LEVEL_FIELDS:
        if field_name not in payload:
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    f"$.{field_name}",
                    "TOP_LEVEL_FIELD_MISSING",
                    f"missing required top-level field {field_name!r}",
                )
            )

    for field_name in ("schema_version", "catalog_kind", "updated", "description"):
        value = payload.get(field_name)
        if not isinstance(value, str) or not value.strip():
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    f"$.{field_name}",
                    "TOP_LEVEL_FIELD_INVALID",
                    f"{field_name} must be a non-empty string",
                )
            )

    schema_version = payload.get("schema_version")
    if isinstance(schema_version, str) and schema_version != "v1":
        issues.append(
            CatalogValidationIssue(
                file_path,
                "$.schema_version",
                "SCHEMA_VERSION_INVALID",
                "schema_version must be 'v1'",
            )
        )

    entries = payload.get("entries")
    if not isinstance(entries, list):
        issues.append(
            CatalogValidationIssue(
                file_path,
                "$.entries",
                "ENTRIES_NOT_LIST",
                "entries must be a list",
            )
        )
        return issues
    if not entries:
        issues.append(
            CatalogValidationIssue(
                file_path,
                "$.entries",
                "ENTRIES_EMPTY",
                "entries must not be empty",
            )
        )
        return issues

    surface_ids = seen_surface_ids if seen_surface_ids is not None else {}
    for index, raw_entry in enumerate(entries):
        location = f"$.entries[{index}]"
        if not isinstance(raw_entry, dict):
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    location,
                    "ENTRY_NOT_MAPPING",
                    "entry must be a mapping",
                )
            )
            continue
        entry = cast(YamlMapping, raw_entry)
        issues.extend(validate_entry(file_path, location, entry, repo_root=repo_root))
        surface_id = entry.get("surface_id")
        if isinstance(surface_id, str):
            previous_file = surface_ids.get(surface_id)
            if previous_file is not None:
                issues.append(
                    CatalogValidationIssue(
                        file_path,
                        f"{location}.surface_id",
                        "SURFACE_ID_DUPLICATE",
                        f"surface_id duplicates an entry in {previous_file}",
                    )
                )
            else:
                surface_ids[surface_id] = file_path
    return issues


def validate_entry(
    file_path: Path,
    location: str,
    entry: YamlMapping,
    *,
    repo_root: Path,
) -> list[CatalogValidationIssue]:
    """Validate one catalog entry."""

    issues: list[CatalogValidationIssue] = []
    for field_name in REQUIRED_ENTRY_FIELDS:
        if field_name not in entry:
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    f"{location}.{field_name}",
                    "ENTRY_FIELD_MISSING",
                    f"missing required entry field {field_name!r}",
                )
            )

    for field_name in ("surface_id", "title", "status", "summary"):
        value = entry.get(field_name)
        if not isinstance(value, str) or not value.strip():
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    f"{location}.{field_name}",
                    "ENTRY_FIELD_INVALID",
                    f"{field_name} must be a non-empty string",
                )
            )

    status = entry.get("status")
    if isinstance(status, str) and status not in ALLOWED_STATUSES:
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.status",
                "STATUS_INVALID",
                f"status {status!r} is not in {sorted(ALLOWED_STATUSES)}",
            )
        )
    entry_status = status if isinstance(status, str) else ""

    storage_scope = entry.get("storage_scope", "repo")
    if not isinstance(storage_scope, str):
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.storage_scope",
                "STORAGE_SCOPE_INVALID",
                "storage_scope must be a string when present",
            )
        )
        storage_scope = "repo"
    elif storage_scope not in ALLOWED_STORAGE_SCOPES:
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.storage_scope",
                "STORAGE_SCOPE_INVALID",
                f"storage_scope {storage_scope!r} is not allowed",
            )
        )

    owner_notes = entry.get("owner_notes")
    if not _is_string_list(owner_notes):
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.owner_notes",
                "OWNER_NOTES_INVALID",
                "owner_notes must be a non-empty list of strings",
            )
        )

    counts = entry.get("counts")
    if counts is not None:
        issues.extend(validate_counts(file_path, f"{location}.counts", counts))

    paths = entry.get("paths")
    if not isinstance(paths, list) or not paths:
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.paths",
                "PATHS_INVALID",
                "paths must be a non-empty list",
            )
        )
        return issues

    for path_index, raw_path_entry in enumerate(paths):
        path_location = f"{location}.paths[{path_index}]"
        if not isinstance(raw_path_entry, dict):
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    path_location,
                    "PATH_ENTRY_NOT_MAPPING",
                    "path entry must be a mapping",
                )
            )
            continue
        path_entry = cast(YamlMapping, raw_path_entry)
        issues.extend(
            validate_path_entry(
                file_path,
                path_location,
                path_entry,
                entry_storage_scope=storage_scope,
                entry_status=entry_status,
                repo_root=repo_root,
            )
        )
    return issues


def validate_counts(
    file_path: Path,
    location: str,
    value: YamlValue,
) -> list[CatalogValidationIssue]:
    """Validate that all count values are non-negative integers."""

    issues: list[CatalogValidationIssue] = []
    if isinstance(value, dict):
        for key, child_value in value.items():
            issues.extend(validate_counts(file_path, f"{location}.{key}", child_value))
        return issues
    if isinstance(value, list):
        for index, child_value in enumerate(value):
            issues.extend(
                validate_counts(file_path, f"{location}[{index}]", child_value)
            )
        return issues
    if isinstance(value, bool) or not isinstance(value, int):
        issues.append(
            CatalogValidationIssue(
                file_path,
                location,
                "COUNT_INVALID",
                "count values must be non-negative integers",
            )
        )
    elif value < 0:
        issues.append(
            CatalogValidationIssue(
                file_path,
                location,
                "COUNT_NEGATIVE",
                "count values must be non-negative",
            )
        )
    return issues


def validate_path_entry(
    file_path: Path,
    location: str,
    path_entry: YamlMapping,
    *,
    entry_storage_scope: str,
    entry_status: str,
    repo_root: Path,
) -> list[CatalogValidationIssue]:
    """Validate one path entry."""

    issues: list[CatalogValidationIssue] = []
    for field_name in REQUIRED_PATH_FIELDS:
        if field_name not in path_entry:
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    f"{location}.{field_name}",
                    "PATH_FIELD_MISSING",
                    f"missing required path field {field_name!r}",
                )
            )

    for field_name in ("kind", "path"):
        value = path_entry.get(field_name)
        if not isinstance(value, str) or not value.strip():
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    f"{location}.{field_name}",
                    "PATH_FIELD_INVALID",
                    f"{field_name} must be a non-empty string",
                )
            )

    exists_value = path_entry.get("exists")
    if not isinstance(exists_value, bool):
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.exists",
                "PATH_EXISTS_INVALID",
                "exists must be a boolean",
            )
        )
        exists_value = False

    planned = path_entry.get("planned", False)
    if not isinstance(planned, bool):
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.planned",
                "PATH_PLANNED_INVALID",
                "planned must be a boolean when present",
            )
        )
        planned = False

    required = path_entry.get("required", True)
    if not isinstance(required, bool):
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.required",
                "PATH_REQUIRED_INVALID",
                "required must be a boolean when present",
            )
        )
        required = True

    if required is False and entry_status != "local_untracked" and planned is False:
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.required",
                "PATH_OPTIONAL_SCOPE_INVALID",
                "required: false is allowed only for local_untracked or planned paths",
            )
        )

    if exists_value is False and planned is False:
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.exists",
                "PATH_NONEXISTENT_NOT_PLANNED",
                "exists: false is allowed only for planned future destinations",
            )
        )

    raw_path = path_entry.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return issues

    path_scope = path_entry.get("storage_scope", entry_storage_scope)
    if not isinstance(path_scope, str) or path_scope not in ALLOWED_STORAGE_SCOPES:
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.storage_scope",
                "STORAGE_SCOPE_INVALID",
                f"path storage_scope must be one of {sorted(ALLOWED_STORAGE_SCOPES)}",
            )
        )
        path_scope = entry_storage_scope
    elif path_scope != entry_storage_scope:
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.storage_scope",
                "PATH_SCOPE_MISMATCH",
                "path storage_scope must match the entry storage_scope",
            )
        )
        path_scope = entry_storage_scope

    target_path = Path(raw_path)
    if target_path.is_absolute() and path_scope != "external_tooling":
        issues.append(
            CatalogValidationIssue(
                file_path,
                f"{location}.path",
                "ABSOLUTE_PATH_SCOPE_INVALID",
                "absolute paths require storage_scope: external_tooling",
            )
        )

    repo_root_resolved = repo_root.resolve()
    if path_scope == "repo" and not target_path.is_absolute():
        repo_target = (repo_root / target_path).resolve(strict=False)
        if not _is_relative_to(repo_target, repo_root_resolved):
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    f"{location}.path",
                    "PATH_ESCAPES_REPO",
                    "repo-scoped paths must stay under the repository root",
                )
            )

    if exists_value is True and required is True:
        resolved_path = (
            target_path
            if target_path.is_absolute()
            else (repo_root / target_path).resolve(strict=False)
        )
        if not resolved_path.exists():
            issues.append(
                CatalogValidationIssue(
                    file_path,
                    f"{location}.path",
                    "PATH_MISSING",
                    f"path does not exist: {resolved_path}",
                )
            )
    return issues


def _is_relative_to(path: Path, parent: Path) -> bool:
    """Return whether path is equal to or below parent."""

    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _is_string_list(value: YamlValue | None) -> bool:
    """Return whether a value is a non-empty string list."""

    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(item, str) and bool(item.strip()) for item in value)
    )


def main(argv: list[str] | None = None) -> int:
    """Run the catalog validator.

    Args:
        argv: Optional argument list for tests.

    Returns:
        int: Process exit code.
    """

    args = parse_args(argv)
    catalog_root = args.catalog_root
    repo_root = args.repo_root
    issues = validate_catalog_tree(catalog_root, repo_root=repo_root)
    if issues:
        for issue in issues:
            print(issue.format(), file=sys.stderr)
        print(f"catalog validation failed: {len(issues)} issue(s)", file=sys.stderr)
        return 1

    print(f"validated ML lab catalog: {catalog_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
