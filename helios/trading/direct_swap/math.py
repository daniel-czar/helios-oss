# helios/trading/direct_swap/math.py
"""Constant-product AMM math utilities.

All calculations use integer arithmetic to avoid floating-point precision issues.
These functions are pure and have no external dependencies.
"""

from helios.trading.direct_swap.errors import ZeroReservesError, InvalidSwapParamsError


def calculate_swap_output(
    reserve_in: int,
    reserve_out: int,
    amount_in: int,
    fee_bps: int,
) -> int:
    """Standard constant-product AMM swap calculation.

    Formula: out = (reserve_out * amount_in_after_fee) / (reserve_in + amount_in_after_fee)

    Fee is deducted from input before the swap calculation.

    NOTE: This is a best-effort calculation. Actual output may differ due to:
    - Fee estimate inaccuracy (especially for Meteora/Pumpswap)
    - Token transfer taxes (NOT included in this calculation)
    - Reserve changes between calculation and execution

    Wide slippage tolerance (10-15%) compensates for these variances.

    Args:
        reserve_in: Current reserve of input token in pool
        reserve_out: Current reserve of output token in pool
        amount_in: Amount of input token to swap (raw units)
        fee_bps: Fee in basis points (e.g., 25 = 0.25%)

    Returns:
        Expected output amount (raw units)

    Raises:
        ZeroReservesError: If either reserve is zero
        InvalidSwapParamsError: If amount_in is zero or negative
    """
    if reserve_in <= 0 or reserve_out <= 0:
        raise ZeroReservesError(
            f"Cannot swap with zero/negative reserves: in={reserve_in}, out={reserve_out}"
        )
    if amount_in <= 0:
        raise InvalidSwapParamsError(f"Cannot swap zero/negative amount: {amount_in}")

    # Deduct fee from input (fee_bps in basis points, 10000 = 100%)
    fee_multiplier = 10000 - fee_bps
    amount_in_after_fee = (amount_in * fee_multiplier) // 10000

    # Constant product calculation
    # out = (reserve_out * amount_in_after_fee) / (reserve_in + amount_in_after_fee)
    numerator = reserve_out * amount_in_after_fee
    denominator = reserve_in + amount_in_after_fee
    amount_out = numerator // denominator

    return amount_out


def calculate_min_output(expected_out: int, slippage_bps: int) -> int:
    """Calculate minimum acceptable output with slippage tolerance.

    Default slippage is wide (10% BUY, 15% SELL) to absorb:
    - Pool fee estimation errors
    - Token transfer taxes
    - Natural price movement
    - Reserve staleness

    See Spec Section 2.4 for strategic rationale.

    Args:
        expected_out: Expected output from calculate_swap_output()
        slippage_bps: Maximum slippage in basis points (e.g., 1000 = 10%)

    Returns:
        Minimum acceptable output amount
    """
    if expected_out <= 0:
        return 0
    return (expected_out * (10000 - slippage_bps)) // 10000


def calculate_price_impact_bps(
    reserve_in: int,
    reserve_out: int,
    amount_in: int,
    amount_out: int,
) -> int:
    """Calculate approximate price impact in basis points.

    This is informational only; not used for execution decisions.

    Returns:
        Price impact in basis points (e.g., 50 = 0.5%)
    """
    if reserve_in <= 0 or reserve_out <= 0 or amount_in <= 0:
        return 0

    # Spot price before swap
    spot_out = (reserve_out * amount_in) // reserve_in

    if spot_out <= 0:
        return 0

    # Impact = (spot_out - actual_out) / spot_out * 10000
    impact = ((spot_out - amount_out) * 10000) // spot_out
    return max(0, impact)
