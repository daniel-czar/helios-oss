# helios/database/pipeline.py
"""Pipeline Service data access layer.

Handles all database operations for the data collection pipeline.
"""

import hashlib
import json
import re
from datetime import datetime, timezone, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple
from enum import Enum
import psycopg2.extras
import logging

from helios.database.core import DbCore
from helios.database.exceptions import QueryError
from helios.database.sources import DataSource, WriteContext
from helios.scam_gate.predicates import get_main_token_buy_output_token

if TYPE_CHECKING:
    from helios.scam_gate.predicates import ScamGateDetection

logger = logging.getLogger(__name__)


class PoolStatusUpdateCondition(str, Enum):
    """
    Whitelisted, static conditions for guarded updates. Dynamic SQL fragments are forbidden.
    """

    NONE = "none"
    POTENTIALLY_ESTABLISHED_TRUE = "potentially_established_true"


class ConflictPolicy(str, Enum):
    """
    Policy for handling unique constraint conflicts on time-series data.
    """

    FIRST_WINS = "first"  # ON CONFLICT DO NOTHING (Default)
    LATEST_WINS = "latest"  # ON CONFLICT DO UPDATE
    SOURCE_PRECEDENCE = (
        "precedence"  # Complex precedence rules (RPC > Backfill > Legacy)
    )


