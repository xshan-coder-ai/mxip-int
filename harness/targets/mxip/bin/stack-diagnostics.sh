#!/usr/bin/env bash
# Stack diagnostics (groups.yaml `on_failure`): container states and logs of a failed compose stack, captured before
# the teardown removes them. Exited or unhealthy containers get their full log (last 300 lines), the rest a tail.
set -u
f=deploy/compose/docker-compose.yml
echo "== containers"
docker compose -f "$f" --profile dr ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Status}}' 2>&1
echo "== host"
docker info --format 'docker {{.ServerVersion}} · {{.OperatingSystem}} · {{.NCPU}} CPUs · {{.MemTotal}} bytes memory' 2>&1
df -h / 2>/dev/null | tail -1 | awk '{print "disk / : " $4 " free of " $2}'
for svc in $(docker compose -f "$f" --profile dr ps -a --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null \
             | awk '$2 != "running" || $3 == "unhealthy" {print $1}'); do
  echo "== logs: $svc (not running or unhealthy)"
  docker compose -f "$f" --profile dr logs --no-color --tail 300 "$svc" 2>&1
done
for svc in $(docker compose -f "$f" --profile dr ps --format '{{.Service}} {{.Health}}' 2>/dev/null | awk '$2 != "unhealthy" {print $1}'); do
  echo "== logs: $svc (last 40 lines)"
  docker compose -f "$f" --profile dr logs --no-color --tail 40 "$svc" 2>&1
done
exit 0
