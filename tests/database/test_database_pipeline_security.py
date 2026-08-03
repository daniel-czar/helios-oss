# tests/database/test_database_pipeline_security.py
"""
Tests for HELIOS-084: SQL injection prevention in update_pool_status_with_condition
"""

import pytest
from helios.database.pipeline import PipelineDataAccess, PoolStatusUpdateCondition
from helios.database.exceptions import QueryError


class _DummyCore:
    def __init__(self):
        self.calls = []

    def _execute_query(self, query, params=None, fetch=None, executemany_params=None):
        self.calls.append((query, tuple(params or ()), fetch))
        # Simulate 1 row updated
        return 1


def test_update_status_with_enum_condition_adds_static_predicate():
    core = _DummyCore()
    dao = PipelineDataAccess(core)
    dao.update_pool_status_with_condition(
        pool_address="POOL_X",
        new_status="EARLY_COOLDOWN",
        current_status="ACTIVE",
        condition=PoolStatusUpdateCondition.POTENTIALLY_ESTABLISHED_TRUE,
    )
    q, params, _ = core.calls[-1]
    assert "AND potentially_established = TRUE" in q
    assert params == ("EARLY_COOLDOWN", "POOL_X", "ACTIVE")


def test_update_status_with_legacy_whitelisted_string_is_accepted():
    core = _DummyCore()
    dao = PipelineDataAccess(core)
    dao.update_pool_status_with_condition(
        pool_address="POOL_Y",
        new_status="EARLY_COOLDOWN",
        current_status="ACTIVE",
        additional_condition="potentially_established = TRUE",  # legacy path
    )
    q, params, _ = core.calls[-1]
    assert "AND potentially_established = TRUE" in q
    assert params == ("EARLY_COOLDOWN", "POOL_Y", "ACTIVE")


def test_update_status_with_unknown_fragment_is_rejected():
    core = _DummyCore()
    dao = PipelineDataAccess(core)
    with pytest.raises(QueryError):
        dao.update_pool_status_with_condition(
            pool_address="POOL_Z",
            new_status="INACTIVE",
            current_status="EARLY_COOLDOWN",
            additional_condition="status='INACTIVE' OR TRUE;--",  # should fail
        )


def test_update_status_with_default_condition_has_no_extra_predicate():
    core = _DummyCore()
    dao = PipelineDataAccess(core)
    dao.update_pool_status_with_condition(
        pool_address="POOL_A",
        new_status="LATE_COOLDOWN",
        current_status="EARLY_COOLDOWN",
    )
    q, params, _ = core.calls[-1]
    assert "AND potentially_established = TRUE" not in q
    assert params == ("LATE_COOLDOWN", "POOL_A", "EARLY_COOLDOWN")


def test_update_status_with_empty_additional_condition():
    """Test that empty additional_condition is handled properly."""
    core = _DummyCore()
    dao = PipelineDataAccess(core)
    dao.update_pool_status_with_condition(
        pool_address="POOL_B",
        new_status="INACTIVE",
        current_status="LATE_COOLDOWN",
        additional_condition="",  # explicitly empty
    )
    q, params, _ = core.calls[-1]
    assert "AND potentially_established = TRUE" not in q
    assert params == ("INACTIVE", "POOL_B", "LATE_COOLDOWN")


def test_update_status_with_whitespace_variations():
    """Test that whitespace variations in legacy conditions are normalized."""
    core = _DummyCore()
    dao = PipelineDataAccess(core)

    # Different whitespace variations that should all normalize to the same thing
    variations = [
        "potentially_established = TRUE",
        "potentially_established=TRUE",
        "  potentially_established  =  TRUE  ",
        "potentially_established\t=\tTRUE",
    ]

    for variation in variations:
        core.calls.clear()  # Reset for each test
        dao.update_pool_status_with_condition(
            pool_address="POOL_C",
            new_status="INACTIVE",
            current_status="ACTIVE",
            additional_condition=variation,
        )
        q, params, _ = core.calls[-1]
        assert "AND potentially_established = TRUE" in q
        assert params == ("INACTIVE", "POOL_C", "ACTIVE")


def test_update_status_rejects_sql_injection_attempts():
    """Test various SQL injection attempts are rejected."""
    core = _DummyCore()
    dao = PipelineDataAccess(core)

    injection_attempts = [
        "1=1",
        "TRUE OR TRUE",
        "status='INACTIVE'; DROP TABLE pools;--",
        "potentially_established = TRUE OR 1=1",
        "potentially_established = TRUE AND status='INACTIVE'",
        "'; UPDATE pools SET status='INACTIVE' WHERE 1=1;--",
    ]

    for attempt in injection_attempts:
        with pytest.raises(QueryError) as exc_info:
            dao.update_pool_status_with_condition(
                pool_address="POOL_D",
                new_status="INACTIVE",
                current_status="ACTIVE",
                additional_condition=attempt,
            )
        assert "Unsafe condition" in str(exc_info.value)


def test_enum_condition_takes_precedence_over_additional_condition():
    """Test that when both enum and string conditions are provided, enum wins."""
    core = _DummyCore()
    dao = PipelineDataAccess(core)

    dao.update_pool_status_with_condition(
        pool_address="POOL_E",
        new_status="INACTIVE",
        current_status="ACTIVE",
        additional_condition="this should be ignored",
        condition=PoolStatusUpdateCondition.POTENTIALLY_ESTABLISHED_TRUE,
    )

    q, params, _ = core.calls[-1]
    assert "AND potentially_established = TRUE" in q
    assert params == ("INACTIVE", "POOL_E", "ACTIVE")


def test_none_enum_condition():
    """Test explicit NONE enum condition."""
    core = _DummyCore()
    dao = PipelineDataAccess(core)

    dao.update_pool_status_with_condition(
        pool_address="POOL_F",
        new_status="INACTIVE",
        current_status="ACTIVE",
        condition=PoolStatusUpdateCondition.NONE,
    )

    q, params, _ = core.calls[-1]
    assert "AND potentially_established = TRUE" not in q
    assert params == ("INACTIVE", "POOL_F", "ACTIVE")
