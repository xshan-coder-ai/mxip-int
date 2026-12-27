#!/usr/bin/env bash
# Starts one bank, and nothing else:   ./start.sh northgate | eastbridge | cedar     (without a name: all three)
set -euo pipefail
cd "$(dirname "$0")"
for n in psp-to-mxip mxip-core mxip-to-bank; do docker network inspect "$n" >/dev/null 2>&1 || docker network create "$n" >/dev/null; done
for bank in "${@:-northgate eastbridge cedar}"; do for b in $bank; do
  [[ -f "$b.env" ]] || { echo "There is no bank called $b. Choose northgate, eastbridge or cedar." >&2; exit 2; }
  docker compose -p "bank-$b" --env-file "$b.env" up -d --wait --wait-timeout 120
  echo "$(sed -n 's/^BANK_NAME=//p' "$b.env") is running."
done; done
