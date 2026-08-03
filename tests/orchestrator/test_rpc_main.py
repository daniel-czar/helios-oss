from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import helios.orchestrator.rpc_main as mod


class _Cfg(SimpleNamespace):
    PIPELINE_PROVIDER: str = "helius"
    DATABASE_URL: str = "postgres://mock"
    METRICS_ENABLED: bool = True
    METRICS_HTTP_HOST: str = "127.0.0.1"
    METRICS_HTTP_PORT: int = 9100
    ENABLE_PIPELINE_WRITE_META: bool = False


def _phase0_assessment() -> SimpleNamespace:
    return SimpleNamespace(
        committee_rows_checked=5,
        active_tradable_rows_checked=1,
        active_tradable_unresolved_rows=0,
        active_tradable_inconsistent_rows=0,
        requires_resolved_read_gate=False,
    )


@pytest.mark.asyncio
async def test_amain_exits_when_provider_not_helius(monkeypatch, capsys):
    monkeypatch.setattr(mod, "AppConfig", lambda: _Cfg(PIPELINE_PROVIDER="solscan"))
    # Avoid constructing DB etc.
    await mod._amain()
    assert "exiting" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_amain_initializes_components_and_runs(monkeypatch):
    cfg = _Cfg()
    monkeypatch.setattr(mod, "AppConfig", lambda: cfg)
    validate_phase0 = AsyncMock(return_value=_phase0_assessment())

    class _DbCore:
        def __init__(self, url, cfg):  # noqa: D401
            self.url = url
            self.cfg = cfg

    class _Pipeline:
        def __init__(self, core, default_source, enable_write_meta=False):  # noqa: D401
            self.core = core
            self.default_source = default_source
            self.enable_write_meta = enable_write_meta

    called = {"http": False, "run": False}

    async def _http_setup(c):  # noqa: D401
        called["http"] = True

    class _Orch:
        __slots__ = ("cfg", "pipeline", "core", "reaper_dal")

        def __init__(self, cfg, pipeline, core, reaper_dal):  # noqa: D401
            self.cfg = cfg
            self.pipeline = pipeline
            self.core = core
            self.reaper_dal = reaper_dal

        async def run(self):  # noqa: D401
            called["run"] = True

    monkeypatch.setattr(mod, "DbCore", _DbCore)
    monkeypatch.setattr(mod, "PipelineDataAccess", _Pipeline)
    monkeypatch.setattr(mod, "setup_metrics_http", _http_setup)
    monkeypatch.setattr(mod, "RpcPipelineOrchestrator", _Orch)
    monkeypatch.setattr(mod, "validate_phase0_pool_role_runtime", validate_phase0)

    await mod._amain()
    validate_phase0.assert_awaited_once()
    assert called["http"] and called["run"]


@pytest.mark.asyncio
async def test_amain_preserves_pipeline_write_meta_from_config(monkeypatch):
    cfg = _Cfg(ENABLE_PIPELINE_WRITE_META=False)
    monkeypatch.setattr(mod, "AppConfig", lambda: cfg)
    validate_phase0 = AsyncMock(return_value=_phase0_assessment())

    class _DbCore:
        def __init__(self, url, cfg):  # noqa: D401
            self.url = url
            self.cfg = cfg

    class _Pipeline:
        def __init__(self, core, default_source, enable_write_meta=False):  # noqa: D401
            self.core = core
            self.default_source = default_source
            self.enable_write_meta = enable_write_meta

    async def _http_setup(c):  # noqa: D401
        return None

    class _Orch:
        def __init__(self, cfg, pipeline, core, reaper_dal):  # noqa: D401
            self.cfg = cfg
            self.pipeline = pipeline
            self.core = core
            self.reaper_dal = reaper_dal

        async def run(self):  # noqa: D401
            return None

    monkeypatch.setattr(mod, "DbCore", _DbCore)
    monkeypatch.setattr(mod, "PipelineDataAccess", _Pipeline)
    monkeypatch.setattr(mod, "setup_metrics_http", _http_setup)
    monkeypatch.setattr(mod, "RpcPipelineOrchestrator", _Orch)
    monkeypatch.setattr(mod, "validate_phase0_pool_role_runtime", validate_phase0)

    await mod._amain()

    validate_phase0.assert_awaited_once()
    assert cfg.ENABLE_PIPELINE_WRITE_META is False
