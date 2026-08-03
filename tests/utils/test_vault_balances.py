from __future__ import annotations

from helios.utils.vault_balances import extract_vault_deltas, get_account_keys


def test_get_account_keys_does_not_append_when_lookup_table_source_present() -> None:
    tx = {
        "transaction": {
            "message": {
                "accountKeys": [
                    {"pubkey": "A", "source": "transaction"},
                    {"pubkey": "B", "source": "lookupTable"},
                ]
            }
        },
        "meta": {
            # Deliberately inconsistent lengths: strong signal must win.
            "preBalances": [0, 0, 0, 0],
            "loadedAddresses": {"writable": ["C"], "readonly": ["D"]},
        },
    }

    assert get_account_keys(tx) == ["A", "B"]


def test_get_account_keys_appends_loaded_addresses_when_expected_len_exceeds_keys() -> (
    None
):
    tx = {
        "transaction": {"message": {"accountKeys": ["A", "B"]}},
        "meta": {
            "preBalances": [0, 0, 0, 0],
            "loadedAddresses": {"writable": ["C"], "readonly": ["D"]},
        },
    }

    assert get_account_keys(tx) == ["A", "B", "C", "D"]


def test_get_account_keys_falls_back_to_postbalances_when_prebalances_missing() -> None:
    tx = {
        "transaction": {"message": {"accountKeys": ["A"]}},
        "meta": {
            "preBalances": [],
            "postBalances": [0, 0, 0],
            "loadedAddresses": {"writable": ["B"], "readonly": ["C"]},
        },
    }

    assert get_account_keys(tx) == ["A", "B", "C"]


def test_extract_vault_deltas_succeeds_with_loaded_addresses_indices() -> None:
    base_vault = "BASE_VAULT"
    quote_vault = "QUOTE_VAULT"
    tx = {
        "transaction": {"message": {"accountKeys": ["FEE_PAYER", "STATIC"]}},
        "meta": {
            "preBalances": [0, 0, 0, 0],
            "postBalances": [0, 0, 0, 0],
            "loadedAddresses": {"writable": [base_vault, quote_vault], "readonly": []},
            "preTokenBalances": [
                {
                    "accountIndex": 2,
                    "mint": "BASE",
                    "uiTokenAmount": {"amount": "100"},
                },
                {
                    "accountIndex": 3,
                    "mint": "QUOTE",
                    "uiTokenAmount": {"amount": "500"},
                },
            ],
            "postTokenBalances": [
                {
                    "accountIndex": 2,
                    "mint": "BASE",
                    "uiTokenAmount": {"amount": "150"},
                },
                {
                    "accountIndex": 3,
                    "mint": "QUOTE",
                    "uiTokenAmount": {"amount": "400"},
                },
            ],
        },
    }

    assert extract_vault_deltas(
        tx,
        base_vault=base_vault,
        quote_vault=quote_vault,
        base_mint="BASE",
        quote_mint="QUOTE",
    ) == (50, -100)
