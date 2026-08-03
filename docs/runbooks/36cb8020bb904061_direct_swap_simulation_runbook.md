---
id: 36cb8020bb904061
alias: "cycle foster amused jaguar advice correct"
kind: runbook
title: "Runbook – Direct AMM Swap Simulation Testing"
created: 2025-11-29
updated: 2026-08-03

anchors:
  - id: 7fee4a4a5f2f4c69
    key: procedure
    heading: "3. Procedure (Run)"
  - id: 4edc1c3a0e1b4b88
    key: verification
    heading: "4. Verification"
---

# Runbook – Direct AMM Swap Simulation Testing

## 0. Overview

**Summary (1–3 sentences):**
This runbook describes how to run the direct AMM swap simulation harness against mainnet pools using `simulateTransaction`, in order to validate the Raydium V4, Raydium CPMM, Meteora DAMM v2, and Pumpswap direct swap builders before enabling direct execution in production.
Some venues and directions can still return `PRECONDITION_BLOCKED` when the harness reaches the on-chain program but the ephemeral test user lacks the initialized or funded input accounts that live execution would require. Treat that result as a harness limitation or certification follow-up, not as automatic proof of a builder bug.

**Scope:**
- Applies to the trading service’s direct AMM swap builders under `helios.trading.direct_swap`.
- Environments: local (with mainnet RPC), staging, and pre‑production validation.
- RPC: HELIUS (preferred) or a mainnet RPC with full history and logs.

**Prerequisites:**
- Access/roles:
  - Ability to read the real `.env` with HELIUS credentials (not `.env.example`).
  - Access to the project’s Python 3.11 virtualenv (`.venv`) in the repo root.
  - Network access to the configured mainnet RPC.
- Dependencies:
  - `pip install -r requirements.txt -r requirements-dev.txt` already executed in `.venv`.
  - Solana stack libraries available (`solana`, `solders`, `spl-token`).
- Change controls/maintenance window:
  - Not required; this is read‑only RPC usage (no transactions submitted).

**Non‑goals (optional):**
- This runbook does **not** cover real-money dust trades or enabling `SWAP_PROVIDER=direct` in production.
- It does not validate pool selection quality beyond “on-chain simulation passes” (liquidity checks are separate).

This runbook is one builder-validation surface, not the full operator
certification packet for production venue enablement. The detailed per-venue
WSOL certification policy and evidence standard are not distributed.

Distribution boundary: this is a historical operating procedure. Its private
simulation harness, pool configuration, and captured evidence are not included
in this reference release; role placeholders below describe those components
without publishing their local topology.

---

## 1. Safety & Pre‑checks

- Announce/notify:
  - Optional; if using shared HELIUS quota, notify the team in the trading/dev channel when running large batches.
- Snapshot/backups:
  - Not applicable (read‑only RPC).
- Baseline metrics:
  - Check HELIUS/RPC rate limits and error rates in the existing observability stack (if any).
  - Ensure trading services are either idle or unaffected (this script is out‑of‑band).
- Abort conditions:
  - Repeated RPC 429/5xx responses.
  - Simulations failing for *all* AMMs (likely RPC or config issue).
  - Any sign that RPC credentials are misconfigured (auth errors, etc.).

---

## 2. Preparation

- Validate environment & venv:
  - From repo root:
    - `ls .venv` (ensure project venv exists).
    - `ls .env` and visually confirm HELIUS variables are present (`HELIUS_RPC_URL`, `HELIUS_API_KEY`).
  - Activate venv or call Python via `.venv/bin/python`.
- Confirm test config:
  - Open `<private-simulation-config>` and confirm:
    - `CONFIG_VERSION` is up to date for the current test.
    - `TEST_POOLS` list has real, active mainnet pools for:
      - Raydium V4
      - Raydium CPMM
      - Meteora DAMM v2
      - Pumpswap
    - `base_mint` and `base_decimals` are correct for each pool (check against DB or evidence captures).
