"""
Tests for `helios.config.AppConfig`.

This suite focuses on configuration contracts that other modules depend on:
- Critical env validation (e.g., `DATABASE_URL`)
- Typed parsing helpers (int/Decimal/bool/float)
- Jupiter provider URL selection + warning behavior
- Parsing/validation of mint allow-lists and quote token lists
- A small set of safety defaults and derived paths
"""

from __future__ import annotations

import os
import re
from decimal import Decimal
from unittest.mock import patch

import pytest

from helios.config import AppConfig, SOLANA_ADDRESS_PATTERN
from helios.constants import (
    ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT,
    JUPITER_V1_BASE_URL,
    MAX_SLIPPAGE_BPS,
    METRICS_HTTP_HOST,
    METRICS_HTTP_PORT,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    QUICKNODE_JUP_BASE_URL,
    QUOTE_TOKEN_ADDRESSES_DEFAULT,
    STOP_LOSS_PCT,
    USD1_MINT_ADDRESS,
    USDC_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
)


def _base_env(**overrides: str) -> dict[str, str]:
    env: dict[str, str] = {
        "DATABASE_URL": "postgresql://test",
        "JUP_PROVIDER": "JUP_V1",
        "SWAP_PROVIDER": "direct",
    }
    env.update(overrides)
    return env


