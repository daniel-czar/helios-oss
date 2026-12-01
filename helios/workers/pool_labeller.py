# helios/workers/pool_labeller.py
"""
Pool Labeller: Background worker that applies heuristic labels to pools.

The Labeller does NOT kill pools. It only applies labels.
The Reaper consumes labels and makes kill decisions.

This separation allows:
- Composable kill rules (AND/OR combinations of labels)
- Independent tuning of detection vs kill thresholds
- Observability into detection without affecting pool status
"""

import asyncio
import logging
from decimal import Decimal
from typing import Dict, Any, Optional, Tuple

from helios.database.pipeline import PipelineDataAccess
from helios.labeller import (
    HEURISTIC_DEFINITIONS,
    LABELLER_SETTINGS,
)
from helios.scam_gate.observability import ScamGateObservability
from helios.scam_gate.predicates import (
    SameSlotBuyObservation,
    ScamGatePoolEvaluationInputs,
    build_scam_gate_settings,
    evaluate_pool_detections,
    is_supply_outside_pool_applicable,
)
from helios.constants import (
    SOL_DECIMALS,
    USDC_DECIMALS,
    USDC_MINT_ADDRESS,
    USD1_DECIMALS,
    USD1_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    WS1_DIRECT_USD_MINT_ADDRESSES,
    WSOL_MINT_ADDRESS,
)

logger = logging.getLogger(__name__)

# Keep labeller USD-like quote handling aligned with WS1 direct-USD semantics
# while preserving historical USDT treatment in this heuristic.
_LABELLER_DIRECT_USD_MINTS = frozenset(
    (*WS1_DIRECT_USD_MINT_ADDRESSES, USDT_MINT_ADDRESS)
)
_LABELLER_SETTLEMENT_DECIMALS = {
    WSOL_MINT_ADDRESS: SOL_DECIMALS,
    USDC_MINT_ADDRESS: USDC_DECIMALS,
    USDT_MINT_ADDRESS: 6,
    USD1_MINT_ADDRESS: USD1_DECIMALS,
}


def _log_best_effort(
    method_name: str,
    message: str,
    *args: Any,
    exc_info: Any | None = None,
) -> None:
    """Emit worker logs without letting logger failures change loop control flow."""
    try:
        log_method = getattr(logger, method_name)
        if exc_info is None:
            log_method(message, *args)
        else:
            log_method(message, *args, exc_info=exc_info)
    except Exception:
        pass


