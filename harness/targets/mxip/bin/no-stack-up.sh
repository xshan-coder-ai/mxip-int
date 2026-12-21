#!/usr/bin/env bash
# Stack preflight (groups.yaml `preflight`): MXIP's scripts/e2e/run.sh expects an empty Docker host. On a stack left
# up by an earlier run it skips the slow waits and then fails at "5. DevPortal app" (the app already exists, so the
# subscription call gets HTTP 409 and curl exits 22). Refuse early, with the command that clears it. Never deletes.
set -u
# tools the stack's own scripts call (MXIP's scripts/e2e and scripts/k8s-e2e): missing ones refuse the stack with
# their names, instead of the scripts stopping later with "command not found" and unrelated output as the reason
case "${1:-}" in
  kind) tools="docker kind kubectl helm jq curl openssl" ;;
  *)    tools="docker curl jq" ;;
esac
missing=""
for t in $tools; do command -v "$t" >/dev/null 2>&1 || missing="$missing $t"; done
if [ -n "$missing" ]; then
  echo "tools not installed on this computer:$missing. Install them, or leave out the checks of this stack."
  exit 1
fi
f=deploy/compose/docker-compose.yml
up=$(docker compose -f "$f" --profile dr ps -q 2>/dev/null)
if [ -n "$up" ]; then
  echo "a compose stack from an earlier run is still up ($(echo "$up" | wc -l | tr -d ' ') containers)."
  echo "clear it, then start the run again:  docker compose -f $f --profile dr down -v"
  exit 1
fi
if kind get clusters 2>/dev/null | grep -qx mxip && [ "${1:-}" = kind ]; then
  echo "a kind cluster 'mxip' from an earlier run still exists; clear it:  kind delete cluster --name mxip"
  exit 1
fi
echo "no stack up: ok"
