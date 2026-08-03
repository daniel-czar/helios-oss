# helios/lifecycle_module.py
"""Manages pool lifecycle status transitions for Project Helios.

This module is responsible for querying the database for liquidity pools
currently in 'ACTIVE', 'EARLY_COOLDOWN', or 'LATE_COOLDOWN' states. Based on each pool's age,
calculated from its `created_time`, and the configured duration thresholds
(ACTIVE_DURATION_MINUTES, EARLY_COOLDOWN_DURATION_MINUTES, LATE_COOLDOWN_DURATION_MINUTES from AppConfig), it
determines if a pool should transition to the next lifecycle state
('EARLY_COOLDOWN', 'LATE_COOLDOWN', or 'INACTIVE'). If a transition is warranted, it updates the
pool's `status` and `status_changed_at` fields in the database via the
DatabaseHandler. This module ensures that pools are monitored with appropriate
frequency based on their maturity.
"""

import logging
import asyncio
from datetime import datetime, timezone
from typing import List, Dict, Any, Tuple, TYPE_CHECKING, Optional

from helios.constants import (
    OPEN_POSITION_STATE_FLOOR,
    OPEN_POSITION_STATE_FLOOR_ENABLED,
    WS1_DIRECT_USD_MINT_ADDRESSES,
    WSOL_MINT_ADDRESS,
)


# Pool status constants
class PoolStatus:
    """Constants and utilities for pool lifecycle status management.

    This class defines the canonical string constants for pool statuses and provides
    a utility method to convert them into numeric codes for efficient storage.
    """

    ACTIVE = "ACTIVE"
    EARLY_COOLDOWN = "EARLY_COOLDOWN"
    LATE_COOLDOWN = "LATE_COOLDOWN"
    INACTIVE = "INACTIVE"

    # Numeric codes for denormalized storage
    _STATUS_TO_STAGE = {
        "ACTIVE": 1,
        "EARLY_COOLDOWN": 2,
        "LATE_COOLDOWN": 3,
        "INACTIVE": 4,
        # Reserved: 5 for future ESTABLISHED status
    }

    @classmethod
    def get_stage_code(cls, status: str) -> int:
        """Convert status string to numeric stage code for timeseries storage."""
        if status not in cls._STATUS_TO_STAGE:
            _log_best_effort(
                "warning",
                f"Unmapped pool status '{status}', defaulting to INACTIVE",
            )
        return cls._STATUS_TO_STAGE.get(status, 4)


if TYPE_CHECKING:
    from helios.database.pipeline import PipelineDataAccess
    from helios.database.exceptions import QueryError
    from helios.config import AppConfig
else:
    try:
        from helios.database.pipeline import PipelineDataAccess
        from helios.database.exceptions import QueryError
        from helios.config import AppConfig
    except ImportError:
        # Only happens during testing or isolated module execution
        PipelineDataAccess = None
        QueryError = Exception
        AppConfig = None


logger = logging.getLogger(__name__)
_RESOLVED_RISK_EXCLUDED_MINTS = frozenset(
    (*WS1_DIRECT_USD_MINT_ADDRESSES, WSOL_MINT_ADDRESS)
)


def _log_best_effort(
    method_name: str, message: object, *args: object, **kwargs: object
) -> None:
    """Keep observability failures from mutating lifecycle transitions."""
    log_method = getattr(logger, method_name)
    try:
        log_method(message, *args, **kwargs)
    except Exception:
        pass


def _resolve_pipeline_db(adapter: Any) -> Any:
    """Return the PipelineDataAccess-like object exposed by the adapter."""
    if hasattr(adapter, "pipeline"):
        return adapter.pipeline
    if PipelineDataAccess is not None and isinstance(adapter, PipelineDataAccess):
        return adapter
    return adapter


def _get_int_config_value(config: Any, attr_name: str, default: int) -> int:
    """Read an integer config value without trusting MagicMock defaults."""
    raw_value = getattr(config, attr_name, default)
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return default


def _cached_token_age_is_old(
    first_mint_time: object,
    config: Any,
    current_time_utc: datetime,
) -> bool:
    """Return whether a cached token epoch is old enough for established gating."""
    if not isinstance(first_mint_time, (int, float, str)):
        return False
    try:
        first_mint_epoch = int(first_mint_time)
    except (TypeError, ValueError):
        return False

    threshold_days = _get_int_config_value(config, "TOKEN_AGE_THRESHOLD_DAYS", 7)
    token_age_seconds = current_time_utc.timestamp() - first_mint_epoch
    return token_age_seconds >= threshold_days * 86400


