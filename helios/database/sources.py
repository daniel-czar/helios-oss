# helios/database/sources.py
"""Data source definitions and write contexts for the Source-Aware DAL.

Enforces explicit provenance for all database writes (RPC vs Backfill vs Legacy).
"""

from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any


class DataSource(str, Enum):
    """
    Enumeration of valid data sources for the pipeline.

    RPC_LIVE: Real-time collection via Helius RPC/WebSocket.
    BACKFILL: Historical backfill processes.
    LEGACY_SOLSCAN: Deprecated Solscan polling path (historical compatibility only).
    """

    RPC_LIVE = "rpc"
    BACKFILL = "backfill"
    LEGACY_SOLSCAN = "solscan"


@dataclass
class WriteContext:
    """
    Context carried with write operations to establish provenance.

    Args:
        source: The primary source of the data (RPC_LIVE or BACKFILL).
        backfill_run_id: Optional UUID string identifying a specific backfill run.
        price_provenance: Optional descriptor for price source (e.g., 'COINGECKO_SOL_USD').
        lp_parsing_status: Optional status of liquidity provider parsing (e.g., 'DECODED').
        extras: Dictionary for any additional side-metadata.
    """

    source: DataSource
    backfill_run_id: Optional[str] = None
    price_provenance: Optional[str] = None
    lp_parsing_status: Optional[str] = None
    extras: Dict[str, Any] = field(default_factory=dict)
