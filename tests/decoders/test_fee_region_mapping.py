import base64
import re
from pathlib import Path

import pytest

from helios.decoders.raydium_layouts import RAYDIUM_AMM_V4_FEE_REGION
from helios.decoders.raydium_amm import parse_v4_fees_from_b64


def _parse_fee_table(md_path: str) -> list[tuple[str, int, int, int, int]]:
    """Parse v4_fee_mapping.md rows into tuples: (file, n0, n1, n2, n3).

    Table header: Offsets 128,144,160,176; values correspond to numerators at those offsets.
    """
    path = Path(md_path)
    if not path.is_file():
        pytest.skip(f"fee mapping evidence file missing: {md_path}")
    text = path.read_text()
    rows = []
    for line in text.splitlines():
        m = re.match(
            r"\|\s*(raydium_v4_[^|]+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|",
            line,
        )
        if m:
            rows.append(
                (
                    m.group(1),
                    int(m.group(2)),
                    int(m.group(3)),
                    int(m.group(4)),
                    int(m.group(5)),
                )
            )
    return rows


def _mk_pool_state_with_fees(
    n0: int, n1: int, n2: int, n3: int, den: int = 10000, size: int = 752
) -> bytes:
    buf = bytearray(size)
    fr = RAYDIUM_AMM_V4_FEE_REGION

    def w(off: int, val: int):
        buf[off : off + 8] = int(val).to_bytes(8, "little")

    # Numerators
    w(fr.num0_off, n0)
    w(fr.num1_off, n1)
    w(fr.num2_off, n2)
    w(fr.num3_off, n3)
    # Denominators — set to common base (10000)
    w(fr.den0_off, den)
    w(fr.den1_off, den)
    w(fr.den2_off, den)
    w(fr.den3_off, den)
    return bytes(buf)


def test_fee_region_offsets_and_values_from_mapping():
    rows = _parse_fee_table("dev/api_captures/rpc_evidence/v4_fee_mapping.md")
    assert rows, "no rows parsed from mapping"

    for filename, n0, n1, n2, n3 in rows:
        raw = _mk_pool_state_with_fees(n0, n1, n2, n3)
        b64 = base64.b64encode(raw).decode()
        fees = parse_v4_fees_from_b64(b64)
        assert (
            fees.num0 == n0 and fees.num1 == n1 and fees.num2 == n2 and fees.num3 == n3
        )
        # Denominators are set to 10000 in synthetic buffer; bps equals numerators
        assert (
            fees.den0 == 10000
            and fees.den1 == 10000
            and fees.den2 == 10000
            and fees.den3 == 10000
        )
        assert fees.as_bps() == [n0, n1, n2, n3]
