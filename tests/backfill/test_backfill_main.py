"""
Unit tests for `helios.backfill.main`.

Focus: CLI wiring and dry-run vs real DAL initialization behavior.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, patch

import pytest

from helios.backfill import main as backfill_main


class TestBackfillMain:
    def test_main_dry_run_uses_stub_dal_and_invokes_orchestrator(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Dry-run mode should avoid DB initialization and still invoke orchestrator.run_csv()."""
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "prog",
                "--csv",
                "pools.csv",
                "--dry-run",
                "--run-id",
                "RID",
                "--minutes",
                "5",
                "--concurrency",
                "3",
                "--api-key",
                "KEY",
                "--rpc-url",
                "https://rpc.example",
            ],
        )
        monkeypatch.setenv("METRICS_ENABLED", "false")

        orch = MagicMock()
        orch.run_csv = MagicMock(return_value="CORO")
        hc = MagicMock()
        hc.rpc = "RPC"

        with (
            patch("helios.backfill.main.HeliusConfig", autospec=True) as helius_cfg,
            patch("helios.backfill.main.HeliusClient", return_value=hc, autospec=True),
            patch("helios.backfill.main.AppConfig", autospec=True) as app_cfg,
            patch("helios.backfill.main.DbCore", autospec=True) as db_core,
            patch("helios.backfill.main.PipelineDataAccess", autospec=True) as dal_cls,
            patch(
                "helios.backfill.main.BackfillOrchestrator",
                return_value=orch,
                autospec=True,
            ) as orch_cls,
            patch("helios.backfill.main.asyncio.run") as run,
        ):
            backfill_main.main()

        helius_cfg.assert_called_once_with(api_key="KEY", rpc_url="https://rpc.example")
        app_cfg.assert_not_called()
        db_core.assert_not_called()
        dal_cls.assert_not_called()
        orch_cls.assert_called_once_with(
            "RPC",
            ANY,
            helius_client=hc,
            run_id="RID",
            duration_minutes=5,
            max_concurrency=3,
            incremental_window_flush=True,
            window_flush_batch_size=500,
            metrics_enabled=False,
        )
        orch.run_csv.assert_called_once_with("pools.csv", dry_run=True)
        run.assert_called_once_with("CORO")

    def test_main_non_dry_run_initializes_dal_and_invokes_orchestrator(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Non-dry-run should construct AppConfig/DbCore/PipelineDataAccess and call orchestrator."""
        monkeypatch.setattr(
            sys, "argv", ["prog", "--csv", "pools.csv", "--minutes", "10"]
        )

        cfg = SimpleNamespace(DATABASE_URL="postgresql://test", METRICS_ENABLED=False)
        db_core = MagicMock()
        dal = MagicMock()
        orch = MagicMock()
        orch.run_csv = MagicMock(return_value="CORO")
        hc = MagicMock()
        hc.rpc = "RPC"

        with (
            patch("helios.backfill.main.HeliusClient", return_value=hc, autospec=True),
            patch("helios.backfill.main.HeliusConfig", autospec=True),
            patch(
                "helios.backfill.main.AppConfig", return_value=cfg, autospec=True
            ) as app_cfg,
            patch(
                "helios.backfill.main.DbCore", return_value=db_core, autospec=True
            ) as db_core_cls,
            patch(
                "helios.backfill.main.PipelineDataAccess",
                return_value=dal,
                autospec=True,
            ) as dal_cls,
            patch(
                "helios.backfill.main.BackfillOrchestrator",
                return_value=orch,
                autospec=True,
            ) as orch_cls,
            patch("helios.backfill.main.asyncio.run") as run,
        ):
            backfill_main.main()

        app_cfg.assert_called_once()
        db_core_cls.assert_called_once_with(cfg.DATABASE_URL, cfg)
        dal_cls.assert_called_once_with(db_core)
        orch_cls.assert_called_once_with(
            "RPC",
            dal,
            helius_client=hc,
            run_id=None,
            duration_minutes=10,
            max_concurrency=25,
            incremental_window_flush=True,
            window_flush_batch_size=500,
            metrics_enabled=False,
        )
        orch.run_csv.assert_called_once_with("pools.csv", dry_run=False)
        run.assert_called_once_with("CORO")
