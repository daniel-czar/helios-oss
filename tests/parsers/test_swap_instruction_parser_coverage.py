import base64
from helios.parsers.swap_instruction import SwapInstructionParser
from helios.schemas.volume import InstructionType


def _mk_swap_data(discriminator, a=10, b=5):
    bts = bytearray(17)
    bts[0] = discriminator
    bts[1:9] = int(a).to_bytes(8, "little")
    bts[9:17] = int(b).to_bytes(8, "little")
    return bytes(bts)


def test_parse_and_is_swap_and_amounts():
    # Deposit/Withdraw minimal parse
    dep = SwapInstructionParser.parse(b"\x03")
    wdr = SwapInstructionParser.parse(b"\x04")
    assert dep and dep.instruction_type == InstructionType.DEPOSIT
    assert wdr and wdr.instruction_type == InstructionType.WITHDRAW

    # Swap base in
    binst = SwapInstructionParser.parse(_mk_swap_data(0x09))
    assert binst and SwapInstructionParser.is_swap(binst)
    ai, mo = SwapInstructionParser.get_swap_amounts(binst)
    assert ai == 10 and mo == 5

    # Swap base out
    bout = SwapInstructionParser.parse(_mk_swap_data(0x0B))
    mi, ao = SwapInstructionParser.get_swap_amounts(bout)
    assert mi == 10 and ao == 5

    # Wrong discriminator/size
    assert SwapInstructionParser.parse(b"\xff") is None
    assert SwapInstructionParser.parse(b"\x09\x00") is None
    # Base64 wrapper
    b64 = base64.b64encode(_mk_swap_data(0x09)).decode()
    assert SwapInstructionParser.parse_base64(b64) is not None
    assert SwapInstructionParser.parse_base64("nope") is None


def test_parse_defensive_error_paths():
    assert SwapInstructionParser.parse(b"") is None
    assert SwapInstructionParser.is_swap(None) is False

    # get_swap_amounts should be None/None for non-swap instructions
    dep = SwapInstructionParser.parse(b"\x03")
    assert dep is not None
    assert SwapInstructionParser.get_swap_amounts(dep) == (None, None)

    # Trigger the parse() internal try/except via a payload that slices incorrectly
    class _BadSlice:
        def __len__(self) -> int:
            return 17

        def __getitem__(self, key):  # noqa: ANN001
            if key == 0:
                return 0x09
            if isinstance(key, slice):
                return None
            return 0

    assert SwapInstructionParser.parse(_BadSlice()) is None  # type: ignore[arg-type]

    # Invalid base64 padding should hit parse_base64 exception handler
    assert SwapInstructionParser.parse_base64("a") is None


def test_parse_falls_through_when_instruction_type_unexpected(monkeypatch):
    monkeypatch.setattr(
        SwapInstructionParser,
        "INSTRUCTION_MAP",
        {0x09: 999},  # type: ignore[dict-item]
    )
    # Ensure we don't take the deposit/withdraw early-return and fall through to final `return None`
    assert SwapInstructionParser.parse(_mk_swap_data(0x09)) is None
