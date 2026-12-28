#!/usr/bin/env bash
# Builds the platform's images from this repository when they are missing, or were built from other sources than the ones
# here now (an earlier version, or another branch). An old integrator starts, but cannot sign in to a bank.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
IMAGES=(mxip/mi:dev mxip/mxtl-ledger:dev mxip/webhook-signer:dev)
STAMP="$ROOT/integration/build/demo-images"         # which sources became which images; never committed
sources() {
  (cd "$ROOT" && find integration services -type f ! -path '*/target/*' ! -path '*/build/*' ! -path '*/__pycache__/*' ! -path '*/resources/connectors/*.zip' ! -name '*.car' \
    | LC_ALL=C sort | tr '\n' '\0' | xargs -0 openssl dgst -sha256 | openssl dgst -sha256 | sed 's/.* //')
}
images() { docker image inspect --format '{{.Id}}' "${IMAGES[@]}" 2>/dev/null; }

now="$(sources)"
if built="$(images)"; then
  [[ -f "$STAMP" && "$(cat "$STAMP")" == "$now"$'\n'"$built" ]] && exit 0
  echo "The platform's images were not built from this version. Building them again, which takes a few minutes."
else
  echo "Building the platform's images, which takes a few minutes."
fi
for tool in mvn make; do
  command -v "$tool" >/dev/null || { echo "Java 21, Maven and make are needed to build the platform's images. Install them and run this again. Missing: $tool" >&2; exit 1; }
done
make -C "$ROOT" build
mkdir -p "$(dirname "$STAMP")"
built="$(images)"
printf '%s\n%s\n' "$now" "$built" > "$STAMP"
