#!/usr/bin/env bash

set -euo pipefail

usage() {
  cat <<'USAGE'
Run one Fresh PumpSwap Pull J dense chunk with the correct dataset/spec/module IDs.

Usage:
  dev/ml_lab/scripts/run_fresh_pumpswap_pull_j_chunk.sh <export_id> [extra runner args...]

Allowed export IDs:
  pull_j_20260526
  pull_j_20260527
  pull_j_20260528
  pull_j_20260529
  pull_j_20260530
  pull_j_20260531

Notes:
  - Run prepare_fresh_pumpswap_pull_j_pool_lists.sh first.
  - This wrapper always uses --reuse-existing-pool-lists and --skip-summary.
  - Set STATEMENT_TIMEOUT=10min to override the default 5min timeout.
USAGE
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

export_id="${1:-}"
if [[ -z "${export_id}" ]]; then
  usage >&2
  exit 2
fi
shift

case "${export_id}" in
  pull_j_20260526 | pull_j_20260527 | pull_j_20260528 | pull_j_20260529 | pull_j_20260530 | pull_j_20260531)
    ;;
  *)
    echo "Unknown Pull J export_id: ${export_id}" >&2
    usage >&2
    exit 2
    ;;
esac

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
project_root="$(cd -- "${script_dir}/../../.." && pwd)"
cd "${project_root}"

statement_timeout="${STATEMENT_TIMEOUT:-5min}"
chunk_manifest="dev/ml_lab/datasets/fresh_pumpswap_pull_j_v1/population_inputs/fresh_pumpswap_pull_j_population_v1/chunk_manifest.json"
needs_chunk_manifest="yes"

for arg in "$@"; do
  if [[ "${arg}" == "--plan-only" ]]; then
    needs_chunk_manifest="no"
    break
  fi
done

if [[ ! -x ".venv/bin/python" ]]; then
  echo "Missing .venv Python at ${project_root}/.venv/bin/python" >&2
  exit 2
fi

if [[ "${needs_chunk_manifest}" == "yes" && ! -f "${chunk_manifest}" ]]; then
  echo "Missing Pull J chunk manifest: ${chunk_manifest}" >&2
  echo "Run dev/ml_lab/scripts/prepare_fresh_pumpswap_pull_j_pool_lists.sh first." >&2
  exit 2
fi

cmd=(
  ".venv/bin/python"
  "dev/ml_lab/scripts/run_dense_pull_data_readiness.py"
)

for arg in "$@"; do
  cmd+=("${arg}")
done

cmd+=(
  "--chunks-module"
  "dev.ml_lab.lib.fresh_pumpswap_pull_j"
  "--dataset-spec"
  "dev/ml_lab/specs/datasets/fresh_pumpswap_pull_j_v1.yaml"
  "--target-recipe"
  "dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml"
  "--statement-timeout"
  "${statement_timeout}"
  "--reuse-existing-pool-lists"
  "--only-export-id"
  "${export_id}"
  "--skip-summary"
)

echo "Running Fresh PumpSwap Pull J chunk"
echo "dataset=fresh_pumpswap_pull_j_v1"
echo "export_id=${export_id}"
echo "statement_timeout=${statement_timeout}"
echo "command=PYTHONPATH=. ${cmd[*]}"
echo

PYTHONPATH=. "${cmd[@]}"
