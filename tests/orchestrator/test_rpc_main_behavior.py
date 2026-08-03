import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from types import SimpleNamespace

import helios.orchestrator.rpc_main as mod


class MockConfig(SimpleNamespace):
    PIPELINE_PROVIDER = "helius"
    DATABASE_URL = "postgres://mock"
    METRICS_ENABLED = True


def _phase0_assessment() -> SimpleNamespace:
    return SimpleNamespace(
        committee_rows_checked=5,
        active_tradable_rows_checked=1,
        active_tradable_unresolved_rows=0,
        active_tradable_inconsistent_rows=0,
        requires_resolved_read_gate=False,
    )


@pytest.fixture
def mock_deps():
    with (
        patch("helios.orchestrator.rpc_main.AppConfig", return_value=MockConfig()),
        patch("helios.orchestrator.rpc_main.DbCore") as db_core_cls,
        patch("helios.orchestrator.rpc_main.PipelineDataAccess") as pipeline_cls,
        patch(
            "helios.orchestrator.rpc_main.setup_metrics_http", new_callable=AsyncMock
        ) as http,
        patch(
            "helios.orchestrator.rpc_main.validate_phase0_pool_role_runtime",
            new_callable=AsyncMock,
        ) as validate_phase0,
        patch("helios.orchestrator.rpc_main.RpcPipelineOrchestrator") as orch_cls,
    ):
        orch_instance = AsyncMock()
        orch_cls.return_value = orch_instance
        validate_phase0.return_value = _phase0_assessment()
        deps = SimpleNamespace(
            db_core=db_core_cls,
            pipeline=pipeline_cls,
            http=http,
            validate_phase0=validate_phase0,
            orch=orch_instance,
            orch_cls=orch_cls,
        )
        yield deps


@pytest.mark.asyncio
async def test_pipeline_starts_even_if_metrics_server_fails(mock_deps, caplog):
    """Verify resilience: HTTP server failure shouldn't crash the pipeline."""
    deps = mock_deps

    # Simulate HTTP server failure (e.g., port in use)
    deps.http.side_effect = Exception("Port 9000 busy")

    await mod._amain()

    # Orchestrator should still run
    deps.validate_phase0.assert_awaited_once()
    deps.orch.run.assert_awaited_once()
    # Error should be logged
    assert "RPC metrics HTTP server failed to start" in caplog.text


@pytest.mark.asyncio
async def test_pipeline_starts_even_if_metrics_server_and_logger_fail(mock_deps):
    """Metrics startup logging failure must not prevent the orchestrator from running."""
    deps = mock_deps
    deps.http.side_effect = Exception("Port 9000 busy")
    bad_logger = SimpleNamespace(
        info=MagicMock(side_effect=RuntimeError("logger down")),
        warning=MagicMock(side_effect=RuntimeError("logger down")),
    )

    with patch(
        "helios.orchestrator.rpc_main.logging.getLogger", return_value=bad_logger
    ):
        await mod._amain()

    deps.validate_phase0.assert_awaited_once()
    deps.orch.run.assert_awaited_once()


@pytest.mark.asyncio
async def test_pipeline_does_not_attach_boot_time_metrics(mock_deps):
    """Run 1 removes the stale boot-time metrics attachment path."""
    deps = mock_deps

    await mod._amain()

    assert deps.http.await_count == 1
    assert deps.validate_phase0.await_count == 1
    assert deps.orch.run.await_count == 1
    deps.orch_cls.assert_called_once()


def test_main_keyboard_interrupt():
    """Verify clean exit on SIGINT without coroutine warning."""

    # Avoid creating a real coroutine that would never be awaited by
    # patching _amain to a simple synchronous function.
    def _fake_amain() -> None:  # noqa: D401
        return None

    with (
        patch("helios.orchestrator.rpc_main._amain", new=_fake_amain),
        patch("asyncio.run", side_effect=KeyboardInterrupt),
        patch("builtins.print") as mock_print,
    ):
        mod.main()

        mock_print.assert_called_with("[rpc_main] stopped by user")
