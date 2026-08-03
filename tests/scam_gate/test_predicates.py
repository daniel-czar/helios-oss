from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from helios.scam_gate.predicates import (
    LABEL_BLACKLISTED_CREATOR,
    LABEL_SAME_SLOT_COORDINATED,
    LABEL_SAME_SLOT_WHALE,
    LABEL_SUPPLY_OUTSIDE_POOL,
    SameSlotBuyObservation,
    ScamGatePoolEvaluationInputs,
    build_frontier_scam_gate_sql,
    build_scam_gate_settings,
    evaluate_pool_detections,
    evaluate_supply_outside_pool,
    get_main_token_buy_output_token,
)


def _settings(**overrides: object):
    config = SimpleNamespace(
        SCAM_GATE_ENABLED=True,
        SCAM_GATE_ENABLE_BLACKLIST_CREATOR=True,
        SCAM_GATE_ENABLE_SUPPLY_OUTSIDE_POOL=True,
        SCAM_GATE_ENABLE_SAME_SLOT_WHALE=True,
        SCAM_GATE_ENABLE_SAME_SLOT_COORDINATED=True,
        SCAM_GATE_ACTIVE_BLACKLIST_VERSION="2026-04-25-v1",
        SCAM_GATE_SUPPLY_HARD_BLOCK_RATIO=Decimal("0.10"),
        SCAM_GATE_SUPPLY_EVIDENCE_RATIO=Decimal("0.20"),
        SCAM_GATE_SAME_SLOT_WINDOW_SLOTS=2,
        SCAM_GATE_SAME_SLOT_WHALE_USD=Decimal("10000"),
        SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS=3,
        SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD=Decimal("3000"),
        SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON=Decimal("0.05"),
    )
    for key, value in overrides.items():
        setattr(config, key, value)
    return build_scam_gate_settings(config)


def test_supply_outside_pool_uses_hard_block_and_evidence_bands() -> None:
    settings = _settings()

    hard_block_detection = evaluate_supply_outside_pool(
        program_id="675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
        main_token_side="token1",
        init_base_amount="900",
        init_quote_amount="0",
        total_supply="10000",
        settings=settings,
    )
    evidence_only_detection = evaluate_supply_outside_pool(
        program_id="675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
        main_token_side="token1",
        init_base_amount="1500",
        init_quote_amount="0",
        total_supply="10000",
        settings=settings,
    )

    assert hard_block_detection is not None
    assert hard_block_detection.label_type == LABEL_SUPPLY_OUTSIDE_POOL
    assert hard_block_detection.hard_block is True
    assert hard_block_detection.meta["detection_band"] == "hard_block"

    assert evidence_only_detection is not None
    assert evidence_only_detection.label_type == LABEL_SUPPLY_OUTSIDE_POOL
    assert evidence_only_detection.hard_block is False
    assert evidence_only_detection.meta["detection_band"] == "evidence_only"


def test_supply_outside_pool_is_not_applicable_to_pumpswap() -> None:
    settings = _settings()

    detection = evaluate_supply_outside_pool(
        program_id="pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA",
        main_token_side="token1",
        init_base_amount="100",
        init_quote_amount="0",
        total_supply="1000",
        settings=settings,
    )

    assert detection is None


@pytest.mark.parametrize(
    ("main_token_side", "expected_output_token"),
    [
        ("token1", "base"),
        ("token2", "quote"),
        (None, None),
        ("unexpected", None),
    ],
)
def test_get_main_token_buy_output_token_uses_canonical_main_token_side(
    main_token_side: str | None,
    expected_output_token: str | None,
) -> None:
    assert get_main_token_buy_output_token(main_token_side) == expected_output_token


def test_shared_pool_evaluator_emits_blacklist_supply_and_whale_labels() -> None:
    settings = _settings()
    inputs = ScamGatePoolEvaluationInputs(
        pool_id="pool_a",
        program_id="675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
        creator_wallet="creator_a",
        creator_is_blacklisted=True,
        main_token_side="token1",
        init_base_amount="1500",
        init_quote_amount="0",
        total_supply="10000",
        same_slot_buys=[
            SameSlotBuyObservation(
                trader_wallet="wallet_a", volume_usd=Decimal("12000")
            ),
            SameSlotBuyObservation(trader_wallet="wallet_b", volume_usd=Decimal("500")),
        ],
    )

    detections = evaluate_pool_detections(inputs, settings)
    label_types = {detection.label_type for detection in detections}

    assert LABEL_BLACKLISTED_CREATOR in label_types
    assert LABEL_SUPPLY_OUTSIDE_POOL in label_types
    assert LABEL_SAME_SLOT_WHALE in label_types


