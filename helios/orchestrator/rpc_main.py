# helios/orchestrator/rpc_main.py
"""Main entrypoint for the RPC pipeline service.

Starts the RPC pipeline orchestrator with Helius provider and metrics server.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from helios.config import AppConfig
from helios.database.core import DbCore
from helios.database.pipeline import PipelineDataAccess
from helios.database.reaper import ReaperDataAccess
from helios.database.sources import DataSource
from helios.orchestrator.rpc_pipeline_orchestrator import RpcPipelineOrchestrator
from helios.orchestrator.http_server import setup_http_server as setup_metrics_http
from helios.trading.startup_checks import validate_phase0_pool_role_runtime


def _log_best_effort(
    log_call: Callable[..., object], message: str, *args: object, **kwargs: object
) -> None:
    try:
        log_call(message, *args, **kwargs)
    except Exception:
        pass


async def _amain() -> None:
    # Load config
    config = AppConfig()
    if config.PIPELINE_PROVIDER != "helius":
        print("[rpc_main] PIPELINE_PROVIDER != 'helius'; exiting.")
        return

    # Ensure discovery flags are enabled for the RPC orchestrator.
    # Other runtime flags, including ENABLE_PIPELINE_WRITE_META, stay under
    # AppConfig/env control so production defaults remain honest.
    try:
        config.POOL_DISCOVERY_ENABLE = True
        config.POOL_DISCOVERY_AUTO_INSERT = True
    except Exception:
        pass

    # Initialize DB core and DALs
    core = DbCore(config.DATABASE_URL, config)
    pool_role_assessment = await validate_phase0_pool_role_runtime(core, config)
    _log_best_effort(
        logging.getLogger(__name__).info,
        "Phase-0 pool-role preflight OK: committee_rows=%s active_tradable_rows=%s unresolved=%s inconsistent=%s resolved_gate=%s",
        pool_role_assessment.committee_rows_checked,
        pool_role_assessment.active_tradable_rows_checked,
        pool_role_assessment.active_tradable_unresolved_rows,
        pool_role_assessment.active_tradable_inconsistent_rows,
        pool_role_assessment.requires_resolved_read_gate,
    )
    pipeline_dal = PipelineDataAccess(core, default_source=DataSource.RPC_LIVE)
    reaper_dal = ReaperDataAccess(core)

    # Optionally expose /metrics via a tiny FastAPI server
    try:
        await setup_metrics_http(config)
    except Exception as e:
        _log_best_effort(
            logging.getLogger(__name__).warning,
            f"RPC metrics HTTP server failed to start: {e}",
        )

    # Start orchestrator
    orch = RpcPipelineOrchestrator(config, pipeline_dal, core, reaper_dal)
    await orch.run()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        print("[rpc_main] stopped by user")


if __name__ == "__main__":
    main()