async def _should_exclude_established_pool(
    adapter: Any,
    config: Any,
    current_time_utc: datetime,
    pool_data: Dict[str, Any],
) -> bool:
    """Return whether an ACTIVE pool should be auto-excluded as established."""
    if not pool_data.get("potentially_established", False):
        return False

    if not getattr(config, "TOKEN_AGE_USE_RESOLVED_RISK_MINT", False):
        return True

    if int(pool_data.get("pair_role_version") or 0) != 1:
        return False

    main_token_mint = pool_data.get("main_token_mint")
    if not isinstance(main_token_mint, str) or not main_token_mint:
        return False
    if main_token_mint in _RESOLVED_RISK_EXCLUDED_MINTS:
        return False

    pipeline_db = _resolve_pipeline_db(adapter)
    get_cached_token_age = getattr(pipeline_db, "get_cached_token_age", None)
    if not callable(get_cached_token_age):
        return False

    cached_first_mint_time = await asyncio.to_thread(
        get_cached_token_age,
        main_token_mint,
    )
    return _cached_token_age_is_old(cached_first_mint_time, config, current_time_utc)


# FEAT-103: State floor override helper functions
def normalize_state_to_enum(state_str: str) -> str:
    """Normalize a state string to match PoolStatus constants."""
    # Map any variations to canonical form
    state_map = {
        "ACTIVE": PoolStatus.ACTIVE,
        "EARLY_COOLDOWN": PoolStatus.EARLY_COOLDOWN,
        "LATE_COOLDOWN": PoolStatus.LATE_COOLDOWN,
        "INACTIVE": PoolStatus.INACTIVE,
    }
    return state_map.get(state_str.upper(), PoolStatus.INACTIVE)


def get_state_priority(state: str) -> int:
    """Get numeric priority for a state (higher = more active)."""
    priorities = {
        PoolStatus.INACTIVE: 0,
        PoolStatus.LATE_COOLDOWN: 1,
        PoolStatus.EARLY_COOLDOWN: 2,
        PoolStatus.ACTIVE: 3,
    }
    return priorities.get(state, 0)


def apply_state_floor(current_state: str, floor_state: str) -> str:
    """Apply a minimum state floor, returning the higher priority state."""
    if get_state_priority(current_state) < get_state_priority(floor_state):
        return floor_state
    return current_state


