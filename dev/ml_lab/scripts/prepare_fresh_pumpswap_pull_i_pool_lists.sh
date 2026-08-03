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
  "dev/ml_lab/scripts/prepare_dense_pull_pool_lists.py"
)

for arg in "$@"; do
  cmd+=("${arg}")
done

cmd+=(
  "--chunks-module"
  "dev.ml_lab.lib.fresh_pumpswap_pull_i"
  "--statement-timeout"
  "${statement_timeout}"
)

echo "Preparing Fresh PumpSwap Pull I pool lists"
echo "dataset=fresh_pumpswap_pull_i_v1"
echo "window=2026-05-21T00:00:00Z..2026-05-26T00:00:00Z"
echo "statement_timeout=${statement_timeout}"
echo "command=PYTHONPATH=. ${cmd[*]}"
echo

PYTHONPATH=. "${cmd[@]}"
