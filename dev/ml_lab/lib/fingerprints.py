"""Semantic fingerprint helpers for the ML lab workspace."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import Field

from dev.ml_lab.lib.manifests import ManifestBaseModel
from dev.ml_lab.lib.paths import REPO_ROOT, repo_relative_path

PROVENANCE_FIELD_NAMES = frozenset(
    {
        "completed_at_utc",
        "created_at_utc",
        "extracted_at_utc",
        "produced_at_utc",
        "producer_git_sha",
        "started_at_utc",
        "updated_at_utc",
    }
)


class ProducerCodeFingerprintResult(ManifestBaseModel):
    """Resolved producer-code fingerprint result."""

    entrypoint_path: str
    resolved_file_paths: tuple[str, ...] = Field(min_length=1)
    producer_code_fingerprint: str


class SemanticFingerprintInput(ManifestBaseModel):
    """Normalized inputs that define semantic artifact identity."""

    normalized_spec_payload: dict[str, object]
    upstream_artifact_fingerprints: dict[str, str] = Field(default_factory=dict)
    execution_parameters: dict[str, object] = Field(default_factory=dict)
    producer_code_fingerprint: str


def _normalize_json_value(value: Any, *, provenance_fields: frozenset[str]) -> object:
    """Normalize JSON-compatible data and drop provenance-only fields."""

    if isinstance(value, dict):
        normalized_dict: dict[str, object] = {}
        for key in sorted(value):
            if key in provenance_fields:
                continue
            normalized_dict[key] = _normalize_json_value(
                value[key],
                provenance_fields=provenance_fields,
            )
        return normalized_dict
    if isinstance(value, (list, tuple)):
        return [
            _normalize_json_value(item, provenance_fields=provenance_fields)
            for item in value
        ]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise TypeError(f"Unsupported semantic fingerprint value: {type(value)!r}")


def normalize_semantic_payload(
    payload: dict[str, Any],
    *,
    provenance_fields: frozenset[str] = PROVENANCE_FIELD_NAMES,
) -> dict[str, object]:
    """Return a stable semantic payload with provenance fields removed."""

    normalized = _normalize_json_value(payload, provenance_fields=provenance_fields)
    if not isinstance(normalized, dict):
        raise TypeError("semantic fingerprint payload must normalize to a mapping")
    return normalized


def stable_json_dumps(payload: dict[str, object]) -> str:
    """Serialize one normalized payload deterministically."""

    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def sha256_hex(text: str) -> str:
    """Return the SHA-256 hex digest for one text blob."""

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def semantic_fingerprint_payload(
    fingerprint_input: SemanticFingerprintInput,
) -> dict[str, object]:
    """Return the stable payload hashed for semantic identity."""

    return {
        "execution_parameters": fingerprint_input.execution_parameters,
        "normalized_spec_payload": fingerprint_input.normalized_spec_payload,
        "producer_code_fingerprint": fingerprint_input.producer_code_fingerprint,
        "upstream_artifact_fingerprints": dict(
            sorted(fingerprint_input.upstream_artifact_fingerprints.items())
        ),
    }


def semantic_fingerprint(fingerprint_input: SemanticFingerprintInput) -> str:
    """Compute a semantic fingerprint from the contract-level inputs."""

    return sha256_hex(
        stable_json_dumps(semantic_fingerprint_payload(fingerprint_input))
    )


def _normalized_file_content(path: Path) -> str:
    """Return normalized source content for code fingerprinting."""

    text = path.read_text(encoding="utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def producer_code_fingerprint(
    *,
    entrypoint_path: Path,
    producer_module_paths: list[Path] | tuple[Path, ...],
    repo_root: Path = REPO_ROOT,
) -> ProducerCodeFingerprintResult:
    """Fingerprint an entrypoint plus an explicit producer module set."""

    resolved_paths = {
        entrypoint_path.resolve(),
        *(path.resolve() for path in producer_module_paths),
    }
    ordered_paths = sorted(
        resolved_paths, key=lambda path: repo_relative_path(path, repo_root=repo_root)
    )

    normalized_files = [
        {
            "path": repo_relative_path(path, repo_root=repo_root),
            "content": _normalized_file_content(path),
        }
        for path in ordered_paths
    ]
    payload = stable_json_dumps({"files": normalized_files})
    return ProducerCodeFingerprintResult(
        entrypoint_path=repo_relative_path(
            entrypoint_path.resolve(), repo_root=repo_root
        ),
        resolved_file_paths=tuple(
            repo_relative_path(path, repo_root=repo_root) for path in ordered_paths
        ),
        producer_code_fingerprint=sha256_hex(payload),
    )
