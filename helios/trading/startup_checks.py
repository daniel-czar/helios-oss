"""Trading startup prerequisites and route-validation helpers."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, cast

from solders.pubkey import Pubkey
from spl.token.instructions import get_associated_token_address

from helios.constants import (
    MAX_SLIPPAGE_BPS,
    ORACLE_COMMITTEE_POOLS,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)
from helios.domain.pool_roles import derive_pool_role_view, pool_role_issues_for_row
from helios.pricing.sol_usd_committee import (
    CommitteePoolExpectation,
    ORACLE_COMMITTEE_POOL_EXPECTATIONS,
)
from helios.trading.executor.rpc_pool import RpcClientPool, RpcReadUnavailableError
from helios.trading.executor.types import RouteProbeResult

if TYPE_CHECKING:
    from solana.rpc.async_api import AsyncClient

    from helios.config import AppConfig

logger = logging.getLogger(__name__)


class _RetryableMissingStableAtaError(RuntimeError):
    """Raised when one RPC endpoint reports no ATA account data."""


def _response_value(response: object) -> object | None:
    """Return the RPC `value` field across object and mapping response shapes."""
    value = getattr(response, "value", None)
    if value is None and isinstance(response, dict):
        value = response.get("value")
    return value


REQUIRED_USD1_SETTLEMENT_BEHAVIORS: Final[tuple[str, ...]] = (
    "same_quote_entry_usd1_to_token",
    "matching_quote_exit_token_to_usd1",
    "position_settlement_persistence",
    "rail_local_fail_closed_inventory_gate",
)
REQUIRED_SOL_QUOTED_DIRECT_EXIT_BEHAVIORS: Final[tuple[str, ...]] = (
    "wsol_to_token_quote_build",
    "token_to_wsol_quote_build",
    "enabled_program_matrix_proof",
    "fail_closed_missing_probe_or_unsupported_program",
)

SUPPORTED_AGGREGATED_BACKENDS: Final[frozenset[str]] = frozenset(
    {"JUP_V1", "QNODE_V6_PUBLIC"}
)
DEFAULT_ROUTE_PROBE_USD: Final[Decimal] = Decimal("25")
DEFAULT_ROUTE_PROBE_SOL_LAMPORTS: Final[int] = 100_000_000
ACTIVE_TRADABLE_POOL_STATUSES: Final[tuple[str, ...]] = (
    "ACTIVE",
    "EARLY_COOLDOWN",
    "LATE_COOLDOWN",
)
RUNTIME_VISIBLE_REFERENCE_STATUSES: Final[frozenset[str]] = frozenset(
    ("ACTIVE", "LATE_COOLDOWN")
)
PHASE0_REQUIRED_POOL_COLUMNS: Final[tuple[str, ...]] = (
    "main_token_mint",
    "settlement_mint",
    "main_token_side",
    "settlement_side",
    "pair_role_version",
    "base_mint",
    "quote_mint",
)

PHASE0_COMMITTEE_POOL_EXPECTATIONS: Final[tuple[CommitteePoolExpectation, ...]] = (
    ORACLE_COMMITTEE_POOL_EXPECTATIONS
)

if {
    expectation.pool_address for expectation in PHASE0_COMMITTEE_POOL_EXPECTATIONS
} != set(ORACLE_COMMITTEE_POOLS):
    raise ValueError(
        "PHASE0_COMMITTEE_POOL_EXPECTATIONS diverged from ORACLE_COMMITTEE_POOLS."
    )


class StartupRouteProbe(Protocol):
    """Minimal executor surface required for route-capability probes."""

    async def probe_entry_route(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_usd: Decimal,
        pool_address: str | None = None,
        program_id: str | None = None,
        slippage_bps: int = MAX_SLIPPAGE_BPS,
    ) -> RouteProbeResult: ...

    async def probe_exit_route(
        self,
        *,
        input_mint: str,
        output_mint: str,
        amount_lamports: int,
        pool_address: str | None = None,
        program_id: str | None = None,
        slippage_bps: int = MAX_SLIPPAGE_BPS,
    ) -> RouteProbeResult: ...

    async def probe_aggregated_usd_route(
        self,
        *,
        input_mint: str,
        output_mint: str,
        qty_usd: Decimal,
        slippage_bps: int = MAX_SLIPPAGE_BPS,
    ) -> RouteProbeResult: ...

    async def probe_aggregated_route(
        self,
        *,
        input_mint: str,
        output_mint: str,
        amount_lamports: int,
        slippage_bps: int = MAX_SLIPPAGE_BPS,
    ) -> RouteProbeResult: ...


class StartupProbeDbCore(Protocol):
    """Minimal DB surface required to load a live USD1 trade probe."""

    async def _execute_query_async(
        self,
        query: str,
        params: tuple[Any, ...] | Mapping[str, Any] = (),
        fetch: str | None = None,
        session: Any | None = None,
    ) -> Any: ...


@dataclass(frozen=True)
class Usd1SettlementRuntimeAssessment:
    """Resolved startup-time USD1 settlement capability posture."""

    swap_provider: str
    backend: str
    enabled_stable_mints: tuple[str, ...]
    validated_behaviors: tuple[str, ...]


@dataclass(frozen=True)
class MaintenanceRouteProbe:
    """Concrete maintenance route that must quote/build at startup."""

    label: str
    input_mint: str
    output_mint: str
    amount_kind: Literal["usd", "lamports"]
    qty_usd: Decimal | None = None
    amount_lamports: int | None = None


@dataclass(frozen=True)
class SolQuotedDirectExitProgram:
    """One Phase 4 direct-exit AMM/program resolved from config flags."""

    label: str
    program_id: str
    basic_flag: str
    enhanced_flag: str


SOL_QUOTED_DIRECT_EXIT_PROGRAMS: Final[tuple[SolQuotedDirectExitProgram, ...]] = (
    SolQuotedDirectExitProgram(
        label="PumpSwap",
        program_id=PUMPSWAP_AMM_PROGRAM_DEFAULT,
        basic_flag="ENABLE_DISCOVERY_PUMPSWAP_AMM",
        enhanced_flag="ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM",
    ),
    SolQuotedDirectExitProgram(
        label="Raydium v4",
        program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
        basic_flag="ENABLE_DISCOVERY_RAYDIUM_V4",
        enhanced_flag="ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4",
    ),
    SolQuotedDirectExitProgram(
        label="Raydium CPMM",
        program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT,
        basic_flag="ENABLE_DISCOVERY_RAYDIUM_CPMM",
        enhanced_flag="ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM",
    ),
)


@dataclass(frozen=True)
class SolQuotedDirectExitRuntimeAssessment:
    """Resolved startup-time posture for Phase 4 direct SOL exits."""

    enabled_programs: tuple[SolQuotedDirectExitProgram, ...]
    validated_behaviors: tuple[str, ...]
    probe_amount_lamports: int
    disallowed_probe_token_mints: tuple[str, ...]


@dataclass(frozen=True)
class LiveTradeRouteProbe:
    """Concrete USD1-quoted non-stable pool used for live-route startup proof."""

    pool_address: str
    program_id: str
    token_mint: str


@dataclass(frozen=True)
class SolQuotedLiveRouteProbe:
    """Concrete WSOL-quoted non-stable pool used for Phase 4 route proof."""

    pool_address: str
    program_id: str
    token_mint: str


@dataclass(frozen=True)
class PoolRoleRuntimeAssessment:
    """Resolved startup-time posture for phase-0 pool-role validation."""

    requires_resolved_read_gate: bool
    active_tradable_rows_checked: int
    active_tradable_unresolved_rows: int
    active_tradable_inconsistent_rows: int
    committee_rows_checked: int


def assess_usd1_settlement_runtime(
    config: "AppConfig",
) -> Usd1SettlementRuntimeAssessment | None:
    """Validate USD1 settlement runtime support or raise a startup error."""
    if not getattr(config, "ENABLE_USD1_SETTLEMENT", False):
        return None

    enabled_stable_mints = tuple(
        getattr(config, "ENABLED_STABLE_SETTLEMENT_MINTS", (USDC_MINT_ADDRESS,))
    )
    if USD1_MINT_ADDRESS not in enabled_stable_mints:
        raise ValueError(
            "ENABLE_USD1_SETTLEMENT=true requires USD1 to be present in the enabled stable settlement rails."
        )

    swap_provider = str(getattr(config, "SWAP_PROVIDER", "")).strip().lower()
    backend = str(getattr(config, "JUP_PROVIDER", "")).strip().upper()

    if swap_provider not in {"jupiter", "direct"}:
        raise ValueError(
            "ENABLE_USD1_SETTLEMENT=true requires a validated jupiter or direct swap provider. "
            f"Unsupported SWAP_PROVIDER={swap_provider!r}."
        )

    if swap_provider == "direct":
        if backend not in SUPPORTED_AGGREGATED_BACKENDS:
            raise ValueError(
                "ENABLE_USD1_SETTLEMENT=true with SWAP_PROVIDER='direct' requires a validated aggregated backend for maintenance swaps. "
                f"Unsupported JUP_PROVIDER={backend!r}."
            )
        return Usd1SettlementRuntimeAssessment(
            swap_provider=swap_provider,
            backend=backend,
            enabled_stable_mints=enabled_stable_mints,
            validated_behaviors=REQUIRED_USD1_SETTLEMENT_BEHAVIORS,
        )

    if backend not in SUPPORTED_AGGREGATED_BACKENDS:
        raise ValueError(
            "ENABLE_USD1_SETTLEMENT=true requires a validated aggregated backend for USD1 directions. "
            f"Unsupported JUP_PROVIDER={backend!r}."
        )

    return Usd1SettlementRuntimeAssessment(
        swap_provider=swap_provider,
        backend=backend,
        enabled_stable_mints=enabled_stable_mints,
        validated_behaviors=REQUIRED_USD1_SETTLEMENT_BEHAVIORS,
    )


def _sol_quoted_direct_exit_programs_enabled(
    config: "AppConfig",
) -> tuple[SolQuotedDirectExitProgram, ...]:
    """Return the Phase 4 AMM/program matrix resolved from existing config flags."""

    return tuple(
        program
        for program in SOL_QUOTED_DIRECT_EXIT_PROGRAMS
        if bool(getattr(config, program.basic_flag, False))
        or bool(getattr(config, program.enhanced_flag, False))
    )


def _is_supported_direct_exit_program(program_id: str) -> bool:
    """Return whether the direct swap runtime supports one AMM program."""

    from helios.trading.direct_swap.registry import is_supported_program

    return is_supported_program(program_id)


def _disallowed_sol_quoted_probe_token_mints(config: "AppConfig") -> tuple[str, ...]:
    """Return stable-like mints that must never satisfy the Phase 4 proof row."""

    enabled_stable_mints = tuple(
        getattr(config, "ENABLED_STABLE_SETTLEMENT_MINTS", (USDC_MINT_ADDRESS,))
    )
    # Route-matrix proof must use a WSOL-quoted non-stable token pool, not a
    # stable rail or a WSOL self-pair.
    return tuple(
        dict.fromkeys(
            (
                *enabled_stable_mints,
                USDC_MINT_ADDRESS,
                USD1_MINT_ADDRESS,
                USDT_MINT_ADDRESS,
                WSOL_MINT_ADDRESS,
            )
        )
    )


def assess_sol_quoted_direct_exit_runtime(
    config: "AppConfig",
) -> SolQuotedDirectExitRuntimeAssessment | None:
    """Validate Phase 4 direct-exit runtime posture or raise a startup error."""
    sol_input_enabled = bool(getattr(config, "ENABLE_SOL_INPUT", False))
    direct_exits_enabled = bool(
        getattr(config, "SOL_QUOTED_TRADING_USE_DIRECT_EXITS", False)
    )
    fx_aware_enabled = bool(
        getattr(config, "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING", False)
    )

    if sol_input_enabled and not direct_exits_enabled:
        raise ValueError(
            "ENABLE_SOL_INPUT=true requires "
            "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true."
        )

    if sol_input_enabled and not fx_aware_enabled:
        raise ValueError(
            "ENABLE_SOL_INPUT=true requires "
            "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=true."
        )

    if fx_aware_enabled and not sol_input_enabled:
        raise ValueError(
            "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=true requires "
            "ENABLE_SOL_INPUT=true."
        )

    if direct_exits_enabled and not sol_input_enabled:
        raise ValueError(
            "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true requires ENABLE_SOL_INPUT=true."
        )

    if not direct_exits_enabled:
        return None

    if not fx_aware_enabled:
        raise ValueError(
            "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true requires "
            "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=true so WSOL exits "
            "settle in USD-normalized accounting units."
        )

    swap_provider = str(getattr(config, "SWAP_PROVIDER", "")).strip().lower()
    if swap_provider != "direct":
        raise ValueError(
            "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true requires SWAP_PROVIDER='direct' "
            "so the runtime and non-prod route proof both validate the direct-swap hot path."
        )

    enabled_programs = _sol_quoted_direct_exit_programs_enabled(config)
    if not enabled_programs:
        raise ValueError(
            "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true requires at least one enabled "
            "direct-swap AMM in scope (PumpSwap, Raydium v4, Raydium CPMM). "
            "Resolved program matrix is empty."
        )

    unsupported_programs = tuple(
        program
        for program in enabled_programs
        if not _is_supported_direct_exit_program(program.program_id)
    )
    if unsupported_programs:
        unsupported_labels = ", ".join(
            f"{program.label} ({program.program_id})"
            for program in unsupported_programs
        )
        raise ValueError(
            "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true requires direct-swap support for "
            f"every enabled Phase 4 program. Unsupported program(s): {unsupported_labels}."
        )

    probe_amount_lamports = max(
        int(
            getattr(config, "SOL_MIN_TRADE_LAMPORTS", DEFAULT_ROUTE_PROBE_SOL_LAMPORTS)
        ),
        DEFAULT_ROUTE_PROBE_SOL_LAMPORTS,
    )
    return SolQuotedDirectExitRuntimeAssessment(
        enabled_programs=enabled_programs,
        validated_behaviors=REQUIRED_SOL_QUOTED_DIRECT_EXIT_BEHAVIORS,
        probe_amount_lamports=probe_amount_lamports,
        disallowed_probe_token_mints=_disallowed_sol_quoted_probe_token_mints(config),
    )


def resolved_pool_role_flags_enabled(config: "AppConfig") -> bool:
    """Return whether any phase-1/2 resolved pool-role read flag is enabled."""

    return bool(
        getattr(config, "SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT", False)
        or getattr(config, "TOKEN_AGE_USE_RESOLVED_RISK_MINT", False)
    )


async def validate_phase0_pool_role_runtime(
    db_core: StartupProbeDbCore,
    config: "AppConfig",
) -> PoolRoleRuntimeAssessment:
    """Validate the phase-0 pool-role contract for startup and predeploy."""

    column_rows = await db_core._execute_query_async(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_name = 'pools'
          AND column_name = ANY(%s)
        """,
        (list(PHASE0_REQUIRED_POOL_COLUMNS),),
        fetch="all",
    )
    column_row_records = cast(list[Mapping[str, object]] | None, column_rows)
    present_columns = {str(row["column_name"]) for row in (column_row_records or [])}
    missing_columns = [
        column
        for column in PHASE0_REQUIRED_POOL_COLUMNS
        if column not in present_columns
    ]
    if missing_columns:
        raise RuntimeError(
            "Missing required phase-0 pool-role columns on pools: "
            + ", ".join(missing_columns)
        )

    rows = await db_core._execute_query_async(
        """
        SELECT
            pool_address,
            program_id,
            status,
            is_reference_pool,
            token1_address,
            token2_address,
            main_token_mint,
            settlement_mint,
            main_token_side,
            settlement_side,
            pair_role_version,
            base_mint,
            quote_mint
        FROM pools
        WHERE status = ANY(%s)
           OR pool_address = ANY(%s)
           OR is_reference_pool = TRUE
        ORDER BY pool_address
        """,
        (list(ACTIVE_TRADABLE_POOL_STATUSES), list(ORACLE_COMMITTEE_POOLS)),
        fetch="all",
    )
    pool_rows = cast(list[Mapping[str, object]] | None, rows)

    committee_expectations = {
        expectation.pool_address: expectation
        for expectation in PHASE0_COMMITTEE_POOL_EXPECTATIONS
    }
    committee_addresses = set(committee_expectations)
    seen_committee_addresses: set[str] = set()
    active_tradable_rows_checked = 0
    active_tradable_unresolved_rows = 0
    active_tradable_inconsistent_rows = 0
    committee_rows_checked = 0
    committee_issues: list[str] = []
    unexpected_reference_rows: list[str] = []

    for row in pool_rows or []:
        pool_address = str(row.get("pool_address") or "")
        if not pool_address:
            continue
        status = str(row.get("status") or "")
        is_reference_pool = bool(row.get("is_reference_pool"))
        is_committee_row = pool_address in committee_addresses
        if is_committee_row:
            seen_committee_addresses.add(pool_address)
            committee_rows_checked += 1
            expected_committee = committee_expectations[pool_address]
            if (
                str(row.get("program_id") or "") != expected_committee.program_id
                or str(row.get("token1_address") or "")
                != expected_committee.token1_address
                or str(row.get("token2_address") or "")
                != expected_committee.token2_address
            ):
                committee_issues.append(
                    "Committee row raw-pair metadata drifted for "
                    f"{pool_address}: expected program={expected_committee.program_id} "
                    f"token1={expected_committee.token1_address} "
                    f"token2={expected_committee.token2_address}."
                )
            if not is_reference_pool:
                committee_issues.append(
                    f"{pool_address} is in ORACLE_COMMITTEE_POOLS but not flagged as reference."
                )
            if status not in RUNTIME_VISIBLE_REFERENCE_STATUSES:
                committee_issues.append(
                    f"{pool_address} is not runtime-visible for committee startup: status={status!r}."
                )
        elif is_reference_pool:
            unexpected_reference_rows.append(pool_address)

        expected_view = derive_pool_role_view(
            str(row.get("token1_address") or ""),
            str(row.get("token2_address") or ""),
            quote_mints=getattr(config, "QUOTE_TOKEN_ADDRESSES", ()),
            is_reference_pool=(is_reference_pool or is_committee_row),
        )
        raw_pair_role_version = row.get("pair_role_version")
        issues = pool_role_issues_for_row(
            token1_address=str(row.get("token1_address") or ""),
            token2_address=str(row.get("token2_address") or ""),
            pair_role_version=(
                None
                if raw_pair_role_version is None
                else int(cast(int | str, raw_pair_role_version))
            ),
            main_token_mint=(
                None
                if row.get("main_token_mint") is None
                else str(row.get("main_token_mint"))
            ),
            settlement_mint=(
                None
                if row.get("settlement_mint") is None
                else str(row.get("settlement_mint"))
            ),
            main_token_side=(
                None
                if row.get("main_token_side") is None
                else str(row.get("main_token_side"))
            ),
            settlement_side=(
                None
                if row.get("settlement_side") is None
                else str(row.get("settlement_side"))
            ),
            base_mint=(
                None if row.get("base_mint") is None else str(row.get("base_mint"))
            ),
            quote_mint=(
                None if row.get("quote_mint") is None else str(row.get("quote_mint"))
            ),
            expected_view=expected_view,
        )

        if is_reference_pool or is_committee_row:
            if issues:
                committee_issues.append(
                    f"{pool_address} phase-0 role state is inconsistent: {' | '.join(issues)}"
                )
            continue

        if expected_view.is_tradable and status in ACTIVE_TRADABLE_POOL_STATUSES:
            active_tradable_rows_checked += 1
            pair_role_version = int(cast(int | str, raw_pair_role_version or 0))
            if pair_role_version == 0:
                active_tradable_unresolved_rows += 1
                continue
            if issues:
                active_tradable_inconsistent_rows += 1

    missing_committee_addresses = sorted(committee_addresses - seen_committee_addresses)
    if missing_committee_addresses:
        committee_issues.append(
            "Missing committee rows consumed by startup/pricing: "
            + ", ".join(missing_committee_addresses)
        )
    if unexpected_reference_rows:
        committee_issues.append(
            "Unexpected pools flagged as reference outside ORACLE_COMMITTEE_POOLS: "
            + ", ".join(sorted(unexpected_reference_rows))
        )
    if committee_issues:
        raise RuntimeError(
            "Phase-0 committee/reference validation failed: "
            + " ".join(committee_issues)
        )

    assessment = PoolRoleRuntimeAssessment(
        requires_resolved_read_gate=resolved_pool_role_flags_enabled(config),
        active_tradable_rows_checked=active_tradable_rows_checked,
        active_tradable_unresolved_rows=active_tradable_unresolved_rows,
        active_tradable_inconsistent_rows=active_tradable_inconsistent_rows,
        committee_rows_checked=committee_rows_checked,
    )
    if assessment.requires_resolved_read_gate and (
        assessment.active_tradable_unresolved_rows > 0
        or assessment.active_tradable_inconsistent_rows > 0
    ):
        raise RuntimeError(
            "Resolved pool-role read flags require hydrated active tradable rows, "
            f"but found unresolved={assessment.active_tradable_unresolved_rows} "
            f"and inconsistent={assessment.active_tradable_inconsistent_rows}."
        )
    return assessment


