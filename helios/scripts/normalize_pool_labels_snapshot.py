"""Normalize offline labeler JSON snapshots into deterministic training join artifacts.

This script implements the "artifact-first interim" approach:
- Source of truth: exported JSON snapshot from the HTML pool labeler.
- Output: a normalized CSV (stable columns) + summary JSON, written next to the pool list.

It intentionally does NOT write to Postgres (no migrations), since taxonomy/evidence
structure may evolve once new ML models land.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from helios.schemas.manual_pool_labels import (
    ALLOWED_TAGS_V1,
    LabelerSnapshotV1,
)

LABEL_SCHEMA_VERSION: int = 1


@dataclass(frozen=True)
class NormalizedRow:
    pool_address: str
    raw_primary_label: str
    primary_label: str
    confidence: str
    reviewed: str
    tags: str
    notes: str
    evidence_json: str
    exported_at: str
    label_schema_version: str
    strict_downgraded: str


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_pool_list(pool_list_path: Path) -> list[str]:
    raw = pool_list_path.read_text(encoding="utf-8").splitlines()
    if not raw:
        raise ValueError(f"Empty pool list: {pool_list_path}")
    header = raw[0].strip().lower()
    if header not in {"pool_address", "pool_id", "pool"}:
        raise ValueError(
            f"Unexpected pool list header '{raw[0]}'. Expected 'pool_address'."
        )
    pools: list[str] = []
    for line in raw[1:]:
        v = line.strip()
        if v:
            pools.append(v)
    if not pools:
        raise ValueError(f"No pools found in pool list: {pool_list_path}")
    return pools


def _load_snapshot(labels_snapshot_path: Path) -> LabelerSnapshotV1:
    obj = json.loads(labels_snapshot_path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError("Snapshot JSON root must be an object.")
    for k in ("version", "exported_at", "storage_key", "state"):
        if k not in obj:
            raise ValueError(f"Snapshot missing required key '{k}'.")
    if not isinstance(obj.get("state"), dict):
        raise ValueError("Snapshot 'state' must be an object mapping pool->state.")
    # TypedDict cast is intentionally narrow: we validate only required top-level keys.
    return obj  # type: ignore[return-value]


def _truthy_bool(v: object) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in {"1", "true", "yes", "y"}
    return False


def _coerce_primary(v: object) -> str:
    if isinstance(v, str):
        s = v.strip()
        if s in {"legit", "low_activity", "scam", "unsure"}:
            return s
    return ""


def _coerce_confidence(v: object) -> str:
    if isinstance(v, str):
        s = v.strip()
        if s in {"yes", "no"}:
            return s
    return ""


def _coerce_notes(v: object) -> str:
    if not isinstance(v, str):
        return ""
    # CSV-safe: remove newlines; keep user content otherwise.
    return v.replace("\n", " ").strip()


def _extract_txids_from_evidence(evidence: object) -> list[str]:
    if not isinstance(evidence, dict):
        return []
    txids = evidence.get("txids")
    if not isinstance(txids, list):
        return []
    out: list[str] = []
    for t in txids:
        if isinstance(t, str):
            s = t.strip()
            if s:
                out.append(s)
    return out


def _normalize_tags(raw_tags: object) -> tuple[list[str], list[str]]:
    if not isinstance(raw_tags, dict):
        return [], []
    allowed: list[str] = []
    unknown: list[str] = []
    for k, v in raw_tags.items():
        if not isinstance(k, str):
            continue
        tag = k.strip()
        if not tag:
            continue
        if not _truthy_bool(v):
            continue
        if tag == "wash_trading_suspected":
            tag = "wash_trading_or_sybil"
        if tag in ALLOWED_TAGS_V1:
            allowed.append(tag)
        else:
            unknown.append(tag)
    allowed.sort()
    unknown.sort()
    return allowed, unknown


def _write_csv(path: Path, rows: Sequence[NormalizedRow]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, quoting=csv.QUOTE_MINIMAL)
        w.writerow(
            [
                "pool_address",
                "raw_primary_label",
                "primary_label",
                "confidence",
                "reviewed",
                "tags",
                "notes",
                "evidence_json",
                "exported_at",
                "label_schema_version",
                "strict_downgraded",
            ]
        )
        for r in rows:
            w.writerow(
                [
                    r.pool_address,
                    r.raw_primary_label,
                    r.primary_label,
                    r.confidence,
                    r.reviewed,
                    r.tags,
                    r.notes,
                    r.evidence_json,
                    r.exported_at,
                    r.label_schema_version,
                    r.strict_downgraded,
                ]
            )


def _safe_get(mapping: Mapping[str, object], key: str) -> object:
    return mapping.get(key)


def _iter_state_items(
    state: Mapping[str, object],
) -> Iterable[tuple[str, Mapping[str, object]]]:
    for pool, v in state.items():
        if not isinstance(pool, str):
            continue
        if isinstance(v, dict):
            yield pool, v


def normalize_snapshot(
    *,
    pool_list_path: Path,
    labels_snapshot_path: Path,
    output_dir: Path,
    output_stem: str,
    strict_scam_evidence: bool,
    copy_canonical_snapshot: bool,
) -> tuple[Path, Path, Path]:
    """Normalize a snapshot and write artifacts.

    Returns:
        (canonical_snapshot_path, normalized_csv_path, summary_json_path)
    """
    pools = _read_pool_list(pool_list_path)
    snapshot = _load_snapshot(labels_snapshot_path)

    exported_at = str(snapshot.get("exported_at") or "")
    state_obj = snapshot.get("state")
    state: Mapping[str, object] = state_obj if isinstance(state_obj, dict) else {}

    state_by_pool: dict[str, Mapping[str, object]] = {
        pool: v for pool, v in _iter_state_items(state)
    }

    canonical_snapshot_path = output_dir / f"{output_stem}_labels_snapshot.json"
    normalized_csv_path = output_dir / f"{output_stem}_labels_normalized.csv"
    summary_json_path = output_dir / f"{output_stem}_labels_summary.json"

    if copy_canonical_snapshot:
        canonical_snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(labels_snapshot_path, canonical_snapshot_path)

    rows: list[NormalizedRow] = []
    unknown_tags_by_id: dict[str, int] = {}
    unknown_examples: list[dict[str, object]] = []

    primary_counts_raw: dict[str, int] = {}
    primary_counts_norm: dict[str, int] = {}

    pools_with_state = 0
    reviewed_yes = 0
    strict_downgrades = 0

    for pool in pools:
        st = state_by_pool.get(pool)
        if st is None:
            rows.append(
                NormalizedRow(
                    pool_address=pool,
                    raw_primary_label="",
                    primary_label="",
                    confidence="",
                    reviewed="no",
                    tags="",
                    notes="",
                    evidence_json="{}",
                    exported_at=exported_at,
                    label_schema_version=str(LABEL_SCHEMA_VERSION),
                    strict_downgraded="no",
                )
            )
            continue

        pools_with_state += 1

        raw_primary = _coerce_primary(_safe_get(st, "primary"))
        conf = _coerce_confidence(_safe_get(st, "confidence"))
        reviewed = "yes" if _truthy_bool(_safe_get(st, "reviewed")) else "no"
        if reviewed == "yes":
            reviewed_yes += 1

        allowed_tags, unknown_tags = _normalize_tags(_safe_get(st, "tags"))
        if unknown_tags:
            for t in unknown_tags:
                unknown_tags_by_id[t] = unknown_tags_by_id.get(t, 0) + 1
            if len(unknown_examples) < 25:
                unknown_examples.append(
                    {"pool_address": pool, "unknown_tags": unknown_tags}
                )

        evidence_obj = _safe_get(st, "evidence")
        if isinstance(evidence_obj, dict):
            evidence_json = json.dumps(
                evidence_obj, separators=(",", ":"), sort_keys=True
            )
        else:
            evidence_json = "{}"

        primary = raw_primary
        strict_downgraded = "no"
        if strict_scam_evidence and raw_primary == "scam":
            txids = _extract_txids_from_evidence(evidence_obj)
            if not txids:
                primary = "unsure"
                strict_downgrades += 1
                strict_downgraded = "yes"

        primary_counts_raw[raw_primary or ""] = (
            primary_counts_raw.get(raw_primary or "", 0) + 1
        )
        primary_counts_norm[primary or ""] = (
            primary_counts_norm.get(primary or "", 0) + 1
        )

        rows.append(
            NormalizedRow(
                pool_address=pool,
                raw_primary_label=raw_primary,
                primary_label=primary,
                confidence=conf,
                reviewed=reviewed,
                tags=";".join(allowed_tags),
                notes=_coerce_notes(_safe_get(st, "notes")),
                evidence_json=evidence_json,
                exported_at=exported_at,
                label_schema_version=str(LABEL_SCHEMA_VERSION),
                strict_downgraded=strict_downgraded,
            )
        )

    _write_csv(normalized_csv_path, rows)

    summary = {
        "schema_version": LABEL_SCHEMA_VERSION,
        "exported_at": exported_at,
        "pool_list_path": str(pool_list_path),
        "snapshot_path": str(labels_snapshot_path),
        "canonical_snapshot_path": (
            str(canonical_snapshot_path) if copy_canonical_snapshot else ""
        ),
        "pool_list_sha256": _sha256(pool_list_path),
        "snapshot_sha256": _sha256(labels_snapshot_path),
        "pool_count": len(pools),
        "pools_with_state": pools_with_state,
        "reviewed_yes": reviewed_yes,
        "strict_scam_evidence": bool(strict_scam_evidence),
        "strict_downgrades_scam_to_unsure": strict_downgrades,
        "primary_counts_raw": primary_counts_raw,
        "primary_counts_normalized": primary_counts_norm,
        "unknown_tags_total": sum(unknown_tags_by_id.values()),
        "unknown_tags_by_id": dict(
            sorted(unknown_tags_by_id.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "unknown_tags_examples": unknown_examples,
    }
    summary_json_path.parent.mkdir(parents=True, exist_ok=True)
    summary_json_path.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    return canonical_snapshot_path, normalized_csv_path, summary_json_path


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Normalize HTML labeler JSON snapshot into training join artifacts."
    )
    ap.add_argument(
        "--pool-list",
        required=True,
        help="Canonical pool list CSV (expects header 'pool_address').",
    )
    ap.add_argument(
        "--labels-snapshot",
        required=True,
        help="Exported JSON snapshot from the HTML labeler.",
    )
    ap.add_argument(
        "--output-dir",
        default="",
        help="Output directory (default: same directory as --pool-list).",
    )
    ap.add_argument(
        "--output-stem",
        default="",
        help="Output stem (default: pool list filename stem).",
    )
    ap.add_argument(
        "--lenient",
        action="store_true",
        help="Do not downgrade raw primary=scam when evidence.txids is missing (default is strict).",
    )
    ap.add_argument(
        "--no-copy-canonical-snapshot",
        action="store_true",
        help="Do not copy the input snapshot to <output_stem>_labels_snapshot.json.",
    )
    return ap.parse_args(list(argv) if argv is not None else None)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)

    pool_list_path = Path(args.pool_list).expanduser().resolve()
    snapshot_path = Path(args.labels_snapshot).expanduser().resolve()

    output_dir = (
        Path(args.output_dir).expanduser().resolve()
        if str(args.output_dir).strip()
        else pool_list_path.parent
    )
    output_stem = str(args.output_stem).strip() or pool_list_path.stem

    normalize_snapshot(
        pool_list_path=pool_list_path,
        labels_snapshot_path=snapshot_path,
        output_dir=output_dir,
        output_stem=output_stem,
        strict_scam_evidence=not bool(args.lenient),
        copy_canonical_snapshot=not bool(args.no_copy_canonical_snapshot),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