- Determine RPC URL:
  - Preferred: use HELIUS URL from `.env`:
    - Compose `RPC_URL` as the effective `HELIUS_RPC_URL` (including `api-key` if not already embedded).
  - Alternatively, use a known good mainnet RPC endpoint string directly.

---

## 3. Procedure (Run)

1) **Action:** Run simulation for a single AMM (smoke test)
   **Command (example, Raydium V4 only):**
   ```bash
   cd <repo-root>
   PYTHONPATH=. .venv/bin/python <private-simulation-harness> \
     --rpc-url "$HELIUS_RPC_URL" \
     --amm v4
   ```
   **Expected:**
   - Script prints header including `Config version: <...>` and `Direct Swap Simulation Testing`.
   - For the Raydium V4 pool, both `BUY` and `SELL` directions complete with `Simulation SUCCESS` and reasonable CU totals (well under 400k).
   **Notes:**
   - Use this as a quick smoke test after any changes to V4 builder or test config.

2) **Action:** Run full simulation suite for all AMMs
   **Command:**
   ```bash
   cd <repo-root>
   PYTHONPATH=. .venv/bin/python <private-simulation-harness> \
     --rpc-url "$HELIUS_RPC_URL"
   ```
**Expected:**
   - For each pool in `TEST_POOLS`, script runs:
     - `Testing <name> (<amm_label>) - BUY`
     - `Testing <name> (<amm_label>) - SELL`
   - Each direction logs:
     - Pool state fetch success with plausible reserves.
     - Output calculation (expected/min output).
     - Swap instruction build success.
     - Transaction build success with byte size.
     - Either:
       - `Simulation SUCCESS` with CU consumption, or
       - `PRECONDITION_BLOCKED` when the unfunded ephemeral user cannot satisfy venue-specific initialized/funded input-account requirements.
   - Final summary clearly distinguishes `PASS`, `BLOCKED`, and true `FAIL` entries for each `(AMM, direction)` pair.
   **Notes:**
  - The harness skips entries that still contain placeholder `FILL_FROM_DB` metadata and logs a warning instead of failing the entire run.

3) **Action:** Run with verbose logging for deeper diagnostics
   **Command (example):**
   ```bash
   PYTHONPATH=. .venv/bin/python <private-simulation-harness> \
     --rpc-url "$HELIUS_RPC_URL" \
     --amm cpmm \
     -v
   ```
   **Expected:**
   - DEBUG logs show more detail on instruction composition, CU settings, and any logs returned from `simulateTransaction`.
   **Notes:**
   - Use when triaging failures for a specific AMM.

---

## 4. Verification

- Smoke tests:
  - Ensure at least one AMM (Raydium V4) completes both BUY and SELL simulations successfully with `SimulationResult.SUCCESS`.
  - For PumpSwap or other venues using an unfunded ephemeral user, `SimulationResult.PRECONDITION_BLOCKED` means the harness reached the live program but still needs a funded or initialized input-account setup to prove the full direction end to end.
- Full suite:
  - When all four AMMs are configured in `TEST_POOLS`, verify:
    - Summary shows each AMM with both `BUY` and `SELL` directions as `✓ PASS`.
    - Compute units:
      - Raydium V4 ≤ 400k CU.
      - CPMM, Meteora, Pumpswap ≤ 200k CU each.
- Logs:
  - Scan logs for:
    - Any `InstructionError` or program errors under `Simulation FAILED`.
    - Any `PRECONDITION_BLOCKED` summaries:
      - These indicate harness/user-account prerequisites rather than an automatically confirmed builder defect.
      - Typical causes are missing user input ATAs, missing wrapped-SOL funding, or zero token balances on sell-path smokes.
    - Unexpected `AccountNotFound` / `InsufficientFunds` errors:
      - Note: some `InsufficientFunds` errors may appear in logs but should not cause the overall simulation to fail when `sig_verify=False` and whale payer is used; confirm actual `err` field is `None`.