async def process_pool_lifecycle_transitions(
    adapter: Any,  # Either PipelineDataAccess or _LifecycleDbAdapter from orchestrator
    config: AppConfig,
    current_time_utc: datetime,
) -> Tuple[int, int]:
    """
    Retrieves 'ACTIVE', 'EARLY_COOLDOWN', and 'LATE_COOLDOWN' pools and processes their lifecycle transitions.

    This function queries the database for all pools currently marked as 'ACTIVE',
    'EARLY_COOLDOWN', or 'LATE_COOLDOWN'. It then calculates the age of each pool based on its
    `created_time` (a Unix timestamp stored in the database) relative to the
    provided `current_time_utc`.

    Transition rules (based on new three-tier lifecycle):
    - An 'ACTIVE' pool transitions to 'EARLY_COOLDOWN' if its age exceeds
      `config.ACTIVE_DURATION_MINUTES`.
    - An 'EARLY_COOLDOWN' pool transitions to 'LATE_COOLDOWN' if its age exceeds
      `config.ACTIVE_DURATION_MINUTES + config.EARLY_COOLDOWN_DURATION_MINUTES`.
    - A 'LATE_COOLDOWN' pool transitions to 'INACTIVE' if its age exceeds
      `config.ACTIVE_DURATION_MINUTES + config.EARLY_COOLDOWN_DURATION_MINUTES + config.LATE_COOLDOWN_DURATION_MINUTES`.

    If a transition is required, `adapter.update_pool_status_with_condition()` is called
    to ensure atomic updates. The function logs its progress, any transitions made,
    and any errors encountered during database operations or data processing.

    Args:
        db_handler (DatabaseHandler): An initialized instance of the DatabaseHandler
            for database interactions.
        config (AppConfig): The application configuration instance, which must
            provide `ACTIVE_DURATION_MINUTES`, `EARLY_COOLDOWN_DURATION_MINUTES`,
            and `LATE_COOLDOWN_DURATION_MINUTES` attributes.
        current_time_utc (datetime): The current UTC timestamp, which must be
            timezone-aware. This is used as the reference for age calculations.

    Returns:
        Tuple[int, int]: (pools_processed_count, pools_transitioned_count)

    Raises:
        No exceptions are raised directly to the caller. Errors during database
        operations (QueryError) or unexpected issues are logged within the function.
    """
    if current_time_utc.tzinfo is None:
        _log_best_effort(
            "error",
            "process_pool_lifecycle_transitions requires a timezone-aware current_time_utc. Assuming UTC.",
        )
        current_time_utc = current_time_utc.replace(tzinfo=timezone.utc)

    _log_best_effort("info", "Starting pool lifecycle processing.")
    pipeline_db = _resolve_pipeline_db(adapter)

    # FEAT-103: Normalize the floor state from config once
    normalized_floor_state = None
    if OPEN_POSITION_STATE_FLOOR_ENABLED:
        normalized_floor_state = normalize_state_to_enum(OPEN_POSITION_STATE_FLOOR)
        _log_best_effort(
            "info", f"State floor override enabled with floor: {normalized_floor_state}"
        )

    pools_to_process: List[Dict[str, Any]] = []
    try:
        pools_to_process = await asyncio.to_thread(
            adapter.get_pools_by_status,
            [PoolStatus.ACTIVE, PoolStatus.EARLY_COOLDOWN, PoolStatus.LATE_COOLDOWN],
            exclude_reference=True,
        )
    except QueryError as e:
        _log_best_effort(
            "error", f"Database error fetching pools for lifecycle processing: {e}"
        )
        return (0, 0)  # Return (0, 0) if we can't fetch pools

    if not pools_to_process:
        _log_best_effort(
            "info",
            "No ACTIVE, EARLY_COOLDOWN, or LATE_COOLDOWN pools found for lifecycle processing.",
        )
        return (0, 0)

    _log_best_effort(
        "info",
        f"Processing {len(pools_to_process)} pools for potential lifecycle transitions.",
    )

    # Phase 4: Auto-exclude established pools if feature enabled
    pools_transitioned_by_exclusion = 0
    if config.EXCLUDE_ESTABLISHED_POOLS:
        established_active_pools: List[Dict[str, Any]] = []
        for pool_data in pools_to_process:
            if pool_data.get("status") != PoolStatus.ACTIVE:
                continue
            if await _should_exclude_established_pool(
                pipeline_db,
                config,
                current_time_utc,
                pool_data,
            ):
                established_active_pools.append(pool_data)

        if established_active_pools:
            _log_best_effort(
                "info",
                f"Auto-excluding {len(established_active_pools)} established ACTIVE pools.",
            )

            for pool_data in established_active_pools:
                pool_address_to_exclude = pool_data["pool_address"]
                # Use race-safe update with WHERE clause (wrapped in asyncio.to_thread for non-blocking)
                success = await asyncio.to_thread(
                    adapter.update_pool_status_with_condition,
                    pool_address_to_exclude,
                    PoolStatus.INACTIVE,  # Target status
                    current_status=PoolStatus.ACTIVE,  # Expected current status
                    additional_condition="potentially_established = TRUE",
                )
                if success:
                    pools_transitioned_by_exclusion += 1
                    _log_best_effort(
                        "debug",
                        f"Transitioned established pool {pool_address_to_exclude} to INACTIVE.",
                    )
                    # Remove from pools_to_process to avoid further lifecycle checks in this run
                    pools_to_process = [
                        p
                        for p in pools_to_process
                        if p["pool_address"] != pool_address_to_exclude
                    ]
                    if hasattr(adapter, "_metrics") and adapter._metrics:
                        adapter._metrics.pools_excluded_as_established += 1
                else:
                    _log_best_effort(
                        "debug",
                        f"Pool {pool_address_to_exclude} already transitioned or conditions not met for exclusion.",
                    )
                    if hasattr(adapter, "_metrics") and adapter._metrics:
                        adapter._metrics.pools_exclusion_skipped += 1

    transitions_made_by_age = 0

    for pool in pools_to_process:
        pool_address = pool.get("pool_address")
        current_status = pool.get("status")
        created_time_raw = pool.get("created_time")

        # Validate pool_address is not None
        if pool_address is None:
            _log_best_effort(
                "warning", "Pool missing 'pool_address', skipping lifecycle check"
            )
            continue

        # Accept either TIMESTAMPTZ (datetime), epoch seconds (int/float), or ISO string.
        pool_created_datetime: Optional[datetime] = None
        try:
            if isinstance(created_time_raw, datetime):
                pool_created_datetime = created_time_raw
                # Ensure tz-aware
                if pool_created_datetime.tzinfo is None:
                    pool_created_datetime = pool_created_datetime.replace(
                        tzinfo=timezone.utc
                    )
            elif isinstance(created_time_raw, (int, float)):
                pool_created_datetime = datetime.fromtimestamp(
                    int(created_time_raw), tz=timezone.utc
                )
            elif isinstance(created_time_raw, str):
                # Attempt ISO parse; Python supports space or 'T' separator
                pool_created_datetime = datetime.fromisoformat(
                    created_time_raw.replace("Z", "+00:00")
                )
                if pool_created_datetime.tzinfo is None:
                    pool_created_datetime = pool_created_datetime.replace(
                        tzinfo=timezone.utc
                    )
            else:
                raise TypeError(
                    f"Unsupported created_time type: {type(created_time_raw)}"
                )
        except Exception as e:
            _log_best_effort(
                "warning",
                f"Pool {pool_address} has invalid 'created_time' format: {created_time_raw}. Error: {e}. Skipping.",
            )
            continue

        # HELIOS-052: Add check for future-dated pool_created_datetime
        if pool_created_datetime > current_time_utc:
            _log_best_effort(
                "warning",
                f"Pool {pool_address} 'created_time' ({pool_created_datetime.isoformat()}) "
                f"is in the future compared to current_time_utc ({current_time_utc.isoformat()}). "
                f"Skipping lifecycle processing for this pool.",
            )
            continue

        # Calculate pool age
        pool_age = current_time_utc - pool_created_datetime
        pool_age_minutes = pool_age.total_seconds() / 60

        # Determine new status based on age
        new_status = None

        if current_status == PoolStatus.ACTIVE:
            if pool_age_minutes >= config.ACTIVE_DURATION_MINUTES:
                new_status = PoolStatus.EARLY_COOLDOWN
        elif current_status == PoolStatus.EARLY_COOLDOWN:
            early_cooldown_end = (
                config.ACTIVE_DURATION_MINUTES + config.EARLY_COOLDOWN_DURATION_MINUTES
            )
            if pool_age_minutes >= early_cooldown_end:
                new_status = PoolStatus.LATE_COOLDOWN
        elif current_status == PoolStatus.LATE_COOLDOWN:
            total_monitoring_minutes = (
                config.ACTIVE_DURATION_MINUTES
                + config.EARLY_COOLDOWN_DURATION_MINUTES
                + config.LATE_COOLDOWN_DURATION_MINUTES
            )
            if pool_age_minutes >= total_monitoring_minutes:
                new_status = PoolStatus.INACTIVE

        if new_status:
            # FEAT-103: Check for position boost and apply state floor
            if OPEN_POSITION_STATE_FLOOR_ENABLED and normalized_floor_state:
                try:
                    # Check if pool has active boost using the pipeline data access
                    boost_expiry = await pipeline_db.get_pipeline_boost_flag(
                        pool_address
                    )

                    if boost_expiry:
                        original_new_status = new_status

                        # Apply state floor
                        new_status = apply_state_floor(
                            new_status, normalized_floor_state
                        )

                        # Never allow INACTIVE while boosted
                        if new_status == PoolStatus.INACTIVE:
                            new_status = normalized_floor_state

                        if original_new_status != new_status:
                            _log_best_effort(
                                "info",
                                f"Pool {pool_address} state override: {original_new_status} -> {new_status} "
                                f"(has open position boost until {boost_expiry.isoformat()})",
                            )

                            # Track metric for monitoring
                            if hasattr(adapter, "_metrics") and adapter._metrics:
                                if hasattr(adapter._metrics, "state_floor_overrides"):
                                    adapter._metrics.state_floor_overrides += 1

                except Exception as e:
                    _log_best_effort(
                        "error", f"Error checking boost flag for {pool_address}: {e}"
                    )
                    # Continue with original transition on error

            try:
                # HELIOS-052: Use update_pool_status_with_condition for atomic updates
                # Wrap synchronous DB call in asyncio.to_thread for non-blocking operation
                success = await asyncio.to_thread(
                    adapter.update_pool_status_with_condition,
                    pool_address,
                    new_status,
                    current_status,  # Pass current_status as expected_current_status
                    additional_condition="",  # No additional condition for standard lifecycle
                )
                if success:
                    _log_best_effort(
                        "info",
                        f"Pool {pool_address} transitioned from {current_status} to {new_status} based on age.",
                    )
                    transitions_made_by_age += 1
                else:
                    _log_best_effort(
                        "warning",
                        f"Attempted to transition pool {pool_address} from {current_status} to {new_status} based on age, "
                        f"but its status was no longer {current_status} or update failed (no rows affected).",
                    )
            except QueryError as e:
                _log_best_effort(
                    "error",
                    f"Database error updating status for pool {pool_address} to {new_status}: {e}",
                )
            except Exception as e:
                _log_best_effort(
                    "exception",
                    f"Unexpected error updating status for pool {pool_address} to {new_status}: {e}",
                )

    total_transitions = pools_transitioned_by_exclusion + transitions_made_by_age
    _log_best_effort(
        "info",
        f"Lifecycle processing complete. {total_transitions} pools transitioned "
        f"({pools_transitioned_by_exclusion} by exclusion, {transitions_made_by_age} by age).",
    )
    # The return signature is (pools_processed_count, pools_transitioned_count)
    # pools_processed_count should be the initial number of pools fetched before exclusions.
    return (len(pools_to_process) + pools_transitioned_by_exclusion, total_transitions)
