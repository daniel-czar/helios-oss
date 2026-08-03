"""
Unit tests for `helios.labeller` package exports.

`helios/labeller/__init__.py` is a configuration module: it defines the
heuristics, kill principles, and operational settings consumed by the worker
layer. These tests validate invariants that prevent silent drift.
"""

from __future__ import annotations

from typing import Any

import pytest

import helios.labeller as labeller
from helios.constants import (
    PUMPSWAP_AMM_PROGRAM_DEFAULT,
    RAYDIUM_CPMM_PROGRAM_DEFAULT,
    RAYDIUM_V4_PROGRAM_DEFAULT,
)


class TestLabellerExports:
    def test_exports_expected_public_names(self) -> None:
        """Exports used by workers remain available and correctly typed."""
        assert isinstance(labeller.HEURISTIC_DEFINITIONS, dict)
        assert isinstance(labeller.KILL_PRINCIPLES, list)
        assert isinstance(labeller.LABELLER_SETTINGS, dict)

        assert isinstance(labeller.RAYDIUM_V4_PROGRAM, str)
        assert isinstance(labeller.RAYDIUM_CPMM_PROGRAM, str)
        assert isinstance(labeller.PUMPSWAP_AMM_PROGRAM, str)

    def test_program_constants_match_defaults(self) -> None:
        """Module-level program IDs are aliases of the default constants."""
        assert labeller.RAYDIUM_V4_PROGRAM == RAYDIUM_V4_PROGRAM_DEFAULT
        assert labeller.RAYDIUM_CPMM_PROGRAM == RAYDIUM_CPMM_PROGRAM_DEFAULT
        assert labeller.PUMPSWAP_AMM_PROGRAM == PUMPSWAP_AMM_PROGRAM_DEFAULT


class TestHeuristicDefinitions:
    def test_heuristic_definitions_have_required_shape(self) -> None:
        """Each heuristic has `enabled`, `applicable_programs`, and `params` keys with valid types."""
        defs = labeller.HEURISTIC_DEFINITIONS
        assert defs, "Expected at least one heuristic definition"

        for name, cfg in defs.items():
            assert isinstance(name, str) and name
            assert isinstance(cfg, dict)
            assert set(cfg.keys()) >= {"enabled", "applicable_programs", "params"}
            assert isinstance(cfg["enabled"], bool)

            applicable = cfg["applicable_programs"]
            assert applicable == "*" or (
                isinstance(applicable, list)
                and all(isinstance(x, str) and x for x in applicable)
            )

            params = cfg["params"]
            assert isinstance(params, dict)

    def test_pumpfun_exclusions_are_encoded(self) -> None:
        """Pump.fun (PUMPSWAP) exclusions are represented in `applicable_programs` lists."""
        defs = labeller.HEURISTIC_DEFINITIONS

        supply_outside = defs["supply_outside_pool"]["applicable_programs"]
        assert isinstance(supply_outside, list)
        assert labeller.PUMPSWAP_AMM_PROGRAM not in supply_outside
        assert labeller.RAYDIUM_V4_PROGRAM in supply_outside
        assert labeller.RAYDIUM_CPMM_PROGRAM in supply_outside

        lp_add = defs["post_inception_lp_add"]["applicable_programs"]
        assert isinstance(lp_add, list)
        assert labeller.PUMPSWAP_AMM_PROGRAM not in lp_add
        assert labeller.RAYDIUM_V4_PROGRAM in lp_add
        assert labeller.RAYDIUM_CPMM_PROGRAM in lp_add

    def test_deferred_heuristics_are_disabled_by_default(self) -> None:
        """Deferred heuristics stay disabled until the pipeline supports required evidence capture."""
        assert (
            labeller.HEURISTIC_DEFINITIONS["post_inception_lp_add"]["enabled"] is False
        )


class TestKillPrinciples:
    def test_kill_principles_reference_known_labels(self) -> None:
        """Every label referenced by a kill principle exists in `HEURISTIC_DEFINITIONS`."""
        known = set(labeller.HEURISTIC_DEFINITIONS.keys())
        for p in labeller.KILL_PRINCIPLES:
            assert p["condition"] in ("any", "all")
            assert isinstance(p.get("pattern"), str) and p["pattern"]
            assert isinstance(p.get("reason"), str) and p["reason"]
            labels = p.get("labels")
            assert isinstance(labels, list) and labels
            assert set(labels).issubset(known)


class TestLabellerSettings:
    @pytest.mark.parametrize(
        "key, expected_type",
        [
            ("enabled", bool),
            ("interval_seconds", int),
            ("batch_size", int),
            ("max_age_hours", int),
            ("dry_run", bool),
            ("re_eval_young_pools", bool),
            ("re_eval_interval_seconds", int),
        ],
    )
    def test_settings_have_required_keys_and_types(
        self, key: str, expected_type: type[Any]
    ) -> None:
        """Operational settings exist and have stable types."""
        settings = labeller.LABELLER_SETTINGS
        assert key in settings
        assert isinstance(settings[key], expected_type)

    def test_settings_values_are_sane(self) -> None:
        """Basic guardrails to prevent accidental zero/negative timings and batch sizes."""
        s = labeller.LABELLER_SETTINGS
        assert s["interval_seconds"] > 0
        assert s["batch_size"] > 0
        assert s["max_age_hours"] > 0
        assert s["re_eval_interval_seconds"] > 0
