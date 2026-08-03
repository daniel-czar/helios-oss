"""Helpers for WSOL-aware trade receipt normalization and accounting."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from helios.constants import WSOL_MINT_ADDRESS

ZERO_DECIMAL = Decimal("0")


class ReceiptNormalizationError(ValueError):
    """Raised when a WSOL receipt cannot be normalized safely."""


def decimal_from_value(value: object) -> Decimal | None:
    """Return ``value`` as ``Decimal`` when possible."""

    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (ArithmeticError, InvalidOperation, TypeError, ValueError):
        return None


def is_wsol_buy_receipt(receipt: Mapping[str, object]) -> bool:
    """Return True when the receipt represents a WSOL-funded BUY."""

    return (
        str(receipt.get("input_mint", "")) == WSOL_MINT_ADDRESS
        and str(receipt.get("output_mint", "")) != WSOL_MINT_ADDRESS
    )


def is_wsol_sell_receipt(receipt: Mapping[str, object]) -> bool:
    """Return True when the receipt represents a token -> WSOL SELL."""

    return (
        str(receipt.get("output_mint", "")) == WSOL_MINT_ADDRESS
        and str(receipt.get("input_mint", "")) != WSOL_MINT_ADDRESS
    )


def normalize_wsol_buy_receipt(
    receipt: Mapping[str, Any],
    *,
    trade_size_usd: Decimal | None,
    allow_trade_size_fallback: bool,
) -> dict[str, Any]:
    """Return a WSOL BUY receipt with USD-normalized ``price_usd`` when possible.

    Prefers actualized fill math ``qty_in * fx_rate / qty_out``. If the
    receipt lacks actualized FX context and ``allow_trade_size_fallback`` is
    true, uses ``trade_size_usd / qty_out`` as a reconstruction-time fallback.
    """

    payload = dict(receipt)
    if not is_wsol_buy_receipt(payload):
        return payload

    qty_out = decimal_from_value(payload.get("qty_out"))
    if qty_out is None or qty_out <= ZERO_DECIMAL:
        raise ReceiptNormalizationError("WSOL BUY receipt missing positive qty_out")

    qty_in = decimal_from_value(payload.get("qty_in"))
    fx_rate = decimal_from_value(payload.get("fx_rate"))
    if (
        qty_in is not None
        and qty_in > ZERO_DECIMAL
        and fx_rate is not None
        and fx_rate > ZERO_DECIMAL
    ):
        payload["fx_rate"] = fx_rate
        payload["price_usd"] = (qty_in * fx_rate) / qty_out
        payload.setdefault("fx_estimated", False)
        return payload

    if not allow_trade_size_fallback:
        raise ReceiptNormalizationError(
            "WSOL BUY receipt missing actualized qty_in/fx_rate normalization inputs"
        )

    if trade_size_usd is None or trade_size_usd <= ZERO_DECIMAL:
        raise ReceiptNormalizationError(
            "WSOL BUY receipt missing trade_size_usd fallback for normalization"
        )

    payload["price_usd"] = trade_size_usd / qty_out
    if qty_in is not None and qty_in > ZERO_DECIMAL:
        payload.setdefault("fx_rate", trade_size_usd / qty_in)
        payload.setdefault("fx_estimated", False)
    return payload


def apply_legacy_wsol_trade_size_context(
    receipt: Mapping[str, Any], *, trade_size_usd: Decimal | None
) -> dict[str, Any]:
    """Preserve the pre-Phase-3 WSOL reconstruction fallback behavior."""

    payload = dict(receipt)
    if not is_wsol_buy_receipt(payload):
        return payload

    qty_out = decimal_from_value(payload.get("qty_out"))
    if (
        trade_size_usd is None
        or trade_size_usd <= ZERO_DECIMAL
        or qty_out is None
        or qty_out <= ZERO_DECIMAL
    ):
        return payload

    payload["price_usd"] = trade_size_usd / qty_out
    qty_in = decimal_from_value(payload.get("qty_in"))
    if qty_in is not None and qty_in > ZERO_DECIMAL:
        payload.setdefault("fx_rate", trade_size_usd / qty_in)
        payload.setdefault("fx_estimated", False)
    return payload
