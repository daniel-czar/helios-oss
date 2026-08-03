#!/usr/bin/env python3
"""Ingest historical SOL/USD prices from Bitquery into Postgres.

This script populates the `sol_usd_historical` table with 1-minute
SOL/USD prices derived from DEX trades (WSOL/USDC) using Bitquery.

Usage:
    export BITQUERY_API_KEY="your-api-key"
    export DATABASE_URL="postgresql://..."

    python -m helios.scripts.ingest_historical_sol_usd \\
        --start 2025-06-01 \\
        --end 2025-12-12 \\
        --batch-days 1
"""

from __future__ import annotations

import argparse
import logging
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from importlib import import_module
from importlib.util import find_spec
from typing import Any, Dict, Iterable, List, Tuple
from urllib.request import Request, urlopen
import json

from helios.config import AppConfig
from helios.database.core import DbCore
import psycopg2.extras


logger = logging.getLogger(__name__)


BITQUERY_ENDPOINT = "https://streaming.bitquery.io/graphql"
REQUEST_TIMEOUT_SECONDS = 60

# Default batch size in days for ingestion
DEFAULT_BATCH_DAYS = 1

# Provenance marker
HISTORICAL_SOL_USD_SOURCE_DEFAULT = "BITQUERY_DEX"


BITQUERY_QUERY = """
query HistoricalSOLUSD($after: DateTime!, $before: DateTime!) {
  Solana(dataset: archive) {
    DEXTradeByTokens(
      orderBy: {descendingByField: "Block_Timefield"}
      limit: {count: 1440}
      where: {
        Trade: {
          Currency: {MintAddress: {is: "So11111111111111111111111111111111111111112"}}
          Side: {Currency: {MintAddress: {is: "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"}}}
          PriceAsymmetry: {lt: 0.1}
        }
        Block: {Time: {after: $after, before: $before}}
      }
    ) {
      Block {
        Timefield: Time(interval: {in: minutes, count: 1})
      }
      Trade {
        close: Price(maximum: Block_Slot)
      }
    }
  }
}
"""


