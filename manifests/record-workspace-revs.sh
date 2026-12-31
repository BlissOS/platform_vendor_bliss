#!/usr/bin/env bash
# Full scan → private YAML snapshots for drift checks.
#
#   private/manifests/workspace-revs.yaml  vendor/bliss + .repo/manifests
#   private/manifests/tree-revs.yaml       every repo project
#
#   manifests/record-workspace-revs.sh
#   manifests/record-workspace-revs.sh --label last-successful-build --note "ISO …"
#   manifests/record-workspace-revs.sh --skip-tree
#
# Fast compare later: manifests/check-workspace-drift.sh
set -euo pipefail

VENDOR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKSPACE="${BLISS_WORKSPACE_DIR:-$(cd "$VENDOR_DIR/../.." && pwd)}"

exec python3 "${VENDOR_DIR}/manifests/workspace_revs.py" \
  --vendor "$VENDOR_DIR" \
  --workspace "$WORKSPACE" \
  record \
  "$@"
