#!/usr/bin/env bash
# Starts everything: the three banks, MXIP, Orbit Pay and the screen. Each also starts alone, with the start.sh in its own folder.
# Needs: Docker with Compose v2, with about 6 GB of memory for it.
set -euo pipefail
cd "$(dirname "$0")"
banks/start.sh
mxip/start.sh
orbit-pay/start.sh
screen/start.sh
echo
echo "Open http://localhost:8700. The first time, the page sets up three clients, which takes about a minute."
