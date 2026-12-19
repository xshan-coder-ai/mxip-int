#!/usr/bin/env bash
# Entry point of the test and stress harness. Works from inside the SUT repository or from a separate checkout:
#   ./harness/run.sh --profile ci                          # target found under harness/targets (one target: no flag)
#   HARNESS_SUT_ROOT=/path/to/sut ./run.sh --target mxip   # harness extracted to its own repository
set -euo pipefail
exec python3 "$(cd "$(dirname "$0")" && pwd)/core/runner.py" "$@"
