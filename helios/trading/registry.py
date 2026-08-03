# helios/trading/registry.py
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Any, Optional, Mapping

from helios.config import AppConfig
from helios.database.trading import TradingDataAccess
from helios.database.exceptions import QueryError
from helios.utils.frontier_runtime_contract import (
    FrontierRuntimeContract,
    FrontierRuntimeContractError,
    FrontierRuntimeFamilyPolicy,
    get_frontier_runtime_family_policy,
    load_frontier_runtime_contract,
)
from helios.trading.result_types import (
    PositionCreateFailed,
    PositionCreated,
    PositionExists,
    PositionResult,
)


class RouteSpecificExitMetadataError(ValueError):
    """Raised when resolved route-specific exit metadata is malformed."""


@dataclass(frozen=True)
class RouteSpecificExitMetadata:
    """Validated route-specific exit metadata usable by open-position persistence."""

    exit_policy_id: str
    exit_policy_version: str | None
    target_multiple: Decimal | None
    max_hold_hours: int | None


def parse_route_specific_exit_metadata(
    payload: Mapping[str, object],
) -> RouteSpecificExitMetadata | None:
    """Parse optional resolved route-specific exit metadata.

    Returns:
        RouteSpecificExitMetadata | None: None when all route-specific fields are
            absent/null; otherwise the validated metadata and exact hours
            conversion.

    Raises:
        RouteSpecificExitMetadataError: If any route-specific field is present
            but the resolved policy is malformed or cannot be persisted exactly.
    """

    raw_policy_id = payload.get("exit_policy_id")
    raw_policy_version = payload.get("exit_policy_version")
    raw_target_multiple = payload.get("exit_target_multiple")
    raw_max_hold_seconds = payload.get("exit_max_hold_seconds")
    if (
        raw_policy_id is None
        and raw_policy_version is None
        and raw_target_multiple is None
        and raw_max_hold_seconds is None
    ):
        return None

    policy_id = _optional_non_empty_str(raw_policy_id)
    if policy_id is None:
        raise RouteSpecificExitMetadataError(
            "exit_policy_id is required when route-specific exit metadata is present."
        )

    target_multiple = _optional_positive_decimal(
        raw_target_multiple,
        field_name="exit_target_multiple",
    )
    max_hold_hours = _optional_exact_positive_hours(
        raw_max_hold_seconds,
        field_name="exit_max_hold_seconds",
    )
    if target_multiple is None and max_hold_hours is None:
        raise RouteSpecificExitMetadataError(
            "route-specific exit metadata is unresolved; provide "
            "exit_target_multiple or exit_max_hold_seconds."
        )

    return RouteSpecificExitMetadata(
        exit_policy_id=policy_id,
        exit_policy_version=_optional_non_empty_str(raw_policy_version),
        target_multiple=target_multiple,
        max_hold_hours=max_hold_hours,
    )


