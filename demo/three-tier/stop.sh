#!/usr/bin/env bash
# Stops the demo and removes its data. The platform's images stay, so the next start is quicker.
set -euo pipefail
cd "$(dirname "$0")"
export DEMO_WEBHOOK_KEY=not-needed-to-stop DEMO_CLIENT_OWNER_PW=not-needed-to-stop
for part in stage 1-client-app 2-middle-tier 3-bank-tier; do
  docker compose -f "$part/docker-compose.yml" down -v --remove-orphans
done
docker network rm mxdemo-front mxdemo-core mxdemo-bank >/dev/null 2>&1 || true
rm -rf .run 2>/dev/null || docker run --rm -v "$PWD:/d" python:3.13-alpine rm -rf /d/.run    # files written by containers
echo "The demo is stopped."
