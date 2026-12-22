#!/usr/bin/env bash
# Stack inventory (groups.yaml `inventory`): one line per part of the running stack, "<part> <image:tag> <image id>",
# recorded in the run manifest so a run says exactly which images it tested (floating tags are flagged by the runner).
# compose (default): every container of the compose project; kind: every container of every pod in the lab cluster
# (KUBECONFIG is the run's own, locked to kind-mxip); testcontainers: the images named in the test sources ($2).
# Read-only; prints nothing for a stack that is not up.
set -u
if [ "${1:-}" = kind ]; then
  kubectl get pods -A -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.name}{" "}{.image}{" "}{.imageID}{"\n"}{end}{end}' 2>/dev/null \
    | sort -u
  exit 0
fi
if [ "${1:-}" = testcontainers ]; then
  # Testcontainers starts and removes its containers inside the build, so the images are read from the test sources
  # ($2: their folder) and their exact ids from the images the build left on this machine (plus Testcontainers' ryuk).
  { grep -rhoE '(Container|DockerImageName\.parse)\("[^"]+"' "${2:-.}" 2>/dev/null | sed -E 's/.*\("([^"]+)"/\1/'
    docker image ls --format '{{.Repository}}:{{.Tag}}' 'testcontainers/ryuk' 2>/dev/null; } | sort -u | while read -r image; do
    [ -n "$image" ] || continue
    part=$(basename "${image%%:*}")
    id=$(docker image inspect --format '{{if .RepoDigests}}{{index .RepoDigests 0}}{{else}}{{.Id}}{{end}}' "$image" 2>/dev/null | head -1)
    echo "$part $image ${id:-unknown}"
  done
  exit 0
fi
f=deploy/compose/docker-compose.yml
docker compose -f "$f" --profile dr ps -a --format '{{.Service}} {{.Image}}' 2>/dev/null | sort -u | while read -r svc image; do
  [ -n "$image" ] || continue
  id=$(docker image inspect --format '{{if .RepoDigests}}{{index .RepoDigests 0}}{{else}}{{.Id}}{{end}}' "$image" 2>/dev/null | head -1)
  echo "$svc $image ${id:-unknown}"
done
exit 0
