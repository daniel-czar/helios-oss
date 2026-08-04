#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

cd "$REPO_ROOT"

RUFF_BIN="$REPO_ROOT/.venv/bin/ruff"
BLACK_BIN="$REPO_ROOT/.venv/bin/black"
MYPY_BIN="$REPO_ROOT/.venv/bin/mypy"

if [[ ! -x "$RUFF_BIN" || ! -x "$BLACK_BIN" || ! -x "$MYPY_BIN" ]]; then
  if command -v ruff >/dev/null 2>&1 && command -v black >/dev/null 2>&1 && command -v mypy >/dev/null 2>&1; then
    RUFF_BIN="$(command -v ruff)"
    BLACK_BIN="$(command -v black)"
    MYPY_BIN="$(command -v mypy)"
  else
    echo "Expected repo-root .venv or active PATH entries for ruff, black, and mypy." >&2
    exit 1
  fi
fi

printf '+ ruff check helios tests dev/ml_lab scripts/offline_measurement_walkthrough.py\n'
"$RUFF_BIN" check helios tests dev/ml_lab scripts/offline_measurement_walkthrough.py

printf '+ black --check helios tests dev/ml_lab scripts/offline_measurement_walkthrough.py\n'
"$BLACK_BIN" --check helios tests dev/ml_lab scripts/offline_measurement_walkthrough.py

printf '+ mypy helios scripts/offline_measurement_walkthrough.py\n'
"$MYPY_BIN" helios scripts/offline_measurement_walkthrough.py
