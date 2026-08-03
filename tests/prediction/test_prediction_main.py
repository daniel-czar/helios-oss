# tests/test_prediction_main.py

import inspect
import io
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.prediction import main
from helios.config import AppConfig
from helios.database.core import DbCore
from helios.database.prediction import PredictionDataAccess
from helios.prediction.prediction_engine import PredictionEngine
from helios.prediction.workers import FrontierPredictionWorker, ExitPredictionWorker
from helios.prediction.metrics import PredictionMetricsManager
from helios.database.exceptions import DBConnectionError, QueryError


async def _await_all(*awaitables):
    """A replacement for asyncio.gather that awaits its inputs sequentially."""
    results = []
    for awaitable in awaitables:
        if inspect.isawaitable(awaitable):
            results.append(await awaitable)
        else:
            results.append(awaitable)
    return results


def _close_awaitables_and_raise(exc: Exception):
    """Ensure any created coroutines are closed before raising to avoid warnings."""

    def _side_effect(*awaitables, **_kwargs):
        for awaitable in awaitables:
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
        raise exc

    return _side_effect


@pytest.fixture(autouse=True)
def mock_setup_metrics_http(mocker):
    """Disable metrics HTTP server startup in tests."""
    mock = mocker.patch(
        "helios.prediction.main.setup_metrics_http", new_callable=AsyncMock
    )
    mock.return_value = None
    return mock