- Data checks (if needed):
  - If simulation fails unexpectedly for a single pool:
    - Validate pool account still exists via a quick RPC query (or using existing rpc_evidence scripts).
    - Confirm the mints in config match on-chain mints and decimals.

---

## 5. Rollback

Because this script is read‑only (no transactions submitted), rollback is essentially reverting configuration and builder changes rather than undoing on-chain actions.

- Trigger/criteria for rollback:
  - Simulations consistently fail for one or more AMMs after a builder/config change.
  - Observed errors indicate builder regressions (e.g., discriminator/account order issues).
- Steps:
  1) Revert recent changes to:
     - `helios/trading/direct_swap/builders/*` (if builder logic was modified).
     - `<private-simulation-config>` (if pool mappings were changed).
  2) Re‑run the simulation script on the reverted state for Raydium V4 and at least one other AMM to confirm stability.
- Post‑rollback verification:
  - Confirm simulations pass for the AMMs that passed before the change.
  - Document any persistent failures as separate bugs.

---

## 6. Troubleshooting

**Symptom:** All AMMs fail with `FETCH_FAILED`
**Likely cause:** RPC URL misconfigured, HELIUS credentials invalid, or network outage.
**Remedy:**
- Validate `--rpc-url` and `.env` settings.
- Try a simple `getHealth` / `getBlockHeight` via `solana` or a small Python RPC snippet.

**Symptom:** One AMM fails with `SIMULATION_FAILED` and `InstructionError`
**Likely cause:** Builder out of sync with on-chain program (discriminator, account ordering, or PDAs), or pool config uses wrong mints.
**Remedy:**
- Inspect logs from `SimulationReport.logs`.
- Cross‑check builder constants against `<private-discriminator-evidence>`.
- Confirm the pool entry in `<private-simulation-config>` matches actual
  on-chain mints/decimals.

**Symptom:** `AccountNotFound` or missing ATA errors
**Likely cause:** Pool account invalid or ATA derivation mismatch.
**Remedy:**
- Validate the pool address still exists and is active.
- Confirm `base_mint`/`quote_mint` are correct in test config.

**Symptom:** `PRECONDITION_BLOCKED` for PumpSwap or other token-input directions
**Likely cause:** The harness reached the program entrypoint but the ephemeral test user does not have the initialized or funded input account state that the live swap direction requires.
**Remedy:**
- Use the result as a cue for dedicated venue certification rather than as a builder-pass signal.
- Re-run with a setup that can satisfy the missing preconditions, or use a venue-specific harness that provisions/funds the required user input accounts.
- Do not classify `PRECONDITION_BLOCKED` as a pure pool-config/builder failure without checking the returned logs first.

**Symptom:** Simulations stuck with rate limits / timeouts
**Likely cause:** Hitting HELIUS or RPC rate limit.
**Remedy:**
- Re-run with fewer AMMs (`--amm` filter).
- Coordinate run times; consider using a dedicated RPC endpoint for heavy validation runs.

---

## 7. Observability & Alerts (optional)

- Metrics to monitor during heavy simulation runs (if available):
  - RPC error rate (5xx/429) for HELIUS endpoints.
  - Latency of `simulateTransaction` calls.
- Alerts (future):
  - Consider adding a pre‑deploy CI step or scheduled job that runs this script in a controlled environment and alerts if any AMM fails simulation.

---

## 8. Post‑run Notes

- After a successful run across all AMMs:
  - Capture a representative log snippet (especially the summary) and link it from the retrospective for the corresponding change.
  - If this run is being used as a gate for enabling direct swaps, record the `CONFIG_VERSION`, git commit, and timestamp for traceability.

---

## 9. References

- Implementation plan: not distributed
- Discriminator verification summary: not distributed
- Retrospective for this work: not distributed
- Direct swap builders: `helios/trading/direct_swap/*`
- Simulation scripts:
  - `<private-simulation-harness>`
  - `<private-simulation-config>`