def _maintenance_route_probe_usd(config: "AppConfig") -> Decimal:
    """Return a non-dust USD amount for quote/build startup probes."""
    configured = Decimal(
        str(getattr(config, "REBALANCE_MIN_AMOUNT_USD", DEFAULT_ROUTE_PROBE_USD))
    )
    return max(configured, DEFAULT_ROUTE_PROBE_USD)


def _required_maintenance_route_probes(
    assessment: Usd1SettlementRuntimeAssessment,
    config: "AppConfig",
) -> tuple[MaintenanceRouteProbe, ...]:
    """Return the aggregated maintenance routes that must work at startup."""
    probe_usd = _maintenance_route_probe_usd(config)
    probes: list[MaintenanceRouteProbe] = []

    for stable_mint in assessment.enabled_stable_mints:
        probes.append(
            MaintenanceRouteProbe(
                label=f"{stable_mint}->WSOL",
                input_mint=stable_mint,
                output_mint=WSOL_MINT_ADDRESS,
                amount_kind="usd",
                qty_usd=probe_usd,
            )
        )
        probes.append(
            MaintenanceRouteProbe(
                label=f"WSOL->{stable_mint}",
                input_mint=WSOL_MINT_ADDRESS,
                output_mint=stable_mint,
                amount_kind="lamports",
                amount_lamports=DEFAULT_ROUTE_PROBE_SOL_LAMPORTS,
            )
        )

    for input_mint in assessment.enabled_stable_mints:
        for output_mint in assessment.enabled_stable_mints:
            if input_mint == output_mint:
                continue
            probes.append(
                MaintenanceRouteProbe(
                    label=f"{input_mint}->{output_mint}",
                    input_mint=input_mint,
                    output_mint=output_mint,
                    amount_kind="usd",
                    qty_usd=probe_usd,
                )
            )

    return tuple(probes)


