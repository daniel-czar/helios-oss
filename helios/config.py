# helios/config.py
"""Application configuration loaded from environment variables.

This module handles TRUE configuration - values that change between environments
or that users need to tune. Fixed domain constants are imported from constants.py.
"""

import os
import json
import re
import decimal
import logging
from decimal import Decimal
from pathlib import Path
from typing import List, Dict, Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from dotenv import load_dotenv

# Import only the constants we actually use (config defaults, not blockchain facts)
from helios.constants import (
    ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT,
    EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP,
    EXIT_WINDOW_MINUTES,
    JUPITER_PERMANENT_PROGRAM_ERRORS,
    JUPITER_SLIPPAGE_ERROR_CODES,
    JUPITER_V1_BASE_URL,
    LOG_LEVEL_DEFAULT,
    MAX_SLIPPAGE_BPS,
    METRICS_HTTP_HOST,
    METRICS_HTTP_PORT,
    ORCA_WHIRLPOOL_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    QUICKNODE_JUP_BASE_URL,
    QUOTE_TOKEN_ADDRESSES_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    SLIPPAGE_RETRY_CEILING_BPS,
    SLIPPAGE_RETRY_ENABLED,
    SLIPPAGE_RETRY_MAX_ATTEMPTS,
    SLIPPAGE_RETRY_STEP_BPS,
    STOP_LOSS_PCT,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)

# Load .env file if it exists
load_dotenv()

# Configure logger for config validation messages
config_logger = logging.getLogger("helios.config")
config_logger.setLevel(logging.INFO)

# Regex for validating Solana addresses
SOLANA_ADDRESS_PATTERN = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
STABLE_SHARE_SUM_TOLERANCE = Decimal("0.000001")


def get_bool_env_value(key: str, default: bool) -> bool:
    """Get a boolean environment variable with the shared AppConfig parser."""
    raw_value = os.getenv(key)
    if raw_value is None:
        return default

    normalized = raw_value.lower()
    if normalized in ["true", "1", "yes", "on"]:
        return True
    if normalized in ["false", "0", "no", "off"]:
        return False

    config_logger.warning(
        f"Invalid boolean value '{normalized}' for env var '{key}'. "
        f"Using default: {default}"
    )
    return default


def _with_api_key_query(url: str, api_key: str) -> str:
    """Append an API key query parameter when it is not already present."""
    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query))
    if "api-key" not in query and api_key:
        query["api-key"] = api_key
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            urlencode(query),
            parsed.fragment,
        )
    )


def _rpc_endpoint_identity(url: str) -> tuple[str, str, str]:
    """Return a query-agnostic endpoint identity for deduplication."""
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path.rstrip("/"),
        )
    return ("", "", url.strip())


def _derive_raw_solana_rpc_endpoints(
    *,
    configured_endpoints: list[str],
    helius_rpc_url: str,
    helius_api_key: str | None,
    pipeline_provider: str,
) -> list[str]:
    """Return the ordered raw-RPC endpoint list for AsyncClient consumers."""
    ordered_candidates = list(configured_endpoints)
    normalized_api_key = str(helius_api_key or "").strip()
    normalized_helius_rpc_url = str(helius_rpc_url or "").strip()
    if (
        pipeline_provider == "helius"
        and normalized_api_key
        and normalized_helius_rpc_url
    ):
        ordered_candidates = [
            _with_api_key_query(normalized_helius_rpc_url, normalized_api_key),
            *ordered_candidates,
        ]

    deduped: list[str] = []
    seen_identities: set[tuple[str, str, str]] = set()
    for endpoint in ordered_candidates:
        normalized_endpoint = str(endpoint).strip()
        if not normalized_endpoint:
            continue
        identity = _rpc_endpoint_identity(normalized_endpoint)
        if identity in seen_identities:
            continue
        seen_identities.add(identity)
        deduped.append(normalized_endpoint)
    return deduped


