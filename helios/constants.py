# helios/constants.py
"""Domain constants that are fundamental to the system's behavior.

These are NOT configuration - they're core to the algorithms and architecture.
Changing these typically requires code changes elsewhere.
"""

# =============================================================================
# DATA PIPELINE CONSTANTS
# =============================================================================

# Collection intervals (seconds) - DO NOT CHANGE without understanding impact

# Batch sizes optimized for Postgres performance
BATCH_SIZE_POOL_TIMESERIES = 50
BATCH_SIZE_TOKEN_TIMESERIES = 100
BATCH_SIZE_AUTHORITY_EVENTS = 100

# Pool discovery thresholds

# Pipeline operational parameters
PIPELINE_LOCK_TIMEOUT_SECONDS = 300
POSITION_BOOST_TTL_MINUTES = 60

# Enrichment processing
ENRICHMENT_TASK_BATCH_SIZE = 50
ENRICHMENT_TASK_SLEEP_SECONDS = 15
ERROR_RETRY_BATCH_SIZE = 5

# Notification throttling

# =============================================================================
# ML MODEL CONSTANTS
# =============================================================================

# These are tied to model training - changing them breaks the models

# Exit bucket boundaries from model training - DO NOT MODIFY
EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP = {
    "0": 20.0,  # Low confidence = moonshot (20x)
    "1": 4.0,  # Medium confidence = 4x
    "2": 8.0,  # High confidence = 8x
}

# Prediction time windows
PREDICTION_FRONTIER_MIN_AGE_MINUTES = 15
PREDICTION_FRONTIER_MAX_AGE_MINUTES = 60
PREDICTION_EXIT_MIN_AGE_MINUTES = 30
PREDICTION_EXIT_MAX_AGE_MINUTES = 90
PREDICTION_HEARTBEAT_INTERVAL_SECONDS = 600

# Default query limits
DEFAULT_PREDICTION_QUERY_LIMIT = 100
FRONTIER_CUTOFF_FRESHNESS_SECONDS = 60

# Prediction worker runtime parameters
# These are set once and treated as domain constants (not per-env tuning)
FRONTIER_WORKER_SLEEP_INTERVAL = 1  # seconds between scans
FRONTIER_WORKER_BATCH_SIZE = 50  # candidates per batch
EXIT_WORKER_SLEEP_INTERVAL = 10  # seconds between scans
EXIT_WORKER_BATCH_SIZE = 100  # candidates per batch

# Prediction worker backoff behavior (disabled by default to preserve test expectations)

# =============================================================================
# CIRCUIT BREAKER DEFAULTS
# =============================================================================

CB_HALF_OPEN_MAX_SUCCESSES = 1

# Service-specific circuit breaker settings (can override via env if needed)

# =============================================================================
# API CONSTANTS
# =============================================================================

# API URLs - These rarely change
JUPITER_V1_BASE_URL = "https://lite-api.jup.ag/swap/v1"
QUICKNODE_JUP_BASE_URL = "https://public.jupiterapi.com"


# =============================================================================
# HELIUS RPC CONSTANTS (Additive; used when PIPELINE_PROVIDER=helius)
# =============================================================================


class HeliusRPC:
    """Helius RPC constants and configuration (defaults).

    These values are safe defaults; override via environment in AppConfig if needed.
    """

    # Endpoints
    MAINNET_RPC = "https://mainnet.helius-rpc.com"
    MAINNET_WSS = "wss://mainnet.helius-rpc.com"
    ENHANCED_API_BASE = "https://api-mainnet.helius-rpc.com/v0"

    # Rate Limits (per second)
    RPC_RATE_LIMIT = 100  # Requests per second
    ENHANCED_API_RATE_LIMIT = 25  # Requests per second
    WS_CONNECTIONS_LIMIT = 10  # Concurrent WebSocket connections

    # Timeouts
    RPC_TIMEOUT_SECONDS = 30
    WS_PING_INTERVAL_SECONDS = 20
    WS_RECONNECT_DELAY_SECONDS = 5

    # Batch Sizes
    GET_MULTIPLE_ACCOUNTS_BATCH = 100  # Max accounts per call

    # Collection Intervals
    SLOT_TRACKER_UPDATE_SECONDS = 5
    PIPELINE_INTERVAL_SECONDS = 15  # Wall-clock aligned cycle cadence

    # Data Retention
    SLOT_CACHE_SIZE = 10000  # Number of slots to cache
    DISCOVERY_DEDUP_TTL_SECONDS = 3600  # 1 hour

    # Monitoring Thresholds
    MAX_SLOT_LAG = 100  # Slots behind tip


# =============================================================================
# TRADING ENGINE CONSTANTS
# =============================================================================

