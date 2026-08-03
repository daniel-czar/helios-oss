"""Tests for `helios.lifecycle_module` pool lifecycle transitions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from helios.database.exceptions import QueryError
from helios.database.pipeline import PipelineDataAccess
from helios.constants import USDC_MINT_ADDRESS, WSOL_MINT_ADDRESS
import helios.lifecycle_module as lifecycle_module
from helios.lifecycle_module import (
    PoolStatus,
    apply_state_floor,
    get_state_priority,
    normalize_state_to_enum,
    process_pool_lifecycle_transitions,
)


@dataclass(frozen=True)
class Harness:
    adapter: PipelineDataAccess


@pytest.fixture
def harness() -> Harness:
    adapter = create_autospec(PipelineDataAccess, instance=True, spec_set=False)
    adapter.get_pools_by_status.return_value = []
    adapter.update_pool_status_with_condition.return_value = True
    adapter.get_pipeline_boost_flag = AsyncMock(return_value=None)
    adapter.get_cached_token_age.return_value = None
    return Harness(adapter=adapter)


def _pool(
    *,
    pool_address: str | None = "pool_1",
    status: str = PoolStatus.ACTIVE,
    created_time: Any,
    potentially_established: bool = False,
    base_mint: str | None = None,
    quote_mint: str | None = None,
    main_token_mint: str | None = None,
    pair_role_version: int | None = None,
) -> dict[str, Any]:
    return {
        "pool_address": pool_address,
        "status": status,
        "created_time": created_time,
        "potentially_established": potentially_established,
        "base_mint": base_mint,
        "quote_mint": quote_mint,
        "main_token_mint": main_token_mint,
        "pair_role_version": pair_role_version,
    }


class TestPoolStatus:
    def test_get_stage_code_known_values(self) -> None:
        """Maps canonical statuses to stable stage codes."""
        assert PoolStatus.get_stage_code(PoolStatus.ACTIVE) == 1
        assert PoolStatus.get_stage_code(PoolStatus.EARLY_COOLDOWN) == 2
        assert PoolStatus.get_stage_code(PoolStatus.LATE_COOLDOWN) == 3
        assert PoolStatus.get_stage_code(PoolStatus.INACTIVE) == 4

    def test_get_stage_code_unknown_defaults_to_inactive_and_logs(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Unknown statuses default to stage 4 (INACTIVE) and emit a warning."""
        with caplog.at_level("WARNING"):
            assert PoolStatus.get_stage_code("UNKNOWN") == 4
        assert "Unmapped pool status" in caplog.text


class TestStateFloorHelpers:
    def test_normalize_state_to_enum(self) -> None:
        """Normalizes common input casing to canonical PoolStatus values."""
        assert normalize_state_to_enum("active") == PoolStatus.ACTIVE
        assert normalize_state_to_enum("EARLY_COOLDOWN") == PoolStatus.EARLY_COOLDOWN
        assert normalize_state_to_enum("late_cooldown") == PoolStatus.LATE_COOLDOWN
        assert normalize_state_to_enum("invalid") == PoolStatus.INACTIVE

    def test_get_state_priority(self) -> None:
        """Defines a strict ordering for floor comparisons."""
        assert get_state_priority(PoolStatus.INACTIVE) == 0
        assert get_state_priority(PoolStatus.LATE_COOLDOWN) == 1
        assert get_state_priority(PoolStatus.EARLY_COOLDOWN) == 2
        assert get_state_priority(PoolStatus.ACTIVE) == 3
        assert get_state_priority("UNKNOWN") == 0

    def test_apply_state_floor(self) -> None:
        """Raises less-active states up to the configured minimum floor."""
        assert (
            apply_state_floor(PoolStatus.INACTIVE, PoolStatus.EARLY_COOLDOWN)
            == PoolStatus.EARLY_COOLDOWN
        )
        assert (
            apply_state_floor(PoolStatus.LATE_COOLDOWN, PoolStatus.ACTIVE)
            == PoolStatus.ACTIVE
        )
        assert (
            apply_state_floor(PoolStatus.ACTIVE, PoolStatus.EARLY_COOLDOWN)
            == PoolStatus.ACTIVE
        )


