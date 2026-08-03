# helios/trading/direct_swap/errors.py
"""Direct swap specific errors."""


class DirectSwapError(Exception):
    """Base class for direct swap errors."""

    pass


class UnsupportedAMMError(DirectSwapError):
    """Raised when no builder exists for the given program ID."""

    def __init__(self, program_id: str) -> None:
        self.program_id = program_id
        super().__init__(f"No swap builder for program: {program_id}")


class PoolStateParseError(DirectSwapError):
    """Raised when pool state cannot be parsed."""

    pass


class ZeroReservesError(DirectSwapError):
    """Raised when pool has zero reserves (cannot swap)."""

    pass


class InvalidSwapParamsError(DirectSwapError):
    """Raised for invalid swap parameters (e.g., zero amount)."""

    pass
