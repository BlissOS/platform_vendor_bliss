# Bliss workspace manifest helpers

These scripts are adapted from Bass `vendor_ax86-lite` (`record-workspace-revs`,
`check-workspace-drift`, `update-static`, `find_unmanifested_repos`) for a
repo-managed Bliss OS tree. `vendor/bliss` lives inside `aosptree/`, so the
workspace root is two directories above this vendor checkout.

Living manifests stay branch-based (`.repo/manifests/default.xml` and
`android-x86/*.xml`). SHA pins go in `android-x86/snapshots/`.

## Check uncommitted / unpushed work

From `aosptree/`:

```bash
vendor/bliss/manifests/check-workspace-drift.sh --tree-sync
# optional: refresh network remotes first
vendor/bliss/manifests/check-workspace-drift.sh --tree-sync --fetch
# drifted vs last static snapshot, then offer push + regen
vendor/bliss/manifests/check-workspace-drift.sh --snapshot-drift --push
```

`--tree-sync` walks every `repo` project plus `.repo/manifests`. A checkout is
`UNPUSHED` when HEAD is neither a network/`m/` remote tip nor an ancestor of
one. Use `--fetch` first when tracking refs may be stale. Filesystem remotes
(for example a clone from another local tree) are reported as `LOCAL_REMOTE`;
confirm those SHAs with `verify-snapshot-pins.sh`. `--tree-sync` also compares
each checkout to the last static snapshot.

`--snapshot-drift` reports a manifest checkout when it differs from the last
static snapshot **or** when it is ahead of the last pushed remote branch.
A local snapshot regen can pin unpushed HEADs, so the remote tip is what
shows leftover work such as `device/generic/x86_64_tablet` being ahead of
`ghub/xylobium-x86`. Use `--fetch` to refresh those remote-tracking refs
first. Flagged checkouts print every git remote name and URL, plus the
remote/branch `--push` would use.

```bash
vendor/bliss/manifests/check-workspace-drift.sh --snapshot-drift
vendor/bliss/manifests/check-workspace-drift.sh --snapshot-drift --push
# non-interactive:
vendor/bliss/manifests/check-workspace-drift.sh --snapshot-drift --push --yes --regen
```

`--push` lists those drifted repos, asks before publishing them, then asks
before regenerating the static snapshot. Use `--dry-run` to print the push
commands only. Dirty checkouts are skipped until they are committed.

Find git dirs that `repo` does not know about:

```bash
vendor/bliss/tools/find_unmanifested_repos.sh
```

## Record a baseline and compare later

```bash
vendor/bliss/manifests/record-workspace-revs.sh --label last-successful-build
vendor/bliss/manifests/check-workspace-drift.sh --push-review
```

YAML snapshots are written under `vendor/bliss/private/manifests/` and are not
committed.

## Update the revisional manifest

After the tree is the pin you want:

```bash
vendor/bliss/manifests/update-snapshot.sh
vendor/bliss/manifests/verify-snapshot-pins.sh
```

`update-snapshot.sh` runs `repo manifest -r` and writes
`.repo/manifests/android-x86/snapshots/xylobium-x86-YYYYMMDD.xml`. Do not replace
the living branch manifest with that SHA pin.