async def load_usd1_trade_route_probe(
    db_core: StartupProbeDbCore,
    *,
    config: "AppConfig" | None = None,
) -> LiveTradeRouteProbe | None:
    """Load one active USD1-quoted non-stable pool to prove live trading routes."""
    rows = await db_core._execute_query_async(
        """
        SELECT
            pool_address,
            program_id,
            token_mint
        FROM (
            SELECT
                pool_address,
                program_id,
                updated_at,
                created_time,
                CASE
                    WHEN token1_address = %s AND token2_address NOT IN (%s, %s)
                        THEN token2_address
                    WHEN token2_address = %s AND token1_address NOT IN (%s, %s)
                        THEN token1_address
                    ELSE COALESCE(main_token_mint, base_mint)
                END AS token_mint
            FROM pools
            WHERE status = ANY(%s)
              AND (
                    COALESCE(settlement_mint, quote_mint) = %s
                    OR token1_address = %s
                    OR token2_address = %s
              )
              AND program_id IS NOT NULL
        ) candidate_pools
        WHERE token_mint IS NOT NULL
          AND token_mint NOT IN (%s, %s)
        ORDER BY updated_at DESC NULLS LAST, created_time DESC NULLS LAST
        """,
        (
            USD1_MINT_ADDRESS,
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
            ["ACTIVE", "EARLY_COOLDOWN", "LATE_COOLDOWN"],
            USD1_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        ),
        fetch="all",
    )
    swap_provider = (
        str(getattr(config, "SWAP_PROVIDER", "")).strip().lower()
        if config is not None
        else None
    )
    excluded_program_ids = {
        str(program_id)
        for program_id in getattr(config, "PREDICTION_EXCLUDED_PROGRAM_IDS", ())
    }

    for row in cast(list[Mapping[str, object]] | None, rows) or []:
        pool_address = row.get("pool_address")
        program_id = row.get("program_id")
        token_mint = row.get("token_mint")
        if (
            not isinstance(pool_address, str)
            or not pool_address
            or not isinstance(program_id, str)
            or not program_id
            or not isinstance(token_mint, str)
            or not token_mint
        ):
            raise ValueError(
                "ENABLE_USD1_SETTLEMENT=true requires a USD1 startup trade probe with pool_address, "
                "program_id, and token_mint populated."
            )

        if swap_provider == "direct" and (
            not _is_supported_direct_exit_program(program_id)
            or program_id in excluded_program_ids
        ):
            continue

        return LiveTradeRouteProbe(
            pool_address=pool_address,
            program_id=program_id,
            token_mint=token_mint,
        )

    if swap_provider == "direct":
        # Direct runtime can legitimately have USD1 committee/reference rows on
        # venues excluded from prediction and unsupported by the direct executor
        # (for example the WSOL/USD1 CLMM oracle lane). That should not block
        # startup maintenance validation when no eligible USD1 entry venue is live.
        return None

    raise ValueError(
        "ENABLE_USD1_SETTLEMENT=true requires at least one active USD1-quoted non-stable pool "
        "to prove same-quote entry and exit support at startup."
    )


