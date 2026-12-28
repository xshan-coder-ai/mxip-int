#!/usr/bin/env bash
# Starts Orbit Pay, and nothing else.
set -euo pipefail
cd "$(dirname "$0")"
for n in psp-to-mxip mxip-core mxip-to-bank; do docker network inspect "$n" >/dev/null 2>&1 || docker network create "$n" >/dev/null; done
docker compose up -d --wait --wait-timeout 120
echo "Orbit Pay is running."
