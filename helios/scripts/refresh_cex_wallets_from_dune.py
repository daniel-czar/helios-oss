"""Refresh the local Solana CEX wallet snapshot from Dune."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from helios.config import AppConfig
from helios.providers.dune_client import DuneClient, DuneConfig
from helios.scam_gate.cex_wallets import (
    ExchangeWalletSnapshot,
    build_exchange_wallet_snapshot_from_csv,
    write_exchange_wallet_snapshot,
)
from helios.scripts.scam_blacklist_builder import DEFAULT_LOCAL_CEX_WALLETS_PATH

DEFAULT_DUNE_SQL = """
SELECT DISTINCT
  to_base58(address) AS wallet_address
FROM cex.addresses
WHERE blockchain = 'solana'
  AND address IS NOT NULL
""".strip()


def build_argument_parser() -> argparse.ArgumentParser:
    """Return the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Refresh the local Solana CEX wallet snapshot from Dune."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_LOCAL_CEX_WALLETS_PATH,
        help="Output TOML path for the generated local CEX wallet snapshot.",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Optional Dune API key override. Defaults to AppConfig().DUNE_API_KEY.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and parse the Dune snapshot without writing the TOML output.",
    )
    return parser


async def _run_refresh(args: argparse.Namespace) -> int:
    """Fetch the latest Dune-backed CEX wallet snapshot."""
    app_config: AppConfig | None = None
    if not args.api_key:
        app_config = AppConfig()

    api_key = args.api_key or (
        app_config.DUNE_API_KEY if app_config and app_config.DUNE_API_KEY else ""
    )
    if not api_key:
        raise RuntimeError("Dune API key is required via --api-key or AppConfig")

    async with DuneClient(DuneConfig(api_key=api_key)) as client:
        result = await client.run_sql_to_csv(DEFAULT_DUNE_SQL)

    snapshot = build_exchange_wallet_snapshot_from_csv(
        result.csv_text,
        source="dune:cex.addresses",
        dune_execution_id=result.execution_id,
    )
    if not args.dry_run:
        write_exchange_wallet_snapshot(args.out, snapshot)

    _print_summary(
        snapshot=snapshot,
        out_path=args.out,
        dry_run=bool(args.dry_run),
    )
    return 0


def _print_summary(
    *,
    snapshot: ExchangeWalletSnapshot,
    out_path: Path,
    dry_run: bool,
) -> None:
    """Print a concise operator summary."""
    print(f"source={snapshot.source}")
    print(f"chain={snapshot.chain}")
    print(f"exchange_wallets={snapshot.address_count}")
    print(f"updated={snapshot.updated}")
    print(f"dune_execution_id={snapshot.dune_execution_id or ''}")
    print(f"dry_run={dry_run}")
    print(f"output_path={out_path}")


def main() -> int:
    """CLI entrypoint."""
    parser = build_argument_parser()
    args = parser.parse_args()
    try:
        return asyncio.run(_run_refresh(args))
    except Exception as exc:
        print(f"cex wallet refresh failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
