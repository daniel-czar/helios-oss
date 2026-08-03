"""Add creator-funding risk foundation tables.

Revision ID: creator_funding_risk_20260510
Revises: scam_gate_schema_foundation_20260425
Create Date: 2026-05-10
"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "creator_funding_risk_20260510"
down_revision: Union[str, Sequence[str], None] = "scam_gate_schema_foundation_20260425"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS scam_blacklist_snapshots (
            blacklist_version TEXT NOT NULL,
            blacklist_snapshot_hash TEXT NOT NULL,
            hash_algorithm TEXT NOT NULL,
            member_count INTEGER NOT NULL,
            provenance_count INTEGER NOT NULL,
            source_seed_count INTEGER NOT NULL,
            built_at TIMESTAMPTZ NOT NULL,
            builder_contract_version TEXT NOT NULL,
            source_artifact_uri TEXT,
            source_artifact_hash TEXT,
            status TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (blacklist_version, blacklist_snapshot_hash),
            CONSTRAINT ck_scam_blacklist_snapshots_status
                CHECK (status IN ('active', 'retired', 'superseded', 'quarantined')),
            CONSTRAINT ck_scam_blacklist_snapshots_counts
                CHECK (
                    member_count >= 0
                    AND provenance_count >= 0
                    AND source_seed_count >= 0
                )
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_scam_blacklist_snapshots_active_version
        ON scam_blacklist_snapshots (blacklist_version)
        WHERE status = 'active'
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_scam_blacklist_snapshots_active_lookup
        ON scam_blacklist_snapshots (
            status,
            blacklist_version,
            blacklist_snapshot_hash
        )
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS creator_funding_probe_jobs (
            job_id BIGSERIAL PRIMARY KEY,
            pool_address VARCHAR(64) NOT NULL REFERENCES pools(pool_address),
            creator_wallet VARCHAR(64) NOT NULL,
            blacklist_version TEXT NOT NULL,
            blacklist_snapshot_hash TEXT NOT NULL,
            probe_contract_version TEXT NOT NULL,
            trigger_contract_version TEXT NOT NULL,
            service_wallet_set_version TEXT NOT NULL,
            trigger_reason TEXT NOT NULL,
            trigger_meta JSONB,
            priority INTEGER NOT NULL DEFAULT 100,
            job_status TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            locked_by TEXT,
            locked_at TIMESTAMPTZ,
            last_error TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            finished_at TIMESTAMPTZ,
            CONSTRAINT uq_creator_funding_probe_jobs_identity UNIQUE (
                pool_address,
                creator_wallet,
                blacklist_version,
                blacklist_snapshot_hash,
                trigger_contract_version,
                probe_contract_version,
                service_wallet_set_version
            ),
            CONSTRAINT ck_creator_funding_probe_jobs_status
                CHECK (
                    job_status IN (
                        'queued',
                        'running',
                        'succeeded',
                        'failed',
                        'skipped',
                        'cancelled'
                    )
                ),
            CONSTRAINT ck_creator_funding_probe_jobs_attempts
                CHECK (max_attempts > 0 AND attempt_count >= 0 AND attempt_count <= max_attempts),
            CONSTRAINT ck_creator_funding_probe_jobs_running_lock
                CHECK (
                    job_status <> 'running'
                    OR (locked_by IS NOT NULL AND locked_at IS NOT NULL)
                ),
            CONSTRAINT ck_creator_funding_probe_jobs_terminal_finished
                CHECK (
                    job_status NOT IN ('succeeded', 'failed', 'skipped', 'cancelled')
                    OR finished_at IS NOT NULL
                )
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_creator_funding_probe_jobs_claim
        ON creator_funding_probe_jobs (job_status, priority, created_at)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_creator_funding_probe_jobs_stale_locks
        ON creator_funding_probe_jobs (job_status, locked_at)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_creator_funding_probe_jobs_pool
        ON creator_funding_probe_jobs (pool_address)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS creator_funding_risk_results (
            result_id BIGSERIAL PRIMARY KEY,
            job_id BIGINT REFERENCES creator_funding_probe_jobs(job_id),
            pool_address VARCHAR(64) NOT NULL REFERENCES pools(pool_address),
            creator_wallet VARCHAR(64) NOT NULL,
            blacklist_version TEXT NOT NULL,
            blacklist_snapshot_hash TEXT NOT NULL,
            blacklist_member_count INTEGER,
            blacklist_source_count INTEGER,
            blacklist_built_at TIMESTAMPTZ,
            trigger_contract_version TEXT NOT NULL,
            probe_contract_version TEXT NOT NULL,
            policy_contract_version TEXT NOT NULL,
            service_wallet_set_version TEXT NOT NULL,
            attempt_number INTEGER NOT NULL,
            decision_sequence INTEGER NOT NULL DEFAULT 1,
            evaluation_kind TEXT NOT NULL DEFAULT 'probe_run',
            is_current BOOLEAN NOT NULL DEFAULT TRUE,
            run_status TEXT NOT NULL,
            risk_tier TEXT NOT NULL,
            policy_action_ready BOOLEAN NOT NULL DEFAULT FALSE,
            action_reason TEXT,
            direct_inbound_blacklist_hit BOOLEAN NOT NULL DEFAULT FALSE,
            multi_hop_inbound_blacklist_hit BOOLEAN NOT NULL DEFAULT FALSE,
            service_wallet_path BOOLEAN NOT NULL DEFAULT FALSE,
            service_wallet_classification_complete BOOLEAN NOT NULL DEFAULT FALSE,
            provider_partial BOOLEAN NOT NULL DEFAULT FALSE,
            budget_exhausted BOOLEAN NOT NULL DEFAULT FALSE,
            probe_coverage_complete BOOLEAN NOT NULL DEFAULT FALSE,
            pre_launch_only BOOLEAN NOT NULL DEFAULT TRUE,
            matched_wallet VARCHAR(64),
            source_seed_wallet VARCHAR(64),
            min_hop_distance INTEGER,
            max_observed_amount_lamports NUMERIC(32,0),
            material_edge_signature VARCHAR(128),
            material_edge_slot BIGINT,
            material_edge_block_time TIMESTAMPTZ,
            coverage_start_time TIMESTAMPTZ,
            coverage_end_time TIMESTAMPTZ,
            oldest_seen_block_time TIMESTAMPTZ,
            newest_seen_block_time TIMESTAMPTZ,
            pages_fetched INTEGER NOT NULL DEFAULT 0,
            wallets_scanned INTEGER NOT NULL DEFAULT 0,
            skipped_wallet_count INTEGER NOT NULL DEFAULT 0,
            started_at TIMESTAMPTZ,
            finished_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            meta JSONB,
            CONSTRAINT uq_creator_funding_risk_results_evaluation UNIQUE (
                pool_address,
                creator_wallet,
                blacklist_version,
                blacklist_snapshot_hash,
                trigger_contract_version,
                probe_contract_version,
                policy_contract_version,
                service_wallet_set_version,
                attempt_number,
                decision_sequence
            ),
            CONSTRAINT ck_creator_funding_risk_results_run_status
                CHECK (
                    run_status IN (
                        'completed',
                        'partial',
                        'budget_exhausted',
                        'failed',
                        'skipped'
                    )
                ),
            CONSTRAINT ck_creator_funding_risk_results_tier
                CHECK (
                    risk_tier IN (
                        'unknown',
                        'none',
                        'low',
                        'medium',
                        'high',
                        'critical'
                    )
                ),
            CONSTRAINT ck_creator_funding_risk_results_eval_kind
                CHECK (evaluation_kind IN ('probe_run', 'policy_reeval')),
            CONSTRAINT ck_creator_funding_risk_results_action_completed
                CHECK (policy_action_ready = FALSE OR run_status = 'completed'),
            CONSTRAINT ck_creator_funding_risk_results_action_reason
                CHECK (policy_action_ready = FALSE OR action_reason IS NOT NULL),
            CONSTRAINT ck_creator_funding_risk_results_action_coverage
                CHECK (policy_action_ready = FALSE OR probe_coverage_complete = TRUE),
            CONSTRAINT ck_creator_funding_risk_results_action_prelaunch
                CHECK (policy_action_ready = FALSE OR pre_launch_only = TRUE),
            CONSTRAINT ck_creator_funding_risk_results_action_not_partial
                CHECK (policy_action_ready = FALSE OR provider_partial = FALSE),
            CONSTRAINT ck_creator_funding_risk_results_action_not_budget
                CHECK (policy_action_ready = FALSE OR budget_exhausted = FALSE),
            CONSTRAINT ck_creator_funding_risk_results_action_no_service_path
                CHECK (policy_action_ready = FALSE OR service_wallet_path = FALSE),
            CONSTRAINT ck_creator_funding_risk_results_action_service_complete
                CHECK (
                    policy_action_ready = FALSE
                    OR service_wallet_classification_complete = TRUE
                ),
            CONSTRAINT ck_creator_funding_risk_results_action_direct_hit
                CHECK (
                    policy_action_ready = FALSE
                    OR direct_inbound_blacklist_hit = TRUE
                ),
            CONSTRAINT ck_creator_funding_risk_results_action_wallet
                CHECK (policy_action_ready = FALSE OR matched_wallet IS NOT NULL),
            CONSTRAINT ck_creator_funding_risk_results_action_direct_hop
                CHECK (policy_action_ready = FALSE OR min_hop_distance = 1),
            CONSTRAINT ck_creator_funding_risk_results_action_amount
                CHECK (
                    policy_action_ready = FALSE
                    OR max_observed_amount_lamports IS NOT NULL
                ),
            CONSTRAINT ck_creator_funding_risk_results_action_signature
                CHECK (
                    policy_action_ready = FALSE
                    OR material_edge_signature IS NOT NULL
                ),
            CONSTRAINT ck_creator_funding_risk_results_action_slot
                CHECK (policy_action_ready = FALSE OR material_edge_slot IS NOT NULL),
            CONSTRAINT ck_creator_funding_risk_results_action_block_time
                CHECK (
                    policy_action_ready = FALSE
                    OR material_edge_block_time IS NOT NULL
                ),
            CONSTRAINT ck_creator_funding_risk_results_none_no_positive
                CHECK (
                    risk_tier <> 'none'
                    OR (
                        direct_inbound_blacklist_hit = FALSE
                        AND multi_hop_inbound_blacklist_hit = FALSE
                        AND service_wallet_path = FALSE
                    )
                ),
            CONSTRAINT ck_creator_funding_risk_results_none_clean_complete
                CHECK (
                    risk_tier <> 'none'
                    OR (
                        run_status = 'completed'
                        AND probe_coverage_complete = TRUE
                        AND provider_partial = FALSE
                        AND budget_exhausted = FALSE
                    )
                ),
            CONSTRAINT ck_creator_funding_risk_results_incomplete_unknown
                CHECK (run_status = 'completed' OR risk_tier = 'unknown'),
            CONSTRAINT ck_creator_funding_risk_results_completed_not_unknown
                CHECK (risk_tier <> 'unknown' OR run_status <> 'completed'),
            CONSTRAINT ck_creator_funding_risk_results_min_hop
                CHECK (min_hop_distance IS NULL OR min_hop_distance >= 1),
            CONSTRAINT ck_creator_funding_risk_results_counters_nonnegative
                CHECK (
                    pages_fetched >= 0
                    AND wallets_scanned >= 0
                    AND skipped_wallet_count >= 0
                )
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_funding_risk_results_current
        ON creator_funding_risk_results (
            pool_address,
            creator_wallet,
            blacklist_version,
            blacklist_snapshot_hash,
            trigger_contract_version,
            probe_contract_version,
            policy_contract_version,
            service_wallet_set_version
        )
        WHERE is_current = TRUE
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_creator_funding_risk_results_reaper_candidates
        ON creator_funding_risk_results (policy_action_ready, risk_tier, finished_at)
        WHERE is_current = TRUE
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_creator_funding_risk_results_active_version
        ON creator_funding_risk_results (
            blacklist_version,
            blacklist_snapshot_hash,
            probe_contract_version,
            policy_contract_version,
            service_wallet_set_version,
            policy_action_ready
        )
        WHERE is_current = TRUE
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_creator_funding_risk_results_current_pool
        ON creator_funding_risk_results (pool_address, is_current)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS creator_funding_risk_edges (
            edge_id BIGSERIAL PRIMARY KEY,
            result_id BIGINT NOT NULL
                REFERENCES creator_funding_risk_results(result_id)
                ON DELETE CASCADE,
            edge_index INTEGER NOT NULL,
            path_id TEXT NOT NULL,
            path_index INTEGER NOT NULL,
            observed_wallet VARCHAR(64) NOT NULL,
            pivot_wallet VARCHAR(64) NOT NULL,
            from_wallet VARCHAR(64) NOT NULL,
            to_wallet VARCHAR(64) NOT NULL,
            counterparty_wallet VARCHAR(64) NOT NULL,
            direction_relative_to_creator TEXT NOT NULL,
            graph_direction TEXT NOT NULL,
            hop_distance INTEGER NOT NULL,
            amount_lamports NUMERIC(32,0),
            signature VARCHAR(128),
            slot BIGINT,
            block_time TIMESTAMPTZ,
            mint TEXT,
            symbol TEXT,
            is_service_wallet BOOLEAN NOT NULL DEFAULT FALSE,
            matched_blacklist_wallet BOOLEAN NOT NULL DEFAULT FALSE,
            matched_source_seed_wallet VARCHAR(64),
            edge_meta JSONB,
            CONSTRAINT uq_creator_funding_risk_edges_edge_order
                UNIQUE (result_id, edge_index),
            CONSTRAINT uq_creator_funding_risk_edges_path_order
                UNIQUE (result_id, path_id, path_index),
            CONSTRAINT ck_creator_funding_risk_edges_direction
                CHECK (direction_relative_to_creator IN ('inbound', 'outbound')),
            CONSTRAINT ck_creator_funding_risk_edges_graph_direction
                CHECK (
                    graph_direction IN (
                        'inbound_upstream',
                        'outbound_downstream',
                        'context'
                    )
                ),
            CONSTRAINT ck_creator_funding_risk_edges_hop
                CHECK (hop_distance >= 1),
            CONSTRAINT ck_creator_funding_risk_edges_path_index
                CHECK (path_index >= 0),
            CONSTRAINT ck_creator_funding_risk_edges_amount
                CHECK (amount_lamports IS NULL OR amount_lamports >= 0)
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_funding_risk_edges_signature
        ON creator_funding_risk_edges (
            result_id,
            signature,
            from_wallet,
            to_wallet,
            hop_distance
        )
        WHERE signature IS NOT NULL
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_creator_funding_risk_edges_result_hop
        ON creator_funding_risk_edges (result_id, hop_distance)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_creator_funding_risk_edges_counterparty
        ON creator_funding_risk_edges (counterparty_wallet)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_creator_funding_risk_edges_blacklist_hop
        ON creator_funding_risk_edges (matched_blacklist_wallet, hop_distance)
        """
    )

    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_pool_discovery_log_creator_funding_trigger
        ON pool_discovery_log (
            program_id,
            validation_status,
            discovered_at,
            pool_id
        )
        WHERE creator_wallet IS NOT NULL
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_pool_discovery_log_creator_funding_trigger")

    op.execute("DROP INDEX IF EXISTS idx_creator_funding_risk_edges_blacklist_hop")
    op.execute("DROP INDEX IF EXISTS idx_creator_funding_risk_edges_counterparty")
    op.execute("DROP INDEX IF EXISTS idx_creator_funding_risk_edges_result_hop")
    op.execute("DROP INDEX IF EXISTS uq_creator_funding_risk_edges_signature")
    op.execute("DROP TABLE IF EXISTS creator_funding_risk_edges")

    op.execute("DROP INDEX IF EXISTS idx_creator_funding_risk_results_current_pool")
    op.execute("DROP INDEX IF EXISTS idx_creator_funding_risk_results_active_version")
    op.execute(
        "DROP INDEX IF EXISTS idx_creator_funding_risk_results_reaper_candidates"
    )
    op.execute("DROP INDEX IF EXISTS uq_creator_funding_risk_results_current")
    op.execute("DROP TABLE IF EXISTS creator_funding_risk_results")

    op.execute("DROP INDEX IF EXISTS idx_creator_funding_probe_jobs_pool")
    op.execute("DROP INDEX IF EXISTS idx_creator_funding_probe_jobs_stale_locks")
    op.execute("DROP INDEX IF EXISTS idx_creator_funding_probe_jobs_claim")
    op.execute("DROP TABLE IF EXISTS creator_funding_probe_jobs")

    op.execute("DROP INDEX IF EXISTS idx_scam_blacklist_snapshots_active_lookup")
    op.execute("DROP INDEX IF EXISTS uq_scam_blacklist_snapshots_active_version")
    op.execute("DROP TABLE IF EXISTS scam_blacklist_snapshots")
