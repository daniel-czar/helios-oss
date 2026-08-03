"""Unit tests for builder registry."""

import pytest

from helios.trading.direct_swap.registry import (
    register_builder,
    get_swap_builder,
    get_default_fee_bps,
    get_compute_units,
    is_supported_program,
    list_supported_programs,
    get_amm_type_label,
    RAYDIUM_V4_PROGRAM,
    RAYDIUM_CPMM_PROGRAM,
    METEORA_DAMM_V2_PROGRAM,
    PUMPSWAP_PROGRAM,
    _BUILDER_REGISTRY,
)
from helios.trading.direct_swap.errors import UnsupportedAMMError


@pytest.fixture(autouse=True)
def _restore_builder_registry():
    """Snapshot and restore the global builder registry around each test.

    Several tests clear/mutate the module-level registry; without a restore,
    every registry-dependent test that runs later in the session sees an
    empty or mock-only registry.
    """
    snapshot = dict(_BUILDER_REGISTRY)
    yield
    _BUILDER_REGISTRY.clear()
    _BUILDER_REGISTRY.update(snapshot)


class TestBuilderRegistry:
    """Test builder registration and lookup."""

    def test_register_and_get_builder(self):
        """Test registering and retrieving a builder."""
        # Clear registry first
        _BUILDER_REGISTRY.clear()

        # Create mock builder class
        class MockBuilder:
            PROGRAM_ID = "MockProgram111"
            DEFAULT_FEE_BPS = 30

        # Register
        register_builder("MockProgram111", MockBuilder)

        # Retrieve
        builder = get_swap_builder("MockProgram111")
        assert isinstance(builder, MockBuilder)
        assert builder.PROGRAM_ID == "MockProgram111"

    def test_get_unknown_builder_raises(self):
        """Test that unknown program ID raises error."""
        with pytest.raises(UnsupportedAMMError) as exc_info:
            get_swap_builder("UnknownProgram999")

        assert exc_info.value.program_id == "UnknownProgram999"
        assert "No swap builder for program" in str(exc_info.value)

    def test_default_fee_bps(self):
        """Test getting default fees for known programs."""
        assert get_default_fee_bps(RAYDIUM_V4_PROGRAM) == 25
        assert get_default_fee_bps(RAYDIUM_CPMM_PROGRAM) == 25
        assert get_default_fee_bps(METEORA_DAMM_V2_PROGRAM) == 100
        assert get_default_fee_bps(PUMPSWAP_PROGRAM) == 100

    def test_default_fee_bps_unknown_program(self):
        """Test fallback fee for unknown programs."""
        assert get_default_fee_bps("UnknownProgram") == 25

    def test_compute_units(self):
        """Test getting compute units for known programs."""
        assert get_compute_units(RAYDIUM_V4_PROGRAM) == 400_000
        assert get_compute_units(RAYDIUM_CPMM_PROGRAM) == 200_000
        assert get_compute_units(METEORA_DAMM_V2_PROGRAM) == 200_000
        assert get_compute_units(PUMPSWAP_PROGRAM) == 200_000

    def test_compute_units_unknown_program(self):
        """Test fallback compute units for unknown programs."""
        assert get_compute_units("UnknownProgram") == 200_000

    def test_is_supported_program(self):
        """Test checking if program is supported."""
        # Clear and add test builder
        _BUILDER_REGISTRY.clear()

        class TestBuilder:
            pass

        register_builder("TestProgram123", TestBuilder)

        assert is_supported_program("TestProgram123")
        assert not is_supported_program("UnsupportedProgram")

    def test_list_supported_programs(self):
        """Test listing all supported programs."""
        # Clear and add test builders
        _BUILDER_REGISTRY.clear()

        class Builder1:
            pass

        class Builder2:
            pass

        register_builder("Program1", Builder1)
        register_builder("Program2", Builder2)

        programs = list_supported_programs()
        assert len(programs) == 2
        assert "Program1" in programs
        assert "Program2" in programs

    def test_get_amm_type_label(self):
        """Test AMM type label generation for metrics."""
        # Test known AMMs
        assert get_amm_type_label(RAYDIUM_V4_PROGRAM) == "raydium_v4"
        assert get_amm_type_label(RAYDIUM_CPMM_PROGRAM) == "raydium_cpmm"
        assert get_amm_type_label(METEORA_DAMM_V2_PROGRAM) == "meteora_damm_v2"
        assert get_amm_type_label(PUMPSWAP_PROGRAM) == "pumpswap"

        # Test unknown AMM
        assert get_amm_type_label("UnknownProgram123") == "unknown"