class BitqueryClient:
    """Minimal Bitquery GraphQL client for SOL/USD ingestion."""

    def __init__(self, api_key: str, endpoint: str = BITQUERY_ENDPOINT) -> None:
        self.api_key = api_key
        self.endpoint = endpoint
        self._use_requests = find_spec("requests") is not None

    def query(self, query: str, variables: Dict[str, Any]) -> Dict[str, Any]:
        """Execute GraphQL query."""
        # Normalize ISO datetimes to Z suffix for Bitquery
        norm_vars: Dict[str, Any] = {}
        for key, value in variables.items():
            if isinstance(value, str) and value.endswith("+00:00"):
                norm_vars[key] = value.replace("+00:00", "Z")
            else:
                norm_vars[key] = value

        payload = {"query": query, "variables": norm_vars}
        if self._use_requests:
            requests_module = import_module("requests")
            session = requests_module.Session()
            session.headers.update(
                {
                    "X-API-KEY": self.api_key,
                    "Content-Type": "application/json",
                }
            )
            resp = session.post(
                self.endpoint,
                json=payload,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            data = resp.json()
        else:
            body = json.dumps(payload).encode("utf-8")
            req = Request(
                self.endpoint,
                data=body,
                headers={
                    "X-API-KEY": self.api_key,
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:  # noqa: S310
                raw = resp.read().decode("utf-8")
            data = json.loads(raw)
        if "errors" in data:
            raise RuntimeError(f"Bitquery errors: {data['errors']}")
        return data["data"]


def _parse_iso_utc(raw: str) -> datetime:
    """Parse ISO timestamp into timezone-aware UTC datetime."""
    if raw.endswith("Z"):
        raw = raw.replace("Z", "+00:00")
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def extract_rows(payload: Dict[str, Any]) -> List[Tuple[datetime, Decimal]]:
    """Extract (ts, price) rows from Bitquery response."""
    rows: List[Tuple[datetime, Decimal]] = []
    solana = payload.get("Solana") or {}
    trades = solana.get("DEXTradeByTokens") or []
    for item in trades:
        block = item.get("Block") or {}
        trade = item.get("Trade") or {}
        timefield = (block.get("Timefield") or "").strip()
        close = trade.get("close")
        if not timefield or close is None:
            continue
        try:
            ts = _parse_iso_utc(timefield)
            # Normalize to minute boundary
            ts = ts.replace(second=0, microsecond=0)
            price = Decimal(str(close))
        except Exception:
            continue
        rows.append((ts, price))
    return rows


def upsert_rows(
    db_core: DbCore,
    rows: Iterable[Tuple[datetime, Decimal]],
    source: str,
) -> int:
    """Upsert rows into sol_usd_historical table."""
    sql = """
    INSERT INTO sol_usd_historical (ts, price, source)
    VALUES (%s, %s, %s)
    ON CONFLICT (ts) DO NOTHING
    """
    values: List[Tuple[datetime, Decimal, str]] = [
        (ts, price, source) for ts, price in rows
    ]
    if not values:
        return 0

    conn = None
    try:
        conn = db_core._get_connection()
        with conn.cursor() as cursor:
            psycopg2.extras.execute_values(cursor, sql, values)
            inserted = int(getattr(cursor, "rowcount", 0) or 0)
        conn.commit()
        return inserted
    except Exception as exc:  # pragma: no cover - defensive
        try:
            if conn is not None:
                conn.rollback()
        except Exception:
            pass
        logger.error("Failed to upsert historical SOL/USD rows: %s", exc)
        return 0
    finally:
        try:
            if conn is not None:
                db_core._release_connection(conn)
        except Exception:
            pass


def ingest_range(
    client: BitqueryClient,
    db_core: DbCore,
    start: datetime,
    end: datetime,
    batch_days: int,
    source: str,
) -> None:
    """Ingest SOL/USD data for [start, end) in day-sized batches."""
    current = start
    total_inserted = 0
    while current < end:
        batch_end = min(current + timedelta(days=batch_days), end)
        logger.info(
            "Ingesting SOL/USD from %s to %s",
            current.isoformat(),
            batch_end.isoformat(),
        )
        variables = {
            "after": current.replace(tzinfo=timezone.utc).isoformat(),
            "before": batch_end.replace(tzinfo=timezone.utc).isoformat(),
        }
        try:
            data = client.query(BITQUERY_QUERY, variables)
            rows = extract_rows(data)
            inserted = upsert_rows(db_core, rows, source)
            total_inserted += inserted
            logger.info(
                "Batch %s → %s: fetched=%d, inserted=%d",
                current.date(),
                batch_end.date(),
                len(rows),
                inserted,
            )
        except Exception as exc:
            logger.error(
                "Error ingesting range %s → %s: %s",
                current.isoformat(),
                batch_end.isoformat(),
                exc,
            )
        current = batch_end

    logger.info(
        "Ingestion completed for %s → %s, total inserted rows: %d",
        start.isoformat(),
        end.isoformat(),
        total_inserted,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest historical SOL/USD prices into sol_usd_historical"
    )
    parser.add_argument(
        "--start",
        required=True,
        help="Start date (YYYY-MM-DD, inclusive)",
    )
    parser.add_argument(
        "--end",
        required=True,
        help="End date (YYYY-MM-DD, exclusive)",
    )
    parser.add_argument(
        "--batch-days",
        type=int,
        default=DEFAULT_BATCH_DAYS,
        help=f"Batch size in days (default: {DEFAULT_BATCH_DAYS})",
    )
    parser.add_argument(
        "--source",
        default=HISTORICAL_SOL_USD_SOURCE_DEFAULT,
        help="Source label stored in sol_usd_historical.source (default: BITQUERY_DEX)",
    )
    return parser.parse_args()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    args = parse_args()

    api_key = os.getenv("BITQUERY_API_KEY")
    if not api_key:
        logger.error("BITQUERY_API_KEY environment variable is required")
        raise SystemExit(1)

    try:
        start_date = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
        end_date = datetime.fromisoformat(args.end).replace(tzinfo=timezone.utc)
    except Exception as exc:
        logger.error("Invalid date format for --start/--end: %s", exc)
        raise SystemExit(1)

    if start_date >= end_date:
        logger.error("--start must be before --end")
        raise SystemExit(1)

    client = BitqueryClient(api_key)
    config = AppConfig()
    db_core = DbCore(os.getenv("DATABASE_URL", ""), config)

    try:
        ingest_range(
            client=client,
            db_core=db_core,
            start=start_date,
            end=end_date,
            batch_days=max(1, int(args.batch_days)),
            source=args.source,
        )
    finally:
        db_core.close_pool()


if __name__ == "__main__":
    main()