class AppConfig:
    """Centralized configuration management for Helios trading system."""

    COINGECKO_API_KEY: str | None
    COINGECKO_API_BASE_URL: str
    DUNE_API_KEY: str | None
    WORKER_ID: str | None
    PREDICTION_WORKER_BACKOFF_ENABLED: bool
    PREDICTION_WORKER_BACKOFF_BASE_SECONDS: int
    PREDICTION_WORKER_BACKOFF_CAP_SECONDS: int
    PREDICTION_WORKER_CB_ENABLED: bool
    PREDICTION_WORKER_CB_FAIL_THRESHOLD: int
    PREDICTION_EXCLUDED_PROGRAM_IDS: List[str]
    TOKEN_AGE_THRESHOLD_DAYS: int
    MAX_TOKEN_AGE_FETCH_PAGES: int
    TOKEN_AGE_MAX_CONCURRENT_REQUESTS: int
    TOKEN_AGE_EXPECTED_MINT_POSITION: int
    TOKEN_AGE_SUSPICIOUS_MINT_POSITION: int
    TOKEN_AGE_TTL_FRESH_SECONDS: int
    TOKEN_AGE_TTL_UNKNOWN_SECONDS: int
    TOKEN_AGE_TTL_FRESH_UNVERIFIED_SECONDS: int
    TOKEN_AGE_GATING_ENABLED: bool
    POOL_ROLE_DUAL_WRITE_ENABLED: bool
    SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT: bool
    TOKEN_AGE_USE_RESOLVED_RISK_MINT: bool
    METRICS_ENABLED: bool
    METRICS_HTTP_HOST: str
    METRICS_HTTP_PORT: int
    TRADING_METRICS_HTTP_PORT: int | None
    PREDICTION_METRICS_HTTP_PORT: int | None
    RPC_METRICS_HTTP_PORT: int | None
    VOLUME_GETTX_CONCURRENCY: int
    SHARED_GETTRANSACTION_CONCURRENCY: int
    SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS: int
    SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES: int
    SIDE_COLLECTOR_SYNC_CONCURRENCY: int
    SIDE_COLLECTOR_SYNC_ADD_CAP: int
    SIDE_COLLECTOR_SYNC_REMOVE_CAP: int
    ENABLE_WS_SIDE_COLLECTOR_SHARDING: bool
    WS_SIDE_COLLECTOR_SHARD_COUNT: int
    WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD: int
    ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK: bool
    ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS: int
    ENHANCED_DISCOVERY_STALE_EVENT_SECONDS: int
    ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS: int
    ENHANCED_DISCOVERY_MAX_QUEUE_SIZE: int
    ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS: int
    CREATOR_FUNDING_RUNNER_ENABLED: bool
    CREATOR_FUNDING_ACTION_ENABLED: bool
    CREATOR_FUNDING_PREDICTION_GUARD_ENABLED: bool
    CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION: str
    CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH: str
    CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION: str
    CREATOR_FUNDING_PROBE_CONTRACT_VERSION: str
    CREATOR_FUNDING_POLICY_CONTRACT_VERSION: str
    CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION: str
    CREATOR_FUNDING_PROGRAM_ALLOWLIST: List[str]
    CREATOR_FUNDING_POLL_INTERVAL_SECONDS: int
    CREATOR_FUNDING_JOB_BATCH_SIZE: int
    CREATOR_FUNDING_MAX_CONCURRENCY: int
    CREATOR_FUNDING_TRANSFER_BACKEND: str
    CREATOR_FUNDING_WALLET_API_RPS: Decimal
    CREATOR_FUNDING_MAX_HOPS: int
    CREATOR_FUNDING_MAX_WALLETS_PER_PROBE: int
    CREATOR_FUNDING_MAX_EDGES_PER_WALLET: int
    CREATOR_FUNDING_MAX_TRANSFER_PAGES: int
    CREATOR_FUNDING_TRANSFER_PAGE_SIZE: int
    CREATOR_FUNDING_MIN_LAMPORTS: int
    CREATOR_FUNDING_PRE_LAUNCH_LOOKBACK_SECONDS: int
    CREATOR_FUNDING_TRIGGER_MIN_INIT_SOL_LAMPORTS: int
    CREATOR_FUNDING_JOB_LOCK_TTL_SECONDS: int
    CREATOR_FUNDING_EMIT_POOL_LABEL_MIRROR: bool

    def __init__(self):
        """Initialize configuration from environment variables."""

        # =====================================================================
        # CRITICAL INFRASTRUCTURE (Required)
        # =====================================================================
        self.DATABASE_URL = self._get_critical_env("DATABASE_URL")  # Critical

        # Provider selection for pipeline (solscan|helius). Default is now Helius-based RPC pipeline.
        # Pipeline provider for RPC data (helius, quicknode, etc.) - Solscan no longer supported
        self.PIPELINE_PROVIDER = (
            os.getenv("PIPELINE_PROVIDER", "helius").strip().lower()
        )

        # =====================================================================
        # WALLET & KEYS
        # =====================================================================
        self.TRADING_WALLET_PRIVATE_KEY = os.getenv(
            "TRADING_WALLET_PRIVATE_KEY"
        )  # Optional

        # =====================================================================
        # EXTERNAL API KEYS (Optional)
        # =====================================================================
        # Only Jupiter remains as external dependency for trading
        self.JUPITER_API_KEY = os.getenv("JUPITER_API_KEY", "")
        self.COINGECKO_API_KEY = os.getenv("COINGECKO_API_KEY")
        self.DUNE_API_KEY = os.getenv("DUNE_API_KEY")
        self.COINGECKO_API_BASE_URL = (
            os.getenv(
                "COINGECKO_API_BASE_URL", "https://api.coingecko.com/api/v3"
            ).strip()
            or "https://api.coingecko.com/api/v3"
        )

        # Helius (optional unless PIPELINE_PROVIDER=helius)
        self.HELIUS_API_KEY = os.getenv("HELIUS_API_KEY")
        self.HELIUS_RPC_URL = os.getenv(
            "HELIUS_RPC_URL", "https://mainnet.helius-rpc.com"
        )
        # Helius URLs (hardcoded - not secrets, same across environments)
        self.HELIUS_WSS_URL = os.getenv(
            "HELIUS_WSS_URL", "wss://mainnet.helius-rpc.com"
        )  # WebSocket endpoint
        # Enhanced API base. `api.helius.xyz` is deprecated; use the mainnet enhanced domain.
        self.HELIUS_ENHANCED_API_BASE = os.getenv(
            "HELIUS_ENHANCED_API_BASE",
            "https://api-mainnet.helius-rpc.com/v0",
        )

        # RPC Pool Discovery (Helius) — feature flags and thresholds
        # Enable discovery machinery when using the Helius-backed pipeline.
        self.POOL_DISCOVERY_ENABLE = self.PIPELINE_PROVIDER == "helius"
        # Auto-insert discovered pools into monitoring (set to False for debugging only)
        self.POOL_DISCOVERY_AUTO_INSERT = True

        # Per-AMM discovery enable flags (legacy/basic path).
        # The steady-state posture prefers the enhanced log-based collector for
        # PumpSwap, Raydium V4, and Raydium CPMM. Keep the basic path opt-in so
        # the default posture cannot create duplicate subscriptions.
        self.ENABLE_DISCOVERY_RAYDIUM_V4 = self._get_bool_env_value(
            "ENABLE_DISCOVERY_RAYDIUM_V4", False
        )
        self.ENABLE_DISCOVERY_RAYDIUM_CLMM = self._get_bool_env_value(
            "ENABLE_DISCOVERY_RAYDIUM_CLMM", False
        )
        # Raydium CPMM (constant product AMM) discovery
        self.ENABLE_DISCOVERY_RAYDIUM_CPMM = self._get_bool_env_value(
            "ENABLE_DISCOVERY_RAYDIUM_CPMM", False
        )
        self.ENABLE_DISCOVERY_METEORA_DAMM_V2 = self._get_bool_env_value(
            "ENABLE_DISCOVERY_METEORA_DAMM_V2", False
        )
        self.ENABLE_DISCOVERY_PUMPSWAP_AMM = self._get_bool_env_value(
            "ENABLE_DISCOVERY_PUMPSWAP_AMM", False
        )
        # Orca Whirlpool (concentrated liquidity)
        self.ENABLE_DISCOVERY_ORCA_WHIRLPOOL = self._get_bool_env_value(
            "ENABLE_DISCOVERY_ORCA_WHIRLPOOL", False
        )
        # Note: Program IDs removed - they're blockchain facts that should be accessed
        # directly from constants.py, not through config

        # Enhanced (log-based) discovery per-AMM (multi-program registry).
        # This is the explicit steady-state posture for the production discovery
        # pipeline: PumpSwap, Raydium V4, and Raydium CPMM are on by default here.
        self.ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4 = self._get_bool_env_value(
            "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4",
            True,
        )
        self.ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CLMM = self._get_bool_env_value(
            "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CLMM",
            False,
        )
        self.ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM = self._get_bool_env_value(
            "ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM",
            True,
        )
        self.ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM = self._get_bool_env_value(
            "ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM",
            True,
        )
        # Additional AMMs stay opt-in until explicitly rolled out.
        self.ENABLE_ENHANCED_DISCOVERY_METEORA_DAMM_V2 = self._get_bool_env_value(
            "ENABLE_ENHANCED_DISCOVERY_METEORA_DAMM_V2",
            False,
        )
        self.ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK = self._get_bool_env_value(
            "ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK",
            True,
        )
        self.ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS = self._get_int_env_value(
            "ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS",
            300,
        )
        self.ENHANCED_DISCOVERY_STALE_EVENT_SECONDS = self._get_int_env_value(
            "ENHANCED_DISCOVERY_STALE_EVENT_SECONDS",
            900,
        )
        self.ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS = self._get_int_env_value(
            "ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS",
            120,
        )
        self.ENHANCED_DISCOVERY_MAX_QUEUE_SIZE = self._get_int_env_value(
            "ENHANCED_DISCOVERY_MAX_QUEUE_SIZE",
            5000,
        )
        self.ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS = self._get_int_env_value(
            "ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS",
            1,
        )

        # Persist RPC-discovered mint decimals into tokens table (authoritative)
        # When disabled, the pipeline will still resolve decimals at runtime via
        # jsonParsed, but will not write them back to the database.
        self.ENABLE_DECIMALS_PERSISTENCE = self._get_bool_env_value(
            "ENABLE_DECIMALS_PERSISTENCE", True
        )

        # ---------------------------------------------------------------------
        # Pipeline Write Source & Provenance (Source-Aware DAL)
        # ---------------------------------------------------------------------
        # Determines the default provenance for database writes in the current process.
        # Valid values: 'rpc', 'backfill', 'solscan' (legacy).
        # If not explicitly set, we try to infer from PIPELINE_PROVIDER.
        _default_source = "solscan" if self.PIPELINE_PROVIDER == "solscan" else "rpc"
        self.PIPELINE_WRITE_SOURCE = (
            os.getenv("PIPELINE_WRITE_SOURCE", _default_source).strip().lower()
        )

        # Optional ID for backfill runs to tag provenance in side-meta
        self.BACKFILL_RUN_ID = os.getenv("BACKFILL_RUN_ID")
        # Optional: enable side-meta provenance for tables without collection_method
        # (e.g., volume_windows_15s, swap_transactions). When enabled, pipeline
        # writers persist provenance into pipeline_write_meta keyed by natural keys.
        # Start False by default to avoid noise until the table exists
        self.ENABLE_PIPELINE_WRITE_META = self._get_bool_env_value(
            "ENABLE_PIPELINE_WRITE_META", False
        )

        # ---------------------------------------------------------------------
        # Token Timeseries (Deprecated Path)
        # ---------------------------------------------------------------------
        # Deprecated compatibility flag. Canonical runtime no longer reads
        # token_timeseries, but keep the env key for one deploy while
        # non-runtime residue is cleaned up.
        self.ENABLE_TOKEN_TIMESERIES_READ = self._get_bool_env_value(
            "ENABLE_TOKEN_TIMESERIES_READ", False
        )
        # ML holder feature migration flag. When True (default), use legacy
        # holder_count where available and degrade gracefully if absent.
        # When False, use unique_traders_24h (requires retrained models).
        self.USE_LEGACY_HOLDER_FEATURES = self._get_bool_env_value(
            "USE_LEGACY_HOLDER_FEATURES", True
        )

        # Thresholds and performance tuning
        from decimal import Decimal as _D

        self.POOL_MIN_INIT_LIQ_SOL = self._get_decimal_env_value(
            "POOL_MIN_INIT_LIQ_SOL", _D("0.5")
        )
        self.POOL_MIN_INIT_LIQ_USDC = self._get_decimal_env_value(
            "POOL_MIN_INIT_LIQ_USDC", _D("100")
        )
        self.POOL_EXPECTED_CREATION_FEE = self._get_decimal_env_value(
            "POOL_EXPECTED_CREATION_FEE", _D("0.7")
        )
        self.POOL_CREATION_FEE_TOLERANCE = self._get_decimal_env_value(
            "POOL_CREATION_FEE_TOLERANCE", _D("0.1")
        )
        self.POOL_DISCOVERY_BATCH_SIZE = self._get_int_env_value(
            "POOL_DISCOVERY_BATCH_SIZE", 10
        )

        # Note: Raydium program IDs removed - access directly from constants.py

        # ==============================
        # VOLUME TRACKING (Feature 2)
        # ==============================
        self.ENABLE_VOLUME_TRACKING = self._get_bool_env_value(
            "ENABLE_VOLUME_TRACKING", True
        )
        # Individual swap persistence is intentionally guarded because it can
        # significantly increase DB write volume.
        #
        # Live pipeline enforces a per-pool gate via `pipeline_state` to prevent
        # accidental global enablement (see VolumeCollector).
        self.PERSIST_INDIVIDUAL_SWAPS = self._get_bool_env_value(
            "PERSIST_INDIVIDUAL_SWAPS", False
        )
        # Control persistence of 15s volume windows independently of individual swaps.
        # When false, volume windows are not written to DB, while swap persistence
        # remains controlled by PERSIST_INDIVIDUAL_SWAPS. Default True preserves
        # current behavior (both windows and swaps can be persisted per flags).
        self.PERSIST_VOLUME_WINDOWS = self._get_bool_env_value(
            "PERSIST_VOLUME_WINDOWS", True
        )
        # Use post-swap reserves (ray_log) to compute per-swap price when available.
        # Default False preserves current behaviour (price derived from output/input ratio).
        # TODO(future-rollout): After validation in staging (unit + integration), enable this
        # via environment in production to improve price robustness for high-slippage swaps.
        # Keep the code default as False to avoid accidental behavior changes.
        self.VOLUME_PRICE_FROM_RESERVES = self._get_bool_env_value(
            "VOLUME_PRICE_FROM_RESERVES", False
        )
        # Prefer extracting reserves from meta.postTokenBalances using known vault pubkeys
        # (requires VolumeCollector pool subscription to provide base/quote vault accounts).
        self.VOLUME_RESERVES_FROM_POSTTOKENBALANCES = self._get_bool_env_value(
            "VOLUME_RESERVES_FROM_POSTTOKENBALANCES",
            True,
        )
        # Dust guard thresholds for ratio-based swap pricing fallback.
        # These are used by both live VolumeCollector and (by convention) backfill to minimize skew.
        from decimal import Decimal as _D

        self.VOLUME_RATIO_PRICE_MIN_USD = self._get_decimal_env_value(
            "VOLUME_RATIO_PRICE_MIN_USD", _D("1")
        )
        self.VOLUME_RATIO_PRICE_MIN_SOL = self._get_decimal_env_value(
            "VOLUME_RATIO_PRICE_MIN_SOL", _D("0.01")
        )
        self.VOLUME_GETTX_CONCURRENCY = self._get_int_env_value(
            "VOLUME_GETTX_CONCURRENCY", 10
        )
        self.SHARED_GETTRANSACTION_CONCURRENCY = self._get_int_env_value(
            "SHARED_GETTRANSACTION_CONCURRENCY",
            self.VOLUME_GETTX_CONCURRENCY + 100,
        )
        self.SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS = self._get_int_env_value(
            "SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS", 2
        )
        self.SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES = self._get_int_env_value(
            "SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES", 10000
        )
        # Volume batch size (hardcoded tuning constant)
        self.VOLUME_BATCH_SIZE = 100  # Batch size for volume processing

        # ==============================
        # ML GRID (Derived 15s frame)
        # ==============================
        # When enabled, the live RPC pipeline writes derived 15s ML grid rows into
        # `pool_grid_15s_ml` with dataset_id='live'. This is non-critical derived data.
        self.ENABLE_POOL_GRID_15S_ML = self._get_bool_env_value(
            "ENABLE_POOL_GRID_15S_ML", False
        )
        # Only write live grid rows for pools younger than this age (minutes) to keep storage bounded.
        self.LIVE_GRID_MAX_AGE_MINUTES = self._get_int_env_value(
            "LIVE_GRID_MAX_AGE_MINUTES", 120
        )
        # Retain only the last N hours of dataset_id='live' grid rows.
        self.LIVE_GRID_RETENTION_HOURS = self._get_int_env_value(
            "LIVE_GRID_RETENTION_HOURS", 4
        )

        # ==============================
        # UNIQUE TRADERS (Feature 3)
        # ==============================
        self.ENABLE_UNIQUE_TRADERS = self._get_bool_env_value(
            "ENABLE_UNIQUE_TRADERS", True
        )
        self.PERSIST_TRADER_WINDOWS = (
            False  # Always false - trader windows not persisted
        )
        # 24h unique traders via HyperLogLog when available; reduces memory footprint (ADR-102/Issue #18)
        self.USE_HLL_FOR_24H = False  # Always false - HLL not used for 24h
        self.MEMORY_THRESHOLD_MB = self._get_int_env_value("MEMORY_THRESHOLD_MB", 1000)
        self.HLL_ERROR_RATE = float(os.getenv("HLL_ERROR_RATE", "0.02"))
        # Max unique addresses stored per 15s window when HLL is OFF (0 disables cap)
        self.UNIQUE_TRADER_WINDOW_CAP = self._get_int_env_value(
            "UNIQUE_TRADER_WINDOW_CAP", 2000
        )
        self.EXCLUDE_SYSTEM_ADDRESSES = True  # Always exclude system addresses
        self.PRUNE_INTERVAL = self._get_int_env_value("PRUNE_INTERVAL", 3600)

        # =====================================================================
        # MONITORING & ALERTING
        # =====================================================================
        self.TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")  # Optional
        self.TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")  # Optional
        # Enable/disable Telegram notifications from services (e.g., RPC orchestrator).
        # When enabled, services may emit periodic or event-driven messages to the
        # configured chat. Notifications are always non-blocking and best-effort.
        # Throttling is controlled via NOTIFICATION_INTERVAL below.
        self.ENABLE_NOTIFICATIONS = self._get_bool_env_value(
            "ENABLE_NOTIFICATIONS", False
        )
        self.LOG_LEVEL = os.getenv("LOG_LEVEL", LOG_LEVEL_DEFAULT)
        self.LOG_FILE_PATH = os.getenv("LOG_FILE_PATH")  # Optional
        self.METRICS_ENABLED = self._get_bool_env_value("METRICS_ENABLED", True)
        metrics_http_host = os.getenv("METRICS_HTTP_HOST", METRICS_HTTP_HOST).strip()
        self.METRICS_HTTP_HOST = metrics_http_host or METRICS_HTTP_HOST
        self.METRICS_HTTP_PORT = self._get_int_env_value(
            "METRICS_HTTP_PORT", METRICS_HTTP_PORT
        )
        self.TRADING_METRICS_HTTP_PORT = self._get_optional_int_env_value(
            "TRADING_METRICS_HTTP_PORT"
        )
        self.PREDICTION_METRICS_HTTP_PORT = self._get_optional_int_env_value(
            "PREDICTION_METRICS_HTTP_PORT"
        )
        self.RPC_METRICS_HTTP_PORT = self._get_optional_int_env_value(
            "RPC_METRICS_HTTP_PORT"
        )

        # Notification throttling: Controls cadence for success/summary messages
        # (measured in pipeline cycles for the RPC orchestrator). For example,
        # with a 15s cycle and NOTIFICATION_INTERVAL=120, a summary is sent
        # approximately every 30 minutes. Critical alerts may ignore throttling
        # (implementation-specific) but should remain non-blocking.
        self.NOTIFICATION_INTERVAL = self._get_int_env_value(
            "NOTIFICATION_INTERVAL", 120
        )  # Notify every N runs (120 = every 30 min at 4 runs/min)

        # Usage monitoring kill-switch
        # TODO: this needs debugging — disable for launch to avoid noisy alerts
        self.USAGE_MONITORING_ENABLED = self._get_bool_env_value(
            "USAGE_MONITORING_ENABLED", False
        )

        # =====================================================================
        # SHARED PERFORMANCE TUNING
        # =====================================================================
        self.DB_POOL_MAX_CONNECTIONS = self._get_int_env_value(
            "DB_POOL_MAX_CONNECTIONS", 40
        )
        self.DB_POOL_MIN_CONNECTIONS = self._get_int_env_value(
            "DB_POOL_MIN_CONNECTIONS",
            5,  # Default minimum connections in pool
        )
        # Database connection timeout (seconds to wait for a connection from pool)
        self.DB_CONNECTION_TIMEOUT = self._get_float_env_value(
            "DB_CONNECTION_TIMEOUT", 5.0
        )
        # Backfill RPC throttling (Developer tier-safe defaults)
        # Backfill RPC throttling (hardcoded tuning constants)
        self.BACKFILL_MAX_CONCURRENT_RPC = (
            25  # Max concurrent RPC calls during backfill
        )
        self.BACKFILL_RPC_DELAY_MS = 25  # Delay between RPC calls in milliseconds

        # =====================================================================
        # PIPELINE SERVICE CONFIGURATION
        # =====================================================================

        # Data provenance tracking (hardcoded - useful for debugging/analysis)
        self.ENABLE_WRITE_META = (
            True  # Track data source (RPC vs Backfill) in pipeline_write_meta table
        )

        # Lifecycle durations (hardcoded retraining-collection defaults).
        # Keep full-resolution coverage through the first 30 minutes, then
        # taper into a shorter cooldown tail for the T+2 trading posture.
        self.ACTIVE_DURATION_MINUTES = 30
        self.EARLY_COOLDOWN_DURATION_MINUTES = 30
        self.LATE_COOLDOWN_DURATION_MINUTES = 1
        # RPC lifecycle processor (background task in RPC orchestrator)
        # Controls automatic lifecycle transitions (ACTIVE→EARLY→LATE→INACTIVE)
        # based on configured durations, and performs established‑pool exclusion
        # (demotes ACTIVE pools with potentially_established=true to INACTIVE
        # when EXCLUDE_ESTABLISHED_POOLS is enabled). This must be enabled for
        # age‑only enrichment to take effect. Runs every LIFECYCLE_INTERVAL_SECONDS.
        self.ENABLE_LIFECYCLE_PROCESSOR = self._get_bool_env_value(
            "ENABLE_LIFECYCLE_PROCESSOR", True
        )
        self.LIFECYCLE_INTERVAL_SECONDS = self._get_int_env_value(
            "LIFECYCLE_INTERVAL_SECONDS", 60
        )
        # RPC Sampling Configuration (Cost Optimization)
        # Enable modulo-based per-status sampling to reduce HTTP RPC calls
        self.ENABLE_PER_STATUS_SAMPLING = self._get_bool_env_value(
            "ENABLE_PER_STATUS_SAMPLING", True
        )
        # Sample EARLY_COOLDOWN pools every N cycles (15s per cycle). Default 4 => ~60s
        self.SAMPLE_EARLY_EVERY_N = self._get_int_env_value("SAMPLE_EARLY_EVERY_N", 4)
        # Sample LATE_COOLDOWN pools every M cycles. Default 20 => ~300s
        self.SAMPLE_LATE_EVERY_M = self._get_int_env_value("SAMPLE_LATE_EVERY_M", 20)
        # Persist modulo cycle index across restarts to avoid load spikes
        self.ENABLE_CYCLE_INDEX_PERSISTENCE = self._get_bool_env_value(
            "ENABLE_CYCLE_INDEX_PERSISTENCE", True
        )
        # Side collector subscription sync throttles.
        self.SIDE_COLLECTOR_SYNC_CONCURRENCY = self._get_int_env_value(
            "SIDE_COLLECTOR_SYNC_CONCURRENCY", 25
        )
        self.SIDE_COLLECTOR_SYNC_ADD_CAP = self._get_int_env_value(
            "SIDE_COLLECTOR_SYNC_ADD_CAP", 250
        )
        self.SIDE_COLLECTOR_SYNC_REMOVE_CAP = self._get_int_env_value(
            "SIDE_COLLECTOR_SYNC_REMOVE_CAP", 500
        )
        self.ENABLE_WS_SIDE_COLLECTOR_SHARDING = self._get_bool_env_value(
            "ENABLE_WS_SIDE_COLLECTOR_SHARDING", True
        )
        self.WS_SIDE_COLLECTOR_SHARD_COUNT = self._get_int_env_value(
            "WS_SIDE_COLLECTOR_SHARD_COUNT", 2
        )
        self.WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD = self._get_int_env_value(
            "WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD", 900
        )
        # Comma-separated list of pool IDs to protect from lifecycle transitions (e.g., SOL/USDC canary)
        ref_raw = os.getenv(
            "REFERENCE_PRICE_POOLS",
            "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2",
        )
        try:
            self.REFERENCE_PRICE_POOLS = [
                p.strip() for p in ref_raw.split(",") if p.strip()
            ]
            if not self.REFERENCE_PRICE_POOLS:
                # Ensure default if env var was empty
                self.REFERENCE_PRICE_POOLS = [
                    "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
                ]
        except Exception as e:
            config_logger.warning(
                f"Failed to parse REFERENCE_PRICE_POOLS: {e}, using default"
            )
            self.REFERENCE_PRICE_POOLS = [
                "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
            ]

        # Pool Discovery / Lifecycle controls
        self.MIN_LIQ_USD = self._get_decimal_env_value("MIN_LIQ_USD", Decimal("1000.0"))
        # Live-entry eligibility contract:
        # require the frozen ex-ante frontier liquidity feature to clear this
        # floor before the trading worker may act on a confident-buy signal.
        self.ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD = self._get_decimal_env_value(
            "ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD", Decimal("5000.0")
        )
        # When true, lifecycle auto‑excludes established pools: any ACTIVE pool
        # with potentially_established=true is demoted to INACTIVE via a
        # conditional update (DB WHERE potentially_established=TRUE). This pairs
        # with age‑only enrichment which sets the flag when base mint is OLD.
        # Reference pools (is_reference_pool=true) are not queried for exclusion.
        self.EXCLUDE_ESTABLISHED_POOLS = self._get_bool_env_value(
            "EXCLUDE_ESTABLISHED_POOLS", True
        )
        # Decoder Probe Cache TTL (seconds): when a pool consistently fails decoder probes,
        # cache the UNSUPPORTED result for this many seconds to avoid repeated RPC calls.
        # A small TTL (e.g., 1800s) balances responsiveness to upgrades with cost control.
        self.DECODER_PROBE_TTL_SECONDS = self._get_int_env_value(
            "DECODER_PROBE_TTL_SECONDS", 1800
        )

        # Pool Reaper (Undertaker)
        self.REAPER_ENABLED = self._get_bool_env_value("REAPER_ENABLED", True)
        self.REAPER_DRY_RUN = self._get_bool_env_value("REAPER_DRY_RUN", False)
        self.REAPER_INTERVAL_SECONDS = self._get_int_env_value(
            "REAPER_INTERVAL_SECONDS", 300
        )
        self.REAPER_GRACE_MINUTES = self._get_int_env_value("REAPER_GRACE_MINUTES", 31)
        self.REAPER_LIQUIDITY_THRESHOLD_USD = self._get_decimal_env_value(
            "REAPER_LIQUIDITY_THRESHOLD_USD", Decimal("50")
        )
        self.REAPER_LOOKBACK_WINDOWS = self._get_int_env_value(
            "REAPER_LOOKBACK_WINDOWS", 40
        )
        self.REAPER_CONSEC_WINDOWS = self._get_int_env_value("REAPER_CONSEC_WINDOWS", 8)
        self.REAPER_MIN_VALID_SAMPLES = self._get_int_env_value(
            "REAPER_MIN_VALID_SAMPLES", 20
        )

        # Pool Labeller (coordinated-pattern detection)
        # Default disabled for operational safety until label-driven kills are
        # explicitly enabled and tuned with enough evidence.
        self.LABELLER_ENABLED = self._get_bool_env_value("LABELLER_ENABLED", False)
        self.LABELLER_DRY_RUN = self._get_bool_env_value("LABELLER_DRY_RUN", True)
        self.LABELLER_INTERVAL_SECONDS = self._get_int_env_value(
            "LABELLER_INTERVAL_SECONDS", 60
        )
        self.LABELLER_BATCH_SIZE = self._get_int_env_value("LABELLER_BATCH_SIZE", 100)
        self.LABELLER_MAX_AGE_HOURS = self._get_int_env_value(
            "LABELLER_MAX_AGE_HOURS", 4
        )
        self.LABELLER_RE_EVAL_INTERVAL_SECONDS = self._get_int_env_value(
            "LABELLER_RE_EVAL_INTERVAL_SECONDS", 60
        )

        # Scam Gate (Workstream C)
        # `SCAM_GATE_ENABLED` controls only inline serving enforcement. Async
        # evidence writing remains governed by the existing labeller toggles so
        # we can observe `pool_labels` before turning on the hard gate.
        self.SCAM_GATE_ENABLED = self._get_bool_env_value("SCAM_GATE_ENABLED", False)
        self.SCAM_GATE_ENABLE_BLACKLIST_CREATOR = self._get_bool_env_value(
            "SCAM_GATE_ENABLE_BLACKLIST_CREATOR", True
        )
        self.SCAM_GATE_ENABLE_SUPPLY_OUTSIDE_POOL = self._get_bool_env_value(
            "SCAM_GATE_ENABLE_SUPPLY_OUTSIDE_POOL", True
        )
        self.SCAM_GATE_ENABLE_SAME_SLOT_WHALE = self._get_bool_env_value(
            "SCAM_GATE_ENABLE_SAME_SLOT_WHALE", True
        )
        self.SCAM_GATE_ENABLE_SAME_SLOT_COORDINATED = self._get_bool_env_value(
            "SCAM_GATE_ENABLE_SAME_SLOT_COORDINATED", True
        )
        self.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = os.getenv(
            "SCAM_GATE_ACTIVE_BLACKLIST_VERSION", ""
        ).strip()
        self.SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO = self._get_decimal_env_value(
            "SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO", Decimal("0.10")
        )
        self.SCAM_GATE_SUPPLY_EVIDENCE_RATIO = self._get_decimal_env_value(
            "SCAM_GATE_SUPPLY_EVIDENCE_RATIO", Decimal("0.20")
        )
        self.SCAM_GATE_SAME_SLOT_WINDOW_SLOTS = self._get_int_env_value(
            "SCAM_GATE_SAME_SLOT_WINDOW_SLOTS", 2
        )
        self.SCAM_GATE_SAME_SLOT_WHALE_USD = self._get_decimal_env_value(
            "SCAM_GATE_SAME_SLOT_WHALE_USD", Decimal("10000")
        )
        self.SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS = self._get_int_env_value(
            "SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS", 3
        )
        self.SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD = self._get_decimal_env_value(
            "SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD", Decimal("3000")
        )
        self.SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON = self._get_decimal_env_value(
            "SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON", Decimal("0.05")
        )

        # Creator Funding Risk Runner (WS1 foundation)
        # Evidence generation, action, and prediction guard are separate switches.
        # All stay disabled by default; empty active hash/version fields fail closed.
        self.CREATOR_FUNDING_RUNNER_ENABLED = self._get_bool_env_value(
            "CREATOR_FUNDING_RUNNER_ENABLED", False
        )
        self.CREATOR_FUNDING_ACTION_ENABLED = self._get_bool_env_value(
            "CREATOR_FUNDING_ACTION_ENABLED", False
        )
        self.CREATOR_FUNDING_PREDICTION_GUARD_ENABLED = self._get_bool_env_value(
            "CREATOR_FUNDING_PREDICTION_GUARD_ENABLED", False
        )
        self.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION = os.getenv(
            "CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION", ""
        ).strip()
        self.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH = os.getenv(
            "CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH", ""
        ).strip()
        self.CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION = os.getenv(
            "CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION", "v1"
        ).strip()
        self.CREATOR_FUNDING_PROBE_CONTRACT_VERSION = os.getenv(
            "CREATOR_FUNDING_PROBE_CONTRACT_VERSION", "v1"
        ).strip()
        self.CREATOR_FUNDING_POLICY_CONTRACT_VERSION = os.getenv(
            "CREATOR_FUNDING_POLICY_CONTRACT_VERSION", "v1"
        ).strip()
        self.CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION = os.getenv(
            "CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION", "v1"
        ).strip()
        creator_programs_raw = os.getenv(
            "CREATOR_FUNDING_PROGRAM_ALLOWLIST", PUMPSWAP_AMM_PROGRAM_DEFAULT
        )
        self.CREATOR_FUNDING_PROGRAM_ALLOWLIST = [
            program.strip()
            for program in creator_programs_raw.split(",")
            if program.strip()
        ]
        self.CREATOR_FUNDING_POLL_INTERVAL_SECONDS = self._get_int_env_value(
            "CREATOR_FUNDING_POLL_INTERVAL_SECONDS", 60
        )
        self.CREATOR_FUNDING_JOB_BATCH_SIZE = self._get_int_env_value(
            "CREATOR_FUNDING_JOB_BATCH_SIZE", 25
        )
        self.CREATOR_FUNDING_MAX_CONCURRENCY = self._get_int_env_value(
            "CREATOR_FUNDING_MAX_CONCURRENCY", 2
        )
        self.CREATOR_FUNDING_TRANSFER_BACKEND = os.getenv(
            "CREATOR_FUNDING_TRANSFER_BACKEND", "get-transfers-by-address"
        ).strip()
        self.CREATOR_FUNDING_WALLET_API_RPS = self._get_decimal_env_value(
            "CREATOR_FUNDING_WALLET_API_RPS", Decimal("2")
        )
        self.CREATOR_FUNDING_MAX_HOPS = self._get_int_env_value(
            "CREATOR_FUNDING_MAX_HOPS", 2
        )
        self.CREATOR_FUNDING_MAX_WALLETS_PER_PROBE = self._get_int_env_value(
            "CREATOR_FUNDING_MAX_WALLETS_PER_PROBE", 25
        )
        self.CREATOR_FUNDING_MAX_EDGES_PER_WALLET = self._get_int_env_value(
            "CREATOR_FUNDING_MAX_EDGES_PER_WALLET", 100
        )
        self.CREATOR_FUNDING_MAX_TRANSFER_PAGES = self._get_int_env_value(
            "CREATOR_FUNDING_MAX_TRANSFER_PAGES", 20
        )
        self.CREATOR_FUNDING_TRANSFER_PAGE_SIZE = self._get_int_env_value(
            "CREATOR_FUNDING_TRANSFER_PAGE_SIZE", 100
        )
        self.CREATOR_FUNDING_MIN_LAMPORTS = self._get_int_env_value(
            "CREATOR_FUNDING_MIN_LAMPORTS", 1_000_000_000
        )
        self.CREATOR_FUNDING_PRE_LAUNCH_LOOKBACK_SECONDS = self._get_int_env_value(
            "CREATOR_FUNDING_PRE_LAUNCH_LOOKBACK_SECONDS", 86_400
        )
        self.CREATOR_FUNDING_TRIGGER_MIN_INIT_SOL_LAMPORTS = self._get_int_env_value(
            "CREATOR_FUNDING_TRIGGER_MIN_INIT_SOL_LAMPORTS", 500_000_000
        )
        self.CREATOR_FUNDING_JOB_LOCK_TTL_SECONDS = self._get_int_env_value(
            "CREATOR_FUNDING_JOB_LOCK_TTL_SECONDS", 900
        )
        self.CREATOR_FUNDING_EMIT_POOL_LABEL_MIRROR = self._get_bool_env_value(
            "CREATOR_FUNDING_EMIT_POOL_LABEL_MIRROR", False
        )

        # Program IDs for supported decoders (registry wiring)
        # Note: Meteora program ID removed - access directly from constants.py

        # ---------------------------------------------------------------------
        # Orchestrator Refactor Flags (Phase 1/2)
        # ---------------------------------------------------------------------
        # Run pipeline without persistence (for A/B testing behavior)
        self.DRYRUN_PIPELINE = self._get_bool_env_value("DRYRUN_PIPELINE", False)
        # State Manager Bounds
        self.DECIMALS_CACHE_MAX_SIZE = self._get_int_env_value(
            "DECIMALS_CACHE_MAX_SIZE", 10000
        )
        self.PROBE_CACHE_MAX_SIZE = self._get_int_env_value(
            "PROBE_CACHE_MAX_SIZE", 10000
        )

        # ---------------------------------------------------------------------
        # SOL/USD Reference Price Feed (External + Canary)
        # ---------------------------------------------------------------------
        # Master feature toggles
        # - ENABLE_SOL_USD_CANARY: compute and maintain an in-memory SOL/USD canary
        #   price derived from the configured reference pool (Raydium SOL/USDC).
        # - ENABLE_SOL_USD_CANARY_GUARD: enable divergence guard that may pause
        #   new trading entries when external vs canary price diverges beyond
        #   thresholds for a sustained period (dry-run controlled below).
        # - ENABLE_CANARY_TIMESERIES: persist external/canary snapshots to the
        #   reference_prices table (1-minute buckets) for audit/ops.
        # - ENABLE_CANARY_ALERTS: send Telegram notifications on guard enter/exit
        #   and major events; always non-blocking and best-effort.
        self.ENABLE_SOL_USD_CANARY = self._get_bool_env_value(
            "ENABLE_SOL_USD_CANARY", True
        )
        self.ENABLE_SOL_USD_CANARY_GUARD = self._get_bool_env_value(
            "ENABLE_SOL_USD_CANARY_GUARD", True
        )
        self.ENABLE_CANARY_TIMESERIES = self._get_bool_env_value(
            "ENABLE_CANARY_TIMESERIES", True
        )
        self.ENABLE_CANARY_ALERTS = self._get_bool_env_value(
            "ENABLE_CANARY_ALERTS", True
        )

        # Timing configuration
        # - SOL_USD_CANARY_TTL_SECONDS: max age to treat canary price as fresh
        # - REFPRICE_SNAPSHOT_INTERVAL_SECONDS: ops loop cadence (in seconds)
        #   for persisting last-values, timeseries snapshots, and guard checks.
        #   Default 60s provides 1-minute monitoring while keeping below
        #   CoinGecko free tier limits (external fetches remain cached by TTL).
        self.SOL_USD_CANARY_TTL_SECONDS = self._get_int_env_value(
            "SOL_USD_CANARY_TTL_SECONDS", 300
        )
        self.REFPRICE_SNAPSHOT_INTERVAL_SECONDS = self._get_int_env_value(
            "REFPRICE_SNAPSHOT_INTERVAL_SECONDS", 60
        )

        # Multi-pool on-chain SOL/USD oracle thresholds
        # - ORACLE_POOL_FRESHNESS_SECONDS: max age for committee pool snapshots
        # - MAX_ORACLE_OUTLIER_DEVIATION: max deviation from median for 3-pool aggregation
        # - MAX_ORACLE_POOL_DEVIATION: max deviation between 2 pools when only two candidates remain
        # - SOL_USD_SHARED_ORACLE_CACHE_REFRESH_SECONDS: local trading-side cache
        #   refresh interval when reading shared committee snapshots from DB
        self.ORACLE_POOL_FRESHNESS_SECONDS = self._get_int_env_value(
            "ORACLE_POOL_FRESHNESS_SECONDS", 60
        )
        self.SOL_USD_SHARED_ORACLE_CACHE_REFRESH_SECONDS = self._get_int_env_value(
            "SOL_USD_SHARED_ORACLE_CACHE_REFRESH_SECONDS", 30
        )
        self.MAX_ORACLE_OUTLIER_DEVIATION = self._get_float_env_value(
            "MAX_ORACLE_OUTLIER_DEVIATION", 0.025
        )  # was 0.015
        self.MAX_ORACLE_POOL_DEVIATION = self._get_float_env_value(
            "MAX_ORACLE_POOL_DEVIATION", 0.04
        )  # was 0.02

        # Canary guard thresholds (with hysteresis) and sustain times (seconds)
        # - STOP triggers when divergence >= CANARY_STOP_DIFF_PCT sustained for
        #   CANARY_STOP_SUSTAIN_SECONDS.
        # - CLEAR triggers when divergence < CANARY_CLEAR_DIFF_PCT sustained for
        #   CANARY_CLEAR_SUSTAIN_SECONDS (only if CANARY_GUARD_AUTO_CLEAR enabled).
        # NOTE: PCT values expressed as decimal fractions (0.05 = 5%).
        self.CANARY_STOP_DIFF_PCT = self._get_float_env_value(
            "CANARY_STOP_DIFF_PCT", 0.05
        )
        self.CANARY_CLEAR_DIFF_PCT = self._get_float_env_value(
            "CANARY_CLEAR_DIFF_PCT", 0.02
        )
        self.CANARY_STOP_SUSTAIN_SECONDS = self._get_int_env_value(
            "CANARY_STOP_SUSTAIN_SECONDS", 180
        )
        self.CANARY_CLEAR_SUSTAIN_SECONDS = self._get_int_env_value(
            "CANARY_CLEAR_SUSTAIN_SECONDS", 120
        )
        self.CANARY_GUARD_AUTO_CLEAR = self._get_bool_env_value(
            "CANARY_GUARD_AUTO_CLEAR", True
        )

        # Deployment controls
        # - Start in shadow mode (dry-run) to validate thresholds before enforcing
        # - Optional logging/metrics for analysis during shadow period
        self.CANARY_GUARD_DRY_RUN = self._get_bool_env_value(
            "CANARY_GUARD_DRY_RUN", True
        )
        self.CANARY_GUARD_LOG_METRICS = self._get_bool_env_value(
            "CANARY_GUARD_LOG_METRICS", True
        )

        # Display-only fallback (NEVER used for trading decisions). When external
        # and canary prices are both unavailable, UI/logs may use this constant
        # to display an approximate value. Trading logic MUST always use
        # get_best_effort_sol_usd() which returns None when uncertain.
        try:
            self.SOL_USD_FALLBACK_DISPLAY = float(
                os.getenv("SOL_USD_FALLBACK_DISPLAY", "200.0")
            )
        except Exception:
            self.SOL_USD_FALLBACK_DISPLAY = 200.0

        # =====================================================================
        # PREDICTION SERVICE CONFIGURATION
        # =====================================================================

        # Model Configuration
        self.MODEL_DIR = os.getenv(
            "MODEL_DIR",
            str(Path(__file__).resolve().parents[1] / "models"),
        )
        self.FRONTIER_MODEL_ARTIFACT_NAME = os.getenv(
            "FRONTIER_MODEL_ARTIFACT_NAME",
            "frontier_model_xgb_buy_v1",
        )
        self.FRONTIER_CALIBRATION_ARTIFACT_NAME = os.getenv(
            "FRONTIER_CALIBRATION_ARTIFACT_NAME",
            "frontier_threshold_gate_xgb_raw_balanced_040_v1",
        )
        self.FRONTIER_RUNTIME_FAMILY = (
            os.getenv("FRONTIER_RUNTIME_FAMILY", "legacy_prediction_set")
            .strip()
            .lower()
        )
        self.FRONTIER_RUNTIME_METADATA_PATH = os.getenv(
            "FRONTIER_RUNTIME_METADATA_PATH",
            str(Path(self.MODEL_DIR) / "pumpswap_t2min_bin4x_v1.0.0.metadata.json"),
        )
        self.PREDICTION_FUNNEL_ARTIFACT_NAME = os.getenv(
            "PREDICTION_FUNNEL_ARTIFACT_NAME",
            "decision_funnel_v1_manifest",
        )
        self.PREDICTION_FUNNEL_ARTIFACT_VERSION = os.getenv(
            "PREDICTION_FUNNEL_ARTIFACT_VERSION",
            "1.0.0",
        )
        self.FRONTIER_MODEL_VERSION = os.getenv("FRONTIER_MODEL_VERSION", "v1.0")
        self.CONFIDENCE_LEVEL = float(os.getenv("CONFIDENCE_LEVEL", "0.95"))
        self.EXIT_MODEL_VERSION = os.getenv("EXIT_MODEL_VERSION", "v1.0")
        # Legacy exit-model prediction is explicit opt-in. Frontier-only
        # prediction remains the honest default runtime posture.
        self.ENABLE_EXIT_MODEL_PREDICTIONS = self._get_bool_env_value(
            "ENABLE_EXIT_MODEL_PREDICTIONS",
            False,
        )
        self.PREDICTION_WORKER_BACKOFF_ENABLED = self._get_bool_env_value(
            "PREDICTION_WORKER_BACKOFF_ENABLED",
            False,
        )
        self.PREDICTION_WORKER_BACKOFF_BASE_SECONDS = self._get_int_env_value(
            "PREDICTION_WORKER_BACKOFF_BASE_SECONDS",
            60,
        )
        self.PREDICTION_WORKER_BACKOFF_CAP_SECONDS = self._get_int_env_value(
            "PREDICTION_WORKER_BACKOFF_CAP_SECONDS",
            600,
        )
        self.PREDICTION_WORKER_CB_ENABLED = self._get_bool_env_value(
            "PREDICTION_WORKER_CB_ENABLED",
            False,
        )
        self.PREDICTION_WORKER_CB_FAIL_THRESHOLD = self._get_int_env_value(
            "PREDICTION_WORKER_CB_FAIL_THRESHOLD",
            10,
        )
        self.FRONTIER_USE_FAISS = self._get_bool_env_value("FRONTIER_USE_FAISS", False)
        self.FAISS_INDEX_VERSION = os.getenv("FAISS_INDEX_VERSION", "v1.0")
        self.FAISS_LABELS_VERSION = os.getenv("FAISS_LABELS_VERSION", "v1.0")

        # Time windows for predictions (in minutes)
        self.FRONTIER_WINDOW_MINUTES = int(os.getenv("FRONTIER_WINDOW_MINUTES", "15"))
        self.EXIT_WINDOW_MINUTES = self._get_int_env_value(
            "EXIT_WINDOW_MINUTES", EXIT_WINDOW_MINUTES
        )
        self.SKIP_PREDICTION_TIME_WINDOW = self._get_bool_env_value(
            "SKIP_PREDICTION_TIME_WINDOW",
            False,
        )
        self.VALIDATION_HARNESS_MODE = self._get_bool_env_value(
            "VALIDATION_HARNESS_MODE",
            False,
        )

        # Dense 15s serving/training parity (Option B) — gated, default off.
        self.PREDICTION_USE_DENSE_15S_FRAME = self._get_bool_env_value(
            "PREDICTION_USE_DENSE_15S_FRAME", False
        )
        self.PREDICTION_DENSE_15S_ROWS = self._get_int_env_value(
            "PREDICTION_DENSE_15S_ROWS", 60
        )
        self.PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS = (
            self._get_int_env_value(
                "PREDICTION_DENSE_15S_POOL_TIMESERIES_LOOKBACK_HOURS", 6
            )
        )

        # Prediction candidate filtering — exclude CLMM by default (non-goal until explicitly supported).
        self.PREDICTION_EXCLUDE_CLMM = self._get_bool_env_value(
            "PREDICTION_EXCLUDE_CLMM", True
        )
        excluded_programs_env = os.getenv("PREDICTION_EXCLUDED_PROGRAM_IDS", "").strip()
        excluded_program_ids = []
        if excluded_programs_env:
            try:
                parsed = json.loads(excluded_programs_env)
                if isinstance(parsed, list):
                    excluded_program_ids = [
                        str(x).strip() for x in parsed if str(x).strip()
                    ]
                else:
                    excluded_program_ids = []
            except Exception:
                excluded_program_ids = [
                    p.strip() for p in excluded_programs_env.split(",") if p.strip()
                ]
        elif self.PREDICTION_EXCLUDE_CLMM:
            excluded_program_ids = [
                RAYDIUM_CLMM_PROGRAM_DEFAULT,
                ORCA_WHIRLPOOL_PROGRAM_DEFAULT,
            ]
        self.PREDICTION_EXCLUDED_PROGRAM_IDS = excluded_program_ids

        # =====================================================================
        # TRADING SERVICE CONFIGURATION
        # =====================================================================

        # Master Controls
        self.TRADING_ENABLED = self._get_bool_env_value(
            "TRADING_ENABLED", False
        )  # Feature flag
        self.TRADING_DRY_RUN = self._get_bool_env_value(
            "TRADING_DRY_RUN", True
        )  # Default to dry run for safety

        # Trade Sizing & Risk
        self.RISK_PCT = self._get_decimal_env_value("RISK_PCT", Decimal("0.01"))
        self.MIN_TRADE_SIZE_USD = self._get_decimal_env_value(
            "MIN_TRADE_SIZE_USD", Decimal("5.0")
        )
        self.MAX_TRADE_SIZE_USD = self._get_decimal_env_value(
            "MAX_TRADE_SIZE_USD", Decimal("100.0")
        )
        self.FIXED_TRADE_SIZE_USD = self._get_decimal_env_value(
            "FIXED_TRADE_SIZE_USD", Decimal("0")
        )
        self.MIN_RESERVE_CAPITAL_USD = self._get_decimal_env_value(
            "MIN_RESERVE_CAPITAL_USD", Decimal("10.0")
        )
        self.LIVE_BUY_CAPITAL_SOURCE = (
            os.getenv("LIVE_BUY_CAPITAL_SOURCE", "ledger").strip().lower()
        )
        self.TRADING_USE_LEGACY_EXIT_ENRICHMENT = self._get_bool_env_value(
            "TRADING_USE_LEGACY_EXIT_ENRICHMENT",
            False,
        )
        self.SKIP_LIQUIDITY_FRESHNESS_CHECK = self._get_bool_env_value(
            "SKIP_LIQUIDITY_FRESHNESS_CHECK",
            False,
        )
        self.S1_TARGET_MULTIPLE = self._get_decimal_env_value(
            "S1_TARGET_MULTIPLE",
            Decimal("4.0"),
        )
        self.S1_MAX_HOLD_HOURS = self._get_int_env_value("S1_MAX_HOLD_HOURS", 6)
        self.ENABLE_STOP_LOSS_EXITS = self._get_bool_env_value(
            "ENABLE_STOP_LOSS_EXITS",
            False,
        )
        self.SKIP_PRICE_FRESHNESS_CHECK = self._get_bool_env_value(
            "SKIP_PRICE_FRESHNESS_CHECK",
            False,
        )

        # =====================================================================
        # MULTI-CURRENCY TRADING CONFIGURATION
        # =====================================================================

        # Master switch for SOL-quoted pool trading
        self.ENABLE_SOL_INPUT = self._get_bool_env_value("ENABLE_SOL_INPUT", True)
        self.ENABLE_USD1_SETTLEMENT = self._get_bool_env_value(
            "ENABLE_USD1_SETTLEMENT", True
        )
        default_usdc_stable_share = (
            Decimal("0.75") if self.ENABLE_USD1_SETTLEMENT else Decimal("1.0")
        )
        default_usd1_stable_share = (
            Decimal("0.25") if self.ENABLE_USD1_SETTLEMENT else Decimal("0.0")
        )
        self.USDC_SHARE_STABLE_BUCKET = self._get_decimal_env_value(
            "USDC_SHARE_STABLE_BUCKET", default_usdc_stable_share
        )
        self.USD1_SHARE_STABLE_BUCKET = self._get_decimal_env_value(
            "USD1_SHARE_STABLE_BUCKET", default_usd1_stable_share
        )
        self.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = self._get_decimal_env_value(
            "MIN_STABLECOIN_OPERATIONAL_FLOOR_USD", Decimal("0.0")
        )
        self.BANKROLL_RECONCILIATION_ENABLED = self._get_bool_env_value(
            "BANKROLL_RECONCILIATION_ENABLED", True
        )
        self.BANKROLL_RECONCILIATION_INTERVAL_SECONDS = self._get_int_env_value(
            "BANKROLL_RECONCILIATION_INTERVAL_SECONDS", 300
        )
        self.BANKROLL_DRIFT_WARN_ABS_USD = self._get_decimal_env_value(
            "BANKROLL_DRIFT_WARN_ABS_USD", Decimal("10.0")
        )
        self.BANKROLL_DRIFT_WARN_RATIO = self._get_decimal_env_value(
            "BANKROLL_DRIFT_WARN_RATIO", Decimal("0.10")
        )
        self.BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES = self._get_int_env_value(
            "BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES", 3
        )
        self.BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS = self._get_int_env_value(
            "BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS", 1800
        )
        self.BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD = (
            self._get_int_env_value(
                "BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD",
                1,
            )
        )
        self.BANKROLL_BOOTSTRAP_FROM_WALLET_ENABLED = self._get_bool_env_value(
            "BANKROLL_BOOTSTRAP_FROM_WALLET_ENABLED", True
        )
        self.BANKROLL_BOOTSTRAP_ALLOW_STABLE_ONLY_DEGRADED = self._get_bool_env_value(
            "BANKROLL_BOOTSTRAP_ALLOW_STABLE_ONLY_DEGRADED",
            False,
        )

        # Trading RPC read failover
        self.TRADING_RPC_READ_MAX_ROUNDS = self._get_int_env_value(
            "TRADING_RPC_READ_MAX_ROUNDS", 3
        )
        self.TRADING_RPC_READ_RETRY_DELAY_SECONDS = self._get_float_env_value(
            "TRADING_RPC_READ_RETRY_DELAY_SECONDS", 3.0
        )

        # Wallet balance cache
        self.WALLET_BALANCE_CACHE_TTL_SECONDS = self._get_int_env_value(
            "WALLET_BALANCE_CACHE_TTL_SECONDS", 15
        )
        self.WALLET_FRESH_READ_MAX_ROUNDS = self._get_int_env_value(
            "WALLET_FRESH_READ_MAX_ROUNDS", self.TRADING_RPC_READ_MAX_ROUNDS
        )
        self.WALLET_FRESH_READ_RETRY_DELAY_SECONDS = self._get_float_env_value(
            "WALLET_FRESH_READ_RETRY_DELAY_SECONDS",
            self.TRADING_RPC_READ_RETRY_DELAY_SECONDS,
        )

        # Fee buffer thresholds (in lamports)
        self.SOL_MIN_FEE_BUFFER_LAMPORTS = self._get_int_env_value(
            "SOL_MIN_FEE_BUFFER_LAMPORTS", 50_000_000
        )  # 0.05 SOL - HALT below
        self.SOL_REPLENISHMENT_THRESHOLD_LAMPORTS = self._get_int_env_value(
            "SOL_REPLENISHMENT_THRESHOLD_LAMPORTS", 200_000_000
        )  # 0.20 SOL - auto-replenish

        # Price tolerances
        self.SOL_TRADE_PRICE_MAX_AGE_SECONDS = self._get_int_env_value(
            "SOL_TRADE_PRICE_MAX_AGE_SECONDS", 120
        )  # 2 min for BUY sizing
        self.SOL_USD_FALLBACK = self._get_decimal_env_value(
            "SOL_USD_FALLBACK", Decimal("150.0")
        )  # Emergency fallback

        # Dust guards
        self.SOL_MIN_TRADE_LAMPORTS = self._get_int_env_value(
            "SOL_MIN_TRADE_LAMPORTS", 10_000_000
        )  # 0.01 SOL minimum
        self.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING = self._get_bool_env_value(
            "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING",
            True,
        )
        self.SOL_QUOTED_TRADING_USE_DIRECT_EXITS = self._get_bool_env_value(
            "SOL_QUOTED_TRADING_USE_DIRECT_EXITS",
            True,
        )

        # Rebalancing configuration
        self.REBALANCE_CHECK_INTERVAL_SECONDS = self._get_int_env_value(
            "REBALANCE_CHECK_INTERVAL_SECONDS", 21600
        )  # 6 hours
        self.REBALANCE_FAILURE_BACKOFF_SECONDS = self._get_int_env_value(
            "REBALANCE_FAILURE_BACKOFF_SECONDS", 1800
        )  # 30 minutes
        self.REBALANCE_DRIFT_THRESHOLD_PCT = self._get_decimal_env_value(
            "REBALANCE_DRIFT_THRESHOLD_PCT", Decimal("0.10")
        )  # 10% drift triggers rebalance
        self.REBALANCE_MIN_AMOUNT_USD = self._get_decimal_env_value(
            "REBALANCE_MIN_AMOUNT_USD", Decimal("50.0")
        )
        self.REBALANCE_MAX_AMOUNT_USD = self._get_decimal_env_value(
            "REBALANCE_MAX_AMOUNT_USD", Decimal("1000.0")
        )
        self.TARGET_SOL_ALLOCATION_PCT = self._get_decimal_env_value(
            "TARGET_SOL_ALLOCATION_PCT", Decimal("0.80")
        )  # 80% SOL, 20% stable target
        self.MAINTENANCE_UNKNOWN_VERIFICATION_TIMEOUT_SECONDS = self._get_int_env_value(
            "MAINTENANCE_UNKNOWN_VERIFICATION_TIMEOUT_SECONDS", 900
        )  # 15 min before escalating stuck unknown maintenance intents

        # =====================================================================
        # SECURITY CONFIGURATION (In-House Checks)
        # =====================================================================

        # Master switch for security checks
        self.SECURITY_CHECK_ENABLED = self._get_bool_env_value(
            "SECURITY_CHECK_ENABLED", True
        )

        # Contract-level security checks (from DecimalsCache)
        self.BLOCK_ON_FREEZE_AUTHORITY = self._get_bool_env_value(
            "BLOCK_ON_FREEZE_AUTHORITY", True
        )
        self.BLOCK_ON_TRANSFER_HOOK = self._get_bool_env_value(
            "BLOCK_ON_TRANSFER_HOOK", True
        )
        self.WARN_ON_MINT_AUTHORITY = self._get_bool_env_value(
            "WARN_ON_MINT_AUTHORITY", True
        )

        # Empirical honeypot detection (from swap_transactions)
        self.EMPIRICAL_HONEYPOT_ENABLED = self._get_bool_env_value(
            "EMPIRICAL_HONEYPOT_ENABLED", True
        )
        self.EMPIRICAL_MIN_BUYS = self._get_int_env_value("EMPIRICAL_MIN_BUYS", 10)
        self.EMPIRICAL_WINDOW_MINUTES = self._get_int_env_value(
            "EMPIRICAL_WINDOW_MINUTES", 30
        )

        # =====================================================================
        # SOLANA RPC & JUPITER CONFIGURATION
        # =====================================================================

        # RPC Endpoints
        rpc_endpoints = os.getenv(
            "SOLANA_RPC_ENDPOINTS", "https://api.mainnet-beta.solana.com"
        )
        configured_rpc_endpoints = [ep.strip() for ep in rpc_endpoints.split(",")]
        self.SOLANA_RPC_ENDPOINTS = _derive_raw_solana_rpc_endpoints(
            configured_endpoints=configured_rpc_endpoints,
            helius_rpc_url=self.HELIUS_RPC_URL,
            helius_api_key=self.HELIUS_API_KEY,
            pipeline_provider=self.PIPELINE_PROVIDER,
        )

        # Priority Level Configuration (can override default)
        self.PRIORITY_LEVEL = os.getenv(
            "PRIORITY_LEVEL", "veryHigh"
        )  # Solana priority level
        self.PRIORITY_FEE_MAX_LAMPORTS = self._get_int_env_value(
            "PRIORITY_FEE_MAX_LAMPORTS", 10_000_000
        )
        self.PRIORITY_FEE_LAMPORTS = self._get_int_env_value("PRIORITY_FEE_LAMPORTS", 0)

        # Jupiter Provider Selection
        self.JUP_PROVIDER = os.getenv("JUP_PROVIDER", "QNODE_V6_PUBLIC")
        self.SWAP_PROVIDER = os.getenv("SWAP_PROVIDER", "direct").strip().lower()
        self._set_jupiter_urls()  # Sets JUPITER_API_BASE_URL based on provider

        # Slippage retry configuration (used when SLIPPAGE_RETRY_ENABLED=true)
        self.SLIPPAGE_RETRY_ENABLED = self._get_bool_env_value(
            "SLIPPAGE_RETRY_ENABLED", SLIPPAGE_RETRY_ENABLED
        )
        self.SLIPPAGE_RETRY_BASE_BPS = self._get_int_env_value(
            "SLIPPAGE_RETRY_BASE_BPS", MAX_SLIPPAGE_BPS
        )
        self.SLIPPAGE_RETRY_STEP_BPS = self._get_int_env_value(
            "SLIPPAGE_RETRY_STEP_BPS", SLIPPAGE_RETRY_STEP_BPS
        )
        self.SLIPPAGE_RETRY_CEILING_BPS = self._get_int_env_value(
            "SLIPPAGE_RETRY_CEILING_BPS", SLIPPAGE_RETRY_CEILING_BPS
        )
        self.SLIPPAGE_RETRY_MAX_ATTEMPTS = self._get_int_env_value(
            "SLIPPAGE_RETRY_MAX_ATTEMPTS", SLIPPAGE_RETRY_MAX_ATTEMPTS
        )
        self.DIRECT_SWAP_BUY_SLIPPAGE_BPS = self._get_optional_int_env_value(
            "DIRECT_SWAP_BUY_SLIPPAGE_BPS"
        )
        self.DIRECT_SWAP_SELL_SLIPPAGE_BPS = self._get_optional_int_env_value(
            "DIRECT_SWAP_SELL_SLIPPAGE_BPS"
        )
        self.DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS = self._get_optional_int_env_value(
            "DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS"
        )
        self.DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS = (
            self._get_optional_int_env_value(
                "DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS"
            )
        )
        self.JUPITER_SLIPPAGE_ERROR_CODES = [
            int(code) for code in JUPITER_SLIPPAGE_ERROR_CODES
        ]
        self.JUPITER_PERMANENT_PROGRAM_ERRORS = [
            int(code) for code in JUPITER_PERMANENT_PROGRAM_ERRORS
        ]

        # =====================================================================
        # JITO / HELIUS SENDER CONFIGURATION (MEV Protection)
        # =====================================================================
        # Master switch - when enabled, transactions are sent via Helius Sender
        # with Jito tips appended for MEV protection and faster inclusion.
        self.JITO_ENABLED = self._get_bool_env_value("JITO_ENABLED", False)

        # Helius Sender endpoint (regional options: ewr, lax, fra, sin)
        # See: https://docs.helius.dev/solana-apis/sending-transactions-on-solana
        self.HELIUS_SENDER_ENDPOINT = os.getenv(
            "HELIUS_SENDER_ENDPOINT", "https://ewr-sender.helius-rpc.com/fast"
        )

        # Tip percentile escalation per retry attempt (integrates with slippage retry)
        # Default: ["p50", "p50", "p75", "p95"] - start cheap, escalate as safety net
        # For T+15 post-chaos trading, we're not competing with HFT bots.
        jito_percentiles_raw = os.getenv("JITO_TIP_PERCENTILES", "p50,p50,p75,p95")
        self.JITO_TIP_PERCENTILES = [p.strip() for p in jito_percentiles_raw.split(",")]

        # Maximum tip as percentage of trade value (prevents excessive tips on large trades)
        # At 7x average exit multiple, even 5% is acceptable for high-conviction trades
        self.JITO_MAX_TIP_PCT = self._get_decimal_env_value(
            "JITO_MAX_TIP_PCT", Decimal("0.05")
        )

        # Minimum tip floor in lamports (0.00001 SOL = 10000 lamports)
        self.JITO_MIN_TIP_LAMPORTS = self._get_int_env_value(
            "JITO_MIN_TIP_LAMPORTS", 10000
        )

        # Cache TTL for Jito tip floor API responses (seconds)
        self.JITO_TIP_CACHE_TTL_SECONDS = self._get_int_env_value(
            "JITO_TIP_CACHE_TTL_SECONDS", 30
        )

        # Jito circuit breaker: suspend after N consecutive failures for M seconds
        # This allows auto-recovery unlike permanent disable on first failure
        self.JITO_CB_FAILURE_THRESHOLD = self._get_int_env_value(
            "JITO_CB_FAILURE_THRESHOLD", 3
        )
        self.JITO_CB_SUSPENSION_SECONDS = self._get_int_env_value(
            "JITO_CB_SUSPENSION_SECONDS", 60
        )

        # =====================================================================
        # ADVANCED/OPTIONAL OVERRIDES
        # =====================================================================

        # Test database (optional)
        self.TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")

        # Circuit breaker overrides (optional)
        self.JUPITER_CB_FAILURES = self._get_int_env_value(
            "JUPITER_CB_FAILURES", 5
        )  # Default circuit breaker failures
        self.JUPITER_CB_RECOVERY_SECONDS = self._get_int_env_value(
            "JUPITER_CB_RECOVERY_SECONDS",
            60,  # Default recovery seconds
        )
        self.COINGECKO_CB_FAILURES = self._get_int_env_value(
            "COINGECKO_CB_FAILURES", 5
        )  # Default circuit breaker failures
        self.COINGECKO_CB_RECOVERY_SECONDS = self._get_int_env_value(
            "COINGECKO_CB_RECOVERY_SECONDS",
            60,  # Default recovery seconds
        )

        # WebSocket robustness (v2)
        # WebSocket Robustness v2 Configuration (hardcoded - these are tuning constants)
        # Heartbeat
        self.WS_HEARTBEAT_INTERVAL = 30  # Heartbeat every 30 seconds
        self.WS_HEARTBEAT_TIMEOUT = 60  # Timeout after 60 seconds

        # Reconnection backoff
        self.WS_RECONNECT_BASE_DELAY = 1.0  # Initial reconnect delay in seconds
        self.WS_RECONNECT_MAX_DELAY = 300.0  # Max 5 minutes between retries
        self.WS_RECONNECT_JITTER_FACTOR = 0.2  # 20% jitter to avoid thundering herd
        self.WS_MAX_RECONNECT_ATTEMPTS = self._get_int_env_value(
            "WS_MAX_RECONNECT_ATTEMPTS", 8
        )

        # Lifecycle
        self.WS_MAX_CONNECTION_AGE = 86400  # Reconnect after 24 hours
        self.WS_PROACTIVE_RECONNECT_HOUR = 3  # Reconnect at 3 AM UTC

        # =====================================================================
        # COMPUTED/DERIVED VALUES
        # =====================================================================
        self.FEATURE_ORDER_PATH = os.path.join(self.MODEL_DIR, "feature_order.json")
        self.EMBEDDING_PARAMS_PATH = os.path.join(
            self.MODEL_DIR, "embedding_params.json"
        )

        # Parse Quote Token Addresses
        default_quote_tokens = self._get_default_quote_token_addresses()
        self.QUOTE_TOKEN_ADDRESSES_RAW = os.getenv(
            "QUOTE_TOKEN_ADDRESSES_RAW", ",".join(default_quote_tokens)
        )
        self.QUOTE_TOKEN_ADDRESSES = self._parse_and_validate_quote_tokens(
            default_quote_tokens
        )

        # Validate WS robustness config (fail fast)
        if self.WS_HEARTBEAT_TIMEOUT <= self.WS_HEARTBEAT_INTERVAL:
            raise ValueError(
                f"WS_HEARTBEAT_TIMEOUT ({self.WS_HEARTBEAT_TIMEOUT}) must be > WS_HEARTBEAT_INTERVAL ({self.WS_HEARTBEAT_INTERVAL})"
            )
        if not (0.0 <= float(self.WS_RECONNECT_JITTER_FACTOR) <= 1.0):
            raise ValueError(
                f"WS_RECONNECT_JITTER_FACTOR ({self.WS_RECONNECT_JITTER_FACTOR}) must be in [0.0, 1.0]"
            )
        if self.WS_MAX_RECONNECT_ATTEMPTS <= 0:
            raise ValueError(
                f"WS_MAX_RECONNECT_ATTEMPTS ({self.WS_MAX_RECONNECT_ATTEMPTS}) must be > 0"
            )
        if self.WS_SIDE_COLLECTOR_SHARD_COUNT <= 0:
            raise ValueError(
                f"WS_SIDE_COLLECTOR_SHARD_COUNT ({self.WS_SIDE_COLLECTOR_SHARD_COUNT}) must be > 0"
            )
        if self.WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD <= 0:
            raise ValueError(
                "WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD "
                f"({self.WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD}) must be > 0"
            )
        if self.ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS < 0:
            raise ValueError(
                "ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS "
                f"({self.ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS}) must be >= 0"
            )
        if self.ENHANCED_DISCOVERY_STALE_EVENT_SECONDS <= 0:
            raise ValueError(
                "ENHANCED_DISCOVERY_STALE_EVENT_SECONDS "
                f"({self.ENHANCED_DISCOVERY_STALE_EVENT_SECONDS}) must be > 0"
            )
        if self.ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS <= 0:
            raise ValueError(
                "ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS "
                f"({self.ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS}) must be > 0"
            )
        if self.ENHANCED_DISCOVERY_MAX_QUEUE_SIZE <= 0:
            raise ValueError(
                "ENHANCED_DISCOVERY_MAX_QUEUE_SIZE "
                f"({self.ENHANCED_DISCOVERY_MAX_QUEUE_SIZE}) must be > 0"
            )
        if self.ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS < 0:
            raise ValueError(
                "ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS "
                f"({self.ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS}) must be >= 0"
            )
        if self.SHARED_GETTRANSACTION_CONCURRENCY <= 0:
            raise ValueError(
                "SHARED_GETTRANSACTION_CONCURRENCY "
                f"({self.SHARED_GETTRANSACTION_CONCURRENCY}) must be > 0"
            )
        if self.SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS < 0:
            raise ValueError(
                "SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS "
                f"({self.SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS}) must be >= 0"
            )
        if self.SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES <= 0:
            raise ValueError(
                "SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES "
                f"({self.SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES}) must be > 0"
            )

        # ADR-103: Only monitor pools whose quote mint is in ALLOWED_MONITOR_QUOTE_TOKENS (escape hatch via env)
        self.MONITOR_ONLY_ALLOWED_QUOTES = self._get_bool_env_value(
            "MONITOR_ONLY_ALLOWED_QUOTES", True
        )
        _allowed_default = self._get_default_allowed_monitor_quote_tokens()
        # CSV allow-list of quote mints (defaults to USDC/WSOL/USD1); invalid/empty falls back to defaults
        _explicit_allowed_monitor_quotes = os.getenv("ALLOWED_MONITOR_QUOTE_TOKENS")
        self._allowed_monitor_quote_tokens_explicit = (
            _explicit_allowed_monitor_quotes is not None
        )
        if _explicit_allowed_monitor_quotes is None:
            self.ALLOWED_MONITOR_QUOTE_TOKENS_RAW = ",".join(_allowed_default)
        else:
            self.ALLOWED_MONITOR_QUOTE_TOKENS_RAW = _explicit_allowed_monitor_quotes
        # Parsed/validated allow-list used by orchestrator filtering (ADR-103)
        self.ALLOWED_MONITOR_QUOTE_TOKENS = self._parse_and_validate_mint_list(
            self.ALLOWED_MONITOR_QUOTE_TOKENS_RAW, _allowed_default
        )
        self.MONITOR_POOL_ADDRESS_ALLOWLIST_RAW = os.getenv(
            "MONITOR_POOL_ADDRESS_ALLOWLIST", ""
        )
        self.MONITOR_POOL_ADDRESS_ALLOWLIST = self._parse_optional_address_allowlist(
            self.MONITOR_POOL_ADDRESS_ALLOWLIST_RAW
        )
        self.POOL_ROLE_DUAL_WRITE_ENABLED = self._get_bool_env_value(
            "POOL_ROLE_DUAL_WRITE_ENABLED", True
        )
        self.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = self._get_bool_env_value(
            "SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT",
            True,
        )
        self.TOKEN_AGE_USE_RESOLVED_RISK_MINT = self._get_bool_env_value(
            "TOKEN_AGE_USE_RESOLVED_RISK_MINT",
            True,
        )

        # Diagnostics / feature flags (collectors)
        self.DIAGNOSE_VAULT_CLASSIFICATION = self._get_bool_env_value(
            "DIAGNOSE_VAULT_CLASSIFICATION", False
        )
        self.VOLUME_ALIGN_TO_BLOCKTIME = self._get_bool_env_value(
            "VOLUME_ALIGN_TO_BLOCKTIME", False
        )

        # Parse JSON maps
        self.EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP = self._get_json_map_env_value(
            "EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP", EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP
        )

        # ======================================================
        # Token Age Detection Configuration (see Token Age proto/plan)
        # ======================================================
        # Token age classification settings (hardcoded business rules & tuning)
        # Threshold for FRESH vs OLD classification (days). When base mint age
        # ≥ TOKEN_AGE_THRESHOLD_DAYS, TokenAgeVerifier classifies OLD and the
        # enrichment path may set potentially_established=true.
        self.TOKEN_AGE_THRESHOLD_DAYS = 7  # 7 days = fresh token threshold
        # Maximum pages to scan when searching for the first mint (100 tx/page).
        # Lower values reduce cost; if the first mint appears beyond this window,
        # the verifier may mark FRESH_UNVERIFIED (retry later) or SUSPICIOUS.
        self.MAX_TOKEN_AGE_FETCH_PAGES = 2  # Max 200 transactions to scan
        # Concurrency cap for token age RPC calls (hardcoded tuning constant)
        self.TOKEN_AGE_MAX_CONCURRENT_REQUESTS = 50  # Keep within RPC rate limits

        # Heuristic thresholds for suspicious detection.
        # Heuristic thresholds for mint position classification (hardcoded tuning constants)
        # If the first MintTo appears later than EXPECTED_MINT_POSITION, we
        # still classify by age. If later than SUSPICIOUS_MINT_POSITION, we mark
        # SUSPICIOUS (label‑only today; no status action).
        self.TOKEN_AGE_EXPECTED_MINT_POSITION = 10  # Info logging threshold
        self.TOKEN_AGE_SUSPICIOUS_MINT_POSITION = 50  # Mark as SUSPICIOUS if deeper

        # TTLs for retry behavior (seconds) - hardcoded tuning constants
        # Increase if verifying many fresh tokens; decrease if retry storms in high-activity periods
        self.TOKEN_AGE_TTL_FRESH_SECONDS = 7 * 86400  # 7 days for FRESH tokens
        self.TOKEN_AGE_TTL_UNKNOWN_SECONDS = 3600  # 1 hour retry after errors
        self.TOKEN_AGE_TTL_FRESH_UNVERIFIED_SECONDS = (
            900  # 15 min for unverified recent tokens
        )

        # Kill switch for age gating. When false, verifier operates in observe‑only
        # mode: metrics/logs are emitted, and pools remain ACTIVE regardless of
        # age classification. Useful for dry‑run and rollout.
        self.TOKEN_AGE_GATING_ENABLED = (
            os.getenv("TOKEN_AGE_GATING_ENABLED", "true").lower() == "true"
        )

        # =====================================================================
        # DEPRECATED - MARKED FOR REMOVAL
        # =====================================================================
        # MIN_PROB_THRESHOLD removed - live entry is now driven by conformal
        # acceptance plus the frozen ex-ante liquidity contract.

        # Stop-Loss Configuration (⚠️ CRITICAL: Read warnings before changing!)
        # WARNING: NEVER set to 0.0 - causes INSTANT SELLS on any price dip!
        # Safe values: 0.50-0.90 for protection, 0.99-1.00 to effectively disable
        # Default: 1.00 (DISABLED) - was 0.50 but too aggressive for volatile memecoins
        self.STOP_LOSS_PCT = self._get_decimal_env_value(
            "STOP_LOSS_PCT", Decimal(str(STOP_LOSS_PCT))
        )

        # =====================================================================
        # PERFORM VALIDATION
        # =====================================================================
        self._validate_config()
        self.STABLE_BUCKET_SHARES = self._get_stable_bucket_shares()
        self.ENABLED_STABLE_BUCKET_SHARES = self._get_enabled_stable_bucket_shares()
        self.ENABLED_STABLE_SETTLEMENT_MINTS = tuple(
            self.ENABLED_STABLE_BUCKET_SHARES.keys()
        )

    def _set_jupiter_urls(self):
        """Set Jupiter API URLs based on provider selection."""
        if self.JUP_PROVIDER == "JUP_V1":
            self.JUPITER_API_BASE_URL = JUPITER_V1_BASE_URL
        elif self.JUP_PROVIDER == "QNODE_V6_PUBLIC":
            self.JUPITER_API_BASE_URL = QUICKNODE_JUP_BASE_URL
            # Only warn about QuickNode public v6 when Jupiter-based routing is active.
            # When SWAP_PROVIDER=direct, trades use Helios' own direct swap builders
            # and do not rely on Jupiter for execution, so this warning is noisy.
            if self.SWAP_PROVIDER != "direct":
                config_logger.warning(
                    f"Using QuickNode public v6 at: {self.JUPITER_API_BASE_URL}. "
                    "Note: 0.2% platform fee applies on public endpoint."
                )
        else:
            config_logger.warning(
                f"Unknown JUP_PROVIDER: {self.JUP_PROVIDER}. Defaulting to Jupiter v1."
            )
            self.JUPITER_API_BASE_URL = JUPITER_V1_BASE_URL

    def _get_default_quote_token_addresses(self) -> List[str]:
        """Return the effective default quote-token universe for this runtime."""
        defaults = list(QUOTE_TOKEN_ADDRESSES_DEFAULT)
        if not self.ENABLE_SOL_INPUT:
            defaults = [mint for mint in defaults if mint != WSOL_MINT_ADDRESS]
        if not self.ENABLE_USD1_SETTLEMENT:
            defaults = [mint for mint in defaults if mint != USD1_MINT_ADDRESS]
        return defaults

    def _get_default_allowed_monitor_quote_tokens(self) -> List[str]:
        """Return the effective default monitor quote allow-list for this runtime."""
        defaults = list(ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT)
        if not self.ENABLE_SOL_INPUT:
            defaults = [mint for mint in defaults if mint != WSOL_MINT_ADDRESS]
        if not self.ENABLE_USD1_SETTLEMENT:
            defaults = [mint for mint in defaults if mint != USD1_MINT_ADDRESS]
        return defaults

    def _parse_and_validate_quote_tokens(self, default_list: List[str]) -> List[str]:
        """Parse and validate quote token addresses."""
        if not self.QUOTE_TOKEN_ADDRESSES_RAW:
            # Fall back to safe defaults to avoid corrupting main-token selection
            config_logger.warning(
                "QUOTE_TOKEN_ADDRESSES_RAW is empty. Falling back to QUOTE_TOKEN_ADDRESSES_DEFAULT."
            )
            return default_list

        valid_addresses = []
        raw_addresses = [
            addr.strip() for addr in self.QUOTE_TOKEN_ADDRESSES_RAW.split(",")
        ]

        for addr in raw_addresses:
            if SOLANA_ADDRESS_PATTERN.match(addr):
                valid_addresses.append(addr)
            else:
                config_logger.warning(
                    f"Invalid format for quote token address: '{addr}'. This address will be excluded."
                )

        if not valid_addresses:
            config_logger.critical(
                "All configured quote token addresses were invalid after format validation. "
                "Falling back to QUOTE_TOKEN_ADDRESSES_DEFAULT to preserve correctness."
            )
            return default_list

        return valid_addresses

    def _parse_and_validate_mint_list(
        self, raw: str, default_list: List[str]
    ) -> List[str]:
        """Parse and validate a CSV list of mint addresses; fallback to defaults if invalid/empty."""
        if not raw:
            config_logger.warning(
                "Empty allow-list for ALLOWED_MONITOR_QUOTE_TOKENS; using defaults."
            )
            return default_list
        items = [a.strip() for a in raw.split(",") if a.strip()]
        valid: List[str] = []
        for a in items:
            if SOLANA_ADDRESS_PATTERN.match(a):
                valid.append(a)
            else:
                config_logger.warning(
                    f"Invalid mint address in allow-list: '{a}' — ignoring."
                )
        if not valid:
            config_logger.warning(
                "ALLOWED_MONITOR_QUOTE_TOKENS resolved to empty set after validation; using defaults."
            )
            return default_list
        # Deduplicate while preserving order
        return list(dict.fromkeys(valid))

    def _parse_optional_address_allowlist(self, raw: str) -> List[str]:
        """Parse an optional CSV allow-list of pool addresses."""
        if not raw:
            return []

        valid: List[str] = []
        for address in [item.strip() for item in raw.split(",") if item.strip()]:
            if SOLANA_ADDRESS_PATTERN.match(address):
                valid.append(address)
            else:
                config_logger.warning(
                    "Invalid pool address in MONITOR_POOL_ADDRESS_ALLOWLIST: '%s' — ignoring.",
                    address,
                )
        return list(dict.fromkeys(valid))

    def _validate_config(self):
        """Validate configuration after loading."""
        # Critical validations (these will crash the app if missing)
        # Solscan no longer supported - PIPELINE_PROVIDER should be an RPC provider (helius, quicknode, etc.)

        if not self.DATABASE_URL:
            config_logger.critical(
                "Critical environment variable 'DATABASE_URL' is missing or empty after init."
            )
            raise ValueError(
                "Critical environment variable 'DATABASE_URL' is missing or empty after init."
            )

        # Trade size validations (warnings only)
        if self.FIXED_TRADE_SIZE_USD > 0:
            if self.FIXED_TRADE_SIZE_USD < self.MIN_TRADE_SIZE_USD:
                config_logger.warning(
                    f"⚠️ FIXED_TRADE_SIZE_USD (${self.FIXED_TRADE_SIZE_USD}) is below "
                    f"MIN_TRADE_SIZE_USD (${self.MIN_TRADE_SIZE_USD}). "
                    f"Fixed sizing will be rejected at runtime."
                )
            elif self.FIXED_TRADE_SIZE_USD > self.MAX_TRADE_SIZE_USD:
                config_logger.warning(
                    f"⚠️ FIXED_TRADE_SIZE_USD (${self.FIXED_TRADE_SIZE_USD}) exceeds "
                    f"MAX_TRADE_SIZE_USD (${self.MAX_TRADE_SIZE_USD}). "
                    f"Will be clamped to maximum."
                )

        if (
            not self.ENABLE_EXIT_MODEL_PREDICTIONS
            and self.TRADING_USE_LEGACY_EXIT_ENRICHMENT
        ):
            config_logger.warning(
                "TRADING_USE_LEGACY_EXIT_ENRICHMENT=true has no effect when "
                "ENABLE_EXIT_MODEL_PREDICTIONS=false."
            )

        negative_share_envs = [
            env_name
            for env_name, share in (
                ("USDC_SHARE_STABLE_BUCKET", self.USDC_SHARE_STABLE_BUCKET),
                ("USD1_SHARE_STABLE_BUCKET", self.USD1_SHARE_STABLE_BUCKET),
            )
            if share < Decimal("0")
        ]
        if negative_share_envs:
            raise ValueError(
                "Stable bucket shares must be non-negative: "
                + ", ".join(negative_share_envs)
            )

        enabled_stable_shares = self._get_enabled_stable_bucket_shares()
        enabled_share_sum = sum(enabled_stable_shares.values(), Decimal("0"))
        if abs(enabled_share_sum - Decimal("1.0")) > STABLE_SHARE_SUM_TOLERANCE:
            raise ValueError(
                "Enabled stable bucket shares must sum to 1.0 within tolerance; "
                f"got {enabled_share_sum} for enabled rails "
                f"{tuple(enabled_stable_shares.keys())}."
            )

        if self.USDC_SHARE_STABLE_BUCKET <= Decimal("0"):
            raise ValueError(
                "USDC_SHARE_STABLE_BUCKET must be positive because USDC remains an active stable settlement rail."
            )

        if self.ENABLE_USD1_SETTLEMENT and self.USD1_SHARE_STABLE_BUCKET <= Decimal(
            "0"
        ):
            raise ValueError(
                "ENABLE_USD1_SETTLEMENT=true requires USD1_SHARE_STABLE_BUCKET to be positive."
            )

        if self.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD < Decimal("0"):
            raise ValueError(
                "MIN_STABLECOIN_OPERATIONAL_FLOOR_USD must be non-negative."
            )

        if self.BANKROLL_RECONCILIATION_INTERVAL_SECONDS <= 0:
            raise ValueError(
                "BANKROLL_RECONCILIATION_INTERVAL_SECONDS must be positive."
            )

        if (
            self.DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS is not None
            and self.DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS < 0
        ):
            raise ValueError(
                "DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS must be non-negative."
            )

        if (
            self.SLIPPAGE_RETRY_ENABLED
            and self.SWAP_PROVIDER == "direct"
            and self.DIRECT_SWAP_SELL_SLIPPAGE_BPS is not None
        ):
            direct_sell_ceiling_bps = (
                self.DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS
                if self.DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS is not None
                else self.SLIPPAGE_RETRY_CEILING_BPS
            )
            if direct_sell_ceiling_bps < self.DIRECT_SWAP_SELL_SLIPPAGE_BPS:
                raise ValueError(
                    "SLIPPAGE_RETRY_ENABLED=true with SWAP_PROVIDER=direct requires "
                    "DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS or "
                    "SLIPPAGE_RETRY_CEILING_BPS to be >= "
                    "DIRECT_SWAP_SELL_SLIPPAGE_BPS."
                )

        if self.BANKROLL_DRIFT_WARN_ABS_USD < Decimal("0"):
            raise ValueError("BANKROLL_DRIFT_WARN_ABS_USD must be non-negative.")

        if self.BANKROLL_DRIFT_WARN_RATIO < Decimal("0"):
            raise ValueError("BANKROLL_DRIFT_WARN_RATIO must be non-negative.")

        if self.BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES <= 0:
            raise ValueError(
                "BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES must be positive."
            )

        if self.BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS <= 0:
            raise ValueError("BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS must be positive.")

        if self.BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD <= 0:
            raise ValueError(
                "BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD must be positive."
            )

        if self.LIVE_BUY_CAPITAL_SOURCE not in {"ledger", "wallet_reconciled"}:
            raise ValueError(
                "LIVE_BUY_CAPITAL_SOURCE must be one of: ledger, wallet_reconciled."
            )

        if self.REBALANCE_MIN_AMOUNT_USD > self.REBALANCE_MAX_AMOUNT_USD:
            raise ValueError(
                "REBALANCE_MIN_AMOUNT_USD cannot exceed REBALANCE_MAX_AMOUNT_USD."
            )

        if self.REBALANCE_FAILURE_BACKOFF_SECONDS <= 0:
            raise ValueError("REBALANCE_FAILURE_BACKOFF_SECONDS must be positive.")

        if (
            self.ENABLE_USD1_SETTLEMENT
            and self.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD > Decimal("0")
            and self.REBALANCE_MAX_AMOUNT_USD
            < self.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD
        ):
            raise ValueError(
                "MIN_STABLECOIN_OPERATIONAL_FLOOR_USD cannot exceed REBALANCE_MAX_AMOUNT_USD "
                "when USD1 settlement is enabled."
            )

        if (
            self.ENABLE_USD1_SETTLEMENT
            and self.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD > Decimal("0")
            and (
                self.USDC_SHARE_STABLE_BUCKET <= Decimal("0")
                or self.USD1_SHARE_STABLE_BUCKET <= Decimal("0")
            )
        ):
            raise ValueError(
                "MIN_STABLECOIN_OPERATIONAL_FLOOR_USD cannot be used with zero-share enabled stable rails."
            )

        if (
            not self.ENABLE_SOL_INPUT
            and WSOL_MINT_ADDRESS in self.QUOTE_TOKEN_ADDRESSES
        ):
            raise ValueError(
                "QUOTE_TOKEN_ADDRESSES cannot include WSOL when ENABLE_SOL_INPUT=false."
            )

        if (
            not self.ENABLE_SOL_INPUT
            and WSOL_MINT_ADDRESS in self.ALLOWED_MONITOR_QUOTE_TOKENS
        ):
            raise ValueError(
                "ALLOWED_MONITOR_QUOTE_TOKENS cannot include WSOL when ENABLE_SOL_INPUT=false."
            )

        if (
            self.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING
            and not self.ENABLE_SOL_INPUT
        ):
            raise ValueError(
                "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING requires ENABLE_SOL_INPUT=true."
            )

        if self.ENABLE_SOL_INPUT and not self.SOL_QUOTED_TRADING_USE_DIRECT_EXITS:
            raise ValueError(
                "ENABLE_SOL_INPUT=true requires "
                "SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true."
            )

        if (
            self.ENABLE_SOL_INPUT
            and not self.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING
        ):
            raise ValueError(
                "ENABLE_SOL_INPUT=true requires "
                "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=true."
            )

        if self.SOL_QUOTED_TRADING_USE_DIRECT_EXITS and not self.ENABLE_SOL_INPUT:
            raise ValueError(
                "SOL_QUOTED_TRADING_USE_DIRECT_EXITS requires ENABLE_SOL_INPUT=true."
            )

        if (
            self.SOL_QUOTED_TRADING_USE_DIRECT_EXITS
            and not self.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING
        ):
            raise ValueError(
                "SOL_QUOTED_TRADING_USE_DIRECT_EXITS requires "
                "SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=true."
            )

        if self.SOL_QUOTED_TRADING_USE_DIRECT_EXITS and self.SWAP_PROVIDER != "direct":
            raise ValueError(
                "SOL_QUOTED_TRADING_USE_DIRECT_EXITS requires SWAP_PROVIDER='direct'."
            )

        if (
            self.SOL_QUOTED_TRADING_USE_DIRECT_EXITS
            and WSOL_MINT_ADDRESS not in self.QUOTE_TOKEN_ADDRESSES
        ):
            raise ValueError(
                "SOL_QUOTED_TRADING_USE_DIRECT_EXITS requires QUOTE_TOKEN_ADDRESSES to include WSOL."
            )

        if (
            self.SOL_QUOTED_TRADING_USE_DIRECT_EXITS
            and WSOL_MINT_ADDRESS not in self.ALLOWED_MONITOR_QUOTE_TOKENS
        ):
            raise ValueError(
                "SOL_QUOTED_TRADING_USE_DIRECT_EXITS requires ALLOWED_MONITOR_QUOTE_TOKENS to include WSOL."
            )

        if (
            not self.ENABLE_USD1_SETTLEMENT
            and USD1_MINT_ADDRESS in self.QUOTE_TOKEN_ADDRESSES
        ):
            raise ValueError(
                "QUOTE_TOKEN_ADDRESSES cannot include USD1 when ENABLE_USD1_SETTLEMENT=false."
            )

        if (
            not self.ENABLE_USD1_SETTLEMENT
            and USD1_MINT_ADDRESS in self.ALLOWED_MONITOR_QUOTE_TOKENS
        ):
            raise ValueError(
                "ALLOWED_MONITOR_QUOTE_TOKENS cannot include USD1 when ENABLE_USD1_SETTLEMENT=false."
            )

    def _get_stable_bucket_shares(self) -> Dict[str, Decimal]:
        """Return configured stable-bucket shares for supported settlement rails."""
        return {
            USDC_MINT_ADDRESS: self.USDC_SHARE_STABLE_BUCKET,
            USD1_MINT_ADDRESS: self.USD1_SHARE_STABLE_BUCKET,
        }

    def _get_enabled_stable_bucket_shares(self) -> Dict[str, Decimal]:
        """Return configured stable-bucket shares for settlement rails enabled now."""
        shares: Dict[str, Decimal] = {USDC_MINT_ADDRESS: self.USDC_SHARE_STABLE_BUCKET}
        if self.ENABLE_USD1_SETTLEMENT:
            shares[USD1_MINT_ADDRESS] = self.USD1_SHARE_STABLE_BUCKET
        return shares

    # =========================================================================
    # HELPER METHODS
    # =========================================================================

    def _get_critical_env(self, key: str) -> str:
        """Get a required environment variable or raise an error."""
        value = os.getenv(key)
        if not value or not value.strip():
            raise ValueError(f"Critical environment variable {key} is not set")
        return value

    def _get_int_env_value(self, key: str, default: int) -> int:
        """Get integer environment variable with default."""
        raw_value = os.getenv(key)
        if raw_value is None:
            return default
        try:
            return int(raw_value)
        except ValueError:
            config_logger.error(
                f"Invalid integer value '{raw_value}' for environment variable '{key}'."
            )
            raise ValueError(
                f"Invalid integer value '{raw_value}' for environment variable '{key}'."
            )

    def _get_optional_int_env_value(self, key: str) -> int | None:
        """Get an optional integer environment variable."""
        raw_value = os.getenv(key)
        if raw_value is None or not raw_value.strip():
            return None
        try:
            return int(raw_value)
        except ValueError:
            config_logger.error(
                f"Invalid integer value '{raw_value}' for environment variable '{key}'."
            )
            raise ValueError(
                f"Invalid integer value '{raw_value}' for environment variable '{key}'."
            )

    def _get_decimal_env_value(self, key: str, default: Decimal) -> Decimal:
        """Get decimal environment variable with default."""
        raw_value = os.getenv(key)
        if raw_value is None:
            return default
        try:
            return Decimal(raw_value)
        except (ValueError, decimal.InvalidOperation):
            raise ValueError(
                f"Invalid Decimal value '{raw_value}' for env var '{key}'."
            )

    def _get_float_env_value(self, key: str, default: float) -> float:
        """Get float environment variable with default."""
        raw_value = os.getenv(key)
        if raw_value is None:
            return default
        try:
            return float(raw_value)
        except ValueError:
            raise ValueError(f"Invalid float value '{raw_value}' for env var '{key}'.")

    def _get_bool_env_value(self, key: str, default: bool) -> bool:
        """Get boolean environment variable with default."""
        return get_bool_env_value(key, default)

    def _get_json_map_env_value(
        self, key: str, default: Dict[str, float]
    ) -> Dict[str, float]:
        """Get JSON map environment variable with default."""
        raw_value = os.getenv(key)
        if raw_value is None:
            return default
        try:
            parsed = json.loads(raw_value)
            if not isinstance(parsed, dict):
                raise ValueError("Expected dictionary")
            return {str(k): float(v) for k, v in parsed.items()}
        except (json.JSONDecodeError, ValueError) as e:
            raise ValueError(f"Invalid JSON map format for {key}: {e}")

    def _get_json_list_env_value(self, key: str, default: List[Any]) -> List[Any]:
        """Get JSON list environment variable with default."""
        raw_value = os.getenv(key)
        if raw_value is None:
            return default
        try:
            parsed = json.loads(raw_value)
            if not isinstance(parsed, list):
                raise ValueError("Expected list")
            return parsed
        except (json.JSONDecodeError, ValueError) as e:
            raise ValueError(f"Invalid JSON list format for {key}: {e}")

    def _get_json_dict_env_value(
        self, key: str, default: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Get JSON dictionary environment variable with default."""
        raw_value = os.getenv(key)
        if raw_value is None:
            return default
        try:
            parsed = json.loads(raw_value)
            if not isinstance(parsed, dict):
                raise ValueError("Expected dictionary")
            return parsed
        except (json.JSONDecodeError, ValueError) as e:
            raise ValueError(f"Invalid JSON dict format for {key}: {e}")


# Create singleton instance
config = AppConfig()
