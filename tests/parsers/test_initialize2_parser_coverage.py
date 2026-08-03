import base64
from helios.parsers.initialize2 import Initialize2Parser


def _mk_bytes(disc=0x01, nonce=5, open_time=1700000000, pc=1000, coin=2000):
    b = bytearray(26)
    b[0] = disc
    b[1] = nonce
    b[2:10] = int(open_time).to_bytes(8, "little")
    b[10:18] = int(pc).to_bytes(8, "little")
    b[18:26] = int(coin).to_bytes(8, "little")
    return bytes(b)


def test_parse_and_validate_liquidity():
    raw = _mk_bytes()
    instr = Initialize2Parser.parse(raw)
    assert instr is not None

    ok, err = Initialize2Parser.validate_liquidity(
        instr, base_decimals=6, quote_decimals=6, min_base=0.0001, min_quote=0.0001
    )
    assert ok and err is None

    # Too low base
    raw2 = _mk_bytes(coin=0)
    instr2 = Initialize2Parser.parse(raw2)
    ok2, err2 = Initialize2Parser.validate_liquidity(
        instr2, 6, 6, min_base=0.1, min_quote=0
    )
    assert ok2 is False and "Base liquidity" in err2


def test_parse_base64_and_guards():
    raw = _mk_bytes()
    b64 = base64.b64encode(raw).decode()
    assert Initialize2Parser.parse_base64(b64) is not None
    assert Initialize2Parser.parse_base64("not-base64") is None
    assert Initialize2Parser.parse(b"short") is None
    assert Initialize2Parser.parse(_mk_bytes(disc=0x00)) is None
