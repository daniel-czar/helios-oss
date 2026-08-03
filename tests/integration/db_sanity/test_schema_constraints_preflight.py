# Safe, read-only checks. Skips unless RUN_DB_SANITY=1 and DATABASE_URL exists.
# How to use: source .venv/bin/activate && RUN_DB_SANITY=1 pytest -q tests/integration/db_sanity/test_schema_constraints_preflight.py -q

import os
import pytest

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_required_tables_and_constraints_exist():
    """Production DB preflight: verify required tables and uniqueness constraints.

    Safe, read-only checks. Skips unless RUN_DB_SANITY=1 and critical envs exist.
    """
    if os.getenv("RUN_DB_SANITY") != "1":
        pytest.skip("RUN_DB_SANITY!=1; skipping production DB sanity checks")

    if not os.getenv("DATABASE_URL"):
        pytest.skip("Missing DATABASE_URL; skipping DB sanity checks")

    from helios.config import AppConfig
    from helios.database.core import DbCore

    cfg = AppConfig()
    core = DbCore(cfg.DATABASE_URL, cfg)

    try:
        # Required tables across prediction and trading layers
        required_tables = [
            "pools",
            "pool_timeseries",
            "volume_windows_15s",
            "predictions_outbox",
            "open_positions",
            "executed_trades",
            "trading_bankroll",
            "execution_intents",
            "pipeline_state",
        ]

        for t in required_tables:
            row = await core._execute_query_async(
                "SELECT to_regclass(%s) AS r",
                (f"public.{t}",),
                fetch="one",
            )
            assert row and row.get("r") is not None, f"Missing table: {t}"

        # Uniqueness constraints used by services
        async def assert_unique(table: str, column: str):
            q = """
                SELECT COUNT(*) AS cnt
                FROM information_schema.table_constraints tc
                JOIN information_schema.constraint_column_usage ccu
                  ON tc.constraint_name = ccu.constraint_name
                WHERE tc.table_name = %s
                  AND tc.constraint_type IN ('UNIQUE','PRIMARY KEY')
                  AND ccu.column_name = %s
                """
            row = await core._execute_query_async(q, (table, column), fetch="one")
            assert row and int(row["cnt"]) >= 1, f"Missing unique on {table}.{column}"

        await assert_unique("predictions_outbox", "pool_address")
        await assert_unique("open_positions", "tx_sig_entry")
        await assert_unique("executed_trades", "tx_sig")
        await assert_unique("execution_intents", "intent_id")

        # Column existence for the canonical direct-exit path, with optional
        # legacy enrichment support.
        cols = await core._execute_query_async(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = 'open_positions'
              AND column_name = ANY(%s)
            """,
            (["target_multiple", "max_hold_hours", "payout_bucket"],),
            fetch="all",
        )
        present = {row["column_name"] for row in (cols or [])}
        required_columns = {"target_multiple", "max_hold_hours"}
        if cfg.TRADING_USE_LEGACY_EXIT_ENRICHMENT:
            required_columns.add("payout_bucket")
        assert required_columns.issubset(
            present
        ), "Missing required columns on open_positions"

        executed_trade_cols = await core._execute_query_async(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = 'executed_trades'
              AND column_name = ANY(%s)
            """,
            (["input_mint", "output_mint"],),
            fetch="all",
        )
        executed_trade_present = {
            row["column_name"] for row in (executed_trade_cols or [])
        }
        assert {"input_mint", "output_mint"}.issubset(
            executed_trade_present
        ), "Missing required durable mint columns on executed_trades"

        pred_cols = await core._execute_query_async(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = 'predictions_outbox'
              AND column_name = ANY(%s)
            """,
            (["entry_liquidity_usd", "queue_disposition"],),
            fetch="all",
        )
        pred_present = {row["column_name"] for row in (pred_cols or [])}
        assert "entry_liquidity_usd" in pred_present
        assert "queue_disposition" in pred_present

        pool_role_cols = await core._execute_query_async(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = 'pools'
              AND column_name = ANY(%s)
            """,
            (
                [
                    "main_token_mint",
                    "settlement_mint",
                    "main_token_side",
                    "settlement_side",
                    "pair_role_version",
                    "base_mint",
                    "quote_mint",
                ],
            ),
            fetch="all",
        )
        pool_role_present = {row["column_name"] for row in (pool_role_cols or [])}
        assert {
            "main_token_mint",
            "settlement_mint",
            "main_token_side",
            "settlement_side",
            "pair_role_version",
            "base_mint",
            "quote_mint",
        }.issubset(pool_role_present), "Missing required phase-0 pool-role columns"

        pool_role_constraints = await core._execute_query_async(
            """
            SELECT conname
            FROM pg_constraint
            WHERE conname = ANY(%s)
            """,
            (
                [
                    "ck_pools_pair_role_version_domain",
                    "ck_pools_main_token_side_raw_match",
                    "ck_pools_settlement_side_raw_match",
                    "ck_pools_pair_role_v1_shape",
                ],
            ),
            fetch="all",
        )
        present_constraints = {row["conname"] for row in (pool_role_constraints or [])}
        assert {
            "ck_pools_pair_role_version_domain",
            "ck_pools_main_token_side_raw_match",
            "ck_pools_settlement_side_raw_match",
            "ck_pools_pair_role_v1_shape",
        }.issubset(
            present_constraints
        ), "Missing required phase-0 pool-role constraints"
    finally:
        core.close_pool()
