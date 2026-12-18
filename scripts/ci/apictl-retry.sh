# shellcheck shell=bash
# Shared apictl import/publish with retries (M35). Sourced by scripts/k8s-e2e/run.sh and scripts/dev-deploy.sh.
#
# APIM 4.7 sometimes refuses an import while the previous revision is still being created or deployed (the "revision
# race"), and a fresh import is indexed by the Publisher asynchronously, so Publish can fail for a few seconds.
#   apim_import DIR ENV PARAMS   import with --update --rotate-revision (a retry after a partial import updates
#                                instead of answering 409); APICTL_TRIES tries (default 5), backoff APICTL_SLEEP*n s
#   apim_publish NAME VERSION ENV  Publish until it succeeds or APIM says it is already published / not allowed;
#                                APICTL_PUBLISH_TRIES tries (default 24), APICTL_PUBLISH_SLEEP s apart (default 5)
apim_import() {
  local dir="$1" env="$2" params="$3" tries="${APICTL_TRIES:-5}" i out
  for ((i = 1; i <= tries; i++)); do
    if out=$(apictl import api -f "$dir" -e "$env" --params "$params" --update --rotate-revision -k 2>&1); then
      printf '%s\n' "$out" | tail -2
      return 0
    fi
    printf 'apictl import %s: attempt %d/%d failed: %s\n' "$(basename "$dir")" "$i" "$tries" \
      "$(printf '%s' "$out" | tail -1)" >&2
    ((i < tries)) && sleep $(( ${APICTL_SLEEP:-6} * i ))
  done
  return 1
}

apim_publish() {
  local name="$1" version="$2" env="$3" tries="${APICTL_PUBLISH_TRIES:-24}" i out=""
  for ((i = 1; i <= tries; i++)); do
    out=$(apictl change-status api -a Publish -n "$name" -v "$version" -e "$env" -k 2>&1) && break
    grep -qiE 'already|PUBLISHED|not allowed|invalid' <<<"$out" && break
    ((i < tries)) && sleep "${APICTL_PUBLISH_SLEEP:-5}"
  done
  printf '%s: %s\n' "$name" "$(printf '%s' "$out" | tail -1)"
  ((i <= tries))
}