def _coerce_sol_quoted_probe_override_map(
    assessment: SolQuotedDirectExitRuntimeAssessment,
    probe_overrides: Mapping[str, SolQuotedLiveRouteProbe] | None,
) -> dict[str, SolQuotedLiveRouteProbe]:
    """Validate explicit non-prod overrides for the Phase 4 probe matrix."""

    enabled_program_ids = {
        program.program_id: program.label for program in assessment.enabled_programs
    }
    resolved: dict[str, SolQuotedLiveRouteProbe] = {}
    for program_id, probe in (probe_overrides or {}).items():
        if program_id != probe.program_id:
            raise ValueError(
                "SOL direct-exit probe override keys must match probe.program_id. "
                f"Got key={program_id!r}, probe.program_id={probe.program_id!r}."
            )
        if program_id not in enabled_program_ids:
            raise ValueError(
                "SOL direct-exit probe overrides may only target enabled programs. "
                f"Unsupported override program_id={program_id!r}."
            )
        if not probe.pool_address or not probe.token_mint:
            raise ValueError(
                "SOL direct-exit probe overrides require pool_address and token_mint."
            )
        if probe.token_mint in assessment.disallowed_probe_token_mints:
            raise ValueError(
                "SOL direct-exit probe overrides require a WSOL-quoted non-stable "
                f"token pool. Unsupported token_mint={probe.token_mint!r}."
            )
        resolved[program_id] = probe
    return resolved


