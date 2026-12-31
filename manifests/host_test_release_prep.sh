#!/bin/bash
# Fixture test: release prep adds the bos remote, retargets a published fork,
# and replaces a living SHA pin with a branch name.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENDOR_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

FAIL=0
pass() { echo "[PASS] $*"; }
fail() { echo "[FAIL] $*"; FAIL=$((FAIL + 1)); }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$WORK/vendor/manifests" \
    "$WORK/workspace/.repo/manifests/android-x86/snapshots" \
    "$WORK/workspace/.repo/manifests/snippets" \
    "$WORK/workspace/packages/apps/Demo" \
    "$WORK/workspace/external/vboot" \
    "$WORK/remotes"
cp "$VENDOR_DIR/manifests/publish-policy.json" "$WORK/vendor/manifests/publish-policy.json"
cp "$VENDOR_DIR/manifests/workspace_revs.py" "$WORK/vendor/manifests/workspace_revs.py"
cp "$VENDOR_DIR/manifests/release_prep.py" "$WORK/vendor/manifests/release_prep.py"

git init -q --bare "$WORK/remotes/platform_demo.git"
git -C "$WORK/remotes/platform_demo.git" symbolic-ref HEAD refs/heads/xylobium-x86
git init -q "$WORK/workspace/packages/apps/Demo"
git -C "$WORK/workspace/packages/apps/Demo" config user.email test@example.com
git -C "$WORK/workspace/packages/apps/Demo" config user.name ReleasePrep
git -C "$WORK/workspace/packages/apps/Demo" config commit.gpgsign false
echo demo > "$WORK/workspace/packages/apps/Demo/README"
git -C "$WORK/workspace/packages/apps/Demo" add README
git -C "$WORK/workspace/packages/apps/Demo" commit -q -m seed
git -C "$WORK/workspace/packages/apps/Demo" branch -M xylobium-x86
git -C "$WORK/workspace/packages/apps/Demo" remote add BlissRoms "$WORK/remotes/platform_demo.git"
git -C "$WORK/workspace/packages/apps/Demo" remote add bos "$WORK/remotes/platform_demo.git"
git -C "$WORK/workspace/packages/apps/Demo" push -q bos xylobium-x86
demo_sha="$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse HEAD)"

git init -q "$WORK/workspace/external/vboot"
git -C "$WORK/workspace/external/vboot" config user.email test@example.com
git -C "$WORK/workspace/external/vboot" config user.name ReleasePrep
git -C "$WORK/workspace/external/vboot" config commit.gpgsign false
echo vboot > "$WORK/workspace/external/vboot/README"
git -C "$WORK/workspace/external/vboot" add README
git -C "$WORK/workspace/external/vboot" commit -q -m seed
git -C "$WORK/workspace/external/vboot" branch -M main
vboot_sha="$(git -C "$WORK/workspace/external/vboot" rev-parse HEAD)"
git -C "$WORK/workspace/external/vboot" update-ref refs/remotes/aosp/main "$vboot_sha"

cat > "$WORK/workspace/.repo/manifests/default.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="aosp" fetch="https://android.googlesource.com" revision="main" />
  <project path="external/vboot" name="platform/external/vboot" remote="aosp" revision="${vboot_sha}" />
  <include name="snippets/bliss.xml" />
  <include name="android-x86/00-remotes.xml" />
  <include name="android-x86/blissos.xml" />
</manifest>
EOF
cat > "$WORK/workspace/.repo/manifests/snippets/bliss.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="BlissRoms" fetch="https://github.com/BlissRoms" revision="xylobium" />
  <project path="packages/apps/Demo" name="platform_demo" remote="BlissRoms" />
</manifest>
EOF
cat > "$WORK/workspace/.repo/manifests/android-x86/00-remotes.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="ghub" fetch="https://github.com/" />
</manifest>
EOF
cat > "$WORK/workspace/.repo/manifests/android-x86/blissos.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
</manifest>
EOF
for rel in 01-remove.xml 02-android-x86.xml 03-extras.xml 04-custom.xml 05-modified.xml; do
    cat > "$WORK/workspace/.repo/manifests/android-x86/$rel" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
</manifest>
EOF
done
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="BlissRoms" fetch="${WORK}/remotes"/>
  <remote name="aosp" fetch="https://android.googlesource.com" revision="main"/>
  <project path="packages/apps/Demo" name="platform_demo" remote="BlissRoms" revision="${demo_sha}" dest-branch="xylobium" upstream="xylobium"/>
  <project path="external/vboot" name="platform/external/vboot" remote="aosp" revision="${vboot_sha}" dest-branch="main" upstream="main"/>
</manifest>
EOF

# Local BlissOS remote base so github_repo_exists / branch checks stay offline.
mkdir -p "$WORK/blissos"
git clone -q --bare "$WORK/remotes/platform_demo.git" "$WORK/blissos/platform_demo"
export BLISS_SKIP_GH=1
export BLISSOS_REMOTE_BASE="$WORK/blissos"

if python3 "$WORK/vendor/manifests/release_prep.py" --workspace "$WORK/workspace" --dry-run >"$WORK/dry.log" 2>&1; then
    pass "dry-run completes"
else
    fail "dry-run failed"
    cat "$WORK/dry.log"
fi
if grep -q 'packages/apps/Demo' "$WORK/dry.log" && grep -q 'external/vboot' "$WORK/dry.log"; then
    pass "dry-run reports the fork retarget and SHA branch rewrite"
else
    fail "dry-run missing expected project updates"
    cat "$WORK/dry.log"
fi
if grep -q 'platform_demo' "$WORK/workspace/.repo/manifests/android-x86/blissos.xml"; then
    fail "dry-run wrote blissos.xml"
else
    pass "dry-run leaves living manifests unchanged"
fi

if python3 "$WORK/vendor/manifests/release_prep.py" --workspace "$WORK/workspace" >"$WORK/write.log" 2>&1; then
    pass "release prep writes living manifests"
else
    fail "release prep write failed"
    cat "$WORK/write.log"
fi
if grep -q 'name="bos"' "$WORK/workspace/.repo/manifests/android-x86/00-remotes.xml"; then
    pass "missing bos remote is added to 00-remotes.xml"
else
    fail "00-remotes.xml missing bos remote"
    cat "$WORK/workspace/.repo/manifests/android-x86/00-remotes.xml"
fi
if grep -q 'extend-project name="platform_demo" remote="bos" revision="xylobium-x86"' "$WORK/workspace/.repo/manifests/android-x86/blissos.xml"; then
    pass "published BlissRoms fork is retargeted with an extend-project branch"
else
    fail "blissos.xml missing platform_demo extend-project"
    cat "$WORK/workspace/.repo/manifests/android-x86/blissos.xml"
fi
if grep -q 'revision="main"' "$WORK/workspace/.repo/manifests/default.xml" && ! grep -q "$vboot_sha" "$WORK/workspace/.repo/manifests/default.xml"; then
    pass "living SHA pin is replaced with a branch name"
else
    fail "default.xml still has the vboot SHA"
    cat "$WORK/workspace/.repo/manifests/default.xml"
fi

if python3 "$WORK/vendor/manifests/release_prep.py" --workspace "$WORK/workspace" --dry-run >"$WORK/again.log" 2>&1 \
    && grep -q 'planned updates: 0' "$WORK/again.log"; then
    pass "a second dry-run reports no remaining living updates"
else
    fail "release prep is not idempotent"
    cat "$WORK/again.log"
fi

if [ "$FAIL" -ne 0 ]; then
    echo "$FAIL fixture assertion(s) failed"
    exit 1
fi
echo "all fixture assertions passed"
