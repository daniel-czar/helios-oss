"""Type-safe contracts for manual pool labels (artifact-first v1).

This module defines the v1 labeling contract used by the offline HTML labeler
and downstream normalization for training joins.
"""

from __future__ import annotations

from typing import Literal, TypedDict

PrimaryLabel = Literal["legit", "low_activity", "scam", "unsure"]
Confidence = Literal["yes", "no"]

# Keep stable IDs for backward compatibility with the offline labeler.
TagId = Literal[
    "rugpull",
    "same_block_self_snipe",
    "wash_trading_or_sybil",
    "supply_outside_pool",
]


class EvidenceTimeHorizonV1(TypedDict):
    t0: str
    t_end: str
    window_seconds: int


class EvidenceNotesStructuredV1(TypedDict, total=False):
    attribution_strength: Literal["strong", "weak", "unknown"]
    mechanism_notes: str
    reviewer_notes: str


class EvidenceV1(TypedDict, total=False):
    schema_version: Literal[1]
    confidence: Confidence
    time_horizon: EvidenceTimeHorizonV1
    sources: list[str]
    txids: list[str]
    slots: list[int]
    notes_structured: EvidenceNotesStructuredV1


class LabelerPoolStateV1(TypedDict, total=False):
    primary: PrimaryLabel
    confidence: Confidence
    reviewed: bool
    tags: dict[str, bool]
    notes: str
    evidence: EvidenceV1


class LabelerSnapshotV1(TypedDict):
    version: int
    exported_at: str
    storage_key: str
    state: dict[str, LabelerPoolStateV1]


class NormalizedLabelsSummaryV1(TypedDict):
    schema_version: Literal[1]
    exported_at: str
    pool_list_path: str
    snapshot_path: str
    pool_count: int
    pools_with_state: int
    reviewed_yes: int
    strict_downgrades_scam_to_unsure: int
    primary_counts_raw: dict[str, int]
    primary_counts_normalized: dict[str, int]
    unknown_tags_total: int
    unknown_tags_by_id: dict[str, int]
    unknown_tags_examples: list[dict[str, object]]


ALLOWED_TAGS_V1: set[str] = {
    "rugpull",
    "same_block_self_snipe",
    "wash_trading_or_sybil",
    "supply_outside_pool",
}