async def load_sol_quoted_trade_route_probes(
    db_core: StartupProbeDbCore | None,
    assessment: SolQuotedDirectExitRuntimeAssessment,
    *,
    probe_overrides: Mapping[str, SolQuotedLiveRouteProbe] | None = None,
) -> tuple[SolQuotedLiveRouteProbe, ...]:
    """Load one WSOL-quoted non-stable proof row per enabled Phase 4 program."""

    resolved_by_program = _coerce_sol_quoted_probe_override_map(
        assessment, probe_overrides
    )
    enabled_program_ids = tuple(
        program.program_id for program in assessment.enabled_programs
    )

    if db_core is not None:
        rows = await db_core._execute_query_async(
            """
            SELECT DISTINCT ON (program_id)
                pool_address,
                program_id,
                token_mint
            FROM (
                SELECT
                    pool_address,
                    program_id,
                    updated_at,
                    created_time,
                    CASE
                        WHEN token1_address = %s AND NOT (token2_address = ANY(%s))
                            THEN token2_address
                        WHEN token2_address = %s AND NOT (token1_address = ANY(%s))
                            THEN token1_address
                        ELSE COALESCE(main_token_mint, base_mint)
                    END AS token_mint
                FROM pools
                WHERE status = ANY(%s)
                  AND program_id = ANY(%s)
                  AND (
                        COALESCE(settlement_mint, quote_mint) = %s
                        OR token1_address = %s
                        OR token2_address = %s
                  )
                  AND program_id IS NOT NULL
            ) candidate_pools
            WHERE token_mint IS NOT NULL
              AND NOT (token_mint = ANY(%s))
            ORDER BY program_id, updated_at DESC NULLS LAST, created_time DESC NULLS LAST
            """,
            (
                WSOL_MINT_ADDRESS,
                list(assessment.disallowed_probe_token_mints),
                WSOL_MINT_ADDRESS,
                list(assessment.disallowed_probe_token_mints),
                list(ACTIVE_TRADABLE_POOL_STATUSES),
                list(enabled_program_ids),
                WSOL_MINT_ADDRESS,
                WSOL_MINT_ADDRESS,
                WSOL_MINT_ADDRESS,
                list(assessment.disallowed_probe_token_mints),
            ),
            fetch="all",
        )
        for row in cast(list[Mapping[str, object]] | None, rows) or []:
            program_id = row.get("program_id")
            pool_address = row.get("pool_address")
            token_mint = row.get("token_mint")
            if (
                not isinstance(program_id, str)
                or not program_id
                or not isinstance(pool_address, str)
                or not pool_address
                or not isinstance(token_mint, str)
                or not token_mint
            ):
                raise ValueError(
                    "SOL direct-exit startup proof rows require pool_address, program_id, "
                    "and token_mint to be populated."
                )
            if program_id not in resolved_by_program:
                resolved_by_program[program_id] = SolQuotedLiveRouteProbe(
                    pool_address=pool_address,
                    program_id=program_id,
                    token_mint=token_mint,
                )

    missing_programs = tuple(
        program
        for program in assessment.enabled_programs
        if program.program_id not in resolved_by_program
    )
    if missing_programs:
        missing_labels = ", ".join(
            f"{program.label} ({program.program_id})" for program in missing_programs
        )
        raise ValueError(
            "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true requires one active WSOL-quoted "
            "non-stable proof pool per enabled program. Missing proof row(s): "
            f"{missing_labels}. Provide explicit probe_overrides only in non-prod "
            "validation contexts."
        )

    return tuple(
        resolved_by_program[program.program_id]
        for program in assessment.enabled_programs
    )


