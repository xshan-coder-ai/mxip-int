#!/usr/bin/env bash
# Stops the screen, and nothing else. The apps carry on.
set -euo pipefail
cd "$(dirname "$0")"
docker compose stop
echo "The screen is stopped."
