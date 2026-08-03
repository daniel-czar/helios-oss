from datetime import datetime, timezone
from types import SimpleNamespace

import psycopg2.extras

from helios.database.pipeline import PipelineDataAccess


class FakeCore:
    def __init__(self):
        self.last_query = None
        self.last_params = None
        self.last_bulk = None
        self.batch_size_pool_timeseries = 100
        self.batch_size_token_timeseries = 100
        self.batch_size_authority_events = 100

    # Simulate SELECT/UPSERT execution APIs used by PipelineDataAccess
    def _execute_query(self, sql, params, fetch=None):
        self.last_query = sql
        self.last_params = params
        # Provide canned responses for specific simple queries in tests
        if "SELECT address, decimals FROM tokens" in sql:
            return [{"address": "A", "decimals": 6}, {"address": "B", "decimals": None}]
        if fetch == "one":
            return {"value": "v"}
        return []

    def _execute_bulk_insert_optimized(
        self, query_template, data_list, operation_name, batch_size
    ):
        self.last_bulk = SimpleNamespace(
            query=query_template, data=data_list, op=operation_name
        )
        return True

    def _execute_bulk_upsert_with_results(self, query, values, use_dict_cursor=False):
        self.last_bulk = SimpleNamespace(query=query, data=values, op="upsert")
        # Echo back each row as a dict to simulate RETURNING rows
        return [{"address": v[0]} for v in values]


def test_store_pool_timeseries_batch_uses_rpc_collection_method(monkeypatch):
    core = FakeCore()
    dal = PipelineDataAccess(core)
    now = datetime.now(timezone.utc)
    rows = [
        {"pool_address": "P1", "timestamp": now, "collection_method": "rpc"},
        {"pool_address": "P2", "timestamp": now, "collection_method": "rpc"},
    ]

    # Provide a minimal connection/cursor pair for execute_values-based implementation
    class _Cur:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _Conn:
        def cursor(self, cursor_factory=None):
            return _Cur()

        def commit(self):
            pass

    core._get_connection = lambda: _Conn()
    core._release_connection = lambda conn: None

    captured = {}

    def _fake_execute_values(cur, query, data, page_size=None):
        # Capture the query and data exactly as passed by DAL
        captured["query"] = query
        captured["data"] = data
        core.last_bulk = SimpleNamespace(query=query, data=data, op="pool_timeseries")

    monkeypatch.setattr(psycopg2.extras, "execute_values", _fake_execute_values)

    ok = dal.store_pool_timeseries_batch(rows)
    assert ok is True
    # Verify data sent to "core" contains 'rpc' in the proper tuple index
    # INSERT columns order: ... slot(8), tx_count(9), unique_traders_15s(10), collection_method(11), ...
    assert core.last_bulk.op == "pool_timeseries"
    for rec in core.last_bulk.data:
        assert rec[11] == "rpc"


def test_update_token_decimals_bulk_sanitizes_and_upserts():
    core = FakeCore()
    dal = PipelineDataAccess(core)
    updates = [("A", 6), ("B", 0), ("C", 25), ("", 9), ("D", "x"), ("E", 9)]
    n = dal.update_token_decimals_bulk(updates)
    # Valid updates: A(6), E(9)
    assert n == 2
    assert [a for a, _ in core.last_bulk.data] == ["A", "E"]


def test_get_token_decimals_batch_dedup_and_error_path(monkeypatch):
    core = FakeCore()
    dal = PipelineDataAccess(core)
    out = dal.get_token_decimals_batch(["A", "B", "A"])  # dedup
    assert out == {"A": 6, "B": 0}  # None -> 0

    # Force error: patch core to raise and ensure {} returned
    def _raise(*a, **k):
        raise Exception("boom")

    core._execute_query = _raise
    out2 = dal.get_token_decimals_batch(["Z"])  # returns {}
    assert out2 == {}


def test_pipeline_state_get_set_roundtrip():
    core = FakeCore()
    dal = PipelineDataAccess(core)
    # get value
    v = dal.get_pipeline_state_value("key")
    assert v == "v"
    # set value explicitly
    ok = dal.set_pipeline_state_value("key", "v2", datetime.now(timezone.utc))
    assert ok is True
    assert "pipeline_state" in core.last_query


