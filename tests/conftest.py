# tests/conftest.py
"""
Shared pytest fixtures for Helios test suite.

Fixture Categories:
- Configuration: mock_app_config, test_app_config
- Mock DALs: mock_pipeline_dal, mock_trading_dal, mock_prediction_dal, mock_reaper_dal
- External Clients: mock_helius_client, mock_rpc_client, mock_jupiter_client
- Trading Components: mock_bankroll, mock_registry, mock_trade_executor
- Sample Data: sample_pool_data, sample_token_data, sample_prediction_data
- Time Helpers: frozen_time, aligned_window_time

Last updated: 2024-12-16
"""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest
import pytest_asyncio
from freezegun import freeze_time

# Import actual types from the codebase for proper mocking
from helios.config import AppConfig
from helios.constants import (
    JUPITER_PERMANENT_PROGRAM_ERRORS,
    JUPITER_SLIPPAGE_ERROR_CODES,
    SLIPPAGE_RETRY_CEILING_BPS,
    SLIPPAGE_RETRY_MAX_ATTEMPTS,
    SLIPPAGE_RETRY_STEP_BPS,
    USDC_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
    RAYDIUM_V4_PROGRAM_DEFAULT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    MAX_SLIPPAGE_BPS,
    SOL_DECIMALS,
    USDC_DECIMALS,
)
from helios.database.reaper import ReaperDataAccess
from helios.trading.result_types import (
    PositionCreated,
    ReservationCommitted,
    ReservationRolledBack,
)
from tests.test_isolation_utils import cancel_leaked_tasks, snapshot_asyncio_tasks


# ============================================================================
# CONFIGURATION FIXTURES
# ============================================================================


