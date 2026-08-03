"""Tests for the creator-funding risk DAL foundation."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from helios.constants import PUMPSWAP_AMM_PROGRAM_DEFAULT
from helios.database.core import DbCore
from helios.database.creator_funding_risk import (
    DETERMINISTIC_BLACKLIST_HASH_ALGORITHM,
    CreatorFundingContractError,
    CreatorFundingRiskDataAccess,
)
from helios.scam_gate.creator_funding_types import (
    CreatorFundingEdge,
    CreatorFundingProbeResult,
    CreatorFundingTriggerCandidate,
)


NOW = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def mock_db_core() -> Any:
    core = MagicMock(spec=DbCore)
    core._execute_query_async = AsyncMock()
    session = MagicMock()
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=session)
    transaction.__aexit__ = AsyncMock(return_value=None)
    core.transaction_session.return_value = transaction
    return core


@pytest.fixture
def dal(mock_db_core: Any) -> CreatorFundingRiskDataAccess:
    return CreatorFundingRiskDataAccess(mock_db_core)


def _manifest_row() -> dict[str, Any]:
    return {
        "blacklist_version": "blacklist-v1",
        "blacklist_snapshot_hash": "hash-v1",
        "hash_algorithm": DETERMINISTIC_BLACKLIST_HASH_ALGORITHM,
        "member_count": 2,
        "provenance_count": 1,
        "source_seed_count": 1,
        "built_at": NOW,
        "builder_contract_version": "builder-v1",
        "source_artifact_uri": None,
        "source_artifact_hash": None,
        "status": "active",
        "created_at": NOW,
    }


def _candidate() -> CreatorFundingTriggerCandidate:
    return {
        "pool_address": "pool_1",
        "creator_wallet": "creator_1",
        "discovered_at": NOW,
        "program_id": PUMPSWAP_AMM_PROGRAM_DEFAULT,
        "trigger_reason": "post_discovery_resource_floor",
        "trigger_meta": {"discovery_pool_id": "pool_1"},
        "priority": 100,
        "init_base_amount": 600_000_000,
        "init_quote_amount": 0,
        "validation_status": "valid",
        "init_tx": "sig_init",
    }


def _job_row() -> dict[str, Any]:
    return {
        "job_id": 7,
        "pool_address": "pool_1",
        "creator_wallet": "creator_1",
        "blacklist_version": "blacklist-v1",
        "blacklist_snapshot_hash": "hash-v1",
        "probe_contract_version": "probe-v1",
        "trigger_contract_version": "trigger-v1",
        "service_wallet_set_version": "service-v1",
        "trigger_reason": "post_discovery_resource_floor",
        "trigger_meta": {"discovery_pool_id": "pool_1"},
        "priority": 100,
        "job_status": "queued",
        "attempt_count": 0,
        "max_attempts": 3,
        "locked_by": None,
        "locked_at": None,
        "last_error": None,
        "created_at": NOW,
        "updated_at": NOW,
        "finished_at": None,
    }


def _action_ready_result() -> CreatorFundingProbeResult:
    return {
        "job_id": 7,
        "pool_address": "pool_1",
        "creator_wallet": "creator_1",
        "blacklist_version": "blacklist-v1",
        "blacklist_snapshot_hash": "hash-v1",
        "blacklist_member_count": 2,
        "blacklist_source_count": 1,
        "blacklist_built_at": NOW,
        "trigger_contract_version": "trigger-v1",
        "probe_contract_version": "probe-v1",
        "policy_contract_version": "policy-v1",
        "service_wallet_set_version": "service-v1",
        "attempt_number": 1,
        "run_status": "completed",
        "risk_tier": "critical",
        "policy_action_ready": True,
        "action_reason": "direct_prelaunch_inbound_blacklist",
        "direct_inbound_blacklist_hit": True,
        "multi_hop_inbound_blacklist_hit": False,
        "service_wallet_path": False,
        "service_wallet_classification_complete": True,
        "provider_partial": False,
        "budget_exhausted": False,
        "probe_coverage_complete": True,
        "pre_launch_only": True,
        "matched_wallet": "bad_wallet",
        "source_seed_wallet": "seed_wallet",
        "min_hop_distance": 1,
        "max_observed_amount_lamports": 1_500_000_000,
        "material_edge_signature": "sig_material",
        "material_edge_slot": 123,
        "material_edge_block_time": NOW,
        "pages_fetched": 1,
        "wallets_scanned": 1,
        "skipped_wallet_count": 0,
        "finished_at": NOW,
        "meta": {"coverage_by_wallet": {"creator_1": "complete"}},
    }


def _edge() -> CreatorFundingEdge:
    return {
        "edge_index": 0,
        "path_id": "path-1",
        "path_index": 0,
        "observed_wallet": "creator_1",
        "pivot_wallet": "creator_1",
        "from_wallet": "bad_wallet",
        "to_wallet": "creator_1",
        "counterparty_wallet": "bad_wallet",
        "direction_relative_to_creator": "inbound",
        "graph_direction": "inbound_upstream",
        "hop_distance": 1,
        "amount_lamports": 1_500_000_000,
        "signature": "sig_material",
        "slot": 123,
        "block_time": NOW,
        "is_service_wallet": False,
        "matched_blacklist_wallet": True,
        "matched_source_seed_wallet": "seed_wallet",
        "edge_meta": {"material": True},
    }


class TestCreatorFundingRiskDataAccess:
    @pytest.mark.asyncio
    async def test_schema_contract_and_idempotent_enqueue_uses_full_contract_identity(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        mock_db_core._execute_query_async.side_effect = [_manifest_row(), _job_row()]

        jobs = await dal.enqueue_candidates(
            candidates=[_candidate()],
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="hash-v1",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            service_wallet_set_version="service-v1",
        )

        assert jobs[0]["job_id"] == 7
        enqueue_sql = mock_db_core._execute_query_async.call_args_list[1].args[0]
        enqueue_params = mock_db_core._execute_query_async.call_args_list[1].args[1]
        assert "ON CONFLICT (" in enqueue_sql
        assert "blacklist_snapshot_hash" in enqueue_sql
        assert "service_wallet_set_version" in enqueue_sql
        assert "pool_address" in enqueue_sql
        assert (
            "pool_id"
            not in enqueue_sql.split("INSERT INTO creator_funding_probe_jobs")[1].split(
                "VALUES"
            )[0]
        )
        assert json.loads(enqueue_params["trigger_meta"]) == {
            "discovery_pool_id": "pool_1"
        }

    @pytest.mark.asyncio
    async def test_blacklist_snapshot_manifest_anchors_active_hash(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        mock_db_core._execute_query_async.return_value = _manifest_row()

        snapshot = await dal.get_active_blacklist_snapshot(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="hash-v1",
        )

        assert snapshot is not None
        assert snapshot["blacklist_snapshot_hash"] == "hash-v1"
        query = mock_db_core._execute_query_async.call_args.args[0]
        params = mock_db_core._execute_query_async.call_args.args[1]
        assert "status = 'active'" in query
        assert params == {
            "blacklist_version": "blacklist-v1",
            "blacklist_snapshot_hash": "hash-v1",
        }

    @pytest.mark.asyncio
    async def test_deterministic_snapshot_hash_orders_membership_and_provenance(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        membership_rows = [
            {"wallet_address": "wallet_a", "blacklist_version": "blacklist-v1"},
            {"wallet_address": "wallet_b", "blacklist_version": "blacklist-v1"},
        ]
        provenance_rows = [
            {
                "wallet_address": "wallet_b",
                "source_seed_wallet": "seed_1",
                "hop_distance": 1,
                "propagation_direction": "upstream",
                "blacklist_version": "blacklist-v1",
            }
        ]
        mock_db_core._execute_query_async.side_effect = [
            membership_rows,
            provenance_rows,
        ]

        snapshot_hash = await dal.compute_deterministic_blacklist_snapshot_hash(
            blacklist_version="blacklist-v1"
        )

        digest = hashlib.sha256()
        digest.update(DETERMINISTIC_BLACKLIST_HASH_ALGORITHM.encode("utf-8"))
        digest.update(b"\n[scam_blacklist]\n")
        for row in membership_rows:
            digest.update(
                (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode(
                    "utf-8"
                )
            )
        digest.update(b"\n[scam_blacklist_provenance]\n")
        for row in provenance_rows:
            digest.update(
                (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode(
                    "utf-8"
                )
            )
        assert snapshot_hash == digest.hexdigest()

    @pytest.mark.asyncio
    async def test_find_trigger_candidates_uses_discovery_facts_and_resource_floor(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        mock_db_core._execute_query_async.side_effect = [
            _manifest_row(),
            [_candidate()],
        ]

        candidates = await dal.find_trigger_candidates(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="hash-v1",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            service_wallet_set_version="service-v1",
            program_allowlist=[PUMPSWAP_AMM_PROGRAM_DEFAULT],
            trigger_min_init_sol_lamports=500_000_000,
            limit=10,
        )

        assert candidates[0]["pool_address"] == "pool_1"
        query = mock_db_core._execute_query_async.call_args_list[1].args[0]
        params = mock_db_core._execute_query_async.call_args_list[1].args[1]
        assert "FROM pool_discovery_log pdl" in query
        assert "JOIN pools p ON p.pool_address = ed.pool_id" in query
        assert "pdl.pool_id" in query
        assert "COALESCE(ed.init_quote_amount, 0)" in query
        assert "GREATEST(" not in query
        assert "creator_funding_probe_jobs existing" in query
        assert params["trigger_min_init_sol_lamports"] == 500_000_000
        assert params["program_allowlist"] == [PUMPSWAP_AMM_PROGRAM_DEFAULT]

    @pytest.mark.asyncio
    async def test_count_trigger_candidates_uses_unlimited_trigger_predicate(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        mock_db_core._execute_query_async.side_effect = [
            _manifest_row(),
            {"candidate_count": 42},
        ]

        count = await dal.count_trigger_candidates(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="hash-v1",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            service_wallet_set_version="service-v1",
            program_allowlist=[PUMPSWAP_AMM_PROGRAM_DEFAULT],
            trigger_min_init_sol_lamports=500_000_000,
        )

        assert count == 42
        query = mock_db_core._execute_query_async.call_args_list[1].args[0]
        params = mock_db_core._execute_query_async.call_args_list[1].args[1]
        assert "COUNT(*)::integer AS candidate_count" in query
        assert "FROM pool_discovery_log pdl" in query
        assert "JOIN pools p ON p.pool_address = ed.pool_id" in query
        assert "COALESCE(ed.init_quote_amount, 0)" in query
        assert "creator_funding_probe_jobs existing" in query
        assert "LIMIT" not in query
        assert params["trigger_min_init_sol_lamports"] == 500_000_000
        assert params["program_allowlist"] == [PUMPSWAP_AMM_PROGRAM_DEFAULT]

    @pytest.mark.asyncio
    async def test_trigger_query_has_explain_backed_index_path(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        mock_db_core._execute_query_async.return_value = [{"QUERY PLAN": "Index Scan"}]

        rows = await dal.explain_trigger_candidates(
            program_allowlist=[PUMPSWAP_AMM_PROGRAM_DEFAULT],
            trigger_min_init_sol_lamports=500_000_000,
            limit=5,
        )

        assert rows == [{"QUERY PLAN": "Index Scan"}]
        query = mock_db_core._execute_query_async.call_args.args[0]
        assert query.lstrip().startswith("EXPLAIN")
        assert "pool_discovery_log pdl" in query
        assert "JOIN pools p ON p.pool_address = ed.pool_id" in query

    @pytest.mark.asyncio
    async def test_claim_jobs_uses_locking_and_full_contract_identity(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        running_job = {**_job_row(), "job_status": "running", "attempt_count": 1}
        mock_db_core._execute_query_async.side_effect = [
            _manifest_row(),
            [running_job],
        ]

        jobs = await dal.claim_jobs(
            worker_id="worker-1",
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="hash-v1",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            service_wallet_set_version="service-v1",
            limit=2,
            lock_ttl_seconds=900,
        )

        assert jobs[0]["job_status"] == "running"
        query = mock_db_core._execute_query_async.call_args_list[1].args[0]
        params = mock_db_core._execute_query_async.call_args_list[1].args[1]
        assert "FOR UPDATE SKIP LOCKED" in query
        assert "attempt_count = job.attempt_count + 1" in query
        assert "blacklist_snapshot_hash = %(blacklist_snapshot_hash)s" in query
        assert params["worker_id"] == "worker-1"

    @pytest.mark.asyncio
    async def test_store_result_replaces_current_by_full_decision_contract(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        stored_row = {**_action_ready_result(), "result_id": 42, "is_current": True}
        mock_db_core._execute_query_async.side_effect = [
            _manifest_row(),
            None,
            stored_row,
            None,
            {"job_id": 7},
        ]

        stored = await dal.store_probe_result(
            result=_action_ready_result(),
            edges=[_edge()],
            locked_by="worker-1",
        )

        assert stored["result_id"] == 42
        update_sql = mock_db_core._execute_query_async.call_args_list[1].args[0]
        update_params = mock_db_core._execute_query_async.call_args_list[1].args[1]
        assert "SET is_current = FALSE" in update_sql
        assert "policy_contract_version = %(policy_contract_version)s" in update_sql
        assert update_params["blacklist_snapshot_hash"] == "hash-v1"
        result_insert_params = mock_db_core._execute_query_async.call_args_list[2].args[
            1
        ]
        assert result_insert_params["blacklist_member_count"] == 2
        assert result_insert_params["blacklist_source_count"] == 1
        assert result_insert_params["blacklist_built_at"] == NOW
        insert_edge_sql = mock_db_core._execute_query_async.call_args_list[3].args[0]
        assert "INSERT INTO creator_funding_risk_edges" in insert_edge_sql
        job_update_sql = mock_db_core._execute_query_async.call_args_list[4].args[0]
        job_update_params = mock_db_core._execute_query_async.call_args_list[4].args[1]
        assert "finished_at = NOW()" in job_update_sql
        assert "locked_by = %(locked_by)s" in job_update_sql
        assert "attempt_count = %(attempt_number)s" in job_update_sql
        assert job_update_params["locked_by"] == "worker-1"
        assert job_update_params["attempt_number"] == 1

    @pytest.mark.asyncio
    async def test_policy_action_ready_requires_matching_material_edge_on_persist(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        mismatched_edge = {**_edge(), "signature": "other_sig"}

        with pytest.raises(
            CreatorFundingContractError,
            match="matching material edge",
        ):
            await dal.store_probe_result(
                result=_action_ready_result(),
                edges=[mismatched_edge],
                locked_by="worker-1",
            )

        mock_db_core.transaction_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_policy_action_ready_requires_non_service_material_edge_on_persist(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        service_edge = {**_edge(), "is_service_wallet": True}

        with pytest.raises(
            CreatorFundingContractError,
            match="matching material edge",
        ):
            await dal.store_probe_result(
                result=_action_ready_result(),
                edges=[service_edge],
                locked_by="worker-1",
            )

        mock_db_core.transaction_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_policy_reeval_creates_new_current_result_without_live_probe(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        result = {
            **_action_ready_result(),
            "job_id": None,
            "policy_contract_version": "policy-v2",
            "attempt_number": 1,
        }
        stored_row = {**result, "result_id": 99, "is_current": True}
        source_row = {
            "result_id": 42,
            "pool_address": "pool_1",
            "creator_wallet": "creator_1",
            "blacklist_version": "blacklist-v1",
            "blacklist_snapshot_hash": "hash-v1",
            "trigger_contract_version": "trigger-v1",
            "probe_contract_version": "probe-v1",
            "policy_contract_version": "policy-v1",
            "service_wallet_set_version": "service-v1",
        }
        mock_db_core._execute_query_async.side_effect = [
            _manifest_row(),
            source_row,
            {"exists": 1},
            None,
            stored_row,
            None,
        ]

        stored = await dal.store_policy_reevaluation(
            source_result_id=42,
            result=result,
        )

        assert stored["result_id"] == 99
        source_sql = mock_db_core._execute_query_async.call_args_list[1].args[0]
        assert "FOR SHARE" in source_sql
        material_edge_sql = mock_db_core._execute_query_async.call_args_list[2].args[0]
        assert "counterparty_wallet = %(matched_wallet)s" in material_edge_sql
        assert "COALESCE(is_service_wallet, FALSE) = FALSE" in material_edge_sql
        insert_params = mock_db_core._execute_query_async.call_args_list[4].args[1]
        assert insert_params["evaluation_kind"] == "policy_reeval"
        assert insert_params["blacklist_member_count"] == 2
        copy_edges_sql = mock_db_core._execute_query_async.call_args_list[5].args[0]
        copy_edges_params = mock_db_core._execute_query_async.call_args_list[5].args[1]
        assert "FROM creator_funding_risk_edges" in copy_edges_sql
        assert "WHERE result_id = %(source_result_id)s" in copy_edges_sql
        assert copy_edges_params == {"new_result_id": 99, "source_result_id": 42}

    @pytest.mark.asyncio
    async def test_policy_reeval_rejects_source_identity_mismatch(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        result = {
            **_action_ready_result(),
            "job_id": None,
            "policy_contract_version": "policy-v2",
        }
        mock_db_core._execute_query_async.side_effect = [_manifest_row(), None]

        with pytest.raises(
            CreatorFundingContractError,
            match="source result does not match evidence identity",
        ):
            await dal.store_policy_reevaluation(
                source_result_id=42,
                result=result,
            )

    @pytest.mark.asyncio
    async def test_incomplete_runs_are_unknown_tier(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        partial_result = {
            **_action_ready_result(),
            "run_status": "partial",
            "risk_tier": "none",
            "policy_action_ready": False,
            "direct_inbound_blacklist_hit": False,
            "probe_coverage_complete": False,
            "provider_partial": True,
            "material_edge_signature": None,
            "material_edge_slot": None,
            "material_edge_block_time": None,
            "matched_wallet": None,
            "max_observed_amount_lamports": None,
            "min_hop_distance": None,
            "action_reason": None,
        }

        with pytest.raises(
            CreatorFundingContractError,
            match="risk_tier='unknown'",
        ):
            await dal.store_probe_result(result=partial_result, edges=[])

        mock_db_core.transaction_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_policy_action_ready_query_fails_closed_on_hash_mismatch(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        mock_db_core._execute_query_async.return_value = None

        rows = await dal.get_policy_action_ready_results(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="wrong-hash",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            policy_contract_version="policy-v1",
            service_wallet_set_version="service-v1",
            limit=25,
        )

        assert rows == []
        mock_db_core._execute_query_async.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_policy_action_ready_query_requires_material_edge_proof(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        ready_row = {
            "result_id": 42,
            "job_id": 7,
            "pool_address": "pool_1",
            "creator_wallet": "creator_1",
            "blacklist_version": "blacklist-v1",
            "blacklist_snapshot_hash": "hash-v1",
            "trigger_contract_version": "trigger-v1",
            "probe_contract_version": "probe-v1",
            "policy_contract_version": "policy-v1",
            "service_wallet_set_version": "service-v1",
            "risk_tier": "critical",
            "action_reason": "direct_prelaunch_inbound_blacklist",
            "matched_wallet": "bad_wallet",
            "source_seed_wallet": "seed_wallet",
            "min_hop_distance": 1,
            "max_observed_amount_lamports": 1_500_000_000,
            "material_edge_signature": "sig_material",
            "material_edge_slot": 123,
            "material_edge_block_time": NOW,
            "finished_at": NOW,
        }
        mock_db_core._execute_query_async.side_effect = [_manifest_row(), [ready_row]]

        rows = await dal.get_policy_action_ready_results(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="hash-v1",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            policy_contract_version="policy-v1",
            service_wallet_set_version="service-v1",
            limit=25,
        )

        assert rows == [ready_row]
        query = mock_db_core._execute_query_async.call_args_list[1].args[0]
        assert "r.policy_action_ready = TRUE" in query
        assert "r.service_wallet_path = FALSE" in query
        assert "r.min_hop_distance = 1" in query
        assert "FROM scam_blacklist_snapshots s" in query
        assert "FROM creator_funding_risk_edges e" in query
        assert "e.matched_blacklist_wallet = TRUE" in query
        assert "COALESCE(e.is_service_wallet, FALSE) = FALSE" in query
        assert "e.counterparty_wallet = r.matched_wallet" in query
        assert "e.signature = r.material_edge_signature" in query
        assert "e.amount_lamports = r.max_observed_amount_lamports" in query

    @pytest.mark.asyncio
    async def test_find_trigger_candidates_fails_closed_on_missing_snapshot(
        self,
        dal: CreatorFundingRiskDataAccess,
        mock_db_core: Any,
    ) -> None:
        mock_db_core._execute_query_async.return_value = None

        candidates = await dal.find_trigger_candidates(
            blacklist_version="blacklist-v1",
            blacklist_snapshot_hash="missing",
            trigger_contract_version="trigger-v1",
            probe_contract_version="probe-v1",
            service_wallet_set_version="service-v1",
            program_allowlist=[PUMPSWAP_AMM_PROGRAM_DEFAULT],
            trigger_min_init_sol_lamports=500_000_000,
            limit=10,
        )

        assert candidates == []
        mock_db_core._execute_query_async.assert_awaited_once()
