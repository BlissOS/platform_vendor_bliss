#!/bin/bash
# Fixture test: --snapshot-drift finds checkouts that moved since the static
# manifest, --push --yes publishes them, and --regen rewrites the snapshot.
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
    git -C "$1" config user.name "Snapshot Drift"
    git -C "$1" config commit.gpgsign false
}

make_repo() {
    local bare="$1" work="$2"
    git init -q --bare "$bare"
    git init -q "$work"
    git_id "$work"
    echo seed > "$work/README"
    git -C "$work" add README
    git -C "$work" commit -q -m "seed"
    git -C "$work" branch -M main
    git -C "$work" remote add origin "$bare"
    git -C "$work" push -q -u origin HEAD
}

run_check() {
    python3 "${VENDOR_DIR}/manifests/workspace_revs.py" \
        --vendor "$WORK/vendor" \
        --workspace "$WORK/workspace" \
        check --snapshot-drift --static-manifest "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" "$@"
}

mkdir -p "$WORK/vendor/manifests" "$WORK/workspace/.repo/manifests/android-x86/snapshots" \
    "$WORK/workspace/packages/apps/Demo" "$WORK/remotes"
cp "$VENDOR_DIR/manifests/update-snapshot.sh" "$WORK/vendor/manifests/update-snapshot.sh"
chmod +x "$WORK/vendor/manifests/update-snapshot.sh"

mkdir -p "$WORK/bin"
cat > "$WORK/bin/repo" <<'EOF'
#!/bin/bash
if [ "$1" = "list" ]; then
    echo "packages/apps/Demo"
    exit 0
fi
if [ "$1" = "manifest" ]; then
    out=""
    while [ $# -gt 0 ]; do
        if [ "$1" = "-o" ]; then
            out="$2"
            shift 2
            continue
        fi
        shift
    done
    rev="$(git -C packages/apps/Demo rev-parse HEAD)"
    cat > "$out" <<XML
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <project path="packages/apps/Demo" name="Demo" remote="origin" revision="${rev}" dest-branch="main" upstream="main"/>
</manifest>
XML
    exit 0
fi
echo "unexpected repo $*" >&2
exit 1
EOF
chmod +x "$WORK/bin/repo"
export PATH="$WORK/bin:$PATH"

make_repo "$WORK/remotes/demo.git" "$WORK/workspace/packages/apps/Demo"
old="$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse HEAD)"
cat > "$WORK/workspace/.repo/manifests/default.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <project path="packages/apps/Demo" name="Demo" remote="origin" revision="main"/>
</manifest>
EOF
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <project path="packages/apps/Demo" name="Demo" remote="origin" revision="${old}" dest-branch="main" upstream="main"/>
</manifest>
EOF

if run_check >"$WORK/clean.log" 2>&1; then
    pass "matching snapshot checkout passes --snapshot-drift"
else
    fail "matching fixture should pass"
    cat "$WORK/clean.log"
fi

echo dirt >> "$WORK/workspace/packages/apps/Demo/README"
if run_check >"$WORK/dirty.log" 2>&1; then
    fail "dirty checkout should fail --snapshot-drift"
else
    if grep -q 'NEEDS_COMMIT' "$WORK/dirty.log" && grep -q 'repos that need commits:' "$WORK/dirty.log"; then
        pass "dirty checkout is labeled NEEDS_COMMIT"
    else
        fail "dirty snapshot-drift output missing NEEDS_COMMIT"
        cat "$WORK/dirty.log"
    fi
fi
git -C "$WORK/workspace/packages/apps/Demo" checkout -q -- README

git -C "$WORK/workspace/packages/apps/Demo" commit -q --allow-empty -m "moved"
if run_check >"$WORK/drift.log" 2>&1; then
    fail "drifted checkout should fail"
else
    if grep -q 'DRIFT' "$WORK/drift.log" && grep -q 'packages/apps/Demo' "$WORK/drift.log" && grep -q 'NEEDS_PUSH' "$WORK/drift.log"; then
        pass "drifted checkout is reported as needing a push"
    else
        fail "drift output missing DRIFT/NEEDS_PUSH"
        cat "$WORK/drift.log"
    fi
    if grep -q 'repos that need a push:' "$WORK/drift.log"; then
        pass "drift summary lists repos that need a push"
    else
        fail "drift summary missing push list"
        cat "$WORK/drift.log"
    fi
    origin_url="$(git -C "$WORK/workspace/packages/apps/Demo" config --get remote.origin.url)"
    if grep -Fq "remote origin  ${origin_url}" "$WORK/drift.log" && grep -Fq -- "-> origin ${origin_url} main" "$WORK/drift.log"; then
        pass "drifted checkout report spells out remote name and URL"
    else
        fail "drift output missing remote name/URL"
        cat "$WORK/drift.log"
    fi
    if grep -q 'AHEAD' "$WORK/drift.log" && grep -q 'ahead=1' "$WORK/drift.log"; then
        pass "drifted checkout is reported as ahead of the remote"
    else
        fail "drift output missing AHEAD/ahead=1"
        cat "$WORK/drift.log"
    fi
fi

# A local snapshot regen can pin the unpushed HEAD. The remote tip must still
# show that the checkout is ahead and needs a push.
moved="$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse HEAD)"
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <project path="packages/apps/Demo" name="Demo" remote="origin" revision="${moved}" dest-branch="main" upstream="main"/>
</manifest>
EOF
if run_check >"$WORK/ahead.log" 2>&1; then
    fail "unpushed checkout matching a local snapshot should still fail"
else
    if grep -q 'AHEAD' "$WORK/ahead.log" && grep -q 'NEEDS_PUSH' "$WORK/ahead.log" && grep -q 'packages/apps/Demo' "$WORK/ahead.log"; then
        pass "snapshot-matching unpushed checkout is still reported from the remote tip"
    else
        fail "remote-ahead output missing AHEAD/NEEDS_PUSH"
        cat "$WORK/ahead.log"
    fi
fi

if run_check --push --yes --dry-run --no-regen >"$WORK/dry.log" 2>&1; then
    :
fi
if grep -q 'DRY-RUN' "$WORK/dry.log" && grep -q 'git -C .* push origin HEAD:refs/heads/main' "$WORK/dry.log"; then
    pass "--push --dry-run shows the push command"
else
    fail "dry-run push output missing"
    cat "$WORK/dry.log"
fi

if run_check --push --yes --regen >"$WORK/push.log" 2>&1; then
    pass "--push --yes --regen succeeds after publishing the drifted checkout"
else
    fail "push/regen fixture should pass"
    cat "$WORK/push.log"
fi
new="$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse HEAD)"
remote="$(git -C "$WORK/remotes/demo.git" rev-parse refs/heads/main)"
if [ "$new" = "$remote" ]; then
    pass "drifted checkout was pushed to origin/main"
else
    fail "remote main is $remote, checkout is $new"
fi
if grep -q "revision=\"${new}\"" "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-"*.xml; then
    pass "regen wrote a snapshot with the new checkout SHA"
else
    fail "regenerated snapshot missing new SHA"
    ls "$WORK/workspace/.repo/manifests/android-x86/snapshots/"
    cat "$WORK/workspace/.repo/manifests/android-x86/snapshots/"xylobium-x86-*.xml
fi

if [ "$FAIL" -ne 0 ]; then
    echo "$FAIL fixture assertion(s) failed"
    exit 1
fi
echo "all fixture assertions passed"
