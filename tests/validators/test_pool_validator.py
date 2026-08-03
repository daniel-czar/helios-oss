# tests/validators/test_pool_validator.py
"""
Comprehensive test suite for PoolValidator.

Tests validation criteria for discovered pools including:
- Freeze authority validation
- Liquidity threshold validation
- Creation fee validation
- OpenBook market validation
- Token metadata enrichment
"""

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
import pytest

from helios.domain.pool_roles import resolve_tradable_pool_role
from helios.validators.pool_validator import PoolValidator
from helios.schemas.pool_discovery import (
    DiscoveredPoolEnhanced,
    PoolValidationStatus,
)
from helios.constants import (
    USDC_MINT_ADDRESS,
    USDT_MINT_ADDRESS,
    USD1_MINT_ADDRESS,
    WSOL_MINT_ADDRESS,
    USDC_DECIMALS,
    USD1_DECIMALS,
    SOL_DECIMALS,
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CLMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    METEORA_DAMM_V2_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
)


# ====================== FIXTURES ======================


@pytest.fixture
def mock_validator_config(mock_app_config):
    """Mock configuration with pool validator-specific settings."""
    # Pool validation thresholds
    mock_app_config.POOL_MIN_INIT_LIQ_SOL = Decimal("0.5")
    mock_app_config.POOL_MIN_INIT_LIQ_USDC = Decimal("100")
    mock_app_config.POOL_EXPECTED_CREATION_FEE = Decimal("0.7")
    mock_app_config.POOL_CREATION_FEE_TOLERANCE = Decimal("0.1")

    # Program IDs
    mock_app_config.PUMPSWAP_AMM_PROGRAM = PUMPSWAP_AMM_PROGRAM_DEFAULT
    mock_app_config.RAYDIUM_CLMM_PROGRAM = RAYDIUM_CLMM_PROGRAM_DEFAULT
    mock_app_config.RAYDIUM_CPMM_PROGRAM = RAYDIUM_CPMM_PROGRAM_DEFAULT
    mock_app_config.METEORA_DAMM_V2_PROGRAM = METEORA_DAMM_V2_PROGRAM_DEFAULT
    mock_app_config.QUOTE_TOKEN_ADDRESSES = (
        WSOL_MINT_ADDRESS,
        USDC_MINT_ADDRESS,
        USDT_MINT_ADDRESS,
        USD1_MINT_ADDRESS,
    )
    mock_app_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = False
    mock_app_config.POOL_ROLE_DUAL_WRITE_ENABLED = False

    return mock_app_config


@pytest.fixture
def mock_rpc_client():
    """Mock RPC client for Solana operations."""
    mock = AsyncMock()

    # Default response for get_multiple_accounts (mint metadata)
    mock.get_multiple_accounts = AsyncMock(
        return_value={
            "value": [
                {  # Base mint data
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": 9,
                                "freezeAuthority": None,  # No freeze authority (good)
                            }
                        }
                    }
                },
                {  # Quote mint data
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": SOL_DECIMALS,
                                "freezeAuthority": None,
                            }
                        }
                    }
                },
            ]
        }
    )

    # Default response for getAccountInfo (OpenBook market)
    mock.call = AsyncMock(
        return_value={"value": {"data": "some_data"}}  # Market exists
    )

    return mock


@pytest.fixture
def sample_discovered_pool():
    """Sample DiscoveredPoolEnhanced for testing."""
    return DiscoveredPoolEnhanced(
        pool_id="5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1",
        program_id=RAYDIUM_V4_PROGRAM_DEFAULT,
        init_tx="test_tx_signature",
        open_slot=100_000_000,
        open_time=datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc),
        discovered_at=datetime(2024, 1, 15, 12, 0, 1, tzinfo=timezone.utc),
        base_mint="TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        quote_mint=WSOL_MINT_ADDRESS,
        base_vault="BaseVaultAddress",
        quote_vault="QuoteVaultAddress",
        lp_mint="LpMintAddress",
        init_base_amount=1_000_000_000_000,  # 1000 tokens with 9 decimals
        init_quote_amount=1_000_000_000,  # 1 SOL
        init_base_ui=Decimal("0"),  # Will be populated by enrichment
        init_quote_ui=Decimal("0"),  # Will be populated by enrichment
        market_id="MarketIdAddress",
        creator_wallet="CreatorWalletAddress",
        creation_fee=Decimal("0.7"),
        validation_status=PoolValidationStatus.PENDING,
        validation_errors=[],
    )


