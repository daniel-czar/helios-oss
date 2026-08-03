from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch

from prometheus_client import CollectorRegistry, REGISTRY, generate_latest

from helios.monitoring import metrics_base
from helios.scam_gate.observability import ScamGateObservability
from helios.scam_gate.predicates import (
    FrontierScamGateRuleSql,
    LABEL_BLACKLISTED_CREATOR,
    LABEL_SUPPLY_OUTSIDE_POOL,
)


def _reset_metrics_base_state() -> None:
    with metrics_base._factory_lock:
        metrics_base._factory_cache.clear()
        metrics_base._factory_conflicts_logged.clear()
    metrics_base._collectors_registered = False
    metrics_base._collectors_registered_by_registry.clear()


def _metric_value(prefix: str) -> float:
    text = generate_latest(REGISTRY).decode()
    for line in text.splitlines():
        if line.startswith(prefix + " "):
            return float(line.split()[-1])
    return 0.0


def test_observability_updates_metrics_from_serving_snapshot(
    reset_prometheus_registry,
) -> None:
    helper = ScamGateObservability(
        "prediction",
        logging.getLogger("test"),
        expose_blacklist_size_gauge=True,
    )
    rule_columns = (
        FrontierScamGateRuleSql(
            label_type=LABEL_BLACKLISTED_CREATOR,
            alias="creator_blacklist_hit",
            sql="TRUE",
        ),
        FrontierScamGateRuleSql(
            label_type=LABEL_SUPPLY_OUTSIDE_POOL,
            alias="supply_outside_pool_hit",
            sql="TRUE",
        ),
    )
    rows = [
        {
            "pool_address": "pool_blocked",
            "creator_wallet": "wallet_a",
            "missing_discovery_data": False,
            "creator_blacklist_hit": True,
            "supply_outside_pool_hit": False,
        },
        {
            "pool_address": "pool_fail_open",
            "creator_wallet": None,
            "missing_discovery_data": True,
            "creator_blacklist_hit": False,
            "supply_outside_pool_hit": False,
        },
        {
            "pool_address": "pool_passed",
            "creator_wallet": "wallet_b",
            "missing_discovery_data": False,
            "creator_blacklist_hit": False,
            "supply_outside_pool_hit": False,
        },
    ]

    helper.observe_serving_snapshot(
        rows,
        rule_columns,
        "2026-04-25-v1",
        selected_candidate_pool_ids={"pool_passed"},
    )
    helper.set_active_blacklist_size(42)

    assert (
        _metric_value(
            'helios_prediction_scam_gate_rule_hits_total{rule="blacklisted_creator",surface="serving"}'
        )
        == 1.0
    )
    assert (
        _metric_value(
            'helios_prediction_scam_gate_missing_discovery_skip_total{surface="serving"}'
        )
        == 1.0
    )
    assert (
        _metric_value('helios_prediction_scam_gate_pass_total{surface="serving"}')
        == 1.0
    )
    assert _metric_value("helios_prediction_scam_gate_active_blacklist_size") == 42.0


def test_observability_logs_multi_rule_serving_blocks_once_and_counts_each_rule(
    reset_prometheus_registry,
    caplog,
) -> None:
    logger = logging.getLogger("test_multi_rule")
    helper = ScamGateObservability("prediction", logger)
    rule_columns = (
        FrontierScamGateRuleSql(
            label_type=LABEL_BLACKLISTED_CREATOR,
            alias="creator_blacklist_hit",
            sql="TRUE",
        ),
        FrontierScamGateRuleSql(
            label_type=LABEL_SUPPLY_OUTSIDE_POOL,
            alias="supply_outside_pool_hit",
            sql="TRUE",
        ),
    )
    rows = [
        {
            "pool_address": "pool_multi_rule",
            "creator_wallet": "wallet_multi",
            "missing_discovery_data": False,
            "creator_blacklist_hit": True,
            "supply_outside_pool_hit": True,
        },
        {
            "pool_address": "pool_selected",
            "creator_wallet": "wallet_selected",
            "missing_discovery_data": False,
            "creator_blacklist_hit": False,
            "supply_outside_pool_hit": False,
        },
        {
            "pool_address": "pool_not_selected",
            "creator_wallet": "wallet_not_selected",
            "missing_discovery_data": False,
            "creator_blacklist_hit": False,
            "supply_outside_pool_hit": False,
        },
    ]

    with caplog.at_level(logging.INFO):
        helper.observe_serving_snapshot(
            rows,
            rule_columns,
            "2026-04-25-v1",
            selected_candidate_pool_ids={"pool_selected"},
        )

    assert (
        _metric_value(
            'helios_prediction_scam_gate_rule_hits_total{rule="blacklisted_creator",surface="serving"}'
        )
        == 1.0
    )
    assert (
        _metric_value(
            'helios_prediction_scam_gate_rule_hits_total{rule="supply_outside_pool",surface="serving"}'
        )
        == 1.0
    )
    assert (
        _metric_value('helios_prediction_scam_gate_pass_total{surface="serving"}')
        == 1.0
    )
    assert (
        "SCAM_GATE_BLOCK surface=serving pool_id=pool_multi_rule "
        "creator_wallet=wallet_multi rules=blacklisted_creator,supply_outside_pool"
    ) in caplog.text
    assert (
        "SCAM_GATE_SUMMARY surface=serving evaluated=3 returned_candidates=1 "
        "passed=1 blocked=1 fail_open_missing_discovery=0"
    ) in caplog.text


