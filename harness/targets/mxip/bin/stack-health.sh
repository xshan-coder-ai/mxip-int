#!/usr/bin/env bash
# Stack health (groups.yaml `health`): is the warm stack still up? Exit 0 with "ok", or non-zero with the parts that are
# not running, in one line. The console asks this while the lab is Ready and before each play. Reads only.
set -u
if [ "${1:-}" = kind ]; then
  kubectl --context kind-mxip get nodes >/dev/null 2>&1 || { echo "the kind cluster 'mxip' is not reachable"; exit 1; }
  bad=$(kubectl --context kind-mxip get pods -A --no-headers 2>/dev/null | awk '$4!="Running" && $4!="Completed" {print $2" ("$4")"}' | head -5 | tr '\n' ' ')
  [ -z "$bad" ] && { echo ok; exit 0; }
  echo "not running: $bad"; exit 1
fi
f=deploy/compose/docker-compose.yml
rows=$(docker compose -f "$f" --profile dr ps -a --format '{{.Service}} {{.State}} {{.ExitCode}}' 2>/dev/null)
[ -z "$rows" ] && { echo "the system is not running (no containers)"; exit 1; }
# one-shot services (migrations) exit 0 by design; anything else must be running
bad=$(echo "$rows" | awk '!($2=="running" || ($2=="exited" && $3=="0")) {print $1" ("$2", exit "$3")"}' | tr '\n' ' ')
[ -z "$bad" ] && { echo ok; exit 0; }
echo "not running: $bad"; exit 1