@pytest.fixture
def mock_app_config():
    """Mock AppConfig with shared defaults aligned to current AppConfig fields."""
    config = MagicMock(spec=AppConfig)

    # Core settings mirrored from current AppConfig defaults
    config.DATABASE_URL = "postgresql://test:test@localhost:5432/test"
    config.TEST_DATABASE_URL = "postgresql://test:test@localhost:5432/test"

    # Pipeline settings
    config.PIPELINE_PROVIDER = "helius"
    config.HELIUS_API_KEY = "test-key"
    config.HELIUS_RPC_URL = "https://test.helius-rpc.com"
    config.HELIUS_WSS_URL = "wss://test.helius-rpc.com"
    config.HELIUS_ENHANCED_API_BASE = "https://api-mainnet.helius-rpc.com/v0"
    config.COINGECKO_API_KEY = None
    config.COINGECKO_API_BASE_URL = "https://api.coingecko.com/api/v3"
    config.ENABLE_PIPELINE_WRITE_META = False
    config.SIDE_COLLECTOR_SYNC_CONCURRENCY = 25
    config.SIDE_COLLECTOR_SYNC_ADD_CAP = 250
    config.SIDE_COLLECTOR_SYNC_REMOVE_CAP = 500
    config.VOLUME_GETTX_CONCURRENCY = 15

    # Trading settings
    config.TRADING_ENABLED = False
    config.TRADING_DRY_RUN = True
    config.TRADING_WALLET_PRIVATE_KEY = None
    config.ENABLE_EXIT_MODEL_PREDICTIONS = False
    config.FRONTIER_RUNTIME_FAMILY = "legacy_prediction_set"
    config.FRONTIER_RUNTIME_METADATA_PATH = (
        "/tmp/pumpswap_t2min_bin4x_v1.0.0.metadata.json"
    )
    config.PREDICTION_FUNNEL_ARTIFACT_NAME = "decision_funnel_v1_manifest"
    config.PREDICTION_FUNNEL_ARTIFACT_VERSION = "1.0.0"
    config.FRONTIER_MODEL_ARTIFACT_NAME = "frontier_model_xgb_buy_v1"
    config.FRONTIER_CALIBRATION_ARTIFACT_NAME = (
        "frontier_threshold_gate_xgb_raw_balanced_040_v1"
    )
    config.FRONTIER_MODEL_VERSION = "v1.0"
    config.FRONTIER_WINDOW_MINUTES = 15
    config.FRONTIER_USE_FAISS = False
    config.FAISS_INDEX_VERSION = "v1.0"
    config.FAISS_LABELS_VERSION = "v1.0"
    config.FEATURE_ORDER_PATH = "/tmp/feature_order.json"
    config.EMBEDDING_PARAMS_PATH = "/tmp/embedding_params.json"
    config.EXIT_MODEL_VERSION = "v1.0"
    config.PREDICTION_WORKER_BACKOFF_ENABLED = False
    config.PREDICTION_WORKER_BACKOFF_BASE_SECONDS = 60
    config.PREDICTION_WORKER_BACKOFF_CAP_SECONDS = 600
    config.PREDICTION_WORKER_CB_ENABLED = False
    config.PREDICTION_WORKER_CB_FAIL_THRESHOLD = 10
    config.PRIORITY_LEVEL = "veryHigh"
    config.PRIORITY_FEE_MAX_LAMPORTS = 10_000_000
    config.PRIORITY_FEE_LAMPORTS = 0
    config.JUP_PROVIDER = "QNODE_V6_PUBLIC"
    config.SWAP_PROVIDER = "direct"
    config.SLIPPAGE_RETRY_ENABLED = False
    config.SLIPPAGE_RETRY_BASE_BPS = MAX_SLIPPAGE_BPS
    config.SLIPPAGE_RETRY_STEP_BPS = SLIPPAGE_RETRY_STEP_BPS
    config.SLIPPAGE_RETRY_CEILING_BPS = SLIPPAGE_RETRY_CEILING_BPS
    config.SLIPPAGE_RETRY_MAX_ATTEMPTS = SLIPPAGE_RETRY_MAX_ATTEMPTS
    config.DIRECT_SWAP_BUY_SLIPPAGE_BPS = None
    config.DIRECT_SWAP_SELL_SLIPPAGE_BPS = None
    config.DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS = None
    config.DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS = None
    config.JUPITER_SLIPPAGE_ERROR_CODES = {
        int(code) for code in JUPITER_SLIPPAGE_ERROR_CODES
    }
    config.JUPITER_PERMANENT_PROGRAM_ERRORS = {
        int(code) for code in JUPITER_PERMANENT_PROGRAM_ERRORS
    }
    config.TRADING_USE_LEGACY_EXIT_ENRICHMENT = False
    config.ENABLE_SOL_INPUT = True
    config.ENABLE_USD1_SETTLEMENT = True
    config.ENABLED_STABLE_BUCKET_SHARES = {
        USDC_MINT_ADDRESS: Decimal("0.50"),
        USD1_MINT_ADDRESS: Decimal("0.50"),
    }
    config.ENABLED_STABLE_SETTLEMENT_MINTS = (
        USDC_MINT_ADDRESS,
        USD1_MINT_ADDRESS,
    )
    config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD = Decimal("0.0")
    config.LIVE_BUY_CAPITAL_SOURCE = "ledger"
    config.USDC_SHARE_STABLE_BUCKET = Decimal("0.50")
    config.USD1_SHARE_STABLE_BUCKET = Decimal("0.50")
    config.VALIDATION_HARNESS_MODE = False
    config.SKIP_PREDICTION_TIME_WINDOW = False
    config.SKIP_LIQUIDITY_FRESHNESS_CHECK = False
    config.SKIP_PRICE_FRESHNESS_CHECK = False
    config.MIN_TRADE_SIZE_USD = Decimal("10.0")
    config.MAX_TRADE_SIZE_USD = Decimal("1000.0")
    config.MIN_RESERVE_CAPITAL_USD = Decimal("10.0")
    config.MIN_LIQ_USD = Decimal("1000.0")
    config.ENTRY_ELIGIBILITY_MIN_LIQUIDITY_USD = Decimal("5000.0")
    config.S1_TARGET_MULTIPLE = Decimal("4.0")
    config.S1_MAX_HOLD_HOURS = 6
    config.SOL_USD_FALLBACK_DISPLAY = Decimal("200.0")

    # Discovery flags (from current config)
    config.ENABLE_DISCOVERY_RAYDIUM_V4 = True
    config.ENABLE_DISCOVERY_RAYDIUM_CLMM = False
    config.ENABLE_DISCOVERY_RAYDIUM_CPMM = False
    config.ENABLE_DISCOVERY_METEORA_DAMM_V2 = False
    config.ENABLE_DISCOVERY_PUMPSWAP_AMM = False
    config.POOL_ROLE_DUAL_WRITE_ENABLED = False
    config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT = False
    config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = False
    config.MONITOR_POOL_ADDRESS_ALLOWLIST = []

    # Orchestrator caches/state
    config.DECODER_PROBE_TTL_SECONDS = 1800
    config.DECIMALS_CACHE_MAX_SIZE = 1000
    config.PROBE_CACHE_MAX_SIZE = 1000

    # Reaper defaults (disabled for unit tests unless explicitly enabled)
    config.REAPER_ENABLED = False
    config.REAPER_DRY_RUN = True
    config.REAPER_LIQUIDITY_THRESHOLD_USD = Decimal("50.0")
    config.REAPER_GRACE_MINUTES = 31
    config.REAPER_CONSEC_WINDOWS = 8
    config.REAPER_LOOKBACK_WINDOWS = 40
    config.REAPER_MIN_VALID_SAMPLES = 20

    # Labeller defaults (disabled by default; dry-run when explicitly enabled)
    config.LABELLER_ENABLED = False
    config.LABELLER_DRY_RUN = True
    config.LABELLER_INTERVAL_SECONDS = 60
    config.LABELLER_BATCH_SIZE = 100
    config.LABELLER_MAX_AGE_HOURS = 4
    config.LABELLER_RE_EVAL_INTERVAL_SECONDS = 60
    config.SCAM_GATE_ENABLED = False
    config.SCAM_GATE_ENABLE_BLACKLIST_CREATOR = True
    config.SCAM_GATE_ENABLE_SUPPLY_OUTSIDE_POOL = True
    config.SCAM_GATE_ENABLE_SAME_SLOT_WHALE = True
    config.SCAM_GATE_ENABLE_SAME_SLOT_COORDINATED = True
    config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION = ""
    config.SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO = Decimal("0.10")
    config.SCAM_GATE_SUPPLY_EVIDENCE_RATIO = Decimal("0.20")
    config.SCAM_GATE_SAME_SLOT_WINDOW_SLOTS = 2
    config.SCAM_GATE_SAME_SLOT_WHALE_USD = Decimal("10000")
    config.SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS = 3
    config.SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD = Decimal("3000")
    config.SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON = Decimal("0.05")
    config.CREATOR_FUNDING_RUNNER_ENABLED = False
    config.CREATOR_FUNDING_ACTION_ENABLED = False
    config.CREATOR_FUNDING_PREDICTION_GUARD_ENABLED = False
    config.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION = ""
    config.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH = ""
    config.CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION = "v1"
    config.CREATOR_FUNDING_PROBE_CONTRACT_VERSION = "v1"
    config.CREATOR_FUNDING_POLICY_CONTRACT_VERSION = "v1"
    config.CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION = "v1"
    config.CREATOR_FUNDING_PROGRAM_ALLOWLIST = [PUMPSWAP_AMM_PROGRAM_DEFAULT]
    config.CREATOR_FUNDING_POLL_INTERVAL_SECONDS = 60
    config.CREATOR_FUNDING_JOB_BATCH_SIZE = 25
    config.CREATOR_FUNDING_MAX_CONCURRENCY = 2
    config.CREATOR_FUNDING_TRANSFER_BACKEND = "get-transfers-by-address"
    config.CREATOR_FUNDING_WALLET_API_RPS = Decimal("2")
    config.CREATOR_FUNDING_MAX_HOPS = 2
    config.CREATOR_FUNDING_MAX_WALLETS_PER_PROBE = 25
    config.CREATOR_FUNDING_MAX_EDGES_PER_WALLET = 100
    config.CREATOR_FUNDING_MAX_TRANSFER_PAGES = 20
    config.CREATOR_FUNDING_TRANSFER_PAGE_SIZE = 100
    config.CREATOR_FUNDING_MIN_LAMPORTS = 1_000_000_000
    config.CREATOR_FUNDING_PRE_LAUNCH_LOOKBACK_SECONDS = 86_400
    config.CREATOR_FUNDING_TRIGGER_MIN_INIT_SOL_LAMPORTS = 500_000_000
    config.CREATOR_FUNDING_JOB_LOCK_TTL_SECONDS = 900
    config.CREATOR_FUNDING_EMIT_POOL_LABEL_MIRROR = False

    # Lifecycle settings
    config.ACTIVE_DURATION_MINUTES = 15
    config.EARLY_COOLDOWN_DURATION_MINUTES = 15
    config.LATE_COOLDOWN_DURATION_MINUTES = 30

    # Other common settings
    config.LOG_LEVEL = "INFO"
    config.ENABLE_NOTIFICATIONS = False
    config.METRICS_ENABLED = True
    config.METRICS_HTTP_HOST = "0.0.0.0"
    config.METRICS_HTTP_PORT = 9000
    config.TRADING_METRICS_HTTP_PORT = None
    config.PREDICTION_METRICS_HTTP_PORT = None
    config.RPC_METRICS_HTTP_PORT = None
    config.WALLET_BALANCE_CACHE_TTL_SECONDS = 15

    return config


