#!/usr/bin/env bash
# Unit test for scripts/ci/apictl-retry.sh (M35) with a fake apictl that fails a set number of times.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
cat > "$T/apictl" <<'SH'
#!/usr/bin/env bash
# FAIL_IMPORT=n: the first n imports fail with the revision race; PUBLISH_MODE: ok | already | late:n
echo "$*" >> "$CALLS"
n=$(grep -c "^$1 " "$CALLS")
case "$1" in
  import)
    [[ " $* " == *" --update "* && " $* " == *" --rotate-revision "* ]] || { echo "missing --update/--rotate-revision"; exit 2; }
    (( n > ${FAIL_IMPORT:-0} )) && { echo "Successfully imported API."; exit 0; }
    echo "Error importing API: 409 revision deployment in progress"; exit 1 ;;
  change-status)
    case "${PUBLISH_MODE:-ok}" in
      ok) echo "PaymentsAPI API state changed successfully!"; exit 0 ;;
      already) echo "Error: The API is already in PUBLISHED state"; exit 1 ;;
      late:*) (( n > ${PUBLISH_MODE#late:} )) && { echo "state changed"; exit 0; }
              echo "Error: Requested API is not available yet"; exit 1 ;;
    esac ;;
esac
SH
chmod +x "$T/apictl"
export PATH="$T:$PATH" APICTL_SLEEP=0 APICTL_PUBLISH_SLEEP=0
# shellcheck source=../../scripts/ci/apictl-retry.sh
source "$ROOT/scripts/ci/apictl-retry.sh"
fails=0
check() { local name="$1" want="$2" calls="$3"; shift 3
  export CALLS="$T/calls.$name"; : > "$CALLS"
  local rc=0; "$@" >/dev/null 2>&1 || rc=$?
  local got; got=$(wc -l < "$CALLS")
  if [[ $rc == "$want" && $got == "$calls" ]]; then echo "ok   $name"; else echo "FAIL $name (rc $rc want $want, calls $got want $calls)"; fails=$((fails+1)); fi
}
FAIL_IMPORT=0 check import-first-try 0 1 apim_import dir k8s params
FAIL_IMPORT=2 check import-race-then-ok 0 3 apim_import dir k8s params
FAIL_IMPORT=9 check import-gives-up 1 5 apim_import dir k8s params
FAIL_IMPORT=9 APICTL_TRIES=3 check import-tries-env 1 3 apim_import dir k8s params
PUBLISH_MODE=ok check publish-ok 0 1 apim_publish PaymentsAPI v1 dev
PUBLISH_MODE=already check publish-already 0 1 apim_publish PaymentsAPI v1 dev
PUBLISH_MODE=late:3 check publish-after-indexing 0 4 apim_publish PaymentsAPI v1 dev
PUBLISH_MODE=late:99 APICTL_PUBLISH_TRIES=4 check publish-gives-up 1 4 apim_publish PaymentsAPI v1 dev
(( fails == 0 )) && echo "apictl-retry: all tests passed" || { echo "apictl-retry: $fails failed"; exit 1; }
