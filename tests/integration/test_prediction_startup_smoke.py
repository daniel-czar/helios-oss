import os
import io
import pytest

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_prediction_service_initialization_smoke(monkeypatch):
    """Lightweight startup smoke test for Prediction Service.

    Stubs heavy dependencies to validate that _main_async wiring and
    preflight phases are callable without real DB/artifacts.
    """
    # Minimal critical env for AppConfig
    monkeypatch.setenv("SOLSCAN_API_KEY", os.getenv("SOLSCAN_API_KEY", "test_key"))
    monkeypatch.setenv(
        "DATABASE_URL",
        os.getenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/test"),
    )

    # Import module after env configured
    from helios.prediction import main as pm

    # --- Fakes / Stubs ---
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

    class FakeDbCore:
        def __init__(self, url, cfg):
            self.url = url
            self.cfg = cfg

        async def _execute_query_async(self, *args, **kwargs):
            return {"value": {"paused": False}}

        def close_pool(self):
            pass

    class FakePDA:
        def __init__(self, core):
            self.core = core

    class FakeModelLoader:
        def __init__(self, db_handler, model_dir):
            self.db = db_handler
            self.model_dir = model_dir

        def get_artifact(self, name, version):
            # Return harmless stand-ins for requested artifacts
            if name == "frontier_calibration_set":
                # Minimal dataframe-like with required interface is not needed since
                # PredictionEngine is stubbed; just return an object
                return object()
            return object()

    class FakePredictionEngine:
        def __init__(self, db_handler, config):
            self.db = db_handler
            self.config = config

    class FakeWorker:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self):
            return None

    class FakeMetricsManager:
        def __init__(self, config):
            self.config = config

        async def run_heartbeat_loop(self):
            return None

    async def fake_preflight_db(_core, _config, _logger):
        return None

    # Patch module symbols
    monkeypatch.setattr(pm, "Path", FakePath)
    monkeypatch.setattr(pm, "DbCore", FakeDbCore)
    monkeypatch.setattr(pm, "PredictionDataAccess", FakePDA)
    monkeypatch.setattr(pm, "ModelLoader", FakeModelLoader)
    monkeypatch.setattr(pm, "PredictionEngine", FakePredictionEngine)
    monkeypatch.setattr(pm, "FrontierPredictionWorker", FakeWorker)
    monkeypatch.setattr(pm, "ExitPredictionWorker", FakeWorker)
    monkeypatch.setattr(pm, "PredictionMetricsManager", FakeMetricsManager)
    monkeypatch.setattr(pm, "_preflight_db", fake_preflight_db)

    # Execute startup coroutine (returns immediately due to fakes)
    await pm._main_async()
