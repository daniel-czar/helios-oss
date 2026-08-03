# helios/orchestrator/pipeline/interfaces.py
"""Pipeline interfaces: Stage protocol, context and manifest dataclasses.

Defines stage error types used by the staged orchestrator pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Dict, List, Protocol, runtime_checkable

from helios.domain.pool_roles import PoolRoleSide
from helios.schemas.pipeline_types import TimeseriesSnapshotRow


@dataclass(frozen=True)
class PoolRecord:
    """Immutable representation of a pool's configuration state.

    Mirrors the orchestrator's internal DTO to avoid coupling while enabling
    typed stage inputs/outputs.
    """

    pool_address: str
    program_id: str
    token1_address: str
    token1_account: str
    token2_address: str
    token2_account: str
    status: str
    is_reference_pool: bool = False
    main_token_mint: str | None = None
    settlement_mint: str | None = None
    main_token_side: PoolRoleSide | None = None
    settlement_side: PoolRoleSide | None = None
    pair_role_version: int = 0
    base_mint: str | None = None
    quote_mint: str | None = None


@dataclass(frozen=True)
class StageManifest:
    """Declarative metadata for a pipeline stage.

    Used for validation and dependency checking by the pipeline executor.
    """

    name: str
    requires: List[str] = field(default_factory=list)
    provides: List[str] = field(default_factory=list)
    critical: bool = True  # If True, failure aborts the cycle


@dataclass(frozen=True)
class CycleContext:
    """Immutable context passed through pipeline stages for a single cycle."""

    # Metadata
    version: int = 2
    cycle_index: int = 0
    cycle_start_time: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    # Sync State
    slot: int = 0
    slot_time: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    lag_slots: int = 0

    # Data Collections
    pools_monitored: List[PoolRecord] = field(default_factory=list)  # All pools from DB
    pools_sampled: List[PoolRecord] = field(
        default_factory=list
    )  # Subset for RPC snapshot
    tx_counts: Dict[str, int] = field(default_factory=dict)  # Drained from TxCounter
    decimals_map: Dict[str, int] = field(default_factory=dict)  # Mint -> Decimals
    snapshots: List[TimeseriesSnapshotRow] = field(
        default_factory=list
    )  # Completed snapshots

    # Flags & Status
    ws_fatal: bool = False
    backpressure: bool = False
    warnings: List[str] = field(default_factory=list)

    # Audit Trail: list of (stage_name, duration_seconds)
    audit_trail: List[tuple[str, float]] = field(default_factory=list)

    def with_updates(self, **changes: Any) -> CycleContext:
        """Return a new context with updated fields (immutability helper)."""

        return replace(self, **changes)

    def add_warning(self, source: str, message: str) -> CycleContext:
        """Return a new context with an appended warning."""

        new_warnings = list(self.warnings)
        new_warnings.append(f"[{source}] {message}")
        return replace(self, warnings=new_warnings)

    def add_audit(self, stage_name: str, duration: float) -> CycleContext:
        """Return a new context with an appended audit entry."""

        new_trail = list(self.audit_trail)
        new_trail.append((stage_name, duration))
        return replace(self, audit_trail=new_trail)


class StageError(Exception):
    """Base class for pipeline stage errors."""


class CriticalStageError(StageError):
    """Error that must stop the pipeline cycle immediately."""


class RecoverableStageError(StageError):
    """Error that allows the pipeline to proceed (logged as warning)."""


class StageAbort(CriticalStageError):
    """Signal to gracefully abort the cycle (e.g., no pools to process)."""


@runtime_checkable
class Stage(Protocol):
    """Protocol defining a pipeline execution stage."""

    @property
    def name(self) -> str:  # pragma: no cover - simple accessor
        """Unique name of the stage."""

    @property
    def manifest(self) -> StageManifest:  # pragma: no cover - simple accessor
        """Dependency manifest describing this stage."""

    async def process(self, ctx: CycleContext) -> CycleContext:
        """Execute stage logic and return updated context.

        Raises:
            CriticalStageError: To abort the cycle.
            RecoverableStageError: To log warning and continue.
        """
