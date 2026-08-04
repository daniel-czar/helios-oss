#!/usr/bin/env python3
"""Run one public-mainnet transaction through Helios offline measurement logic."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from helios.backfill.decoders.raydium_v4 import RaydiumV4SwapDecoder
from helios.backfill.offline_measurement import (
    prepare_direct_usd_swap,
    serialize_observed_15s_window,
)
from helios.calculators.volume_calculator import VolumeCalculator
from helios.constants import RAYDIUM_V4_PROGRAM_DEFAULT
from helios.schemas.volume import SwapTransaction, VolumeWindow


REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_RELATIVE_PATH = Path("examples/offline_measurement/fixture_manifest.json")


@dataclass(frozen=True, slots=True)
class FixturePoolContext:
    """Pool metadata required to interpret the selected public transaction."""

    pool_id: str
    base_mint: str
    quote_mint: str
    base_decimals: int
    quote_decimals: int
    base_vault: str
    quote_vault: str


@dataclass(frozen=True, slots=True)
class FixtureManifest:
    """Validated fixture provenance and pool-context inputs."""

    fixture_path: Path
    fixture_sha256: str
    rpc_method: str
    rpc_encoding: str
    capture_provider: str
    signature: str
    slot: int
    block_time_utc: str
    pool_context: FixturePoolContext


def _required_str(payload: dict[str, Any], key: str) -> str:
    """Read one required non-empty string from an untyped JSON object."""

    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"fixture manifest field '{key}' must be a non-empty string")
    return value


def _required_int(payload: dict[str, Any], key: str) -> int:
    """Read one required integer from an untyped JSON object."""

    value = payload.get(key)
    if not isinstance(value, int):
        raise ValueError(f"fixture manifest field '{key}' must be an integer")
    return value


def _load_manifest() -> FixtureManifest:
    """Load the checked provenance manifest and pool context."""

    manifest_path = REPO_ROOT / MANIFEST_RELATIVE_PATH
    raw_manifest: object = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw_manifest, dict):
        raise ValueError("fixture manifest must contain a JSON object")
    raw_fixture = raw_manifest.get("fixture")
    raw_pool = raw_manifest.get("pool_context")
    if not isinstance(raw_fixture, dict) or not isinstance(raw_pool, dict):
        raise ValueError("fixture manifest requires fixture and pool_context objects")

    return FixtureManifest(
        fixture_path=Path(_required_str(raw_fixture, "path")),
        fixture_sha256=_required_str(raw_fixture, "sha256"),
        rpc_method=_required_str(raw_fixture, "rpc_method"),
        rpc_encoding=_required_str(raw_fixture, "rpc_encoding"),
        capture_provider=_required_str(raw_fixture, "capture_provider"),
        signature=_required_str(raw_fixture, "signature"),
        slot=_required_int(raw_fixture, "slot"),
        block_time_utc=_required_str(raw_fixture, "block_time_utc"),
        pool_context=FixturePoolContext(
            pool_id=_required_str(raw_pool, "pool_id"),
            base_mint=_required_str(raw_pool, "base_mint"),
            quote_mint=_required_str(raw_pool, "quote_mint"),
            base_decimals=_required_int(raw_pool, "base_decimals"),
            quote_decimals=_required_int(raw_pool, "quote_decimals"),
            base_vault=_required_str(raw_pool, "base_vault"),
            quote_vault=_required_str(raw_pool, "quote_vault"),
        ),
    )


def _load_fixture(manifest: FixtureManifest) -> dict[str, Any]:
    """Load, fingerprint, and minimally validate the bundled transaction."""

    fixture_path = REPO_ROOT / manifest.fixture_path
    fixture_bytes = fixture_path.read_bytes()
    actual_sha256 = hashlib.sha256(fixture_bytes).hexdigest()
    if actual_sha256 != manifest.fixture_sha256:
        raise ValueError(
            "offline fixture fingerprint mismatch: "
            f"expected {manifest.fixture_sha256}, got {actual_sha256}"
        )
    payload: object = json.loads(fixture_bytes)
    if not isinstance(payload, dict):
        raise ValueError("offline fixture must contain a JSON object")
    if payload.get("meta") is None or payload.get("transaction") is None:
        raise ValueError("offline fixture is missing transaction metadata")

    transaction = payload.get("transaction")
    signatures = (
        transaction.get("signatures") if isinstance(transaction, dict) else None
    )
    actual_signature = (
        signatures[0]
        if isinstance(signatures, list)
        and signatures
        and isinstance(signatures[0], str)
        else None
    )
    if actual_signature != manifest.signature:
        raise ValueError(
            "offline fixture signature mismatch: "
            f"expected {manifest.signature}, got {actual_signature}"
        )

    actual_slot = payload.get("slot")
    if actual_slot != manifest.slot:
        raise ValueError(
            "offline fixture slot mismatch: "
            f"expected {manifest.slot}, got {actual_slot}"
        )

    block_time = payload.get("blockTime")
    if not isinstance(block_time, int):
        raise ValueError("offline fixture blockTime must be an integer")
    actual_block_time_utc = (
        datetime.fromtimestamp(block_time, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    if actual_block_time_utc != manifest.block_time_utc:
        raise ValueError(
            "offline fixture block-time mismatch: "
            f"expected {manifest.block_time_utc}, got {actual_block_time_utc}"
        )
    return payload


def _target_instruction_match_count(
    payload: dict[str, Any],
    *,
    pool_id: str,
) -> int:
    """Count Raydium V4 instructions that explicitly reference the target pool."""

    message = (payload.get("transaction") or {}).get("message") or {}
    outer_instructions = (
        message.get("instructions") if isinstance(message, dict) else None
    )
    meta = payload.get("meta") or {}
    inner_groups = meta.get("innerInstructions") if isinstance(meta, dict) else None
    instructions: list[object] = list(
        outer_instructions if isinstance(outer_instructions, list) else []
    )
    for group in inner_groups if isinstance(inner_groups, list) else []:
        if not isinstance(group, dict):
            continue
        group_instructions = group.get("instructions")
        if isinstance(group_instructions, list):
            instructions.extend(group_instructions)

    matches = 0
    for instruction in instructions:
        if not isinstance(instruction, dict):
            continue
        if instruction.get("programId") != RAYDIUM_V4_PROGRAM_DEFAULT:
            continue
        accounts = instruction.get("accounts")
        if isinstance(accounts, list) and pool_id in accounts:
            matches += 1
    return matches


def _decode_swap(
    payload: dict[str, Any],
    *,
    context: FixturePoolContext,
) -> tuple[SwapTransaction, int]:
    """Decode the configured pool leg from the captured multi-leg transaction."""

    match_count = _target_instruction_match_count(payload, pool_id=context.pool_id)
    if match_count != 1:
        raise ValueError(
            "offline walkthrough requires exactly one target-pool instruction; "
            f"found {match_count}"
        )
    decoder = RaydiumV4SwapDecoder(
        pool_id=context.pool_id,
        base_mint=context.base_mint,
        quote_mint=context.quote_mint,
        base_decimals=context.base_decimals,
        quote_decimals=context.quote_decimals,
        base_vault=context.base_vault,
        quote_vault=context.quote_vault,
    )
    swap = decoder.parse_swap(payload)
    if swap is None:
        raise ValueError("bundled transaction did not decode into the expected swap")
    return swap, match_count


def _measured_window(swap: SwapTransaction) -> VolumeWindow:
    """Aggregate one priced swap with the production 15-second calculator."""

    calculator = VolumeCalculator(SimpleNamespace())
    calculator.process_swap(swap, swap.timestamp)
    state = calculator.pool_states.get(swap.pool_id)
    if state is None or state.current_15s_window is None:
        raise ValueError("priced swap did not produce a 15-second measurement window")
    return state.current_15s_window


def build_walkthrough_payload() -> dict[str, object]:
    """Build the deterministic, JSON-ready walkthrough result."""

    manifest = _load_manifest()
    payload = _load_fixture(manifest)
    swap, target_instruction_matches = _decode_swap(
        payload,
        context=manifest.pool_context,
    )
    pricing = prepare_direct_usd_swap(swap)
    window = _measured_window(swap)
    observed_measurement = serialize_observed_15s_window(window)

    return {
        "walkthrough": "helios_offline_measurement_v1",
        "fixture": {
            "manifest_path": MANIFEST_RELATIVE_PATH.as_posix(),
            "path": manifest.fixture_path.as_posix(),
            "sha256": manifest.fixture_sha256,
            "source": "neutral public-mainnet getTransaction capture",
            "rpc_method": manifest.rpc_method,
            "rpc_encoding": manifest.rpc_encoding,
            "capture_provider": manifest.capture_provider,
            "network_access": False,
            "database_access": False,
        },
        "scope": {
            "measurement_basis": "single_transaction_fixture",
            "window_coverage_complete": False,
            "zero_activity_inference": False,
            "proves": [
                "pool-specific decoding inside a multi-leg transaction",
                "vault-delta swap normalization",
                "direct-USD pricing with shared Helios logic",
                "placement of the included event into a UTC-aligned 15-second window",
            ],
            "does_not_prove": [
                "complete on-chain activity coverage for the displayed window",
                "zero activity in adjacent windows",
                "full private research-dataset reproduction",
                "all protocol and venue compatibility",
                "equivalence to the DB-backed dense_grid_15s_v1 artifact",
                "runtime window rotation or database persistence",
                "trading profitability",
            ],
        },
        "decoded_swap": {
            "signature": swap.signature,
            "slot": swap.slot,
            "timestamp": swap.timestamp.isoformat(),
            "pool_id": swap.pool_id,
            "instruction_index": swap.instruction_index,
            "inner_instruction_index": swap.inner_instruction_index,
            "index_source": swap.index_source,
            "target_pool_instruction_matches": target_instruction_matches,
            "direction": swap.direction.name,
            "input_token": swap.input_token,
            "output_token": swap.output_token,
            "input_amount_raw": swap.input_amount_raw,
            "output_amount_raw": swap.output_amount_raw,
            "input_amount_ui": format(swap.input_amount_ui, "f"),
            "output_amount_ui": format(swap.output_amount_ui, "f"),
            "fee_payer_account_key_0": swap.trader_wallet,
            "base_reserve_after_raw": swap.pool_coin_after,
            "quote_reserve_after_raw": swap.pool_pc_after,
            "reserve_source": swap.vault_source,
        },
        "pricing": {
            "direct_usd_volume": (
                format(swap.volume_usd, "f")
                if isinstance(swap.volume_usd, Decimal)
                else None
            ),
            "price_usd_per_base": (
                format(pricing.price, "f") if pricing.price is not None else None
            ),
            "price_source": pricing.source,
            "price_status": pricing.status,
            "quote_mint": swap.quote_mint,
            "direct_usd_assumption": "USD1 treated at par with USD",
        },
        "fixture_derived_measurement_15s": observed_measurement,
    }


def main() -> int:
    """Print the walkthrough result and return a process exit code."""

    print(json.dumps(build_walkthrough_payload(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