@pytest.fixture
def test_app_config():
    """Real AppConfig instance for integration tests.

    Note: This will load from actual environment variables.
    Override specific values as needed in your tests.
    """
    return AppConfig()


# ============================================================================
# ASYNC TEST ISOLATION
# ============================================================================


@pytest_asyncio.fixture(autouse=True)
async def _async_task_leak_guard(request: pytest.FixtureRequest):
    """Cancel leaked asyncio tasks after each async test.

    Opt-out with: `@pytest.mark.allow_background_tasks`.
    """
    if request.node.get_closest_marker("allow_background_tasks"):
        yield
        return

    snapshot = snapshot_asyncio_tasks()
    yield
    await cancel_leaked_tasks(snapshot)


# ============================================================================
# DATABASE ACCESS LAYER (DAL) MOCKS
# ============================================================================


@pytest.fixture
def mock_db_core():
    """Mock DbCore for database connection management."""
    mock = MagicMock()
    mock.test_connection = AsyncMock(return_value=True)

    # Mock transaction context manager. The session must support `await
    # session.execute(...)` because Phase 3 reconciliation issues per-row
    # SAVEPOINT/RELEASE/ROLLBACK SQL directly against the session (C2
    # hardening). Tests that need to assert savepoint behavior override
    # `session.execute` with a tighter side_effect.
    session = MagicMock()
    session.execute = AsyncMock(return_value=None)
    async_cm = MagicMock()
    async_cm.__aenter__ = AsyncMock(return_value=session)
    async_cm.__aexit__ = AsyncMock(return_value=None)
    mock.transaction_session.return_value = async_cm

    return mock


