from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from helios.constants import RAYDIUM_CPMM_PROGRAM_DEFAULT
from helios.parsers.raydium_cpmm_initialization import RaydiumCpmmInitializationParser


def _load(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        pytest.skip("captured RPC evidence not distributed with this repository")
    return json.loads(p.read_text(encoding="utf-8"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, pool_state, base_mint, quote_mint, base_vault, quote_vault, lp_mint, creator, base_amount, quote_amount",
    [
        (
            "dev/api_captures/rpc_evidence/raydium_cpmm/init_samples/init_20251127T022551_3uLwfu61.json",
            "CVoWPTHjhq9Y4xPFuEGk6qJX4xG6kNvqr7YgPXhGsQCX",
            "So11111111111111111111111111111111111111112",
            "EcSuqnqTQXcsEfZhNTAz2zW6wLGU75SUErev9AGkDaNz",
            "7U5myJn6J4EGnhhVZipWgYWaPPB1R1bqB9Y3BJqPxKi6",
            "DFjjmxdnBt8sWasKj6EP261fr8ABT9mi4krVLKfwfuTJ",
            "DS1r49PLSHbkdB8ZB7bp4SRanMMvJbztMn581fp7qmD9",
            "B8E15NYtKfJ7k2XcLTQvwj7CGLCmLpXdsugZnFCNHpXe",
            205_033_750_000,
            205_033_750_000_000_000,
        ),
        (
            "dev/api_captures/rpc_evidence/raydium_cpmm/init_samples/init_20251127T022551_2mfKFUtP.json",
            "GmKynrdXytce4THPZtBq7oJyEkoitLk1uBHhHrmB4jq3",
            "wMNSTc9xcRegGgG8RBjz8dUefYrmtSyUCyAdoy1WexR",
            "Adq3wnAvtaXBNfy63xGV1YNkDiPKadDT469xF9uZPrqE",
            "C4Y5gXsQ5mJA7mBUUR7zCjELkASSPRZxaUddpSX38rru",
            "7sgSXueEEb22jzuHqdqzhDTjVxkP8wE1hfk6ETUYTGkE",
            "DFcHAcGedLPJuivCcSBJpSpoS3FdmJ8x7kpqrGkFdPPP",
            "2F52dpSZYcjXW88b7ZV4aHekJjJrwJjnsrSMfLXPCLHn",
            3_356_116_000_000,
            16_427_715_803_318,
        ),
        (
            "dev/api_captures/rpc_evidence/raydium_cpmm/init_samples/init_20251127T022551_3epRESC5.json",
            "EMvqNusLx1rqkoq86KM4UybZAeGyWTyhFfwjWwAqJgqV",
            "So11111111111111111111111111111111111111112",
            "CrAr4RRJMBVwRsZtT62pEhfA9H5utymC2mVx8e7FreP2",
            "5PEJGzGe15ibAXZQtUwUeL6wvWmfVeQBbkKvDjYkVApr",
            "4zqrW6hQAkAdWTjGvDFgB1cC91xyqrWfqL2Mynwhx58k",
            "8FGrE3YkPfgRvWuzZvZGWbYANCCt4egoHyczhdRXB9i9",
            "REVXui3vBCcsDHd7oUaiTNc885YiXT773yoD8DuFuck",
            3_200_000_000,
            1_958_878_010_311,
        ),
    ],
)
async def test_cpmm_parser_real_evidence_round_trip(
    path: str,
    pool_state: str,
    base_mint: str,
    quote_mint: str,
    base_vault: str,
    quote_vault: str,
    lp_mint: str,
    creator: str,
    base_amount: int,
    quote_amount: int,
) -> None:
    """Integration-style tests using real Raydium CPMM Initialize transactions."""
    tx_data = _load(path)
    sig = tx_data["transaction"]["signatures"][0]
    slot = int(tx_data["slot"])
    block_time = int(tx_data["blockTime"])

    class _RPC:
        def __init__(self) -> None:
            from dev.api_captures.rpc_evidence.raydium_cpmm.raydium_cpmm_discovery_stdlib import (  # type: ignore
                load_env_rpc,
                get_account_info_base64,
            )

            endpoint = load_env_rpc()
            raw, meta = get_account_info_base64(endpoint, pool_state)
            if not raw:
                raise RuntimeError(f"Missing account data for pool {pool_state}")
            self._pool_info = meta.get("value") or {}

        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return tx_data

        async def get_multiple_accounts(self, pubkeys, **kwargs):  # noqa: D401
            values = []
            for pk in pubkeys:
                if pk == pool_state:
                    values.append(self._pool_info)
                else:
                    values.append(None)
            return {"context": {"slot": slot}, "value": values}

    parser = RaydiumCpmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT
    )
    ts = datetime.now(timezone.utc)
    result = await parser.parse_transaction(sig, slot, ts)

    assert result.success and result.pool is not None
    pool = result.pool

    assert pool.pool_id == pool_state
    assert pool.program_id == RAYDIUM_CPMM_PROGRAM_DEFAULT
    assert pool.base_mint == base_mint
    assert pool.quote_mint == quote_mint
    assert pool.base_vault == base_vault
    assert pool.quote_vault == quote_vault
    assert pool.lp_mint == lp_mint
    assert pool.creator_wallet == creator
    assert pool.init_base_amount == base_amount
    assert pool.init_quote_amount == quote_amount
    assert int(pool.open_time.replace(tzinfo=timezone.utc).timestamp()) == block_time
    assert pool.market_id == ""
    assert pool.creation_fee == Decimal(0)


@pytest.mark.asyncio
async def test_cpmm_parser_requires_initialize_log_marker() -> None:
    """Parser should fail when CPMM-specific initialize log is absent."""

    class _RPC:
        async def call(self, method, params):  # noqa: D401
            assert method == "getTransaction"
            return {
                "slot": 1,
                "blockTime": 1_700_000_000,
                "transaction": {
                    "signatures": ["sig"],
                    "message": {"accountKeys": [], "instructions": []},
                },
                "meta": {"logMessages": []},
            }

        async def get_multiple_accounts(self, pubkeys, **kwargs):  # noqa: D401
            return {"context": {"slot": 1}, "value": [None for _ in pubkeys]}

    parser = RaydiumCpmmInitializationParser(
        _RPC(), program_id=RAYDIUM_CPMM_PROGRAM_DEFAULT
    )
    res = await parser.parse_transaction("sig", 1, datetime.now(timezone.utc))
    assert not res.success
    assert "Initialize log marker" in (res.error or "")
