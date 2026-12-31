#!/bin/bash
# Fixture test: snapshot pin verification uses local remote-tracking refs and
# can offer a snapshots/* branch push.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENDOR_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

FAIL=0
pass() { echo "[PASS] $*"; }
fail() { echo "[FAIL] $*"; FAIL=$((FAIL + 1)); }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

git_id() {
    git -C "$1" config user.email "test@example.com"
    git -C "$1" config user.name "Verify Pins"
    git -C "$1" config commit.gpgsign false
}

mkdir -p "$WORK/vendor/manifests" "$WORK/workspace/.repo/manifests/android-x86/snapshots" \
    "$WORK/workspace/packages/apps/Demo" "$WORK/remotes" "$WORK/manifest-remotes"
cp "$VENDOR_DIR/manifests/publish-policy.json" "$WORK/vendor/manifests/publish-policy.json"

git init -q --bare "$WORK/remotes/demo.git"
git init -q "$WORK/workspace/packages/apps/Demo"
git_id "$WORK/workspace/packages/apps/Demo"
echo seed > "$WORK/workspace/packages/apps/Demo/README"
git -C "$WORK/workspace/packages/apps/Demo" add README
git -C "$WORK/workspace/packages/apps/Demo" commit -q -m "seed"
git -C "$WORK/workspace/packages/apps/Demo" branch -M main
git -C "$WORK/workspace/packages/apps/Demo" remote add origin "$WORK/remotes/demo.git"
git -C "$WORK/workspace/packages/apps/Demo" push -q -u origin HEAD
rev="$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse HEAD)"

git init -q --bare "$WORK/manifest-remotes/platform_manifest.git"
git init -q "$WORK/workspace/.repo/manifests"
git_id "$WORK/workspace/.repo/manifests"
echo manifests > "$WORK/workspace/.repo/manifests/README"
mkdir -p "$WORK/workspace/.repo/manifests/android-x86/snapshots"
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="origin" fetch="${WORK}/remotes"/>
  <default remote="origin" revision="main"/>
  <project path="packages/apps/Demo" name="demo" remote="origin" revision="${rev}" dest-branch="main" upstream="main"/>
</manifest>
EOF
git -C "$WORK/workspace/.repo/manifests" add README android-x86/snapshots/xylobium-x86-fixture.xml
git -C "$WORK/workspace/.repo/manifests" commit -q -m "seed manifests"
git -C "$WORK/workspace/.repo/manifests" remote add blissos "$WORK/manifest-remotes/platform_manifest.git"
git -C "$WORK/workspace/.repo/manifests" remote add origin "$WORK/manifest-remotes/platform_manifest.git"

run_verify() {
    python3 "${VENDOR_DIR}/manifests/workspace_revs.py" \
        --vendor "$WORK/vendor" \
        --workspace "$WORK/workspace" \
        verify-pins --snapshot "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" "$@"
}

start="$(date +%s)"
if run_verify --no-push >"$WORK/ok.log" 2>&1; then
    pass "reachable snapshot pin passes verification"
else
    fail "reachable snapshot pin should pass"
    cat "$WORK/ok.log"
fi
elapsed="$(( $(date +%s) - start ))"
if [ "$elapsed" -le 5 ]; then
    pass "local tracking-ref verification finishes quickly"
else
    fail "verification took ${elapsed}s"
fi
if grep -q '\[OK\]' "$WORK/ok.log" && grep -q 'packages/apps/Demo' "$WORK/ok.log"; then
    pass "verified pin is reported from local remote-tracking refs"
else
    fail "verify output missing OK pin"
    cat "$WORK/ok.log"
fi

git -C "$WORK/workspace/packages/apps/Demo" commit -q --allow-empty -m "unpushed"
moved="$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse HEAD)"
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="origin" fetch="${WORK}/remotes"/>
  <default remote="origin" revision="main"/>
  <project path="packages/apps/Demo" name="demo" remote="origin" revision="${moved}" dest-branch="main" upstream="main"/>
</manifest>
EOF
if run_verify --no-push >"$WORK/bad.log" 2>&1; then
    fail "unpushed snapshot pin should fail"
else
    if grep -q 'UNPUSHED' "$WORK/bad.log" && grep -q 'packages/apps/Demo' "$WORK/bad.log"; then
        pass "unpushed snapshot pin is reported as UNPUSHED"
    else
        fail "unpushed verify output missing UNPUSHED"
        cat "$WORK/bad.log"
    fi
fi

# Restore a reachable pin and dry-run the snapshot branch push offer.
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="origin" fetch="${WORK}/remotes"/>
  <default remote="origin" revision="main"/>
  <project path="packages/apps/Demo" name="demo" remote="origin" revision="${rev}" dest-branch="main" upstream="main"/>
</manifest>
EOF
git -C "$WORK/workspace/.repo/manifests" add android-x86/snapshots/xylobium-x86-fixture.xml
if run_verify --push --yes --dry-run >"$WORK/push.log" 2>&1; then
    pass "successful verify can dry-run the snapshot branch push"
else
    fail "verified snapshot dry-run push should succeed"
    cat "$WORK/push.log"
fi
if grep -q 'snapshots/xylobium-x86-fixture' "$WORK/push.log" && grep -q 'DRY-RUN' "$WORK/push.log"; then
    pass "snapshot push targets snapshots/xylobium-x86-fixture"
else
    fail "dry-run missing snapshots/* branch"
    cat "$WORK/push.log"
fi
if grep -q 'rewrite .*default.xml to include android-x86/snapshots/xylobium-x86-fixture.xml' "$WORK/push.log"; then
    pass "snapshot branch dry-run pins default.xml to the snapshot"
else
    fail "dry-run did not pin default.xml for repo init"
    cat "$WORK/push.log"
fi
if grep -q 'BlissOS-private\|origin ' "$WORK/push.log"; then
    fail "snapshot push should not target BlissOS-private/origin"
    cat "$WORK/push.log"
else
    pass "snapshot push stays on the public blissos manifests remote"
fi

if [ "$FAIL" -ne 0 ]; then
    echo "$FAIL fixture assertion(s) failed"
    exit 1
fi
echo "all fixture assertions passed"
