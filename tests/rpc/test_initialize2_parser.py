from helios.parsers.initialize2 import Initialize2Parser


def test_parse_initialize2_valid_bytes():
    data = bytes(
        [
            0x01,  # discriminator
            0xFE,  # nonce
            0x26,
            0x9A,
            0xEB,
            0x65,
            0x00,
            0x00,
            0x00,
            0x00,  # open_time (1709939238)
            0x01,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,
            0x00,  # init_pc_amount = 1
            0x00,
            0xE1,
            0xF5,
            0x05,
            0x00,
            0x00,
            0x00,
            0x00,  # init_coin_amount = 100000000
        ]
    )
    result = Initialize2Parser.parse(data)
    assert result is not None
    assert result.discriminator == 0x01
    assert result.nonce == 254
    assert result.open_time == 1709939238
    assert result.init_pc_amount == 1
    assert result.init_coin_amount == 100000000


def test_parse_initialize2_reject_wrong_discriminator():
    data = bytes([0x00] + [0xFF] * 25)
    assert Initialize2Parser.parse(data) is None


def test_parse_initialize2_reject_wrong_size():
    data = bytes([0x01] * 20)
    assert Initialize2Parser.parse(data) is None
