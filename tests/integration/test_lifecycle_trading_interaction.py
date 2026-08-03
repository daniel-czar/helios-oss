"""
Integration tests for pool lifecycle transitions interacting with trading and prediction.

Unit tests (test_lifecycle_module.py) cover transition rules and state floor helpers
in isolation. These tests verify the cross-cutting interactions:

1. Boost flag prevents lifecycle from transitioning a pool to INACTIVE while a
   position is open (state floor override).
2. Boost expiry allows natural lifecycle transitions to resume.
3. Prediction visibility: ACTIVE and EARLY_COOLDOWN pools are frontier-eligible;
   LATE_COOLDOWN and INACTIVE are excluded.
4. CAS safety: concurrent status change between lifecycle read and write is
   handled gracefully (no crash, no data corruption).
5. Lifecycle + trading round-trip: position opened → boost set → lifecycle
   respects boost → position closed → boost cleared → lifecycle resumes.
6. Established pool exclusion interacts correctly with boost.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
import pytest

from helios.lifecycle_module import (
    PoolStatus,
    apply_state_floor,
    get_state_priority,
    process_pool_lifecycle_transitions,
)

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Stateful mock adapter
# ---------------------------------------------------------------------------


class _LifecycleAdapter:
    """In-memory mock of PipelineDataAccess for lifecycle integration tests.

    Tracks pool status and boost flags so multi-step scenarios can verify
    that transitions and overrides compose correctly.
    """

    def __init__(self) -> None:
        self._pools: Dict[str, Dict[str, Any]] = {}
        self._boosts: Dict[str, datetime] = {}  # pool_address → expiry
        self._metrics = SimpleNamespace(
            state_floor_overrides=0,
            pools_excluded_as_established=0,
            pools_exclusion_skipped=0,
        )

    def add_pool(
        self,
        pool_address: str,
        status: str,
        created_time: datetime,
        *,
        is_reference_pool: bool = False,
        potentially_established: bool = False,
    ) -> None:
        self._pools[pool_address] = {
            "pool_address": pool_address,
            "status": status,
            "created_time": created_time,
            "is_reference_pool": is_reference_pool,
            "potentially_established": potentially_established,
        }

    def set_boost(self, pool_address: str, expiry: datetime) -> None:
        self._boosts[pool_address] = expiry

    def clear_boost(self, pool_address: str) -> None:
        self._boosts.pop(pool_address, None)

    def set_reference_time(self, t: datetime) -> None:
        """Set the reference time for boost expiry checks (avoids wall-clock coupling)."""
        self._ref_time = t

    def get_pool_status(self, pool_address: str) -> Optional[str]:
        p = self._pools.get(pool_address)
        return p["status"] if p else None

    # -- Methods matching PipelineDataAccess interface --

    def get_pools_by_status(
        self,
        statuses: List[str],
        exclude_reference: bool = False,
    ) -> List[Dict[str, Any]]:
        results = []
        for p in self._pools.values():
            if p["status"] not in statuses:
                continue
            if exclude_reference and p.get("is_reference_pool"):
                continue
            results.append(dict(p))
        return results

    def update_pool_status_with_condition(
        self,
        pool_address: str,
        new_status: str,
        current_status: str,
        additional_condition: str = "",
    ) -> bool:
        p = self._pools.get(pool_address)
        if p is None:
            return False
        if p["status"] != current_status:
            return False  # CAS failure
        if additional_condition == "potentially_established = TRUE":
            if not p.get("potentially_established"):
                return False
        p["status"] = new_status
        return True

    async def get_pipeline_boost_flag(self, pool_address: str) -> Optional[datetime]:
        expiry = self._boosts.get(pool_address)
        if expiry is None:
            return None
        ref = getattr(self, "_ref_time", None) or datetime.now(timezone.utc)
        if expiry <= ref:
            return None  # Expired
        return expiry


# ---------------------------------------------------------------------------
# Shared config helper
# ---------------------------------------------------------------------------


def _make_config(
    active_min: int = 15,
    early_min: int = 15,
    late_min: int = 30,
    exclude_established: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        ACTIVE_DURATION_MINUTES=active_min,
        EARLY_COOLDOWN_DURATION_MINUTES=early_min,
        LATE_COOLDOWN_DURATION_MINUTES=late_min,
        EXCLUDE_ESTABLISHED_POOLS=exclude_established,
    )


# ---------------------------------------------------------------------------
# Tests: Basic lifecycle transitions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_active_pool_transitions_to_early_cooldown_at_threshold() -> None:
    """Pool older than ACTIVE_DURATION_MINUTES transitions ACTIVE → EARLY_COOLDOWN."""
    adapter = _LifecycleAdapter()
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=16)  # 16 min old, threshold is 15
    adapter.add_pool("PoolA", PoolStatus.ACTIVE, created)

    config = _make_config(active_min=15)
    processed, transitioned = await process_pool_lifecycle_transitions(
        adapter, config, now
    )

    assert transitioned == 1
    assert adapter.get_pool_status("PoolA") == PoolStatus.EARLY_COOLDOWN


@pytest.mark.asyncio
async def test_full_lifecycle_active_through_inactive() -> None:
    """Pool transitions through all stages when aged past each threshold."""
    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15, late_min=30)
    created = datetime(2026, 4, 16, 10, 0, 0, tzinfo=timezone.utc)
    adapter.add_pool("PoolA", PoolStatus.ACTIVE, created)

    # At T+16m: ACTIVE → EARLY_COOLDOWN
    t1 = created + timedelta(minutes=16)
    await process_pool_lifecycle_transitions(adapter, config, t1)
    assert adapter.get_pool_status("PoolA") == PoolStatus.EARLY_COOLDOWN

    # At T+31m: EARLY_COOLDOWN → LATE_COOLDOWN (threshold = 15+15=30)
    t2 = created + timedelta(minutes=31)
    await process_pool_lifecycle_transitions(adapter, config, t2)
    assert adapter.get_pool_status("PoolA") == PoolStatus.LATE_COOLDOWN

    # At T+61m: LATE_COOLDOWN → INACTIVE (threshold = 15+15+30=60)
    t3 = created + timedelta(minutes=61)
    await process_pool_lifecycle_transitions(adapter, config, t3)
    assert adapter.get_pool_status("PoolA") == PoolStatus.INACTIVE


@pytest.mark.asyncio
async def test_young_pool_stays_active() -> None:
    """Pool younger than ACTIVE_DURATION_MINUTES stays ACTIVE."""
    adapter = _LifecycleAdapter()
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=10)  # Only 10 min old
    adapter.add_pool("PoolA", PoolStatus.ACTIVE, created)

    config = _make_config(active_min=15)
    _, transitioned = await process_pool_lifecycle_transitions(adapter, config, now)

    assert transitioned == 0
    assert adapter.get_pool_status("PoolA") == PoolStatus.ACTIVE


# ---------------------------------------------------------------------------
# Tests: Boost flag / state floor override
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_boost_prevents_transition_to_inactive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Active boost flag prevents LATE_COOLDOWN → INACTIVE via state floor."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", True
    )
    monkeypatch.setattr("helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR", "ACTIVE")

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15, late_min=30)
    created = datetime(2026, 4, 16, 10, 0, 0, tzinfo=timezone.utc)
    adapter.add_pool("PoolA", PoolStatus.LATE_COOLDOWN, created)

    # Boost active for another hour
    boost_expiry = datetime(2026, 4, 16, 13, 0, 0, tzinfo=timezone.utc)
    adapter.set_boost("PoolA", boost_expiry)

    # At T+61m — normally would go INACTIVE, but boost overrides
    t = created + timedelta(minutes=61)
    adapter.set_reference_time(t)
    _, transitioned = await process_pool_lifecycle_transitions(adapter, config, t)

    assert transitioned == 1
    # State floor keeps it at ACTIVE (the configured floor)
    assert adapter.get_pool_status("PoolA") == PoolStatus.ACTIVE
    assert adapter._metrics.state_floor_overrides == 1


@pytest.mark.asyncio
async def test_boost_overrides_early_to_late_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boost with ACTIVE floor overrides EARLY_COOLDOWN → LATE_COOLDOWN to ACTIVE."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", True
    )
    monkeypatch.setattr("helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR", "ACTIVE")

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15, late_min=30)
    created = datetime(2026, 4, 16, 10, 0, 0, tzinfo=timezone.utc)
    adapter.add_pool("PoolA", PoolStatus.EARLY_COOLDOWN, created)

    boost_expiry = datetime(2026, 4, 16, 13, 0, 0, tzinfo=timezone.utc)
    adapter.set_boost("PoolA", boost_expiry)

    # At T+31m: would normally go EARLY → LATE, but boost raises to ACTIVE
    t = created + timedelta(minutes=31)
    adapter.set_reference_time(t)
    _, transitioned = await process_pool_lifecycle_transitions(adapter, config, t)

    assert transitioned == 1
    assert adapter.get_pool_status("PoolA") == PoolStatus.ACTIVE


@pytest.mark.asyncio
async def test_expired_boost_allows_natural_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After boost expires, lifecycle transitions proceed normally."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", True
    )
    monkeypatch.setattr("helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR", "ACTIVE")

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15, late_min=30)
    created = datetime(2026, 4, 16, 10, 0, 0, tzinfo=timezone.utc)
    adapter.add_pool("PoolA", PoolStatus.LATE_COOLDOWN, created)

    # Boost already expired (30 min before current lifecycle check)
    t = created + timedelta(minutes=61)
    expired_boost = t - timedelta(minutes=30)
    adapter.set_boost("PoolA", expired_boost)
    adapter.set_reference_time(t)  # Expiry check uses lifecycle's reference time

    _, transitioned = await process_pool_lifecycle_transitions(adapter, config, t)

    assert transitioned == 1
    assert adapter.get_pool_status("PoolA") == PoolStatus.INACTIVE
    assert adapter._metrics.state_floor_overrides == 0


@pytest.mark.asyncio
async def test_boost_cleared_then_lifecycle_transitions_naturally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full round-trip: boost set → lifecycle blocked → boost cleared → lifecycle resumes."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", True
    )
    monkeypatch.setattr("helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR", "ACTIVE")

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15, late_min=30)
    created = datetime(2026, 4, 16, 10, 0, 0, tzinfo=timezone.utc)
    adapter.add_pool("PoolA", PoolStatus.LATE_COOLDOWN, created)

    # Step 1: Boost is active — prevents INACTIVE
    boost_expiry = datetime(2026, 4, 16, 13, 0, 0, tzinfo=timezone.utc)
    adapter.set_boost("PoolA", boost_expiry)

    t1 = created + timedelta(minutes=61)
    adapter.set_reference_time(t1)
    await process_pool_lifecycle_transitions(adapter, config, t1)
    assert adapter.get_pool_status("PoolA") == PoolStatus.ACTIVE  # Overridden

    # Step 2: Simulate position close → boost cleared
    adapter.clear_boost("PoolA")

    # Step 3: Run lifecycle again — now ACTIVE pool ages past threshold
    # Pool is now ACTIVE (from step 1 override), but is 61 min old
    t2 = created + timedelta(minutes=62)
    await process_pool_lifecycle_transitions(adapter, config, t2)
    # ACTIVE → EARLY_COOLDOWN (since age > 15 min)
    assert adapter.get_pool_status("PoolA") == PoolStatus.EARLY_COOLDOWN

    # Step 4: Continue aging through LATE_COOLDOWN → INACTIVE
    t3 = created + timedelta(minutes=63)
    await process_pool_lifecycle_transitions(adapter, config, t3)
    assert adapter.get_pool_status("PoolA") == PoolStatus.LATE_COOLDOWN

    t4 = created + timedelta(minutes=64)
    await process_pool_lifecycle_transitions(adapter, config, t4)
    assert adapter.get_pool_status("PoolA") == PoolStatus.INACTIVE


@pytest.mark.asyncio
async def test_state_floor_disabled_ignores_boost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When state floor is disabled, boost flag is ignored."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", False
    )

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15, late_min=30)
    created = datetime(2026, 4, 16, 10, 0, 0, tzinfo=timezone.utc)
    adapter.add_pool("PoolA", PoolStatus.LATE_COOLDOWN, created)

    # Boost is active but feature flag is off
    boost_expiry = datetime(2026, 4, 16, 13, 0, 0, tzinfo=timezone.utc)
    adapter.set_boost("PoolA", boost_expiry)

    t = created + timedelta(minutes=61)
    adapter.set_reference_time(t)
    await process_pool_lifecycle_transitions(adapter, config, t)

    # Transitions to INACTIVE despite boost (feature disabled)
    assert adapter.get_pool_status("PoolA") == PoolStatus.INACTIVE


# ---------------------------------------------------------------------------
# Tests: CAS safety (concurrent status changes)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cas_failure_does_not_crash_or_corrupt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If pool status changed between read and write, CAS fails gracefully."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", False
    )

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15)
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=20)
    adapter.add_pool("PoolA", PoolStatus.ACTIVE, created)

    # Simulate a concurrent status change: between fetch and update,
    # another process already transitioned the pool
    original_update = adapter.update_pool_status_with_condition

    call_count = 0

    def _racing_update(
        pool_address, new_status, current_status, additional_condition=""
    ):
        nonlocal call_count
        call_count += 1
        # Simulate the pool already being EARLY_COOLDOWN when CAS runs
        adapter._pools[pool_address]["status"] = PoolStatus.EARLY_COOLDOWN
        return original_update(
            pool_address, new_status, current_status, additional_condition
        )

    adapter.update_pool_status_with_condition = _racing_update

    _, transitioned = await process_pool_lifecycle_transitions(adapter, config, now)

    # CAS failed — no transition counted
    assert transitioned == 0
    # Pool is at EARLY_COOLDOWN (from the simulated concurrent change)
    assert adapter.get_pool_status("PoolA") == PoolStatus.EARLY_COOLDOWN
    assert call_count == 1  # Update was attempted


# ---------------------------------------------------------------------------
# Tests: Established pool exclusion
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_established_pool_excluded_to_inactive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pools marked as potentially_established are auto-excluded to INACTIVE."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", False
    )

    adapter = _LifecycleAdapter()
    config = _make_config(exclude_established=True)
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=5)  # Young, wouldn't normally transition

    adapter.add_pool(
        "PoolEstablished",
        PoolStatus.ACTIVE,
        created,
        potentially_established=True,
    )
    adapter.add_pool("PoolFresh", PoolStatus.ACTIVE, created)

    _, transitioned = await process_pool_lifecycle_transitions(adapter, config, now)

    assert transitioned == 1
    assert adapter.get_pool_status("PoolEstablished") == PoolStatus.INACTIVE
    assert adapter.get_pool_status("PoolFresh") == PoolStatus.ACTIVE


@pytest.mark.asyncio
async def test_established_exclusion_does_not_affect_cooldown_pools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Established pool exclusion only targets ACTIVE pools."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", False
    )

    adapter = _LifecycleAdapter()
    config = _make_config(exclude_established=True, active_min=15, early_min=15)
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=31)

    adapter.add_pool(
        "PoolEC",
        PoolStatus.EARLY_COOLDOWN,
        created,
        potentially_established=True,
    )

    _, transitioned = await process_pool_lifecycle_transitions(adapter, config, now)

    # Pool transitions by age (EARLY → LATE), not by exclusion
    assert adapter.get_pool_status("PoolEC") == PoolStatus.LATE_COOLDOWN


# ---------------------------------------------------------------------------
# Tests: Reference pool protection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reference_pools_excluded_from_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reference pools (e.g., SOL/USDC canary) are never transitioned."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", False
    )

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15)
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=60)

    adapter.add_pool(
        "CanaryPool",
        PoolStatus.ACTIVE,
        created,
        is_reference_pool=True,
    )

    _, transitioned = await process_pool_lifecycle_transitions(adapter, config, now)

    assert transitioned == 0
    assert adapter.get_pool_status("CanaryPool") == PoolStatus.ACTIVE


# ---------------------------------------------------------------------------
# Tests: Mixed batch (multiple pools, different statuses)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mixed_batch_processes_each_pool_independently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multiple pools at different lifecycle stages transition independently."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", False
    )

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15, late_min=30)
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)

    # Pool A: ACTIVE, 20min old → transitions to EARLY_COOLDOWN
    adapter.add_pool("PoolA", PoolStatus.ACTIVE, now - timedelta(minutes=20))
    # Pool B: EARLY_COOLDOWN, 35min old → transitions to LATE_COOLDOWN (>30)
    adapter.add_pool("PoolB", PoolStatus.EARLY_COOLDOWN, now - timedelta(minutes=35))
    # Pool C: ACTIVE, 5min old → stays ACTIVE
    adapter.add_pool("PoolC", PoolStatus.ACTIVE, now - timedelta(minutes=5))
    # Pool D: LATE_COOLDOWN, 65min old → transitions to INACTIVE (>60)
    adapter.add_pool("PoolD", PoolStatus.LATE_COOLDOWN, now - timedelta(minutes=65))

    processed, transitioned = await process_pool_lifecycle_transitions(
        adapter, config, now
    )

    assert transitioned == 3
    assert adapter.get_pool_status("PoolA") == PoolStatus.EARLY_COOLDOWN
    assert adapter.get_pool_status("PoolB") == PoolStatus.LATE_COOLDOWN
    assert adapter.get_pool_status("PoolC") == PoolStatus.ACTIVE
    assert adapter.get_pool_status("PoolD") == PoolStatus.INACTIVE


@pytest.mark.asyncio
async def test_mixed_batch_with_boost_only_protects_boosted_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boost protects only the boosted pool; others transition normally."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", True
    )
    monkeypatch.setattr("helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR", "ACTIVE")

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15, late_min=30)
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)

    # Both pools are LATE_COOLDOWN, 65min old → would go INACTIVE
    adapter.add_pool("Boosted", PoolStatus.LATE_COOLDOWN, now - timedelta(minutes=65))
    adapter.add_pool(
        "NotBoosted", PoolStatus.LATE_COOLDOWN, now - timedelta(minutes=65)
    )

    # Only Boosted has an active boost
    adapter.set_boost("Boosted", now + timedelta(hours=1))
    adapter.set_reference_time(now)

    await process_pool_lifecycle_transitions(adapter, config, now)

    assert adapter.get_pool_status("Boosted") == PoolStatus.ACTIVE  # Floor override
    assert adapter.get_pool_status("NotBoosted") == PoolStatus.INACTIVE  # Normal


# ---------------------------------------------------------------------------
# Tests: Prediction candidacy interaction
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prediction_eligibility_across_lifecycle_states() -> None:
    """ACTIVE and EARLY_COOLDOWN pools are frontier-eligible;
    LATE_COOLDOWN and INACTIVE are not.

    This verifies the contract that get_frontier_candidates() relies on:
    p.status IN ('ACTIVE', 'EARLY_COOLDOWN').
    """
    adapter = _LifecycleAdapter()
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)

    adapter.add_pool("Active", PoolStatus.ACTIVE, now - timedelta(minutes=10))
    adapter.add_pool("Early", PoolStatus.EARLY_COOLDOWN, now - timedelta(minutes=20))
    adapter.add_pool("Late", PoolStatus.LATE_COOLDOWN, now - timedelta(minutes=40))
    adapter.add_pool("Inactive", PoolStatus.INACTIVE, now - timedelta(minutes=70))

    # Simulate what get_frontier_candidates() does: filter by ACTIVE/EARLY_COOLDOWN
    eligible = adapter.get_pools_by_status(
        [PoolStatus.ACTIVE, PoolStatus.EARLY_COOLDOWN]
    )
    eligible_addrs = {p["pool_address"] for p in eligible}

    assert "Active" in eligible_addrs
    assert "Early" in eligible_addrs
    assert "Late" not in eligible_addrs
    assert "Inactive" not in eligible_addrs


@pytest.mark.asyncio
async def test_pool_transitions_to_early_still_eligible_for_prediction() -> None:
    """HELIOS-120: Pool that transitions ACTIVE → EARLY_COOLDOWN remains
    eligible for frontier prediction."""
    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15)
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=16)
    adapter.add_pool("PoolA", PoolStatus.ACTIVE, created)

    # Transition happens
    await process_pool_lifecycle_transitions(adapter, config, now)
    assert adapter.get_pool_status("PoolA") == PoolStatus.EARLY_COOLDOWN

    # Pool is still eligible for frontier prediction
    eligible = adapter.get_pools_by_status(
        [PoolStatus.ACTIVE, PoolStatus.EARLY_COOLDOWN]
    )
    assert any(p["pool_address"] == "PoolA" for p in eligible)


@pytest.mark.asyncio
async def test_pool_transitions_to_late_excluded_from_prediction() -> None:
    """Pool that reaches LATE_COOLDOWN is no longer a frontier candidate."""
    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15)
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=31)
    adapter.add_pool("PoolA", PoolStatus.EARLY_COOLDOWN, created)

    await process_pool_lifecycle_transitions(adapter, config, now)
    assert adapter.get_pool_status("PoolA") == PoolStatus.LATE_COOLDOWN

    eligible = adapter.get_pools_by_status(
        [PoolStatus.ACTIVE, PoolStatus.EARLY_COOLDOWN]
    )
    assert not any(p["pool_address"] == "PoolA" for p in eligible)


@pytest.mark.asyncio
async def test_boost_keeps_pool_prediction_eligible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boost overriding INACTIVE → ACTIVE keeps pool visible to prediction."""
    monkeypatch.setattr(
        "helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR_ENABLED", True
    )
    monkeypatch.setattr("helios.lifecycle_module.OPEN_POSITION_STATE_FLOOR", "ACTIVE")

    adapter = _LifecycleAdapter()
    config = _make_config(active_min=15, early_min=15, late_min=30)
    now = datetime(2026, 4, 16, 12, 0, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=65)
    adapter.add_pool("PoolA", PoolStatus.LATE_COOLDOWN, created)
    adapter.set_boost("PoolA", now + timedelta(hours=1))
    adapter.set_reference_time(now)

    await process_pool_lifecycle_transitions(adapter, config, now)

    # Pool is ACTIVE due to boost override
    assert adapter.get_pool_status("PoolA") == PoolStatus.ACTIVE

    # Therefore still eligible for prediction
    eligible = adapter.get_pools_by_status(
        [PoolStatus.ACTIVE, PoolStatus.EARLY_COOLDOWN]
    )
    assert any(p["pool_address"] == "PoolA" for p in eligible)


