import json
import base64
from pathlib import Path

import pytest

from helios.decoders.common import parse_spl_amount, is_allowed_vault_owner
from helios.constants import TOKEN_PROGRAM_ID


def test_parse_spl_amount_raises_on_short_mint_layout():
    # Token mint accounts are 82 bytes; SPL amount offset parsing expects >= 72
    # Use evidence file for So111111... mint (space=82)
    p = Path(
        "dev/api_captures/rpc_evidence/tokens_schema/token_mint_schema_raw_2025-11-16T18-18-42.json"
    )
    if not p.exists():
        pytest.skip("captured RPC evidence not distributed with this repository")
    data = json.loads(p.read_text())
    mint = data[0]
    b64 = mint["raw_base64"]["value"]["data"][0]
    # Sanity length
    buf = base64.b64decode(b64)
    assert len(buf) == 82
    # Parsing at default offset (64) is within bounds for 82-byte mint layout.
    # Use a larger offset to force a short-buffer error.
    with pytest.raises(ValueError):
        parse_spl_amount(b64, off=80)


def test_is_allowed_vault_owner_accepts_token_program():
    assert is_allowed_vault_owner(TOKEN_PROGRAM_ID)
    assert not is_allowed_vault_owner("BadOwner111111111111111111111111111111111111")