class PoolLabeller:
    """Background worker that applies heuristic labels to pools."""

    def __init__(
        self,
        pipeline: PipelineDataAccess,
        config: Any,
        price_oracle: Optional[Any] = None,  # For USD conversions
    ) -> None:
        self._pipeline = pipeline
        self._config = config
        self._price_oracle = price_oracle
        self._running = False
        self._task: Optional[asyncio.Task] = None

        # Load settings (env overrides possible via config)
        self._enabled = getattr(
            config, "LABELLER_ENABLED", LABELLER_SETTINGS["enabled"]
        )
        self._interval = getattr(
            config, "LABELLER_INTERVAL_SECONDS", LABELLER_SETTINGS["interval_seconds"]
        )
        self._batch_size = getattr(
            config, "LABELLER_BATCH_SIZE", LABELLER_SETTINGS["batch_size"]
        )
        self._max_age_hours = getattr(
            config, "LABELLER_MAX_AGE_HOURS", LABELLER_SETTINGS["max_age_hours"]
        )
        self._dry_run = getattr(
            config, "LABELLER_DRY_RUN", LABELLER_SETTINGS["dry_run"]
        )
        self._re_eval_interval = getattr(
            config,
            "LABELLER_RE_EVAL_INTERVAL_SECONDS",
            LABELLER_SETTINGS["re_eval_interval_seconds"],
        )
        self._use_resolved_risk_mint = bool(
            getattr(config, "TOKEN_AGE_USE_RESOLVED_RISK_MINT", False)
        )
        self._scam_gate_settings = build_scam_gate_settings(config)
        self._scam_gate_observability = ScamGateObservability("rpc", logger)

        # Metrics
        self._pools_evaluated = 0
        self._labels_applied: Dict[str, int] = {}
        self._errors = 0

    async def start(self) -> None:
        """Start the labeller background task."""
        if not self._enabled:
            _log_best_effort("info", "Pool Labeller is disabled")
            return
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Pool Labeller started")

    async def stop(self) -> None:
        """Stop the labeller background task."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Pool Labeller stopped")

    async def _run_loop(self) -> None:
        """Main loop: run cycles at configured interval."""
        while self._running:
            try:
                await self._run_cycle()
            except Exception as e:
                self._errors += 1
                _log_best_effort("error", f"Labeller cycle error: {e}", exc_info=True)
            await asyncio.sleep(self._interval)

    async def _run_cycle(self) -> None:
        """Single labelling cycle."""
        # 1. Get candidates
        candidates = await asyncio.to_thread(
            self._pipeline.get_labeller_candidates,
            self._max_age_hours,
            self._batch_size,
            self._re_eval_interval,
            self._use_resolved_risk_mint,
        )

        if not candidates:
            return

        logger.info(f"LABELLER_CYCLE candidates={len(candidates)}")

        # 2. Evaluate each pool
        for pool in candidates:
            try:
                await self._evaluate_pool(pool)
                self._pools_evaluated += 1
            except Exception as e:
                self._errors += 1
                _log_best_effort(
                    "error",
                    f"Failed to evaluate pool {pool.get('pool_id')}: {e}",
                )

    async def _evaluate_pool(self, pool: Dict[str, Any]) -> None:
        """Evaluate all applicable heuristics for a pool."""
        pool_id = pool["pool_id"]
        program_id = pool.get("program_id", "")

        labels: Dict[str, Optional[bool]] = {}
        evidence: Dict[str, Any] = {}

        for heuristic_name, definition in HEURISTIC_DEFINITIONS.items():
            # Check if enabled
            if not definition["enabled"]:
                labels[heuristic_name] = None
                continue

            # Check program applicability
            applicable = definition["applicable_programs"]
            if applicable != "*" and program_id not in applicable:
                # Not applicable — label stays NULL
                labels[heuristic_name] = None
                continue

            # Evaluate the heuristic
            try:
                result, heuristic_evidence = await self._evaluate_heuristic(
                    heuristic_name, pool, definition["params"]
                )
                labels[heuristic_name] = result
                if heuristic_evidence:
                    evidence[heuristic_name] = heuristic_evidence

                # Track metrics
                if result is True:
                    self._labels_applied[heuristic_name] = (
                        self._labels_applied.get(heuristic_name, 0) + 1
                    )

            except Exception as e:
                _log_best_effort(
                    "warning",
                    f"Heuristic {heuristic_name} failed for {pool_id}: {e}",
                )
                labels[heuristic_name] = None

        # Persist labels (unless dry run)
        if self._dry_run:
            logger.info(f"DRY_RUN would label pool={pool_id} labels={labels}")
        else:
            await asyncio.to_thread(
                self._pipeline.update_pool_labels,
                pool_id,
                labels,
                evidence,
            )

        try:
            await self._write_scam_gate_evidence(pool)
        except Exception as e:
            self._errors += 1
            _log_best_effort(
                "warning",
                "Scam-gate evidence write failed for %s: %s",
                pool_id,
                e,
            )

    async def _evaluate_heuristic(
        self,
        name: str,
        pool: Dict[str, Any],
        params: Dict[str, Any],
    ) -> Tuple[Optional[bool], Dict[str, Any]]:
        """
        Evaluate a single heuristic.

        Returns (result, evidence) where:
        - result: True (triggered), False (not triggered), None (cannot evaluate)
        - evidence: Dict with values used in evaluation
        """
        if name == "supply_outside_pool":
            return await self._eval_supply_outside_pool(pool, params)
        elif name == "high_initial_liquidity":
            return await self._eval_high_initial_liquidity(pool, params)
        elif name == "same_block_coordination":
            # PHASE 2: Needs swap transaction data
            return None, {"deferred": "needs_swap_data"}
        elif name == "supply_drain":
            # PHASE 2: Needs swap transaction data
            return None, {"deferred": "needs_swap_data"}
        elif name == "post_inception_lp_add":
            # DEFERRED: Needs DEPOSIT capture
            return None, {"deferred": "needs_deposit_capture"}
        else:
            return None, {"error": f"unknown_heuristic_{name}"}

    # -----------------------------------------------------------------------
    # O(1) Heuristics (Phase 1)
    # -----------------------------------------------------------------------

    async def _eval_supply_outside_pool(
        self,
        pool: Dict[str, Any],
        params: Dict[str, Any],
    ) -> Tuple[Optional[bool], Dict[str, Any]]:
        """
        Check if majority of token supply is outside the pool.

        Calculation: init_coin_amount / total_token_supply
        If ratio < threshold, flag as suspicious (supply pre-distributed).
        """
        threshold = Decimal(str(params.get("threshold", 0.20)))

        token_mint_key = (
            "main_token_mint" if self._use_resolved_risk_mint else "base_mint"
        )
        token_mint, init_amount_raw, amount_source = self._get_supply_token_context(
            pool
        )

        if not init_amount_raw or not token_mint:
            return None, {"error": f"missing_init_coin_amount_or_{token_mint_key}"}

        # Get token supply from DB
        token_supply = await asyncio.to_thread(self._get_token_supply, token_mint)

        if not token_supply or token_supply == "0":
            return None, {"error": "missing_token_supply", token_mint_key: token_mint}

        try:
            init_amount = Decimal(str(init_amount_raw))
            total_supply = Decimal(token_supply)

            if total_supply <= 0:
                return None, {"error": "invalid_total_supply"}

            ratio = init_amount / total_supply
            triggered = ratio < threshold

            evidence = {
                "init_coin_amount": str(init_amount),
                "init_coin_amount_source": amount_source,
                "total_supply": str(total_supply),
                "ratio": float(ratio),
                "threshold": float(threshold),
                "token_mint": token_mint,
                "token_mint_source": token_mint_key,
            }

            return triggered, evidence

        except Exception as e:
            return None, {"error": f"calculation_error: {e}"}

    def _get_token_supply(self, mint: str) -> Optional[str]:
        """Get token supply from DB via DAL."""
        try:
            return self._pipeline.get_token_supply(mint)
        except Exception:
            return None

    async def _write_scam_gate_evidence(self, pool: Dict[str, Any]) -> None:
        """Write positive scam-gate detections into `pool_labels`."""
        if not self._scam_gate_settings.evidence_rules_enabled:
            return

        evaluation_inputs = await self._build_scam_gate_inputs(pool)
        detections = evaluate_pool_detections(
            evaluation_inputs, self._scam_gate_settings
        )
        if not detections:
            return

        for detection in detections:
            self._labels_applied[detection.label_type] = (
                self._labels_applied.get(detection.label_type, 0) + 1
            )

        if self._dry_run:
            _log_best_effort(
                "info",
                "DRY_RUN would upsert scam labels pool=%s labels=%s",
                pool["pool_id"],
                [detection.label_type for detection in detections],
            )
            self._scam_gate_observability.observe_evidence_detections(
                pool_id=pool["pool_id"],
                creator_wallet=(
                    str(pool.get("creator_wallet"))
                    if pool.get("creator_wallet") is not None
                    else None
                ),
                label_types=[detection.label_type for detection in detections],
            )
            return

        write_succeeded = await asyncio.to_thread(
            self._pipeline.upsert_pool_label_detections,
            pool["pool_id"],
            detections,
        )
        if not write_succeeded:
            _log_best_effort(
                "warning",
                "Skipping evidence observability for pool=%s: durable upsert returned False",
                pool["pool_id"],
            )
            return
        self._scam_gate_observability.observe_evidence_detections(
            pool_id=pool["pool_id"],
            creator_wallet=(
                str(pool.get("creator_wallet"))
                if pool.get("creator_wallet") is not None
                else None
            ),
            label_types=[detection.label_type for detection in detections],
        )

    async def _build_scam_gate_inputs(
        self, pool: Dict[str, Any]
    ) -> ScamGatePoolEvaluationInputs:
        """Collect the extra DB-backed facts needed by the shared scam evaluator."""
        creator_wallet = pool.get("creator_wallet")
        creator_is_blacklisted = False
        if self._scam_gate_settings.creator_blacklist_active and creator_wallet:
            creator_is_blacklisted = await asyncio.to_thread(
                self._pipeline.is_creator_blacklisted,
                str(creator_wallet),
                self._scam_gate_settings.active_blacklist_version,
            )

        total_supply: Any | None = None
        if self._scam_gate_settings.supply_outside_pool_enabled and (
            is_supply_outside_pool_applicable(pool.get("program_id"))
            and pool.get("main_token_mint")
        ):
            total_supply = await asyncio.to_thread(
                self._get_token_supply, str(pool["main_token_mint"])
            )

        same_slot_buys: list[SameSlotBuyObservation] = []
        open_slot = self._coerce_int(pool.get("open_slot"))
        if (
            self._scam_gate_settings.same_slot_rules_enabled
            and open_slot is not None
            and open_slot >= 0
        ):
            raw_same_slot_buys = await asyncio.to_thread(
                self._pipeline.get_same_slot_window_buys,
                pool["pool_id"],
                open_slot,
                self._scam_gate_settings.same_slot_window_slots,
                pool.get("main_token_side"),
            )
            same_slot_buys = self._normalize_same_slot_buys(raw_same_slot_buys)

        return ScamGatePoolEvaluationInputs(
            pool_id=pool["pool_id"],
            program_id=pool.get("program_id"),
            creator_wallet=str(creator_wallet) if creator_wallet else None,
            creator_is_blacklisted=creator_is_blacklisted,
            main_token_side=pool.get("main_token_side"),
            init_base_amount=pool.get("init_coin_amount"),
            init_quote_amount=pool.get("init_pc_amount"),
            total_supply=total_supply,
            same_slot_buys=same_slot_buys,
        )

    def _normalize_same_slot_buys(
        self, raw_buys: list[Dict[str, Any]]
    ) -> list[SameSlotBuyObservation]:
        """Normalize DAL rows into the typed shared same-slot shape."""
        observations: list[SameSlotBuyObservation] = []
        for row in raw_buys:
            volume_usd = row.get("volume_usd")
            if volume_usd is None:
                continue
            try:
                observations.append(
                    SameSlotBuyObservation(
                        trader_wallet=row.get("trader_wallet"),
                        volume_usd=Decimal(str(volume_usd)),
                    )
                )
            except Exception:
                continue
        return observations

    def _coerce_int(self, value: Any) -> int | None:
        """Parse integer-like DB values without raising."""
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    async def _eval_high_initial_liquidity(
        self,
        pool: Dict[str, Any],
        params: Dict[str, Any],
    ) -> Tuple[Optional[bool], Dict[str, Any]]:
        """
        Check if initial liquidity is abnormally high.

        High initial liquidity is inverse to genuine memecoin behavior:
        - Genuine creator: WANTS low liquidity (price moons easily)
        - Coordinated schemer: WANTS high liquidity (looks "safe", attracts bigger fish)
        """
        threshold_usd = Decimal(str(params.get("threshold_usd", 50000)))

        quote_mint, init_pc_amount, quote_decimals, amount_source = (
            self._get_settlement_context(pool)
        )

        if not init_pc_amount:
            return None, {"error": "missing_init_pc_amount"}
        if not quote_mint or quote_decimals is None:
            return None, {"error": "missing_quote_mint_or_decimals"}

        # Convert to USD
        try:
            init_pc_raw = int(init_pc_amount)
            decimals = int(quote_decimals)
            init_pc_ui = Decimal(init_pc_raw) / Decimal(10**decimals)

            # Get USD value based on quote token
            usd_value: Optional[Decimal] = None

            # Check if quote is a direct-USD stablecoin.
            if quote_mint in _LABELLER_DIRECT_USD_MINTS:
                usd_value = init_pc_ui
            elif quote_mint != WSOL_MINT_ADDRESS:
                # Only WSOL converts through the SOL/USD price.
                return None, {
                    "error": "unsupported_quote_mint",
                    "quote_mint": quote_mint,
                }
            elif self._price_oracle:
                # WSOL always has SOL_DECIMALS, whatever the pool row stores.
                init_pc_ui = Decimal(init_pc_raw) / Decimal(10**SOL_DECIMALS)
                # Live SOL/USD only; without it the value stays undetermined
                # (no display fallback).
                sol_usd = await self._price_oracle.get_best_effort_sol_usd()
                if sol_usd is not None:
                    usd_value = init_pc_ui * sol_usd
            else:
                # No oracle available, cannot determine USD value
                return None, {"error": "no_price_oracle", "quote_mint": quote_mint}

            if usd_value is None:
                return None, {
                    "error": "cannot_determine_usd_value",
                    "quote_mint": quote_mint,
                }

            triggered = usd_value > threshold_usd

            evidence = {
                "init_pc_amount_raw": str(init_pc_raw),
                "init_pc_amount_ui": float(init_pc_ui),
                "init_pc_amount_source": amount_source,
                "usd_value": float(usd_value),
                "threshold_usd": float(threshold_usd),
                "quote_mint": quote_mint,
            }

            return triggered, evidence

        except Exception as e:
            return None, {"error": f"calculation_error: {e}"}

    def _get_supply_token_context(
        self, pool: Dict[str, Any]
    ) -> tuple[Optional[str], Any, str]:
        """Return the tradable token mint plus the matching raw init amount."""

        if not self._use_resolved_risk_mint:
            return (
                pool.get("base_mint"),
                pool.get("init_coin_amount"),
                "init_coin_amount",
            )

        main_token_side = pool.get("main_token_side")
        if main_token_side == "token2":
            return (
                pool.get("main_token_mint"),
                pool.get("init_pc_amount"),
                "init_pc_amount",
            )
        if main_token_side == "token1":
            return (
                pool.get("main_token_mint"),
                pool.get("init_coin_amount"),
                "init_coin_amount",
            )
        return pool.get("main_token_mint"), None, "unknown"

    def _get_settlement_context(
        self, pool: Dict[str, Any]
    ) -> tuple[Optional[str], Any, Optional[int], str]:
        """Return the settlement mint plus raw amount/decimals for liquidity heuristics."""

        if not self._use_resolved_risk_mint:
            return (
                pool.get("quote_mint"),
                pool.get("init_pc_amount"),
                pool.get("quote_decimals"),
                "init_pc_amount",
            )

        settlement_mint = pool.get("settlement_mint")
        settlement_side = pool.get("settlement_side")
        if settlement_side == "token2":
            return (
                settlement_mint,
                pool.get("init_pc_amount"),
                int(
                    pool.get("quote_decimals")
                    or _LABELLER_SETTLEMENT_DECIMALS.get(str(settlement_mint), 0)
                ),
                "init_pc_amount",
            )
        if settlement_side == "token1":
            decimals = _LABELLER_SETTLEMENT_DECIMALS.get(str(settlement_mint))
            return (
                settlement_mint,
                pool.get("init_coin_amount"),
                decimals,
                "init_coin_amount",
            )
        return settlement_mint, None, None, "unknown"

    def get_metrics(self) -> Dict[str, Any]:
        """Get current metrics for monitoring."""
        return {
            "pools_evaluated": self._pools_evaluated,
            "labels_applied": dict(self._labels_applied),
            "errors": self._errors,
            "enabled": self._enabled,
            "dry_run": self._dry_run,
        }
