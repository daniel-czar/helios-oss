import json
from pathlib import Path

import pytest

from helios.decoders.raydium_layouts import RAYDIUM_AMM_V4_LAYOUT


def _load(path: str) -> dict:
    p = Path(path)
    if not p.is_file():
        pytest.skip(f"layout evidence file missing: {path}")
    return json.loads(p.read_text())


def test_raydium_v4_offsets_match_evidence_files():
    files = [
        "dev/api_captures/rpc_evidence/raydium_v4_3bC2e2Rx.json",
        "dev/api_captures/rpc_evidence/raydium_v4_5b77Rtzj.json",
        "dev/api_captures/rpc_evidence/raydium_v4_58oQChx4.json",
    ]
    for f in files:
        data = _load(f)
        idf = data.get("identified_fields", {})
        # Evidence consistently shows these offsets; lock our constants
        if "base_vault" in idf:
            assert idf["base_vault"]["offset"] == RAYDIUM_AMM_V4_LAYOUT.base_vault_off
        if "quote_vault" in idf:
            assert idf["quote_vault"]["offset"] == RAYDIUM_AMM_V4_LAYOUT.quote_vault_off
        if "base_mint" in idf:
            assert idf["base_mint"]["offset"] == RAYDIUM_AMM_V4_LAYOUT.base_mint_off
        if "quote_mint" in idf:
            assert idf["quote_mint"]["offset"] == RAYDIUM_AMM_V4_LAYOUT.quote_mint_off
