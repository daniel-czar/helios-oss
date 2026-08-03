from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest

from helios.orchestrator.pipeline.interfaces import PoolRecord
from helios.orchestrator.pipeline.stages.snapshot_stage import SnapshotStage
from helios.orchestrator.state.decoder_probe_cache import DecoderProbeCache


class RPCStateOK:
    def __init__(self, buf_len: int = 512):
        self.buf_len = buf_len
        self.calls = []

    async def call(self, method: str, params):
        self.calls.append((method, params))
        if method == "getAccountInfo":
            # Return pool state with sufficient length (zeros)
            b64 = base64.b64encode(b"\x00" * self.buf_len).decode()
            return {"context": {"slot": 0}, "value": {"data": [b64]}}
        return None

    async def get_multiple_accounts(
        self, addrs, commitment="finalized", encoding="base64", min_context_slot=None
    ):
        # Minimal valid structure; values array must be a list of triplets
        triplets = []
        for _ in range(0, len(addrs), 3):
            triplets.extend(
                [
                    {"data": ["AA=="]},
                    {
                        "owner": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
                        "data": [base64.b64encode(b"\x00" * 200).decode()],
                    },
                    {
                        "owner": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
                        "data": [base64.b64encode(b"\x00" * 200).decode()],
                    },
                ]
            )
        return {"context": {"slot": 0}, "value": triplets}


def _make_cfg():
    return SimpleNamespace(
        HELIUS_API_KEY="",
        HELIUS_RPC_URL="https://dummy",
        HELIUS_WSS_URL="wss://dummy",
        HELIUS_ENHANCED_API_BASE="https://dummy",
        RAYDIUM_V4_PROGRAM="675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
        RAYDIUM_CLMM_PROGRAM="CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK",
        POOL_DISCOVERY_ENABLE=False,
        ENABLE_VOLUME_TRACKING=False,
        ENABLE_UNIQUE_TRADERS=False,
        ENABLE_LIFECYCLE_PROCESSOR=False,
        MONITOR_ONLY_ALLOWED_QUOTES=False,
        DECODER_PROBE_TTL_SECONDS=1800,
        SAMPLE_EARLY_EVERY_N=4,
        SAMPLE_LATE_EVERY_M=20,
    )


@pytest.mark.asyncio
async def test_poolcontext_kind_derived_from_registry_for_amm():
    cfg = _make_cfg()
    rpc = RPCStateOK()
    probe_cache = DecoderProbeCache(
        ttl_seconds=cfg.DECODER_PROBE_TTL_SECONDS, max_size=1000
    )
    # SnapshotStage owns the decoder registry in the refactored pipeline.
    snapshot_stage = SnapshotStage(
        cfg,
        rpc,
        snapshotter=object(),  # not used by _build_pool_contexts
        probe_cache=probe_cache,
        price_oracle=None,
    )

    # Ensure decoder returns vaults so context is built.
    snapshot_stage._decoder_registry[cfg.RAYDIUM_V4_PROGRAM]["state_decoder"] = lambda pool, b64: type(  # type: ignore[attr-defined]
        "_S", (), {"base_vault": "BaseVaultAddr", "quote_vault": "QuoteVaultAddr"}
    )()

    # Provide a single AMM pool
    pool = PoolRecord(
        pool_address="PoolAMM11111111111111111111111111111111111",
        program_id=cfg.RAYDIUM_V4_PROGRAM,
        token1_address="BaseMint",
        token1_account="",
        token2_address="QuoteMint",
        token2_account="",
        status="ACTIVE",
        is_reference_pool=False,
    )
    decimals = {"BaseMint": 9, "QuoteMint": 6}

    contexts = await snapshot_stage._build_pool_contexts([pool], decimals)
    assert len(contexts) == 1, "expected a single pool context"
    _, ctx = contexts[0]
    assert ctx.kind == "AMM", f"expected kind AMM from registry, got {ctx.kind!r}"