# Blockchain specifics
USDC_MINT_ADDRESS = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
# Common quote tokens used across the system
USDT_MINT_ADDRESS = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
NATIVE_SOL_MINT_ADDRESS = "So11111111111111111111111111111111111111111"
WSOL_MINT_ADDRESS = "So11111111111111111111111111111111111111112"
SOL_TRANSFER_MINTS = frozenset({NATIVE_SOL_MINT_ADDRESS, WSOL_MINT_ADDRESS})
# World Liberty Financial USD (USD1)
USD1_MINT_ADDRESS = "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB"
# Backwards-compatible alias for WSOL mint (some call sites use WSOL_ADDRESS)
WSOL_ADDRESS = WSOL_MINT_ADDRESS

USDC_DECIMALS = 6
USDT_DECIMALS = 6
USD1_DECIMALS = 6
SOL_DECIMALS = 9
LAMPORTS_PER_SOL = 10**9

# WS1 market-data pricing treats only these mints as direct USD. Keep this
# narrower than the broader quote/base-currency lists used elsewhere.
WS1_DIRECT_USD_MINT_ADDRESSES = frozenset(
    (
        USDC_MINT_ADDRESS,
        USD1_MINT_ADDRESS,
    )
)

# Multi-pool SOL/USD oracle committee (multi-protocol + direct-USD)
ORACLE_COMMITTEE_POOLS = (
    "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2",  # Raydium V4 SOL/USDC (~$3.5M TVL)
    "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv",  # Raydium CLMM SOL/USDC (~$5M TVL)
    "8Pm2kZpnxD3hoMmt4bjStX2Pw2Z9abpbHzZxMPqxPmie",  # Meteora DAMM v2 SOL/USDC (~$7M TVL)
    "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE",  # Orca Whirlpool SOL/USDC (~$36M TVL)
    "AQAGYQsdU853WAKhXM79CgNdoyhrRwXvYHX6qrDyC1FS",  # Raydium CLMM WSOL/USD1 (chosen direct-USD lane)
)

# Raydium AMM Program IDs (mainnet)
# Raydium program IDs (mainnet) - these are immutable blockchain facts
RAYDIUM_V4_PROGRAM_DEFAULT = "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"
RAYDIUM_CLMM_PROGRAM_DEFAULT = (
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK"  # Raydium CLMM
)
RAYDIUM_CPMM_PROGRAM_DEFAULT = (
    "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C"  # Raydium CPMM
)

# Standard Raydium pool creation fee recipient (mainnet)
RAYDIUM_CREATION_FEE_RECIPIENT_DEFAULT = "7YttLkHDoNj9wyDur5pM1ejNaAvT9X4eqaYcHQqtj2G5"

# Meteora DAMM v2 program (mainnet)
METEORA_DAMM_V2_PROGRAM_DEFAULT = "cpamdpZCGKUy5JxQXB4dcpGPiikHawvSWAd6mEn1sGG"

# Pump.fun AMM program (mainnet)
PUMPSWAP_AMM_PROGRAM_DEFAULT = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
# Orca Whirlpool program (mainnet) - concentrated liquidity
ORCA_WHIRLPOOL_PROGRAM_DEFAULT = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc"

# Production-standard quote tokens for main-token determination and pool
# discovery. The intended live quote universe is USDC + WSOL + USD1.
QUOTE_TOKEN_ADDRESSES_DEFAULT = [
    USDC_MINT_ADDRESS,  # USDC
    WSOL_MINT_ADDRESS,  # SOL/WSOL
    USD1_MINT_ADDRESS,  # World Liberty Financial USD (USD1)
]

# Default allow-list for monitoring (ADR-103). This mirrors the intended live
# quote universe rather than broader historical base-currency handling.
ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT = [
    USDC_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
]

# SPL Token program IDs (canonical)
#
# What: Canonical Solana program IDs for the SPL Token programs.
#  - TOKEN_PROGRAM_ID    → SPL Token Program (legacy v1, a.k.a. Tokenkeg…)
#  - TOKEN_2022_PROGRAM_ID → SPL Token-2022 Program (extension-enabled, a.k.a. TokenzQd…)
#
# Why: Used for account-owner classification to distinguish SPL token accounts
# (vaults) from other account types during on-chain decoding. For example, the
# pool snapshotter requires vault accounts to be owned by one of these programs
# before parsing the amount at offset 64..72.
#
# Source/Reference:
#  - SPL Token (v1): https://spl.solana.com/token
#  - Token-2022:     https://spl.solana.com/token-2022
#  - Program IDs are fixed/canonical across clusters; do not override via env.
#
# Note: These are domain constants (not configuration). Changing them will break
# core parsing/classification logic; only update if upstream Solana/SPL changes.
TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"

# Transaction parameters
MAX_SLIPPAGE_BPS = 50  # Default max slippage (0.5%)
MAX_EXIT_SLIPPAGE_BPS = 100  # 1% for exits

# Jupiter API parameters
JUPITER_API_TIMEOUT_SECONDS = 30.0
JUPITER_MAX_RETRIES = 3
JUPITER_BACKOFF_CAP_SECONDS = 8.0
JUPITER_SLIPPAGE_ERROR_CODES = [
    "6001",
    "6017",
    "6004",
]  # SlippageExceeded, ExactOutNotMatched, PumpSwap ExceededSlippage
JUPITER_PERMANENT_PROGRAM_ERRORS = ["6014", "6008"]  # Invalid state, Config errors