def _optional_non_empty_str(value: object) -> str | None:
    """Parse an optional non-empty string."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise RouteSpecificExitMetadataError(
            f"Expected string route-specific exit metadata, got {type(value).__name__}."
        )
    parsed = value.strip()
    return parsed or None


def _optional_positive_decimal(
    value: object,
    *,
    field_name: str,
) -> Decimal | None:
    """Parse an optional finite positive Decimal metadata field."""

    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RouteSpecificExitMetadataError(
            f"Invalid {field_name}: {value!r}."
        ) from exc
    if not parsed.is_finite() or parsed <= 0:
        raise RouteSpecificExitMetadataError(
            f"{field_name} must be a finite positive decimal."
        )
    return parsed


def _optional_exact_positive_hours(
    value: object,
    *,
    field_name: str,
) -> int | None:
    """Parse optional seconds and convert exactly to positive whole hours."""

    if value is None:
        return None
    try:
        seconds_decimal = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise RouteSpecificExitMetadataError(
            f"Invalid {field_name}: {value!r}."
        ) from exc
    if seconds_decimal != seconds_decimal.to_integral_value():
        raise RouteSpecificExitMetadataError(
            f"{field_name} must be an integer number of seconds."
        )
    seconds = int(seconds_decimal)
    if seconds <= 0:
        raise RouteSpecificExitMetadataError(
            f"{field_name} must be a positive integer number of seconds."
        )
    if seconds % 3600 != 0:
        raise RouteSpecificExitMetadataError(
            f"{field_name} must convert exactly to positive whole hours."
        )
    return seconds // 3600


class OpenPositionRegistry:
    """A registry for managing trading positions in the database.

    This class acts as a high-level data access object (DAO) for the
    `open_positions` table. It provides methods to create, update (enrich),
    and close positions, abstracting the direct SQL queries.
    """

    def __init__(self, trading: TradingDataAccess, config: AppConfig):
        """Initialize the position registry.

        Args:
            trading: An instance of the trading data access.
            config: The application configuration object.
        """
        self.trading = trading
        self.config = config
        self.logger = logging.getLogger(self.__class__.__name__)
        self.frontier_runtime_policy: FrontierRuntimeFamilyPolicy = (
            get_frontier_runtime_family_policy(config)
        )
        self.frontier_runtime_contract: FrontierRuntimeContract | None = None
        if self.frontier_runtime_policy.default_exit_policy_source == (
            "frozen_runtime_metadata"
        ):
            try:
                self.frontier_runtime_contract = load_frontier_runtime_contract(
                    str(config.FRONTIER_RUNTIME_METADATA_PATH)
                )
            except FrontierRuntimeContractError as exc:
                raise RuntimeError(
                    "Failed to load frozen frontier runtime contract for trading defaults"
                ) from exc

    def _log_best_effort(
        self,
        method_name: str,
        message: str,
        *args: object,
        exc_info: object | None = None,
    ) -> None:
        """Emit a log message without letting logger failures alter state changes."""

        try:
            method = getattr(self.logger, method_name)
            if exc_info is None:
                method(message, *args)
            else:
                method(message, *args, exc_info=exc_info)
        except Exception:
            pass

    def _get_default_target_multiple(self) -> Decimal | None:
        """Return the live S1 target multiple unless legacy enrichment is enabled."""
        if (
            self.frontier_runtime_policy.default_exit_policy_source == "legacy_config"
            and getattr(self.config, "TRADING_USE_LEGACY_EXIT_ENRICHMENT", False)
        ):
            return None
        if self.frontier_runtime_contract is not None:
            return Decimal(
                str(
                    self.frontier_runtime_contract.thresholds.production_sell_threshold_x
                )
            )
        if self.frontier_runtime_policy.default_exit_policy_source == (
            "funnel_manifest_existing_runtime_default"
        ):
            return Decimal(
                str(getattr(self.config, "S1_TARGET_MULTIPLE", Decimal("4.0")))
            )
        return Decimal(str(getattr(self.config, "S1_TARGET_MULTIPLE", Decimal("4.0"))))

    def _get_default_max_hold_hours(self) -> int:
        """Return the live S1 max-hold timeout in hours."""
        if self.frontier_runtime_contract is not None:
            return self.frontier_runtime_contract.production_max_hold_hours
        if self.frontier_runtime_policy.default_exit_policy_source == (
            "funnel_manifest_existing_runtime_default"
        ):
            return int(getattr(self.config, "S1_MAX_HOLD_HOURS", 6))
        return int(getattr(self.config, "S1_MAX_HOLD_HOURS", 6))

    async def create_position(
        self,
        pool_address: str,
        token_mint_address: str,
        tx_sig_entry: str,
        entry_price_usd: Decimal,
        entry_qty: Decimal,
        settlement_mint: str,
        exit_policy_id: str | None = None,
        exit_policy_version: str | None = None,
        exit_target_multiple: object | None = None,
        exit_max_hold_seconds: object | None = None,
        session: Optional[Any] = None,
    ) -> PositionResult:
        """Create a new open position record in the database."""
        self._log_best_effort(
            "info", "Creating new open position for pool %s.", pool_address
        )
        try:
            route_exit_metadata = parse_route_specific_exit_metadata(
                {
                    "exit_policy_id": exit_policy_id,
                    "exit_policy_version": exit_policy_version,
                    "exit_target_multiple": exit_target_multiple,
                    "exit_max_hold_seconds": exit_max_hold_seconds,
                }
            )
        except RouteSpecificExitMetadataError as exc:
            self._log_best_effort(
                "error",
                "Invalid route-specific exit metadata for pool %s: %s",
                pool_address,
                exc,
            )
            return PositionCreateFailed(
                code="invalid_exit_metadata",
                message=str(exc),
            )

        target_multiple = self._get_default_target_multiple()
        max_hold_hours = self._get_default_max_hold_hours()
        if route_exit_metadata is not None:
            if route_exit_metadata.target_multiple is not None:
                target_multiple = route_exit_metadata.target_multiple
            if route_exit_metadata.max_hold_hours is not None:
                max_hold_hours = route_exit_metadata.max_hold_hours

        position_result = await self.trading.insert_open_position(
            pool_address,
            token_mint_address,
            tx_sig_entry,
            entry_price_usd,
            entry_qty,
            settlement_mint=settlement_mint,
            target_multiple=target_multiple,
            max_hold_hours=max_hold_hours,
            session=session,
        )
        if isinstance(position_result, PositionCreated):
            self._log_best_effort(
                "info",
                "Successfully created position ID %s for pool %s.",
                position_result.position_id,
                pool_address,
            )
        elif isinstance(position_result, PositionExists):
            self._log_best_effort(
                "warning",
                "Could not create position for pool %s. Existing durable state: %s",
                pool_address,
                position_result.code,
            )
        elif isinstance(position_result, PositionCreateFailed):
            self._log_best_effort(
                "error",
                "Failed to create position for %s due to DB error: %s",
                pool_address,
                position_result.message,
            )
        return position_result

    async def enrich_position(self, position_id: int, enrichment: Dict, session=None):
        """Enrich an open position with exit target information from ML predictions.

        Args:
            position_id: The ID of the position to update.
            enrichment: A dictionary containing 'target_multiple' and either
                'exit_bucket' (prediction concept) or 'payout_bucket' (DB column).
                If both are present, 'exit_bucket' takes precedence.
            session: An optional database transaction session.

        Returns:
            True if the update was successful, False otherwise.

        Notes:
            This method maps the ML concept 'exit_bucket' to the database column
            'payout_bucket' via the DAO. The database layer writes to
            open_positions.payout_bucket.
        """
        # Delegate to DAL to ensure consistent schema and business rules
        try:
            # Accept both keys for clarity/backward-compatibility
            exit_bucket = enrichment.get("exit_bucket")
            if exit_bucket is None and "payout_bucket" in enrichment:
                exit_bucket = enrichment.get("payout_bucket")
            if exit_bucket is not None:
                try:
                    exit_bucket = int(exit_bucket)
                except (TypeError, ValueError):
                    self._log_best_effort(
                        "error",
                        "Invalid exit_bucket value for position %s: %s",
                        position_id,
                        exit_bucket,
                    )
                    return False

            target_multiple = enrichment.get("target_multiple")
            if target_multiple is not None:
                try:
                    target_multiple = Decimal(str(target_multiple))
                except Exception:
                    self._log_best_effort(
                        "error",
                        "Invalid target_multiple value for position %s: %s",
                        position_id,
                        target_multiple,
                    )
                    return False

            return await self.trading.update_position_enrichment(
                position_id, exit_bucket, target_multiple, session=session
            )
        except QueryError as e:
            self._log_best_effort(
                "error", "Failed to enrich position %s: %s", position_id, e
            )
            return False

    async def mark_closed(
        self, position_id: int, final_status: str, session: Optional[Any] = None
    ) -> bool:
        """
        Mark a position as closed with a given final status (e.g., 'SOLD', 'FAILED').

        Args:
            position_id: The ID of the position to close.
            final_status: The final status string (e.g., 'SOLD', 'FAILED').
            session: An optional database transaction session.
        """
        self._log_best_effort(
            "info", "Marking position %s as %s.", position_id, final_status
        )
        try:
            # Try to pass session if the method supports it
            try:
                return await self.trading.update_position_status(
                    position_id, final_status, session=session
                )
            except TypeError:
                # Fallback for older DAOs without session support
                return await self.trading.update_position_status(
                    position_id, final_status
                )
        except QueryError as e:
            self._log_best_effort(
                "error",
                "Failed to mark position %s closed due to DB error: %s",
                position_id,
                e,
            )
            return False

    async def get_open_positions(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Retrieve all currently open positions for monitoring."""
        self._log_best_effort("debug", "Fetching open positions for monitoring.")
        try:
            return await self.trading.get_positions_by_status(["OPEN"], limit)
        except QueryError as e:
            self._log_best_effort(
                "error", "Failed to get open positions due to DB error: %s", e
            )
            return []
