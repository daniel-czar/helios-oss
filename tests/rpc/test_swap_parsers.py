from helios.parsers.swap_instruction import SwapInstructionParser
from helios.parsers.ray_log import RayLogParser
from helios.schemas.volume import InstructionType, SwapDirection


def test_parse_swap_base_in_instruction():
    data = bytes(
        [
            0x09,
            0x00,
            0xE1,
            0xF5,
            0x05,
            0x00,
            0x00,
            0x00,
            0x00,  # amount_in = 100000000
            0x80,
            0x96,
            0x98,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,  # minimum_out = 10000000
        ]
    )
    r = SwapInstructionParser.parse(data)
    assert r is not None
    assert r.instruction_type == InstructionType.SWAP_BASE_IN
    assert r.amount_in == 100000000
    assert r.minimum_amount_out == 10000000


def test_parse_swap_base_out_instruction():
    data = bytes(
        [
            0x0B,
            0x00,
            0xCA,
            0x9A,
            0x3B,
            0x00,
            0x00,
            0x00,
            0x00,  # max_in = 1000000000
            0x00,
            0xE1,
            0xF5,
            0x05,
            0x00,
            0x00,
            0x00,
            0x00,  # amount_out = 100000000
        ]
    )
    r = SwapInstructionParser.parse(data)
    assert r is not None
    assert r.instruction_type == InstructionType.SWAP_BASE_OUT
    assert r.max_amount_in == 1000000000
    assert r.amount_out == 100000000


def test_ray_log_parse_swap_base_in():
    # Construct a minimal 57-byte buffer with type 3
    buf = bytearray(57)
    buf[0] = 3
    # amount_in
    buf[1:9] = (100).to_bytes(8, "little")
    # minimum_out
    buf[9:17] = (50).to_bytes(8, "little")
    # direction = 1 (raw=1 means pool sends base, so user sold quote -> QUOTE_TO_BASE)
    buf[17:25] = (1).to_bytes(8, "little")
    # user_source
    buf[25:33] = (123).to_bytes(8, "little")
    # pool coin, pc after
    buf[33:41] = (1000).to_bytes(8, "little")
    buf[41:49] = (2000).to_bytes(8, "little")
    # out_amount
    buf[49:57] = (48).to_bytes(8, "little")

    entry = RayLogParser.parse_swap_log(bytes(buf))
    assert entry is not None
    assert entry.log_type == 3
    assert entry.direction == SwapDirection.QUOTE_TO_BASE  # raw=1 maps to QUOTE_TO_BASE
    assert entry.amount_in == 100
    assert entry.out_amount == 48