class TestMainAsync:
    """Test suite for the _main_async function."""

    @pytest.fixture(autouse=True)
    def setup(self):
        """Reset any module-level state before each test."""
        # Clear any cached loggers
        logging.getLogger("helios.prediction.main").handlers = []

    @pytest.fixture
    def mock_uuid(self, mocker):
        """Mock UUID generation for deterministic worker IDs."""
        mock_uuid_obj = MagicMock()
        mock_uuid_obj.hex = "abcd1234efgh5678ijkl9012mnop3456"
        mock_uuid_obj.__str__ = MagicMock(
            return_value="abcd1234efgh5678ijkl9012mnop3456"
        )
        # Configure __str__ to return a proper UUID string format
        mock_uuid_obj.__str__ = MagicMock(
            return_value="abcd1234efgh5678ijkl9012mnop3456"
        )
        mock_uuid_func = mocker.patch("helios.prediction.main.uuid.uuid4")
        mock_uuid_func.return_value = mock_uuid_obj
        return mock_uuid_func

    @pytest.fixture
    def mock_config(self, mocker):
        """Mock AppConfig with spec."""
        mock = mocker.patch("helios.prediction.main.AppConfig", spec=AppConfig)

        # Create a simple object that can store attributes normally
        class MockConfig:
            def __init__(self):
                self.DATABASE_URL = "postgresql://test:test@localhost/test"
                self.METRICS_ENABLED = True
                self.WORKER_ID = None
                self.ENABLE_EXIT_MODEL_PREDICTIONS = True
                # New preflight requirements in prediction.main
                self.FRONTIER_RUNTIME_FAMILY = "legacy_prediction_set"
                self.FEATURE_ORDER_PATH = "/fake/feature_order.json"
                self.EMBEDDING_PARAMS_PATH = "/fake/embedding_params.json"
                self.MODEL_DIR = "/fake"
                # Versions used for ModelLoader preflight (patched below)
                self.FRONTIER_MODEL_VERSION = "v1.0"
                self.FAISS_INDEX_VERSION = "v1.0"
                self.FAISS_LABELS_VERSION = "v1.0"
                self.EXIT_MODEL_VERSION = "v1.0"
                self.FRONTIER_MODEL_ARTIFACT_NAME = "frontier_model_xgb_buy_v1"
                self.FRONTIER_CALIBRATION_ARTIFACT_NAME = (
                    "frontier_threshold_gate_xgb_raw_balanced_040_v1"
                )
                self.PREDICTION_FUNNEL_ARTIFACT_NAME = "decision_funnel_v1_manifest"
                self.PREDICTION_FUNNEL_ARTIFACT_VERSION = "1.0.0"
                self.FRONTIER_USE_FAISS = False

        config_instance = MockConfig()
        mock.return_value = config_instance

        # Patch Path checks in prediction.main to avoid filesystem dependency
        class FakePath:
            def __init__(self, path):
                self._path = path

            def exists(self):
                return True

            def open(self, mode="r"):
                class _CM:
                    def __enter__(self_inner):
                        return io.StringIO("{}")

                    def __exit__(self_inner, exc_type, exc, tb):
                        return False

                return _CM()

        mocker.patch("helios.prediction.main.Path", FakePath)

        # Patch DB preflight to a no-op and ModelLoader to a stub
        async def _noop_preflight_db(_core, _config, _logger):
            return None

        mocker.patch("helios.prediction.main._preflight_db", _noop_preflight_db)

        class FakeModelLoader:
            def __init__(self, *_args, **_kwargs):
                pass

            def get_artifact(self, *_args, **_kwargs):
                return object()

        mocker.patch("helios.prediction.main.ModelLoader", FakeModelLoader)
        return mock, config_instance

    @pytest.fixture
    def mock_setup_logging(self, mocker):
        """Mock setup_logging function."""
        return mocker.patch("helios.prediction.main.setup_logging")

    @pytest.fixture
    def mock_db_core(self, mocker):
        """Mock DbCore with spec."""
        mock = mocker.patch("helios.prediction.main.DbCore", spec=DbCore)
        core_instance = MagicMock(spec=DbCore)
        core_instance.close_pool = MagicMock()
        mock.return_value = core_instance
        return mock, core_instance

    @pytest.fixture
    def mock_prediction_data_access(self, mocker):
        """Mock PredictionDataAccess with spec."""
        mock = mocker.patch(
            "helios.prediction.main.PredictionDataAccess", spec=PredictionDataAccess
        )
        data_access_instance = MagicMock(spec=PredictionDataAccess)
        mock.return_value = data_access_instance
        return mock, data_access_instance

    @pytest.fixture
    def mock_prediction_engine(self, mocker):
        """Mock PredictionEngine with spec."""
        mock = mocker.patch(
            "helios.prediction.main.PredictionEngine", spec=PredictionEngine
        )
        engine_instance = MagicMock(spec=PredictionEngine)
        mock.return_value = engine_instance
        return mock, engine_instance

    @pytest.fixture
    def mock_metrics_manager(self, mocker):
        """Mock PredictionMetricsManager with spec."""
        mock = mocker.patch(
            "helios.prediction.main.PredictionMetricsManager",
            spec=PredictionMetricsManager,
        )
        manager_instance = MagicMock(spec=PredictionMetricsManager)
        manager_instance.run_heartbeat_loop = AsyncMock(return_value=None)
        mock.return_value = manager_instance
        return mock, manager_instance

    @pytest.fixture
    def mock_frontier_worker(self, mocker):
        """Mock FrontierPredictionWorker with spec."""
        mock = mocker.patch(
            "helios.prediction.main.FrontierPredictionWorker",
            spec=FrontierPredictionWorker,
        )
        worker_instance = MagicMock(spec=FrontierPredictionWorker)
        worker_instance.run = AsyncMock(return_value=None)
        mock.return_value = worker_instance
        return mock, worker_instance

    @pytest.fixture
    def mock_exit_worker(self, mocker):
        """Mock ExitPredictionWorker with spec."""
        mock = mocker.patch(
            "helios.prediction.main.ExitPredictionWorker", spec=ExitPredictionWorker
        )
        worker_instance = MagicMock(spec=ExitPredictionWorker)
        worker_instance.run = AsyncMock(return_value=None)
        mock.return_value = worker_instance
        return mock, worker_instance

    @pytest.mark.asyncio
    async def test_successful_startup_and_run(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mock_metrics_manager,
        mock_frontier_worker,
        mock_exit_worker,
        mocker,
    ):
        """
        GIVEN: All components are properly configured and available
        WHEN: The main async function is called
        THEN: All components should initialize and run concurrently
        """
        # GIVEN: All components are properly mocked
        config_mock, config_instance = mock_config
        db_core_mock, core_instance = mock_db_core
        data_access_mock, data_access_instance = mock_prediction_data_access
        metrics_mock, metrics_instance = mock_metrics_manager
        frontier_mock, frontier_instance = mock_frontier_worker
        exit_mock, exit_instance = mock_exit_worker

        # Mock asyncio.gather to await all tasks and complete immediately
        mock_gather = mocker.patch(
            "helios.prediction.main.asyncio.gather", new_callable=AsyncMock
        )
        mock_gather.side_effect = _await_all

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: Worker ID should be set correctly (first 8 chars of hex)
        assert config_instance.WORKER_ID == "abcd1234"

        # THEN: All components should be initialized in the correct order
        mock_setup_logging.assert_called_once_with(config_instance)
        db_core_mock.assert_called_once_with(
            config_instance.DATABASE_URL, config_instance
        )
        data_access_mock.assert_called_once_with(core_instance)
        # Use the engine mock directly, not as a tuple
        mock_prediction_engine[0].assert_called_once_with(
            data_access_instance, config_instance
        )

        # THEN: Workers should be created with correct dependencies
        frontier_mock.assert_called_once()
        exit_mock.assert_called_once()
        metrics_mock.assert_called_once_with(config_instance)

        # THEN: All three tasks should be run concurrently
        # Simply verify gather was called once (coroutine comparison is not reliable)
        mock_gather.assert_called_once()

        # THEN: Cleanup should be called
        core_instance.close_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_frontier_only_startup_skips_exit_artifact_preflight_and_worker(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mock_metrics_manager,
        mock_frontier_worker,
        mock_exit_worker,
        mocker,
    ):
        """Disabling exit predictions keeps startup frontier-only and skips exit artifacts."""
        _config_mock, config_instance = mock_config
        _db_core_mock, _core_instance = mock_db_core
        _data_access_mock, _data_access_instance = mock_prediction_data_access
        _metrics_mock, _metrics_instance = mock_metrics_manager
        frontier_mock, _frontier_instance = mock_frontier_worker
        exit_mock, _exit_instance = mock_exit_worker
        config_instance.ENABLE_EXIT_MODEL_PREDICTIONS = False

        loader_instance = MagicMock()
        loader_instance.get_artifact.return_value = object()
        mocker.patch(
            "helios.prediction.main.ModelLoader",
            autospec=True,
            return_value=loader_instance,
        )

        mock_gather = mocker.patch(
            "helios.prediction.main.asyncio.gather",
            new_callable=AsyncMock,
        )
        mock_gather.side_effect = _await_all

        await main._main_async()

        frontier_mock.assert_called_once()
        exit_mock.assert_not_called()
        assert len(mock_gather.call_args.args) == 2
        artifact_calls = [
            call.args for call in loader_instance.get_artifact.call_args_list
        ]
        assert (
            "exit_model_mcc",
            config_instance.EXIT_MODEL_VERSION,
        ) not in artifact_calls

    @pytest.mark.asyncio
    async def test_decision_funnel_startup_preflights_manifest_without_legacy_artifacts(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mock_metrics_manager,
        mock_frontier_worker,
        mock_exit_worker,
        mocker,
    ):
        """decision_funnel_v1 validates its manifest and bypasses legacy artifacts."""
        _config_mock, config_instance = mock_config
        _db_core_mock, _core_instance = mock_db_core
        _data_access_mock, _data_access_instance = mock_prediction_data_access
        _metrics_mock, _metrics_instance = mock_metrics_manager
        frontier_mock, _frontier_instance = mock_frontier_worker
        exit_mock, _exit_instance = mock_exit_worker
        config_instance.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        config_instance.ENABLE_EXIT_MODEL_PREDICTIONS = False
        config_instance.FRONTIER_USE_FAISS = True
        config_instance.FEATURE_ORDER_PATH = "/legacy/feature_order.json"
        config_instance.EMBEDDING_PARAMS_PATH = "/legacy/embedding_params.json"

        class ForbiddenPath:
            def __init__(self, path):
                raise AssertionError(f"legacy JSON preflight should not read {path}")

        mocker.patch("helios.prediction.main.Path", ForbiddenPath)

        loader_instance = MagicMock()
        loader_instance.get_artifact.return_value = {
            "runtime_family": "decision_funnel_v1",
            "runtime_version": "pumpswap_decision_funnel_v1.0.0",
            "models": [
                {
                    "id": "model_a",
                    "status": "pending",
                    "artifact_name": "specialist_model_a",
                    "artifact_version": "1.0.0",
                },
                {
                    "id": "model_b",
                    "status": "inactive",
                    "artifact_name": "specialist_model_b",
                    "artifact_version": "1.0.0",
                },
            ],
        }
        mocker.patch(
            "helios.prediction.main.ModelLoader",
            autospec=True,
            return_value=loader_instance,
        )

        mock_gather = mocker.patch(
            "helios.prediction.main.asyncio.gather",
            new_callable=AsyncMock,
        )
        mock_gather.side_effect = _await_all

        await main._main_async()

        loader_instance.get_artifact.assert_called_once_with(
            config_instance.PREDICTION_FUNNEL_ARTIFACT_NAME,
            config_instance.PREDICTION_FUNNEL_ARTIFACT_VERSION,
        )
        artifact_calls = [
            call.args for call in loader_instance.get_artifact.call_args_list
        ]
        assert (
            config_instance.FRONTIER_MODEL_ARTIFACT_NAME,
            config_instance.FRONTIER_MODEL_VERSION,
        ) not in artifact_calls
        assert (
            config_instance.FRONTIER_CALIBRATION_ARTIFACT_NAME,
            config_instance.FRONTIER_MODEL_VERSION,
        ) not in artifact_calls
        assert (
            "faiss_index",
            config_instance.FAISS_INDEX_VERSION,
        ) not in artifact_calls
        assert (
            "faiss_embedding_labels",
            config_instance.FAISS_LABELS_VERSION,
        ) not in artifact_calls
        frontier_mock.assert_called_once()
        exit_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_decision_funnel_startup_rejects_active_rules_without_evaluators(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mock_metrics_manager,
        mock_frontier_worker,
        mock_exit_worker,
        mocker,
    ):
        """Startup fails when active hard-gate rules have no executable evaluators."""
        _config_mock, config_instance = mock_config
        _db_core_mock, _core_instance = mock_db_core
        _data_access_mock, _data_access_instance = mock_prediction_data_access
        config_instance.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        config_instance.ENABLE_EXIT_MODEL_PREDICTIONS = False

        loader_instance = MagicMock()
        loader_instance.get_artifact.return_value = {
            "runtime_family": "decision_funnel_v1",
            "runtime_version": "pumpswap_decision_funnel_v1.0.0",
            "stage_sets": [
                {
                    "id": "stage1_cascade_v1",
                    "kind": "hard_gate",
                    "status": "active",
                    "enabled_rules": ["g0"],
                    "terminal_routes": {"reject": "stage1_reject"},
                }
            ],
            "terminal_mapping": {
                "buy_routes": [],
                "no_buy_routes": ["stage1_reject"],
            },
        }
        mocker.patch(
            "helios.prediction.main.ModelLoader",
            autospec=True,
            return_value=loader_instance,
        )

        await main._main_async()

        mock_prediction_engine[0].assert_not_called()
        mock_frontier_worker[0].assert_not_called()
        mock_exit_worker[0].assert_not_called()
        loader_instance.get_artifact.assert_called_once_with(
            config_instance.PREDICTION_FUNNEL_ARTIFACT_NAME,
            config_instance.PREDICTION_FUNNEL_ARTIFACT_VERSION,
        )

    @pytest.mark.asyncio
    async def test_decision_funnel_startup_preflights_active_sidecar_package(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mock_metrics_manager,
        mock_frontier_worker,
        mock_exit_worker,
        mocker,
    ):
        """decision_funnel_v1 startup validates active sidecar package artifacts."""
        _config_mock, config_instance = mock_config
        _db_core_mock, _core_instance = mock_db_core
        _data_access_mock, _data_access_instance = mock_prediction_data_access
        _metrics_mock, metrics_instance = mock_metrics_manager
        frontier_mock, _frontier_instance = mock_frontier_worker
        exit_mock, _exit_instance = mock_exit_worker
        config_instance.FRONTIER_RUNTIME_FAMILY = "decision_funnel_v1"
        config_instance.ENABLE_EXIT_MODEL_PREDICTIONS = False

        manifest_payload = {
            "runtime_family": "decision_funnel_v1",
            "runtime_version": "pumpswap_decision_funnel_v1.0.0",
            "sidecars": [
                {
                    "id": "neighborhood_similarity_v1",
                    "status": "active",
                    "package_artifact_name": (
                        "sidecar_package_neighborhood_similarity_v1"
                    ),
                    "package_artifact_version": "1.0.0",
                    "mode": "fresh_transform",
                    "required_for": ["model_b"],
                    "fail_behavior": "fail_closed",
                    "output_columns": ["neighbor_label_ratio"],
                }
            ],
            "models": [
                {
                    "id": "model_b",
                    "status": "active",
                    "artifact_name": "specialist_model_b",
                    "artifact_version": "1.0.0",
                    "consumes": [
                        "base_features",
                        "sidecar.neighborhood_similarity_v1",
                    ],
                    "terminal_routes": {
                        "buy": "model_b_buy",
                        "no_buy": "model_b_no_buy",
                    },
                }
            ],
            "terminal_mapping": {
                "buy_routes": ["model_b_buy"],
                "no_buy_routes": ["model_b_no_buy"],
            },
            "arbitration": {"status": "active", "priority": ["model_b"]},
        }
        package_payload = {
            "artifact_kind": "sidecar_package",
            "sidecar_package_id": "neighborhood_similarity_package_v1",
            "artifact_fingerprint": "package_fp_v1",
            "required_sidecar_recipe_ids": ["neighborhood_similarity_recipe_v1"],
            "required_sidecar_state_refs": [
                {
                    "sidecar_state_id": "neighborhood_state_v1",
                    "sidecar_recipe_id": "neighborhood_similarity_recipe_v1",
                    "artifact_fingerprint": "state_fp_v1",
                }
            ],
            "required_sidecar_frame_refs": [
                {
                    "dataset_id": "fresh_pumpswap_eval_v1",
                    "sidecar_frame_id": "neighborhood_similarity_frame_v1",
                    "artifact_fingerprint": "frame_fp_v1",
                }
            ],
            "expected_output_schemas": {
                "fresh_pumpswap_eval_v1:neighborhood_similarity_frame_v1": [
                    {"name": "neighbor_label_ratio", "kind": "score"}
                ]
            },
            "expected_materialization_modes": {
                "fresh_pumpswap_eval_v1:neighborhood_similarity_frame_v1": (
                    "fresh_transform"
                )
            },
            "package_validation_status": "passed",
            "required_package_kind": "scorer",
            "semantic_validation_required": True,
            "semantic_contract_refs": ["neighborhood_similarity_semantic_v1"],
            "target_access_audit": {
                "loaded_label_sources": [],
                "loaded_target_sources": [],
                "evaluation_deferred_until_after_freeze": True,
                "passed": True,
            },
            "upstream_artifacts": [
                {
                    "artifact_kind": "sidecar_state",
                    "artifact_id": "neighborhood_state_v1",
                    "artifact_fingerprint": "state_fp_v1",
                },
                {
                    "artifact_kind": "sidecar_frame",
                    "artifact_id": (
                        "fresh_pumpswap_eval_v1:neighborhood_similarity_frame_v1"
                    ),
                    "artifact_fingerprint": "frame_fp_v1",
                },
                {
                    "artifact_kind": "semantic_contract",
                    "artifact_id": "neighborhood_similarity_semantic_v1",
                    "artifact_fingerprint": "semantic_fp_v1",
                },
            ],
        }
        model_payload = {
            "artifact_kind": "decision_funnel_model_stage",
            "model_id": "model_b",
            "validation_status": "passed",
            "consumes": [
                "base_features",
                "sidecar.neighborhood_similarity_v1",
            ],
            "terminal_routes": {
                "buy": "model_b_buy",
                "no_buy": "model_b_no_buy",
            },
            "output_fields": ["outcome", "score"],
            "evaluator_kind": "production_scorer_future",
        }
        loader_instance = MagicMock()
        loader_instance.get_artifact.side_effect = [
            manifest_payload,
            package_payload,
            model_payload,
        ]
        mocker.patch(
            "helios.prediction.main.ModelLoader",
            autospec=True,
            return_value=loader_instance,
        )
        mock_gather = mocker.patch(
            "helios.prediction.main.asyncio.gather",
            new_callable=AsyncMock,
        )
        mock_gather.side_effect = _await_all

        await main._main_async()

        artifact_calls = [
            call.args for call in loader_instance.get_artifact.call_args_list
        ]
        assert artifact_calls == [
            (
                config_instance.PREDICTION_FUNNEL_ARTIFACT_NAME,
                config_instance.PREDICTION_FUNNEL_ARTIFACT_VERSION,
            ),
            ("sidecar_package_neighborhood_similarity_v1", "1.0.0"),
            ("specialist_model_b", "1.0.0"),
        ]
        metrics_instance.set_decision_funnel_topology_summary.assert_called_once()
        topology_summary = (
            metrics_instance.set_decision_funnel_topology_summary.call_args.args[0]
        )
        assert topology_summary.active_specialist_models == 1
        assert topology_summary.active_required_sidecars == 1
        assert topology_summary.loaded_model_artifacts == 1
        assert topology_summary.loaded_sidecar_packages == 1
        frontier_mock.assert_called_once()
        exit_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_metrics_startup_logger_failure_does_not_abort_service(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mock_metrics_manager,
        mock_frontier_worker,
        mock_exit_worker,
        mock_setup_metrics_http,
        mocker,
    ):
        """Metrics-startup warning logging is best-effort and must not block worker startup."""
        _config_mock, _config_instance = mock_config
        _db_core_mock, core_instance = mock_db_core
        mock_setup_metrics_http.side_effect = RuntimeError("Port busy")

        mock_gather = mocker.patch(
            "helios.prediction.main.asyncio.gather",
            new_callable=AsyncMock,
        )
        mock_gather.side_effect = _await_all

        logger_instance = MagicMock()
        logger_instance.warning = MagicMock(side_effect=RuntimeError("logger down"))
        mocker.patch(
            "helios.prediction.main.logging.getLogger", return_value=logger_instance
        )

        await main._main_async()

        mock_gather.assert_called_once()
        logger_instance.critical.assert_not_called()
        core_instance.close_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_config_initialization_failure(self, mock_uuid, mocker):
        """
        GIVEN: AppConfig raises an exception during initialization
        WHEN: The main async function is called
        THEN: The error should be logged as critical and handled gracefully
        """
        # GIVEN: AppConfig raises an exception
        mock_config = mocker.patch("helios.prediction.main.AppConfig", spec=AppConfig)
        mock_config.side_effect = ValueError(
            "Invalid configuration: DATABASE_URL not set"
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: The error should be logged as critical
        logger_instance.critical.assert_called_once()
        assert "Invalid configuration" in str(logger_instance.critical.call_args[0][0])

    @pytest.mark.asyncio
    async def test_database_connection_failure(
        self, mock_uuid, mock_config, mock_setup_logging, mocker
    ):
        """
        GIVEN: DbCore initialization fails with connection error
        WHEN: The main async function is called
        THEN: The error should be logged and no pool cleanup attempted
        """
        # GIVEN: DbCore initialization fails
        config_mock, config_instance = mock_config
        mock_db_core = mocker.patch("helios.prediction.main.DbCore", spec=DbCore)
        mock_db_core.side_effect = DBConnectionError(
            "Cannot connect to database: connection refused"
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: The error should be logged
        logger_instance.critical.assert_called_once()
        assert "Cannot connect to database" in str(
            logger_instance.critical.call_args[0][0]
        )

        # THEN: Shutdown message should still be logged
        logger_instance.info.assert_called_with("Prediction Service is shutting down.")

    @pytest.mark.asyncio
    async def test_prediction_engine_initialization_failure(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mocker,
    ):
        """
        GIVEN: PredictionEngine fails to initialize (e.g., model loading error)
        WHEN: The main async function is called
        THEN: Error should be logged and database pool should be cleaned up
        """
        # GIVEN: PredictionEngine fails to initialize
        config_mock, config_instance = mock_config
        db_core_mock, core_instance = mock_db_core
        data_access_mock, data_access_instance = mock_prediction_data_access

        mock_prediction_engine = mocker.patch(
            "helios.prediction.main.PredictionEngine", spec=PredictionEngine
        )
        mock_prediction_engine.side_effect = RuntimeError(
            "Model loading failed: file not found"
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: Error should be logged
        logger_instance.critical.assert_called_once()
        assert "Model loading failed" in str(logger_instance.critical.call_args[0][0])

        # THEN: Database pool should be cleaned up
        core_instance.close_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_worker_runtime_failure(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mock_metrics_manager,
        mock_frontier_worker,
        mock_exit_worker,
        mocker,
    ):
        """
        GIVEN: All components initialize successfully but frontier worker fails during execution
        WHEN: The main async function is called
        THEN: Error should be logged and cleanup should still happen
        """
        # GIVEN: All components initialize successfully
        config_mock, config_instance = mock_config
        db_core_mock, core_instance = mock_db_core
        metrics_mock, metrics_instance = mock_metrics_manager
        frontier_mock, frontier_instance = mock_frontier_worker
        exit_mock, exit_instance = mock_exit_worker

        # GIVEN: Frontier worker fails during execution
        frontier_instance.run.side_effect = QueryError(
            "Database query failed: connection lost"
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # Mock asyncio.gather to propagate the exception and close passed coroutines
        mock_gather = mocker.patch(
            "helios.prediction.main.asyncio.gather", new_callable=AsyncMock
        )
        mock_gather.side_effect = _close_awaitables_and_raise(
            QueryError("Database query failed: connection lost")
        )

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: Error should be logged
        logger_instance.critical.assert_called_once()
        assert "Database query failed" in str(logger_instance.critical.call_args[0][0])

        # THEN: Cleanup should still happen
        core_instance.close_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_cleanup_exception_handling(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mock_metrics_manager,
        mock_frontier_worker,
        mock_exit_worker,
        mocker,
    ):
        """
        GIVEN: Normal setup but close_pool raises an exception
        WHEN: The main async function is called
        THEN: Shutdown message should still be logged before the exception propagates
        """
        # GIVEN: Normal setup
        config_mock, config_instance = mock_config
        db_core_mock, core_instance = mock_db_core

        # GIVEN: close_pool raises an exception
        core_instance.close_pool.side_effect = RuntimeError(
            "Failed to close connection pool"
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # Make gather complete immediately
        mock_gather = mocker.patch(
            "helios.prediction.main.asyncio.gather", new_callable=AsyncMock
        )
        mock_gather.side_effect = _await_all

        # WHEN: The main async function is called
        with pytest.raises(RuntimeError, match="Failed to close connection pool"):
            await main._main_async()

        # THEN: Shutdown message should still be logged
        logger_instance.info.assert_called_with("Prediction Service is shutting down.")

    @pytest.mark.asyncio
    async def test_shutdown_logger_failure_still_closes_pool(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mock_metrics_manager,
        mock_frontier_worker,
        mock_exit_worker,
        mocker,
    ):
        """Shutdown logging failure must not prevent core cleanup in the finally block."""
        _config_mock, _config_instance = mock_config
        _db_core_mock, core_instance = mock_db_core

        mock_gather = mocker.patch(
            "helios.prediction.main.asyncio.gather",
            new_callable=AsyncMock,
        )
        mock_gather.side_effect = _await_all

        logger_instance = MagicMock()

        def _info_side_effect(message, *args, **kwargs):  # noqa: ANN001
            rendered = message % args if args else message
            if rendered == "Prediction Service is shutting down.":
                raise RuntimeError("logger down")
            return None

        logger_instance.info = MagicMock(side_effect=_info_side_effect)
        mocker.patch(
            "helios.prediction.main.logging.getLogger", return_value=logger_instance
        )

        await main._main_async()

        core_instance.close_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_worker_id_truncation(self, mocker):
        """
        GIVEN: UUID generates a full hex string
        WHEN: Worker ID is created
        THEN: It should be truncated to exactly 8 characters
        """
        # GIVEN: UUID with specific value
        mock_uuid_obj = MagicMock()
        mock_uuid_obj.hex = "1234567890abcdef1234567890abcdef"
        mock_uuid_obj.__str__ = MagicMock(
            return_value="1234567890abcdef1234567890abcdef"
        )
        mock_uuid_func = mocker.patch("helios.prediction.main.uuid.uuid4")
        mock_uuid_func.return_value = mock_uuid_obj

        mock_config = mocker.patch("helios.prediction.main.AppConfig", spec=AppConfig)

        # Use a simple class to store attributes
        class MockConfig:
            def __init__(self):
                self.DATABASE_URL = "postgresql://test:test@localhost/test"
                self.METRICS_ENABLED = True
                self.WORKER_ID = None

        config_instance = MockConfig()

        mock_config.return_value = config_instance

        # Prevent further execution
        mocker.patch(
            "helios.prediction.main.setup_logging", side_effect=Exception("Stop here")
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: Worker ID should be first 8 characters
        assert config_instance.WORKER_ID == "12345678"

    @pytest.mark.asyncio
    async def test_logging_initialization_order(self, mock_uuid, mocker):
        """
        GIVEN: Config and logging setup functions
        WHEN: Service initializes
        THEN: Config must be loaded before logging is set up
        """
        # GIVEN: Tracking call order
        call_order = []

        mock_config = mocker.patch("helios.prediction.main.AppConfig", spec=AppConfig)
        config_instance = MagicMock()  # Remove spec to allow dynamic attributes
        config_instance.DATABASE_URL = "postgresql://test:test@localhost/test"
        config_instance.METRICS_ENABLED = True
        config_instance.WORKER_ID = None
        mock_config.side_effect = lambda: call_order.append("config") or config_instance

        mock_setup = mocker.patch("helios.prediction.main.setup_logging")
        mock_setup.side_effect = lambda _: call_order.append("logging")

        # Stop execution after logging setup
        mocker.patch(
            "helios.prediction.main.DbCore", side_effect=Exception("Stop here")
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: Config should be loaded before logging is set up
        assert call_order == ["config", "logging"]

    @pytest.mark.asyncio
    async def test_metrics_manager_initialization_failure(
        self,
        mock_uuid,
        mock_config,
        mock_setup_logging,
        mock_db_core,
        mock_prediction_data_access,
        mock_prediction_engine,
        mocker,
    ):
        """
        GIVEN: PredictionMetricsManager fails to initialize
        WHEN: The main async function is called
        THEN: Error should be logged and resources cleaned up
        """
        # GIVEN: Setup succeeds up to metrics manager
        config_mock, config_instance = mock_config
        db_core_mock, core_instance = mock_db_core

        # GIVEN: Metrics manager fails
        mock_metrics = mocker.patch(
            "helios.prediction.main.PredictionMetricsManager",
            spec=PredictionMetricsManager,
        )
        mock_metrics.side_effect = RuntimeError("Failed to bind to metrics port")

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: Error should be logged
        logger_instance.critical.assert_called_once()
        assert "Failed to bind to metrics port" in str(
            logger_instance.critical.call_args[0][0]
        )

        # THEN: Resources should be cleaned up
        core_instance.close_pool.assert_called_once()


class TestMain:
    """Test suite for the synchronous main wrapper."""

    def test_successful_execution(self, mocker):
        """
        GIVEN: _main_async completes successfully
        WHEN: main is called
        THEN: asyncio.run should be called with _main_async
        """
        # GIVEN: _main_async completes successfully
        sentinel = object()

        def _fake_main_async():
            return sentinel

        mocker.patch("helios.prediction.main._main_async", new=_fake_main_async)
        mock_asyncio_run = mocker.patch("helios.prediction.main.asyncio.run")

        # WHEN: main is called
        main.main()

        # THEN: asyncio.run should be called with _main_async
        mock_asyncio_run.assert_called_once_with(sentinel)

    def test_keyboard_interrupt_handling(self, mocker):
        """
        GIVEN: User interrupts the service with Ctrl+C
        WHEN: main is called
        THEN: A graceful shutdown message should be printed
        """

        # GIVEN: asyncio.run raises KeyboardInterrupt, avoid creating a real coroutine
        def _fake_main_async():
            return object()

        mocker.patch("helios.prediction.main._main_async", new=_fake_main_async)
        mocker.patch(
            "helios.prediction.main.asyncio.run", side_effect=KeyboardInterrupt()
        )

        mock_print = mocker.patch("builtins.print")

        # WHEN: main is called
        main.main()  # Should not raise

        # THEN: A message should be printed
        mock_print.assert_called_once_with("\nPrediction Service stopped by user.")

    def test_other_exception_propagation(self, mocker):
        """
        GIVEN: asyncio.run raises a non-KeyboardInterrupt exception
        WHEN: main is called
        THEN: The exception should propagate
        """

        # GIVEN: asyncio.run raises a different exception, avoid creating a real coroutine
        def _fake_main_async():
            return object()

        mocker.patch("helios.prediction.main._main_async", new=_fake_main_async)
        mocker.patch(
            "helios.prediction.main.asyncio.run",
            side_effect=RuntimeError("Event loop error"),
        )

        # WHEN/THEN: main is called, exception should propagate
        with pytest.raises(RuntimeError, match="Event loop error"):
            main.main()


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    @pytest.mark.asyncio
    async def test_empty_worker_id(self, mocker):
        """
        GIVEN: UUID returns empty hex string (edge case)
        WHEN: Worker ID is created
        THEN: Should handle gracefully with empty string
        """
        # GIVEN: UUID returns empty string
        mock_uuid_obj = MagicMock()
        mock_uuid_obj.hex = ""
        mock_uuid_obj.__str__ = MagicMock(return_value="")
        mock_uuid_func = mocker.patch("helios.prediction.main.uuid.uuid4")
        mock_uuid_func.return_value = mock_uuid_obj

        mock_config = mocker.patch("helios.prediction.main.AppConfig", spec=AppConfig)

        # Use a simple class to store attributes
        class MockConfig:
            def __init__(self):
                self.DATABASE_URL = "postgresql://test:test@localhost/test"
                self.METRICS_ENABLED = True
                self.WORKER_ID = None

        config_instance = MockConfig()

        mock_config.return_value = config_instance

        # Stop after config
        mocker.patch(
            "helios.prediction.main.setup_logging", side_effect=Exception("Stop")
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        mock_logger.return_value = MagicMock()

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: Worker ID should be empty string (slice of empty is empty)
        assert config_instance.WORKER_ID == ""

    @pytest.mark.asyncio
    async def test_all_workers_fail_immediately(self, mocker):
        """
        GIVEN: All workers fail immediately on startup
        WHEN: The service tries to run
        THEN: Should log the first failure and cleanup properly
        """
        # GIVEN: All setup succeeds
        mock_uuid_obj = MagicMock()
        mock_uuid_obj.hex = "test1234"
        mock_uuid_obj.__str__ = MagicMock(return_value="test1234")
        mocker.patch("helios.prediction.main.uuid.uuid4").return_value = mock_uuid_obj

        class MockConfig:
            def __init__(self):
                self.DATABASE_URL = "postgresql://test:test@localhost/test"
                self.METRICS_ENABLED = True
                self.WORKER_ID = None
                self.ENABLE_EXIT_MODEL_PREDICTIONS = True
                self.FRONTIER_RUNTIME_FAMILY = "legacy_prediction_set"
                self.FEATURE_ORDER_PATH = "/fake/feature_order.json"
                self.EMBEDDING_PARAMS_PATH = "/fake/embedding_params.json"
                self.MODEL_DIR = "/fake"
                self.FRONTIER_MODEL_VERSION = "v1.0"
                self.FAISS_INDEX_VERSION = "v1.0"
                self.FAISS_LABELS_VERSION = "v1.0"
                self.EXIT_MODEL_VERSION = "v1.0"
                self.FRONTIER_MODEL_ARTIFACT_NAME = "frontier_model_xgb_buy_v1"
                self.FRONTIER_CALIBRATION_ARTIFACT_NAME = (
                    "frontier_threshold_gate_xgb_raw_balanced_040_v1"
                )
                self.PREDICTION_FUNNEL_ARTIFACT_NAME = "decision_funnel_v1_manifest"
                self.PREDICTION_FUNNEL_ARTIFACT_VERSION = "1.0.0"
                self.FRONTIER_USE_FAISS = False

        config_instance = MockConfig()
        mocker.patch(
            "helios.prediction.main.AppConfig", spec=AppConfig
        ).return_value = config_instance
        mocker.patch("helios.prediction.main.setup_logging")

        # Patch Path, DB preflight, and ModelLoader like in fixture
        class FakePath:
            def __init__(self, path):
                self._path = path

            def exists(self):
                return True

            def open(self, mode="r"):
                class _CM:
                    def __enter__(self_inner):
                        return io.StringIO("{}")

                    def __exit__(self_inner, exc_type, exc, tb):
                        return False

                return _CM()

        mocker.patch("helios.prediction.main.Path", FakePath)

        async def _noop_preflight_db(_core, _config, _logger):
            return None

        mocker.patch("helios.prediction.main._preflight_db", _noop_preflight_db)

        class FakeModelLoader:
            def __init__(self, *_args, **_kwargs):
                pass

            def get_artifact(self, *_args, **_kwargs):
                return object()

        mocker.patch("helios.prediction.main.ModelLoader", FakeModelLoader)

        core_instance = MagicMock(spec=DbCore)
        mocker.patch("helios.prediction.main.DbCore", spec=DbCore).return_value = (
            core_instance
        )
        mocker.patch(
            "helios.prediction.main.PredictionDataAccess", spec=PredictionDataAccess
        )
        mocker.patch("helios.prediction.main.PredictionEngine", spec=PredictionEngine)

        # GIVEN: All workers fail
        frontier_worker = MagicMock(spec=FrontierPredictionWorker)
        frontier_worker.run = AsyncMock(
            side_effect=RuntimeError("Frontier worker failed")
        )
        mocker.patch(
            "helios.prediction.main.FrontierPredictionWorker",
            spec=FrontierPredictionWorker,
        ).return_value = frontier_worker

        exit_worker = MagicMock(spec=ExitPredictionWorker)
        exit_worker.run = AsyncMock(side_effect=RuntimeError("Exit worker failed"))
        mocker.patch(
            "helios.prediction.main.ExitPredictionWorker", spec=ExitPredictionWorker
        ).return_value = exit_worker

        metrics = MagicMock(spec=PredictionMetricsManager)
        metrics.run_heartbeat_loop = AsyncMock(
            side_effect=RuntimeError("Metrics failed")
        )
        mocker.patch(
            "helios.prediction.main.PredictionMetricsManager",
            spec=PredictionMetricsManager,
        ).return_value = metrics

        # asyncio.gather will raise the first exception
        mock_gather = mocker.patch(
            "helios.prediction.main.asyncio.gather", new_callable=AsyncMock
        )
        mock_gather.side_effect = _close_awaitables_and_raise(
            RuntimeError("Frontier worker failed")
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: Should log the first failure and cleanup
        logger_instance.critical.assert_called_once()
        assert "Frontier worker failed" in str(logger_instance.critical.call_args[0][0])
        core_instance.close_pool.assert_called_once()

    @pytest.mark.asyncio
    async def test_core_not_initialized_cleanup(self, mocker):
        """
        GIVEN: Core fails to initialize
        WHEN: Cleanup runs
        THEN: Should not crash on missing core attribute
        """
        # GIVEN: Config fails before core is created
        mocker.patch("helios.prediction.main.AppConfig", spec=AppConfig).side_effect = (
            ValueError("Config error")
        )

        mock_logger = mocker.patch("helios.prediction.main.logging.getLogger")
        logger_instance = MagicMock()
        mock_logger.return_value = logger_instance

        # WHEN: The main async function is called
        await main._main_async()

        # THEN: Should handle missing core gracefully
        logger_instance.info.assert_called_with("Prediction Service is shutting down.")
        # No AttributeError should be raised
        logger_instance.critical.assert_called_once()


class TestPreflightDb:
    """Unit tests for prediction DB preflight checks."""

    @pytest.mark.asyncio
    async def test_preflight_db_passes_without_token_timeseries_table(self, caplog):
        """
        GIVEN: The canonical dense-runtime tables exist and token_timeseries is absent
        WHEN: _preflight_db runs
        THEN: preflight succeeds without querying token_timeseries constraints
        """

        class FakeConfig:
            pass

        class FakeCore:
            def __init__(self):
                self.calls = []

            async def _execute_query_async(self, query, params=(), fetch="one"):
                self.calls.append((query, params, fetch))
                if "to_regclass" in query:
                    table_name = params[0]
                    if table_name == "public.token_timeseries":
                        raise AssertionError("token_timeseries should not be required")
                    return {"r": "ok"}
                if (
                    "information_schema.columns" in query
                    and "predictions_outbox" in query
                ):
                    return [
                        {"column_name": "entry_liquidity_usd"},
                        {"column_name": "queue_disposition"},
                    ]
                if "tc.table_name = 'predictions_outbox'" in query:
                    return {"cnt": 1}
                if "tc.table_name = 'pool_timeseries'" in query:
                    return {"constraint_name": "uniq_pt"}
                raise AssertionError(f"unexpected query: {query}")

        caplog.set_level(logging.INFO)
        from helios.prediction.main import _preflight_db

        core = FakeCore()
        await _preflight_db(core, FakeConfig(), logging.getLogger("test"))

        assert any(
            "canonical dense prediction tables and constraints present" in rec.message
            for rec in caplog.records
        )
        assert not any(
            "tc.table_name = 'token_timeseries'" in q for q, _, _ in core.calls
        )
        assert any(
            params == ("public.volume_windows_15s",)
            for query, params, _ in core.calls
            if "to_regclass" in query
        )

    @pytest.mark.asyncio
    async def test_preflight_db_fails_when_volume_windows_15s_missing(self):
        """
        GIVEN: volume_windows_15s is missing
        WHEN: _preflight_db runs
        THEN: preflight fails with a clear missing-table error
        """

        class FakeConfig:
            pass

        class FakeCore:
            def __init__(self):
                self.calls = []

            async def _execute_query_async(self, query, params=(), fetch="one"):
                self.calls.append((query, params, fetch))
                if "to_regclass" in query:
                    if params == ("public.volume_windows_15s",):
                        return {"r": None}
                    return {"r": "ok"}
                raise AssertionError(f"unexpected query: {query}")

        from helios.prediction.main import _preflight_db

        core = FakeCore()
        with pytest.raises(
            RuntimeError, match="Missing required tables: volume_windows_15s"
        ):
            await _preflight_db(core, FakeConfig(), logging.getLogger("test"))

    @pytest.mark.asyncio
    async def test_preflight_db_requires_queue_disposition_column(self):
        """Prediction startup fails before inserting into a stale outbox schema."""

        class FakeConfig:
            pass

        class FakeCore:
            async def _execute_query_async(self, query, params=(), fetch="one"):
                if "to_regclass" in query:
                    return {"r": "ok"}
                if (
                    "information_schema.columns" in query
                    and "predictions_outbox" in query
                ):
                    return [{"column_name": "entry_liquidity_usd"}]
                if "tc.table_name = 'predictions_outbox'" in query:
                    return {"cnt": 1}
                if "tc.table_name = 'pool_timeseries'" in query:
                    return {"constraint_name": "uniq_pt"}
                raise AssertionError(f"unexpected query: {query}")

        from helios.prediction.main import _preflight_db

        with pytest.raises(
            RuntimeError,
            match="Missing required columns on predictions_outbox: queue_disposition",
        ):
            await _preflight_db(FakeCore(), FakeConfig(), logging.getLogger("test"))
