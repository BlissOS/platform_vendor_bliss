#!/usr/bin/env bash
# Fail if a snapshot SHA is not on a local remote-tracking ref or the
# destination branch tip. Defaults to the newest
# android-x86/snapshots/xylobium-x86-*.xml.
#
# Snapshot create+upload lives in update-snapshot.sh. This helper re-checks
# pins and can still offer the snapshots/* branch push.
#
#   manifests/verify-snapshot-pins.sh --no-push
#   manifests/verify-snapshot-pins.sh --push --yes
#   manifests/verify-snapshot-pins.sh .repo/manifests/android-x86/snapshots/xylobium-x86-20261128.xml
set -euo pipefail

VENDOR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKSPACE="${BLISS_WORKSPACE_DIR:-$(cd "$VENDOR_DIR/../.." && pwd)}"
SNAPSHOT=""
EXTRA=()

while [ $# -gt 0 ]; do
    case "$1" in
        --snapshot|--jobs|-j)
            EXTRA+=("$1")
            if [ $# -gt 1 ]; then
                EXTRA+=("$2")
                shift 2
            else
                shift
            fi
            ;;
        -*)
            EXTRA+=("$1")
            shift
            ;;
        *)
            if [ -z "$SNAPSHOT" ]; then
                SNAPSHOT="$1"
            else
                EXTRA+=("$1")
            fi
            shift
            ;;
    esac
done

args=(verify-pins)
if [ -n "$SNAPSHOT" ]; then
    case "$SNAPSHOT" in
        /*) args+=(--snapshot "$SNAPSHOT") ;;
        *)  args+=(--snapshot "$(cd "$WORKSPACE" && pwd)/${SNAPSHOT}") ;;
    esac
fi
if [ "${#EXTRA[@]}" -gt 0 ]; then
    args+=("${EXTRA[@]}")
fi

exec python3 "${VENDOR_DIR}/manifests/workspace_revs.py" \
  --vendor "$VENDOR_DIR" \
  --workspace "$WORKSPACE" \
  "${args[@]}"