@pytest.fixture
def mock_pipeline_dal():
    """Mock PipelineDataAccess for data pipeline tests."""
    mock = AsyncMock()

    # Common pipeline methods
    mock.get_pools_by_status = AsyncMock(return_value=[])
    mock.store_pool_timeseries_batch = AsyncMock(return_value=None)
    mock.insert_discovered_pool = AsyncMock(return_value=True)
    mock.update_pool_status = AsyncMock(return_value=True)
    mock.get_pipeline_boost_flag = AsyncMock(return_value=None)

    return mock


@pytest.fixture
def mock_trading_dal():
    """Mock TradingDataAccess for trading service tests."""
    mock = AsyncMock()

    # Common trading methods
    mock.get_unprocessed_predictions = AsyncMock(return_value=[])
    mock.claim_predictions = AsyncMock(return_value=[])
    mock.update_security_result = AsyncMock(return_value=None)
    mock.mark_prediction_blocked = AsyncMock(return_value=None)
    mock.clear_claims_and_mark_processed = AsyncMock(return_value=None)

    # Transaction support
    async_cm = MagicMock()
    async_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    async_cm.__aexit__ = AsyncMock(return_value=None)
    mock.transaction_session.return_value = async_cm

    return mock


@pytest.fixture
def mock_prediction_dal():
    """Mock PredictionDataAccess for prediction service tests."""
    mock = AsyncMock()

    # Common prediction methods
    mock.get_frontier_candidates = AsyncMock(return_value=[])
    mock.save_prediction = AsyncMock(return_value=True)
    mock.get_signal = AsyncMock(return_value=None)

    # Compatibility for sync components (e.g., ModelLoader)
    mock._execute_query = MagicMock(return_value=None)

    return mock