# ---------------------------------------------------------------------------
# Tests: State floor helper correctness
# ---------------------------------------------------------------------------


def test_apply_state_floor_raises_lower_to_floor() -> None:
    """apply_state_floor raises INACTIVE/LATE/EARLY to the floor state."""
    assert (
        apply_state_floor(PoolStatus.INACTIVE, PoolStatus.ACTIVE) == PoolStatus.ACTIVE
    )
    assert (
        apply_state_floor(PoolStatus.LATE_COOLDOWN, PoolStatus.ACTIVE)
        == PoolStatus.ACTIVE
    )
    assert (
        apply_state_floor(PoolStatus.EARLY_COOLDOWN, PoolStatus.ACTIVE)
        == PoolStatus.ACTIVE
    )


def test_apply_state_floor_keeps_higher_state() -> None:
    """apply_state_floor keeps ACTIVE when floor is lower."""
    assert (
        apply_state_floor(PoolStatus.ACTIVE, PoolStatus.EARLY_COOLDOWN)
        == PoolStatus.ACTIVE
    )
    assert (
        apply_state_floor(PoolStatus.ACTIVE, PoolStatus.LATE_COOLDOWN)
        == PoolStatus.ACTIVE
    )


def test_state_priority_ordering() -> None:
    """State priorities are correctly ordered: INACTIVE < LATE < EARLY < ACTIVE."""
    assert get_state_priority(PoolStatus.INACTIVE) < get_state_priority(
        PoolStatus.LATE_COOLDOWN
    )
    assert get_state_priority(PoolStatus.LATE_COOLDOWN) < get_state_priority(
        PoolStatus.EARLY_COOLDOWN
    )
    assert get_state_priority(PoolStatus.EARLY_COOLDOWN) < get_state_priority(
        PoolStatus.ACTIVE
    )
