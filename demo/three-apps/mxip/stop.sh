#!/usr/bin/env bash
# Stops MXIP, and nothing else. It remembers its clients and payments.
set -euo pipefail
cd "$(dirname "$0")"
docker compose -p mxip stop
echo "MXIP is stopped."
