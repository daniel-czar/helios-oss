import base64
from helios.parsers.ray_log import RayLogParser
from helios.schemas.volume import SwapDirection


def _mk_swap_bytes(
    log_type: int = RayLogParser.LOG_TYPE_SWAP_BASE_IN,
    amount1: int = 10,
    amount2: int = 5,
    direction: int = 1,
) -> bytes:
    b = bytearray(RayLogParser.RAY_LOG_SIZE)
    b[0] = log_type
    # amount fields
    if log_type == RayLogParser.LOG_TYPE_SWAP_BASE_IN:
        b[1:9] = int(amount1).to_bytes(8, "little")
        b[9:17] = int(amount2).to_bytes(8, "little")
    else:
        b[1:9] = int(amount1).to_bytes(8, "little")
        b[9:17] = int(amount2).to_bytes(8, "little")
    b[17:25] = int(direction).to_bytes(8, "little")
    b[25:33] = int(0).to_bytes(8, "little")
    b[33:41] = int(100).to_bytes(8, "little")
    b[41:49] = int(200).to_bytes(8, "little")
    b[49:57] = int(7).to_bytes(8, "little")
    return bytes(b)


def test_parse_swap_log_and_extract():
    # Wrong size rejected
    assert RayLogParser.parse_swap_log(b"\x00") is None

    # Valid base-in with raw_direction=1 (pool sends base → user receives base).
    # User sold quote → QUOTE_TO_BASE from user perspective.
    entry_in = RayLogParser.parse_swap_log(
        _mk_swap_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_IN,
            amount1=10,
            amount2=5,
            direction=1,
        )
    )
    assert entry_in is not None
    inp, outp = RayLogParser.get_actual_amounts(entry_in)
    assert inp == 10 and outp == 7
    assert entry_in.direction == SwapDirection.QUOTE_TO_BASE
    a, b = RayLogParser.get_direction_tokens(entry_in.direction)
    assert (a, b) == ("quote", "base")

    # Valid base-out with raw_direction=2 (pool sends quote → user receives quote).
    # User sold base → BASE_TO_QUOTE from user perspective.
    entry_out = RayLogParser.parse_swap_log(
        _mk_swap_bytes(
            log_type=RayLogParser.LOG_TYPE_SWAP_BASE_OUT,
            amount1=10,
            amount2=5,
            direction=2,
        )
    )
    assert entry_out is not None
    inp2, outp2 = RayLogParser.get_actual_amounts(entry_out)
    assert inp2 == 7 and outp2 == 5
    assert entry_out.direction == SwapDirection.BASE_TO_QUOTE
    a2, b2 = RayLogParser.get_direction_tokens(entry_out.direction)
    assert (a2, b2) == ("base", "quote")

    # Extract from logs
    b64 = base64.b64encode(_mk_swap_bytes()).decode()
    logs = [f"ray_log: {b64}", "random"]
    entries = RayLogParser.extract_from_logs(logs)
    assert len(entries) == 1
    # Malformed base64 ignored
    entries2 = RayLogParser.extract_from_logs(["ray_log: not_b64"])
    assert entries2 == []