@pytest.fixture
def mock_reaper_dal():
    """Mock ReaperDataAccess for reaper/undertaker tests."""
    mock = create_autospec(ReaperDataAccess, instance=True, spec_set=True)

    mock.reap_manual.return_value = []
    mock.get_labelled_candidates.return_value = []
    mock.reap_coordinated_pattern.return_value = True
    mock.find_reapable_by_liquidity.return_value = []
    mock.reap_by_liquidity.return_value = []
    mock.reap_by_addresses.return_value = []
    mock.get_creator_funding_risk_candidates.return_value = []
    mock.reap_creator_funding_risk.return_value = []

    return mock


# ============================================================================
# EXTERNAL CLIENT MOCKS
# ============================================================================


@pytest.fixture
def mock_helius_client():
    """Mock HeliusClient for RPC operations."""
    mock = AsyncMock()

    mock.get_multiple_accounts = AsyncMock(return_value={})
    mock.get_transaction = AsyncMock(return_value=None)
    mock.get_slot = AsyncMock(return_value=100_000_000)

    return mock


@pytest.fixture
def mock_rpc_client():
    """Mock RpcClient for Solana RPC operations."""
    mock = AsyncMock()

    mock.get_multiple_accounts_info = AsyncMock(return_value=[])
    mock.get_transaction = AsyncMock(return_value=None)
    mock.get_slot = AsyncMock(return_value=100_000_000)

    return mock


@pytest.fixture
def mock_jupiter_client():
    """Mock Jupiter HTTP client for swap operations."""
    mock = AsyncMock()

    mock.get_quote = AsyncMock(
        return_value={
            "inputMint": USDC_MINT_ADDRESS,
            "outputMint": WSOL_MINT_ADDRESS,
            "inAmount": "1000000",  # 1 USDC
            "outAmount": "20000000",  # 0.02 SOL
            "slippageBps": 50,
        }
    )

    mock.build_swap_transaction = AsyncMock(return_value="mock_tx_base64")

    return mock


# ============================================================================
# TRADING COMPONENT MOCKS
# ============================================================================


@pytest.fixture
def mock_bankroll():
    """Mock BankrollManager for capital management."""
    mock = AsyncMock()

    mock.available_capital_usd = AsyncMock(return_value=Decimal("10000.00"))
    mock.reserve_capital = AsyncMock(return_value="reservation_123")
    mock.commit_reservation = AsyncMock(
        return_value=ReservationCommitted(new_balance=Decimal("9950.00"))
    )
    mock.rollback_reservation = AsyncMock(
        return_value=ReservationRolledBack(reservation_id=1)
    )

    return mock


@pytest.fixture
def mock_registry():
    """Mock OpenPositionRegistry for position tracking."""
    mock = AsyncMock()

    mock.create_position = AsyncMock(return_value=PositionCreated(position_id=123))
    mock.get_position = AsyncMock(return_value=None)
    mock.update_position = AsyncMock(return_value=True)

    return mock


@pytest.fixture
def mock_trade_executor():
    """Mock TradeExecutor for swap execution."""
    mock = AsyncMock()

    # Mock a successful trade receipt
    mock.buy = AsyncMock(
        return_value=MagicMock(
            tx_sig="mock_signature_123",
            price_usd=0.00001234,
            qty_in=1.0,  # 1 USDC
            qty_out=20.0,  # 20 tokens
            fee_lamports=5000,
        )
    )

    mock.sell = AsyncMock(
        return_value=MagicMock(
            tx_sig="mock_signature_456",
            price_usd=0.00001234,
            qty_in=20.0,  # 20 tokens
            qty_out=1.0,  # 1 USDC
            fee_lamports=5000,
        )
    )

    return mock


@pytest.fixture
def mock_metrics():
    """Mock TradingMetricsManager for metrics collection."""
    mock = AsyncMock()

    mock.increment_trades = AsyncMock()
    mock.record_latency = AsyncMock()
    mock.increment_errors = AsyncMock()

    return mock


# ============================================================================
# KEYPAIR/WALLET MOCKS
# ============================================================================


@pytest.fixture
def mock_wallet():
    """Mock Solana Keypair for wallet operations."""
    mock = MagicMock()
    mock.pubkey.return_value = MagicMock(
        __str__=lambda x: "11111111111111111111111111111111"
    )
    mock.secret = bytes(64)  # Valid secret key length
    return mock


# ============================================================================
# SAMPLE DATA FIXTURES
# ============================================================================


