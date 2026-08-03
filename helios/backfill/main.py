# helios/backfill/main.py
"""Command-line entry point for historical pool data backfill from RPC."""

from __future__ import annotations

import argparse
import asyncio

from helios.providers.helius_client import HeliusClient, HeliusConfig
from helios.database.core import DbCore
from helios.database.pipeline import PipelineDataAccess
from helios.config import AppConfig, get_bool_env_value
from .orchestrator import BackfillOrchestrator


def main() -> None:
    ap = argparse.ArgumentParser(description="Historical Backfill Runner")
    ap.add_argument(
        "--csv",
        required=True,
        help="Path to CSV of pool_address,exit_multiple,dex_type",
    )
    ap.add_argument("--run-id", required=False, default=None)
    ap.add_argument("--minutes", type=int, default=45)
    ap.add_argument("--concurrency", type=int, default=25)
    ap.add_argument(
        "--incremental-window-flush",
        default=True,
        action=argparse.BooleanOptionalAction,
        help="Persist closed 15s windows/timeseries incrementally during backfill (recommended for --minutes > 1440).",
    )
    ap.add_argument(
        "--window-flush-batch-size",
        type=int,
        default=500,
        help="Batch size for incremental window persistence (rows per flush).",
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="Validate without persisting"
    )
    ap.add_argument(
        "--api-key",
        required=False,
        default="",
        help="Helius API key (optional if in URL)",
    )
    ap.add_argument(
        "--rpc-url", required=False, default="https://mainnet.helius-rpc.com"
    )
    args = ap.parse_args()

    hc = HeliusClient(HeliusConfig(api_key=args.api_key, rpc_url=args.rpc_url))
    metrics_enabled = get_bool_env_value("METRICS_ENABLED", True)
    if args.dry_run:
        # Dry-run mode: use a minimal DAL stub so that no database connections
        # or writes are attempted. BackfillOrchestrator guards persistence when
        # dry_run=True, so the stub is never used for writes.
        dal = object()
    else:
        cfg = AppConfig()
        metrics_enabled = bool(cfg.METRICS_ENABLED)
        db_core = DbCore(cfg.DATABASE_URL, cfg)
        dal = PipelineDataAccess(db_core)
    orch = BackfillOrchestrator(
        hc.rpc,
        dal,
        helius_client=hc,
        run_id=args.run_id,
        duration_minutes=args.minutes,
        max_concurrency=args.concurrency,
        incremental_window_flush=bool(args.incremental_window_flush),
        window_flush_batch_size=int(args.window_flush_batch_size),
        metrics_enabled=metrics_enabled,
    )
    asyncio.run(orch.run_csv(args.csv, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
