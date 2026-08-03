"""Current-pointer resolution for the ML-lab readiness layer.

Resolves pointers from ``dev/ml_lab/catalog/current_ml_lab_pointers.yaml``,
reconciles them against the richer catalog registries, evaluates repo
working-tree state for the dirty-pointer gate, and enforces the Pull J
sealed-root filesystem denylist for every file the readiness layer touches.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TypeAlias

import yaml  # type: ignore[import-untyped]

from dev.ml_lab.lib.readiness_contracts import (
    CheckResult,
    JsonValue,
    RepoPathState,
    jsonify,
)

GitRunner: TypeAlias = Callable[[list[str]], str]

POINTERS_CATALOG_KIND = "current_pointers"
REPORTS_CATALOG_KIND = "readiness_reports"
SEALED_DATASET_FLOOR: tuple[str, ...] = (
    "dev/ml_lab/datasets/fresh_pumpswap_pull_j_v1",
)
REGISTRY_FILES: tuple[str, ...] = (
    "dataset_pulls.yaml",
    "label_surfaces.yaml",
    "feature_surfaces.yaml",
    "fold_scaffolds.yaml",
    "sidecar_surfaces.yaml",
    "wallet_graph_surfaces.yaml",
)


class ReadinessResolverError(ValueError):
    """Raised when readiness inputs cannot be resolved at all."""


class SealedAccessError(RuntimeError):
    """Raised when readiness code attempts to touch a sealed dataset root."""


class SealedPathGuard:
    """Filesystem denylist for sealed (Pull J) dataset roots.

    Every filesystem access performed by the readiness layer must go
    through this guard so sealed row-level data cannot be opened, globbed,
    stat-ed, or hashed. The guard also records touched paths for the
    access audit emitted in the readiness report.
    """

    def __init__(self, sealed_roots: list[Path]) -> None:
        """Initialize the guard.

        Args:
            sealed_roots: Roots that must never be touched. Roots are
                fully resolved (symlinks and ``..`` collapsed) so traversal
                tricks cannot slip past the comparison. Existing roots are
                additionally pinned by inode so case-variant aliases on
                case-insensitive filesystems (macOS APFS default) cannot
                slip past the string comparison either.
        """

        self._sealed_roots = [root.resolve() for root in sealed_roots]
        self._sealed_root_stats: list[os.stat_result] = []
        for root in self._sealed_roots:
            try:
                self._sealed_root_stats.append(root.stat())
            except OSError:
                continue
        self.touched_paths: list[str] = []

    @property
    def sealed_roots(self) -> list[str]:
        """Return the sealed roots as strings for audit output."""

        return [str(root) for root in self._sealed_roots]

    def ensure_allowed(self, path: Path) -> Path:
        """Assert one path is outside every sealed root.

        The check is two-layered: a resolved-path string comparison, plus
        an inode comparison of the path and its existing ancestors against
        the sealed roots. The inode layer catches aliases the string
        comparison cannot — case-variant spellings on case-insensitive
        filesystems — without false-positives on case-sensitive systems,
        where distinct same-spelling-different-case directories have
        distinct inodes.

        Args:
            path: Path the readiness layer wants to touch.

        Returns:
            Path: The absolute path, recorded in the touch audit.

        Raises:
            SealedAccessError: If the resolved path is under a sealed root.
        """

        resolved = path.resolve()
        for root in self._sealed_roots:
            if resolved == root or root in resolved.parents:
                raise SealedAccessError(
                    f"sealed dataset root access attempted: {resolved} "
                    f"is under {root}"
                )
        for root_stat in self._sealed_root_stats:
            for candidate in (resolved, *resolved.parents):
                try:
                    candidate_stat = candidate.stat()
                except OSError:
                    continue
                if os.path.samestat(candidate_stat, root_stat):
                    raise SealedAccessError(
                        f"sealed dataset root access attempted: {resolved} "
                        "aliases a sealed root (case-variant or hard-linked "
                        "path)"
                    )
        self.touched_paths.append(str(resolved))
        return resolved

    def exists(self, path: Path) -> bool:
        """Guarded existence check."""

        return self.ensure_allowed(path).exists()

    def read_bytes(self, path: Path) -> bytes:
        """Guarded binary read."""

        return self.ensure_allowed(path).read_bytes()

    def read_text(self, path: Path) -> str:
        """Guarded text read."""

        return self.ensure_allowed(path).read_text(encoding="utf-8")


@dataclass(frozen=True)
class PointerEntry:
    """One resolved entry from ``current_ml_lab_pointers.yaml``."""

    pointer_id: str
    title: str
    status: str
    storage_scope: str
    summary: str
    paths: dict[str, str]
    path_flags: dict[str, dict[str, bool]]
    counts: dict[str, JsonValue]
    semantics: dict[str, JsonValue]

    def path_for(self, kind: str) -> Path | None:
        """Return the configured path for one path kind, if present."""

        raw = self.paths.get(kind)
        return Path(raw) if raw is not None else None

    def required_path(self, kind: str) -> Path:
        """Return a required path or raise a resolver error.

        Args:
            kind: Path kind registered in the pointer entry.

        Returns:
            Path: The configured path.

        Raises:
            ReadinessResolverError: If the path kind is missing.
        """

        path = self.path_for(kind)
        if path is None:
            raise ReadinessResolverError(
                f"pointer {self.pointer_id!r} is missing required path kind "
                f"{kind!r}"
            )
        return path

    def semantic_str(self, key: str) -> str | None:
        """Return one string semantic value, if present."""

        value = self.semantics.get(key)
        return value if isinstance(value, str) else None

    def semantic_list(self, key: str) -> list[str]:
        """Return one string-list semantic value, or an empty list."""

        value = self.semantics.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, str)]
        return []

    def count_int(self, key: str) -> int | None:
        """Return one integer count, if present."""

        value = self.counts.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value

    def as_canonical_dict(self) -> dict[str, JsonValue]:
        """Return the full pointer content for contract snapshot hashing.

        Captures pointer semantics, paths, flags, and counts so any edit
        to a current pointer entry — including scope-contract action text
        — changes the contract snapshot id even when payload hashes and
        the manually maintained ``updated`` date stay unchanged.
        """

        return {
            "pointer_id": self.pointer_id,
            "title": self.title,
            "status": self.status,
            "storage_scope": self.storage_scope,
            "summary": self.summary,
            "paths": dict(self.paths),
            "path_flags": jsonify(self.path_flags),
            "counts": jsonify(self.counts),
            "semantics": jsonify(self.semantics),
        }


@dataclass
class CurrentPointers:
    """Loaded current-pointer registry for one family/scope resolution."""

    path: Path
    updated: str
    entries: dict[str, PointerEntry] = field(default_factory=dict)

    def get(self, pointer_id: str) -> PointerEntry | None:
        """Return one pointer entry by id."""

        return self.entries.get(pointer_id)

    def require(self, pointer_id: str) -> PointerEntry:
        """Return one pointer entry or raise a resolver error."""

        entry = self.entries.get(pointer_id)
        if entry is None:
            raise ReadinessResolverError(
                f"current pointer {pointer_id!r} is missing from {self.path}"
            )
        return entry

    def for_family_scope(self, family: str, scope: str) -> list[PointerEntry]:
        """Return pointers declared for one family and scope."""

        selected: list[PointerEntry] = []
        for entry in self.entries.values():
            entry_family = entry.semantic_str("family")
            entry_scope = entry.semantic_str("scope")
            if entry_family == family and entry_scope in (scope, "all"):
                selected.append(entry)
        return selected


@dataclass
class RegistryIndex:
    """Index of catalog registry entries by surface id."""

    catalog_root: Path
    entries: dict[str, dict[str, JsonValue]] = field(default_factory=dict)
    source_files: dict[str, str] = field(default_factory=dict)

    def get(self, surface_id: str) -> dict[str, JsonValue] | None:
        """Return one registry entry by surface id."""

        return self.entries.get(surface_id)

    def stale_surface_tokens(self) -> dict[str, str]:
        """Return tokens that indicate stale references in prompts.

        Returns:
            dict[str, str]: Token to reason mapping for surfaces that are
            historical or superseded, including their payload basenames.
        """

        tokens: dict[str, str] = {}
        for surface_id, entry in self.entries.items():
            semantics = entry.get("semantics")
            semantics_map = semantics if isinstance(semantics, dict) else {}
            superseded_by = semantics_map.get("superseded_by")
            status = entry.get("status")
            if status == "historical" or isinstance(superseded_by, str):
                reason = (
                    f"surface {surface_id} is superseded by {superseded_by}"
                    if isinstance(superseded_by, str)
                    else f"surface {surface_id} has historical status"
                )
                tokens[surface_id] = reason
                for raw_path in _entry_path_strings(entry):
                    tokens[Path(raw_path).name] = reason
        return tokens


def load_yaml_mapping(path: Path) -> dict[str, JsonValue]:
    """Load one YAML file that must contain a top-level mapping."""

    try:
        raw: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ReadinessResolverError(f"cannot read YAML file {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ReadinessResolverError(f"cannot parse YAML file {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ReadinessResolverError(f"YAML file {path} must contain a mapping")
    return {str(key): value for key, value in raw.items()}


def load_current_pointers(path: Path) -> CurrentPointers:
    """Load and structurally validate the current-pointer registry.

    Args:
        path: Path to ``current_ml_lab_pointers.yaml``.

    Returns:
        CurrentPointers: Parsed pointer registry.

    Raises:
        ReadinessResolverError: On missing file or malformed structure.
    """

    if not path.exists():
        raise ReadinessResolverError(f"current pointer file missing: {path}")
    payload = load_yaml_mapping(path)
    if payload.get("catalog_kind") != POINTERS_CATALOG_KIND:
        raise ReadinessResolverError(
            f"{path} catalog_kind must be {POINTERS_CATALOG_KIND!r}, found "
            f"{payload.get('catalog_kind')!r}"
        )
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ReadinessResolverError(f"{path} entries must be a non-empty list")

    pointers = CurrentPointers(path=path, updated=str(payload.get("updated", "")))
    for raw_entry in raw_entries:
        if not isinstance(raw_entry, dict):
            raise ReadinessResolverError(f"{path} entries must be mappings")
        entry = _parse_pointer_entry(raw_entry, source=path)
        if entry.pointer_id in pointers.entries:
            raise ReadinessResolverError(
                f"duplicate pointer id {entry.pointer_id!r} in {path}"
            )
        pointers.entries[entry.pointer_id] = entry
    return pointers


def load_registry_index(
    catalog_root: Path,
    *,
    guard: SealedPathGuard | None = None,
) -> RegistryIndex:
    """Load all known registry YAMLs under the catalog root.

    Args:
        catalog_root: Directory containing the catalog registries.
        guard: Optional sealed-path guard. When provided, every registry
            file is resolved through the guard before being read, so a
            catalog file symlinked into a sealed dataset root is refused
            instead of read.

    Returns:
        RegistryIndex: Surface-id index over registry entries.

    Raises:
        SealedAccessError: If a registry file resolves under a sealed
            root while a guard is provided.
    """

    index = RegistryIndex(catalog_root=catalog_root)
    for file_name in REGISTRY_FILES:
        registry_path = catalog_root / file_name
        exists = (
            guard.exists(registry_path) if guard is not None else registry_path.exists()
        )
        if not exists:
            continue
        payload = load_yaml_mapping(registry_path)
        raw_entries = payload.get("entries")
        if not isinstance(raw_entries, list):
            continue
        for raw_entry in raw_entries:
            if not isinstance(raw_entry, dict):
                continue
            surface_id = raw_entry.get("surface_id")
            if isinstance(surface_id, str):
                index.entries[surface_id] = {
                    str(key): value for key, value in raw_entry.items()
                }
                index.source_files[surface_id] = file_name
    return index


def reconcile_pointer(
    pointer: PointerEntry,
    registry: RegistryIndex,
) -> list[CheckResult]:
    """Reconcile one pointer against the richer catalog registries.

    The pointer file must never override richer canon. Any disagreement is
    a failing check so readiness fails closed.

    Args:
        pointer: Pointer entry from the current-pointer registry.
        registry: Loaded registry index.

    Returns:
        list[CheckResult]: Reconciliation checks.
    """

    checks: list[CheckResult] = []
    reconciliation_mode = pointer.semantic_str("registry_reconciliation")
    refers = pointer.semantic_str("refers_surface_id")
    if refers is None:
        if reconciliation_mode == "not_applicable":
            checks.append(
                CheckResult(
                    check_id=(f"{pointer.pointer_id}__registry_reconciliation_waived"),
                    status="pass",
                    expected="not_applicable",
                    observed="not_applicable",
                    detail=(
                        "pointer explicitly waives registry reconciliation; "
                        "recorded for audit visibility"
                    ),
                )
            )
            return checks
        checks.append(
            CheckResult(
                check_id=f"{pointer.pointer_id}__refers_surface_id_present",
                status="fail",
                expected="refers_surface_id or registry_reconciliation: "
                "not_applicable",
                observed=None,
                detail=(
                    "pointer must bind to a registry surface or be "
                    "explicitly marked registry_reconciliation: "
                    "not_applicable"
                ),
            )
        )
        return checks

    entry = registry.get(refers)
    if entry is None:
        checks.append(
            CheckResult(
                check_id=f"{pointer.pointer_id}__registry_entry_exists",
                status="fail",
                expected=refers,
                observed=None,
                detail="pointer refers to a surface id absent from registries",
            )
        )
        return checks
    checks.append(
        CheckResult(
            check_id=f"{pointer.pointer_id}__registry_entry_exists",
            status="pass",
            expected=refers,
            observed=refers,
            detail=f"registered in {registry.source_files.get(refers, '?')}",
        )
    )

    expected_status = pointer.semantic_str("source_registry_status") or "canon"
    observed_status = entry.get("status")
    checks.append(
        CheckResult(
            check_id=f"{pointer.pointer_id}__registry_status",
            status="pass" if observed_status == expected_status else "fail",
            expected=expected_status,
            observed=observed_status if isinstance(observed_status, str) else None,
            detail=(
                "registry status must match the pointer contract "
                "(defaults to canon when not pinned)"
            ),
        )
    )

    semantics = entry.get("semantics")
    semantics_map = semantics if isinstance(semantics, dict) else {}
    superseded_by = semantics_map.get("superseded_by")
    is_superseded = isinstance(superseded_by, str) or observed_status == "historical"
    checks.append(
        CheckResult(
            check_id=f"{pointer.pointer_id}__not_superseded",
            status="fail" if is_superseded else "pass",
            expected=None,
            observed=superseded_by if isinstance(superseded_by, str) else None,
            detail=(
                "a current pointer must not reference a superseded or "
                "historical surface"
            ),
        )
    )

    registry_paths = set(_entry_path_strings(entry))
    for kind, raw_path in pointer.paths.items():
        if kind.startswith("registry_") or kind.endswith("_doc"):
            continue
        checks.append(
            CheckResult(
                check_id=f"{pointer.pointer_id}__path_in_registry__{kind}",
                status="pass" if raw_path in registry_paths else "fail",
                expected=raw_path,
                observed=sorted(registry_paths),
                detail="pointer payload paths must come from the registry entry",
            )
        )
    return checks


def resolve_repo_state(
    repo_root: Path,
    dirty_gate_paths: list[str],
    *,
    git_runner: GitRunner | None = None,
) -> list[RepoPathState]:
    """Evaluate the dirty-pointer gate over the configured path set.

    Args:
        repo_root: Repository root.
        dirty_gate_paths: Repo-relative paths forming the current pointer
            path set from the readiness procedure.
        git_runner: Optional injectable git command runner for tests.

    Returns:
        list[RepoPathState]: One state per dirty path; clean paths are
        reported with state ``clean``.
    """

    runner = git_runner or _default_git_runner(repo_root)
    output = runner(
        [
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            "--",
            *dirty_gate_paths,
        ]
    )
    states: list[RepoPathState] = []
    seen_dirty: set[str] = set()
    for line in output.splitlines():
        if len(line) < 4:
            continue
        status_code = line[:2]
        raw_path = line[3:].strip()
        state = _porcelain_state(status_code)
        if " -> " in raw_path:
            source_path, destination_path = raw_path.split(" -> ", 1)
            for rename_path in (source_path, destination_path):
                states.append(RepoPathState(path=rename_path, state=state))
                seen_dirty.add(rename_path)
            continue
        states.append(RepoPathState(path=raw_path, state=state))
        seen_dirty.add(raw_path)
    for gate_path in dirty_gate_paths:
        if not any(dirty.startswith(gate_path) for dirty in seen_dirty):
            states.append(RepoPathState(path=gate_path, state="clean"))
    return states


def sealed_dataset_roots(
    pointers: CurrentPointers,
    registry: RegistryIndex,
    repo_root: Path,
) -> list[Path]:
    """Derive sealed dataset roots from static catalog metadata only.

    Args:
        pointers: Current pointer registry naming sealed dataset ids.
        registry: Registry index containing dataset root paths.
        repo_root: Repository root used to absolutize repo-relative paths.

    Returns:
        list[Path]: Absolute sealed roots for the filesystem denylist. The
        hardcoded floor is always included so the seal cannot be disarmed
        by deleting or renaming catalog metadata.

    Raises:
        ReadinessResolverError: If a declared sealed dataset id cannot be
            resolved to at least one dataset root; the seal fails closed
            instead of silently shrinking.
    """

    roots: list[Path] = [repo_root / relative for relative in SEALED_DATASET_FLOOR]
    roles = pointers.get("current_ptr_stage2_buyside_dataset_roles")
    sealed_ids = roles.semantic_list("sealed") if roles is not None else []
    for dataset_id in sealed_ids:
        entry = registry.get(dataset_id)
        entry_roots: list[Path] = []
        if entry is not None:
            for raw_path, kind in _entry_paths_with_kinds(entry):
                if kind != "dataset_root":
                    continue
                path = Path(raw_path)
                entry_roots.append(path if path.is_absolute() else repo_root / path)
        if not entry_roots:
            raise ReadinessResolverError(
                f"sealed dataset {dataset_id!r} has no resolvable "
                "dataset_root in the registries; refusing to run with a "
                "partially constructed seal"
            )
        roots.extend(entry_roots)

    deduplicated: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        resolved = root.resolve()
        if resolved not in seen:
            seen.add(resolved)
            deduplicated.append(resolved)
    return deduplicated


def _parse_pointer_entry(
    raw_entry: dict[object, object],
    *,
    source: Path,
) -> PointerEntry:
    """Parse one raw pointer entry mapping."""

    entry = {str(key): value for key, value in raw_entry.items()}
    pointer_id = entry.get("surface_id")
    if not isinstance(pointer_id, str) or not pointer_id:
        raise ReadinessResolverError(f"{source} entry is missing surface_id")

    raw_paths = entry.get("paths")
    paths: dict[str, str] = {}
    path_flags: dict[str, dict[str, bool]] = {}
    if isinstance(raw_paths, list):
        for raw_path_entry in raw_paths:
            if not isinstance(raw_path_entry, dict):
                continue
            kind = raw_path_entry.get("kind")
            raw_path = raw_path_entry.get("path")
            if isinstance(kind, str) and isinstance(raw_path, str):
                paths[kind] = raw_path
                path_flags[kind] = {
                    "exists": bool(raw_path_entry.get("exists", False)),
                    "planned": bool(raw_path_entry.get("planned", False)),
                    "required": bool(raw_path_entry.get("required", True)),
                }

    raw_counts = entry.get("counts")
    counts = (
        {str(key): value for key, value in raw_counts.items()}
        if isinstance(raw_counts, dict)
        else {}
    )
    raw_semantics = entry.get("semantics")
    semantics = (
        {str(key): value for key, value in raw_semantics.items()}
        if isinstance(raw_semantics, dict)
        else {}
    )
    return PointerEntry(
        pointer_id=pointer_id,
        title=str(entry.get("title", "")),
        status=str(entry.get("status", "")),
        storage_scope=str(entry.get("storage_scope", "repo")),
        summary=str(entry.get("summary", "")),
        paths=paths,
        path_flags=path_flags,
        counts=counts,
        semantics=semantics,
    )


def _entry_path_strings(entry: dict[str, JsonValue]) -> list[str]:
    """Return all path strings registered on one registry entry."""

    return [raw_path for raw_path, _kind in _entry_paths_with_kinds(entry)]


def _entry_paths_with_kinds(
    entry: dict[str, JsonValue],
) -> list[tuple[str, str]]:
    """Return (path, kind) pairs registered on one registry entry."""

    pairs: list[tuple[str, str]] = []
    raw_paths = entry.get("paths")
    if not isinstance(raw_paths, list):
        return pairs
    for raw_path_entry in raw_paths:
        if not isinstance(raw_path_entry, dict):
            continue
        raw_path = raw_path_entry.get("path")
        kind = raw_path_entry.get("kind")
        if isinstance(raw_path, str):
            pairs.append((raw_path, kind if isinstance(kind, str) else ""))
    return pairs


def _porcelain_state(status_code: str) -> str:
    """Map one git porcelain XY code to a readiness repo state."""

    if status_code == "??":
        return "untracked"
    if "D" in status_code:
        return "deleted"
    if "R" in status_code:
        return "renamed"
    if "A" in status_code:
        return "added"
    return "modified"


def _default_git_runner(repo_root: Path) -> GitRunner:
    """Return the default subprocess-backed git runner."""

    def run(args: list[str]) -> str:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            raise ReadinessResolverError(
                f"git {' '.join(args)} failed: {result.stderr.strip()}"
            )
        return result.stdout

    return run
