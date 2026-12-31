#!/usr/bin/env bash
# Cheap sweep vs last snapshots, or a live dirty/unpushed tree scan.
#
#   private/manifests/workspace-revs.yaml
#   private/manifests/tree-revs.yaml
#
#   manifests/check-workspace-drift.sh
#   manifests/check-workspace-drift.sh --push-review
#   manifests/check-workspace-drift.sh --vendor-only
#   manifests/check-workspace-drift.sh --tree-only
#   manifests/check-workspace-drift.sh --tree-sync
#   manifests/check-workspace-drift.sh --tree-sync --fetch
#   manifests/check-workspace-drift.sh --snapshot-drift
#   manifests/check-workspace-drift.sh --snapshot-drift --push
#   manifests/check-workspace-drift.sh --snapshot-drift --prepare [--fork]
#   manifests/check-workspace-drift.sh --snapshot-drift --push --yes --regen
#
# Exit 2 if any path drifted or is missing vs the snapshot(s).
# --tree-sync exits 2 when a repo checkout has uncommitted changes or a HEAD
# that is not on a network remote. Local filesystem remotes are reported as
# LOCAL_REMOTE; confirm those SHAs with verify-snapshot-pins.sh.
# --snapshot-drift lists manifest projects whose checkout is not the last
# static snapshot revision, or whose HEAD is ahead of the last pushed remote
# branch. --push offers to publish that list, then offers to regenerate the
# snapshot. Use --fetch to update remote-tracking refs first.
# Writable publish orgs are listed in manifests/publish-policy.json.
# Defaults: BlissOS, android-generic, Ananda-Aropa. BlissOS-private is fetch-only.
# android_generic_publish_paths lists Intel codec checkouts that publish to android-generic.
# --prepare retargets BlissRoms, Waydroid, bass-core, and other upstream
# checkouts to BlissOS forks, creates an SSH push remote when only HTTPS exists,
# unshallows history, and can --fork a missing BlissOS repo.
set -euo pipefail

VENDOR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKSPACE="${BLISS_WORKSPACE_DIR:-$(cd "$VENDOR_DIR/../.." && pwd)}"

exec python3 "${VENDOR_DIR}/manifests/workspace_revs.py" \
  --vendor "$VENDOR_DIR" \
  --workspace "$WORKSPACE" \
  check \
  "$@"