class PipelineDataAccess:
    """Data access layer for Pipeline Service operations."""

    def __init__(
        self,
        core: DbCore,
        default_source: DataSource = DataSource.RPC_LIVE,
        *,
        enable_write_meta: bool = False,
    ):
        """
        Initialize with a shared DbCore instance and a default data source.

        Args:
            core: The shared DbCore instance that owns the connection pool
            default_source: The default provenance for writes if no context is provided.
        """
        self.core = core
        self._default_ctx = WriteContext(source=default_source)
        self.logger = logging.getLogger(f"{self.__class__.__name__}")
        # Optional metrics adapter (may be set by DatabaseHandler via core)
        try:
            self.metrics = getattr(self.core, "_metrics", None)
        except Exception:
            self.metrics = None
        # Feature flag for side-meta provenance writes (volume/swaps)
        self._enable_write_meta: bool = bool(enable_write_meta)

    # ========== Token Operations ==========

    def _calculate_static_hash(self, token_data: Dict[str, Any]) -> str:
        """
        Helper to calculate the static hash used for change-detection.

        Normalises empty-string metadata_uri to None so that "" and NULL
        hash the same, preventing noisy updates when the API oscillates
        between the two representations.
        """
        metadata_uri_for_hash = token_data.get("metadata_uri")
        if metadata_uri_for_hash == "":
            metadata_uri_for_hash = None

        static_fields = {
            "name": token_data.get("name"),
            "symbol": token_data.get("symbol"),
            "decimals": token_data.get("decimals"),
            "icon": token_data.get("icon"),
            "creator": token_data.get("creator"),
            "create_tx": token_data.get("create_tx") or "",
            "create_time": (
                str(token_data.get("create_time"))
                if token_data.get("create_time")
                else ""
            ),
            "metadata_uri": metadata_uri_for_hash,
        }
        return hashlib.sha256(
            json.dumps(static_fields, sort_keys=True).encode()
        ).hexdigest()

    def store_token(self, token_data: Dict[str, Any]) -> bool:
        """
        Stores static token metadata in the 'tokens' table.
        """
        static_hash = self._calculate_static_hash(token_data)

        sql = """
            INSERT INTO tokens (
                address, name, name_is_truncated, symbol, symbol_is_truncated,
                decimals, creator,
                first_mint_tx, first_mint_time, icon, metadata,
                metadata_uri, mint_authority, freeze_authority,
                supply, static_hash,
                created_at, updated_at
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s,
                CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            )
            ON CONFLICT (address) DO UPDATE SET
                name                = EXCLUDED.name,
                name_is_truncated   = EXCLUDED.name_is_truncated,
                symbol              = EXCLUDED.symbol,
                symbol_is_truncated = EXCLUDED.symbol_is_truncated,
                icon                = EXCLUDED.icon,
                metadata            = EXCLUDED.metadata,
                metadata_uri        = EXCLUDED.metadata_uri,
                mint_authority      = EXCLUDED.mint_authority,
                freeze_authority    = EXCLUDED.freeze_authority,
                supply              = EXCLUDED.supply,
                static_hash         = EXCLUDED.static_hash,
                updated_at          = CURRENT_TIMESTAMP
        """

        metadata_param = token_data.get("metadata")
        if isinstance(metadata_param, dict):
            metadata_param = psycopg2.extras.Json(metadata_param)

        params = (
            token_data.get("address"),
            token_data.get("name"),
            token_data.get("name_is_truncated", False),
            token_data.get("symbol"),
            token_data.get("symbol_is_truncated", False),
            token_data.get("decimals"),
            token_data.get("creator"),
            token_data.get("first_mint_tx"),
            token_data.get("first_mint_time"),
            token_data.get("icon"),
            metadata_param,
            token_data.get("metadata_uri"),
            token_data.get("mint_authority"),
            token_data.get("freeze_authority"),
            token_data.get("supply"),
            static_hash,
        )
        try:
            self.core._execute_query(sql, params)
            try:
                logger.debug(f"Stored/Updated token: {token_data.get('address')}")
            except Exception:
                pass
            return True
        except QueryError as e:
            try:
                logger.error(f"Failed to store token {token_data.get('address')}: {e}")
            except Exception:
                pass
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error storing token {token_data.get('address')}: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(
                f"Unexpected error storing token {token_data.get('address')}: {e}"
            ) from e

    def store_token_stub(self, address: str) -> bool:
        """
        Inserts a placeholder row into `tokens` so that foreign-key checks succeed.
        """
        sql = """
            INSERT INTO tokens (address, created_at, updated_at)
            VALUES (%s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT (address) DO NOTHING
        """
        try:
            self.core._execute_query(sql, (address,))
            try:
                logger.debug(f"Stored token stub for {address}")
            except Exception:
                pass
            return True
        except QueryError:
            raise

    def store_token_stubs_bulk(
        self, addresses: List[str], batch_size: int = 50
    ) -> bool:
        """
        Try batched INSERT ... ON CONFLICT DO NOTHING.
        """
        if not addresses:
            return True

        created_at = datetime.now(timezone.utc)
        tuples = [(addr, created_at, created_at) for addr in addresses]

        sql = """
            INSERT INTO tokens (address, created_at, updated_at)
            VALUES %s
            ON CONFLICT (address) DO NOTHING
        """

        conn = None
        try:
            conn = self.core._get_connection()
            with conn.cursor() as cur:
                psycopg2.extras.execute_values(cur, sql, tuples, page_size=batch_size)
                conn.commit()
            try:
                logger.info(f"Bulk inserted {len(addresses)} token stubs")
            except Exception:
                pass
            return True
        except Exception as bulk_err:
            try:
                logger.warning(
                    f"Bulk token-stub insert failed ({bulk_err}); falling back to single inserts"
                )
            except Exception:
                pass

            failed = []
            for addr in addresses:
                try:
                    self.store_token_stub(addr)
                except Exception as ind_err:
                    failed.append(addr)
                    try:
                        logger.error(
                            f"Fallback token-stub insert failed for {addr} ({ind_err})"
                        )
                    except Exception:
                        pass

            try:
                if failed:
                    logger.warning(
                        f"METRIC token_stub_bulk_fallback value=1 failed={len(failed)}"
                    )
                else:
                    logger.info(
                        f"Fallback path succeeded for all {len(addresses)} token stubs"
                    )
            except Exception:
                pass
            return len(failed) == 0
        finally:
            if conn:
                self.core._release_connection(conn)

    # TODO: ORPHANED FUNCTION - No callers found, BATCH_SIZE_AUTHORITY_EVENTS config removed
    # Consider removing this function and the token_authority_events table (0 records)
    def store_tokens_bulk(self, token_data_list: List[Dict[str, Any]]) -> int:
        """
        Bulk store/update tokens with change detection and authority event tracking.
        """
        if not token_data_list:
            return 0

        values_list = []
        for token_data in token_data_list:
            static_hash = self._calculate_static_hash(token_data)
            metadata_serialised = None
            if isinstance(token_data.get("metadata"), dict):
                metadata_serialised = psycopg2.extras.Json(token_data.get("metadata"))

            values_list.append(
                (
                    token_data["address"],
                    token_data.get("name"),
                    token_data.get("name_is_truncated", False),
                    token_data.get("symbol"),
                    token_data.get("symbol_is_truncated", False),
                    token_data.get("icon"),
                    token_data.get("decimals"),
                    token_data.get("creator"),
                    token_data.get("first_mint_tx"),
                    token_data.get("first_mint_time"),
                    token_data.get("create_tx"),
                    token_data.get("create_time"),
                    metadata_serialised,
                    token_data.get("metadata_uri"),
                    token_data.get("mint_authority"),
                    token_data.get("freeze_authority"),
                    token_data.get("supply"),
                    static_hash,
                )
            )

        query = """
            INSERT INTO tokens (
                address, name, name_is_truncated, symbol, symbol_is_truncated,
                icon, decimals, creator,
                first_mint_tx, first_mint_time, create_tx, create_time,
                metadata, metadata_uri, mint_authority, freeze_authority,
                supply, static_hash 
            )
            VALUES %s
            ON CONFLICT (address) DO UPDATE SET
                name                = EXCLUDED.name,
                name_is_truncated   = EXCLUDED.name_is_truncated,
                symbol              = EXCLUDED.symbol,
                symbol_is_truncated = EXCLUDED.symbol_is_truncated,
                icon                = EXCLUDED.icon,
                decimals            = EXCLUDED.decimals,
                creator             = EXCLUDED.creator,
                create_tx           = EXCLUDED.create_tx,
                create_time         = EXCLUDED.create_time,
                metadata            = EXCLUDED.metadata,
                metadata_uri        = EXCLUDED.metadata_uri,
                mint_authority      = EXCLUDED.mint_authority,
                freeze_authority    = EXCLUDED.freeze_authority,
                supply              = EXCLUDED.supply,
                static_hash         = EXCLUDED.static_hash,
                updated_at          = CURRENT_TIMESTAMP
            WHERE tokens.static_hash IS DISTINCT FROM EXCLUDED.static_hash
               OR tokens.mint_authority IS DISTINCT FROM EXCLUDED.mint_authority
               OR tokens.freeze_authority IS DISTINCT FROM EXCLUDED.freeze_authority
               OR tokens.name_is_truncated IS DISTINCT FROM EXCLUDED.name_is_truncated
               OR tokens.symbol_is_truncated IS DISTINCT FROM EXCLUDED.symbol_is_truncated
            RETURNING 
                address, 
                tokens.mint_authority AS old_mint_authority, 
                mint_authority AS new_mint_authority,
                tokens.freeze_authority AS old_freeze_authority,
                freeze_authority AS new_freeze_authority,
                (xmax = 0) AS inserted,
                CURRENT_TIMESTAMP AS current_run_timestamp;
        """

        upsert_results = self.core._execute_bulk_upsert_with_results(
            query, values_list, use_dict_cursor=True
        )

        authority_events_to_store: List[Tuple] = []
        if upsert_results:
            for row_dict in upsert_results:
                if not row_dict["inserted"]:
                    event_ts = row_dict["current_run_timestamp"]
                    token_address = row_dict["address"]

                    old_mint_auth = row_dict["old_mint_authority"]
                    new_mint_auth = row_dict["new_mint_authority"]
                    old_freeze_auth = row_dict["old_freeze_authority"]
                    new_freeze_auth = row_dict["new_freeze_authority"]

                    if old_mint_auth != new_mint_auth and (
                        old_mint_auth is not None or new_mint_auth is not None
                    ):
                        authority_events_to_store.append(
                            (
                                token_address,
                                "MINT_AUTHORITY_UPDATE",
                                old_mint_auth,
                                new_mint_auth,
                                None,
                                event_ts,
                            )
                        )

                    if old_freeze_auth != new_freeze_auth and (
                        old_freeze_auth is not None or new_freeze_auth is not None
                    ):
                        authority_events_to_store.append(
                            (
                                token_address,
                                "FREEZE_AUTHORITY_UPDATE",
                                old_freeze_auth,
                                new_freeze_auth,
                                None,
                                event_ts,
                            )
                        )

        if authority_events_to_store:
            self.store_authority_events_bulk(authority_events_to_store)

        return len(upsert_results)

    # TODO: ORPHANED FUNCTION - Only called by store_tokens_bulk which is also orphaned
    # Consider removing this function and the token_authority_events table (0 records)
    def store_authority_events_bulk(self, events_data: List[Tuple]):
        """
        Bulk stores token authority change events.
        """
        if not events_data:
            return

        sql = """
            INSERT INTO token_authority_events 
            (token_address, event_type, old_value, new_value, source_transaction_hash, event_timestamp)
            VALUES %s 
            ON CONFLICT (token_address, event_type, event_timestamp) DO NOTHING
        """
        try:
            self.core._execute_bulk_insert_optimized(
                query_template=sql,
                data_list=events_data,
                operation_name="token_authority_events",
                batch_size=self.core.batch_size_authority_events,
            )
            try:
                logger.info(
                    f"Attempted to store {len(events_data)} token authority events (duplicates ignored)."
                )
            except Exception:
                pass
        except QueryError as e:
            try:
                logger.error(f"Failed to store token authority events bulk: {e}")
            except Exception:
                pass
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error storing token authority events bulk: {e}",
                    exc_info=True,
                )
            except Exception:
                pass

    def get_token_decimals_batch(self, addresses: List[str]) -> Dict[str, int]:
        """Return a mapping of mint address -> decimals for the given addresses."""
        if not addresses:
            return {}
        uniq = list(dict.fromkeys([a for a in addresses if a]))
        try:
            rows = self.core._execute_query(
                "SELECT address, decimals FROM tokens WHERE address = ANY(%s)",
                (uniq,),
                fetch="all",
            )
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Unexpected error reading token decimals batch: {e}", exc_info=True
            )
            return {}
        out: Dict[str, int] = {}
        for r in rows or []:
            addr = r.get("address")
            if not addr:
                continue
            try:
                dec = int(r.get("decimals") or 0)
            except Exception:
                dec = 0
            out[addr] = dec
        return out

    def get_token_supply(self, mint_address: str) -> Optional[str]:
        """
        Get the supply for a single token by mint address.

        Args:
            mint_address: The token mint address to look up.

        Returns:
            The supply as a string (numeric), or None if not found.
        """
        if not mint_address:
            return None
        try:
            row = self.core._execute_query(
                "SELECT supply FROM tokens WHERE address = %s",
                (mint_address,),
                fetch="one",
            )
            if row and row.get("supply"):
                return row["supply"]
            return None
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Failed to get token supply for {mint_address}: {e}", exc_info=True
            )
            return None

    def is_creator_blacklisted(
        self, wallet_address: str, blacklist_version: str
    ) -> bool:
        """Return whether the creator wallet is blacklisted for the active version."""
        if not wallet_address or not blacklist_version:
            return False
        try:
            row = self.core._execute_query(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM scam_blacklist
                    WHERE wallet_address = %s
                      AND blacklist_version = %s
                ) AS is_blacklisted
                """,
                (wallet_address, blacklist_version),
                fetch="one",
            )
            return bool(row.get("is_blacklisted")) if row else False
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Failed to check blacklist membership for {wallet_address}: {e}",
                exc_info=True,
            )
            return False

    def get_same_slot_window_buys(
        self,
        pool_id: str,
        discovery_slot: int,
        window_slots: int,
        main_token_side: str | None,
    ) -> List[Dict[str, Any]]:
        """Return buy-side swaps in the shared same-slot discovery window."""
        output_token = get_main_token_buy_output_token(main_token_side)
        if (
            not pool_id
            or discovery_slot < 0
            or window_slots < 0
            or output_token is None
        ):
            return []
        try:
            rows = self.core._execute_query(
                """
                SELECT trader_wallet, volume_usd
                FROM swap_transactions
                WHERE pool_id = %s
                  AND output_token = %s
                  AND slot BETWEEN %s AND %s
                  AND volume_usd IS NOT NULL
                ORDER BY volume_usd DESC NULLS LAST, trader_wallet ASC NULLS LAST
                """,
                (
                    pool_id,
                    output_token,
                    discovery_slot,
                    discovery_slot + window_slots,
                ),
                fetch="all",
            )
            return rows or []
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Failed to fetch same-slot buys for {pool_id}: {e}", exc_info=True
            )
            return []

    def upsert_pool_label_detections(
        self, pool_id: str, detections: Sequence["ScamGateDetection"]
    ) -> bool:
        """Upsert positive-detection scam labels into the normalized evidence table."""
        if not detections:
            return True

        values = [
            (
                pool_id,
                detection.label_type,
                (psycopg2.extras.Json(detection.meta) if detection.meta else None),
            )
            for detection in detections
        ]

        query = """
            INSERT INTO pool_labels (pool_id, label_type, meta)
            VALUES %s
            ON CONFLICT (pool_id, label_type) DO UPDATE SET
                detected_at = NOW(),
                meta = EXCLUDED.meta
        """

        try:
            return bool(
                self.core._execute_bulk_insert_optimized(
                    query,
                    values,
                    operation_name="pool_labels",
                    batch_size=50,
                )
            )
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Failed to upsert scam pool labels for {pool_id}: {e}",
                exc_info=True,
            )
            return False

    def update_token_decimals_bulk(self, updates: List[Tuple[str, int]]) -> int:
        """Persist decimals for tokens where current value is NULL or <= 0."""
        if not updates:
            return 0
        sanitized: List[Tuple[str, int]] = []
        for addr, dec in updates:
            if not addr:
                continue
            try:
                idec = int(dec)
            except Exception:
                continue
            if 1 <= idec <= 24:
                sanitized.append((addr, idec))
        if not sanitized:
            return 0

        query = """
            INSERT INTO tokens (address, decimals)
            VALUES %s
            ON CONFLICT (address) DO UPDATE
            SET decimals = EXCLUDED.decimals,
                updated_at = NOW()
            WHERE tokens.decimals IS NULL OR tokens.decimals <= 0
            RETURNING address
            """
        try:
            results = self.core._execute_bulk_upsert_with_results(
                query, sanitized, use_dict_cursor=True
            )
            return len(results or [])
        except QueryError:
            raise
        except Exception as e:
            logger.error(f"Failed to update token decimals in bulk: {e}", exc_info=True)
            return 0

    def update_token_decimals_and_supply_bulk(
        self,
        updates: List[Tuple[str, int, str]],  # (address, decimals, supply)
    ) -> int:
        """Persist decimals AND supply for tokens where current values are missing."""
        if not updates:
            return 0

        sanitized: List[Tuple[str, int, str]] = []
        for addr, dec, supply in updates:
            if not addr:
                continue
            try:
                idec = int(dec)
                # Validate supply is numeric string
                if supply and supply != "0":
                    _ = int(supply)  # Just validate, store as string
            except Exception:
                continue
            if 1 <= idec <= 24:
                sanitized.append((addr, idec, supply or "0"))

        if not sanitized:
            return 0

        query = """
            INSERT INTO tokens (address, decimals, supply)
            VALUES %s
            ON CONFLICT (address) DO UPDATE
            SET decimals = EXCLUDED.decimals,
                supply = EXCLUDED.supply,
                updated_at = NOW()
            WHERE tokens.decimals IS NULL 
               OR tokens.decimals <= 0
               OR tokens.supply IS NULL 
               OR tokens.supply = '0'
            RETURNING address
        """
        try:
            results = self.core._execute_bulk_upsert_with_results(
                query, sanitized, use_dict_cursor=True
            )
            return len(results or [])
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Failed to update token decimals and supply in bulk: {e}",
                exc_info=True,
            )
            return 0

    def check_missing_tokens(self, addresses: List[str]) -> List[str]:
        """Returns token addresses that don't exist in tokens table."""
        if not addresses:
            return []

        query = "SELECT address FROM tokens WHERE address = ANY(%s)"
        result = self.core._execute_query(query, (addresses,), fetch="all")
        existing_set = {row["address"] for row in result}
        return [addr for addr in addresses if addr not in existing_set]

    # TODO: ORPHANED FUNCTION - No callers found, BATCH_SIZE_TOKEN_TIMESERIES config removed
    # Write functionality disabled (ENABLE_TOKEN_TIMESERIES_WRITE removed)
    # Table has stale data (last update Sep 2025) but keep table as ENABLE_TOKEN_TIMESERIES_READ still used
    def store_token_timeseries_batch(
        self, timeseries_data_list: List[Dict[str, Any]]
    ) -> bool:
        """
        Phase 5 Optimized: Stores a batch of time-based token metrics in 'token_timeseries'.
        """
        if not timeseries_data_list:
            logger.debug("No token timeseries data to store.")
            return True

        created_at = datetime.now(timezone.utc)
        sql = """
            INSERT INTO token_timeseries (token_address, timestamp, price, holder_count, volume_24h, market_cap, price_change_24h, supply, created_at)
            VALUES %s
            ON CONFLICT (token_address, timestamp) DO NOTHING
        """
        batch_params = []
        for data in timeseries_data_list:
            batch_params.append(
                (
                    data.get("token_address"),
                    data.get("timestamp"),
                    data.get("price"),
                    data.get("holder_count"),
                    data.get("volume_24h"),
                    data.get("market_cap"),
                    data.get("price_change_24h"),
                    data.get("supply"),
                    created_at,
                )
            )

        try:
            return self.core._execute_bulk_insert_optimized(
                query_template=sql,
                data_list=batch_params,
                operation_name="token_timeseries",
                batch_size=self.core.batch_size_token_timeseries,
            )
        except QueryError as e:
            logger.error(f"Failed to store token timeseries batch: {e}")
            raise
        except Exception as e:
            logger.error(
                f"Unexpected error storing token timeseries batch: {e}", exc_info=True
            )
            raise QueryError(
                f"Unexpected error storing token timeseries batch: {e}"
            ) from e

    # ========== Token Age Helpers ==========

    def get_cached_token_age(self, mint_address: str) -> Optional[int]:
        """Return first_mint_time (epoch seconds) for a token if present; else None."""
        try:
            row = self.core._execute_query(
                "SELECT first_mint_time FROM tokens WHERE address = %s",
                (mint_address,),
                fetch="one",
            )
            if row and row.get("first_mint_time") is not None:
                try:
                    return int(row.get("first_mint_time"))
                except Exception:
                    return None
            return None
        except Exception as e:
            try:
                logger.error(f"get_cached_token_age failed for {mint_address}: {e}")
            except Exception:
                pass
            return None

    def update_token_first_mint(
        self, mint_address: str, first_mint_time: int, first_mint_tx: Optional[str]
    ) -> bool:
        """Update only first_mint_time and first_mint_tx for a token, non-destructively."""
        sql = (
            "UPDATE tokens SET first_mint_time = %s, first_mint_tx = %s, updated_at = CURRENT_TIMESTAMP "
            "WHERE address = %s"
        )
        try:
            self.core._execute_query(
                sql, (first_mint_time, first_mint_tx, mint_address)
            )
            return True
        except Exception as e:
            try:
                logger.error(
                    f"update_token_first_mint failed for {mint_address}: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            return False

    # ========== Pool Operations ==========

    def store_pool(self, pool_data: Dict[str, Any]) -> bool:
        """
        Stores pool metadata and sets initial status in the 'pools' table.
        """
        # Normalize created_time to TIMESTAMPTZ: accept epoch (int/float) or datetime
        ct_val = pool_data.get("created_time")
        created_time_param: Any = ct_val
        try:
            from datetime import datetime, timezone

            if isinstance(ct_val, (int, float)):
                created_time_param = datetime.fromtimestamp(ct_val, tz=timezone.utc)
        except Exception:
            pass

        pair_role_fields_present = any(
            key in pool_data
            for key in (
                "main_token_mint",
                "settlement_mint",
                "main_token_side",
                "settlement_side",
                "pair_role_version",
                "base_mint",
                "quote_mint",
            )
        )
        params: tuple[object, ...]
        if pair_role_fields_present:
            sql = """
                INSERT INTO pools (
                    pool_address,
                    program_id,
                    token1_address,
                    token1_account,
                    token2_address,
                    token2_account,
                    main_token_mint,
                    settlement_mint,
                    main_token_side,
                    settlement_side,
                    pair_role_version,
                    base_mint,
                    quote_mint,
                    created_time,
                    status,
                    status_changed_at,
                    potentially_established,
                    creator,
                    lp_token_address,
                    initial_create_tx_hash,
                    initial_create_block_time,
                    created_at,
                    updated_at
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, CURRENT_TIMESTAMP, %s, %s, %s, %s, %s,
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                ON CONFLICT (pool_address) DO NOTHING
            """
            params = (
                pool_data.get("pool_address"),
                pool_data.get("program_id"),
                pool_data.get("token1_address"),
                pool_data.get("token1_account"),
                pool_data.get("token2_address"),
                pool_data.get("token2_account"),
                pool_data.get("main_token_mint"),
                pool_data.get("settlement_mint"),
                pool_data.get("main_token_side"),
                pool_data.get("settlement_side"),
                pool_data.get("pair_role_version", 0),
                pool_data.get("base_mint"),
                pool_data.get("quote_mint"),
                created_time_param,
                pool_data.get("status", "ACTIVE"),
                pool_data.get("potentially_established", False),
                pool_data.get("creator"),
                pool_data.get("lp_token_address"),
                pool_data.get("initial_create_tx_hash"),
                pool_data.get("initial_create_block_time"),
            )
        else:
            sql = """
                INSERT INTO pools (
                    pool_address,
                    program_id,
                    token1_address,
                    token1_account,
                    token2_address,
                    token2_account,
                    created_time,
                    status,
                    status_changed_at,
                    potentially_established,
                    creator,
                    lp_token_address,
                    initial_create_tx_hash,
                    initial_create_block_time,
                    created_at,
                    updated_at
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP, %s, %s, %s, %s, %s,
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
                ON CONFLICT (pool_address) DO NOTHING
            """
            params = (
                pool_data.get("pool_address"),
                pool_data.get("program_id"),
                pool_data.get("token1_address"),
                pool_data.get("token1_account"),
                pool_data.get("token2_address"),
                pool_data.get("token2_account"),
                created_time_param,
                pool_data.get("status", "ACTIVE"),
                pool_data.get("potentially_established", False),
                pool_data.get("creator"),
                pool_data.get("lp_token_address"),
                pool_data.get("initial_create_tx_hash"),
                pool_data.get("initial_create_block_time"),
            )
        try:
            self.core._execute_query(sql, params)
            try:
                logger.debug(f"Stored pool: {pool_data.get('pool_address')}")
            except Exception:
                pass
            return True
        except QueryError as e:
            try:
                logger.error(
                    f"Failed to store pool {pool_data.get('pool_address')}: {e}"
                )
            except Exception:
                pass
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error storing pool {pool_data.get('pool_address')}: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(
                f"Unexpected error storing pool {pool_data.get('pool_address')}: {e}"
            ) from e

    def store_pool_timeseries_batch(
        self,
        timeseries_data_list: List[Dict[str, Any]],
        ctx: Optional[WriteContext] = None,
        conflict_policy: ConflictPolicy = ConflictPolicy.FIRST_WINS,
    ) -> bool:
        """
        Stores a batch of time-based pool metrics in 'pool_timeseries' with source-aware attribution.

        Args:
            timeseries_data_list: List of dicts representing the timeseries rows.
            ctx: Explicit WriteContext for provenance. Defaults to self._default_ctx.
            conflict_policy: Policy for handling PK conflicts. Defaults to FIRST_WINS (ON CONFLICT DO NOTHING).
        """
        if not timeseries_data_list:
            logger.debug("No pool timeseries data to store.")
            return True

        # Validate and normalize context
        effective_ctx = ctx or self._default_ctx
        if not isinstance(effective_ctx.source, DataSource):
            raise ValueError(f"Invalid data source: {effective_ctx.source}")
        source_value = effective_ctx.source.value

        created_at = datetime.now(timezone.utc)

        # Conflict policy handling
        if conflict_policy == ConflictPolicy.FIRST_WINS:
            conflict_sql = "ON CONFLICT (pool_address, timestamp) DO NOTHING"
        elif conflict_policy == ConflictPolicy.LATEST_WINS:
            conflict_sql = (
                "ON CONFLICT (pool_address, timestamp) DO UPDATE SET "
                "token1_price_vs_token2 = EXCLUDED.token1_price_vs_token2, "
                "token2_price_vs_token1 = EXCLUDED.token2_price_vs_token1, "
                "liquidity_usd = EXCLUDED.liquidity_usd, "
                "volume_24h = EXCLUDED.volume_24h, "
                "transaction_count_24h = EXCLUDED.transaction_count_24h, "
                "lifecycle_stage = EXCLUDED.lifecycle_stage, "
                "slot = EXCLUDED.slot, "
                "tx_count_15s = EXCLUDED.tx_count_15s, "
                "unique_traders_15s = EXCLUDED.unique_traders_15s, "
                "collection_method = EXCLUDED.collection_method, "
                "volume_15s_usd = EXCLUDED.volume_15s_usd, "
                "buy_volume_15s_usd = EXCLUDED.buy_volume_15s_usd, "
                "sell_volume_15s_usd = EXCLUDED.sell_volume_15s_usd, "
                "unique_traders_24h = EXCLUDED.unique_traders_24h, "
                "updated_at = NOW()"
            )
        elif conflict_policy == ConflictPolicy.SOURCE_PRECEDENCE:
            # Safe and explicit: use enum values to avoid ad-hoc string literals
            conflict_sql = (
                "ON CONFLICT (pool_address, timestamp) DO UPDATE SET "
                "token1_price_vs_token2 = EXCLUDED.token1_price_vs_token2, "
                "token2_price_vs_token1 = EXCLUDED.token2_price_vs_token1, "
                "liquidity_usd = EXCLUDED.liquidity_usd, "
                "volume_24h = EXCLUDED.volume_24h, "
                "transaction_count_24h = EXCLUDED.transaction_count_24h, "
                "lifecycle_stage = EXCLUDED.lifecycle_stage, "
                "slot = EXCLUDED.slot, "
                "tx_count_15s = EXCLUDED.tx_count_15s, "
                "unique_traders_15s = EXCLUDED.unique_traders_15s, "
                "collection_method = EXCLUDED.collection_method, "
                "volume_15s_usd = EXCLUDED.volume_15s_usd, "
                "buy_volume_15s_usd = EXCLUDED.buy_volume_15s_usd, "
                "sell_volume_15s_usd = EXCLUDED.sell_volume_15s_usd, "
                "unique_traders_24h = EXCLUDED.unique_traders_24h, "
                "updated_at = NOW() "
                f"WHERE pool_timeseries.collection_method = '{DataSource.LEGACY_SOLSCAN.value}' "
                f"AND EXCLUDED.collection_method IN ('{DataSource.RPC_LIVE.value}', '{DataSource.BACKFILL.value}')"
            )
        else:
            raise ValueError(f"Unknown conflict policy: {conflict_policy}")

        sql = f"""
            INSERT INTO pool_timeseries (
                pool_address, timestamp,
                token1_price_vs_token2, token2_price_vs_token1,
                liquidity_usd, volume_24h, transaction_count_24h, lifecycle_stage,
                slot, tx_count_15s, unique_traders_15s, collection_method,
                volume_15s_usd, buy_volume_15s_usd, sell_volume_15s_usd,
                unique_traders_24h,
                created_at
            )
            VALUES %s
            {conflict_sql}
        """
        batch_params = []
        for data in timeseries_data_list:
            batch_params.append(
                (
                    data.get("pool_address"),
                    data.get("timestamp"),
                    data.get("token1_price_vs_token2"),
                    data.get("token2_price_vs_token1"),
                    data.get("liquidity_usd"),
                    data.get("volume_24h"),
                    data.get("transaction_count_24h"),
                    data.get("lifecycle_stage"),
                    data.get("slot"),
                    data.get("tx_count_15s", 0),
                    data.get("unique_traders_15s", 0),
                    # Use the explicit context source, defaulting to data's own method if set,
                    # but falling back to the context's source (e.g. 'rpc') instead of 'solscan'.
                    data.get("collection_method", source_value),
                    data.get("volume_15s_usd"),
                    data.get("buy_volume_15s_usd"),
                    data.get("sell_volume_15s_usd"),
                    data.get("unique_traders_24h", 0),
                    created_at,
                )
            )

        # Rich logging context
        try:
            logger.info(
                f"Storing {len(timeseries_data_list)} timeseries records",
                extra={
                    "source": source_value,
                    "conflict_policy": conflict_policy.value,
                    "backfill_run_id": getattr(effective_ctx, "backfill_run_id", None),
                    "record_count": len(timeseries_data_list),
                },
            )
        except Exception:
            pass

        # Execute insert using execute_values in manageable chunks to capture rowcount
        conn = None
        attempted_total = len(batch_params)
        inserted_total = 0
        try:
            conn = self.core._get_connection()
            with conn.cursor() as cur:
                batch_size = max(
                    1, int(getattr(self.core, "batch_size_pool_timeseries", 100))
                )
                for i in range(0, attempted_total, batch_size):
                    chunk = batch_params[i : i + batch_size]
                    psycopg2.extras.execute_values(
                        cur, sql, chunk, page_size=len(chunk)
                    )
                    # rowcount reflects rows affected (inserted or updated under DO UPDATE)
                    try:
                        inserted_total += int(cur.rowcount or 0)
                    except Exception:
                        pass
                conn.commit()

            # Emit metrics if available
            try:
                m = getattr(self, "metrics", None) or getattr(
                    self.core, "_metrics", None
                )
                if m:
                    # Try factory-based counters first
                    if hasattr(m, "mk_counter"):
                        ctr_w = m.mk_counter(
                            "dal_writes_total",
                            "DAL writes total",
                            labelnames=("table", "source"),
                        )
                        ctr_w.labels(table="pool_timeseries", source=source_value).inc(
                            inserted_total
                        )
                        conflicts = max(0, attempted_total - inserted_total)
                        if conflicts > 0:
                            ctr_c = m.mk_counter(
                                "dal_conflicts_total",
                                "DAL conflicts total",
                                labelnames=("table", "source"),
                            )
                            ctr_c.labels(
                                table="pool_timeseries", source=source_value
                            ).inc(conflicts)
                    elif hasattr(m, "counter"):
                        # Compatibility shim for legacy metrics objects
                        m.counter(
                            "dal_writes_total",
                            inserted_total,
                            labels={"table": "pool_timeseries", "source": source_value},
                        )
                        conflicts = max(0, attempted_total - inserted_total)
                        if conflicts > 0:
                            m.counter(
                                "dal_conflicts_total",
                                conflicts,
                                labels={
                                    "table": "pool_timeseries",
                                    "source": source_value,
                                },
                            )
            except Exception:
                # Never fail persistence due to metrics errors
                pass

            try:
                logger.info(
                    f"TIMESERIES_PERSISTED count={inserted_total} source={source_value} attempted={attempted_total}"
                )
            except Exception:
                pass
            return True
        except QueryError as e:
            try:
                logger.error(f"Failed to store pool timeseries batch: {e}")
            except Exception:
                pass
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error storing pool timeseries batch: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(
                f"Unexpected error storing pool timeseries batch: {e}"
            ) from e
        finally:
            if conn:
                self.core._release_connection(conn)

    def store_trader_windows(self, windows: List[Dict[str, Any]]) -> int:
        """Persist unique_traders 15s/24h windows (idempotent upsert)."""
        if not windows:
            return 0
        values: List[tuple] = []
        for w in windows:
            values.append(
                (
                    w.get("pool_id"),
                    w.get("window_start"),
                    w.get("window_end"),
                    w.get("window_type"),
                    int(w.get("unique_traders_count", 0)),
                    int(w.get("new_traders_count", 0)),
                    int(w.get("processed_transactions", 0)),
                    (
                        psycopg2.extras.Json(w.get("top_traders"))
                        if isinstance(w.get("top_traders"), (list, dict))
                        else None
                    ),
                )
            )
        sql = """
            INSERT INTO unique_traders_windows (
                pool_id, window_start, window_end, window_type,
                unique_traders_count, new_traders_count, processed_transactions,
                top_traders
            ) VALUES %s
            ON CONFLICT (pool_id, window_start, window_type) DO UPDATE SET
                unique_traders_count = EXCLUDED.unique_traders_count,
                new_traders_count = EXCLUDED.new_traders_count,
                processed_transactions = EXCLUDED.processed_transactions,
                top_traders = EXCLUDED.top_traders,
                updated_at = NOW()
        """
        try:
            return self.core._execute_bulk_insert_optimized(
                sql, values, operation_name="unique_traders_windows", batch_size=100
            )
        except QueryError:
            # pass-through QueryError from core
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error storing unique_traders_windows: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(f"unique_traders_windows bulk insert failed: {e}") from e

    def store_pool_traders(self, rows: List[Dict[str, Any]]) -> int:
        """Optional: upsert per-trader stats per pool."""
        if not rows:
            return 0
        values: List[tuple] = []
        for r in rows:
            values.append(
                (
                    r.get("pool_id"),
                    r.get("trader_address"),
                    r.get("first_seen"),
                    r.get("last_seen"),
                    int(r.get("transaction_count", 1)),
                )
            )
        sql = """
            INSERT INTO pool_traders (
                pool_id, trader_address, first_seen, last_seen, transaction_count
            ) VALUES %s
            ON CONFLICT (pool_id, trader_address) DO UPDATE SET
                last_seen = EXCLUDED.last_seen,
                transaction_count = pool_traders.transaction_count + EXCLUDED.transaction_count
        """
        try:
            return self.core._execute_bulk_insert_optimized(
                sql, values, operation_name="pool_traders", batch_size=100
            )
        except Exception as e:
            try:
                logger.error(f"Failed to store pool_traders: {e}")
            except Exception:
                pass
            return 0

    # ========== RPC Discovery ==========

    def store_discovered_pools(
        self,
        pools: Sequence[Any],
        *,
        discovery_method: str = "websocket",
    ) -> int:
        """
        Store discovered pools into pool_discovery_log with validation fields.
        """
        if not pools:
            return 0

        values: List[tuple] = []
        for p in pools:
            # Allow both dataclass and dict access
            get = (
                (lambda k: getattr(p, k))
                if hasattr(p, "__dict__")
                else (lambda k: p.get(k))
            )
            validation_errors = get("validation_errors")
            if isinstance(validation_errors, list):
                validation_errors = psycopg2.extras.Json(validation_errors)
            else:
                validation_errors = None
            values.append(
                (
                    get("pool_id"),
                    get("discovered_at"),
                    get("open_slot"),
                    discovery_method,
                    get("program_id"),
                    get("init_tx"),
                    False,  # processed
                    get("base_mint"),
                    get("quote_mint"),
                    get("base_vault"),
                    get("quote_vault"),
                    get("lp_mint"),
                    get("market_id"),
                    get("creator_wallet"),
                    get("init_base_amount"),
                    get("init_quote_amount"),
                    get("creation_fee"),
                    str(
                        get("validation_status").value
                        if get("validation_status")
                        else None
                    ),
                    validation_errors,
                    None,  # raw_transaction
                )
            )

        sql = """
            INSERT INTO pool_discovery_log (
                pool_id, discovered_at, discovery_slot, discovery_method,
                program_id, init_tx, processed,
                base_mint, quote_mint, base_vault, quote_vault, lp_mint,
                market_id, creator_wallet,
                init_base_amount, init_quote_amount, creation_fee,
                validation_status, validation_errors, raw_transaction
            ) VALUES %s
            ON CONFLICT (pool_id, discovered_at) DO UPDATE SET
                validation_status = EXCLUDED.validation_status,
                validation_errors = EXCLUDED.validation_errors
            """
        try:
            self.core._execute_bulk_insert_optimized(
                sql, values, operation_name="pool_discovery", batch_size=100
            )
            return len(values)
        except Exception as e:
            try:
                logger.error(f"Failed to store discovered pools: {e}")
            except Exception:
                pass
            return 0

    # ========== Volume (Feature 2) ==========

    def store_swap_transactions(
        self, swaps: List[Dict[str, Any]], ctx: Optional[WriteContext] = None
    ) -> bool:
        """Store individual swap transactions (idempotent on event key)."""
        if not swaps:
            return True

        # Normalize context for optional metrics/logging (do not fail persistence on ctx drift).
        effective_ctx = ctx or self._default_ctx
        try:
            source_value = (
                effective_ctx.source.value
                if isinstance(effective_ctx.source, DataSource)
                else str(effective_ctx.source)
            )
        except Exception:
            source_value = "unknown"

        def _int_default(v: Any, default: int) -> int:
            try:
                return int(v) if v is not None else default
            except Exception:
                return default

        def _build_row_tuple(s: Dict[str, Any]) -> tuple:
            return (
                s.get("signature"),
                s.get("pool_id"),
                s.get("slot"),
                s.get("timestamp"),
                _int_default(s.get("instruction_index"), 0),
                _int_default(s.get("inner_instruction_index"), -1),
                int(s.get("instruction_type") or 0),
                int(s.get("direction") or 0),
                s.get("input_amount_raw"),
                s.get("output_amount_raw"),
                s.get("input_token"),
                s.get("output_token"),
                s.get("volume_usd"),
                s.get("price_per_token"),
                s.get("base_reserve_after_raw"),
                s.get("quote_reserve_after_raw"),
                s.get("trader_wallet"),
                s.get("fee_amount"),
            )

        def _row_debug_dict(row: tuple) -> Dict[str, Any]:
            return {
                "signature": row[0],
                "pool_id": row[1],
                "slot": row[2],
                "timestamp": row[3],
                "instruction_index": row[4],
                "inner_instruction_index": row[5],
                "instruction_type": row[6],
                "direction": row[7],
                "input_amount_raw": row[8],
                "output_amount_raw": row[9],
                "input_token": row[10],
                "output_token": row[11],
                "volume_usd": row[12],
                "price_per_token": row[13],
                "base_reserve_after_raw": row[14],
                "quote_reserve_after_raw": row[15],
                "trader_wallet": row[16],
                "fee_amount": row[17],
            }

        # Defensive: prevent Postgres "ON CONFLICT DO UPDATE ... cannot affect row a second time"
        # when duplicate conflict keys are present within a single execute_values batch.
        total_in = len(swaps)
        deduped_swaps: List[Dict[str, Any]] = []
        values: List[tuple] = []
        pos_by_key: Dict[tuple[str, str, int, int], int] = {}
        latest_tuple_by_key: Dict[tuple[str, str, int, int], tuple] = {}
        drops_by_pool: Dict[str, int] = {}
        dropped = 0
        divergent = 0
        divergent_examples: List[Dict[str, Any]] = []

        for s in swaps:
            row = _build_row_tuple(s)
            sig = row[0]
            pool_id = row[1]
            instruction_index = row[4]
            inner_instruction_index = row[5]

            # Only dedup when we can construct the actual conflict key.
            if (
                not isinstance(sig, str)
                or not sig
                or not isinstance(pool_id, str)
                or not pool_id
            ):
                deduped_swaps.append(s)
                values.append(row)
                continue

            key = (sig, pool_id, int(instruction_index), int(inner_instruction_index))
            existing_pos = pos_by_key.get(key)
            if existing_pos is None:
                pos_by_key[key] = len(values)
                latest_tuple_by_key[key] = row
                deduped_swaps.append(s)
                values.append(row)
                continue

            dropped += 1
            drops_by_pool[pool_id] = drops_by_pool.get(pool_id, 0) + 1
            old_row = latest_tuple_by_key.get(key)
            if old_row is not None and row != old_row:
                divergent += 1
                if len(divergent_examples) < 3:
                    divergent_examples.append(
                        {
                            "key": {
                                "signature": sig,
                                "pool_id": pool_id,
                                "instruction_index": int(instruction_index),
                                "inner_instruction_index": int(inner_instruction_index),
                            },
                            "old": _row_debug_dict(old_row),
                            "new": _row_debug_dict(row),
                        }
                    )

            # Deterministic last-wins: replace the prior candidate in-place.
            deduped_swaps[existing_pos] = s
            values[existing_pos] = row
            latest_tuple_by_key[key] = row

        if dropped > 0:
            top_pools = sorted(
                drops_by_pool.items(), key=lambda kv: kv[1], reverse=True
            )[:5]
            try:
                logger.warning(
                    "SWAP_TRANSACTIONS_DEDUP dropped=%d total=%d unique=%d divergent=%d top_pools=%s",
                    int(dropped),
                    int(total_in),
                    int(len(values)),
                    int(divergent),
                    json.dumps(top_pools),
                )
                if divergent_examples:
                    logger.warning(
                        "SWAP_TRANSACTIONS_DEDUP_DIVERGENT examples=%s",
                        json.dumps(divergent_examples, default=str),
                    )
            except Exception:
                pass
            # Best-effort metrics emission (aggregate only; per-pool is logged).
            try:
                m = getattr(self, "metrics", None) or getattr(
                    self.core, "_metrics", None
                )
                if m:
                    if hasattr(m, "mk_counter"):
                        ctr = m.mk_counter(
                            "dal_dedup_dropped_total",
                            "DAL dedup dropped rows total",
                            labelnames=("table", "source"),
                        )
                        ctr.labels(table="swap_transactions", source=source_value).inc(
                            int(dropped)
                        )
                    elif hasattr(m, "counter"):
                        m.counter(
                            "dal_dedup_dropped_total",
                            int(dropped),
                            labels={
                                "table": "swap_transactions",
                                "source": source_value,
                            },
                        )
            except Exception:
                pass

        # Use the deduped list for side-meta writes too.
        swaps = deduped_swaps
        if not values:
            return True

        # Upsert (values already matches `swaps` order).
        sql = """
            INSERT INTO swap_transactions (
                signature, pool_id, slot, timestamp,
                instruction_index, inner_instruction_index,
                instruction_type, direction,
                input_amount_raw, output_amount_raw,
                input_token, output_token,
                volume_usd, price_per_token,
                base_reserve_after_raw, quote_reserve_after_raw,
                trader_wallet, fee_amount
            ) VALUES %s
            ON CONFLICT (signature, pool_id, instruction_index, inner_instruction_index)
            DO UPDATE SET
                slot = EXCLUDED.slot,
                timestamp = EXCLUDED.timestamp,
                instruction_type = EXCLUDED.instruction_type,
                direction = EXCLUDED.direction,
                input_amount_raw = EXCLUDED.input_amount_raw,
                output_amount_raw = EXCLUDED.output_amount_raw,
                input_token = EXCLUDED.input_token,
                output_token = EXCLUDED.output_token,
                volume_usd = EXCLUDED.volume_usd,
                price_per_token = EXCLUDED.price_per_token,
                base_reserve_after_raw = EXCLUDED.base_reserve_after_raw,
                quote_reserve_after_raw = EXCLUDED.quote_reserve_after_raw,
                trader_wallet = EXCLUDED.trader_wallet,
                fee_amount = EXCLUDED.fee_amount
        """
        try:
            ok = self.core._execute_bulk_insert_optimized(
                sql, values, operation_name="swap_transactions", batch_size=100
            )
            # Best-effort: side-meta provenance write
            try:
                if ok and self._enable_write_meta and ctx is not None:
                    effective_ctx = ctx or self._default_ctx
                    if isinstance(effective_ctx.source, DataSource):
                        meta_rows: List[tuple] = []
                        for s in swaps:
                            sig = s.get("signature")
                            pool_id = s.get("pool_id")
                            if not sig or not pool_id:
                                continue
                            instruction_index = _int_default(
                                s.get("instruction_index"), 0
                            )
                            inner_instruction_index = _int_default(
                                s.get("inner_instruction_index"), -1
                            )
                            key_str = f"{sig}|{pool_id}|{instruction_index}|{inner_instruction_index}"
                            key_hash = hashlib.sha256(key_str.encode()).hexdigest()
                            components: Dict[str, Any] = {
                                "signature": sig,
                                "pool_id": pool_id,
                                "instruction_index": instruction_index,
                                "inner_instruction_index": inner_instruction_index,
                            }
                            index_source = s.get("index_source")
                            if isinstance(index_source, str) and index_source:
                                components["index_source"] = index_source
                            meta_rows.append(
                                (
                                    "swap_transactions",
                                    key_hash,
                                    psycopg2.extras.Json(components),
                                    effective_ctx.source.value,
                                    getattr(effective_ctx, "backfill_run_id", None),
                                    getattr(effective_ctx, "price_provenance", None),
                                    getattr(effective_ctx, "lp_parsing_status", None),
                                )
                            )
                        if meta_rows:
                            self._upsert_write_meta_bulk(meta_rows)
            except Exception:
                # Never break main path due to meta
                pass
            return ok
        except QueryError:
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error storing swap transactions: {e}", exc_info=True
                )
            except Exception:
                pass
            raise QueryError(f"swap_transactions bulk insert failed: {e}") from e

    def store_volume_windows(
        self, windows: List[Dict[str, Any]], ctx: Optional[WriteContext] = None
    ) -> int:
        """Store 15-second volume windows with upsert."""
        if not windows:
            return 0
        values: List[tuple] = []
        for w in windows:
            values.append(
                (
                    w.get("pool_id"),
                    w.get("window_start"),
                    w.get("window_end"),
                    int(w.get("swap_count", 0)),
                    int(w.get("unique_traders", 0)),
                    w.get("volume_base_raw"),
                    w.get("volume_quote_raw"),
                    w.get("volume_usd"),
                    w.get("buy_volume_usd"),
                    w.get("sell_volume_usd"),
                    w.get("closing_price"),
                )
            )
        sql = """
            INSERT INTO volume_windows_15s (
                pool_id, window_start, window_end,
                swap_count, unique_traders,
                volume_base_raw, volume_quote_raw,
                volume_usd, buy_volume_usd, sell_volume_usd,
                closing_price
            ) VALUES %s
            ON CONFLICT (pool_id, window_start) DO UPDATE SET
                swap_count = EXCLUDED.swap_count,
                unique_traders = EXCLUDED.unique_traders,
                volume_base_raw = EXCLUDED.volume_base_raw,
                volume_quote_raw = EXCLUDED.volume_quote_raw,
                volume_usd = EXCLUDED.volume_usd,
                buy_volume_usd = EXCLUDED.buy_volume_usd,
                sell_volume_usd = EXCLUDED.sell_volume_usd,
                closing_price = EXCLUDED.closing_price
        """
        try:
            ok = self.core._execute_bulk_insert_optimized(
                sql, values, operation_name="volume_windows_15s", batch_size=100
            )
            # Best-effort: side-meta provenance write
            try:
                if ok and self._enable_write_meta and ctx is not None:
                    effective_ctx = ctx or self._default_ctx
                    if isinstance(effective_ctx.source, DataSource):
                        meta_rows: List[tuple] = []
                        for w in windows:
                            pid = w.get("pool_id")
                            ws = w.get("window_start")
                            if not pid or not ws:
                                continue
                            # Use ISO8601 representation for stable hash
                            try:
                                ws_iso = (
                                    ws.isoformat()
                                    if hasattr(ws, "isoformat")
                                    else str(ws)
                                )
                            except Exception:
                                ws_iso = str(ws)
                            key_hash = hashlib.sha256(
                                f"{pid}|{ws_iso}".encode()
                            ).hexdigest()
                            components = {"pool_id": pid, "window_start": ws_iso}
                            meta_rows.append(
                                (
                                    "volume_windows_15s",
                                    key_hash,
                                    psycopg2.extras.Json(components),
                                    effective_ctx.source.value,
                                    getattr(effective_ctx, "backfill_run_id", None),
                                    getattr(effective_ctx, "price_provenance", None),
                                    getattr(effective_ctx, "lp_parsing_status", None),
                                )
                            )
                        if meta_rows:
                            self._upsert_write_meta_bulk(meta_rows)
            except Exception:
                # Never break main path due to meta
                pass
            return ok
        except QueryError:
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error storing volume windows: {e}", exc_info=True
                )
            except Exception:
                pass
            raise QueryError(f"volume_windows_15s bulk insert failed: {e}") from e

    # ========== ML Grid (Derived, Feature Parity) ==========

    def get_pool_created_times(self, pool_addresses: List[str]) -> Dict[str, datetime]:
        """Fetch pools.created_time for a set of pools (best-effort)."""
        if not pool_addresses:
            return {}
        query = """
            SELECT pool_address, created_time
            FROM pools
            WHERE pool_address = ANY(%s)
        """
        rows = self.core._execute_query(query, (pool_addresses,), fetch="all") or []
        out: Dict[str, datetime] = {}
        for r in rows:
            pid = r.get("pool_address")
            ct = r.get("created_time")
            if isinstance(pid, str) and pid and isinstance(ct, datetime):
                out[pid] = ct
        return out

    def get_last_swap_timestamps(self, pool_ids: List[str]) -> Dict[str, datetime]:
        """Fetch MAX(swap_transactions.timestamp) per pool (best-effort)."""
        if not pool_ids:
            return {}
        query = """
            SELECT pool_id, MAX(timestamp) AS last_swap_ts
            FROM swap_transactions
            WHERE pool_id = ANY(%s)
            GROUP BY pool_id
        """
        rows = self.core._execute_query(query, (pool_ids,), fetch="all") or []
        out: Dict[str, datetime] = {}
        for r in rows:
            pid = r.get("pool_id")
            ts = r.get("last_swap_ts")
            if isinstance(pid, str) and pid and isinstance(ts, datetime):
                out[pid] = ts
        return out

    def upsert_grid_batch(self, grid_rows: List[Dict[str, Any]]) -> bool:
        """Upsert a batch of derived rows into pool_grid_15s_ml."""
        if not grid_rows:
            return True

        values: List[tuple] = []
        for r in grid_rows:
            quality_flags = r.get("quality_flags")
            if isinstance(quality_flags, dict):
                quality_flags = psycopg2.extras.Json(quality_flags)
            values.append(
                (
                    r.get("dataset_id"),
                    r.get("pool_id"),
                    r.get("grid_ts"),
                    r.get("source_mode"),
                    bool(r.get("has_swap", False)),
                    bool(r.get("is_imputed_no_swap", False)),
                    int(r.get("swap_count_15s", 0) or 0),
                    r.get("price_last_swap"),
                    r.get("price_state"),
                    r.get("price_source"),
                    r.get("liquidity_usd"),
                    r.get("liquidity_source"),
                    r.get("volume_15s_usd") or 0,
                    r.get("buy_volume_15s_usd") or 0,
                    r.get("sell_volume_15s_usd") or 0,
                    int(r.get("tx_count_15s", 0) or 0),
                    int(r.get("unique_traders_15s", 0) or 0),
                    r.get("seconds_since_last_swap"),
                    r.get("seconds_since_last_state_update"),
                    r.get("last_swap_ts"),
                    r.get("state_ts"),
                    quality_flags,
                )
            )

        sql = """
            INSERT INTO pool_grid_15s_ml (
                dataset_id, pool_id, grid_ts,
                source_mode, has_swap, is_imputed_no_swap,
                swap_count_15s, price_last_swap,
                price_state, price_source,
                liquidity_usd, liquidity_source,
                volume_15s_usd, buy_volume_15s_usd, sell_volume_15s_usd,
                tx_count_15s, unique_traders_15s,
                seconds_since_last_swap, seconds_since_last_state_update,
                last_swap_ts, state_ts,
                quality_flags
            ) VALUES %s
            ON CONFLICT (dataset_id, pool_id, grid_ts) DO UPDATE SET
                source_mode = EXCLUDED.source_mode,
                has_swap = EXCLUDED.has_swap,
                is_imputed_no_swap = EXCLUDED.is_imputed_no_swap,
                swap_count_15s = EXCLUDED.swap_count_15s,
                price_last_swap = EXCLUDED.price_last_swap,
                price_state = EXCLUDED.price_state,
                price_source = EXCLUDED.price_source,
                liquidity_usd = EXCLUDED.liquidity_usd,
                liquidity_source = EXCLUDED.liquidity_source,
                volume_15s_usd = EXCLUDED.volume_15s_usd,
                buy_volume_15s_usd = EXCLUDED.buy_volume_15s_usd,
                sell_volume_15s_usd = EXCLUDED.sell_volume_15s_usd,
                tx_count_15s = EXCLUDED.tx_count_15s,
                unique_traders_15s = EXCLUDED.unique_traders_15s,
                seconds_since_last_swap = EXCLUDED.seconds_since_last_swap,
                seconds_since_last_state_update = EXCLUDED.seconds_since_last_state_update,
                last_swap_ts = EXCLUDED.last_swap_ts,
                state_ts = EXCLUDED.state_ts,
                quality_flags = EXCLUDED.quality_flags,
                updated_at = CURRENT_TIMESTAMP
        """
        return bool(
            self.core._execute_bulk_insert_optimized(
                sql, values, operation_name="pool_grid_15s_ml", batch_size=200
            )
        )

    def delete_old_live_grid_rows(self, *, retention_hours: int) -> int:
        """Delete old dataset_id='live' rows from pool_grid_15s_ml."""
        retention_hours = max(1, int(retention_hours))
        query = """
            DELETE FROM pool_grid_15s_ml
            WHERE dataset_id = 'live'
              AND grid_ts < NOW() - (%s * INTERVAL '1 hour')
        """
        return int(
            self.core._execute_query(query, params=(retention_hours,), fetch=None) or 0
        )

    # ========== Side‑Meta Provenance (Optional) ==========
    def _upsert_write_meta_bulk(self, entries: List[tuple]) -> int:
        """Best-effort upsert of provenance side-meta rows.

        Expects entries of tuples:
          (table_name, key_hash, key_components_json, source, backfill_run_id, price_provenance, lp_parsing_status)

        Returns number of entries attempted; swallows errors (e.g., table missing).
        """
        if not entries:
            return 0
        sql = """
            INSERT INTO pipeline_write_meta (
                table_name, key_hash, key_components,
                source, backfill_run_id, price_provenance, lp_parsing_status
            ) VALUES %s
            ON CONFLICT (table_name, key_hash) DO UPDATE SET
                key_components = EXCLUDED.key_components,
                source = EXCLUDED.source,
                backfill_run_id = EXCLUDED.backfill_run_id,
                price_provenance = EXCLUDED.price_provenance,
                lp_parsing_status = EXCLUDED.lp_parsing_status
        """
        try:
            self.core._execute_bulk_insert_optimized(
                sql, entries, operation_name="pipeline_write_meta", batch_size=200
            )
            # Metrics: success
            try:
                m = getattr(self, "metrics", None) or getattr(
                    self.core, "_metrics", None
                )
                if m:
                    if hasattr(m, "mk_counter"):
                        ctr = m.mk_counter(
                            "pipeline_write_meta_total",
                            "pipeline_write_meta rows processed",
                            labelnames=("status",),
                        )
                        ctr.labels(status="success").inc(len(entries))
                    elif hasattr(m, "counter"):
                        m.counter(
                            "pipeline_write_meta_total",
                            len(entries),
                            labels={"status": "success"},
                        )
            except Exception:
                pass
            return len(entries)
        except Exception as e:
            # Metrics: skipped
            try:
                m = getattr(self, "metrics", None) or getattr(
                    self.core, "_metrics", None
                )
                if m:
                    if hasattr(m, "mk_counter"):
                        ctr = m.mk_counter(
                            "pipeline_write_meta_total",
                            "pipeline_write_meta rows processed",
                            labelnames=("status",),
                        )
                        ctr.labels(status="skipped").inc(len(entries))
                    elif hasattr(m, "counter"):
                        m.counter(
                            "pipeline_write_meta_total",
                            len(entries),
                            labels={"status": "skipped"},
                        )
            except Exception:
                pass
            try:
                logger.debug(f"write_meta skipped: {e}")
            except Exception:
                pass
            return 0

    def store_pool_discovery_log(self, values: List[tuple]) -> bool:
        """Persist pool discoveries into pool_discovery_log (best-effort ON CONFLICT DO NOTHING)."""
        if not values:
            return True
        sql = (
            "INSERT INTO pool_discovery_log (pool_id, discovered_at, discovery_slot, discovery_method, program_id, init_tx, processed) "
            "VALUES %s ON CONFLICT DO NOTHING"
        )
        try:
            return self.core._execute_bulk_insert_optimized(
                sql, values, operation_name="pool_discovery_log", batch_size=100
            )
        except QueryError:
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error storing pool_discovery_log: {e}", exc_info=True
                )
            except Exception:
                pass
            raise QueryError(f"pool_discovery_log bulk insert failed: {e}") from e

    def update_pool_status(self, pool_address: str, new_status: str) -> bool:
        """
        Updates a pool's status and `status_changed_at` timestamp.
        """
        sql = "UPDATE pools SET status = %s, status_changed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE pool_address = %s"
        params = (new_status, pool_address)
        try:
            rowcount = self.core._execute_query(sql, params)
            if rowcount is not None and rowcount > 0:
                try:
                    logger.info(
                        f"Updated status of pool {pool_address} to {new_status}"
                    )
                except Exception:
                    pass
                return True
            try:
                logger.info(
                    f"Pool {pool_address} not found or status already {new_status} during status update (rowcount: {rowcount})."
                )
            except Exception:
                pass
            return False
        except QueryError as e:
            try:
                logger.error(f"Failed to update status for pool {pool_address}: {e}")
            except Exception:
                pass
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error updating pool status for {pool_address}: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(
                f"Unexpected error updating pool status for {pool_address}: {e}"
            ) from e

    def update_pool_status_with_condition(
        self,
        pool_address: str,
        new_status: str,
        current_status: str,
        additional_condition: str = "",
        *,
        condition: Optional[PoolStatusUpdateCondition] = None,
    ) -> bool:
        """
        Safely update a pool's status with an optional, whitelisted extra condition.
        Dynamic SQL fragments are rejected.
        """
        normalized_enum: PoolStatusUpdateCondition
        if condition is None:
            if additional_condition:
                # Normalize whitespace and case
                norm = re.sub(r"\s*=\s*", " = ", additional_condition.strip())
                norm = " ".join(norm.lower().split())
                if norm in ("potentially_established = true",):
                    normalized_enum = (
                        PoolStatusUpdateCondition.POTENTIALLY_ESTABLISHED_TRUE
                    )
                elif norm == "":
                    normalized_enum = PoolStatusUpdateCondition.NONE
                else:
                    raise QueryError(
                        f"Unsafe condition '{additional_condition}'. "
                        "Only whitelisted static conditions are permitted."
                    )
            else:
                normalized_enum = PoolStatusUpdateCondition.NONE
        else:
            normalized_enum = condition

        base_sql = (
            "UPDATE pools "
            "SET status = %s, status_changed_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
            "WHERE pool_address = %s AND status = %s"
        )
        params = [new_status, pool_address, current_status]

        if normalized_enum == PoolStatusUpdateCondition.POTENTIALLY_ESTABLISHED_TRUE:
            query = base_sql + " AND potentially_established = TRUE"
        elif normalized_enum == PoolStatusUpdateCondition.NONE:
            query = base_sql
        else:
            raise QueryError(f"Unsupported condition: {normalized_enum}")

        try:
            rowcount = self.core._execute_query(query, params=tuple(params), fetch=None)
            if rowcount is not None and rowcount > 0:
                try:
                    logger.info(
                        f"Conditionally updated status of pool {pool_address} from {current_status} to {new_status} (Condition: '{normalized_enum.value}')"
                    )
                except Exception:
                    pass
                return True
            try:
                logger.debug(
                    f"Conditional update for pool {pool_address} from {current_status} to {new_status} did not affect any rows. "
                    f"(Condition: '{normalized_enum.value}')"
                )
            except Exception:
                pass
            return False
        except QueryError as e:
            try:
                logger.error(
                    f"Failed to conditionally update status for pool {pool_address}: {e}"
                )
            except Exception:
                pass
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error during conditional update for pool {pool_address}: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(
                f"Unexpected error during conditional update for pool {pool_address}: {e}"
            ) from e

    def get_pools_by_status_with_collection_ts(
        self, statuses: List[str]
    ) -> List[Dict[str, Any]]:
        """Get pools by status including last_collection_ts and is_reference_pool."""
        query = """
            SELECT pool_address, status, last_collection_ts, created_time, is_reference_pool
            FROM pools 
            WHERE status = ANY(%s)
        """
        return self.core._execute_query(query, (statuses,), fetch="all") or []

    def update_pools_last_collection_ts(
        self, pool_addresses: List[str], timestamp: datetime
    ) -> int:
        """Update last_collection_ts for multiple pools using execute_values for efficiency."""
        if not pool_addresses:
            return 0

        query = """
            UPDATE pools 
            SET last_collection_ts = %s 
            WHERE pool_address = ANY(%s)
            RETURNING 1
        """
        result = self.core._execute_query(
            query, (timestamp, pool_addresses), fetch="all"
        )
        return len(result) if result else 0

    def update_pools_last_collection_ts_bulk(
        self, pool_timestamps: List[Tuple[str, datetime]]
    ) -> int:
        """Bulk update last_collection_ts using execute_values."""
        if not pool_timestamps:
            return 0

        query = """
            UPDATE pools 
            SET last_collection_ts = data.ts
            FROM (VALUES %s) AS data(address, ts)
            WHERE pools.pool_address = data.address
            RETURNING 1
        """
        conn = None
        try:
            conn = self.core._get_connection()
            with conn.cursor() as cur:
                psycopg2.extras.execute_values(
                    cur, query, pool_timestamps, template="(%s, %s)"
                )
                result = cur.fetchall()
                conn.commit()
            return len(result)
        finally:
            if conn:
                self.core._release_connection(conn)

    # ========== Reference Prices (External + Canary) ==========

    def upsert_reference_price(self, row: Dict[str, Any]) -> bool:
        """
        Upsert a reference price snapshot.
        """
        sql = (
            "INSERT INTO reference_prices (ts, external_price, canary_price, diff_pct, external_stale, canary_stale) "
            "VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (ts) DO UPDATE SET "
            "external_price = EXCLUDED.external_price, "
            "canary_price = EXCLUDED.canary_price, "
            "diff_pct = EXCLUDED.diff_pct, "
            "external_stale = EXCLUDED.external_stale, "
            "canary_stale = EXCLUDED.canary_stale"
        )
        params = (
            row.get("ts"),
            row.get("external_price"),
            row.get("canary_price"),
            row.get("diff_pct"),
            bool(row.get("external_stale", False)),
            bool(row.get("canary_stale", False)),
        )
        try:
            self.core._execute_query(sql, params)
            return True
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Unexpected error upserting reference_price for ts={row.get('ts')}: {e}",
                exc_info=True,
            )
            raise QueryError(
                f"Unexpected error upserting reference_price for ts={row.get('ts')}: {e}"
            ) from e

    def update_pool_potentially_established(
        self, pool_address: str, potentially_established: bool
    ) -> bool:
        """
        Update the potentially_established flag for a pool.
        """
        query = """
            UPDATE pools 
            SET potentially_established = %s, updated_at = NOW() 
            WHERE pool_address = %s
        """
        try:
            self.core._execute_query(query, (potentially_established, pool_address))
            return True
        except QueryError as e:
            try:
                logger.error(
                    f"Error updating potentially_established for pool {pool_address}: {e}"
                )
            except Exception:
                pass
            return False

    def get_pool_by_address(self, pool_address: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves a single pool by its address.
        """
        sql = "SELECT * FROM pools WHERE pool_address = %s"
        params = (pool_address,)
        try:
            return self.core._execute_query(sql, params, fetch="one")
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Unexpected error getting pool by address {pool_address}: {e}",
                exc_info=True,
            )
            raise QueryError(
                f"Unexpected error getting pool by address {pool_address}: {e}"
            ) from e

    def get_pools_by_status(
        self, statuses: List[str], exclude_reference: bool = False
    ) -> List[Dict[str, Any]]:
        """
        Retrieves pools with specified status(es).
        """
        if not statuses:
            return []

        sql = "SELECT * FROM pools WHERE status = ANY(%s)"
        if exclude_reference:
            sql += " AND is_reference_pool = FALSE"

        params = (statuses,)
        try:
            return self.core._execute_query(sql, params, fetch="all") or []
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Unexpected error getting pools by status {statuses}: {e}",
                exc_info=True,
            )
            raise QueryError(
                f"Unexpected error getting pools by status {statuses}: {e}"
            ) from e

    def get_token_addresses_for_monitored_pools(self) -> List[str]:
        """
        Gets all unique token addresses used in monitored pools.
        """
        sql = """
            SELECT DISTINCT token_address FROM (
                SELECT token1_address AS token_address FROM pools WHERE status = ANY(%s)
                UNION ALL
                SELECT token2_address AS token_address FROM pools WHERE status = ANY(%s)
            ) AS unique_tokens
            WHERE token_address IS NOT NULL
        """
        statuses_param = ["ACTIVE", "EARLY_COOLDOWN", "LATE_COOLDOWN"]
        params = (statuses_param, statuses_param)
        try:
            rows = self.core._execute_query(sql, params, fetch="all")
            return [row["token_address"] for row in rows] if rows else []
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Unexpected error getting token addresses for monitored pools: {e}",
                exc_info=True,
            )
            raise QueryError(
                f"Unexpected error getting token addresses for monitored pools: {e}"
            ) from e

    # ========== Pipeline State & Locking ==========

    def get_pipeline_state_value(self, key: str) -> Optional[str]:
        """
        Retrieves a value from the 'pipeline_state' table by its key.
        """
        sql = "SELECT value FROM pipeline_state WHERE key = %s"
        params = (key,)
        try:
            row = self.core._execute_query(sql, params, fetch="one")
            return row["value"] if row else None
        except QueryError:
            raise
        except Exception as e:
            logger.error(
                f"Unexpected error getting pipeline state for key {key}: {e}",
                exc_info=True,
            )
            raise QueryError(
                f"Unexpected error getting pipeline state for key {key}: {e}"
            ) from e

    def set_pipeline_state_value(
        self, key: str, value: Any, current_time_utc: Optional[datetime] = None
    ) -> bool:
        """
        Sets or updates a value in the 'pipeline_state' table.
        """
        params: Tuple[Any, ...]  # Variable length tuple
        if current_time_utc is None:
            sql = """
                INSERT INTO pipeline_state (key, value, updated_at)
                VALUES (%s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (key) DO UPDATE SET
                    value = EXCLUDED.value,
                    updated_at = CURRENT_TIMESTAMP
            """
            params = (key, str(value) if value is not None else None)
        else:
            if current_time_utc.tzinfo is None:
                try:
                    logger.warning(
                        f"set_pipeline_state_value received naive datetime for key '{key}'. Assuming UTC."
                    )
                except Exception:
                    pass
                current_time_utc = current_time_utc.replace(tzinfo=timezone.utc)

            sql = """
                INSERT INTO pipeline_state (key, value, updated_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (key) DO UPDATE SET
                    value = EXCLUDED.value,
                    updated_at = EXCLUDED.updated_at
            """
            params = (key, str(value) if value is not None else None, current_time_utc)
        try:
            self.core._execute_query(sql, params)
            try:
                logger.debug(f"Set pipeline state for key {key} to {value}")
            except Exception:
                pass
            return True
        except QueryError as e:
            try:
                logger.error(f"Failed to set pipeline state for key {key}: {e}")
            except Exception:
                pass
            raise
        except Exception as e:
            try:
                logger.error(
                    f"Unexpected error setting pipeline state for key {key}: {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(
                f"Unexpected error setting pipeline state for key {key}: {e}"
            ) from e

    def acquire_pipeline_lock(
        self, lock_id: str, current_time_utc: datetime, timeout_seconds: int
    ) -> bool:
        """
        Attempts to acquire a pipeline execution lock using database flags.
        """
        conn = None
        lock_owner_key = "pipeline_lock_owner"
        lock_time_key = "pipeline_locked_at"

        if current_time_utc.tzinfo is None:
            raise ValueError(
                "acquire_pipeline_lock requires a timezone-aware current_time_utc."
            )

        try:
            conn = self.core._get_connection()
            with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
                conn.autocommit = False

                cur.execute(
                    "SELECT value FROM pipeline_state WHERE key = %s FOR UPDATE",
                    (lock_owner_key,),
                )
                owner_row = cur.fetchone()
                current_owner = owner_row["value"] if owner_row else None

                cur.execute(
                    "SELECT value FROM pipeline_state WHERE key = %s FOR UPDATE",
                    (lock_time_key,),
                )
                time_row = cur.fetchone()
                locked_at_str = time_row["value"] if time_row else None

                locked_at_time = None
                if locked_at_str:
                    try:
                        locked_at_time = datetime.fromisoformat(locked_at_str)
                        if locked_at_time.tzinfo is None:
                            locked_at_time = locked_at_time.replace(tzinfo=timezone.utc)
                    except ValueError:
                        try:
                            logger.warning(
                                f"Could not parse lock time string: {locked_at_str}. Assuming lock is invalid/orphaned."
                            )
                        except Exception:
                            pass
                        current_owner = None

                if current_owner:
                    if current_owner == lock_id:
                        try:
                            logger.warning(
                                f"Lock attempt by {lock_id} which claims to already hold the lock. Denying re-acquisition."
                            )
                        except Exception:
                            pass
                        conn.rollback()
                        return False

                    if locked_at_time and (
                        current_time_utc - locked_at_time
                    ) < timedelta(seconds=timeout_seconds):
                        try:
                            logger.info(
                                f"Pipeline is already locked by '{current_owner}'. Lock acquired at {locked_at_time}. Current time {current_time_utc}"
                            )
                        except Exception:
                            pass
                        conn.rollback()
                        return False
                    else:
                        try:
                            logger.warning(
                                f"Orphaned lock found (owner: '{current_owner}', locked_at: {locked_at_time}). Overriding."
                            )
                        except Exception:
                            pass

                update_sql = """
                    INSERT INTO pipeline_state (key, value, updated_at) VALUES (%s, %s, %s)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
                """
                cur.execute(update_sql, (lock_owner_key, lock_id, current_time_utc))
                cur.execute(
                    update_sql,
                    (lock_time_key, current_time_utc.isoformat(), current_time_utc),
                )

                conn.commit()
                try:
                    logger.info(
                        f"Pipeline lock acquired by '{lock_id}' at {current_time_utc.isoformat()}"
                    )
                except Exception:
                    pass
                return True

        except psycopg2.Error as e:
            if conn:
                conn.rollback()
            try:
                logger.error(
                    f"Database error during lock acquisition for '{lock_id}': {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(f"Database error during lock acquisition: {e}") from e
        except Exception as e:
            if conn:
                conn.rollback()
            try:
                logger.error(
                    f"Unexpected error during lock acquisition for '{lock_id}': {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(
                f"Unexpected error during lock acquisition for '{lock_id}': {e}"
            ) from e
        finally:
            if conn:
                conn.autocommit = True
                self.core._release_connection(conn)

    def release_pipeline_lock(self, lock_id: str) -> bool:
        """
        Releases the pipeline execution lock if held by the specified lock_id.
        """
        conn = None
        lock_owner_key = "pipeline_lock_owner"
        lock_time_key = "pipeline_locked_at"

        try:
            conn = self.core._get_connection()
            with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
                conn.autocommit = False

                cur.execute(
                    "SELECT value FROM pipeline_state WHERE key = %s FOR UPDATE",
                    (lock_owner_key,),
                )
                owner_row = cur.fetchone()
                current_owner = owner_row["value"] if owner_row else None

                if current_owner == lock_id:
                    update_sql = """
                        INSERT INTO pipeline_state (key, value, updated_at) VALUES (%s, %s, CURRENT_TIMESTAMP)
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = CURRENT_TIMESTAMP
                    """
                    cur.execute(update_sql, (lock_owner_key, None))
                    cur.execute(update_sql, (lock_time_key, None))
                    conn.commit()
                    try:
                        logger.info(f"Pipeline lock released by '{lock_id}'.")
                    except Exception:
                        pass
                    return True
                elif current_owner is None:
                    try:
                        logger.info(
                            f"Attempted to release lock by '{lock_id}', but no lock was held."
                        )
                    except Exception:
                        pass
                    conn.commit()
                    return True
                else:
                    try:
                        logger.warning(
                            f"Attempted to release lock by '{lock_id}', but it is held by '{current_owner}'."
                        )
                    except Exception:
                        pass
                    conn.rollback()
                    return False
        except psycopg2.Error as e:
            if conn:
                conn.rollback()
            try:
                logger.error(
                    f"Database error during lock release for '{lock_id}': {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(f"Database error during lock release: {e}") from e
        except Exception as e:
            if conn:
                conn.rollback()
            try:
                logger.error(
                    f"Unexpected error during lock release for '{lock_id}': {e}",
                    exc_info=True,
                )
            except Exception:
                pass
            raise QueryError(
                f"Unexpected error during lock release for '{lock_id}': {e}"
            ) from e
        finally:
            if conn:
                conn.autocommit = True
                self.core._release_connection(conn)

    # ========== Usage Monitoring ==========

    def store_api_usage_snapshot(
        self, remaining_cus: int, burn_rate_hph: Optional[float] = None
    ) -> None:
        """Store API usage snapshot for monitoring (append-only)."""
        query = """
            INSERT INTO api_usage_snapshots (ts, remaining_cus, burn_rate_hph)
            VALUES (NOW(), %s, %s)
        """
        self.core._execute_query(query, (remaining_cus, burn_rate_hph))

    def get_recent_usage_snapshots(self, hours: int = 6) -> List[Dict[str, Any]]:
        """Get usage snapshots from the last N hours for burn rate calculation."""
        query = """
            SELECT ts, remaining_cus, burn_rate_hph
            FROM api_usage_snapshots
            WHERE ts > NOW() - INTERVAL %s
            ORDER BY ts DESC
        """
        return self.core._execute_query(query, (f"{hours} hours",), fetch="all") or []

    # ========== State Floor Override Methods (FEAT-103) ==========

    async def get_pipeline_boost_flag(self, pool_address: str) -> Optional[datetime]:
        """
        Check if a pool has an active boost flag and return its expiry time.
        Returns None if no boost or boost is expired.
        """
        key = f"boost:{pool_address}"

        query = """
            SELECT value 
            FROM pipeline_state 
            WHERE key = %s 
            AND value IS NOT NULL
        """

        result = await self.core._execute_query_async(query, (key,), fetch="one")

        if not result or not result["value"]:
            return None

        try:
            boost_until = datetime.fromisoformat(result["value"])
            # Return the expiry time if still valid
            if boost_until > datetime.now(timezone.utc):
                return boost_until
            return None
        except (ValueError, TypeError):
            return None

    async def get_all_active_boosts(self) -> Dict[str, datetime]:
        """
        Get all active boost flags for monitoring/metrics.
        Returns dict of pool_address -> expiry_time.
        """
        query = """
            SELECT key, value
            FROM pipeline_state
            WHERE key LIKE 'boost:%'
            AND value IS NOT NULL
        """

        results = await self.core._execute_query_async(query, fetch="all")

        active_boosts = {}
        now = datetime.now(timezone.utc)

        for row in results:
            try:
                pool_address = row["key"][6:]  # Remove 'boost:' prefix
                boost_until = datetime.fromisoformat(row["value"])
                if boost_until > now:
                    active_boosts[pool_address] = boost_until
            except (ValueError, TypeError):
                continue

        return active_boosts

    def get_labeller_candidates(
        self,
        max_age_hours: int = 4,
        batch_size: int = 100,
        re_eval_interval_seconds: int = 60,
        use_resolved_risk_mint: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Get pools eligible for labelling.

        Criteria:
        - status = 'ACTIVE'
        - age < max_age_hours
        - Either: not yet evaluated (labels_evaluated_at IS NULL)
        - Or: young pool (< 1 hour) AND not evaluated recently

        Returns list of dicts with pool data needed for heuristic evaluation.
        """
        if use_resolved_risk_mint:
            role_filter = """
              AND COALESCE(p.pair_role_version, 0) = 1
              AND p.main_token_mint IS NOT NULL
            """
            base_mint_select = "p.base_mint"
            quote_mint_select = "p.quote_mint"
        else:
            # Preserve legacy parser-order semantics even after phase-0 dual-write.
            role_filter = """
              AND (
                  COALESCE(p.pair_role_version, 0) = 0
                  OR p.main_token_mint IS NOT NULL
              )
            """
            base_mint_select = "p.token1_address"
            quote_mint_select = "p.token2_address"

        query = f"""
            WITH earliest_discovery AS (
                SELECT
                    discovery.pool_id,
                    discovery.discovery_slot,
                    discovery.creator_wallet,
                    discovery.init_base_amount,
                    discovery.init_quote_amount
                FROM (
                    SELECT
                        pdl.pool_id,
                        pdl.discovery_slot,
                        pdl.creator_wallet,
                        pdl.init_base_amount,
                        pdl.init_quote_amount,
                        ROW_NUMBER() OVER (
                            PARTITION BY pdl.pool_id
                            ORDER BY pdl.discovered_at ASC
                        ) AS discovery_rank
                    FROM pool_discovery_log AS pdl
                ) AS discovery
                WHERE discovery.discovery_rank = 1
            )
            SELECT
                p.pool_address AS pool_id,
                p.program_id,
                p.main_token_mint,
                p.settlement_mint,
                p.main_token_side,
                p.settlement_side,
                p.pair_role_version,
                {base_mint_select} AS base_mint, 
                {quote_mint_select} AS quote_mint, 
                p.created_at,
                discovery.discovery_slot AS open_slot,
                discovery.creator_wallet,
                discovery.init_base_amount AS init_coin_amount,
                discovery.init_quote_amount AS init_pc_amount,
                quote_token.decimals AS quote_decimals
            FROM pools AS p
            LEFT JOIN earliest_discovery AS discovery
                ON discovery.pool_id = p.pool_address
            LEFT JOIN tokens AS quote_token
                ON quote_token.address = {quote_mint_select}
            WHERE p.status = 'ACTIVE'
              {role_filter}
              AND p.created_at > NOW() - (%s * INTERVAL '1 hour')
              AND (
                  p.labels_evaluated_at IS NULL
                  OR (
                      p.created_at > NOW() - INTERVAL '1 hour'
                      AND p.labels_evaluated_at < NOW() - (%s * INTERVAL '1 second')
                  )
              )
            ORDER BY p.created_at DESC
            LIMIT %s
        """

        try:
            results = self.core._execute_query(
                query,
                (max_age_hours, re_eval_interval_seconds, batch_size),
                fetch="all",
            )
            return results or []
        except Exception as e:
            try:
                logger.error(f"Failed to get labeller candidates: {e}")
            except Exception:
                pass
            return []

    def update_pool_labels(
        self,
        pool_id: str,
        labels: Dict[str, Optional[bool]],
        evidence: Dict[str, Any],
    ) -> bool:
        """
        Update label columns for a pool.

        Args:
            pool_id: Pool to update
            labels: Dict mapping label name to value (True/False/None)
                    Keys: same_block_coordination, supply_drain, supply_outside_pool,
                          high_initial_liquidity, post_inception_lp_add
            evidence: JSON-serializable dict with evaluation evidence

        Returns True if update succeeded.
        """
        import json

        query = """
            UPDATE pools
            SET 
                label_same_block_coordination = %s,
                label_supply_drain = %s,
                label_supply_outside_pool = %s,
                label_high_initial_liquidity = %s,
                label_post_inception_lp_add = %s,
                labels_evaluated_at = NOW(),
                labels_meta = %s
            WHERE pool_address = %s
        """

        try:
            params = (
                labels.get("same_block_coordination"),
                labels.get("supply_drain"),
                labels.get("supply_outside_pool"),
                labels.get("high_initial_liquidity"),
                labels.get("post_inception_lp_add"),
                json.dumps(evidence) if evidence else None,
                pool_id,
            )

            self.core._execute_query(query, params)
            return True
        except Exception as e:
            try:
                logger.error(f"Failed to update pool labels for {pool_id}: {e}")
            except Exception:
                pass
            return False
