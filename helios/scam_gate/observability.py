"""Best-effort scam-gate metrics and structured logging helpers."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection, Sequence

from helios.monitoring.metrics_base import GaugeMetricProtocol, init_metrics
from helios.scam_gate.predicates import (
    LABEL_BLACKLISTED_CREATOR,
    LABEL_SAME_SLOT_COORDINATED,
    LABEL_SAME_SLOT_WHALE,
    LABEL_SUPPLY_OUTSIDE_POOL,
    FrontierScamGateRuleSql,
)

_RULE_LABELS = {
    LABEL_BLACKLISTED_CREATOR: "blacklisted_creator",
    LABEL_SUPPLY_OUTSIDE_POOL: "supply_outside_pool",
    LABEL_SAME_SLOT_WHALE: "same_slot_whale",
    LABEL_SAME_SLOT_COORDINATED: "same_slot_coordinated",
}
_SURFACE_SERVING = "serving"
_SURFACE_EVIDENCE = "evidence"
_EVENT_DEDUP_TTL_SECONDS = 900.0
_MAX_RECENT_EVENT_KEYS = 4096


def _log_best_effort(
    logger: logging.Logger,
    method_name: str,
    message: str,
    *args: object,
    exc_info: object | None = None,
) -> None:
    """Emit a log message without letting logger failures escape."""
    try:
        method = getattr(logger, method_name)
        if exc_info is None:
            method(message, *args)
        else:
            method(message, *args, exc_info=exc_info)
    except Exception:
        pass


class ScamGateObservability:
    """Shared low-cardinality metrics and bounded structured logs."""

    def __init__(
        self,
        service_name: str,
        logger: logging.Logger,
        *,
        expose_blacklist_size_gauge: bool = False,
    ) -> None:
        self._logger = logger
        self._recent_event_keys: dict[tuple[str, ...], float] = {}
        factory = init_metrics(service_name)
        self._active_blacklist_size: GaugeMetricProtocol | None
        self._rule_hits = factory.mk_counter(
            "scam_gate_rule_hits_total",
            "Scam-gate rule hits observed during evaluation",
            labelnames=("rule", "surface"),
        )
        self._passes = factory.mk_counter(
            "scam_gate_pass_total",
            "Clean scam-gate candidates returned to prediction after serving-path filtering",
            labelnames=("surface",),
        )
        self._missing_discovery_skips = factory.mk_counter(
            "scam_gate_missing_discovery_skip_total",
            "Scam-gate evaluations that failed open because discovery data was missing",
            labelnames=("surface",),
        )
        # Only the prediction service owns the canonical "active blacklist size"
        # signal; other surfaces (e.g. the RPC labeller) would expose a gauge
        # that is stuck at 0 because they never refresh it.
        if expose_blacklist_size_gauge:
            self._active_blacklist_size = factory.mk_gauge(
                "scam_gate_active_blacklist_size",
                "Wallet count for the active scam blacklist version in the current service context",
            )
        else:
            self._active_blacklist_size = None

    def observe_serving_snapshot(
        self,
        rows: Sequence[dict[str, object]],
        rule_columns: Sequence[FrontierScamGateRuleSql],
        active_blacklist_version: str,
        *,
        selected_candidate_pool_ids: Collection[str] | None = None,
    ) -> None:
        """Record serving-path metrics and structured logs from one snapshot query."""
        if not rows:
            return

        selected_candidate_ids = set(selected_candidate_pool_ids or ())
        passed = 0
        returned_candidates = 0
        blocked = 0
        missing_discovery = 0
        for row in rows:
            pool_id = self._string_or_dash(row.get("pool_address"))
            creator_wallet = self._optional_string(row.get("creator_wallet"))
            is_selected_candidate = pool_id in selected_candidate_ids
            hit_rules = [
                rule.label_type for rule in rule_columns if bool(row.get(rule.alias))
            ]

            if hit_rules:
                blocked += 1
                self.observe_rule_hits(_SURFACE_SERVING, hit_rules)
                blacklist_version = (
                    active_blacklist_version
                    if LABEL_BLACKLISTED_CREATOR in hit_rules
                    else None
                )
                self._log_block(
                    surface=_SURFACE_SERVING,
                    pool_id=pool_id,
                    creator_wallet=creator_wallet,
                    rules=hit_rules,
                    blacklist_version=blacklist_version,
                )
                continue

            if bool(row.get("missing_discovery_data")):
                missing_discovery += 1
                if is_selected_candidate:
                    returned_candidates += 1
                self.observe_missing_discovery_skip(_SURFACE_SERVING)
                self._log_fail_open_missing_discovery(
                    surface=_SURFACE_SERVING,
                    pool_id=pool_id,
                )
                continue

            if is_selected_candidate:
                returned_candidates += 1
                passed += 1

        if passed > 0:
            self.observe_passes(_SURFACE_SERVING, passed)

        self._log_summary(
            surface=_SURFACE_SERVING,
            evaluated=len(rows),
            returned_candidates=returned_candidates,
            passed=passed,
            blocked=blocked,
            missing_discovery=missing_discovery,
        )

    def observe_evidence_detections(
        self,
        *,
        pool_id: str,
        creator_wallet: str | None,
        label_types: Sequence[str],
    ) -> None:
        """Record evidence-plane detections after the labeller finishes its primary work."""
        if not label_types:
            return

        self.observe_rule_hits(_SURFACE_EVIDENCE, label_types)
        normalized_rules = sorted(
            {self._normalize_rule_label(label) for label in label_types}
        )
        dedupe_key = ("evidence_hit", pool_id, ",".join(normalized_rules))
        if not self._should_emit(dedupe_key):
            return

        _log_best_effort(
            self._logger,
            "info",
            "SCAM_GATE_EVIDENCE_HIT surface=%s pool_id=%s creator_wallet=%s rules=%s",
            _SURFACE_EVIDENCE,
            pool_id,
            creator_wallet or "-",
            ",".join(normalized_rules),
        )

    def observe_rule_hits(self, surface: str, label_types: Sequence[str]) -> None:
        """Increment the per-rule hit counter for the given bounded surface."""
        normalized_surface = self._normalize_surface(surface)
        for label_type in label_types:
            normalized_rule = self._normalize_rule_label(label_type)

            def _increment_rule_hit(
                surface_value: str = normalized_surface,
                rule_value: str = normalized_rule,
            ) -> None:
                self._rule_hits.labels(
                    surface=surface_value,
                    rule=rule_value,
                ).inc()

            self._metric_best_effort(
                f"scam gate rule hit ({normalized_surface}:{normalized_rule})",
                _increment_rule_hit,
            )

    def observe_passes(self, surface: str, count: int = 1) -> None:
        """Increment the clean returned-candidate counter for a bounded surface."""
        if count <= 0:
            return
        normalized_surface = self._normalize_surface(surface)

        def _increment_pass(observed_count: int = count) -> None:
            self._passes.labels(surface=normalized_surface).inc(observed_count)

        self._metric_best_effort(
            f"scam gate pass ({normalized_surface})",
            _increment_pass,
        )

    def observe_missing_discovery_skip(self, surface: str, count: int = 1) -> None:
        """Increment the fail-open missing-discovery counter for a bounded surface."""
        if count <= 0:
            return
        normalized_surface = self._normalize_surface(surface)

        def _increment_missing_discovery(observed_count: int = count) -> None:
            self._missing_discovery_skips.labels(surface=normalized_surface).inc(
                observed_count
            )

        self._metric_best_effort(
            f"scam gate missing discovery skip ({normalized_surface})",
            _increment_missing_discovery,
        )

    def set_active_blacklist_size(self, count: int) -> None:
        """Update the active blacklist-size gauge if this surface owns it."""
        gauge = self._active_blacklist_size
        if gauge is None:
            return
        safe_count = max(0, int(count))

        def _set_blacklist_size() -> None:
            gauge.set(safe_count)

        self._metric_best_effort(
            "scam gate active blacklist size",
            _set_blacklist_size,
        )

    def log_observability_query_failure(self, surface: str, error_type: str) -> None:
        """Warn when the best-effort serving snapshot query cannot run."""
        normalized_surface = self._normalize_surface(surface)
        dedupe_key = ("observability_query_failure", normalized_surface, error_type)
        if not self._should_emit(dedupe_key):
            return

        _log_best_effort(
            self._logger,
            "warning",
            "SCAM_GATE_OBSERVABILITY_QUERY_FAILED surface=%s error_type=%s",
            normalized_surface,
            error_type,
        )

    def log_blacklist_size_unavailable(
        self,
        *,
        surface: str,
        blacklist_version: str,
        error_type: str,
    ) -> None:
        """Warn when the best-effort active-blacklist-size query cannot run."""
        normalized_surface = self._normalize_surface(surface)
        dedupe_key = (
            "blacklist_size_unavailable",
            normalized_surface,
            blacklist_version or "-",
            error_type,
        )
        if not self._should_emit(dedupe_key):
            return

        _log_best_effort(
            self._logger,
            "warning",
            "SCAM_GATE_BLACKLIST_SIZE_UNAVAILABLE surface=%s blacklist_version=%s error_type=%s",
            normalized_surface,
            blacklist_version or "-",
            error_type,
        )

    def _log_block(
        self,
        *,
        surface: str,
        pool_id: str,
        creator_wallet: str | None,
        rules: Sequence[str],
        blacklist_version: str | None,
    ) -> None:
        normalized_surface = self._normalize_surface(surface)
        normalized_rules = sorted({self._normalize_rule_label(rule) for rule in rules})
        dedupe_key = ("block", normalized_surface, pool_id, ",".join(normalized_rules))
        if not self._should_emit(dedupe_key):
            return

        _log_best_effort(
            self._logger,
            "info",
            "SCAM_GATE_BLOCK surface=%s pool_id=%s creator_wallet=%s rules=%s blacklist_version=%s",
            normalized_surface,
            pool_id,
            creator_wallet or "-",
            ",".join(normalized_rules),
            blacklist_version or "-",
        )

    def _log_fail_open_missing_discovery(self, *, surface: str, pool_id: str) -> None:
        normalized_surface = self._normalize_surface(surface)
        dedupe_key = ("fail_open_missing_discovery", normalized_surface, pool_id)
        if not self._should_emit(dedupe_key):
            return

        _log_best_effort(
            self._logger,
            "warning",
            "SCAM_GATE_FAIL_OPEN surface=%s pool_id=%s reason=missing_discovery_data",
            normalized_surface,
            pool_id,
        )

    def _log_summary(
        self,
        *,
        surface: str,
        evaluated: int,
        returned_candidates: int,
        passed: int,
        blocked: int,
        missing_discovery: int,
    ) -> None:
        if evaluated <= 0:
            return
        normalized_surface = self._normalize_surface(surface)
        _log_best_effort(
            self._logger,
            "info",
            "SCAM_GATE_SUMMARY surface=%s evaluated=%s returned_candidates=%s passed=%s blocked=%s fail_open_missing_discovery=%s",
            normalized_surface,
            evaluated,
            returned_candidates,
            passed,
            blocked,
            missing_discovery,
        )

    def _metric_best_effort(
        self, description: str, metric_call: Callable[[], None]
    ) -> None:
        try:
            metric_call()
        except Exception as exc:
            _log_best_effort(
                self._logger,
                "warning",
                "Failed to record %s: %s",
                description,
                type(exc).__name__,
            )

    def _normalize_surface(self, surface: str) -> str:
        if surface in {_SURFACE_SERVING, _SURFACE_EVIDENCE}:
            return surface
        return _SURFACE_SERVING

    def _normalize_rule_label(self, label_type: str) -> str:
        return _RULE_LABELS.get(label_type, "unknown")

    def _should_emit(self, dedupe_key: tuple[str, ...]) -> bool:
        now = time.monotonic()
        last_logged = self._recent_event_keys.get(dedupe_key)
        if last_logged is not None and now - last_logged < _EVENT_DEDUP_TTL_SECONDS:
            return False

        self._recent_event_keys[dedupe_key] = now
        if len(self._recent_event_keys) > _MAX_RECENT_EVENT_KEYS:
            cutoff = now - _EVENT_DEDUP_TTL_SECONDS
            self._recent_event_keys = {
                key: timestamp
                for key, timestamp in self._recent_event_keys.items()
                if timestamp >= cutoff
            }
        return True

    def _optional_string(self, value: object) -> str | None:
        if value is None:
            return None
        as_str = str(value).strip()
        return as_str or None

    def _string_or_dash(self, value: object) -> str:
        normalized = self._optional_string(value)
        return normalized or "-"
