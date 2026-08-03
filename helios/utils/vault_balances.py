# helios/utils/vault_balances.py
"""Vault token balance helpers.

This module centralizes the logic for extracting per-vault token balance deltas
from Solana `getTransaction` (jsonParsed) responses. It is used to derive swap
amounts keyed by a pool's vault pubkeys, avoiding ambiguous log-based parsing in
multi-leg transactions.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional


TokenBalanceMap = dict[int, tuple[int, int, str]]


def get_account_keys(tx_data: Mapping[str, Any]) -> list[str]:
    """Extract message account keys, normalizing both string and dict forms.

    Args:
        tx_data: A Solana `getTransaction` response payload (jsonParsed).

    Returns:
        list[str]: Message account keys as base58 strings.
    """
    try:
        message = (tx_data.get("transaction") or {}).get("message", {}) or {}
        raw_keys = message.get("accountKeys", []) or []

        keys: list[str] = []
        has_lookup_table_keys = False
        for key in raw_keys:
            if isinstance(key, str):
                keys.append(key)
                continue
            if isinstance(key, dict):
                try:
                    if str(key.get("source") or "") == "lookupTable":
                        has_lookup_table_keys = True
                except Exception:
                    pass
                keys.append(str(key.get("pubkey") or ""))
                continue
            keys.append("")

        # Strong signal: some providers (including jsonParsed responses) already
        # merge ALT keys into message.accountKeys and annotate them with
        # source="lookupTable". In that case, appending loadedAddresses would
        # shift indices and corrupt accountIndex resolution.
        if has_lookup_table_keys:
            return keys

        meta = tx_data.get("meta") or {}
        expected_len: int | None = None
        try:
            pre = meta.get("preBalances")
            if isinstance(pre, list) and pre:
                expected_len = len(pre)
            else:
                post = meta.get("postBalances")
                if isinstance(post, list) and post:
                    expected_len = len(post)
        except Exception:
            expected_len = None

        loaded = meta.get("loadedAddresses")
        loaded_addrs: list[str] = []
        if isinstance(loaded, dict):
            for addr in loaded.get("writable") or []:
                if isinstance(addr, str):
                    loaded_addrs.append(addr)
            for addr in loaded.get("readonly") or []:
                if isinstance(addr, str):
                    loaded_addrs.append(addr)

        if loaded_addrs:
            # Provider shape B: static accountKeys + meta.loadedAddresses. Use the
            # strongest available signal (expected_len) to decide whether to append.
            if expected_len is not None and len(keys) < expected_len:
                merged = keys + loaded_addrs
                return merged[:expected_len] if len(merged) > expected_len else merged

            # Fallback: some shapes omit balances lengths; only append when message
            # indicates address table lookups and none of the loaded addresses are
            # already present in the key list.
            atl = message.get("addressTableLookups")
            has_atl = isinstance(atl, list) and len(atl) > 0
            if expected_len is None and has_atl:
                if not any(addr in keys for addr in loaded_addrs):
                    return keys + loaded_addrs

        return keys
    except Exception:
        return []


def build_token_balance_map(
    pre_balances: list[dict[str, Any]] | None,
    post_balances: list[dict[str, Any]] | None,
) -> TokenBalanceMap:
    """Build map: account_index -> (pre_amount, post_amount, mint).

    Args:
        pre_balances: `meta.preTokenBalances`.
        post_balances: `meta.postTokenBalances`.

    Returns:
        dict[int, tuple[int, int, str]]: Mapping for each observed accountIndex.
    """
    result: TokenBalanceMap = {}

    pre_by_idx: dict[int, dict[str, Any]] = {}
    post_by_idx: dict[int, dict[str, Any]] = {}
    for bal in pre_balances or []:
        idx = bal.get("accountIndex")
        if isinstance(idx, int):
            pre_by_idx[idx] = bal
    for bal in post_balances or []:
        idx = bal.get("accountIndex")
        if isinstance(idx, int):
            post_by_idx[idx] = bal

    all_indices = set(pre_by_idx.keys()) | set(post_by_idx.keys())
    for idx in all_indices:
        pre_bal = pre_by_idx.get(idx)
        post_bal = post_by_idx.get(idx)

        pre_amount = int(
            ((pre_bal or {}).get("uiTokenAmount") or {}).get("amount") or 0
        )
        post_amount = int(
            ((post_bal or {}).get("uiTokenAmount") or {}).get("amount") or 0
        )
        mint = str((pre_bal or post_bal or {}).get("mint") or "")

        result[idx] = (pre_amount, post_amount, mint)

    return result


def find_vault_deltas(
    tx_data: Mapping[str, Any],
    balance_map: TokenBalanceMap,
    *,
    base_vault: str,
    quote_vault: str,
    base_mint: str | None = None,
    quote_mint: str | None = None,
) -> tuple[Optional[int], Optional[int]]:
    """Return (base_delta, quote_delta) from the balance map.

    Args:
        tx_data: A Solana `getTransaction` response payload (jsonParsed).
        balance_map: Token balances by `accountIndex`.
        base_vault: SPL token account address holding base token reserves.
        quote_vault: SPL token account address holding quote token reserves.
        base_mint: Expected base mint (best-effort validation).
        quote_mint: Expected quote mint (best-effort validation).

    Returns:
        tuple[Optional[int], Optional[int]]: (base_delta, quote_delta), where each
        delta is `post - pre` for the matched vault pubkey.
    """
    account_keys = get_account_keys(tx_data)

    base_delta: Optional[int] = None
    quote_delta: Optional[int] = None
    for idx, (pre_amt, post_amt, mint) in balance_map.items():
        if idx < 0 or idx >= len(account_keys):
            continue
        pubkey = account_keys[idx]
        delta = post_amt - pre_amt

        if pubkey == base_vault:
            if base_mint and mint and mint != base_mint:
                continue
            base_delta = delta
        elif pubkey == quote_vault:
            if quote_mint and mint and mint != quote_mint:
                continue
            quote_delta = delta

    return base_delta, quote_delta


def extract_vault_deltas(
    tx_data: Mapping[str, Any],
    base_vault: str,
    quote_vault: str,
    base_mint: str | None = None,
    quote_mint: str | None = None,
) -> tuple[int, int] | None:
    """Extract base and quote vault deltas from transaction metadata.

    Args:
        tx_data: A Solana `getTransaction` response payload (jsonParsed).
        base_vault: SPL token account address holding base token reserves.
        quote_vault: SPL token account address holding quote token reserves.
        base_mint: Expected base mint (best-effort validation).
        quote_mint: Expected quote mint (best-effort validation).

    Returns:
        tuple[int, int] | None: (base_delta, quote_delta) if found, otherwise None.
    """
    if not base_vault or not quote_vault:
        return None

    try:
        meta = tx_data.get("meta") or {}
        pre_balances = meta.get("preTokenBalances") or []
        post_balances = meta.get("postTokenBalances") or []
        if not isinstance(pre_balances, list) or not isinstance(post_balances, list):
            return None

        balance_map = build_token_balance_map(pre_balances, post_balances)
        if not balance_map:
            return None

        base_delta, quote_delta = find_vault_deltas(
            tx_data,
            balance_map,
            base_vault=base_vault,
            quote_vault=quote_vault,
            base_mint=base_mint,
            quote_mint=quote_mint,
        )
        if base_delta is None or quote_delta is None:
            return None
        return base_delta, quote_delta
    except Exception:
        return None


__all__ = [
    "TokenBalanceMap",
    "build_token_balance_map",
    "extract_vault_deltas",
    "find_vault_deltas",
    "get_account_keys",
]
