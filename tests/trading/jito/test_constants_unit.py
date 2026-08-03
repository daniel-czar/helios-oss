"""
Sanity tests for `helios.trading.jito.constants`.

These constants are used for transaction building/parsing and should remain stable.
"""

from __future__ import annotations

from helios.trading.jito.constants import (
    ALT_HEADER_SIZE_BYTES,
    JITO_TIP_FLOOR_URL,
    PUBKEY_SIZE_BYTES,
    TIP_ACCOUNTS,
)


class TestConstants:
    def test_tip_accounts_non_empty_unique_strings(self):
        """TIP_ACCOUNTS is a non-empty list of unique base58 pubkey strings."""
        assert isinstance(TIP_ACCOUNTS, list)
        assert len(TIP_ACCOUNTS) > 0
        assert len(TIP_ACCOUNTS) == len(set(TIP_ACCOUNTS))
        assert all(isinstance(x, str) and 32 <= len(x) <= 44 for x in TIP_ACCOUNTS)

    def test_tip_floor_url_is_https(self):
        """Tip floor endpoint is a non-empty HTTPS URL string."""
        assert isinstance(JITO_TIP_FLOOR_URL, str)
        assert JITO_TIP_FLOOR_URL.startswith("https://")

    def test_alt_and_pubkey_sizes_match_protocol(self):
        """ALT header and pubkey sizes are fixed by Solana protocol."""
        assert ALT_HEADER_SIZE_BYTES == 56
        assert PUBKEY_SIZE_BYTES == 32
