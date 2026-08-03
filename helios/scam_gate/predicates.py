"""Shared scam-gate rule definitions for serving and async evidence writers."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Sequence

from helios.constants import (
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
)

PREDICATE_VERSION = "scam_gate_predicates_v1"

LABEL_BLACKLISTED_CREATOR = "scam:blacklisted_creator"
LABEL_SUPPLY_OUTSIDE_POOL = "scam:supply_outside_pool"
LABEL_SAME_SLOT_WHALE = "scam:same_slot_whale"
LABEL_SAME_SLOT_COORDINATED = "scam:same_slot_coordinated"

DEFAULT_SUPPLY_HARD_BLOCK_RATIO = Decimal("0.10")
DEFAULT_SUPPLY_EVIDENCE_RATIO = Decimal("0.20")
DEFAULT_SAME_SLOT_WINDOW_SLOTS = 2
DEFAULT_SAME_SLOT_WHALE_USD = Decimal("10000")
DEFAULT_SAME_SLOT_COORDINATED_MIN_WALLETS = 3
DEFAULT_SAME_SLOT_COORDINATED_TOTAL_USD = Decimal("3000")
DEFAULT_SAME_SLOT_COORDINATED_EPSILON = Decimal("0.05")

_RAYDIUM_PROGRAMS = (
    RAYDIUM_V4_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
)


@dataclass(frozen=True)
class ScamGateSettings:
    """Normalized Workstream C config shared by serving and audit paths."""

    serving_enabled: bool
    creator_blacklist_enabled: bool
    supply_outside_pool_enabled: bool
    same_slot_whale_enabled: bool
    same_slot_coordinated_enabled: bool
    active_blacklist_version: str
    supply_hard_block_ratio: Decimal
    supply_evidence_ratio: Decimal
    same_slot_window_slots: int
    same_slot_whale_usd: Decimal
    same_slot_coordinated_min_wallets: int
    same_slot_coordinated_total_usd: Decimal
    same_slot_coordinated_epsilon: Decimal
    predicate_version: str = PREDICATE_VERSION

    @property
    def creator_blacklist_active(self) -> bool:
        """Whether the creator-blacklist rule has a usable version source."""
        return self.creator_blacklist_enabled and bool(self.active_blacklist_version)

    @property
    def same_slot_rules_enabled(self) -> bool:
        """Whether either same-slot live rule is active."""
        return self.same_slot_whale_enabled or self.same_slot_coordinated_enabled

    @property
    def serving_rules_enabled(self) -> bool:
        """Whether the inline candidate gate should inject Workstream C filters."""
        return self.serving_enabled and (
            self.creator_blacklist_active
            or self.supply_outside_pool_enabled
            or self.same_slot_rules_enabled
        )

    @property
    def evidence_rules_enabled(self) -> bool:
        """Whether the async evidence writer has any active scam-gate rules."""
        return (
            self.creator_blacklist_active
            or self.supply_outside_pool_enabled
            or self.same_slot_rules_enabled
        )


@dataclass(frozen=True)
class SameSlotBuyObservation:
    """Python-side same-slot buy observation used by the shared evaluator."""

    trader_wallet: str | None
    volume_usd: Decimal


@dataclass(frozen=True)
class ScamGatePoolEvaluationInputs:
    """Pool-level facts needed by the shared Python evaluator."""

    pool_id: str
    program_id: str | None
    creator_wallet: str | None
    creator_is_blacklisted: bool
    main_token_side: str | None
    init_base_amount: Any
    init_quote_amount: Any
    total_supply: Any | None
    same_slot_buys: Sequence[SameSlotBuyObservation]


@dataclass(frozen=True)
class ScamGateDetection:
    """Positive detection emitted to `pool_labels` and/or hard-block serving."""

    label_type: str
    hard_block: bool
    meta: dict[str, Any]


@dataclass(frozen=True)
class FrontierScamGateSql:
    """SQL fragments injected into the frontier candidate query."""

    ctes: tuple[str, ...]
    joins: tuple[str, ...]
    where_clauses: tuple[str, ...]
    params: tuple[Any, ...]
    hard_block_rules: tuple["FrontierScamGateRuleSql", ...] = ()


@dataclass(frozen=True)
class FrontierScamGateRuleSql:
    """Named hard-block clause used by serving and observability surfaces."""

    label_type: str
    alias: str
    sql: str


def get_main_token_buy_output_token(main_token_side: str | None) -> str | None:
    """Return the parser-side output leg for a canonical buy of the main token."""
    if main_token_side == "token1":
        return "base"
    if main_token_side == "token2":
        return "quote"
    return None


def build_scam_gate_settings(config: Any) -> ScamGateSettings:
    """Build a normalized settings snapshot from `AppConfig`-like input."""
    hard_block_ratio = _read_decimal(
        config, "SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO", DEFAULT_SUPPLY_HARD_BLOCK_RATIO
    )
    evidence_ratio = _read_decimal(
        config, "SCAM_GATE_SUPPLY_EVIDENCE_RATIO", DEFAULT_SUPPLY_EVIDENCE_RATIO
    )
    if evidence_ratio < hard_block_ratio:
        evidence_ratio = hard_block_ratio

    same_slot_window_slots = max(
        0,
        _read_int(
            config, "SCAM_GATE_SAME_SLOT_WINDOW_SLOTS", DEFAULT_SAME_SLOT_WINDOW_SLOTS
        ),
    )
    same_slot_whale_usd = _read_decimal(
        config, "SCAM_GATE_SAME_SLOT_WHALE_USD", DEFAULT_SAME_SLOT_WHALE_USD
    )
    same_slot_coordinated_min_wallets = max(
        1,
        _read_int(
            config,
            "SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS",
            DEFAULT_SAME_SLOT_COORDINATED_MIN_WALLETS,
        ),
    )
    same_slot_coordinated_total_usd = _read_decimal(
        config,
        "SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD",
        DEFAULT_SAME_SLOT_COORDINATED_TOTAL_USD,
    )
    same_slot_coordinated_epsilon = _read_decimal(
        config,
        "SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON",
        DEFAULT_SAME_SLOT_COORDINATED_EPSILON,
    )
    if same_slot_coordinated_epsilon < Decimal("0"):
        same_slot_coordinated_epsilon = Decimal("0")
    if same_slot_coordinated_epsilon > Decimal("1"):
        same_slot_coordinated_epsilon = Decimal("1")

    return ScamGateSettings(
        serving_enabled=_read_bool(config, "SCAM_GATE_ENABLED", False),
        creator_blacklist_enabled=_read_bool(
            config, "SCAM_GATE_ENABLE_BLACKLIST_CREATOR", True
        ),
        supply_outside_pool_enabled=_read_bool(
            config, "SCAM_GATE_ENABLE_SUPPLY_OUTSIDE_POOL", True
        ),
        same_slot_whale_enabled=_read_bool(
            config, "SCAM_GATE_ENABLE_SAME_SLOT_WHALE", True
        ),
        same_slot_coordinated_enabled=_read_bool(
            config, "SCAM_GATE_ENABLE_SAME_SLOT_COORDINATED", True
        ),
        active_blacklist_version=_read_str(
            config, "SCAM_GATE_ACTIVE_BLACKLIST_VERSION", ""
        ),
        supply_hard_block_ratio=hard_block_ratio,
        supply_evidence_ratio=evidence_ratio,
        same_slot_window_slots=same_slot_window_slots,
        same_slot_whale_usd=same_slot_whale_usd,
        same_slot_coordinated_min_wallets=same_slot_coordinated_min_wallets,
        same_slot_coordinated_total_usd=same_slot_coordinated_total_usd,
        same_slot_coordinated_epsilon=same_slot_coordinated_epsilon,
    )


def build_frontier_scam_gate_sql(settings: ScamGateSettings) -> FrontierScamGateSql:
    """Build the SQL fragments for inline frontier scam-gate enforcement."""
    if not settings.serving_rules_enabled:
        return FrontierScamGateSql(
            ctes=(),
            joins=(),
            where_clauses=(),
            params=(),
            hard_block_rules=(),
        )

    ctes = [
        """
        earliest_discovery AS (
            SELECT
                discovery.pool_id,
                discovery.discovery_slot,
                discovery.creator_wallet,
                discovery.init_base_amount,
                discovery.init_quote_amount
            FROM (
                SELECT
                    pdl.pool_id,
                    pdl.discovery_slot,
                    pdl.creator_wallet,
                    pdl.init_base_amount,
                    pdl.init_quote_amount,
                    ROW_NUMBER() OVER (
                        PARTITION BY pdl.pool_id
                        ORDER BY pdl.discovered_at ASC
                    ) AS discovery_rank
                FROM pool_discovery_log AS pdl
                JOIN base_eligible_pools AS bep
                    ON bep.pool_address = pdl.pool_id
            ) AS discovery
            WHERE discovery.discovery_rank = 1
        )
        """.strip()
    ]
    joins = [
        "LEFT JOIN earliest_discovery AS discovery ON discovery.pool_id = bep.pool_address"
    ]
    params: list[Any] = []
    hard_block_rules: list[FrontierScamGateRuleSql] = []

    if settings.same_slot_rules_enabled:
        ctes.append(
            """
            same_slot_buy_rows AS (
                SELECT
                    st.pool_id,
                    st.trader_wallet,
                    COALESCE(st.volume_usd, 0)::numeric AS volume_usd
                FROM earliest_discovery AS discovery
                JOIN base_eligible_pools AS bep
                    ON bep.pool_address = discovery.pool_id
                JOIN swap_transactions AS st
                    ON st.pool_id = discovery.pool_id
                WHERE st.volume_usd IS NOT NULL
                  AND (
                      (bep.main_token_side = 'token1' AND st.output_token = 'base')
                      OR (bep.main_token_side = 'token2' AND st.output_token = 'quote')
                  )
                  AND st.slot BETWEEN discovery.discovery_slot
                                  AND discovery.discovery_slot + %s
            )
            """.strip()
        )
        params.append(settings.same_slot_window_slots)

        if settings.same_slot_whale_enabled:
            ctes.append(
                """
                same_slot_raw_stats AS (
                    SELECT
                        pool_id,
                        MAX(volume_usd) AS max_single_buy_usd
                    FROM same_slot_buy_rows
                    GROUP BY pool_id
                )
                """.strip()
            )

        if settings.same_slot_coordinated_enabled:
            ctes.extend(
                [
                    """
                    same_slot_wallet_buys AS (
                        SELECT
                            pool_id,
                            trader_wallet,
                            SUM(volume_usd) AS wallet_volume_usd
                        FROM same_slot_buy_rows
                        WHERE trader_wallet IS NOT NULL
                        GROUP BY pool_id, trader_wallet
                    )
                    """.strip(),
                    """
                    same_slot_ranked_wallet_buys AS (
                        SELECT
                            pool_id,
                            trader_wallet,
                            wallet_volume_usd,
                            ROW_NUMBER() OVER (
                                PARTITION BY pool_id
                                ORDER BY wallet_volume_usd DESC, trader_wallet
                            ) AS volume_rank
                        FROM same_slot_wallet_buys
                    )
                    """.strip(),
                    """
                    same_slot_wallet_stats AS (
                        SELECT
                            pool_id,
                            COUNT(*) AS distinct_wallets,
                            COUNT(*) FILTER (WHERE volume_rank <= %s) AS top_wallet_rows,
                            SUM(
                                CASE
                                    WHEN volume_rank <= %s THEN wallet_volume_usd
                                    ELSE 0
                                END
                            ) AS top_wallet_total_usd,
                            MIN(
                                CASE
                                    WHEN volume_rank <= %s THEN wallet_volume_usd
                                    ELSE NULL
                                END
                            ) AS top_wallet_min_usd,
                            MAX(
                                CASE
                                    WHEN volume_rank <= %s THEN wallet_volume_usd
                                    ELSE NULL
                                END
                            ) AS top_wallet_max_usd
                        FROM same_slot_ranked_wallet_buys
                        GROUP BY pool_id
                    )
                    """.strip(),
                ]
            )
            params.extend(
                [
                    settings.same_slot_coordinated_min_wallets,
                    settings.same_slot_coordinated_min_wallets,
                    settings.same_slot_coordinated_min_wallets,
                    settings.same_slot_coordinated_min_wallets,
                ]
            )

        if settings.same_slot_whale_enabled and settings.same_slot_coordinated_enabled:
            ctes.append(
                """
                same_slot_window_stats AS (
                    SELECT
                        raw.pool_id,
                        raw.max_single_buy_usd,
                        wallet.distinct_wallets,
                        wallet.top_wallet_rows,
                        wallet.top_wallet_total_usd,
                        wallet.top_wallet_min_usd,
                        wallet.top_wallet_max_usd
                    FROM same_slot_raw_stats AS raw
                    LEFT JOIN same_slot_wallet_stats AS wallet
                        ON wallet.pool_id = raw.pool_id
                )
                """.strip()
            )
        elif settings.same_slot_whale_enabled:
            ctes.append(
                """
                same_slot_window_stats AS (
                    SELECT
                        raw.pool_id,
                        raw.max_single_buy_usd
                    FROM same_slot_raw_stats AS raw
                )
                """.strip()
            )
        else:
            ctes.append(
                """
                same_slot_window_stats AS (
                    SELECT
                        wallet.pool_id,
                        wallet.distinct_wallets,
                        wallet.top_wallet_rows,
                        wallet.top_wallet_total_usd,
                        wallet.top_wallet_min_usd,
                        wallet.top_wallet_max_usd
                    FROM same_slot_wallet_stats AS wallet
                )
                """.strip()
            )
        joins.append(
            "LEFT JOIN same_slot_window_stats AS same_slot ON same_slot.pool_id = bep.pool_address"
        )

    if settings.supply_outside_pool_enabled:
        joins.append(
            "LEFT JOIN tokens AS main_token ON main_token.address = bep.main_token_mint"
        )
        hard_block_rules.append(
            FrontierScamGateRuleSql(
                label_type=LABEL_SUPPLY_OUTSIDE_POOL,
                alias="supply_outside_pool_hit",
                sql="""
                COALESCE(
                    (
                        bep.program_id IN (%s, %s)
                        AND (
                            CASE
                                WHEN bep.main_token_side = 'token1'
                                    THEN discovery.init_base_amount::numeric
                                WHEN bep.main_token_side = 'token2'
                                    THEN discovery.init_quote_amount::numeric
                                ELSE NULL
                            END
                        ) / NULLIF(
                            CASE
                                WHEN BTRIM(COALESCE(main_token.supply, '')) ~ '^[0-9]+$'
                                    THEN BTRIM(main_token.supply)::numeric
                                ELSE NULL
                            END,
                            0
                        ) < %s
                    ),
                    FALSE
                )
                """.strip(),
            )
        )
        params.extend(
            [
                _RAYDIUM_PROGRAMS[0],
                _RAYDIUM_PROGRAMS[1],
                settings.supply_hard_block_ratio,
            ]
        )

    if settings.creator_blacklist_active:
        hard_block_rules.append(
            FrontierScamGateRuleSql(
                label_type=LABEL_BLACKLISTED_CREATOR,
                alias="creator_blacklist_hit",
                sql="""
                COALESCE(
                    EXISTS (
                        SELECT 1
                        FROM scam_blacklist AS sb
                        WHERE sb.wallet_address = discovery.creator_wallet
                          AND sb.blacklist_version = %s
                    ),
                    FALSE
                )
                """.strip(),
            )
        )
        params.append(settings.active_blacklist_version)

    if settings.same_slot_whale_enabled:
        hard_block_rules.append(
            FrontierScamGateRuleSql(
                label_type=LABEL_SAME_SLOT_WHALE,
                alias="same_slot_whale_hit",
                sql="COALESCE(same_slot.max_single_buy_usd >= %s, FALSE)",
            )
        )
        params.append(settings.same_slot_whale_usd)

    if settings.same_slot_coordinated_enabled:
        hard_block_rules.append(
            FrontierScamGateRuleSql(
                label_type=LABEL_SAME_SLOT_COORDINATED,
                alias="same_slot_coordinated_hit",
                sql="""
                COALESCE(
                    (
                        same_slot.top_wallet_rows >= %s
                        AND same_slot.distinct_wallets >= %s
                        AND same_slot.top_wallet_total_usd >= %s
                        AND same_slot.top_wallet_min_usd IS NOT NULL
                        AND same_slot.top_wallet_max_usd IS NOT NULL
                        AND same_slot.top_wallet_min_usd
                            >= same_slot.top_wallet_max_usd * %s
                    ),
                    FALSE
                )
                """.strip(),
            )
        )
        params.extend(
            [
                settings.same_slot_coordinated_min_wallets,
                settings.same_slot_coordinated_min_wallets,
                settings.same_slot_coordinated_total_usd,
                Decimal("1") - settings.same_slot_coordinated_epsilon,
            ]
        )

    if not hard_block_rules:
        return FrontierScamGateSql(
            ctes=(),
            joins=(),
            where_clauses=(),
            params=(),
            hard_block_rules=(),
        )

    return FrontierScamGateSql(
        ctes=tuple(ctes),
        joins=tuple(joins),
        where_clauses=(f"NOT ({' OR '.join(rule.sql for rule in hard_block_rules)})",),
        params=tuple(params),
        hard_block_rules=tuple(hard_block_rules),
    )


def evaluate_pool_detections(
    inputs: ScamGatePoolEvaluationInputs, settings: ScamGateSettings
) -> list[ScamGateDetection]:
    """Evaluate all active Workstream C rules for one pool in Python."""
    detections: list[ScamGateDetection] = []
    if not settings.evidence_rules_enabled:
        return detections

    creator_detection = evaluate_blacklisted_creator(
        creator_wallet=inputs.creator_wallet,
        creator_is_blacklisted=inputs.creator_is_blacklisted,
        settings=settings,
    )
    if creator_detection is not None:
        detections.append(creator_detection)

    supply_detection = evaluate_supply_outside_pool(
        program_id=inputs.program_id,
        main_token_side=inputs.main_token_side,
        init_base_amount=inputs.init_base_amount,
        init_quote_amount=inputs.init_quote_amount,
        total_supply=inputs.total_supply,
        settings=settings,
    )
    if supply_detection is not None:
        detections.append(supply_detection)

    detections.extend(evaluate_same_slot(inputs.same_slot_buys, settings))
    return detections


def evaluate_blacklisted_creator(
    *,
    creator_wallet: str | None,
    creator_is_blacklisted: bool,
    settings: ScamGateSettings,
) -> ScamGateDetection | None:
    """Evaluate the blacklisted-creator hard block."""
    if not settings.creator_blacklist_active:
        return None
    if not creator_wallet or not creator_is_blacklisted:
        return None

    return ScamGateDetection(
        label_type=LABEL_BLACKLISTED_CREATOR,
        hard_block=True,
        meta={
            "predicate_version": settings.predicate_version,
            "blacklist_version": settings.active_blacklist_version,
            "creator_wallet": creator_wallet,
            "hard_block": True,
        },
    )


def evaluate_supply_outside_pool(
    *,
    program_id: str | None,
    main_token_side: str | None,
    init_base_amount: Any,
    init_quote_amount: Any,
    total_supply: Any | None,
    settings: ScamGateSettings,
) -> ScamGateDetection | None:
    """Evaluate the venue-specific supply-outside-pool rule family."""
    if not settings.supply_outside_pool_enabled:
        return None
    if not is_supply_outside_pool_applicable(program_id):
        return None

    init_amount = _get_main_token_init_amount(
        main_token_side=main_token_side,
        init_base_amount=init_base_amount,
        init_quote_amount=init_quote_amount,
    )
    total_supply_dec = _coerce_decimal(total_supply)
    if init_amount is None or total_supply_dec is None or total_supply_dec <= 0:
        return None

    ratio = init_amount / total_supply_dec
    if ratio < settings.supply_hard_block_ratio:
        detection_band = "hard_block"
        hard_block = True
    elif ratio < settings.supply_evidence_ratio:
        detection_band = "evidence_only"
        hard_block = False
    else:
        return None

    return ScamGateDetection(
        label_type=LABEL_SUPPLY_OUTSIDE_POOL,
        hard_block=hard_block,
        meta={
            "predicate_version": settings.predicate_version,
            "program_id": program_id,
            "main_token_side": main_token_side,
            "ratio": str(ratio),
            "init_amount_raw": str(init_amount),
            "total_supply": str(total_supply_dec),
            "hard_block_threshold": str(settings.supply_hard_block_ratio),
            "evidence_threshold": str(settings.supply_evidence_ratio),
            "detection_band": detection_band,
            "hard_block": hard_block,
        },
    )


def evaluate_same_slot(
    buys: Sequence[SameSlotBuyObservation],
    settings: ScamGateSettings,
) -> list[ScamGateDetection]:
    """Evaluate the same-slot whale and coordinated live rule family."""
    if not settings.same_slot_rules_enabled:
        return []

    normalized_buys = [buy for buy in buys if buy.volume_usd > 0]
    if not normalized_buys:
        return []

    detections: list[ScamGateDetection] = []

    if settings.same_slot_whale_enabled:
        max_buy_volume = max(buy.volume_usd for buy in normalized_buys)
        if max_buy_volume >= settings.same_slot_whale_usd:
            detections.append(
                ScamGateDetection(
                    label_type=LABEL_SAME_SLOT_WHALE,
                    hard_block=True,
                    meta={
                        "predicate_version": settings.predicate_version,
                        "max_single_buy_usd": str(max_buy_volume),
                        "threshold_usd": str(settings.same_slot_whale_usd),
                        "window_slots": settings.same_slot_window_slots,
                        "hard_block": True,
                    },
                )
            )

    if settings.same_slot_coordinated_enabled:
        wallet_totals: dict[str, Decimal] = {}
        for buy in normalized_buys:
            if not buy.trader_wallet:
                continue
            wallet_totals[buy.trader_wallet] = (
                wallet_totals.get(buy.trader_wallet, Decimal("0")) + buy.volume_usd
            )

        if len(wallet_totals) >= settings.same_slot_coordinated_min_wallets:
            top_wallet_volumes = sorted(wallet_totals.values(), reverse=True)[
                : settings.same_slot_coordinated_min_wallets
            ]
            top_wallet_total = sum(top_wallet_volumes, Decimal("0"))
            top_wallet_min = min(top_wallet_volumes)
            top_wallet_max = max(top_wallet_volumes)
            min_allowed = top_wallet_max * (
                Decimal("1") - settings.same_slot_coordinated_epsilon
            )

            if (
                len(top_wallet_volumes) >= settings.same_slot_coordinated_min_wallets
                and top_wallet_total >= settings.same_slot_coordinated_total_usd
                and top_wallet_min >= min_allowed
            ):
                detections.append(
                    ScamGateDetection(
                        label_type=LABEL_SAME_SLOT_COORDINATED,
                        hard_block=True,
                        meta={
                            "predicate_version": settings.predicate_version,
                            "distinct_wallets": len(wallet_totals),
                            "top_wallet_rows": len(top_wallet_volumes),
                            "top_wallet_total_usd": str(top_wallet_total),
                            "top_wallet_min_usd": str(top_wallet_min),
                            "top_wallet_max_usd": str(top_wallet_max),
                            "threshold_total_usd": str(
                                settings.same_slot_coordinated_total_usd
                            ),
                            "min_wallets": settings.same_slot_coordinated_min_wallets,
                            "equality_floor_multiplier": str(
                                Decimal("1") - settings.same_slot_coordinated_epsilon
                            ),
                            "window_slots": settings.same_slot_window_slots,
                            "hard_block": True,
                        },
                    )
                )

    return detections


def is_supply_outside_pool_applicable(program_id: str | None) -> bool:
    """Whether supply-outside-pool applies to the current venue."""
    if not program_id:
        return False
    return program_id in _RAYDIUM_PROGRAMS


def _get_main_token_init_amount(
    *,
    main_token_side: str | None,
    init_base_amount: Any,
    init_quote_amount: Any,
) -> Decimal | None:
    if main_token_side == "token1":
        return _coerce_decimal(init_base_amount)
    if main_token_side == "token2":
        return _coerce_decimal(init_quote_amount)
    return None


def _coerce_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _read_bool(config: Any, name: str, default: bool) -> bool:
    value = getattr(config, name, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def _read_decimal(config: Any, name: str, default: Decimal) -> Decimal:
    value = getattr(config, name, default)
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return default


def _read_int(config: Any, name: str, default: int) -> int:
    value = getattr(config, name, default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _read_str(config: Any, name: str, default: str) -> str:
    value = getattr(config, name, default)
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return str(value)