def test_observability_swallows_metric_and_logger_failures(
    reset_prometheus_registry,
) -> None:
    broken_logger = MagicMock(spec=logging.Logger)
    broken_logger.warning.side_effect = RuntimeError("warning logger down")
    broken_logger.info.side_effect = RuntimeError("info logger down")

    helper = ScamGateObservability(
        "prediction",
        broken_logger,
        expose_blacklist_size_gauge=True,
    )
    helper._rule_hits = MagicMock()
    helper._rule_hits.labels.side_effect = RuntimeError("metric down")
    helper._passes = MagicMock()
    helper._passes.labels.side_effect = RuntimeError("metric down")
    helper._missing_discovery_skips = MagicMock()
    helper._missing_discovery_skips.labels.side_effect = RuntimeError("metric down")
    helper._active_blacklist_size = MagicMock()
    helper._active_blacklist_size.set.side_effect = RuntimeError("metric down")

    helper.observe_rule_hits("serving", [LABEL_BLACKLISTED_CREATOR])
    helper.observe_passes("serving", 2)
    helper.observe_missing_discovery_skip("serving", 1)
    helper.set_active_blacklist_size(7)
    helper.log_observability_query_failure("serving", "QueryError")
    helper.log_blacklist_size_unavailable(
        surface="serving",
        blacklist_version="2026-04-25-v1",
        error_type="QueryError",
    )
    helper.observe_evidence_detections(
        pool_id="pool_a",
        creator_wallet="wallet_a",
        label_types=[LABEL_BLACKLISTED_CREATOR],
    )


def test_evidence_hit_logs_are_deduped_until_ttl_expires(
    reset_prometheus_registry,
) -> None:
    logger = MagicMock(spec=logging.Logger)
    helper = ScamGateObservability("prediction", logger)

    with patch(
        "helios.scam_gate.observability.time.monotonic",
        side_effect=[1000.0, 1001.0, 1901.0],
    ):
        helper.observe_evidence_detections(
            pool_id="pool_a",
            creator_wallet="wallet_a",
            label_types=[LABEL_BLACKLISTED_CREATOR],
        )
        helper.observe_evidence_detections(
            pool_id="pool_a",
            creator_wallet="wallet_a",
            label_types=[LABEL_BLACKLISTED_CREATOR],
        )
        helper.observe_evidence_detections(
            pool_id="pool_a",
            creator_wallet="wallet_a",
            label_types=[LABEL_BLACKLISTED_CREATOR],
        )

    assert logger.info.call_count == 2


def test_rpc_observability_does_not_register_blacklist_size_gauge(
    reset_prometheus_registry,
) -> None:
    """RPC-side instances must not expose `helios_rpc_scam_gate_active_blacklist_size`."""
    helper = ScamGateObservability("rpc", logging.getLogger("test_rpc"))

    helper.set_active_blacklist_size(123)

    text = generate_latest(REGISTRY).decode()
    assert "helios_rpc_scam_gate_active_blacklist_size" not in text


def test_prediction_observability_registers_blacklist_size_gauge_when_opted_in(
    reset_prometheus_registry,
) -> None:
    """Prediction-side instances must expose and update the gauge when opted in."""
    helper = ScamGateObservability(
        "prediction",
        logging.getLogger("test_pred"),
        expose_blacklist_size_gauge=True,
    )

    helper.set_active_blacklist_size(7)

    assert _metric_value("helios_prediction_scam_gate_active_blacklist_size") == 7.0


def test_prediction_observability_respects_disabled_mode() -> None:
    registry = CollectorRegistry()

    with patch("helios.monitoring.metrics_base.REGISTRY", new=registry):
        _reset_metrics_base_state()
        metrics_base.init_metrics("prediction", enabled=False)
        helper = ScamGateObservability(
            "prediction",
            logging.getLogger("test_disabled"),
            expose_blacklist_size_gauge=True,
        )

        helper.observe_rule_hits("serving", [LABEL_BLACKLISTED_CREATOR])
        helper.observe_passes("serving", 2)
        helper.observe_missing_discovery_skip("serving", 1)
        helper.set_active_blacklist_size(5)

        assert helper._rule_hits.__class__.__name__ == "_NoOpCounter"
        assert helper._passes.__class__.__name__ == "_NoOpCounter"
        assert helper._missing_discovery_skips.__class__.__name__ == "_NoOpCounter"
        assert helper._active_blacklist_size is not None
        assert helper._active_blacklist_size.__class__.__name__ == "_NoOpGauge"
        assert generate_latest(registry).decode() == ""

    _reset_metrics_base_state()


def test_rpc_observability_respects_disabled_mode() -> None:
    registry = CollectorRegistry()

    with patch("helios.monitoring.metrics_base.REGISTRY", new=registry):
        _reset_metrics_base_state()
        metrics_base.init_metrics("rpc", enabled=False)
        helper = ScamGateObservability(
            "rpc",
            logging.getLogger("test_disabled_rpc"),
        )

        helper.observe_rule_hits("evidence", [LABEL_BLACKLISTED_CREATOR])
        helper.observe_passes("serving", 1)
        helper.observe_missing_discovery_skip("serving", 1)

        assert helper._rule_hits.__class__.__name__ == "_NoOpCounter"
        assert helper._passes.__class__.__name__ == "_NoOpCounter"
        assert helper._missing_discovery_skips.__class__.__name__ == "_NoOpCounter"
        assert helper._active_blacklist_size is None
        assert generate_latest(registry).decode() == ""

    _reset_metrics_base_state()