async def validate_usd1_settlement_runtime_routes(
    config: "AppConfig",
    executor: StartupRouteProbe,
    *,
    assessment: Usd1SettlementRuntimeAssessment | None = None,
    db_core: StartupProbeDbCore | None = None,
    live_trade_probe: LiveTradeRouteProbe | None = None,
) -> Usd1SettlementRuntimeAssessment | None:
    """Fail fast unless live USD1 entry/exit and maintenance routes can quote and build."""
    resolved_assessment = assessment or assess_usd1_settlement_runtime(config)
    if resolved_assessment is None:
        return None

    resolved_live_trade_probe = live_trade_probe
    if resolved_live_trade_probe is None:
        if db_core is None:
            raise ValueError(
                "USD1 startup route validation requires either db_core or a live_trade_probe."
            )
        resolved_live_trade_probe = await load_usd1_trade_route_probe(
            db_core, config=config
        )

    probe_usd = _maintenance_route_probe_usd(config)

    if resolved_live_trade_probe is not None:
        try:
            live_entry_probe = await executor.probe_entry_route(
                input_mint=USD1_MINT_ADDRESS,
                output_mint=resolved_live_trade_probe.token_mint,
                qty_usd=probe_usd,
                pool_address=resolved_live_trade_probe.pool_address,
                program_id=resolved_live_trade_probe.program_id,
            )
        except Exception as exc:
            raise ValueError(
                "ENABLE_USD1_SETTLEMENT=true requires quote/build support for live entry route "
                f"USD1->{resolved_live_trade_probe.token_mint} on pool "
                f"{resolved_live_trade_probe.pool_address}. Probe failed: {exc}"
            ) from exc

        try:
            await executor.probe_exit_route(
                input_mint=resolved_live_trade_probe.token_mint,
                output_mint=USD1_MINT_ADDRESS,
                amount_lamports=live_entry_probe["out_amount_lamports"],
                pool_address=resolved_live_trade_probe.pool_address,
                program_id=resolved_live_trade_probe.program_id,
            )
        except Exception as exc:
            raise ValueError(
                "ENABLE_USD1_SETTLEMENT=true requires quote/build support for live exit route "
                f"{resolved_live_trade_probe.token_mint}->USD1 on pool "
                f"{resolved_live_trade_probe.pool_address}. Probe failed: {exc}"
            ) from exc

    for probe in _required_maintenance_route_probes(resolved_assessment, config):
        try:
            if probe.amount_kind == "usd":
                if probe.qty_usd is None:
                    raise ValueError(f"Probe {probe.label} is missing qty_usd")
                await executor.probe_aggregated_usd_route(
                    input_mint=probe.input_mint,
                    output_mint=probe.output_mint,
                    qty_usd=probe.qty_usd,
                )
                continue

            if probe.amount_lamports is None:
                raise ValueError(f"Probe {probe.label} is missing amount_lamports")
            await executor.probe_aggregated_route(
                input_mint=probe.input_mint,
                output_mint=probe.output_mint,
                amount_lamports=probe.amount_lamports,
            )
        except Exception as exc:
            raise ValueError(
                "ENABLE_USD1_SETTLEMENT=true requires quote/build support for "
                f"maintenance route {probe.label}. Probe failed: {exc}"
            ) from exc

    return resolved_assessment


