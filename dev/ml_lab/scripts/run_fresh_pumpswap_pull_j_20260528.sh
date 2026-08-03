#!/usr/bin/env bash

set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
"${script_dir}/run_fresh_pumpswap_pull_j_chunk.sh" pull_j_20260528 "$@"
