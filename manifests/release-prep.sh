#!/usr/bin/env bash
# Retarget living manifests to published BlissOS remotes and branch names.
# SHA pins stay in android-x86/snapshots/.
#
#   manifests/release-prep.sh --dry-run
#   manifests/release-prep.sh
set -euo pipefail

VENDOR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKSPACE="${BLISS_WORKSPACE_DIR:-$(cd "$VENDOR_DIR/../.." && pwd)}"

exec python3 "${VENDOR_DIR}/manifests/release_prep.py" \
  --vendor "$VENDOR_DIR" \
  --workspace "$WORKSPACE" \
  "$@"