async def validate_sol_quoted_runtime_routes(
    config: "AppConfig",
    executor: StartupRouteProbe,
    *,
    assessment: SolQuotedDirectExitRuntimeAssessment | None = None,
    db_core: StartupProbeDbCore | None = None,
    probe_overrides: Mapping[str, SolQuotedLiveRouteProbe] | None = None,
) -> SolQuotedDirectExitRuntimeAssessment | None:
    """Run the Phase 4 WSOL route proof for non-prod validation surfaces."""

    resolved_assessment = assessment or assess_sol_quoted_direct_exit_runtime(config)
    if resolved_assessment is None:
        return None

    route_probes = await load_sol_quoted_trade_route_probes(
        db_core,
        resolved_assessment,
        probe_overrides=probe_overrides,
    )
    program_labels = {
        program.program_id: program.label
        for program in resolved_assessment.enabled_programs
    }

    for route_probe in route_probes:
        program_label = program_labels[route_probe.program_id]
        try:
            wsol_to_token_probe = await executor.probe_exit_route(
                input_mint=WSOL_MINT_ADDRESS,
                output_mint=route_probe.token_mint,
                amount_lamports=resolved_assessment.probe_amount_lamports,
                pool_address=route_probe.pool_address,
                program_id=route_probe.program_id,
            )
        except Exception as exc:
            raise ValueError(
                "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true requires quote/build support for "
                f"route proof WSOL->{route_probe.token_mint} on {program_label} pool "
                f"{route_probe.pool_address}. Probe failed: {exc}"
            ) from exc

        try:
            await executor.probe_exit_route(
                input_mint=route_probe.token_mint,
                output_mint=WSOL_MINT_ADDRESS,
                amount_lamports=wsol_to_token_probe["out_amount_lamports"],
                pool_address=route_probe.pool_address,
                program_id=route_probe.program_id,
            )
        except Exception as exc:
            raise ValueError(
                "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true requires quote/build support for "
                f"route proof {route_probe.token_mint}->WSOL on {program_label} pool "
                f"{route_probe.pool_address}. Probe failed: {exc}"
            ) from exc

    return resolved_assessment