def test_store_discovered_pools_accepts_dataclass_and_dict():
    core = FakeCore()
    dal = PipelineDataAccess(core)
    now = datetime.now(timezone.utc)
    # Use dict-like rows (simulate DiscoveredPoolEnhanced shape minimally)
    pools = [
        {
            "pool_id": "P1",
            "program_id": "RAY",
            "init_tx": "sig1",
            "open_slot": 1,
            "open_time": now,
            "discovered_at": now,
            "base_mint": "B1",
            "quote_mint": "Q1",
            "base_vault": "VB1",
            "quote_vault": "VQ1",
            "lp_mint": "LP",
            "init_base_amount": 1,
            "init_quote_amount": 2,
            "creation_fee": 0,
            "market_id": "M",
            "creator_wallet": "W",
            "validation_status": SimpleNamespace(value="valid"),
            "validation_errors": [],
        }
    ]
    n = dal.store_discovered_pools(pools)
    assert n == 1
    assert core.last_bulk.op == "pool_discovery"
    # discovery_method should be 'websocket' in the VALUES tuples
    assert core.last_bulk.data[0][3] == "websocket"


def test_update_pools_last_collection_ts_and_bulk(monkeypatch):
    core = FakeCore()
    dal = PipelineDataAccess(core)
    ts = datetime.now(timezone.utc)
    # Simple ANY update path
    dal.update_pools_last_collection_ts(["P1", "P2"], ts)
    # FakeCore returns [] so len([])=0; structurally, it executed a query
    assert core.last_query.strip().startswith("UPDATE pools")
    # Bulk path: patch execute_values to capture values and simulate return
    captured = {}

    def _fake_execute_values(cur, query, data, template=None):
        captured["query"] = query
        captured["data"] = data
        # Simulate cur.fetchall result
        cur._rows = [(1,), (1,)]

    # Fake connection/cursor
    class _Cur:
        def __init__(self):
            self._rows = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def fetchall(self):
            return self._rows

    class _Conn:
        def __init__(self):
            self.autocommit = True
            self.committed = False

        def cursor(self):
            return _Cur()

        def commit(self):
            self.committed = True

    core._get_connection = lambda: _Conn()
    core._release_connection = lambda conn: None
    import psycopg2.extras as _extras

    monkeypatch.setattr(_extras, "execute_values", _fake_execute_values)
    count = dal.update_pools_last_collection_ts_bulk([("P1", ts), ("P2", ts)])
    assert count == 2
    assert "UPDATE pools" in captured["query"]
    assert captured["data"][0][0] == "P1"


def test_acquire_and_release_pipeline_lock(monkeypatch):
    core = FakeCore()
    dal = PipelineDataAccess(core)

    # Fake connection/cursor pipeline
    class _Cur:
        def __init__(self, rows):
            self._rows = rows
            self._i = 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, q, p):
            pass

        def fetchone(self):
            # Return sequential results for owner and time
            if self._i == 0:
                self._i += 1
                return self._rows.get("owner")
            else:
                return self._rows.get("time")

    class _Conn:
        def __init__(self, rows):
            self.rows = rows
            self.autocommit = True
            self.committed = False
            self.rolled = False

        def cursor(self, cursor_factory=None):
            return _Cur(self.rows)

        def commit(self):
            self.committed = True

        def rollback(self):
            self.rolled = True

    core._release_connection = lambda conn: None
    # Case 1: no owner/time -> acquire
    core._get_connection = lambda: _Conn({"owner": None, "time": None})
    ok = dal.acquire_pipeline_lock("worker-1", datetime.now(timezone.utc), 60)
    assert ok is True
    # Case 2: owner exists and not expired -> deny
    now = datetime.now(timezone.utc)
    core._get_connection = lambda: _Conn(
        {"owner": {"value": "other"}, "time": {"value": now.isoformat()}}
    )
    ok2 = dal.acquire_pipeline_lock("worker-2", now, 300)
    assert ok2 is False
    # Release lock held by someone else -> False; by None -> True
    # For release, it compares owner; simulate held by other
    core._get_connection = lambda: _Conn({"owner": {"value": "not-me"}})
    released = dal.release_pipeline_lock("me")
    assert released is False
    # Simulate no lock
    core._get_connection = lambda: _Conn({"owner": None})
    released2 = dal.release_pipeline_lock("any")
    assert released2 is True
