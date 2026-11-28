---
id: 36cb8020bb904061
alias: "cycle foster amused jaguar advice correct"
kind: runbook
title: "Runbook – Direct AMM Swap Simulation Testing"
created: 2025-11-29
updated: '2026-11-28'

anchors:
  - id: 7fee4a4a5f2f4c69
    key: procedure
    heading: "Procedure"
  - id: 4edc1c3a0e1b4b88
    key: verification
    heading: "Verify"
---

# Direct AMM swap simulation testing

This procedure runs the direct AMM swap simulation harness against mainnet
pools with `simulateTransaction`. Use it to validate the Raydium V4, Raydium
CPMM, Meteora DAMM v2 and PumpSwap direct swap builders before you enable
direct execution in production. The harness only reads over RPC and submits
no transactions.

This is a historical operating procedure. Its private simulation harness,
pool configuration and captured evidence are not included in this reference
release; role placeholders such as `<private-simulation-harness>` describe
those components and keep their local topology private. The runbook is one
builder-validation surface, not the full operator certification packet for
production venue enablement. The detailed per-venue WSOL certification policy
and evidence standard are not distributed.

## Scope

- Covers the trading service's direct AMM swap builders under
  `helios.trading.direct_swap`.
- Environments: local (with mainnet RPC), staging and pre-production
  validation.
- RPC: HELIUS (preferred) or a mainnet RPC with full history and logs.
- Out of scope: real-money dust trades, enabling `SWAP_PROVIDER=direct` in
  production, and pool selection quality beyond "on-chain simulation passes"
  (liquidity checks are separate).

## Preconditions

- Read access to the real `.env` with HELIUS credentials, not `.env.example`.
- The project's Python 3.11 virtualenv (`.venv`) in the repo root, with
  `pip install -r requirements.txt -r requirements-dev.txt` already run in it.
- Solana stack libraries available: `solana`, `solders`, `spl-token`.
- Network access to the configured mainnet RPC.
- No change control, maintenance window, snapshot or backup is needed.
- Optional: if the run uses shared HELIUS quota, notify the team in the
  trading/dev channel when you run large batches.
- Check HELIUS/RPC rate limits and error rates in the existing observability
  stack, if there is one.
- Make sure the trading services are idle or unaffected; the script runs out
  of band.

Abort the run on:

- repeated RPC 429/5xx responses;
- simulations failing for *all* AMMs, which points to an RPC or config issue;
- any sign that the RPC credentials are misconfigured, such as auth errors.

## Preparation

1. From the repo root, run `ls .venv` to confirm the project venv exists,
   then `ls .env` and confirm by eye that the HELIUS variables are present
   (`HELIUS_RPC_URL`, `HELIUS_API_KEY`). Activate the venv or call Python as
   `.venv/bin/python`.
2. Open `<private-simulation-config>` and confirm that:
   - `CONFIG_VERSION` is up to date for the current test;
   - `TEST_POOLS` lists real, active mainnet pools for Raydium V4, Raydium
     CPMM, Meteora DAMM v2 and PumpSwap;
   - `base_mint` and `base_decimals` are correct for each pool (check them
     against the DB or evidence captures).
3. Choose the RPC URL. Preferred: take the HELIUS URL from `.env` and compose
   `RPC_URL` as the effective `HELIUS_RPC_URL`, including `api-key` if it is
   not already embedded. Alternatively, pass a known good mainnet RPC
   endpoint string directly.

## Procedure

1. Smoke-test a single AMM. This example runs Raydium V4 only:
   ```bash
   cd <repo-root>
   PYTHONPATH=. .venv/bin/python <private-simulation-harness> \
     --rpc-url "$HELIUS_RPC_URL" \
     --amm v4
   ```
   The script prints a header that includes `Config version: <...>` and
   `Direct Swap Simulation Testing`. For the Raydium V4 pool, both `BUY` and
   `SELL` complete with `Simulation SUCCESS` and reasonable CU totals, well
   under 400k. Use this smoke test after any change to the V4 builder or the
   test config.