# Priority fees (Solana)


# Slippage retry configuration (now implemented in trading worker)
# These serve as defaults when not configured via environment
SLIPPAGE_RETRY_ENABLED = False
SLIPPAGE_RETRY_MAX_ATTEMPTS = 4
SLIPPAGE_RETRY_STEP_BPS = 50
SLIPPAGE_RETRY_BASE_BPS = (
    50  # Starting slippage for retry attempts (defaults to MAX_SLIPPAGE_BPS)
)
SLIPPAGE_RETRY_CEILING_BPS = 300  # Maximum slippage allowed during retries


# =============================================================================
# POSITION MANAGEMENT CONSTANTS
# =============================================================================

# Position lifecycle
POSITION_COOLDOWN_MINUTES = 120
POSITION_CLOSE_GRACE_PERIOD_MINUTES = 15
EXIT_WINDOW_MINUTES = 30
MAX_EXIT_RETRIES = 3
POSITION_STATUS_EXIT_AMBIGUOUS = "EXIT_AMBIGUOUS"

# Position monitoring
OPEN_POSITION_STATE_FLOOR = "ACTIVE"
OPEN_POSITION_STATE_FLOOR_ENABLED = True
PRICE_MONITOR_BATCH_SIZE = 50
PRICE_MONITOR_TASK_SLEEP_SECONDS = 2

# =============================================================================
# TRADING WORKER CONSTANTS
# =============================================================================

TRADING_WORKER_BATCH_SIZE = 10
TRADING_WORKER_ERROR_SLEEP_SECONDS = 60
TRADING_WORKER_SLEEP_AFTER_BATCH = 1.0
TRADING_WORKER_SLEEP_EMPTY_BATCH = 1.0
TRADING_ERROR_RETRY_INTERVAL_MINUTES = 5

# Freshness thresholds
PREDICTION_FRESHNESS_THRESHOLD_SECONDS = 300
LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS = 300
# PriceResolver snapshot TTL; stricter than LIQUIDITY_FRESHNESS_THRESHOLD_SECONDS,
# which bounds the monitor's own price cache.
PRICE_RESOLVER_FRESHNESS_TTL_SECONDS = 60
STALE_CLAIM_TIMEOUT_MINUTES = 10

# Execution intent tracking (HELIOS-098: crash recovery)
INTENT_RECONCILIATION_TIMEOUT_SECONDS = 300  # 5 minutes to verify on-chain
MAINTENANCE_UNKNOWN_VERIFICATION_TIMEOUT_SECONDS = (
    900  # 15 minutes before escalating stuck unknown
)

# Service intervals
TRADING_HEARTBEAT_INTERVAL_SECONDS = 600
TRADING_REAPER_RUN_INTERVAL_SECONDS = 300

# Cache TTLs
BANKROLL_CACHE_TTL_SECONDS = 2.0
TRADING_PRICE_CACHE_TTL_SECONDS = 30

# =============================================================================
# SECURITY CHECK CONSTANTS
# =============================================================================

# In-house security check defaults (replaces external providers)
# Hard exploits list used for logging/metrics only

# =============================================================================
# PRICE ORACLE CONSTANTS
# =============================================================================


# =============================================================================
# DATABASE CONSTANTS
# =============================================================================


# =============================================================================
# MONITORING CONSTANTS
# =============================================================================

METRICS_HTTP_HOST = "0.0.0.0"
METRICS_HTTP_PORT = 9000

# Usage monitoring toggles

# =============================================================================
# TESTING CONSTANTS
# =============================================================================

LOG_LEVEL_DEFAULT = "INFO"

# =============================================================================
# MODEL PATHS (relative to MODEL_DIR)
# =============================================================================


# =============================================================================
# DEPRECATED - TO BE REMOVED
# =============================================================================

# These are marked for removal in future versions
# MIN_PROB_THRESHOLD removed - using conformal prediction with hardcoded 0.5 guard

# Stop-Loss Configuration
# ⚠️ WARNING: NEVER set STOP_LOSS_PCT to 0.0 - this will cause INSTANT SELLS!
# Safe values:
#   - 0.50 = 50% stop-loss (aggressive protection, may trigger often in volatile markets)
#   - 0.75 = 75% stop-loss (moderate protection)
#   - 0.90 = 90% stop-loss (emergency protection only)
#   - 0.99 = 99% stop-loss (near-total loss protection)
#   - 1.00 = DISABLED (position can go to zero without triggering stop)
# How it works: stop_price = entry_price × (1 - STOP_LOSS_PCT)
# Example: If STOP_LOSS_PCT = 0.50, stop triggers when price drops 50% from entry
STOP_LOSS_PCT = 1.00  # Currently DISABLED (was 0.50 - too volatile for memecoins)
