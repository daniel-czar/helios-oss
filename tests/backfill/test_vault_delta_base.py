# tests/backfill/test_vault_delta_base.py
"""
Comprehensive test suite for VaultDeltaDecoder base class.

Tests the shared logic for vault-delta-based swap decoding used by
CPMM, Meteora, and CLMM backfill decoders.
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, Any, List
import pytest

from helios.backfill.decoders.vault_delta_base import VaultDeltaDecoder
from helios.schemas.volume import SwapDirection, InstructionType


# ====================== FIXTURES ======================


@pytest.fixture
def decoder():
    """Create a VaultDeltaDecoder instance with test pool data."""
    return VaultDeltaDecoder(
        pool_id="POOL_123",
        base_mint="BASE_MINT_ABC",
        quote_mint="QUOTE_MINT_XYZ",
        base_decimals=9,
        quote_decimals=6,
        base_vault="BASE_VAULT_111",
        quote_vault="QUOTE_VAULT_222",
    )


@pytest.fixture
def decoder_with_program():
    """Decoder with PROGRAM_ID attribute for instruction index tests."""
    d = VaultDeltaDecoder(
        pool_id="POOL_123",
        base_mint="BASE_MINT_ABC",
        quote_mint="QUOTE_MINT_XYZ",
        base_decimals=9,
        quote_decimals=6,
        base_vault="BASE_VAULT_111",
        quote_vault="QUOTE_VAULT_222",
    )
    d.PROGRAM_ID = "SWAP_PROGRAM"
    return d


def make_tx(
    signature: str = "test_sig_123",
    slot: int = 12345,
    block_time: int = 1704067200,  # 2024-01-01 00:00:00 UTC
    account_keys: List[str] = None,
    pre_token_balances: List[Dict] = None,
    post_token_balances: List[Dict] = None,
    err: Any = None,
) -> Dict[str, Any]:
    """Helper to create transaction payloads."""
    if account_keys is None:
        account_keys = [
            "TRADER_WALLET",
            "BASE_VAULT_111",
            "QUOTE_VAULT_222",
            "POOL_123",
        ]

    return {
        "slot": slot,
        "blockTime": block_time,
        "transaction": {
            "signatures": [signature],
            "message": {
                "accountKeys": account_keys,
            },
        },
        "meta": {
            "err": err,
            "preTokenBalances": pre_token_balances or [],
            "postTokenBalances": post_token_balances or [],
        },
    }


def make_balance(account_index: int, amount: int, mint: str = "") -> Dict:
    """Helper to create token balance entries."""
    return {
        "accountIndex": account_index,
        "mint": mint,
        "uiTokenAmount": {
            "amount": str(amount),
        },
    }


def make_ix_tx(
    account_keys: List[str] = None,
    instructions: List = None,
    inner_instructions: List = None,
) -> Dict[str, Any]:
    """Helper to build transaction payloads for instruction index tests."""
    if account_keys is None:
        account_keys = [
            "TRADER",
            "BASE_VAULT_111",
            "QUOTE_VAULT_222",
            "POOL_123",
            "SWAP_PROGRAM",
        ]
    meta: Dict[str, Any] = {}
    if inner_instructions is not None:
        meta["innerInstructions"] = inner_instructions
    return {
        "transaction": {
            "signatures": ["sig"],
            "message": {
                "accountKeys": account_keys,
                "instructions": instructions if instructions is not None else [],
            },
        },
        "meta": meta,
    }


# ====================== INITIALIZATION TESTS ======================


class TestVaultDeltaDecoderInit:
    """Test VaultDeltaDecoder initialization."""

    def test_stores_pool_config(self, decoder):
        """Should store all pool configuration."""
        assert decoder.pool_id == "POOL_123"
        assert decoder.base_mint == "BASE_MINT_ABC"
        assert decoder.quote_mint == "QUOTE_MINT_XYZ"
        assert decoder.base_decimals == 9
        assert decoder.quote_decimals == 6
        assert decoder.base_vault == "BASE_VAULT_111"
        assert decoder.quote_vault == "QUOTE_VAULT_222"

    def test_converts_decimals_to_int(self):
        """Should convert decimals to int."""
        decoder = VaultDeltaDecoder(
            pool_id="P",
            base_mint="B",
            quote_mint="Q",
            base_decimals="9",  # String input
            quote_decimals=6.0,  # Float input
            base_vault="BV",
            quote_vault="QV",
        )
        assert decoder.base_decimals == 9
        assert decoder.quote_decimals == 6
        assert isinstance(decoder.base_decimals, int)
        assert isinstance(decoder.quote_decimals, int)


# ====================== parse_swap TESTS ======================


class TestParseSwap:
    """Test parse_swap method."""

    def test_parse_swap_buy_direction(self, decoder):
        """Should correctly parse a buy (QUOTE_TO_BASE) swap."""
        # Buy: quote flows in (+), base flows out (-)
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),  # 1 base
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),  # 100 quote
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),  # -0.1 base (out)
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),  # +50 quote (in)
            ],
        )

        result = decoder.parse_swap(tx)

        assert result is not None
        assert result.direction == SwapDirection.QUOTE_TO_BASE
        assert result.input_token == "quote"
        assert result.output_token == "base"
        assert result.input_amount_raw == 50000000
        assert result.output_amount_raw == 100000000

    def test_parse_swap_sell_direction(self, decoder):
        """Should correctly parse a sell (BASE_TO_QUOTE) swap."""
        # Sell: base flows in (+), quote flows out (-)
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 1100000000, "BASE_MINT_ABC"),  # +0.1 base (in)
                make_balance(2, 50000000, "QUOTE_MINT_XYZ"),  # -50 quote (out)
            ],
        )

        result = decoder.parse_swap(tx)

        assert result is not None
        assert result.direction == SwapDirection.BASE_TO_QUOTE
        assert result.input_token == "base"
        assert result.output_token == "quote"
        assert result.input_amount_raw == 100000000
        assert result.output_amount_raw == 50000000

    def test_parse_swap_returns_none_on_error(self, decoder):
        """Should return None if transaction has error."""
        tx = make_tx(err={"InstructionError": [0, "Custom"]})

        result = decoder.parse_swap(tx)

        assert result is None

    def test_parse_swap_returns_none_missing_block_time(self, decoder):
        """Should return None if blockTime is missing."""
        tx = make_tx(
            block_time=None,
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),
            ],
        )

        result = decoder.parse_swap(tx)

        assert result is None

    def test_parse_swap_returns_none_no_movement(self, decoder):
        """Should return None if no balance change."""
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),  # Same
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),  # Same
            ],
        )

        result = decoder.parse_swap(tx)

        assert result is None

    def test_parse_swap_returns_none_when_one_leg_has_zero_delta(self, decoder):
        """Should return None when either vault delta is zero (degenerate swap)."""
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),  # -100M
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),  # 0
            ],
        )

        assert decoder.parse_swap(tx) is None

    def test_parse_swap_returns_none_both_positive(self, decoder):
        """Should return None if both deltas are positive (LP add)."""
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 1100000000, "BASE_MINT_ABC"),  # +100M
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),  # +50M
            ],
        )

        result = decoder.parse_swap(tx)

        assert result is None

    def test_parse_swap_returns_none_both_negative(self, decoder):
        """Should return None if both deltas are negative (LP remove)."""
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),  # -100M
                make_balance(2, 50000000, "QUOTE_MINT_XYZ"),  # -50M
            ],
        )

        result = decoder.parse_swap(tx)

        assert result is None

    def test_parse_swap_extracts_signature(self, decoder):
        """Should extract transaction signature."""
        tx = make_tx(
            signature="unique_sig_456",
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),
            ],
        )

        result = decoder.parse_swap(tx)

        assert result.signature == "unique_sig_456"

    def test_parse_swap_extracts_slot(self, decoder):
        """Should extract slot number."""
        tx = make_tx(
            slot=99999,
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),
            ],
        )

        result = decoder.parse_swap(tx)

        assert result.slot == 99999

    def test_parse_swap_ignores_post_reserves_when_extraction_raises(
        self, decoder, monkeypatch: pytest.MonkeyPatch
    ):
        """Should still return swap when reserve extraction fails (best-effort)."""
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 1100000000, "BASE_MINT_ABC"),
                make_balance(2, 50000000, "QUOTE_MINT_XYZ"),
            ],
        )
        monkeypatch.setattr(
            decoder,
            "get_post_swap_reserves",
            lambda _tx: (_ for _ in ()).throw(RuntimeError("boom")),
        )

        result = decoder.parse_swap(tx)

        assert result is not None
        assert result.pool_coin_after is None
        assert result.pool_pc_after is None

    def test_parse_swap_returns_none_when_unexpected_exception_occurs(
        self, decoder, monkeypatch: pytest.MonkeyPatch
    ):
        """Returns None if an unexpected exception occurs during parsing."""
        monkeypatch.setattr(
            decoder,
            "_build_balance_map",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        assert decoder.parse_swap(make_tx()) is None


class TestInternalHelpers:
    def test_find_vault_deltas_ignores_out_of_range_indices(self, decoder):
        """Skips balance entries whose accountIndex is out of range of accountKeys."""
        tx = {"transaction": {"message": {"accountKeys": ["ONLY_ONE_KEY"]}}}
        balance_map = {999: (0, 1, "MINT")}
        base_delta, quote_delta = decoder._find_vault_deltas(tx, balance_map)
        assert base_delta is None
        assert quote_delta is None

    def test_get_account_keys_handles_unknown_key_types_and_exceptions(self, decoder):
        """Normalizes unknown key types to empty string and returns [] on failures."""
        assert decoder._get_account_keys(
            {"transaction": {"message": {"accountKeys": ["A", {"pubkey": "B"}, 1]}}}
        ) == [
            "A",
            "B",
            "",
        ]
        assert decoder._get_account_keys(None) == []  # type: ignore[arg-type]

    def test_get_signature_returns_empty_string_on_exception(self, decoder):
        """Returns empty string for non-dict tx inputs."""
        assert decoder._get_signature(None) == ""  # type: ignore[arg-type]

    def test_parse_swap_converts_timestamp(self, decoder):
        """Should convert blockTime to UTC datetime."""
        tx = make_tx(
            block_time=1704067200,  # 2024-01-01 00:00:00 UTC
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),
            ],
        )

        result = decoder.parse_swap(tx)

        assert result.timestamp == datetime(2024, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    def test_parse_swap_extracts_trader_wallet(self, decoder):
        """Should extract trader wallet (fee payer)."""
        tx = make_tx(
            account_keys=["TRADER_ABC", "BASE_VAULT_111", "QUOTE_VAULT_222"],
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),
            ],
        )

        result = decoder.parse_swap(tx)

        assert result.trader_wallet == "TRADER_ABC"

    def test_parse_swap_calculates_ui_amounts(self, decoder):
        """Should calculate UI amounts from raw values."""
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),  # 1 base (9 decimals)
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),  # 100 quote (6 decimals)
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),  # -0.1 base
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),  # +50 quote
            ],
        )

        result = decoder.parse_swap(tx)

        # Buy: input is quote (50M raw / 10^6 = 50 UI)
        assert result.input_amount_ui == Decimal("50")
        # Output is base (100M raw / 10^9 = 0.1 UI)
        assert result.output_amount_ui == Decimal("0.1")

    def test_parse_swap_sets_pool_id(self, decoder):
        """Should set pool_id from decoder config."""
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),
            ],
        )

        result = decoder.parse_swap(tx)

        assert result.pool_id == "POOL_123"

    def test_parse_swap_sets_instruction_type(self, decoder):
        """Should set instruction type to SWAP_BASE_IN."""
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),
            ],
        )

        result = decoder.parse_swap(tx)

        assert result.instruction_type == InstructionType.SWAP_BASE_IN

    def test_parse_swap_returns_none_missing_vault_balances(self, decoder):
        """Should return None if vault balances are missing."""
        tx = make_tx(
            pre_token_balances=[],
            post_token_balances=[],
        )

        result = decoder.parse_swap(tx)

        assert result is None

    def test_parse_swap_handles_dict_account_keys(self, decoder):
        """Should handle dict-form account keys (parsed encoding)."""
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1000000000, "BASE_MINT_ABC"),
                make_balance(2, 100000000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),
            ],
        )
        # Replace account keys with dict form
        tx["transaction"]["message"]["accountKeys"] = [
            {"pubkey": "TRADER_WALLET"},
            {"pubkey": "BASE_VAULT_111"},
            {"pubkey": "QUOTE_VAULT_222"},
        ]

        result = decoder.parse_swap(tx)

        assert result is not None
        assert result.trader_wallet == "TRADER_WALLET"


# ====================== get_post_swap_reserves TESTS ======================


class TestGetPostSwapReserves:
    """Test get_post_swap_reserves method."""

    def test_extracts_reserves_from_post_balances(self, decoder):
        """Should extract post-swap reserves from postTokenBalances."""
        tx = make_tx(
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),
            ],
        )

        result = decoder.get_post_swap_reserves(tx)

        assert result is not None
        assert result == (900000000, 150000000)

    def test_returns_none_if_base_vault_missing(self, decoder):
        """Should return None if base vault balance is missing."""
        tx = make_tx(
            post_token_balances=[
                make_balance(2, 150000000, "QUOTE_MINT_XYZ"),  # Only quote
            ],
        )

        result = decoder.get_post_swap_reserves(tx)

        assert result is None

    def test_returns_none_if_quote_vault_missing(self, decoder):
        """Should return None if quote vault balance is missing."""
        tx = make_tx(
            post_token_balances=[
                make_balance(1, 900000000, "BASE_MINT_ABC"),  # Only base
            ],
        )

        result = decoder.get_post_swap_reserves(tx)

        assert result is None

    def test_returns_none_on_empty_balances(self, decoder):
        """Should return None if postTokenBalances is empty."""
        tx = make_tx(post_token_balances=[])

        result = decoder.get_post_swap_reserves(tx)

        assert result is None

    def test_handles_invalid_account_index(self, decoder):
        """Should handle invalid account indices gracefully."""
        tx = make_tx(
            account_keys=["A", "B"],  # Only 2 keys
            post_token_balances=[
                make_balance(99, 900000000, "BASE_MINT_ABC"),  # Invalid index
            ],
        )

        result = decoder.get_post_swap_reserves(tx)

        assert result is None

    def test_returns_none_on_malformed_meta_structure(self, decoder):
        """Returns None (and does not raise) when tx.meta is not a mapping."""
        assert decoder.get_post_swap_reserves({"meta": object()}) is None


# ====================== _build_balance_map TESTS ======================


class TestBuildBalanceMap:
    """Test _build_balance_map internal method."""

    def test_builds_map_from_pre_and_post(self, decoder):
        """Should build map with pre and post amounts."""
        pre = [make_balance(0, 100, "MINT_A"), make_balance(1, 200, "MINT_B")]
        post = [make_balance(0, 150, "MINT_A"), make_balance(1, 180, "MINT_B")]

        result = decoder._build_balance_map(pre, post)

        assert 0 in result
        assert 1 in result
        assert result[0] == (100, 150, "MINT_A")
        assert result[1] == (200, 180, "MINT_B")

    def test_handles_missing_pre_balance(self, decoder):
        """Should handle account only in post balances."""
        pre = []
        post = [make_balance(0, 150, "MINT_A")]

        result = decoder._build_balance_map(pre, post)

        assert 0 in result
        assert result[0] == (0, 150, "MINT_A")

    def test_handles_missing_post_balance(self, decoder):
        """Should handle account only in pre balances."""
        pre = [make_balance(0, 100, "MINT_A")]
        post = []

        result = decoder._build_balance_map(pre, post)

        assert 0 in result
        assert result[0] == (100, 0, "MINT_A")

    def test_handles_empty_inputs(self, decoder):
        """Should return empty map for empty inputs."""
        result = decoder._build_balance_map([], [])
        assert result == {}

    def test_handles_none_inputs(self, decoder):
        """Should handle None inputs gracefully."""
        result = decoder._build_balance_map(None, None)
        assert result == {}


# ====================== _find_vault_deltas TESTS ======================


class TestFindVaultDeltas:
    """Test _find_vault_deltas internal method."""

    def test_finds_both_deltas(self, decoder):
        """Should find deltas for both vaults."""
        tx = make_tx()
        balance_map = {
            1: (1000, 900, "BASE_MINT_ABC"),  # Base vault: -100 delta
            2: (500, 600, "QUOTE_MINT_XYZ"),  # Quote vault: +100 delta
        }

        base_delta, quote_delta = decoder._find_vault_deltas(tx, balance_map)

        assert base_delta == -100
        assert quote_delta == 100

    def test_returns_none_for_missing_base(self, decoder):
        """Should return None for base if not in balance map."""
        tx = make_tx()
        balance_map = {
            2: (500, 600, "QUOTE_MINT_XYZ"),
        }

        base_delta, quote_delta = decoder._find_vault_deltas(tx, balance_map)

        assert base_delta is None
        assert quote_delta == 100

    def test_returns_none_for_missing_quote(self, decoder):
        """Should return None for quote if not in balance map."""
        tx = make_tx()
        balance_map = {
            1: (1000, 900, "BASE_MINT_ABC"),
        }

        base_delta, quote_delta = decoder._find_vault_deltas(tx, balance_map)

        assert base_delta == -100
        assert quote_delta is None


# ====================== _get_account_keys TESTS ======================


class TestGetAccountKeys:
    """Test _get_account_keys internal method."""

    def test_extracts_string_keys(self, decoder):
        """Should extract string account keys."""
        tx = {"transaction": {"message": {"accountKeys": ["A", "B", "C"]}}}

        result = decoder._get_account_keys(tx)

        assert result == ["A", "B", "C"]

    def test_extracts_dict_keys(self, decoder):
        """Should extract keys from dict format."""
        tx = {
            "transaction": {
                "message": {
                    "accountKeys": [
                        {"pubkey": "A"},
                        {"pubkey": "B"},
                    ]
                }
            }
        }

        result = decoder._get_account_keys(tx)

        assert result == ["A", "B"]

    def test_handles_missing_transaction(self, decoder):
        """Should return empty list for missing transaction."""
        tx = {}

        result = decoder._get_account_keys(tx)

        assert result == []

    def test_handles_missing_message(self, decoder):
        """Should return empty list for missing message."""
        tx = {"transaction": {}}

        result = decoder._get_account_keys(tx)

        assert result == []


# ====================== _get_signature TESTS ======================


class TestGetSignature:
    """Test _get_signature internal method."""

    def test_extracts_first_signature(self, decoder):
        """Should extract first signature."""
        tx = {"transaction": {"signatures": ["sig1", "sig2"]}}

        result = decoder._get_signature(tx)

        assert result == "sig1"

    def test_returns_empty_for_no_signatures(self, decoder):
        """Should return empty string if no signatures."""
        tx = {"transaction": {"signatures": []}}

        result = decoder._get_signature(tx)

        assert result == ""

    def test_handles_missing_transaction(self, decoder):
        """Should return empty string for missing transaction."""
        tx = {}

        result = decoder._get_signature(tx)

        assert result == ""


# ====================== _get_trader_wallet TESTS ======================


class TestGetTraderWallet:
    """Test _get_trader_wallet internal method."""

    def test_returns_first_account_key(self, decoder):
        """Should return first account key as trader wallet."""
        tx = {"transaction": {"message": {"accountKeys": ["TRADER", "OTHER"]}}}

        result = decoder._get_trader_wallet(tx)

        assert result == "TRADER"

    def test_returns_none_for_empty_keys(self, decoder):
        """Should return None if no account keys."""
        tx = {"transaction": {"message": {"accountKeys": []}}}

        result = decoder._get_trader_wallet(tx)

        assert result is None


# ====================== INTEGRATION TESTS ======================


class TestIntegration:
    """Integration tests with realistic transaction data."""

    def test_full_swap_parsing_with_reserves(self, decoder):
        """Should parse full swap and attach reserves."""
        tx = make_tx(
            signature="real_sig",
            slot=100000,
            block_time=1704153600,  # 2024-01-02 00:00:00 UTC
            pre_token_balances=[
                make_balance(1, 10000000000, "BASE_MINT_ABC"),  # 10 base
                make_balance(2, 1000000000, "QUOTE_MINT_XYZ"),  # 1000 quote
            ],
            post_token_balances=[
                make_balance(1, 9000000000, "BASE_MINT_ABC"),  # -1 base
                make_balance(2, 1100000000, "QUOTE_MINT_XYZ"),  # +100 quote
            ],
        )

        result = decoder.parse_swap(tx)

        assert result is not None
        assert result.signature == "real_sig"
        assert result.slot == 100000
        assert result.direction == SwapDirection.QUOTE_TO_BASE
        assert result.pool_coin_after == 9000000000
        assert result.pool_pc_after == 1100000000

    def test_handles_malformed_transaction(self, decoder):
        """Should return None for completely malformed transaction."""
        tx = {"garbage": "data"}

        result = decoder.parse_swap(tx)

        assert result is None

    def test_handles_partial_metadata(self, decoder):
        """Should handle transaction with partial metadata."""
        tx = {
            "slot": 12345,
            "blockTime": 1704067200,
            "transaction": {"signatures": ["sig"]},
            "meta": {},  # Empty meta
        }

        result = decoder.parse_swap(tx)

        assert result is None  # No balance data


# ====================== _find_instruction_indices TESTS ======================


class TestFindInstructionIndices:
    """Test _find_instruction_indices method — covers lines 186-289."""

    def test_returns_none_when_no_program_id(self, decoder):
        """Base decoder has no PROGRAM_ID → returns None."""
        tx = make_ix_tx(instructions=[{"programId": "ANY"}])
        assert decoder._find_instruction_indices(tx) is None

    @pytest.mark.parametrize("program_id", [42, True, ["list"]])
    def test_returns_none_when_program_id_not_string(self, decoder, program_id):
        """PROGRAM_ID must be a non-empty string."""
        decoder.PROGRAM_ID = program_id
        tx = make_ix_tx(instructions=[{"programId": "ANY"}])
        assert decoder._find_instruction_indices(tx) is None

    def test_returns_none_when_program_id_empty(self, decoder):
        """Empty string PROGRAM_ID → returns None."""
        decoder.PROGRAM_ID = ""
        tx = make_ix_tx(instructions=[{"programId": ""}])
        assert decoder._find_instruction_indices(tx) is None

    def test_returns_none_when_no_instructions(self, decoder_with_program):
        """Empty instructions list → returns None."""
        tx = make_ix_tx(instructions=[])
        assert decoder_with_program._find_instruction_indices(tx) is None

    def test_returns_none_when_instructions_not_list(self, decoder_with_program):
        """Non-list instructions → returns None."""
        tx = make_ix_tx()
        tx["transaction"]["message"]["instructions"] = "not_a_list"
        assert decoder_with_program._find_instruction_indices(tx) is None

    def test_returns_none_when_message_not_dict(self, decoder_with_program):
        """Non-dict message → instructions resolves to [] → returns None."""
        tx = {"transaction": {"message": [1, 2, 3]}, "meta": {}}
        assert decoder_with_program._find_instruction_indices(tx) is None

    def test_outer_match_with_various_skip_conditions(self, decoder_with_program):
        """Exercises all outer-loop skip branches before a successful match."""
        tx = make_ix_tx(
            instructions=[
                42,  # non-dict → skip
                {},  # no programId/Index → skip
                {
                    "programId": "OTHER",
                    "accounts": ["POOL_123"],
                },  # wrong program → skip
                {
                    "programId": "SWAP_PROGRAM",
                    "accounts": "not_a_list",
                },  # accounts not list → score 0
                {"programId": "SWAP_PROGRAM"},  # no accounts → score 0
                {
                    "programId": "SWAP_PROGRAM",
                    "accounts": [
                        "POOL_123",
                        "BASE_VAULT_111",
                        "QUOTE_VAULT_222",
                    ],
                },  # score 8 → match
            ]
        )
        assert decoder_with_program._find_instruction_indices(tx) == (5, -1)

    def test_match_by_program_id_index_with_int_accounts(self, decoder_with_program):
        """programIdIndex and integer account references resolved via account_keys."""
        tx = make_ix_tx(
            account_keys=[
                "TRADER",
                "BASE_VAULT_111",
                "QUOTE_VAULT_222",
                "POOL_123",
                "SWAP_PROGRAM",
            ],
            instructions=[
                {"programIdIndex": 4, "accounts": [3, 1, 2]},
            ],
        )
        assert decoder_with_program._find_instruction_indices(tx) == (0, -1)

    def test_out_of_range_program_id_index(self, decoder_with_program):
        """Out-of-range programIdIndex falls through to return None."""
        tx = make_ix_tx(
            instructions=[
                {"programIdIndex": 999, "accounts": ["POOL_123"]},
            ]
        )
        assert decoder_with_program._find_instruction_indices(tx) is None

    def test_out_of_range_int_account_skipped(self, decoder_with_program):
        """Out-of-range int account index is silently skipped."""
        tx = make_ix_tx(
            instructions=[
                {"programIdIndex": 4, "accounts": [999, 3]},
            ]
        )
        result = decoder_with_program._find_instruction_indices(tx)
        assert result == (0, -1)  # Only POOL_123 contributes score 4

    def test_non_string_non_int_account_skipped(self, decoder_with_program):
        """Non-string, non-int account values are silently dropped."""
        tx = make_ix_tx(
            instructions=[
                {"programId": "SWAP_PROGRAM", "accounts": [None, 3.14, "POOL_123"]},
            ]
        )
        result = decoder_with_program._find_instruction_indices(tx)
        assert result == (0, -1)  # Only "POOL_123" survives → score 4

    def test_higher_score_replaces_earlier_match(self, decoder_with_program):
        """Instruction with higher score replaces earlier lower-score match."""
        tx = make_ix_tx(
            instructions=[
                {"programId": "SWAP_PROGRAM", "accounts": ["BASE_VAULT_111"]},
                {"programId": "SWAP_PROGRAM", "accounts": ["POOL_123"]},
            ]
        )
        assert decoder_with_program._find_instruction_indices(tx) == (1, -1)

    def test_equal_score_earlier_outer_wins(self, decoder_with_program):
        """With equal scores in outer loop, the earlier instruction wins."""
        tx = make_ix_tx(
            instructions=[
                {"programId": "SWAP_PROGRAM", "accounts": ["POOL_123"]},
                {"programId": "SWAP_PROGRAM", "accounts": ["POOL_123"]},
            ]
        )
        assert decoder_with_program._find_instruction_indices(tx) == (0, -1)

    def test_inner_match_with_various_skip_conditions(self, decoder_with_program):
        """Exercises all inner-loop skip branches before a successful inner match."""
        tx = make_ix_tx(
            instructions=[{"programId": "OTHER", "accounts": []}],
            inner_instructions=[
                "not_a_dict",
                {"index": "not_int"},
                {"index": -1},
                {"index": 0, "instructions": None},
                {"index": 0, "instructions": "bad"},
                {"index": 0, "instructions": []},
                {
                    "index": 0,
                    "instructions": [
                        42,
                        {"programId": "OTHER"},
                        {"programId": "SWAP_PROGRAM"},
                        {"programId": "SWAP_PROGRAM", "accounts": ["POOL_123"]},
                    ],
                },
            ],
        )
        assert decoder_with_program._find_instruction_indices(tx) == (0, 3)

    def test_inner_higher_score_beats_outer(self, decoder_with_program):
        """Inner instruction with higher score replaces outer match."""
        tx = make_ix_tx(
            instructions=[
                {"programId": "SWAP_PROGRAM", "accounts": ["BASE_VAULT_111"]},
            ],
            inner_instructions=[
                {
                    "index": 0,
                    "instructions": [
                        {
                            "programId": "SWAP_PROGRAM",
                            "accounts": [
                                "POOL_123",
                                "BASE_VAULT_111",
                                "QUOTE_VAULT_222",
                            ],
                        },
                    ],
                },
            ],
        )
        assert decoder_with_program._find_instruction_indices(tx) == (0, 0)

    def test_inner_equal_score_earlier_position_wins(self, decoder_with_program):
        """Inner instruction with equal score but earlier position replaces outer."""
        tx = make_ix_tx(
            instructions=[
                {"programId": "OTHER"},
                {"programId": "OTHER"},
                {"programId": "SWAP_PROGRAM", "accounts": ["POOL_123"]},
            ],
            inner_instructions=[
                {
                    "index": 0,
                    "instructions": [
                        {"programId": "SWAP_PROGRAM", "accounts": ["POOL_123"]},
                    ],
                },
            ],
        )
        # (0, 0) < (2, -1) → inner wins
        assert decoder_with_program._find_instruction_indices(tx) == (0, 0)

    def test_returns_none_when_no_instructions_match(self, decoder_with_program):
        """Instructions exist but none match the program → returns None."""
        tx = make_ix_tx(
            instructions=[
                {"programId": "OTHER_PROGRAM", "accounts": ["POOL_123"]},
            ]
        )
        assert decoder_with_program._find_instruction_indices(tx) is None

    def test_meta_not_dict_skips_inner_processing(self, decoder_with_program):
        """When meta is not a dict, inner instruction search is skipped."""
        tx = make_ix_tx(
            instructions=[
                {"programId": "SWAP_PROGRAM", "accounts": ["POOL_123"]},
            ]
        )
        tx["meta"] = "not_a_dict"
        assert decoder_with_program._find_instruction_indices(tx) == (0, -1)

    def test_returns_none_on_exception(self, decoder_with_program, monkeypatch):
        """Outer try/except catches exceptions and returns None."""

        def boom(*a, **kw):
            raise RuntimeError("boom")

        monkeypatch.setattr(decoder_with_program, "_get_account_keys", boom)
        tx = make_ix_tx(instructions=[{"programId": "SWAP_PROGRAM"}])
        assert decoder_with_program._find_instruction_indices(tx) is None


# ====================== parse_swap + INSTRUCTION INDEX INTEGRATION ======================


class TestParseSwapInstructionIndices:
    """Test parse_swap integration with _find_instruction_indices (lines 131-132)."""

    def test_sets_instruction_indices_when_program_matches(self):
        """instruction_index and index_source populated from matched instruction."""
        d = VaultDeltaDecoder(
            pool_id="POOL_123",
            base_mint="BASE_MINT_ABC",
            quote_mint="QUOTE_MINT_XYZ",
            base_decimals=9,
            quote_decimals=6,
            base_vault="BASE_VAULT_111",
            quote_vault="QUOTE_VAULT_222",
        )
        d.PROGRAM_ID = "SWAP_PROGRAM"
        tx = make_tx(
            account_keys=[
                "TRADER",
                "BASE_VAULT_111",
                "QUOTE_VAULT_222",
                "POOL_123",
                "SWAP_PROGRAM",
            ],
            pre_token_balances=[
                make_balance(1, 1_000_000_000, "BASE_MINT_ABC"),
                make_balance(2, 100_000_000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900_000_000, "BASE_MINT_ABC"),
                make_balance(2, 150_000_000, "QUOTE_MINT_XYZ"),
            ],
        )
        tx["transaction"]["message"]["instructions"] = [
            {
                "programId": "SWAP_PROGRAM",
                "accounts": [
                    "POOL_123",
                    "BASE_VAULT_111",
                    "QUOTE_VAULT_222",
                ],
            },
        ]
        result = d.parse_swap(tx)
        assert result is not None
        assert result.instruction_index == 0
        assert result.inner_instruction_index == -1
        assert result.index_source == "vault_delta_first_match"

    def test_zero_leg_logger_exception_suppressed(self, decoder, monkeypatch):
        """Lines 88-89: exception in logger.warning is silently caught."""
        import helios.backfill.decoders.vault_delta_base as mod

        monkeypatch.setattr(mod.logger, "warning", lambda *a, **kw: 1 / 0)
        tx = make_tx(
            pre_token_balances=[
                make_balance(1, 1_000_000_000, "BASE_MINT_ABC"),
                make_balance(2, 100_000_000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900_000_000, "BASE_MINT_ABC"),
                make_balance(2, 100_000_000, "QUOTE_MINT_XYZ"),
            ],
        )
        assert decoder.parse_swap(tx) is None


# ====================== ADDITIONAL EDGE CASES ======================


class TestGetPostSwapReservesEdgeCases:
    """Additional edge cases for get_post_swap_reserves."""

    def test_negative_account_index_skipped(self, decoder):
        """Balance entry with idx < 0 is skipped."""
        tx = make_tx(
            post_token_balances=[
                {"accountIndex": -1, "uiTokenAmount": {"amount": "100"}},
            ]
        )
        assert decoder.get_post_swap_reserves(tx) is None

    def test_non_int_account_index_skipped(self, decoder):
        """Balance entry with non-int accountIndex is skipped."""
        tx = make_tx(
            post_token_balances=[
                {"accountIndex": "foo", "uiTokenAmount": {"amount": "100"}},
            ]
        )
        assert decoder.get_post_swap_reserves(tx) is None

    def test_missing_account_index_uses_default_negative(self, decoder):
        """Missing accountIndex defaults to -1 → skipped."""
        tx = make_tx(
            post_token_balances=[
                {"uiTokenAmount": {"amount": "100"}},
            ]
        )
        assert decoder.get_post_swap_reserves(tx) is None

    def test_zero_reserves_are_valid(self, decoder):
        """Post-swap reserves of zero are valid and returned."""
        tx = make_tx(
            post_token_balances=[
                make_balance(1, 0, "BASE_MINT_ABC"),
                make_balance(2, 0, "QUOTE_MINT_XYZ"),
            ]
        )
        assert decoder.get_post_swap_reserves(tx) == (0, 0)


# ====================== POISON PILLS ======================


class TestEdgeCasesAndPoisonPills:
    """Boundary conditions and adversarial inputs."""

    def test_parse_swap_slot_none_defaults_to_zero(self, decoder):
        """slot=None → int(None or 0) = 0."""
        tx = make_tx(
            slot=None,
            pre_token_balances=[
                make_balance(1, 1_000_000_000, "BASE_MINT_ABC"),
                make_balance(2, 100_000_000, "QUOTE_MINT_XYZ"),
            ],
            post_token_balances=[
                make_balance(1, 900_000_000, "BASE_MINT_ABC"),
                make_balance(2, 150_000_000, "QUOTE_MINT_XYZ"),
            ],
        )
        result = decoder.parse_swap(tx)
        assert result is not None
        assert result.slot == 0

    def test_get_signature_first_sig_none_returns_empty(self, decoder):
        """First signature being None → str(None or '') = ''."""
        tx = {"transaction": {"signatures": [None, "sig2"]}}
        assert decoder._get_signature(tx) == ""

    def test_parse_swap_with_zero_decimals(self):
        """Decoder with 0 decimals: 10^0 = 1, UI amounts equal raw amounts."""
        d = VaultDeltaDecoder(
            pool_id="P",
            base_mint="B",
            quote_mint="Q",
            base_decimals=0,
            quote_decimals=0,
            base_vault="BV",
            quote_vault="QV",
        )
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["sig"],
                "message": {"accountKeys": ["TRADER", "BV", "QV"]},
            },
            "meta": {
                "err": None,
                "preTokenBalances": [
                    {
                        "accountIndex": 1,
                        "mint": "B",
                        "uiTokenAmount": {"amount": "100"},
                    },
                    {"accountIndex": 2, "mint": "Q", "uiTokenAmount": {"amount": "50"}},
                ],
                "postTokenBalances": [
                    {"accountIndex": 1, "mint": "B", "uiTokenAmount": {"amount": "90"}},
                    {"accountIndex": 2, "mint": "Q", "uiTokenAmount": {"amount": "60"}},
                ],
            },
        }
        result = d.parse_swap(tx)
        assert result is not None
        assert result.input_amount_ui == Decimal("10")
        assert result.output_amount_ui == Decimal("10")

    def test_parse_swap_sell_ui_amounts(self):
        """UI amount calculation for BASE_TO_QUOTE direction (sell)."""
        d = VaultDeltaDecoder(
            pool_id="P",
            base_mint="B",
            quote_mint="Q",
            base_decimals=9,
            quote_decimals=6,
            base_vault="BV",
            quote_vault="QV",
        )
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {
                "signatures": ["sig"],
                "message": {"accountKeys": ["TRADER", "BV", "QV"]},
            },
            "meta": {
                "err": None,
                "preTokenBalances": [
                    {
                        "accountIndex": 1,
                        "mint": "B",
                        "uiTokenAmount": {"amount": "1000000000"},
                    },
                    {
                        "accountIndex": 2,
                        "mint": "Q",
                        "uiTokenAmount": {"amount": "100000000"},
                    },
                ],
                "postTokenBalances": [
                    {
                        "accountIndex": 1,
                        "mint": "B",
                        "uiTokenAmount": {"amount": "1500000000"},
                    },
                    {
                        "accountIndex": 2,
                        "mint": "Q",
                        "uiTokenAmount": {"amount": "50000000"},
                    },
                ],
            },
        }
        result = d.parse_swap(tx)
        assert result is not None
        assert result.direction == SwapDirection.BASE_TO_QUOTE
        assert result.input_amount_ui == Decimal("0.5")
        assert result.output_amount_ui == Decimal("50")

    def test_get_trader_wallet_returns_none_for_empty_tx(self, decoder):
        """Returns None when account keys cannot be extracted."""
        assert decoder._get_trader_wallet({}) is None

    def test_parse_swap_meta_none_handled(self, decoder):
        """tx with meta=None produces empty balances → returns None."""
        tx = {
            "slot": 1,
            "blockTime": 1704067200,
            "transaction": {"signatures": ["sig"], "message": {"accountKeys": []}},
            "meta": None,
        }
        assert decoder.parse_swap(tx) is None

    def test_get_signature_non_list_sigs_returns_empty(self, decoder):
        """Non-list signatures value → returns empty string."""
        tx = {"transaction": {"signatures": "not_a_list"}}
        assert decoder._get_signature(tx) == ""
