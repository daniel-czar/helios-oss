#!/usr/bin/env bash

set -euo pipefail

usage() {
  cat <<'USAGE'
Run every Fresh PumpSwap Pull J dense chunk sequentially, then write the summary.

Usage:
  dev/ml_lab/scripts/run_fresh_pumpswap_pull_j_all_chunks.sh [extra runner args...]

Notes:
  - Run prepare_fresh_pumpswap_pull_j_pool_lists.sh first.
  - Chunks run in date order and stop on the first failure.
  - Extra args are forwarded to each chunk wrapper and the summary wrapper.
  - Use --plan-only to dry-run the whole sequence.
  - Set STATEMENT_TIMEOUT=10min to override the default 5min timeout.
USAGE
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

scripts=(
  "run_fresh_pumpswap_pull_j_20260526.sh"
  "run_fresh_pumpswap_pull_j_20260527.sh"
  "run_fresh_pumpswap_pull_j_20260528.sh"
  "run_fresh_pumpswap_pull_j_20260529.sh"
  "run_fresh_pumpswap_pull_j_20260530.sh"
  "run_fresh_pumpswap_pull_j_20260531.sh"
  "write_fresh_pumpswap_pull_j_summary.sh"
)

echo "Running Fresh PumpSwap Pull J chunks sequentially"
echo "dataset=fresh_pumpswap_pull_j_v1"
echo "steps=${#scripts[@]}"
echo

step_number=1
for script_name in "${scripts[@]}"; do
  echo "==> [${step_number}/${#scripts[@]}] dev/ml_lab/scripts/${script_name}"
  "${script_dir}/${script_name}" "$@"
  echo
  step_number=$((step_number + 1))
done

echo "Fresh PumpSwap Pull J sequential run complete."
