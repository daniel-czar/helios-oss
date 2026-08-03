# helios/collectors/token_age_verifier.py
"""Token age verifier for determining token freshness.

This module verifies token age by checking the first mint transaction to
classify tokens as FRESH or OLD, supporting established pool detection.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from helios.database.pipeline import PipelineDataAccess
from helios.domain.pool_roles import (
    PoolRoleResolutionError,
    resolve_tradable_pool_role,
)
from helios.monitoring.metrics_token_age import (
    token_age_verification_duration,
    token_age_classification,
    token_age_cap_hits,
    token_age_blocktime_source,
    token_age_resolved_risk_diff,
)
from helios.providers.rpc_client import RpcClient
from helios.utils.circuit_breaker import AsyncCircuitBreaker
import logging

logger = logging.getLogger(__name__)


def _metrics_best_effort(action: object) -> None:
    """Run a metrics side-effect without letting failures alter behaviour."""
    try:
        action()  # type: ignore[operator]
    except Exception:
        pass


_TOKEN_AGE_RETRY_KEY_PREFIX = "tar:"


def _token_age_retry_key(mint: str) -> str:
    """Compact deterministic ``pipeline_state`` key for the token-age retry TTL gate.

    Solana mints are base58-encoded 32-byte addresses (typically 43–44 chars). The
    prior ``token_age_retry:<mint>`` scheme yielded keys up to ~60 chars, which
    overflowed ``pipeline_state.key`` (``varchar(50)``) and caused every retry write
    to raise ``QueryError``. This helper hashes the mint with SHA-256 and uses the
    first 16 hex chars (64 bits), producing a 20-char key with a birthday-collision
    bound around 4.3e9 mints — far beyond the realistic Solana mint universe.

    The retry gate is best-effort backoff, not a correctness invariant; a
    hash-based key preserves per-mint TTL semantics while fitting the schema.
    """

    digest = hashlib.sha256(mint.encode("utf-8")).hexdigest()[:16]
    return f"{_TOKEN_AGE_RETRY_KEY_PREFIX}{digest}"


class TokenAge(Enum):
    FRESH = "FRESH"
    OLD = "OLD"
    UNKNOWN = "UNKNOWN"
    FRESH_UNVERIFIED = "FRESH_UNVERIFIED"
    SUSPICIOUS = "SUSPICIOUS"


@dataclass
class TokenAgeResult:
    classification: TokenAge
    first_mint_time: Optional[int] = None
    first_mint_tx: Optional[str] = None


class TokenAgeVerifier:
    """
    Verifies token age using Helius getTransactionsForAddress with paginationToken.
    Implements: deduplication, TTL gating, cap-hit heuristic, suspicious detection,
    and robust blockTime fallback.
    """

    def __init__(self, rpc: RpcClient, pipeline: PipelineDataAccess, config: Any):
        self.rpc = rpc
        self.pipeline = pipeline
        self.cfg = config
        self._pending: Dict[str, asyncio.Future[TokenAgeResult]] = {}
        self._sem = asyncio.Semaphore(
            int(getattr(self.cfg, "TOKEN_AGE_MAX_CONCURRENT_REQUESTS", 50))
        )
        self._cb = AsyncCircuitBreaker(
            name="helius_token_age", failure_threshold=5, recovery_timeout=60
        )
        self._slot_time_cache: Dict[int, int] = {}

    # ------------- Public -------------
    async def verify_age_for_pool(self, pool) -> TokenAgeResult:
        """Entry: given a pool-like object, verify the configured risky-token age.

        Two-phase recommended integration uses this in background.
        """
        target_mint = self._get_age_target_mint(pool)
        if not target_mint:
            return TokenAgeResult(TokenAge.UNKNOWN)

        # Cache-first
        cached = self.pipeline.get_cached_token_age(target_mint)
        if cached is not None:
            res = self._classify_from_epoch(cached)
            if res.classification == TokenAge.FRESH:
                ttl = self._compute_remaining_fresh_ttl(int(cached))
                await self._schedule_retry(target_mint, ttl)
            return res

        # TTL gating
        if not await self._should_attempt_age(target_mint):
            return TokenAgeResult(TokenAge.UNKNOWN)

        # Dedup by mint
        if target_mint in self._pending:
            return await self._pending[target_mint]

        fut: asyncio.Future[TokenAgeResult] = asyncio.get_running_loop().create_future()
        self._pending[target_mint] = fut
        try:
            async with self._sem:
                _t0 = time.monotonic()
                result = await self._do_verify(target_mint, pool)
                _metrics_best_effort(
                    lambda: token_age_verification_duration.observe(
                        time.monotonic() - _t0
                    )
                )
            # persist first mint if present
            if result.first_mint_time:
                self.pipeline.update_token_first_mint(
                    target_mint, int(result.first_mint_time), result.first_mint_tx
                )
                # schedule TTL for FRESH until threshold crossing (bounded by configured TTL)
                if result.classification == TokenAge.FRESH:
                    ttl = self._compute_remaining_fresh_ttl(int(result.first_mint_time))
                    await self._schedule_retry(target_mint, ttl)
            else:
                # schedule TTL for unknown-ish classes
                if result.classification == TokenAge.FRESH_UNVERIFIED:
                    await self._schedule_retry(
                        target_mint,
                        int(
                            getattr(
                                self.cfg, "TOKEN_AGE_TTL_FRESH_UNVERIFIED_SECONDS", 900
                            )
                        ),
                    )
                elif result.classification == TokenAge.UNKNOWN:
                    await self._schedule_retry(
                        target_mint,
                        int(getattr(self.cfg, "TOKEN_AGE_TTL_UNKNOWN_SECONDS", 3600)),
                    )

            # FRESH_UNVERIFIED may age out during TTL window → OLD
            if result.classification == TokenAge.FRESH_UNVERIFIED:
                try:
                    from datetime import datetime, timezone

                    pool_time = getattr(pool, "open_time", None) or getattr(
                        pool, "discovered_at", None
                    )
                    if pool_time and isinstance(pool_time, datetime):
                        age_seconds = (
                            datetime.now(timezone.utc) - pool_time
                        ).total_seconds()
                        if age_seconds > (
                            int(getattr(self.cfg, "TOKEN_AGE_THRESHOLD_DAYS", 7))
                            * 86400
                        ):
                            result = TokenAgeResult(TokenAge.OLD)
                except Exception:
                    pass

            _metrics_best_effort(
                lambda: token_age_classification.labels(
                    classification=result.classification.value
                ).inc()
            )
            fut.set_result(result)
            return result
        except Exception as e:
            try:
                logger.error(f"Failed to verify age for mint {target_mint}: {e}")
            except Exception:
                pass
            if not fut.done():
                fut.set_exception(e)
            raise
        finally:
            self._pending.pop(target_mint, None)

    def _get_age_target_mint(self, pool: object) -> str | None:
        """Return the mint whose age should govern the pool."""

        parser_base_mint = getattr(pool, "base_mint", None)
        if not getattr(self.cfg, "TOKEN_AGE_USE_RESOLVED_RISK_MINT", False):
            return parser_base_mint

        token1_mint = getattr(pool, "token1_address", None) or parser_base_mint
        token2_mint = getattr(pool, "token2_address", None) or getattr(
            pool, "quote_mint", None
        )
        if not token1_mint or not token2_mint:
            raise PoolRoleResolutionError(
                "Resolved risky-token age verification requires both raw pair mints."
            )

        role = resolve_tradable_pool_role(
            str(token1_mint),
            str(token2_mint),
            quote_mints=getattr(self.cfg, "QUOTE_TOKEN_ADDRESSES", ()),
            is_reference_pool=bool(getattr(pool, "is_reference_pool", False)),
            pair_role_version=getattr(pool, "pair_role_version", None),
            main_token_mint=getattr(pool, "main_token_mint", None),
            settlement_mint=getattr(pool, "settlement_mint", None),
            main_token_side=getattr(pool, "main_token_side", None),
            settlement_side=getattr(pool, "settlement_side", None),
            parser_base_mint=parser_base_mint,
            parser_quote_mint=getattr(pool, "quote_mint", None),
        )
        if role.differs_from_parser_base:
            _metrics_best_effort(token_age_resolved_risk_diff.inc)
        return role.main_token_mint

    # ------------- Internals -------------
    def _classify_from_epoch(self, epoch: int) -> TokenAgeResult:
        age_days = (time.time() - int(epoch)) / 86400.0
        threshold = int(getattr(self.cfg, "TOKEN_AGE_THRESHOLD_DAYS", 7))
        if age_days < threshold:
            return TokenAgeResult(TokenAge.FRESH, first_mint_time=int(epoch))
        return TokenAgeResult(TokenAge.OLD, first_mint_time=int(epoch))

    async def _should_attempt_age(self, mint: str) -> bool:
        key = _token_age_retry_key(mint)
        try:
            v = self.pipeline.get_pipeline_state_value(key)
        except Exception:
            v = None
        if not v:
            return True
        from datetime import datetime, timezone

        try:
            return datetime.fromisoformat(v) <= datetime.now(timezone.utc)
        except Exception:
            return True

    async def _schedule_retry(self, mint: str, ttl_seconds: int):
        key = _token_age_retry_key(mint)
        from datetime import datetime, timedelta, timezone

        ts = datetime.now(timezone.utc) + timedelta(seconds=int(ttl_seconds))
        self.pipeline.set_pipeline_state_value(key, ts.isoformat())

    async def _do_verify(self, mint: str, pool) -> TokenAgeResult:
        max_pages = int(getattr(self.cfg, "MAX_TOKEN_AGE_FETCH_PAGES", 2))
        suspicious_pos = int(
            getattr(self.cfg, "TOKEN_AGE_SUSPICIOUS_MINT_POSITION", 50)
        )
        threshold_days = int(getattr(self.cfg, "TOKEN_AGE_THRESHOLD_DAYS", 7))

        pagination_token: Optional[str] = None
        tx_count = 0
        last_tx_time: Optional[int] = None
        found_first: Optional[Tuple[int, Optional[str]]] = None  # (epoch, signature)

        for page_idx in range(max_pages):
            page = await self._get_page_with_cb(mint, pagination_token)
            data = (page or {}).get("data") or []
            # scan transactions
            for tx in data:
                epoch, sig = self._extract_epoch_and_sig(tx)
                if epoch is not None:
                    last_tx_time = epoch
                tx_count += 1
                if self._has_mint_to(tx, mint):
                    block_time = await self._get_block_time_with_robust_fallback(tx)
                    if block_time is not None:
                        found_first = (block_time, sig)
                        break
            if found_first:
                break
            # next page
            pagination_token = (page or {}).get("paginationToken")
            if not pagination_token:
                break
            if page_idx + 1 >= max_pages:
                _metrics_best_effort(token_age_cap_hits.inc)

        # Decide classification
        if found_first and found_first[0]:
            # suspicious if deep into sequence
            # TODO(pump.fun): Bonding-curve launches (e.g., pump.fun) may present
            # non-standard mint/mintTo ordering. Investigate whether late-position
            # mintTo should still be considered suspicious for such tokens and
            # consider provider-specific handling or relaxed thresholds.
            if tx_count > suspicious_pos:
                try:
                    logger.warning(
                        f"Suspicious token {mint}: mintTo at position {tx_count}, signature={found_first[1]}, pages_scanned={page_idx + 1}"
                    )
                except Exception:
                    pass
                return TokenAgeResult(
                    TokenAge.SUSPICIOUS,
                    first_mint_time=found_first[0],
                    first_mint_tx=found_first[1],
                )
            # warn if later than expected; still classify FRESH/OLD by time
            return self._classify_from_epoch(found_first[0])

        if tx_count >= (max_pages * 100) and last_tx_time is not None:
            # cap hit; if last is still young, call it FRESH_UNVERIFIED
            age_days = (time.time() - last_tx_time) / 86400.0
            if age_days < threshold_days:
                return TokenAgeResult(TokenAge.FRESH_UNVERIFIED)

        # No mintTo found; if there was activity, treat as suspicious, else unknown
        # TODO(pump.fun): Some bonding-curve flows may not emit a canonical mintTo
        # in the scanned window. Validate behaviour for pump.fun tokens to avoid
        # over-flagging as suspicious; consider expanding window or alternate cues.
        if tx_count > 0:
            try:
                logger.warning(
                    f"Suspicious token {mint}: scanned {tx_count} tx without mintTo across {page_idx + 1} page(s)"
                )
            except Exception:
                pass
            return TokenAgeResult(TokenAge.SUSPICIOUS)
        return TokenAgeResult(TokenAge.UNKNOWN)

    async def _get_page(
        self, mint: str, pagination_token: Optional[str]
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "transactionDetails": "full",
            "encoding": "jsonParsed",
            "sortOrder": "asc",
            "limit": 100,
            "maxSupportedTransactionVersion": 0,
        }
        if pagination_token:
            params["paginationToken"] = pagination_token
        res = await self.rpc.call("getTransactionsForAddress", [mint, params])
        # Some RpcClient versions return dict without 'result' envelope
        if isinstance(res, dict):
            result = res.get("result")
            if isinstance(result, dict):
                return result
            return res
        return {}

    async def _get_page_with_cb(
        self, mint: str, pagination_token: Optional[str]
    ) -> Dict[str, Any]:
        async def _call():
            return await self._get_page(mint, pagination_token)

        return await self._cb.call(_call)

    def _extract_epoch_and_sig(
        self, tx: Dict[str, Any]
    ) -> Tuple[Optional[int], Optional[str]]:
        sig = None
        try:
            sig = tx.get("transaction", {}).get("signatures", [None])[0]
        except Exception:
            sig = None
        bt = tx.get("blockTime")
        if bt is None:
            bt = (tx.get("meta") or {}).get("blockTime")
        return bt, sig

    def _has_mint_to(self, tx: Dict[str, Any], mint: str) -> bool:
        # top-level instructions
        try:
            for i in (
                tx.get("transaction", {}).get("message", {}).get("instructions", [])
                or []
            ):
                if self._is_mint_to(i, mint):
                    return True
        except Exception:
            pass
        # inner instructions
        try:
            for inner in (tx.get("meta") or {}).get("innerInstructions", []) or []:
                for ii in inner.get("instructions", []) or []:
                    if self._is_mint_to(ii, mint):
                        return True
        except Exception:
            pass
        return False

    def _is_mint_to(self, instr: Dict[str, Any], mint: str) -> bool:
        parsed = instr.get("parsed") or {}
        typ = parsed.get("type")
        if typ not in ("mintTo", "mintToChecked"):
            return False
        info = parsed.get("info") or {}
        return info.get("mint") == mint

    async def _get_block_time_with_robust_fallback(
        self, tx: Dict[str, Any]
    ) -> Optional[int]:
        bt = tx.get("blockTime") or (tx.get("meta") or {}).get("blockTime")
        if bt is not None:
            _metrics_best_effort(
                lambda: token_age_blocktime_source.labels(source="direct").inc()
            )
            return int(bt)
        slot = tx.get("slot")
        if slot is None:
            return None
        # cached slot time
        try:
            islot = int(slot)
            if islot in self._slot_time_cache:
                return self._slot_time_cache[islot]
        except Exception:
            pass
        # Retry getBlockTime for recent slots
        for attempt in range(3):
            try:
                bt = await self.rpc.call("getBlockTime", [slot])
                if bt is not None:
                    _metrics_best_effort(
                        lambda: token_age_blocktime_source.labels(source="retry").inc()
                    )
                    val = int(bt)
                    try:
                        self._slot_time_cache[int(slot)] = val
                        if len(self._slot_time_cache) > 10000:
                            for k in list(sorted(self._slot_time_cache.keys())[:5000]):
                                self._slot_time_cache.pop(k, None)
                    except Exception:
                        pass
                    return val
            except Exception:
                pass
            if attempt < 2:
                await asyncio.sleep(2**attempt)
        # Estimation using ~400ms per slot
        try:
            current_slot = await self.rpc.call("getSlot", [])
            if current_slot and isinstance(current_slot, int):
                slots_ago = int(current_slot) - int(slot)
                _metrics_best_effort(
                    lambda: token_age_blocktime_source.labels(source="estimate").inc()
                )
                return int(time.time() - (slots_ago * 0.4))
        except Exception:
            pass
        return None

    def _compute_remaining_fresh_ttl(self, first_mint_epoch: int) -> int:
        threshold_days = int(getattr(self.cfg, "TOKEN_AGE_THRESHOLD_DAYS", 7))
        age_days = max(0.0, (time.time() - int(first_mint_epoch)) / 86400.0)
        remaining = max(0.0, (threshold_days - age_days) * 86400.0)
        cap = int(getattr(self.cfg, "TOKEN_AGE_TTL_FRESH_SECONDS", 7 * 86400))
        return int(min(cap, remaining)) or 0