class TestProcessPoolLifecycleTransitions:
    @pytest.mark.asyncio
    async def test_no_pools_returns_zeros(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Returns (0, 0) when there are no eligible pools."""
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, datetime(2024, 1, 1, tzinfo=timezone.utc)
        )

        assert processed == 0
        assert transitioned == 0
        harness.adapter.update_pool_status_with_condition.assert_not_called()

    @pytest.mark.asyncio
    async def test_fetch_error_returns_zeros(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Swallows QueryError during fetch and returns (0, 0)."""
        harness.adapter.get_pools_by_status.side_effect = QueryError("boom")
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, datetime(2024, 1, 1, tzinfo=timezone.utc)
        )

        assert processed == 0
        assert transitioned == 0

    @pytest.mark.asyncio
    async def test_current_time_naive_is_assumed_utc(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Accepts a timezone-naive current_time_utc and assumes UTC."""
        now = datetime(2024, 1, 1, 0, 0, 0)  # naive
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            )
        ]
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 15
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 15

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "age_minutes", "expected_new"),
        [
            (PoolStatus.ACTIVE, 20, PoolStatus.EARLY_COOLDOWN),
            (PoolStatus.EARLY_COOLDOWN, 70, PoolStatus.LATE_COOLDOWN),  # 15 + 45 = 60
            (PoolStatus.LATE_COOLDOWN, 190, PoolStatus.INACTIVE),  # 15 + 45 + 120 = 180
        ],
    )
    async def test_age_based_transitions(
        self,
        harness: Harness,
        mock_app_config,
        status: str,
        age_minutes: int,
        expected_new: str,
    ) -> None:
        """Transitions ACTIVE→EARLY→LATE→INACTIVE based on configured age thresholds."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=status,
                created_time=int((now - timedelta(minutes=age_minutes)).timestamp()),
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 1
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "p1", expected_new, status, additional_condition=""
        )

    @pytest.mark.asyncio
    async def test_no_transition_when_under_threshold(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Does not transition when pool age is below threshold."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=10)).timestamp()),
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0
        harness.adapter.update_pool_status_with_condition.assert_not_called()

    @pytest.mark.asyncio
    async def test_excludes_established_active_pools_when_enabled(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Transitions potentially-established ACTIVE pools to INACTIVE by exclusion."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = True
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="established",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=5)).timestamp()),
                potentially_established=True,
            ),
            _pool(
                pool_address="old_active",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            ),
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 2
        assert transitioned == 2
        calls = harness.adapter.update_pool_status_with_condition.call_args_list
        assert calls[0].args[:2] == ("established", PoolStatus.INACTIVE)
        assert calls[0].kwargs["current_status"] == PoolStatus.ACTIVE
        assert (
            calls[0].kwargs["additional_condition"] == "potentially_established = TRUE"
        )
        assert calls[1].args[:2] == ("old_active", PoolStatus.EARLY_COOLDOWN)

    @pytest.mark.asyncio
    async def test_metrics_tracking_for_exclusion(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Increments adapter metrics counters when provided."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = True
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter._metrics = MagicMock(
            pools_excluded_as_established=0, pools_exclusion_skipped=0
        )
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="established",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=5)).timestamp()),
                potentially_established=True,
            )
        ]
        harness.adapter.update_pool_status_with_condition.return_value = True

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 1
        assert harness.adapter._metrics.pools_excluded_as_established == 1

    @pytest.mark.asyncio
    async def test_exclusion_update_failure_increments_skipped_metric(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Tracks exclusion-skipped metrics when established pool exclusion does not update."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = True
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter._metrics = MagicMock(
            pools_excluded_as_established=0, pools_exclusion_skipped=0
        )
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="established",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=5)).timestamp()),
                potentially_established=True,
            )
        ]
        harness.adapter.update_pool_status_with_condition.return_value = False

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "established",
            PoolStatus.INACTIVE,
            current_status=PoolStatus.ACTIVE,
            additional_condition="potentially_established = TRUE",
        )
        assert harness.adapter._metrics.pools_excluded_as_established == 0
        assert harness.adapter._metrics.pools_exclusion_skipped == 1

    @pytest.mark.asyncio
    async def test_skips_invalid_created_time_formats(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Skips pools with unsupported created_time types or malformed strings."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="bad_type", status=PoolStatus.ACTIVE, created_time=object()
            ),
            _pool(
                pool_address="bad_string",
                status=PoolStatus.ACTIVE,
                created_time="not-iso",
            ),
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 2
        assert transitioned == 0
        harness.adapter.update_pool_status_with_condition.assert_not_called()

    @pytest.mark.asyncio
    async def test_created_time_accepts_datetime_and_iso_string(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Accepts TIMESTAMPTZ-like datetimes and ISO timestamps in created_time."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="dt_naive",
                status=PoolStatus.ACTIVE,
                created_time=datetime(2023, 12, 31, 23, 0, 0),  # naive datetime
            ),
            _pool(
                pool_address="iso",
                status=PoolStatus.ACTIVE,
                created_time="2023-12-31T23:00:00+00:00",
            ),
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 2
        assert transitioned == 2
        assert harness.adapter.update_pool_status_with_condition.call_count == 2

    @pytest.mark.asyncio
    async def test_created_time_accepts_iso_string_without_tzinfo(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Treats tz-naive ISO created_time strings as UTC."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="iso_naive",
                status=PoolStatus.ACTIVE,
                created_time="2023-12-31T23:00:00",
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 1
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "iso_naive",
            PoolStatus.EARLY_COOLDOWN,
            PoolStatus.ACTIVE,
            additional_condition="",
        )

    @pytest.mark.asyncio
    async def test_skips_future_dated_created_time(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Skips pools with created_time later than current_time_utc."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="future",
                status=PoolStatus.ACTIVE,
                created_time=int((now + timedelta(minutes=5)).timestamp()),
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0

    @pytest.mark.asyncio
    async def test_skips_missing_pool_address(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Skips pools missing pool_address rather than raising."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address=None,
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=30)).timestamp()),
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0
        harness.adapter.update_pool_status_with_condition.assert_not_called()

    @pytest.mark.asyncio
    async def test_update_failure_does_not_count_transition(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Does not increment transition count when guarded update returns False."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            )
        ]
        harness.adapter.update_pool_status_with_condition.return_value = False

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0

    @pytest.mark.asyncio
    async def test_update_query_error_is_swallowed(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Swallows QueryError during updates and continues processing."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            )
        ]
        harness.adapter.update_pool_status_with_condition.side_effect = QueryError(
            "boom"
        )

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0

    @pytest.mark.asyncio
    async def test_update_unexpected_error_is_swallowed(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Swallows unexpected exceptions during updates and continues processing."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            )
        ]
        harness.adapter.update_pool_status_with_condition.side_effect = RuntimeError(
            "boom"
        )

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0

    @pytest.mark.asyncio
    async def test_state_floor_override_applied_when_boosted(
        self, harness: Harness, mock_app_config
    ) -> None:
        """When boosted, prevents transitions below the configured state floor."""

        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pipeline_boost_flag = AsyncMock(
            return_value=now + timedelta(hours=1)
        )
        harness.adapter._metrics = MagicMock(state_floor_overrides=0)
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="boosted",
                status=PoolStatus.LATE_COOLDOWN,
                created_time=int((now - timedelta(minutes=190)).timestamp()),
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 1
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "boosted",
            PoolStatus.ACTIVE,
            PoolStatus.LATE_COOLDOWN,
            additional_condition="",
        )
        assert harness.adapter._metrics.state_floor_overrides == 1

    @pytest.mark.asyncio
    async def test_state_floor_boost_check_error_falls_back_to_original_transition(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Continues with the original age-based transition when boost check fails."""

        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pipeline_boost_flag = AsyncMock(
            side_effect=RuntimeError("boom")
        )
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=PoolStatus.LATE_COOLDOWN,
                created_time=int((now - timedelta(minutes=190)).timestamp()),
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 1
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "p1", PoolStatus.INACTIVE, PoolStatus.LATE_COOLDOWN, additional_condition=""
        )

    @pytest.mark.asyncio
    async def test_state_floor_uses_adapter_pipeline_when_present(
        self, mock_app_config
    ) -> None:
        """Uses `adapter.pipeline` for boost lookups when provided by an orchestrator wrapper."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        pipeline = MagicMock()
        pipeline.get_pipeline_boost_flag = AsyncMock(
            return_value=now + timedelta(hours=1)
        )

        adapter = MagicMock()
        adapter.pipeline = pipeline
        adapter._metrics = MagicMock(state_floor_overrides=0)
        adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="boosted",
                status=PoolStatus.LATE_COOLDOWN,
                created_time=int((now - timedelta(minutes=190)).timestamp()),
            )
        ]
        adapter.update_pool_status_with_condition.return_value = True

        processed, transitioned = await process_pool_lifecycle_transitions(
            adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 1
        pipeline.get_pipeline_boost_flag.assert_awaited_once_with("boosted")
        adapter.update_pool_status_with_condition.assert_called_once_with(
            "boosted",
            PoolStatus.ACTIVE,
            PoolStatus.LATE_COOLDOWN,
            additional_condition="",
        )

    @pytest.mark.asyncio
    async def test_fetch_error_logger_failure_still_returns_zeros(
        self, harness: Harness, mock_app_config, mocker
    ) -> None:
        """A fetch-error logger failure must not change the zero-result fallback."""
        harness.adapter.get_pools_by_status.side_effect = QueryError("boom")
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mocker.patch.object(
            lifecycle_module.logger, "error", side_effect=RuntimeError("log down")
        )

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, datetime(2024, 1, 1, tzinfo=timezone.utc)
        )

        assert processed == 0
        assert transitioned == 0

    @pytest.mark.asyncio
    async def test_current_time_naive_logging_failure_still_transitions(
        self, harness: Harness, mock_app_config, mocker
    ) -> None:
        """Success-path lifecycle work should survive startup logging failures."""
        now = datetime(2024, 1, 1, 0, 0, 0)
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            )
        ]
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 15
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 15
        mocker.patch.object(
            lifecycle_module.logger, "error", side_effect=RuntimeError("log down")
        )
        mocker.patch.object(
            lifecycle_module.logger, "info", side_effect=RuntimeError("log down")
        )

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 1

    @pytest.mark.asyncio
    async def test_missing_pool_address_logger_failure_still_skips(
        self, harness: Harness, mock_app_config, mocker
    ) -> None:
        """A warning-log failure must not convert a skip into an exception."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address=None,
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=30)).timestamp()),
            )
        ]
        mocker.patch.object(
            lifecycle_module.logger, "warning", side_effect=RuntimeError("log down")
        )

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0
        harness.adapter.update_pool_status_with_condition.assert_not_called()

    # ================================================================
    # Mutation hardening: exact boundary semantics (line 309-332)
    # Kills >= vs > mutants and /60 vs /59, /61 arithmetic mutants.
    # ================================================================

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "age_seconds", "expected_new"),
        [
            (PoolStatus.ACTIVE, 900, PoolStatus.EARLY_COOLDOWN),
            (PoolStatus.EARLY_COOLDOWN, 3600, PoolStatus.LATE_COOLDOWN),
            (PoolStatus.LATE_COOLDOWN, 10800, PoolStatus.INACTIVE),
        ],
        ids=["active-at-15m", "early-at-60m", "late-at-180m"],
    )
    async def test_transition_at_exact_threshold_boundary(
        self,
        harness: Harness,
        mock_app_config,
        status: str,
        age_seconds: int,
        expected_new: str,
    ) -> None:
        """Pool transitions at exactly the age threshold (>= semantics)."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=status,
                created_time=now - timedelta(seconds=age_seconds),
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert transitioned == 1
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "p1", expected_new, status, additional_condition=""
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "age_seconds"),
        [
            (PoolStatus.ACTIVE, 899),
            (PoolStatus.EARLY_COOLDOWN, 3599),
            (PoolStatus.LATE_COOLDOWN, 10799),
        ],
        ids=["active-below-15m", "early-below-60m", "late-below-180m"],
    )
    async def test_no_transition_one_second_below_threshold(
        self,
        harness: Harness,
        mock_app_config,
        status: str,
        age_seconds: int,
    ) -> None:
        """No transition when pool age is one second below the threshold."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="p1",
                status=status,
                created_time=now - timedelta(seconds=age_seconds),
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert transitioned == 0
        harness.adapter.update_pool_status_with_condition.assert_not_called()

    # ================================================================
    # Mutation hardening: mixed-batch resilience (line 258-307)
    # Kills continue→break mutations by proving later valid rows still process.
    # ================================================================

    @pytest.mark.asyncio
    async def test_missing_address_before_valid_row_continues_batch(
        self, harness: Harness, mock_app_config
    ) -> None:
        """A missing-address row does not terminate the batch; subsequent valid rows transition."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address=None,
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            ),
            _pool(
                pool_address="valid_after_bad",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            ),
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert transitioned == 1
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "valid_after_bad",
            PoolStatus.EARLY_COOLDOWN,
            PoolStatus.ACTIVE,
            additional_condition="",
        )

    @pytest.mark.asyncio
    async def test_malformed_created_time_before_valid_row_continues_batch(
        self, harness: Harness, mock_app_config
    ) -> None:
        """An unsupported created_time type does not terminate the batch."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="bad_type",
                status=PoolStatus.ACTIVE,
                created_time=object(),
            ),
            _pool(
                pool_address="valid_after_bad_type",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            ),
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert transitioned == 1
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "valid_after_bad_type",
            PoolStatus.EARLY_COOLDOWN,
            PoolStatus.ACTIVE,
            additional_condition="",
        )

    @pytest.mark.asyncio
    async def test_future_dated_before_valid_row_continues_batch(
        self, harness: Harness, mock_app_config
    ) -> None:
        """A future-dated pool does not terminate the batch."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="future_pool",
                status=PoolStatus.ACTIVE,
                created_time=int((now + timedelta(minutes=5)).timestamp()),
            ),
            _pool(
                pool_address="valid_after_future",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            ),
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert transitioned == 1
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "valid_after_future",
            PoolStatus.EARLY_COOLDOWN,
            PoolStatus.ACTIVE,
            additional_condition="",
        )

    @pytest.mark.asyncio
    async def test_pool_created_at_current_time_no_transition(
        self, harness: Harness, mock_app_config
    ) -> None:
        """A pool with created_time == current_time_utc (age=0) does not transition."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = False
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="just_born",
                status=PoolStatus.ACTIVE,
                created_time=now,
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0
        harness.adapter.update_pool_status_with_condition.assert_not_called()

    # ================================================================
    # Mutation hardening: exclusion path (line 203-249)
    # Kills mutations in the list-comprehension filter and metrics guard.
    # ================================================================

    @pytest.mark.asyncio
    async def test_exclusion_preserves_all_non_excluded_pools(
        self, harness: Harness, mock_app_config
    ) -> None:
        """After excluding an established pool, pools both before and after it
        in the batch still transition by age."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = True
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="aaa_before",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            ),
            _pool(
                pool_address="mmm_established",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=5)).timestamp()),
                potentially_established=True,
            ),
            _pool(
                pool_address="zzz_after",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=20)).timestamp()),
            ),
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 3
        assert transitioned == 3  # 1 exclusion + 2 age-based
        calls = harness.adapter.update_pool_status_with_condition.call_args_list
        assert calls[0].args[:2] == ("mmm_established", PoolStatus.INACTIVE)
        age_addrs = {c.args[0] for c in calls[1:]}
        assert age_addrs == {"aaa_before", "zzz_after"}

    @pytest.mark.asyncio
    async def test_exclusion_success_with_adapter_missing_metrics(
        self, mock_app_config
    ) -> None:
        """Exclusion succeeds when adapter has no _metrics attribute."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = True
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        adapter = MagicMock(
            spec=["get_pools_by_status", "update_pool_status_with_condition"]
        )
        adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="established",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=5)).timestamp()),
                potentially_established=True,
            )
        ]
        adapter.update_pool_status_with_condition.return_value = True

        processed, transitioned = await process_pool_lifecycle_transitions(
            adapter, mock_app_config, now
        )

        assert transitioned == 1
        adapter.update_pool_status_with_condition.assert_called_once()

    @pytest.mark.asyncio
    async def test_exclusion_failure_with_adapter_missing_metrics(
        self, mock_app_config
    ) -> None:
        """Exclusion-failure path works when adapter has no _metrics attribute."""
        now = datetime(2024, 1, 1, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = True
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        adapter = MagicMock(
            spec=["get_pools_by_status", "update_pool_status_with_condition"]
        )
        adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="established",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=5)).timestamp()),
                potentially_established=True,
            )
        ]
        adapter.update_pool_status_with_condition.return_value = False

        processed, transitioned = await process_pool_lifecycle_transitions(
            adapter, mock_app_config, now
        )

        assert transitioned == 0

    @pytest.mark.asyncio
    async def test_resolved_risk_mode_skips_exclusion_for_fresh_main_token(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Resolved mode should not demote a memecoin just because raw WSOL was old."""
        now = datetime(2024, 1, 20, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = True
        mock_app_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = True
        mock_app_config.TOKEN_AGE_THRESHOLD_DAYS = 7
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_cached_token_age.return_value = int(
            (now - timedelta(days=1)).timestamp()
        )
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="resolved_inverted",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=5)).timestamp()),
                potentially_established=True,
                base_mint=WSOL_MINT_ADDRESS,
                quote_mint="MEME111",
                main_token_mint="MEME111",
                pair_role_version=1,
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 0
        harness.adapter.get_cached_token_age.assert_called_once_with("MEME111")
        harness.adapter.update_pool_status_with_condition.assert_not_called()

    @pytest.mark.asyncio
    async def test_resolved_risk_mode_excludes_pool_when_main_token_is_old(
        self, harness: Harness, mock_app_config
    ) -> None:
        """Resolved mode still demotes pools whose canonical main token is old."""
        now = datetime(2024, 1, 20, tzinfo=timezone.utc)
        mock_app_config.EXCLUDE_ESTABLISHED_POOLS = True
        mock_app_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = True
        mock_app_config.TOKEN_AGE_THRESHOLD_DAYS = 7
        mock_app_config.ACTIVE_DURATION_MINUTES = 15
        mock_app_config.EARLY_COOLDOWN_DURATION_MINUTES = 45
        mock_app_config.LATE_COOLDOWN_DURATION_MINUTES = 120

        harness.adapter.get_cached_token_age.return_value = int(
            (now - timedelta(days=10)).timestamp()
        )
        harness.adapter.get_pools_by_status.return_value = [
            _pool(
                pool_address="resolved_old",
                status=PoolStatus.ACTIVE,
                created_time=int((now - timedelta(minutes=5)).timestamp()),
                potentially_established=True,
                base_mint=USDC_MINT_ADDRESS,
                quote_mint="OLDMEME",
                main_token_mint="OLDMEME",
                pair_role_version=1,
            )
        ]

        processed, transitioned = await process_pool_lifecycle_transitions(
            harness.adapter, mock_app_config, now
        )

        assert processed == 1
        assert transitioned == 1
        harness.adapter.get_cached_token_age.assert_called_once_with("OLDMEME")
        harness.adapter.update_pool_status_with_condition.assert_called_once_with(
            "resolved_old",
            PoolStatus.INACTIVE,
            current_status=PoolStatus.ACTIVE,
            additional_condition="potentially_established = TRUE",
        )