@pytest.fixture
def pool_validator(mock_rpc_client, mock_validator_config):
    """Create PoolValidator instance."""
    return PoolValidator(mock_rpc_client, mock_validator_config)


# ====================== TOKEN METADATA ENRICHMENT TESTS ======================


class TestTokenMetadataEnrichment:
    """Test _enrich_token_metadata method."""

    @pytest.mark.asyncio
    async def test_enrich_metadata_success(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should successfully enrich token metadata."""
        await pool_validator._enrich_token_metadata(sample_discovered_pool)

        # Check base token metadata was enriched
        assert sample_discovered_pool.base_decimals == 9
        assert sample_discovered_pool.base_freeze_authority is None
        assert sample_discovered_pool.init_base_ui == Decimal(
            "1000"
        )  # 1_000_000_000_000 / 10^9

        # Check quote token metadata was enriched
        assert sample_discovered_pool.quote_decimals == SOL_DECIMALS
        assert sample_discovered_pool.quote_freeze_authority is None
        assert sample_discovered_pool.init_quote_ui == Decimal(
            "1"
        )  # 1_000_000_000 / 10^9

        # Check quote symbol was mapped
        assert sample_discovered_pool.quote_symbol == "SOL"

        # Verify RPC was called correctly
        mock_rpc_client.get_multiple_accounts.assert_called_once_with(
            [sample_discovered_pool.base_mint, sample_discovered_pool.quote_mint],
            encoding="jsonParsed",
        )

    @pytest.mark.asyncio
    async def test_enrich_metadata_usdc_quote(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should correctly handle USDC as quote token."""
        sample_discovered_pool.quote_mint = USDC_MINT_ADDRESS
        sample_discovered_pool.init_quote_amount = 1_000_000  # 1 USDC (6 decimals)

        # Mock USDC response
        mock_rpc_client.get_multiple_accounts.return_value = {
            "value": [
                {  # Base mint
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": 9,
                                "freezeAuthority": None,
                            }
                        }
                    }
                },
                {  # USDC mint
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": USDC_DECIMALS,
                                "freezeAuthority": "SomeAuthority",  # USDC can have freeze authority
                            }
                        }
                    }
                },
            ]
        }

        await pool_validator._enrich_token_metadata(sample_discovered_pool)

        assert sample_discovered_pool.quote_decimals == USDC_DECIMALS
        assert sample_discovered_pool.quote_symbol == "USDC"
        assert sample_discovered_pool.init_quote_ui == Decimal("1")  # 1_000_000 / 10^6
        assert sample_discovered_pool.quote_freeze_authority == "SomeAuthority"

    @pytest.mark.asyncio
    async def test_enrich_metadata_usd1_quote(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should correctly handle USD1 as a direct-USD quote token."""
        sample_discovered_pool.quote_mint = USD1_MINT_ADDRESS
        sample_discovered_pool.init_quote_amount = 1_000_000  # 1 USD1 (6 decimals)

        mock_rpc_client.get_multiple_accounts.return_value = {
            "value": [
                {
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": 9,
                                "freezeAuthority": None,
                            }
                        }
                    }
                },
                {
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": USD1_DECIMALS,
                                "freezeAuthority": "SomeAuthority",
                            }
                        }
                    }
                },
            ]
        }

        await pool_validator._enrich_token_metadata(sample_discovered_pool)

        assert sample_discovered_pool.quote_decimals == USD1_DECIMALS
        assert sample_discovered_pool.quote_symbol == "USD1"
        assert sample_discovered_pool.init_quote_ui == Decimal("1")
        assert sample_discovered_pool.quote_freeze_authority == "SomeAuthority"

    @pytest.mark.asyncio
    async def test_enrich_metadata_handles_error(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should handle RPC errors gracefully."""
        mock_rpc_client.get_multiple_accounts.side_effect = Exception("RPC error")

        await pool_validator._enrich_token_metadata(sample_discovered_pool)

        # Should add error to validation_errors
        assert len(sample_discovered_pool.validation_errors) == 1
        assert "Metadata fetch error" in sample_discovered_pool.validation_errors[0]

    @pytest.mark.asyncio
    async def test_enrich_metadata_missing_data(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should handle missing account data."""
        mock_rpc_client.get_multiple_accounts.return_value = {
            "value": [None, None]  # No account data
        }

        await pool_validator._enrich_token_metadata(sample_discovered_pool)

        # Decimals should remain None
        assert sample_discovered_pool.base_decimals is None
        assert sample_discovered_pool.quote_decimals is None


# ====================== FREEZE AUTHORITY VALIDATION TESTS ======================


class TestFreezeAuthorityValidation:
    """Test _validate_freeze_authority method."""

    @pytest.mark.asyncio
    async def test_freeze_authority_none_passes(
        self, pool_validator, sample_discovered_pool
    ):
        """Should pass when base token has no freeze authority."""
        sample_discovered_pool.base_freeze_authority = None

        result = await pool_validator._validate_freeze_authority(sample_discovered_pool)

        assert result is True

    @pytest.mark.asyncio
    async def test_freeze_authority_exists_fails(
        self, pool_validator, sample_discovered_pool
    ):
        """Should fail when base token has freeze authority."""
        sample_discovered_pool.base_freeze_authority = "FreezeAuthorityAddress"

        result = await pool_validator._validate_freeze_authority(sample_discovered_pool)

        assert result is False

    @pytest.mark.asyncio
    async def test_quote_freeze_authority_ignored(
        self, pool_validator, sample_discovered_pool
    ):
        """Should ignore freeze authority on quote token."""
        sample_discovered_pool.base_freeze_authority = None
        sample_discovered_pool.quote_freeze_authority = (
            "USDCFreezeAuthority"  # USDC has freeze
        )

        result = await pool_validator._validate_freeze_authority(sample_discovered_pool)

        assert result is True  # Only base token freeze matters

    @pytest.mark.asyncio
    async def test_resolved_mode_checks_tradable_quote_side_freeze_authority(
        self,
        pool_validator,
        sample_discovered_pool,
        mock_rpc_client,
        mock_validator_config,
    ):
        """Resolved mode should validate freeze authority on the resolved risky token."""
        mock_validator_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = True
        sample_discovered_pool.base_mint = WSOL_MINT_ADDRESS
        sample_discovered_pool.quote_mint = "TokenMain111"
        sample_discovered_pool.init_base_amount = 1_000_000_000
        sample_discovered_pool.init_quote_amount = 1_000_000_000_000

        mock_rpc_client.get_multiple_accounts.return_value = {
            "value": [
                {
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": SOL_DECIMALS,
                                "freezeAuthority": None,
                            }
                        }
                    }
                },
                {
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": 9,
                                "freezeAuthority": "BadFreezeAuthority",
                            }
                        }
                    }
                },
            ]
        }

        status, errors = await pool_validator.validate_pool(sample_discovered_pool)

        assert status == PoolValidationStatus.INVALID_FREEZE
        assert len(errors) == 1


# ====================== LIQUIDITY VALIDATION TESTS ======================


class TestLiquidityValidation:
    """Test _validate_liquidity method."""

    def test_sol_liquidity_above_threshold_passes(
        self, pool_validator, sample_discovered_pool
    ):
        """Should pass when SOL liquidity meets threshold."""
        sample_discovered_pool.quote_symbol = "SOL"
        sample_discovered_pool.init_quote_ui = Decimal("1.0")  # Above 0.5 SOL threshold
        sample_discovered_pool.init_base_ui = Decimal("1000")

        result = pool_validator._validate_liquidity(sample_discovered_pool)

        assert result is True

    def test_sol_liquidity_below_threshold_fails(
        self, pool_validator, sample_discovered_pool
    ):
        """Should fail when SOL liquidity below threshold."""
        sample_discovered_pool.quote_symbol = "SOL"
        sample_discovered_pool.init_quote_ui = Decimal("0.3")  # Below 0.5 SOL threshold
        sample_discovered_pool.init_base_ui = Decimal("1000")

        result = pool_validator._validate_liquidity(sample_discovered_pool)

        assert result is False

    def test_usdc_liquidity_above_threshold_passes(
        self, pool_validator, sample_discovered_pool
    ):
        """Should pass when USDC liquidity meets threshold."""
        sample_discovered_pool.quote_symbol = "USDC"
        sample_discovered_pool.init_quote_ui = Decimal("150")  # Above $100 threshold
        sample_discovered_pool.init_base_ui = Decimal("1000")

        result = pool_validator._validate_liquidity(sample_discovered_pool)

        assert result is True

    def test_usdt_liquidity_above_threshold_passes(
        self, pool_validator, sample_discovered_pool
    ):
        """Should pass when USDT liquidity meets threshold."""
        sample_discovered_pool.quote_symbol = "USDT"
        sample_discovered_pool.init_quote_ui = Decimal("200")  # Above $100 threshold
        sample_discovered_pool.init_base_ui = Decimal("1000")

        result = pool_validator._validate_liquidity(sample_discovered_pool)

        assert result is True

    def test_usd1_liquidity_above_threshold_passes(
        self, pool_validator, sample_discovered_pool
    ):
        """Should pass when USD1 liquidity meets the direct-USD threshold."""
        sample_discovered_pool.quote_symbol = "USD1"
        sample_discovered_pool.init_quote_ui = Decimal("200")
        sample_discovered_pool.init_base_ui = Decimal("1000")

        result = pool_validator._validate_liquidity(sample_discovered_pool)

        assert result is True

    def test_unknown_quote_token_checks_positive(
        self, pool_validator, sample_discovered_pool
    ):
        """Should check for positive amounts for unknown quote tokens."""
        sample_discovered_pool.quote_symbol = "UNKNOWN"
        sample_discovered_pool.init_quote_ui = Decimal("1")
        sample_discovered_pool.init_base_ui = Decimal("1000")

        result = pool_validator._validate_liquidity(sample_discovered_pool)

        assert result is True

    def test_unknown_quote_zero_fails(self, pool_validator, sample_discovered_pool):
        """Should fail for unknown quote token with zero amount."""
        sample_discovered_pool.quote_symbol = "UNKNOWN"
        sample_discovered_pool.init_quote_ui = Decimal("0")
        sample_discovered_pool.init_base_ui = Decimal("1000")

        result = pool_validator._validate_liquidity(sample_discovered_pool)

        assert result is False

    def test_custom_threshold_from_config(
        self, pool_validator, sample_discovered_pool, mock_validator_config
    ):
        """Should use custom thresholds from config."""
        mock_validator_config.POOL_MIN_INIT_LIQ_SOL = Decimal("2.0")  # Higher threshold

        sample_discovered_pool.quote_symbol = "SOL"
        sample_discovered_pool.init_quote_ui = Decimal(
            "1.5"
        )  # Between old and new threshold
        sample_discovered_pool.init_base_ui = Decimal("1000")

        result = pool_validator._validate_liquidity(sample_discovered_pool)

        assert result is False  # Should fail with higher threshold

    def test_resolved_mode_uses_settlement_side_liquidity(
        self, pool_validator, sample_discovered_pool, mock_validator_config
    ):
        """Resolved mode should apply quote-liquidity thresholds to the settlement side."""
        mock_validator_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = True
        sample_discovered_pool.base_mint = WSOL_MINT_ADDRESS
        sample_discovered_pool.quote_mint = "TokenMain111"
        sample_discovered_pool.init_base_ui = Decimal("0.2")
        sample_discovered_pool.init_quote_ui = Decimal("1000")

        resolved_role = resolve_tradable_pool_role(
            sample_discovered_pool.base_mint,
            sample_discovered_pool.quote_mint,
            quote_mints=mock_validator_config.QUOTE_TOKEN_ADDRESSES,
            is_reference_pool=False,
            parser_base_mint=sample_discovered_pool.base_mint,
            parser_quote_mint=sample_discovered_pool.quote_mint,
        )
        inputs = pool_validator._get_liquidity_inputs(  # type: ignore[attr-defined]
            sample_discovered_pool,
            resolved_role,
        )

        assert inputs == ("SOL", Decimal("0.2"), Decimal("1000"))
        assert (
            pool_validator._validate_liquidity(sample_discovered_pool, resolved_role)
            is False
        )


# ====================== FEE VALIDATION TESTS ======================


class TestFeeValidation:
    """Test _validate_fee method."""

    def test_fee_within_tolerance_passes(self, pool_validator, sample_discovered_pool):
        """Should pass when fee is within tolerance."""
        sample_discovered_pool.program_id = RAYDIUM_V4_PROGRAM_DEFAULT
        sample_discovered_pool.creation_fee = Decimal("0.7")  # Exactly expected

        result = pool_validator._validate_fee(sample_discovered_pool)

        assert result is True

    def test_fee_slightly_above_passes(self, pool_validator, sample_discovered_pool):
        """Should pass when fee is slightly above expected."""
        sample_discovered_pool.program_id = RAYDIUM_V4_PROGRAM_DEFAULT
        sample_discovered_pool.creation_fee = Decimal("0.75")  # Within 0.1 tolerance

        result = pool_validator._validate_fee(sample_discovered_pool)

        assert result is True

    def test_fee_slightly_below_passes(self, pool_validator, sample_discovered_pool):
        """Should pass when fee is slightly below expected."""
        sample_discovered_pool.program_id = RAYDIUM_V4_PROGRAM_DEFAULT
        sample_discovered_pool.creation_fee = Decimal("0.65")  # Within 0.1 tolerance

        result = pool_validator._validate_fee(sample_discovered_pool)

        assert result is True

    def test_fee_too_high_fails(self, pool_validator, sample_discovered_pool):
        """Should fail when fee exceeds tolerance."""
        sample_discovered_pool.program_id = RAYDIUM_V4_PROGRAM_DEFAULT
        sample_discovered_pool.creation_fee = Decimal("0.9")  # Outside tolerance

        result = pool_validator._validate_fee(sample_discovered_pool)

        assert result is False

    def test_pumpswap_pool_skips_fee_validation(
        self, pool_validator, sample_discovered_pool
    ):
        """Should skip fee validation for Pump.fun pools."""
        sample_discovered_pool.program_id = PUMPSWAP_AMM_PROGRAM_DEFAULT
        sample_discovered_pool.creation_fee = Decimal("99.99")  # Absurd fee

        result = pool_validator._validate_fee(sample_discovered_pool)

        assert result is True  # Should pass regardless

    def test_clmm_pool_skips_fee_validation(
        self, pool_validator, sample_discovered_pool
    ):
        """Should skip fee validation for Raydium CLMM pools."""
        sample_discovered_pool.program_id = RAYDIUM_CLMM_PROGRAM_DEFAULT
        sample_discovered_pool.creation_fee = Decimal("0")  # No fee

        result = pool_validator._validate_fee(sample_discovered_pool)

        assert result is True

    def test_cpmm_pool_skips_fee_validation(
        self, pool_validator, sample_discovered_pool
    ):
        """Should skip fee validation for Raydium CPMM pools."""
        sample_discovered_pool.program_id = RAYDIUM_CPMM_PROGRAM_DEFAULT
        sample_discovered_pool.creation_fee = Decimal("0")

        result = pool_validator._validate_fee(sample_discovered_pool)

        assert result is True

    def test_meteora_pool_skips_fee_validation(
        self, pool_validator, sample_discovered_pool
    ):
        """Should skip fee validation for Meteora pools."""
        sample_discovered_pool.program_id = METEORA_DAMM_V2_PROGRAM_DEFAULT
        sample_discovered_pool.creation_fee = Decimal("0")

        result = pool_validator._validate_fee(sample_discovered_pool)

        assert result is True


# ====================== MARKET VALIDATION TESTS ======================


class TestMarketValidation:
    """Test _validate_market method."""

    @pytest.mark.asyncio
    async def test_market_exists_passes(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should pass when OpenBook market exists."""
        sample_discovered_pool.program_id = RAYDIUM_V4_PROGRAM_DEFAULT

        result = await pool_validator._validate_market(sample_discovered_pool)

        assert result is True
        mock_rpc_client.call.assert_called_once_with(
            "getAccountInfo", [sample_discovered_pool.market_id, {"encoding": "base64"}]
        )

    @pytest.mark.asyncio
    async def test_market_missing_fails(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should fail when OpenBook market doesn't exist."""
        sample_discovered_pool.program_id = RAYDIUM_V4_PROGRAM_DEFAULT
        mock_rpc_client.call.return_value = {"value": None}  # No account

        result = await pool_validator._validate_market(sample_discovered_pool)

        assert result is False

    @pytest.mark.asyncio
    async def test_market_rpc_error_fails(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should fail when RPC call fails."""
        sample_discovered_pool.program_id = RAYDIUM_V4_PROGRAM_DEFAULT
        mock_rpc_client.call.side_effect = Exception("RPC error")

        result = await pool_validator._validate_market(sample_discovered_pool)

        assert result is False

    @pytest.mark.asyncio
    async def test_pumpswap_pool_skips_market_validation(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should skip market validation for Pump.fun pools."""
        sample_discovered_pool.program_id = PUMPSWAP_AMM_PROGRAM_DEFAULT

        result = await pool_validator._validate_market(sample_discovered_pool)

        assert result is True
        mock_rpc_client.call.assert_not_called()  # Should not check market

    @pytest.mark.asyncio
    async def test_clmm_pool_skips_market_validation(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should skip market validation for CLMM pools."""
        sample_discovered_pool.program_id = RAYDIUM_CLMM_PROGRAM_DEFAULT

        result = await pool_validator._validate_market(sample_discovered_pool)

        assert result is True
        mock_rpc_client.call.assert_not_called()

    @pytest.mark.asyncio
    async def test_meteora_pool_skips_market_validation(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should skip market validation for Meteora pools."""
        sample_discovered_pool.program_id = METEORA_DAMM_V2_PROGRAM_DEFAULT

        result = await pool_validator._validate_market(sample_discovered_pool)

        assert result is True
        mock_rpc_client.call.assert_not_called()


# ====================== FULL VALIDATION FLOW TESTS ======================


class TestValidatePool:
    """Test the main validate_pool method."""

    @pytest.mark.asyncio
    async def test_valid_pool_passes_all_checks(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should return VALID status when all checks pass."""
        # Set up valid pool data
        sample_discovered_pool.creation_fee = Decimal("0.7")

        status, errors = await pool_validator.validate_pool(sample_discovered_pool)

        assert status == PoolValidationStatus.VALID
        assert len(errors) == 0

        # Check enrichment happened
        assert sample_discovered_pool.base_decimals == 9
        assert sample_discovered_pool.quote_symbol == "SOL"

    @pytest.mark.asyncio
    async def test_freeze_authority_failure_stops_early(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should stop validation and return INVALID_FREEZE on freeze authority failure."""
        # Set base token to have freeze authority
        mock_rpc_client.get_multiple_accounts.return_value = {
            "value": [
                {
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": 9,
                                "freezeAuthority": "BadFreezeAuthority",  # Has freeze!
                            }
                        }
                    }
                },
                {
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": SOL_DECIMALS,
                                "freezeAuthority": None,
                            }
                        }
                    }
                },
            ]
        }

        status, errors = await pool_validator.validate_pool(sample_discovered_pool)

        assert status == PoolValidationStatus.INVALID_FREEZE
        assert len(errors) == 1
        assert "freeze authority" in errors[0].lower()

    @pytest.mark.asyncio
    async def test_liquidity_failure_returns_invalid_liquidity(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should return INVALID_LIQUIDITY on liquidity check failure."""
        sample_discovered_pool.init_quote_amount = (
            100_000_000  # 0.1 SOL, below threshold
        )

        status, errors = await pool_validator.validate_pool(sample_discovered_pool)

        assert status == PoolValidationStatus.INVALID_LIQUIDITY
        assert len(errors) == 1
        assert "Insufficient initial liquidity" in errors[0]

    @pytest.mark.asyncio
    async def test_fee_failure_returns_invalid_fee(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should return INVALID_FEE on fee check failure."""
        sample_discovered_pool.creation_fee = Decimal("2.0")  # Way too high

        status, errors = await pool_validator.validate_pool(sample_discovered_pool)

        assert status == PoolValidationStatus.INVALID_FEE
        assert len(errors) == 1
        assert "Invalid creation fee" in errors[0]

    @pytest.mark.asyncio
    async def test_market_failure_returns_invalid_market(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should return INVALID_MARKET on market check failure."""
        mock_rpc_client.call.return_value = {"value": None}  # No market

        status, errors = await pool_validator.validate_pool(sample_discovered_pool)

        assert status == PoolValidationStatus.INVALID_MARKET
        assert len(errors) == 1
        assert "OpenBook market" in errors[0]

    @pytest.mark.asyncio
    async def test_validation_continues_after_metadata_error(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should continue validation even if metadata enrichment fails."""
        # Make metadata fetch fail
        mock_rpc_client.get_multiple_accounts.side_effect = Exception("RPC down")

        # Manually set required fields that would normally be enriched
        sample_discovered_pool.base_freeze_authority = None
        sample_discovered_pool.quote_symbol = "SOL"
        sample_discovered_pool.init_quote_ui = Decimal("1.0")
        sample_discovered_pool.init_base_ui = Decimal("1000")

        status, errors = await pool_validator.validate_pool(sample_discovered_pool)

        # Should still validate other aspects
        assert status == PoolValidationStatus.VALID
        assert (
            len(sample_discovered_pool.validation_errors) == 1
        )  # Metadata error recorded
        assert "Metadata fetch error" in sample_discovered_pool.validation_errors[0]

    @pytest.mark.asyncio
    async def test_resolved_mode_rejects_ambiguous_dual_quote_pool(
        self, pool_validator, sample_discovered_pool, mock_validator_config
    ):
        """Resolved mode should fail closed on ambiguous quote-like pairs."""
        mock_validator_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = True
        sample_discovered_pool.base_mint = WSOL_MINT_ADDRESS
        sample_discovered_pool.quote_mint = USDC_MINT_ADDRESS

        status, errors = await pool_validator.validate_pool(sample_discovered_pool)

        assert status == PoolValidationStatus.INVALID_TRANSACTION
        assert len(errors) == 1
        assert "ambiguous" in errors[0].lower()

    @pytest.mark.asyncio
    async def test_dual_write_mode_rejects_ambiguous_dual_quote_pool_even_with_flag_off(
        self, pool_validator, sample_discovered_pool, mock_validator_config
    ):
        """Phase-0 dual-write should not allow ambiguous tradable pools through discovery."""
        mock_validator_config.POOL_ROLE_DUAL_WRITE_ENABLED = True
        mock_validator_config.TOKEN_AGE_USE_RESOLVED_RISK_MINT = False
        sample_discovered_pool.base_mint = WSOL_MINT_ADDRESS
        sample_discovered_pool.quote_mint = USD1_MINT_ADDRESS

        status, errors = await pool_validator.validate_pool(sample_discovered_pool)

        assert status == PoolValidationStatus.INVALID_TRANSACTION
        assert len(errors) == 1
        assert "ambiguous" in errors[0].lower()


# ====================== CONFIGURATION TESTS ======================


class TestConfiguration:
    """Test configuration handling."""

    def test_uses_default_program_ids_when_not_configured(self, mock_rpc_client):
        """Should use default program IDs when not in config."""
        config = MagicMock()
        # Ensure getattr returns the AttributeError to trigger defaults
        config.PUMPSWAP_AMM_PROGRAM = MagicMock(side_effect=AttributeError)
        config.RAYDIUM_CLMM_PROGRAM = MagicMock(side_effect=AttributeError)
        config.RAYDIUM_CPMM_PROGRAM = MagicMock(side_effect=AttributeError)
        config.METEORA_DAMM_V2_PROGRAM = MagicMock(side_effect=AttributeError)

        # Configure getattr to properly return the default when attribute doesn't exist
        def mock_getattr(name, default):
            if name in [
                "PUMPSWAP_AMM_PROGRAM",
                "RAYDIUM_CLMM_PROGRAM",
                "RAYDIUM_CPMM_PROGRAM",
                "METEORA_DAMM_V2_PROGRAM",
            ]:
                return default
            return MagicMock()

        config.__class__ = type(
            "MockConfig", (), {"__getattr__": lambda self, name: MagicMock()}
        )

        # Actually, let's use a simpler approach - just don't set attributes
        config = MagicMock(spec=[])  # Empty spec means no attributes

        validator = PoolValidator(mock_rpc_client, config)

        assert validator._pumpswap_program_id == PUMPSWAP_AMM_PROGRAM_DEFAULT
        assert validator._clmm_program_id == RAYDIUM_CLMM_PROGRAM_DEFAULT
        assert validator._cpmm_program_id == RAYDIUM_CPMM_PROGRAM_DEFAULT
        assert validator._meteora_program_id == METEORA_DAMM_V2_PROGRAM_DEFAULT

    def test_uses_config_program_ids_when_provided(self, mock_rpc_client):
        """Should use program IDs from config when provided."""
        config = MagicMock()
        config.PUMPSWAP_AMM_PROGRAM = "CustomPumpProgram"
        config.RAYDIUM_CLMM_PROGRAM = "CustomCLMMProgram"
        config.RAYDIUM_CPMM_PROGRAM = "CustomCPMMProgram"
        config.METEORA_DAMM_V2_PROGRAM = "CustomMeteoraProgram"

        validator = PoolValidator(mock_rpc_client, config)

        assert validator._pumpswap_program_id == "CustomPumpProgram"
        assert validator._clmm_program_id == "CustomCLMMProgram"
        assert validator._cpmm_program_id == "CustomCPMMProgram"
        assert validator._meteora_program_id == "CustomMeteoraProgram"

    def test_quote_tokens_constant(self, pool_validator):
        """Should have correct quote tokens mapping."""
        assert WSOL_MINT_ADDRESS in PoolValidator.QUOTE_TOKENS
        assert PoolValidator.QUOTE_TOKENS[WSOL_MINT_ADDRESS] == ("SOL", SOL_DECIMALS)

        assert USDC_MINT_ADDRESS in PoolValidator.QUOTE_TOKENS
        assert PoolValidator.QUOTE_TOKENS[USDC_MINT_ADDRESS] == ("USDC", USDC_DECIMALS)

        assert USDT_MINT_ADDRESS in PoolValidator.QUOTE_TOKENS
        assert PoolValidator.QUOTE_TOKENS[USDT_MINT_ADDRESS] == ("USDT", 6)

        assert USD1_MINT_ADDRESS in PoolValidator.QUOTE_TOKENS
        assert PoolValidator.QUOTE_TOKENS[USD1_MINT_ADDRESS] == (
            "USD1",
            USD1_DECIMALS,
        )


# ====================== EDGE CASES ======================


class TestEdgeCases:
    """Test edge cases and error handling."""

    @pytest.mark.asyncio
    async def test_handles_partial_rpc_response(
        self, pool_validator, sample_discovered_pool, mock_rpc_client
    ):
        """Should handle partial RPC responses gracefully."""
        mock_rpc_client.get_multiple_accounts.return_value = {
            "value": [
                {  # Base mint data
                    "data": {
                        "parsed": {
                            "info": {
                                "decimals": 9,
                                # Missing freezeAuthority field
                            }
                        }
                    }
                },
                None,  # No quote mint data
            ]
        }

        await pool_validator._enrich_token_metadata(sample_discovered_pool)

        # Should handle missing fields
        assert sample_discovered_pool.base_decimals == 9
        assert sample_discovered_pool.base_freeze_authority is None  # Defaults to None
        assert sample_discovered_pool.quote_decimals is None  # Not set

    @pytest.mark.asyncio
    async def test_handles_zero_amounts(self, pool_validator, sample_discovered_pool):
        """Should handle zero liquidity amounts."""
        sample_discovered_pool.init_base_amount = 0
        sample_discovered_pool.init_quote_amount = 0
        sample_discovered_pool.quote_symbol = "SOL"
        sample_discovered_pool.init_quote_ui = Decimal("0")
        sample_discovered_pool.init_base_ui = Decimal("0")

        result = pool_validator._validate_liquidity(sample_discovered_pool)

        assert result is False

    @pytest.mark.asyncio
    async def test_handles_negative_fee(self, pool_validator, sample_discovered_pool):
        """Should handle negative creation fee (shouldn't happen but defensive)."""
        sample_discovered_pool.program_id = RAYDIUM_V4_PROGRAM_DEFAULT
        sample_discovered_pool.creation_fee = Decimal("-0.5")

        result = pool_validator._validate_fee(sample_discovered_pool)

        # Should calculate absolute difference
        assert result is False  # More than 0.1 away from 0.7
