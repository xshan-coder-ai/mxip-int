#!/usr/bin/env bash
# Single entry point for the MXIP test and stress harness (M38). See harness/README.md.
#   ./harness/run.sh --profile ci                 # what a PR runs
#   ./harness/run.sh --suite rainy-partner --tag ngb
#   ./harness/run.sh --scenario RN-NGB-B --dry-run
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 harness/runner/runner.py "$@"
