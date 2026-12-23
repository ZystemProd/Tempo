#!/usr/bin/env bash
# Prints the fingerprint of everything built into the apps besides Tempo's own code. Releases with
# the same fingerprint can be installed as a quick code-only update.
set -euo pipefail
cd "$(dirname "$0")/.."
KEY=$(cat requirements.txt run_tempo.py packaging/build-app.sh | sha256sum | cut -c1-16)
# Up to 1.13.0 the fingerprint also covered release.yml. These files build the same app as that
# one did, so they keep its fingerprint and installed apps still get quick updates.
[ "$KEY" = "d55ffe6f19c3d359" ] && KEY=9dd8187ab4c9ad12
echo "$KEY"