async def verify_stable_atas(
    config: "AppConfig",
    rpc_client: "AsyncClient | RpcClientPool",
    wallet_pubkey: Pubkey,
) -> None:
    """Verify that Associated Token Accounts exist for all enabled stable rails.

    Only enforced when USD1 settlement is enabled. Missing ATAs are fatal at
    startup because the wallet cannot receive or send tokens on that rail.
    """
    if not getattr(config, "ENABLE_USD1_SETTLEMENT", False):
        return

    enabled_mints: tuple[str, ...] = getattr(
        config, "ENABLED_STABLE_SETTLEMENT_MINTS", (USDC_MINT_ADDRESS,)
    )
    missing: list[str] = []

    async def _read_account_info(ata: Pubkey, *, mint: str) -> Any:
        operation_name = f"stable ATA verification for {mint}"
        if isinstance(rpc_client, RpcClientPool):

            async def _reader(client: "AsyncClient") -> Any:
                response = await client.get_account_info(ata)
                if _response_value(response) is None:
                    raise _RetryableMissingStableAtaError(
                        f"{operation_name} returned no value"
                    )
                return response

            return await rpc_client.read_with_failover(
                _reader,
                operation_name=operation_name,
            )
        return await rpc_client.get_account_info(ata)

    for mint in enabled_mints:
        ata = get_associated_token_address(wallet_pubkey, Pubkey.from_string(mint))
        try:
            resp = await _read_account_info(ata, mint=mint)
            if _response_value(resp) is None:
                missing.append(mint)
        except RpcReadUnavailableError as exc:
            if exc.failures and all(
                failure.error_type == _RetryableMissingStableAtaError.__name__
                for failure in exc.failures
            ):
                missing.append(mint)
                continue
            raise RuntimeError(
                "ENABLE_USD1_SETTLEMENT=true but Associated Token Account "
                f"verification could not reach a healthy RPC endpoint for {mint}: {exc}"
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                "ENABLE_USD1_SETTLEMENT=true but Associated Token Account "
                f"verification failed unexpectedly for {mint}: {exc}"
            ) from exc

    if missing:
        raise RuntimeError(
            "ENABLE_USD1_SETTLEMENT=true but wallet is missing Associated Token Accounts "
            f"for enabled stable rails: {missing}. "
            "Create the ATAs before starting the trading service."
        )