def test_shared_pool_evaluator_emits_same_slot_coordinated_label() -> None:
    settings = _settings()
    inputs = ScamGatePoolEvaluationInputs(
        pool_id="pool_coord",
        program_id="675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
        creator_wallet="creator_a",
        creator_is_blacklisted=False,
        main_token_side="token1",
        init_base_amount="5000",
        init_quote_amount="0",
        total_supply="100000",
        same_slot_buys=[
            SameSlotBuyObservation(
                trader_wallet="wallet_a", volume_usd=Decimal("1010")
            ),
            SameSlotBuyObservation(
                trader_wallet="wallet_b", volume_usd=Decimal("1000")
            ),
            SameSlotBuyObservation(trader_wallet="wallet_c", volume_usd=Decimal("995")),
            SameSlotBuyObservation(trader_wallet="wallet_d", volume_usd=Decimal("990")),
        ],
    )

    detections = evaluate_pool_detections(inputs, settings)
    label_types = {detection.label_type for detection in detections}

    assert LABEL_SAME_SLOT_COORDINATED in label_types


def test_frontier_sql_uses_same_settings_snapshot_as_python_evaluator() -> None:
    settings = _settings(
        SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS=4,
        SCAM_GATE_SAME_SLOT_COORDINATED_TOTAL_USD=Decimal("4500"),
        SCAM_GATE_SAME_SLOT_COORDINATED_EPSILON=Decimal("0.10"),
        SCAM_GATE_SAME_SLOT_WHALE_USD=Decimal("15000"),
    )

    sql = build_frontier_scam_gate_sql(settings)
    joined_ctes = "\n".join(sql.ctes)
    joined_joins = "\n".join(sql.joins)
    joined_where = "\n".join(sql.where_clauses)

    assert "earliest_discovery AS" in joined_ctes
    assert "same_slot_window_stats AS" in joined_ctes
    assert (
        "(bep.main_token_side = 'token1' AND st.output_token = 'base')" in joined_ctes
    )
    assert (
        "(bep.main_token_side = 'token2' AND st.output_token = 'quote')" in joined_ctes
    )
    assert "LEFT JOIN earliest_discovery AS discovery" in joined_joins
    assert "LEFT JOIN same_slot_window_stats AS same_slot" in joined_joins
    assert "LEFT JOIN tokens AS main_token" in joined_joins
    assert "scam_blacklist AS sb" in joined_where
    assert "same_slot.max_single_buy_usd >= %s" in joined_where
    assert "BTRIM(COALESCE(main_token.supply, '')) ~ '^[0-9]+$'" in joined_where
    assert {rule.alias for rule in sql.hard_block_rules} == {
        "creator_blacklist_hit",
        "supply_outside_pool_hit",
        "same_slot_whale_hit",
        "same_slot_coordinated_hit",
    }
    assert settings.active_blacklist_version in sql.params
    assert settings.same_slot_whale_usd in sql.params
    assert settings.same_slot_coordinated_total_usd in sql.params
    assert Decimal("0.90") in sql.params


def test_frontier_sql_skips_coordinated_wallet_ctes_when_only_whale_is_enabled() -> (
    None
):
    settings = _settings(
        SCAM_GATE_ENABLE_SAME_SLOT_COORDINATED=False,
        SCAM_GATE_SAME_SLOT_COORDINATED_MIN_WALLETS=11,
    )

    sql = build_frontier_scam_gate_sql(settings)
    joined_ctes = "\n".join(sql.ctes)

    assert "same_slot_wallet_buys AS" not in joined_ctes
    assert "same_slot_ranked_wallet_buys AS" not in joined_ctes
    assert "same_slot_wallet_stats AS" not in joined_ctes
    assert 11 not in sql.params
