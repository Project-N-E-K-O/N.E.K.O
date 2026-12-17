#!/usr/bin/env bash
# tests/run_nekobox.sh - nekobox quick start for Linux / macOS
#
# Usage (every argument is passed on to `python -m tests.nekobox`):
#   ./tests/run_nekobox.sh check                      # look at this machine before a run
#   ./tests/run_nekobox.sh plan --config one_day      # print the session plan, no network
#   ./tests/run_nekobox.sh run  --config one_day      # one simulated day against the real stack
#
# See tests/nekobox/README.md.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_ROOT"

if [ "$#" -eq 0 ]; then
    set -- check
fi

export PYTHONUTF8=1
exec uv run python -m tests.nekobox "$@"
