#!/usr/bin/env bash
# Add network/SSH remotes, unshallow history, and retarget BlissRoms checkouts
# onto writable BlissOS remotes before a push.
#
#   manifests/prepare-publish.sh
#   manifests/prepare-publish.sh --dry-run
#   manifests/prepare-publish.sh --yes
#   manifests/prepare-publish.sh --fork --yes
set -euo pipefail

VENDOR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKSPACE="${BLISS_WORKSPACE_DIR:-$(cd "$VENDOR_DIR/../.." && pwd)}"

exec python3 "${VENDOR_DIR}/manifests/workspace_revs.py" \
  --vendor "$VENDOR_DIR" \
  --workspace "$WORKSPACE" \
  check --snapshot-drift --prepare \
  "$@"
