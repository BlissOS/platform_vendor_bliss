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
remote/branch `--push` would use. Each result is labeled `NEEDS_COMMIT`
when the checkout is dirty, `NEEDS_FORK` when BlissOS does not yet have
the repo, and `NEEDS_PUSH` when commits still need to be published.
The summary repeats those three lists.

Writable publish orgs live in `manifests/publish-policy.json`.
The default list is BlissOS, android-generic, and Ananda-Aropa.
android-generic and Ananda-Aropa pushes use the Bliss OS branch names
`xylobium-x86` or `xylobium-x86-celadon`, not upstream `main`/`celadon`.
`android_generic_publish_paths` in that policy file lists checkouts that
publish to android-generic instead of BlissOS, currently
`vendor/intel/mediasdk_c2` and `vendor/intel/external/onevpl-intel-gpu`.
BlissOS-private, BlissRoms, Waydroid, Celadon, bass-core/`los-tv-x86`,
Bliss-Bass, and other upstream GitHub orgs are fetch-only. Private
`bos-private` remotes stay on the checkout for fetch, but publish goes
to public BlissOS. Override the policy file with `BLISS_PUBLISH_POLICY`.
Those checkouts are reported as `NEEDS_RETARGET`, and as `NEEDS_FORK`
or `NEEDS_BRANCH` when BlissOS does not yet have the repo or an
`xylobium-x86` branch. Push prefers an existing
`git@`/`ssh://` remote; HTTPS-only checkouts are `NEEDS_SSH` until
`--prepare` adds one. Local Bass clones (`LOCAL_REMOTE`) and shallow
checkouts (`SHALLOW`) also need `--prepare` so the tool can add the
manifest network remote and `git fetch --unshallow` before publishing.

```bash
vendor/bliss/manifests/check-workspace-drift.sh --snapshot-drift
vendor/bliss/manifests/prepare-publish.sh --dry-run
vendor/bliss/manifests/prepare-publish.sh --yes
vendor/bliss/manifests/prepare-publish.sh --fork --yes
vendor/bliss/manifests/check-workspace-drift.sh --snapshot-drift --push
# non-interactive:
vendor/bliss/manifests/check-workspace-drift.sh --snapshot-drift --push --yes --regen
```

`--prepare` adds the missing remotes and history. `--fork` creates a
missing BlissOS repository. A local `bos` remote is not enough: the
GitHub repo must exist before `--push`. `--push` lists drifted repos,
refuses missing, non-writable, and still-shallow checkouts, asks before
publishing,
then asks before regenerating the static snapshot. Use `--dry-run` to
print the commands only. Dirty checkouts are skipped until they are
committed. After the BlissOS `xylobium-x86` branches exist, retarget the
living manifest with `extend-project` in `android-x86/blissos.xml`.

```bash
vendor/bliss/manifests/release-prep.sh --dry-run
vendor/bliss/manifests/release-prep.sh
```

`release-prep.sh` reads the latest revisional snapshot and the publish
results, then updates `default.xml` and `android-x86/{00-remotes,01-remove,02-android-x86,03-extras,04-custom,05-modified,blissos}.xml`.
It adds the `bos` remote when missing, retargets published BlissOS forks
to `xylobium-x86`, retargets `android_generic_publish_paths` to
`ag-github` / `xylobium-x86`, and replaces living SHA pins with branch
or tag names.
SHA pins stay in `android-x86/snapshots/`.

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
vendor/bliss/manifests/update-snapshot.sh --push --yes
```

`update-snapshot.sh` runs `repo manifest -r` and writes
`.repo/manifests/android-x86/snapshots/xylobium-x86-YYYYMMDD.xml`. It then
verifies the pins and offers to upload that snapshot to
`git@github.com:BlissOS/platform_manifest` on `snapshots/<snapshot-name>`.
The snapshot branch rewrites `default.xml` to include the pinned manifest.
Living `xylobium-x86` and the public README stay unchanged. Use `--no-push`
to write the snapshot file only.

`verify-snapshot-pins.sh` can re-check an existing snapshot. Do not replace
the living branch manifest with that SHA pin.
