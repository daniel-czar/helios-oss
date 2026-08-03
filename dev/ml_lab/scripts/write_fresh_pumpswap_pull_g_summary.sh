#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
project_root="$(cd -- "${script_dir}/../../.." && pwd)"
cd "${project_root}"

statement_timeout="${STATEMENT_TIMEOUT:-5min}"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "Missing .venv Python at ${project_root}/.venv/bin/python" >&2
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
  "dev.ml_lab.lib.fresh_pumpswap_pull_g"
  "--dataset-spec"
  "dev/ml_lab/specs/datasets/fresh_pumpswap_pull_g_v1.yaml"
  "--target-recipe"
  "dev/ml_lab/spec_sources/target_recipes/r_realizable_60s_v2.yaml"
  "--statement-timeout"
  "${statement_timeout}"
  "--reuse-existing-pool-lists"
  "--summary-only"
)

echo "Writing Fresh PumpSwap Pull G standalone readiness summary"
echo "dataset=fresh_pumpswap_pull_g_v1"
echo "statement_timeout=${statement_timeout}"
echo "command=PYTHONPATH=. ${cmd[*]}"
echo

PYTHONPATH=. "${cmd[@]}"