class TestCriticalEnv:
    """Critical env var validation for `AppConfig`."""

    def test_init_missing_database_url_raises(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with pytest.raises(
                ValueError,
                match=r"Critical environment variable DATABASE_URL is not set",
            ):
                AppConfig()

    def test_init_blank_database_url_raises(self) -> None:
        with patch.dict(os.environ, {"DATABASE_URL": "   "}, clear=True):
            with pytest.raises(
                ValueError,
                match=r"Critical environment variable DATABASE_URL is not set",
            ):
                AppConfig()


class TestTypedParsing:
    """Typed parsing via env-backed public attributes."""

    def test_int_env_value_parses(self) -> None:
        with patch.dict(
            os.environ, _base_env(DB_POOL_MAX_CONNECTIONS="60"), clear=True
        ):
            config = AppConfig()
            assert config.DB_POOL_MAX_CONNECTIONS == 60

    def test_int_env_value_invalid_raises(self) -> None:
        with patch.dict(
            os.environ, _base_env(DB_POOL_MAX_CONNECTIONS="not_an_int"), clear=True
        ):
            with pytest.raises(
                ValueError,
                match=r"Invalid integer value 'not_an_int' for environment variable 'DB_POOL_MAX_CONNECTIONS'\.",
            ):
                AppConfig()

    def test_decimal_env_value_parses(self) -> None:
        with patch.dict(os.environ, _base_env(MIN_TRADE_SIZE_USD="12.34"), clear=True):
            config = AppConfig()
            assert config.MIN_TRADE_SIZE_USD == Decimal("12.34")

    def test_decimal_env_value_invalid_raises(self) -> None:
        with patch.dict(os.environ, _base_env(MIN_TRADE_SIZE_USD="nope"), clear=True):
            with pytest.raises(
                ValueError,
                match=r"Invalid Decimal value 'nope' for env var 'MIN_TRADE_SIZE_USD'\.",
            ):
                AppConfig()

    def test_float_env_value_parses(self) -> None:
        with patch.dict(os.environ, _base_env(DB_CONNECTION_TIMEOUT="1.5"), clear=True):
            config = AppConfig()
            assert config.DB_CONNECTION_TIMEOUT == 1.5

    def test_float_env_value_invalid_raises(self) -> None:
        with patch.dict(
            os.environ, _base_env(DB_CONNECTION_TIMEOUT="nope"), clear=True
        ):
            with pytest.raises(
                ValueError,
                match=r"Invalid float value 'nope' for env var 'DB_CONNECTION_TIMEOUT'\.",
            ):
                AppConfig()

    def test_bool_env_value_invalid_uses_default_and_warns(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(os.environ, _base_env(TRADING_ENABLED="maybe"), clear=True):
            with caplog.at_level("WARNING"):
                config = AppConfig()
        assert config.TRADING_ENABLED is False
        assert (
            "Invalid boolean value 'maybe' for env var 'TRADING_ENABLED'" in caplog.text
        )


class TestCoreDefaults:
    """A few safety defaults and normalizations expected by other modules."""

    def test_trading_flags_default_safe(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
            assert config.TRADING_ENABLED is False
            assert config.TRADING_DRY_RUN is True
            assert config.ENABLE_EXIT_MODEL_PREDICTIONS is False
            assert config.DUNE_API_KEY is None

    def test_lifecycle_collection_defaults_match_t2_window(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.ACTIVE_DURATION_MINUTES == 30
        assert config.EARLY_COOLDOWN_DURATION_MINUTES == 30
        assert config.LATE_COOLDOWN_DURATION_MINUTES == 1

    def test_pair_order_rollout_flags_default_on(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.POOL_ROLE_DUAL_WRITE_ENABLED is True
        assert config.SNAPSHOT_LIQUIDITY_USE_RESOLVED_QUOTE_MINT is True
        assert config.TOKEN_AGE_USE_RESOLVED_RISK_MINT is True
        assert config.SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING is True
        assert config.SOL_QUOTED_TRADING_USE_DIRECT_EXITS is True

    def test_enable_exit_model_predictions_override_true(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(ENABLE_EXIT_MODEL_PREDICTIONS="true"),
            clear=True,
        ):
            config = AppConfig()
        assert config.ENABLE_EXIT_MODEL_PREDICTIONS is True

    def test_prediction_worker_resilience_defaults_are_safe(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.PREDICTION_WORKER_BACKOFF_ENABLED is False
        assert config.PREDICTION_WORKER_BACKOFF_BASE_SECONDS == 60
        assert config.PREDICTION_WORKER_BACKOFF_CAP_SECONDS == 600
        assert config.PREDICTION_WORKER_CB_ENABLED is False
        assert config.PREDICTION_WORKER_CB_FAIL_THRESHOLD == 10

    def test_prediction_worker_resilience_env_overrides_parse(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                PREDICTION_WORKER_BACKOFF_ENABLED="true",
                PREDICTION_WORKER_BACKOFF_BASE_SECONDS="5",
                PREDICTION_WORKER_BACKOFF_CAP_SECONDS="20",
                PREDICTION_WORKER_CB_ENABLED="true",
                PREDICTION_WORKER_CB_FAIL_THRESHOLD="3",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.PREDICTION_WORKER_BACKOFF_ENABLED is True
        assert config.PREDICTION_WORKER_BACKOFF_BASE_SECONDS == 5
        assert config.PREDICTION_WORKER_BACKOFF_CAP_SECONDS == 20
        assert config.PREDICTION_WORKER_CB_ENABLED is True
        assert config.PREDICTION_WORKER_CB_FAIL_THRESHOLD == 3

    def test_scam_gate_defaults_are_safe(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.SCAM_GATE_ENABLED is False
        assert config.SCAM_GATE_ENABLE_BLACKLIST_CREATOR is True
        assert config.SCAM_GATE_ENABLE_SUPPLY_OUTSIDE_POOL is True
        assert config.SCAM_GATE_ENABLE_SAME_SLOT_WHALE is True
        assert config.SCAM_GATE_ENABLE_SAME_SLOT_COORDINATED is True
        assert config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION == ""
        assert config.SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO == Decimal("0.10")
        assert config.SCAM_GATE_SUPPLY_EVIDENCE_RATIO == Decimal("0.20")
        assert config.SCAM_GATE_SAME_SLOT_WINDOW_SLOTS == 2
        assert config.SCAM_GATE_SAME_SLOT_WHALE_USD == Decimal("10000")
        assert config.SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS == 3
        assert config.SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD == Decimal("3000")
        assert config.SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON == Decimal("0.05")

    def test_creator_funding_config_defaults_disabled(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.CREATOR_FUNDING_RUNNER_ENABLED is False
        assert config.CREATOR_FUNDING_ACTION_ENABLED is False
        assert config.CREATOR_FUNDING_PREDICTION_GUARD_ENABLED is False
        assert config.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION == ""
        assert config.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH == ""
        assert config.CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION == "v1"
        assert config.CREATOR_FUNDING_PROBE_CONTRACT_VERSION == "v1"
        assert config.CREATOR_FUNDING_POLICY_CONTRACT_VERSION == "v1"
        assert config.CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION == "v1"
        assert config.CREATOR_FUNDING_PROGRAM_ALLOWLIST == [
            PUMPSWAP_AMM_PROGRAM_DEFAULT
        ]
        assert config.CREATOR_FUNDING_POLL_INTERVAL_SECONDS == 60
        assert config.CREATOR_FUNDING_JOB_BATCH_SIZE == 25
        assert config.CREATOR_FUNDING_MAX_CONCURRENCY == 2
        assert config.CREATOR_FUNDING_TRANSFER_BACKEND == "get-transfers-by-address"
        assert config.CREATOR_FUNDING_WALLET_API_RPS == Decimal("2")
        assert config.CREATOR_FUNDING_MAX_HOPS == 2
        assert config.CREATOR_FUNDING_MAX_WALLETS_PER_PROBE == 25
        assert config.CREATOR_FUNDING_MAX_EDGES_PER_WALLET == 100
        assert config.CREATOR_FUNDING_MAX_TRANSFER_PAGES == 20
        assert config.CREATOR_FUNDING_TRANSFER_PAGE_SIZE == 100
        assert config.CREATOR_FUNDING_MIN_LAMPORTS == 1_000_000_000
        assert config.CREATOR_FUNDING_PRE_LAUNCH_LOOKBACK_SECONDS == 86_400
        assert config.CREATOR_FUNDING_TRIGGER_MIN_INIT_SOL_LAMPORTS == 500_000_000
        assert config.CREATOR_FUNDING_JOB_LOCK_TTL_SECONDS == 900
        assert config.CREATOR_FUNDING_EMIT_POOL_LABEL_MIRROR is False

    def test_creator_funding_reaper_service_has_action_version_and_hash_config(
        self,
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                CREATOR_FUNDING_RUNNER_ENABLED="true",
                CREATOR_FUNDING_ACTION_ENABLED="true",
                CREATOR_FUNDING_PREDICTION_GUARD_ENABLED="true",
                CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION="2026-05-10-v1",
                CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH="hash_abc",
                CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION="trigger-v2",
                CREATOR_FUNDING_PROBE_CONTRACT_VERSION="probe-v2",
                CREATOR_FUNDING_POLICY_CONTRACT_VERSION="policy-v2",
                CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION="service-v2",
                CREATOR_FUNDING_PROGRAM_ALLOWLIST="prog_a, prog_b",
                CREATOR_FUNDING_POLL_INTERVAL_SECONDS="30",
                CREATOR_FUNDING_JOB_BATCH_SIZE="7",
                CREATOR_FUNDING_MAX_CONCURRENCY="3",
                CREATOR_FUNDING_TRANSFER_BACKEND="wallet-api",
                CREATOR_FUNDING_WALLET_API_RPS="1.5",
                CREATOR_FUNDING_MAX_HOPS="1",
                CREATOR_FUNDING_MAX_WALLETS_PER_PROBE="8",
                CREATOR_FUNDING_MAX_EDGES_PER_WALLET="9",
                CREATOR_FUNDING_MAX_TRANSFER_PAGES="10",
                CREATOR_FUNDING_TRANSFER_PAGE_SIZE="50",
                CREATOR_FUNDING_MIN_LAMPORTS="123",
                CREATOR_FUNDING_PRE_LAUNCH_LOOKBACK_SECONDS="3600",
                CREATOR_FUNDING_TRIGGER_MIN_INIT_SOL_LAMPORTS="456",
                CREATOR_FUNDING_JOB_LOCK_TTL_SECONDS="99",
                CREATOR_FUNDING_EMIT_POOL_LABEL_MIRROR="true",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.CREATOR_FUNDING_RUNNER_ENABLED is True
        assert config.CREATOR_FUNDING_ACTION_ENABLED is True
        assert config.CREATOR_FUNDING_PREDICTION_GUARD_ENABLED is True
        assert config.CREATOR_FUNDING_ACTIVE_BLACKLIST_VERSION == "2026-05-10-v1"
        assert config.CREATOR_FUNDING_ACTIVE_BLACKLIST_SNAPSHOT_HASH == "hash_abc"
        assert config.CREATOR_FUNDING_TRIGGER_CONTRACT_VERSION == "trigger-v2"
        assert config.CREATOR_FUNDING_PROBE_CONTRACT_VERSION == "probe-v2"
        assert config.CREATOR_FUNDING_POLICY_CONTRACT_VERSION == "policy-v2"
        assert config.CREATOR_FUNDING_SERVICE_WALLET_SET_VERSION == "service-v2"
        assert config.CREATOR_FUNDING_PROGRAM_ALLOWLIST == ["prog_a", "prog_b"]
        assert config.CREATOR_FUNDING_POLL_INTERVAL_SECONDS == 30
        assert config.CREATOR_FUNDING_JOB_BATCH_SIZE == 7
        assert config.CREATOR_FUNDING_MAX_CONCURRENCY == 3
        assert config.CREATOR_FUNDING_TRANSFER_BACKEND == "wallet-api"
        assert config.CREATOR_FUNDING_WALLET_API_RPS == Decimal("1.5")
        assert config.CREATOR_FUNDING_MAX_HOPS == 1
        assert config.CREATOR_FUNDING_MAX_WALLETS_PER_PROBE == 8
        assert config.CREATOR_FUNDING_MAX_EDGES_PER_WALLET == 9
        assert config.CREATOR_FUNDING_MAX_TRANSFER_PAGES == 10
        assert config.CREATOR_FUNDING_TRANSFER_PAGE_SIZE == 50
        assert config.CREATOR_FUNDING_MIN_LAMPORTS == 123
        assert config.CREATOR_FUNDING_PRE_LAUNCH_LOOKBACK_SECONDS == 3600
        assert config.CREATOR_FUNDING_TRIGGER_MIN_INIT_SOL_LAMPORTS == 456
        assert config.CREATOR_FUNDING_JOB_LOCK_TTL_SECONDS == 99
        assert config.CREATOR_FUNDING_EMIT_POOL_LABEL_MIRROR is True

    def test_scam_gate_overrides_parse(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                SCAM_GATE_ENABLED="true",
                SCAM_GATE_ENABLE_BLACKLIST_CREATOR="false",
                SCAM_GATE_ACTIVE_BLACKLIST_VERSION="2026-04-25-v1",
                SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO="0.09",
                SCAM_GATE_SUPPLY_EVIDENCE_RATIO="0.18",
                SCAM_GATE_SAME_SLOT_WINDOW_SLOTS="3",
                SCAM_GATE_SAME_SLOT_WHALE_USD="15000",
                SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS="4",
                SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD="4500",
                SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON="0.10",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.SCAM_GATE_ENABLED is True
        assert config.SCAM_GATE_ENABLE_BLACKLIST_CREATOR is False
        assert config.SCAM_GATE_ACTIVE_BLACKLIST_VERSION == "2026-04-25-v1"
        assert config.SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO == Decimal("0.09")
        assert config.SCAM_GATE_SUPPLY_EVIDENCE_RATIO == Decimal("0.18")
        assert config.SCAM_GATE_SAME_SLOT_WINDOW_SLOTS == 3
        assert config.SCAM_GATE_SAME_SLOT_WHALE_USD == Decimal("15000")
        assert config.SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS == 4
        assert config.SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD == Decimal("4500")
        assert config.SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON == Decimal("0.10")

    def test_pipeline_provider_normalized_and_controls_discovery(self) -> None:
        with patch.dict(os.environ, _base_env(PIPELINE_PROVIDER="HeLiUs"), clear=True):
            config = AppConfig()
            assert config.PIPELINE_PROVIDER == "helius"
            assert config.POOL_DISCOVERY_ENABLE is True

        with patch.dict(
            os.environ, _base_env(PIPELINE_PROVIDER="quicknode"), clear=True
        ):
            config = AppConfig()
            assert config.PIPELINE_PROVIDER == "quicknode"
            assert config.POOL_DISCOVERY_ENABLE is False

    def test_default_amm_discovery_posture_prefers_enhanced_path(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.ENABLE_DISCOVERY_RAYDIUM_V4 is False
        assert config.ENABLE_DISCOVERY_RAYDIUM_CPMM is False
        assert config.ENABLE_DISCOVERY_PUMPSWAP_AMM is False
        assert config.ENABLE_ENHANCED_DISCOVERY_RAYDIUM_V4 is True
        assert config.ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CPMM is True
        assert config.ENABLE_ENHANCED_DISCOVERY_PUMPSWAP_AMM is True
        assert config.ENABLE_ENHANCED_DISCOVERY_RAYDIUM_CLMM is False
        assert config.ENABLE_ENHANCED_DISCOVERY_METEORA_DAMM_V2 is False
        assert config.MONITOR_POOL_ADDRESS_ALLOWLIST == []
        assert config.ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK is True
        assert config.ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS == 300
        assert config.ENHANCED_DISCOVERY_STALE_EVENT_SECONDS == 900
        assert config.ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS == 120
        assert config.ENHANCED_DISCOVERY_MAX_QUEUE_SIZE == 5000
        assert config.ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS == 1

    def test_enhanced_discovery_healthcheck_env_overrides_parse(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK="false",
                ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS="10",
                ENHANCED_DISCOVERY_STALE_EVENT_SECONDS="20",
                ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS="30",
                ENHANCED_DISCOVERY_MAX_QUEUE_SIZE="40",
                ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS="2",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.ENABLE_ENHANCED_DISCOVERY_HEALTHCHECK is False
        assert config.ENHANCED_DISCOVERY_STARTUP_GRACE_SECONDS == 10
        assert config.ENHANCED_DISCOVERY_STALE_EVENT_SECONDS == 20
        assert config.ENHANCED_DISCOVERY_BATCH_TIMEOUT_SECONDS == 30
        assert config.ENHANCED_DISCOVERY_MAX_QUEUE_SIZE == 40
        assert config.ENHANCED_DISCOVERY_SELF_HEAL_ATTEMPTS == 2

    def test_monitor_pool_address_allowlist_parses_and_deduplicates(self) -> None:
        a1 = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
        a2 = "8WwcNqdZjCY5Pt7AkhupAFknV2txca9sq6YBkGzLbvdt"
        with patch.dict(
            os.environ,
            _base_env(MONITOR_POOL_ADDRESS_ALLOWLIST=f"{a1},{a1},invalid,{a2}"),
            clear=True,
        ):
            config = AppConfig()

        assert config.MONITOR_POOL_ADDRESS_ALLOWLIST == [a1, a2]

    def test_priority_level_default_and_override(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
            assert config.PRIORITY_LEVEL == "veryHigh"
            assert config.PRIORITY_FEE_MAX_LAMPORTS == 10_000_000
            assert config.PRIORITY_FEE_LAMPORTS == 0

        with patch.dict(os.environ, _base_env(PRIORITY_LEVEL="medium"), clear=True):
            config = AppConfig()
            assert config.PRIORITY_LEVEL == "medium"

        with patch.dict(
            os.environ,
            _base_env(
                PRIORITY_FEE_MAX_LAMPORTS="123456",
                PRIORITY_FEE_LAMPORTS="789",
            ),
            clear=True,
        ):
            config = AppConfig()
            assert config.PRIORITY_FEE_MAX_LAMPORTS == 123456
            assert config.PRIORITY_FEE_LAMPORTS == 789

    def test_stop_loss_is_decimal_and_defaults_from_constants(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
            assert isinstance(config.STOP_LOSS_PCT, Decimal)
            assert config.STOP_LOSS_PCT == Decimal(str(STOP_LOSS_PCT))

        with patch.dict(os.environ, _base_env(STOP_LOSS_PCT="0.75"), clear=True):
            config = AppConfig()
            assert config.STOP_LOSS_PCT == Decimal("0.75")

    def test_labeller_defaults_are_safe(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
            assert config.LABELLER_ENABLED is False
            assert config.LABELLER_DRY_RUN is True
            assert config.LABELLER_INTERVAL_SECONDS == 60
            assert config.LABELLER_BATCH_SIZE == 100
            assert config.LABELLER_MAX_AGE_HOURS == 4
            assert config.LABELLER_RE_EVAL_INTERVAL_SECONDS == 60

    def test_labeller_env_overrides_parse(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                LABELLER_ENABLED="true",
                LABELLER_DRY_RUN="false",
                LABELLER_INTERVAL_SECONDS="120",
                LABELLER_BATCH_SIZE="250",
                LABELLER_MAX_AGE_HOURS="6",
                LABELLER_RE_EVAL_INTERVAL_SECONDS="180",
            ),
            clear=True,
        ):
            config = AppConfig()
            assert config.LABELLER_ENABLED is True
            assert config.LABELLER_DRY_RUN is False
            assert config.LABELLER_INTERVAL_SECONDS == 120
            assert config.LABELLER_BATCH_SIZE == 250
            assert config.LABELLER_MAX_AGE_HOURS == 6
            assert config.LABELLER_RE_EVAL_INTERVAL_SECONDS == 180


class TestMetricsConfig:
    """Canonical metrics configuration contract."""

    def test_metrics_defaults_are_canonical(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.METRICS_ENABLED is True
        assert config.METRICS_HTTP_HOST == METRICS_HTTP_HOST
        assert config.METRICS_HTTP_PORT == METRICS_HTTP_PORT
        assert config.TRADING_METRICS_HTTP_PORT is None
        assert config.PREDICTION_METRICS_HTTP_PORT is None
        assert config.RPC_METRICS_HTTP_PORT is None

    def test_metrics_overrides_and_optional_service_ports_parse(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                METRICS_ENABLED="false",
                METRICS_HTTP_HOST="127.0.0.1",
                METRICS_HTTP_PORT="9100",
                TRADING_METRICS_HTTP_PORT="9101",
                PREDICTION_METRICS_HTTP_PORT="9102",
                RPC_METRICS_HTTP_PORT="9103",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.METRICS_ENABLED is False
        assert config.METRICS_HTTP_HOST == "127.0.0.1"
        assert config.METRICS_HTTP_PORT == 9100
        assert config.TRADING_METRICS_HTTP_PORT == 9101
        assert config.PREDICTION_METRICS_HTTP_PORT == 9102
        assert config.RPC_METRICS_HTTP_PORT == 9103

    def test_blank_service_metrics_ports_fall_back_to_shared_port(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                TRADING_METRICS_HTTP_PORT=" ",
                PREDICTION_METRICS_HTTP_PORT="",
                RPC_METRICS_HTTP_PORT="  ",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.TRADING_METRICS_HTTP_PORT is None
        assert config.PREDICTION_METRICS_HTTP_PORT is None
        assert config.RPC_METRICS_HTTP_PORT is None


class TestSharedGetTransactionConfig:
    """Shared getTransaction configuration contract."""

    def test_shared_gettransaction_defaults_follow_phase3_plan(self) -> None:
        with patch.dict(
            os.environ, _base_env(VOLUME_GETTX_CONCURRENCY="12"), clear=True
        ):
            config = AppConfig()

        assert config.SHARED_GETTRANSACTION_CONCURRENCY == 112
        assert config.SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS == 2
        assert config.SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES == 10000

    def test_shared_gettransaction_env_overrides_parse(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                SHARED_GETTRANSACTION_CONCURRENCY="48",
                SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS="5",
                SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES="2048",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.SHARED_GETTRANSACTION_CONCURRENCY == 48
        assert config.SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS == 5
        assert config.SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES == 2048

    @pytest.mark.parametrize(
        ("env_key", "env_value", "message"),
        [
            (
                "SHARED_GETTRANSACTION_CONCURRENCY",
                "0",
                "SHARED_GETTRANSACTION_CONCURRENCY (0) must be > 0",
            ),
            (
                "SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS",
                "-1",
                "SHARED_GETTRANSACTION_SUCCESS_TTL_SECONDS (-1) must be >= 0",
            ),
            (
                "SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES",
                "0",
                "SHARED_GETTRANSACTION_CACHE_MAX_ENTRIES (0) must be > 0",
            ),
        ],
    )
    def test_shared_gettransaction_invalid_values_raise(
        self, env_key: str, env_value: str, message: str
    ) -> None:
        with patch.dict(os.environ, _base_env(**{env_key: env_value}), clear=True):
            with pytest.raises(ValueError, match=re.escape(message)):
                AppConfig()


class TestVolumePersistenceConfig:
    """Volume persistence defaults used by the live RPC pipeline."""

    def test_volume_persistence_defaults_keep_windows_without_swaps(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.PERSIST_VOLUME_WINDOWS is True
        assert config.PERSIST_INDIVIDUAL_SWAPS is False

    def test_volume_persistence_env_overrides_parse(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                PERSIST_VOLUME_WINDOWS="false",
                PERSIST_INDIVIDUAL_SWAPS="true",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.PERSIST_VOLUME_WINDOWS is False
        assert config.PERSIST_INDIVIDUAL_SWAPS is True


class TestWsSideCollectorShardingConfig:
    """WS side-collector sharding configuration contract."""

    def test_ws_side_collector_sharding_defaults_enabled(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.ENABLE_WS_SIDE_COLLECTOR_SHARDING is True
        assert config.WS_SIDE_COLLECTOR_SHARD_COUNT == 2
        assert config.WS_SIDE_COLLECTOR_PHYSICAL_CAP_PER_SHARD == 900


class TestJupiterProviderSelection:
    """Jupiter URL selection and warning behavior."""

    def test_jup_v1_sets_v1_url(self) -> None:
        with patch.dict(os.environ, _base_env(JUP_PROVIDER="JUP_V1"), clear=True):
            config = AppConfig()
            assert config.JUPITER_API_BASE_URL == JUPITER_V1_BASE_URL

    def test_quicknode_public_no_warning_with_default_direct_provider(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        env = _base_env(JUP_PROVIDER="QNODE_V6_PUBLIC")
        env.pop("SWAP_PROVIDER")
        with patch.dict(os.environ, env, clear=True):
            with caplog.at_level("WARNING"):
                config = AppConfig()
        assert config.JUPITER_API_BASE_URL == QUICKNODE_JUP_BASE_URL
        assert "0.2% platform fee applies" not in caplog.text

    def test_quicknode_public_warns_when_swap_provider_explicit_jupiter(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                JUP_PROVIDER="QNODE_V6_PUBLIC",
                SWAP_PROVIDER="jupiter",
                ENABLE_SOL_INPUT="false",
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING="false",
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="false",
            ),
            clear=True,
        ):
            with caplog.at_level("WARNING"):
                config = AppConfig()
        assert config.JUPITER_API_BASE_URL == QUICKNODE_JUP_BASE_URL
        assert "0.2% platform fee applies" in caplog.text

    def test_quicknode_public_no_warning_when_swap_provider_direct(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(JUP_PROVIDER="QNODE_V6_PUBLIC", SWAP_PROVIDER="direct"),
            clear=True,
        ):
            with caplog.at_level("WARNING"):
                config = AppConfig()
        assert config.JUPITER_API_BASE_URL == QUICKNODE_JUP_BASE_URL
        assert "0.2% platform fee applies" not in caplog.text

    def test_unknown_provider_defaults_to_v1_and_warns(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(os.environ, _base_env(JUP_PROVIDER="UNKNOWN"), clear=True):
            with caplog.at_level("WARNING"):
                config = AppConfig()
        assert config.JUPITER_API_BASE_URL == JUPITER_V1_BASE_URL
        assert "Unknown JUP_PROVIDER: UNKNOWN" in caplog.text


class TestRpcEndpoints:
    """RPC endpoints parsing."""

    def test_multiple_rpc_endpoints_split_and_strip(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                SOLANA_RPC_ENDPOINTS="https://rpc1.com, https://rpc2.com,https://rpc3.com "
            ),
            clear=True,
        ):
            config = AppConfig()
            assert config.SOLANA_RPC_ENDPOINTS == [
                "https://rpc1.com",
                "https://rpc2.com",
                "https://rpc3.com",
            ]

    def test_helius_rpc_is_prepended_for_raw_rpc_consumers(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                PIPELINE_PROVIDER="helius",
                HELIUS_API_KEY="helius-key",
                HELIUS_RPC_URL="https://mainnet.helius-rpc.com",
                SOLANA_RPC_ENDPOINTS="https://rpc1.com,https://api.mainnet-beta.solana.com",
            ),
            clear=True,
        ):
            config = AppConfig()
            assert config.SOLANA_RPC_ENDPOINTS == [
                "https://mainnet.helius-rpc.com?api-key=helius-key",
                "https://rpc1.com",
                "https://api.mainnet-beta.solana.com",
            ]

    def test_existing_helius_rpc_entry_is_deduped_when_prepended(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                PIPELINE_PROVIDER="helius",
                HELIUS_API_KEY="helius-key",
                HELIUS_RPC_URL="https://mainnet.helius-rpc.com",
                SOLANA_RPC_ENDPOINTS=(
                    "https://mainnet.helius-rpc.com,https://api.mainnet-beta.solana.com"
                ),
            ),
            clear=True,
        ):
            config = AppConfig()
            assert config.SOLANA_RPC_ENDPOINTS == [
                "https://mainnet.helius-rpc.com?api-key=helius-key",
                "https://api.mainnet-beta.solana.com",
            ]


class TestAddressLists:
    """Parsing/validation of mint address lists used by monitoring + selection."""

    def test_solana_address_pattern_matches_known_mints(self) -> None:
        assert all(
            SOLANA_ADDRESS_PATTERN.match(a) for a in QUOTE_TOKEN_ADDRESSES_DEFAULT
        )
        assert SOLANA_ADDRESS_PATTERN.match("123") is None

    def test_usd1_has_quote_token_parity_with_usdc_in_defaults(self) -> None:
        """USD1 is part of the production-standard quote/discovery defaults."""
        assert USDC_MINT_ADDRESS in QUOTE_TOKEN_ADDRESSES_DEFAULT
        assert USD1_MINT_ADDRESS in QUOTE_TOKEN_ADDRESSES_DEFAULT
        assert WSOL_MINT_ADDRESS in QUOTE_TOKEN_ADDRESSES_DEFAULT
        assert USDC_MINT_ADDRESS in ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT
        assert USD1_MINT_ADDRESS in ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT
        assert WSOL_MINT_ADDRESS in ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT

    def test_quote_token_addresses_default_when_not_set(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
            assert config.QUOTE_TOKEN_ADDRESSES == QUOTE_TOKEN_ADDRESSES_DEFAULT

    def test_quote_token_addresses_empty_warns_and_falls_back(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(
            os.environ, _base_env(QUOTE_TOKEN_ADDRESSES_RAW=""), clear=True
        ):
            with caplog.at_level("WARNING"):
                config = AppConfig()
        assert config.QUOTE_TOKEN_ADDRESSES == QUOTE_TOKEN_ADDRESSES_DEFAULT
        assert "QUOTE_TOKEN_ADDRESSES_RAW is empty" in caplog.text

    def test_quote_token_addresses_default_contracts_when_usd1_settlement_disabled(
        self,
    ) -> None:
        with patch.dict(
            os.environ, _base_env(ENABLE_USD1_SETTLEMENT="false"), clear=True
        ):
            config = AppConfig()
        assert config.QUOTE_TOKEN_ADDRESSES == [
            USDC_MINT_ADDRESS,
            WSOL_MINT_ADDRESS,
        ]

    def test_quote_token_addresses_default_contracts_when_sol_input_disabled(
        self,
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_SOL_INPUT="false",
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING="false",
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="false",
            ),
            clear=True,
        ):
            config = AppConfig()
        assert config.QUOTE_TOKEN_ADDRESSES == [
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        ]

    def test_quote_token_addresses_all_invalid_logs_critical_and_falls_back(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(QUOTE_TOKEN_ADDRESSES_RAW="invalid1,invalid2,123"),
            clear=True,
        ):
            with caplog.at_level("CRITICAL"):
                config = AppConfig()
        assert config.QUOTE_TOKEN_ADDRESSES == QUOTE_TOKEN_ADDRESSES_DEFAULT
        assert "All configured quote token addresses were invalid" in caplog.text

    def test_quote_token_addresses_filters_invalid_entries(self) -> None:
        valid = QUOTE_TOKEN_ADDRESSES_DEFAULT[0]
        with patch.dict(
            os.environ,
            _base_env(
                QUOTE_TOKEN_ADDRESSES_RAW=f"invalid,{valid},123",
                ENABLE_SOL_INPUT="false",
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING="false",
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="false",
            ),
            clear=True,
        ):
            config = AppConfig()
        assert config.QUOTE_TOKEN_ADDRESSES == [valid]

    def test_quote_token_addresses_reject_usd1_when_usd1_settlement_disabled(
        self,
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_USD1_SETTLEMENT="false",
                QUOTE_TOKEN_ADDRESSES_RAW=f"{USDC_MINT_ADDRESS},{WSOL_MINT_ADDRESS},{USD1_MINT_ADDRESS}",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"QUOTE_TOKEN_ADDRESSES cannot include USD1 when ENABLE_USD1_SETTLEMENT=false",
            ):
                AppConfig()

    def test_quote_token_addresses_reject_wsol_when_sol_input_disabled(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_SOL_INPUT="false",
                QUOTE_TOKEN_ADDRESSES_RAW=f"{USDC_MINT_ADDRESS},{WSOL_MINT_ADDRESS},{USD1_MINT_ADDRESS}",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"QUOTE_TOKEN_ADDRESSES cannot include WSOL when ENABLE_SOL_INPUT=false",
            ):
                AppConfig()

    def test_fx_aware_accounting_requires_sol_input(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_SOL_INPUT="false",
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING="true",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=(
                    r"SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING requires "
                    r"ENABLE_SOL_INPUT=true"
                ),
            ):
                AppConfig()

    def test_sol_input_requires_direct_exits(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_SOL_INPUT="true",
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING="true",
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="false",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=(
                    r"ENABLE_SOL_INPUT=true requires "
                    r"SOL_QUOTED_TRADING_USE_DIRECT_EXITS=true"
                ),
            ):
                AppConfig()

    def test_direct_exits_require_sol_input(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_SOL_INPUT="false",
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING="false",
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="true",
                QUOTE_TOKEN_ADDRESSES_RAW=f"{USDC_MINT_ADDRESS},{USD1_MINT_ADDRESS}",
                ALLOWED_MONITOR_QUOTE_TOKENS=f"{USDC_MINT_ADDRESS},{USD1_MINT_ADDRESS}",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=(
                    r"SOL_QUOTED_TRADING_USE_DIRECT_EXITS requires "
                    r"ENABLE_SOL_INPUT=true"
                ),
            ):
                AppConfig()

    def test_sol_input_requires_fx_aware_accounting(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_SOL_INPUT="true",
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING="false",
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="true",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=(
                    r"ENABLE_SOL_INPUT=true requires "
                    r"SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING=true"
                ),
            ):
                AppConfig()

    def test_direct_exits_require_direct_swap_provider(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                SWAP_PROVIDER="jupiter",
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="true",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=(
                    r"SOL_QUOTED_TRADING_USE_DIRECT_EXITS requires "
                    r"SWAP_PROVIDER='direct'"
                ),
            ):
                AppConfig()

    def test_direct_exits_require_wsol_in_quote_universe(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="true",
                QUOTE_TOKEN_ADDRESSES_RAW=f"{USDC_MINT_ADDRESS},{USD1_MINT_ADDRESS}",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=(
                    r"SOL_QUOTED_TRADING_USE_DIRECT_EXITS requires "
                    r"QUOTE_TOKEN_ADDRESSES to include WSOL"
                ),
            ):
                AppConfig()

    def test_direct_exits_require_wsol_in_allowed_monitor_quotes(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="true",
                ALLOWED_MONITOR_QUOTE_TOKENS=f"{USDC_MINT_ADDRESS},{USD1_MINT_ADDRESS}",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=(
                    r"SOL_QUOTED_TRADING_USE_DIRECT_EXITS requires "
                    r"ALLOWED_MONITOR_QUOTE_TOKENS to include WSOL"
                ),
            ):
                AppConfig()

    def test_allowed_monitor_quotes_default_and_empty_fallback(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
            assert (
                config.ALLOWED_MONITOR_QUOTE_TOKENS
                == ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT
            )

        with patch.dict(
            os.environ, _base_env(ALLOWED_MONITOR_QUOTE_TOKENS=""), clear=True
        ):
            with caplog.at_level("WARNING"):
                config = AppConfig()
        assert (
            config.ALLOWED_MONITOR_QUOTE_TOKENS == ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT
        )
        assert "Empty allow-list for ALLOWED_MONITOR_QUOTE_TOKENS" in caplog.text

    def test_allowed_monitor_quotes_default_contracts_when_usd1_settlement_disabled(
        self,
    ) -> None:
        with patch.dict(
            os.environ, _base_env(ENABLE_USD1_SETTLEMENT="false"), clear=True
        ):
            config = AppConfig()
        assert config.ALLOWED_MONITOR_QUOTE_TOKENS == [
            USDC_MINT_ADDRESS,
            WSOL_MINT_ADDRESS,
        ]

    def test_allowed_monitor_quotes_default_contracts_when_sol_input_disabled(
        self,
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_SOL_INPUT="false",
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING="false",
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="false",
            ),
            clear=True,
        ):
            config = AppConfig()
        assert config.ALLOWED_MONITOR_QUOTE_TOKENS == [
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        ]

    def test_allowed_monitor_quotes_deduplicates_and_ignores_invalid(self) -> None:
        a1, a2 = (
            ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT[0],
            ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT[1],
        )
        with patch.dict(
            os.environ,
            _base_env(ALLOWED_MONITOR_QUOTE_TOKENS=f"{a1},{a1},invalid,{a2}"),
            clear=True,
        ):
            config = AppConfig()
        assert config.ALLOWED_MONITOR_QUOTE_TOKENS == [a1, a2]


class TestDerivedModelPaths:
    """Derived paths based on `MODEL_DIR`."""

    def test_model_dir_derives_model_paths(self) -> None:
        with patch.dict(os.environ, _base_env(MODEL_DIR="/custom/models"), clear=True):
            config = AppConfig()
        assert config.MODEL_DIR == "/custom/models"
        assert config.FEATURE_ORDER_PATH == "/custom/models/feature_order.json"
        assert config.EMBEDDING_PARAMS_PATH == "/custom/models/embedding_params.json"


class TestCircuitBreakersAndSlippageDefaults:
    """A few trading-related settings that rely on defaults and overrides."""

    def test_circuit_breaker_overrides_parse_ints(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                JUPITER_CB_FAILURES="10",
                JUPITER_CB_RECOVERY_SECONDS="120",
            ),
            clear=True,
        ):
            config = AppConfig()
        assert config.JUPITER_CB_FAILURES == 10
        assert config.JUPITER_CB_RECOVERY_SECONDS == 120

    def test_slippage_retry_base_defaults_to_max_slippage(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
        assert config.SLIPPAGE_RETRY_BASE_BPS == MAX_SLIPPAGE_BPS

    def test_direct_swap_buy_slippage_defaults_to_none(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
        assert config.DIRECT_SWAP_BUY_SLIPPAGE_BPS is None

    def test_direct_swap_buy_and_sell_slippage_overrides_parse(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                DIRECT_SWAP_BUY_SLIPPAGE_BPS="200",
                DIRECT_SWAP_SELL_SLIPPAGE_BPS="175",
                DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS="3000",
                DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS="9",
            ),
            clear=True,
        ):
            config = AppConfig()
        assert config.DIRECT_SWAP_BUY_SLIPPAGE_BPS == 200
        assert config.DIRECT_SWAP_SELL_SLIPPAGE_BPS == 175
        assert config.DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS == 3000
        assert config.DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS == 9

    def test_direct_sell_retry_ceiling_must_cover_base_when_retries_enabled(
        self,
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                SLIPPAGE_RETRY_ENABLED="true",
                SLIPPAGE_RETRY_CEILING_BPS="1000",
                DIRECT_SWAP_SELL_SLIPPAGE_BPS="1200",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=(
                    r"SLIPPAGE_RETRY_ENABLED=true with SWAP_PROVIDER=direct "
                    r"requires DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS or "
                    r"SLIPPAGE_RETRY_CEILING_BPS to be >= "
                    r"DIRECT_SWAP_SELL_SLIPPAGE_BPS"
                ),
            ):
                AppConfig()

    def test_direct_sell_retry_ceiling_can_override_global_ceiling(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                SLIPPAGE_RETRY_ENABLED="true",
                SLIPPAGE_RETRY_CEILING_BPS="1000",
                DIRECT_SWAP_SELL_SLIPPAGE_BPS="1200",
                DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS="3000",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.SLIPPAGE_RETRY_CEILING_BPS == 1000
        assert config.DIRECT_SWAP_SELL_SLIPPAGE_BPS == 1200
        assert config.DIRECT_SWAP_SELL_SLIPPAGE_CEILING_BPS == 3000

    def test_direct_sell_retry_max_attempts_must_be_non_negative(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS="-1"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=(
                    r"DIRECT_SWAP_SELL_SLIPPAGE_RETRY_MAX_ATTEMPTS "
                    r"must be non-negative"
                ),
            ):
                AppConfig()

    def test_jupiter_slippage_error_codes_include_pumpswap_6004(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
        assert 6004 in config.JUPITER_SLIPPAGE_ERROR_CODES


class TestJsonMapParsing:
    """JSON map env parsing used by `EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP`."""

    def test_exit_bucket_map_env_overrides_and_casts_values(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP='{"0": 20, "1": "4.5"}'),
            clear=True,
        ):
            config = AppConfig()
        assert config.EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP == {"0": 20.0, "1": 4.5}

    def test_exit_bucket_map_invalid_json_raises(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP="not-json"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"Invalid JSON map format for EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP",
            ):
                AppConfig()

    def test_exit_bucket_map_non_dict_json_raises(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP='["not", "a", "dict"]'),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"Invalid JSON map format for EXIT_BUCKET_TO_TARGET_MULTIPLE_MAP",
            ):
                AppConfig()


class TestTradeSizingWarnings:
    """Warnings emitted by `_validate_config` for misconfigured fixed sizing."""

    def test_fixed_trade_size_below_min_logs_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(os.environ, _base_env(FIXED_TRADE_SIZE_USD="1"), clear=True):
            with caplog.at_level("WARNING"):
                AppConfig()
        assert "Fixed sizing will be rejected at runtime" in caplog.text

    def test_fixed_trade_size_above_max_logs_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(os.environ, _base_env(FIXED_TRADE_SIZE_USD="1000"), clear=True):
            with caplog.at_level("WARNING"):
                AppConfig()
        assert "Will be clamped to maximum" in caplog.text

    def test_legacy_exit_enrichment_warning_when_prediction_gate_disabled(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(TRADING_USE_LEGACY_EXIT_ENRICHMENT="true"),
            clear=True,
        ):
            with caplog.at_level("WARNING"):
                AppConfig()
        assert (
            "TRADING_USE_LEGACY_EXIT_ENRICHMENT=true has no effect when "
            "ENABLE_EXIT_MODEL_PREDICTIONS=false."
        ) in caplog.text


class TestUsd1SettlementConfig:
    """WS2-1 config surface and validation for USD1 settlement."""

    def test_defaults_enable_production_standard_multi_rail_runtime(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()

        assert config.ENABLE_SOL_INPUT is True
        assert config.ENABLE_USD1_SETTLEMENT is True
        assert config.USDC_SHARE_STABLE_BUCKET == Decimal("0.75")
        assert config.USD1_SHARE_STABLE_BUCKET == Decimal("0.25")
        assert config.MIN_STABLECOIN_OPERATIONAL_FLOOR_USD == Decimal("0.0")
        assert config.BANKROLL_RECONCILIATION_ENABLED is True
        assert config.BANKROLL_RECONCILIATION_INTERVAL_SECONDS == 300
        assert config.BANKROLL_DRIFT_WARN_ABS_USD == Decimal("10.0")
        assert config.BANKROLL_DRIFT_WARN_RATIO == Decimal("0.10")
        assert config.BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES == 3
        assert config.BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS == 1800
        assert config.BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD == 1
        assert config.BANKROLL_BOOTSTRAP_FROM_WALLET_ENABLED is True
        assert config.BANKROLL_BOOTSTRAP_ALLOW_STABLE_ONLY_DEGRADED is False
        assert config.REBALANCE_CHECK_INTERVAL_SECONDS == 21600
        assert config.REBALANCE_FAILURE_BACKOFF_SECONDS == 1800
        assert config.TARGET_SOL_ALLOCATION_PCT == Decimal("0.80")
        assert config.SWAP_PROVIDER == "direct"
        assert config.JUP_PROVIDER == "JUP_V1"
        assert config.ENABLED_STABLE_SETTLEMENT_MINTS == (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        assert (
            config.ALLOWED_MONITOR_QUOTE_TOKENS == ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT
        )

    def test_enabled_usd1_settlement_accepts_balanced_stable_shares(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_USD1_SETTLEMENT="true",
                USDC_SHARE_STABLE_BUCKET="0.50",
                USD1_SHARE_STABLE_BUCKET="0.50",
                MIN_STABLECOIN_OPERATIONAL_FLOOR_USD="25",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.ENABLED_STABLE_SETTLEMENT_MINTS == (
            USDC_MINT_ADDRESS,
            USD1_MINT_ADDRESS,
        )
        assert USD1_MINT_ADDRESS in config.ALLOWED_MONITOR_QUOTE_TOKENS
        assert config.ENABLED_STABLE_BUCKET_SHARES[USDC_MINT_ADDRESS] == Decimal("0.50")
        assert config.ENABLED_STABLE_BUCKET_SHARES[USD1_MINT_ADDRESS] == Decimal("0.50")

    def test_bankroll_reconciliation_config_overrides_parse(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                BANKROLL_RECONCILIATION_ENABLED="false",
                BANKROLL_RECONCILIATION_INTERVAL_SECONDS="123",
                BANKROLL_DRIFT_WARN_ABS_USD="42.5",
                BANKROLL_DRIFT_WARN_RATIO="0.33",
                BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES="4",
                BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS="900",
                BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD="2",
                BANKROLL_BOOTSTRAP_FROM_WALLET_ENABLED="false",
                BANKROLL_BOOTSTRAP_ALLOW_STABLE_ONLY_DEGRADED="true",
            ),
            clear=True,
        ):
            config = AppConfig()

        assert config.BANKROLL_RECONCILIATION_ENABLED is False
        assert config.BANKROLL_RECONCILIATION_INTERVAL_SECONDS == 123
        assert config.BANKROLL_DRIFT_WARN_ABS_USD == Decimal("42.5")
        assert config.BANKROLL_DRIFT_WARN_RATIO == Decimal("0.33")
        assert config.BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES == 4
        assert config.BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS == 900
        assert config.BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD == 2
        assert config.BANKROLL_BOOTSTRAP_FROM_WALLET_ENABLED is False
        assert config.BANKROLL_BOOTSTRAP_ALLOW_STABLE_ONLY_DEGRADED is True

    def test_live_buy_capital_source_parses(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(LIVE_BUY_CAPITAL_SOURCE="wallet_reconciled"),
            clear=True,
        ):
            config = AppConfig()

        assert config.LIVE_BUY_CAPITAL_SOURCE == "wallet_reconciled"

    def test_bankroll_reconciliation_interval_must_be_positive(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(BANKROLL_RECONCILIATION_INTERVAL_SECONDS="0"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"BANKROLL_RECONCILIATION_INTERVAL_SECONDS must be positive",
            ):
                AppConfig()

    def test_bankroll_drift_warn_thresholds_must_be_non_negative(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(BANKROLL_DRIFT_WARN_ABS_USD="-1"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"BANKROLL_DRIFT_WARN_ABS_USD must be non-negative",
            ):
                AppConfig()

        with patch.dict(
            os.environ,
            _base_env(BANKROLL_DRIFT_WARN_RATIO="-0.1"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"BANKROLL_DRIFT_WARN_RATIO must be non-negative",
            ):
                AppConfig()

    def test_bankroll_drift_detector_integers_must_be_positive(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES="0"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"BANKROLL_DRIFT_ALERT_CONSECUTIVE_BREACHES must be positive",
            ):
                AppConfig()

        with patch.dict(
            os.environ,
            _base_env(BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS="0"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"BANKROLL_DRIFT_LOG_COOLDOWN_SECONDS must be positive",
            ):
                AppConfig()

        with patch.dict(
            os.environ,
            _base_env(BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD="0"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"BANKROLL_DRIFT_MISMATCH_SKIP_ESCALATION_THRESHOLD must be positive",
            ):
                AppConfig()

    def test_live_buy_capital_source_must_be_known_value(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(LIVE_BUY_CAPITAL_SOURCE="wallet"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"LIVE_BUY_CAPITAL_SOURCE must be one of: ledger, wallet_reconciled",
            ):
                AppConfig()

    def test_explicit_usd1_monitor_quote_without_usd1_settlement_raises(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_USD1_SETTLEMENT="false",
                ALLOWED_MONITOR_QUOTE_TOKENS=USD1_MINT_ADDRESS,
                ENABLE_SOL_INPUT="false",
                SOL_QUOTED_TRADING_USE_FX_AWARE_ACCOUNTING="false",
                SOL_QUOTED_TRADING_USE_DIRECT_EXITS="false",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"ALLOWED_MONITOR_QUOTE_TOKENS cannot include USD1 when ENABLE_USD1_SETTLEMENT=false",
            ):
                AppConfig()

    def test_explicit_wsol_monitor_quote_without_sol_input_raises(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_SOL_INPUT="false",
                ALLOWED_MONITOR_QUOTE_TOKENS=WSOL_MINT_ADDRESS,
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"ALLOWED_MONITOR_QUOTE_TOKENS cannot include WSOL when ENABLE_SOL_INPUT=false",
            ):
                AppConfig()

    def test_disabling_usd1_settlement_reverts_default_stable_shares_to_usdc_only(
        self,
    ) -> None:
        with patch.dict(
            os.environ, _base_env(ENABLE_USD1_SETTLEMENT="false"), clear=True
        ):
            config = AppConfig()

        assert config.USDC_SHARE_STABLE_BUCKET == Decimal("1.0")
        assert config.USD1_SHARE_STABLE_BUCKET == Decimal("0.0")
        assert config.ENABLED_STABLE_SETTLEMENT_MINTS == (USDC_MINT_ADDRESS,)

    def test_enabled_stable_share_sum_must_equal_one(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_USD1_SETTLEMENT="true",
                USDC_SHARE_STABLE_BUCKET="0.60",
                USD1_SHARE_STABLE_BUCKET="0.30",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"Enabled stable bucket shares must sum to 1.0",
            ):
                AppConfig()

    def test_enabled_usd1_requires_positive_share(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_USD1_SETTLEMENT="true",
                USDC_SHARE_STABLE_BUCKET="1.0",
                USD1_SHARE_STABLE_BUCKET="0.0",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"ENABLE_USD1_SETTLEMENT=true requires USD1_SHARE_STABLE_BUCKET to be positive",
            ):
                AppConfig()

    def test_negative_stable_share_raises(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(USDC_SHARE_STABLE_BUCKET="-0.1"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"Stable bucket shares must be non-negative",
            ):
                AppConfig()

    def test_negative_stablecoin_operational_floor_raises(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(MIN_STABLECOIN_OPERATIONAL_FLOOR_USD="-1"),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"MIN_STABLECOIN_OPERATIONAL_FLOOR_USD must be non-negative",
            ):
                AppConfig()

    def test_stablecoin_floor_cannot_exceed_rebalance_max_amount(self) -> None:
        with patch.dict(
            os.environ,
            _base_env(
                ENABLE_USD1_SETTLEMENT="true",
                USDC_SHARE_STABLE_BUCKET="0.50",
                USD1_SHARE_STABLE_BUCKET="0.50",
                MIN_STABLECOIN_OPERATIONAL_FLOOR_USD="200",
                REBALANCE_MAX_AMOUNT_USD="50",
            ),
            clear=True,
        ):
            with pytest.raises(
                ValueError,
                match=r"MIN_STABLECOIN_OPERATIONAL_FLOOR_USD cannot exceed REBALANCE_MAX_AMOUNT_USD",
            ):
                AppConfig()


class TestAdditionalEdgeCases:
    """Small edge cases that have real operational impact."""

    def test_reference_price_pools_empty_env_falls_back_to_default(self) -> None:
        with patch.dict(os.environ, _base_env(REFERENCE_PRICE_POOLS=""), clear=True):
            config = AppConfig()
        assert config.REFERENCE_PRICE_POOLS == [
            "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
        ]

    def test_sol_usd_fallback_display_default(self) -> None:
        with patch.dict(os.environ, _base_env(), clear=True):
            config = AppConfig()
        assert config.SOL_USD_FALLBACK_DISPLAY == 70.0

    def test_sol_usd_fallback_display_env_override(self) -> None:
        with patch.dict(
            os.environ, _base_env(SOL_USD_FALLBACK_DISPLAY="85.5"), clear=True
        ):
            config = AppConfig()
        assert config.SOL_USD_FALLBACK_DISPLAY == 85.5

    def test_sol_usd_fallback_display_invalid_uses_default(self) -> None:
        with patch.dict(
            os.environ, _base_env(SOL_USD_FALLBACK_DISPLAY="nope"), clear=True
        ):
            config = AppConfig()
        assert config.SOL_USD_FALLBACK_DISPLAY == 70.0

    def test_allowed_monitor_quotes_all_invalid_warns_and_falls_back(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with patch.dict(
            os.environ,
            _base_env(ALLOWED_MONITOR_QUOTE_TOKENS="invalid1,123"),
            clear=True,
        ):
            with caplog.at_level("WARNING"):
                config = AppConfig()
        assert (
            config.ALLOWED_MONITOR_QUOTE_TOKENS == ALLOWED_MONITOR_QUOTE_TOKENS_DEFAULT
        )
        assert "resolved to empty set after validation; using defaults" in caplog.text
