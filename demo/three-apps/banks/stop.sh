#!/usr/bin/env bash
# Stops one bank, and nothing else:   ./stop.sh northgate | eastbridge | cedar     (without a name: all three)
# It keeps its books.
set -euo pipefail
cd "$(dirname "$0")"
for bank in "${@:-northgate eastbridge cedar}"; do for b in $bank; do
  [[ -f "$b.env" ]] || { echo "There is no bank called $b. Choose northgate, eastbridge or cedar." >&2; exit 2; }
  docker compose -p "bank-$b" --env-file "$b.env" stop
  echo "$(sed -n 's/^BANK_NAME=//p' "$b.env") is stopped."
done; done