@pytest.fixture
def sample_pool_address():
    """Valid Raydium pool address for testing."""
    return "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1"


@pytest.fixture
def sample_pool_data():
    """Complete pool data matching current DB schema."""
    return {
        "pool_address": "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1",
        "program_id": RAYDIUM_V4_PROGRAM_DEFAULT,
        "base_mint": WSOL_MINT_ADDRESS,
        "quote_mint": USDC_MINT_ADDRESS,
        "base_decimals": SOL_DECIMALS,
        "quote_decimals": USDC_DECIMALS,
        "lifecycle_stage": "ACTIVE",
        "status": "ACTIVE",  # For backward compatibility
        "created_time": 1700000000,
        "potentially_established": False,
    }


@pytest.fixture
def sample_token_data():
    """Complete token data matching current schema."""
    return {
        "mint_address": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "symbol": "TEST",
        "name": "Test Token",
        "decimals": 9,
        "supply": 1_000_000_000_000_000,  # 1M tokens with 9 decimals
        "is_fresh": True,
        "token_age": "FRESH",
    }


@pytest.fixture
def sample_prediction_data():
    """Sample prediction matching current schema."""
    return {
        "id": 1,
        "pool_address": "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1",
        "main_token_address": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "signal_type": "BUY",
        "score": Decimal("0.75"),
        "price_at_signal": Decimal("0.00001234"),
        "created_at": datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
        "status": "pending",
    }


@pytest.fixture
def sample_timeseries_snapshot():
    """Single timeseries data point matching current schema."""
    return {
        "pool_address": "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1",
        "timestamp": 1700000000,
        "price_usd": Decimal("0.00001234"),
        "liquidity_usd": Decimal("50000.00"),
        "volume_15s_usd": Decimal("100.00"),
        "volume_24h_usd": Decimal("10000.00"),
        "unique_traders_15s": 5,
        "unique_traders_24h": 150,
        "tx_count_15s": 10,
        "collection_method": "rpc",
    }


# ============================================================================
# TIME FIXTURES
# ============================================================================


@pytest.fixture
def frozen_time():
    """Freeze time at a known point for deterministic tests.

    Usage:
        def test_something(frozen_time):
            with frozen_time("2024-01-15 12:00:00"):
                # time is frozen at 2024-01-15 12:00:00 UTC
    """
    return freeze_time


@pytest.fixture
def aligned_window_time():
    """Time aligned to 15-second window boundary.

    Returns Unix timestamp at :00 seconds (window-aligned).
    """
    # 2024-01-15 12:00:00 UTC, aligned to :00
    return 1705320000


@pytest.fixture
def window_timestamps():
    """Set of aligned 15-second window timestamps for testing."""
    base = 1705320000  # 2024-01-15 12:00:00 UTC
    return {
        "t0": base,  # :00
        "t15": base + 15,  # :15
        "t30": base + 30,  # :30
        "t45": base + 45,  # :45
        "t60": base + 60,  # 1:00
    }


# ============================================================================
# ASYNC HELPERS
# ============================================================================
#
# Note: pytest-asyncio provides the `event_loop` fixture. Redefining it in
# `conftest.py` is deprecated and will become an error in future releases.


# ============================================================================
# PROMETHEUS METRICS HELPERS
# ============================================================================


@pytest.fixture
def reset_prometheus_registry():
    """Reset Prometheus registry to avoid duplicate metrics errors."""
    from prometheus_client import REGISTRY
    import helios.monitoring.metrics_base as metrics_base

    def _reset_metrics_factory_state() -> None:
        with metrics_base._factory_lock:
            metrics_base._factory_cache.clear()
            metrics_base._factory_conflicts_logged.clear()
        with metrics_base._collectors_lock:
            metrics_base._collectors_registered_by_registry.clear()
        metrics_base._collectors_registered = False

    _reset_metrics_factory_state()

    # Clear before test
    collectors = list(REGISTRY._collector_to_names.keys())
    for collector in collectors:
        try:
            REGISTRY.unregister(collector)
        except Exception:
            pass

    yield

    # Clear after test
    collectors = list(REGISTRY._collector_to_names.keys())
    for collector in collectors:
        try:
            REGISTRY.unregister(collector)
        except Exception:
            pass
    _reset_metrics_factory_state()
