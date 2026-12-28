#!/usr/bin/env bash
# Stops everything. Clients, payments and books are kept for the next start.
#   ./stop.sh --clean     also removes them, together with the containers and networks
set -euo pipefail
cd "$(dirname "$0")"
if [[ "${1:-}" != --clean ]]; then
  screen/stop.sh; orbit-pay/stop.sh; mxip/stop.sh; banks/stop.sh
  exit 0
fi
export MXIP_WEBHOOK_KEY=not-needed-to-stop MXIP_CLIENT_OWNER_PW=not-needed-to-stop
docker compose -f screen/docker-compose.yml down -v --remove-orphans
docker compose -f orbit-pay/docker-compose.yml down -v --remove-orphans
docker compose -f mxip/docker-compose.yml down -v --remove-orphans
for b in northgate eastbridge cedar; do docker compose -p "bank-$b" --env-file "banks/$b.env" -f banks/docker-compose.yml down -v --remove-orphans; done
docker network rm psp-to-mxip mxip-core mxip-to-bank >/dev/null 2>&1 || true
rm -rf mxip/.run
echo "Everything is stopped and removed. The platform's images stay, so the next start is quicker."
