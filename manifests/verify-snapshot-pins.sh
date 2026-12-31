#!/usr/bin/env bash
# Fail if a snapshot SHA is not fetchable from its manifest remote.
# Defaults to the newest android-x86/snapshots/xylobium-x86-*.xml.
#
#   manifests/verify-snapshot-pins.sh
#   manifests/verify-snapshot-pins.sh .repo/manifests/android-x86/snapshots/xylobium-x86-20261128.xml
set -euo pipefail

VENDOR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKSPACE="${BLISS_WORKSPACE_DIR:-$(cd "$VENDOR_DIR/../.." && pwd)}"
SNAPSHOT="${1:-}"

args=(verify-pins)
if [ -n "$SNAPSHOT" ]; then
    case "$SNAPSHOT" in
        /*) args+=(--snapshot "$SNAPSHOT") ;;
        *)  args+=(--snapshot "$(cd "$WORKSPACE" && pwd)/${SNAPSHOT}") ;;
    esac
fi

exec python3 "${VENDOR_DIR}/manifests/workspace_revs.py" \
  --vendor "$VENDOR_DIR" \
  --workspace "$WORKSPACE" \
  "${args[@]}"