2. Run the full simulation suite for all AMMs:
   ```bash
   cd <repo-root>
   PYTHONPATH=. .venv/bin/python <private-simulation-harness> \
     --rpc-url "$HELIUS_RPC_URL"
   ```
   For each pool in `TEST_POOLS`, the script runs
   `Testing <name> (<amm_label>) - BUY` and
   `Testing <name> (<amm_label>) - SELL`. Each direction logs:
   - pool state fetch success with plausible reserves;
   - the output calculation (expected/min output);
   - swap instruction build success;
   - transaction build success with the byte size;
   - either `Simulation SUCCESS` with CU consumption, or
     `PRECONDITION_BLOCKED` when the unfunded ephemeral user cannot satisfy
     venue-specific initialized/funded input-account requirements (see
     [Precondition-blocked results](#precondition-blocked-results)).

   The final summary distinguishes `PASS`, `BLOCKED` and true `FAIL` entries
   for each `(AMM, direction)` pair. The harness skips entries that still
   contain placeholder `FILL_FROM_DB` metadata and logs a warning instead of
   failing the entire run.

3. For deeper diagnostics on one AMM, add verbose logging:
   ```bash
   PYTHONPATH=. .venv/bin/python <private-simulation-harness> \
     --rpc-url "$HELIUS_RPC_URL" \
     --amm cpmm \
     -v
   ```
   DEBUG logs show more detail on instruction composition, CU settings and
   any logs returned from `simulateTransaction`. Use this when triaging
   failures for a specific AMM.

## Verify

- **Smoke test:** at least one AMM (Raydium V4) completes both BUY and SELL
  simulations with `SimulationResult.SUCCESS`.
- **Full suite:** when all four AMMs are configured in `TEST_POOLS`, the
  summary shows each AMM with both `BUY` and `SELL` as `✓ PASS`, within these
  compute-unit limits:

  | AMM | Compute units |
  | :-- | :-- |
  | Raydium V4 | ≤ 400k CU |
  | CPMM, Meteora, PumpSwap | ≤ 200k CU each |

- **Logs:** scan for
  - any `InstructionError` or program errors under `Simulation FAILED`;
  - any `PRECONDITION_BLOCKED` summaries;
  - unexpected `AccountNotFound` / `InsufficientFunds` errors. Some
    `InsufficientFunds` errors may appear in logs but should not fail the
    overall simulation when `sig_verify=False` and the whale payer is used;
    confirm that the actual `err` field is `None`.
- **Data checks**, if a single pool fails unexpectedly: validate that the
  pool account still exists with a quick RPC query (or the existing
  rpc_evidence scripts), and confirm that the mints in the config match the
  on-chain mints and decimals.

## Precondition-blocked results

`SimulationResult.PRECONDITION_BLOCKED` means the harness reached the live
on-chain program, but the ephemeral test user lacks the initialized or funded
input accounts that live execution of that direction would require. It can
occur for PumpSwap and other venues or token-input directions that use an
unfunded ephemeral user. Typical causes are missing user input ATAs, missing
wrapped-SOL funding, or zero token balances on sell-path smokes.

Treat the result as a harness limitation and a cue for dedicated venue
certification. It neither proves a builder bug nor
signals a builder pass: proving the full direction end to end needs a funded
or initialized input-account setup.

## Troubleshooting

| Symptom | Likely cause | Remedy |
| :-- | :-- | :-- |
| All AMMs fail with `FETCH_FAILED` | RPC URL misconfigured, HELIUS credentials invalid, or network outage | Validate `--rpc-url` and the `.env` settings. Try a simple `getHealth` / `getBlockHeight` via `solana` or a small Python RPC snippet. |
| One AMM fails with `SIMULATION_FAILED` and `InstructionError` | Builder out of sync with the on-chain program (discriminator, account ordering or PDAs), or the pool config uses wrong mints | Inspect the logs from `SimulationReport.logs`. Cross-check the builder constants against `<private-discriminator-evidence>`. Confirm that the pool entry in `<private-simulation-config>` matches the actual on-chain mints/decimals. |
| `AccountNotFound` or missing ATA errors | Pool account invalid or ATA derivation mismatch | Validate that the pool address still exists and is active. Confirm `base_mint`/`quote_mint` in the test config. |
| `PRECONDITION_BLOCKED` for PumpSwap or other token-input directions | The ephemeral test user lacks the initialized or funded input account state the live direction requires | Re-run with a setup that satisfies the missing preconditions, or use a venue-specific harness that provisions/funds the required user input accounts. Check the returned logs before you classify the result as a pure pool-config/builder failure. |
| Simulations stuck on rate limits or timeouts | HELIUS or RPC rate limit reached | Re-run with fewer AMMs (`--amm` filter). Coordinate run times; consider a dedicated RPC endpoint for heavy validation runs. |

## Rollback

The script is read-only, so rollback means reverting configuration and
builder changes; there are no on-chain actions to undo.

Roll back when simulations consistently fail for one or more AMMs after a
builder or config change, or when the errors indicate builder regressions
(for example discriminator or account-order issues).

1. Revert recent changes to `helios/trading/direct_swap/builders/*` (if
   builder logic was modified) and to `<private-simulation-config>` (if pool
   mappings were changed).
2. Re-run the simulation script on the reverted state for Raydium V4 and at
   least one other AMM to confirm stability.
3. Confirm that simulations pass for the AMMs that passed before the change.
   Document any persistent failures as separate bugs.

## Monitoring

During heavy simulation runs, watch these metrics where available:

- RPC error rate (5xx/429) for HELIUS endpoints;
- latency of `simulateTransaction` calls.

A proposed future alert is a pre-deploy CI step or scheduled job that runs
this script in a controlled environment and alerts if any AMM fails
simulation.

## After the run

- After a successful run across all AMMs, capture a representative log
  snippet (especially the summary) and link it from the retrospective for
  the corresponding change.
- If the run serves as a gate for enabling direct swaps, record the
  `CONFIG_VERSION`, git commit and timestamp for traceability.

## References

- Direct swap builders: `helios/trading/direct_swap/*`
- Simulation harness and config: `<private-simulation-harness>`,
  `<private-simulation-config>`
- Not distributed: the implementation plan, the discriminator verification
  summary and the retrospective for this work.
