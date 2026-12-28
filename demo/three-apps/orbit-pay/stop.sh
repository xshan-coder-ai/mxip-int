#!/usr/bin/env bash
# Stops Orbit Pay, and nothing else. It remembers its clients, tokens and payments.
set -euo pipefail
cd "$(dirname "$0")"
docker compose stop
echo "Orbit Pay is stopped."
