#!/bin/bash
# Fixture test: --tree-sync fails on dirty or unpushed checkouts, and treats a
# filesystem-only remote as LOCAL_REMOTE rather than a published pin.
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
    git -C "$1" config user.name "Tree Sync"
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
    git -C "$work" remote add origin "$bare"
    git -C "$work" push -q -u origin HEAD
}

run_check() {
    python3 "${VENDOR_DIR}/manifests/workspace_revs.py" \
        --vendor "$WORK/vendor" \
        --workspace "$WORK/workspace" \
        check --tree-sync --jobs 2 "$@"
}

mkdir -p "$WORK/vendor" "$WORK/workspace/.repo" "$WORK/remotes" \
    "$WORK/workspace/packages/apps/Demo" \
    "$WORK/workspace/.repo/manifests"

# Minimal repo workspace: a fake `repo` on PATH that lists one project.
mkdir -p "$WORK/bin"
cat > "$WORK/bin/repo" <<'EOF'
#!/bin/bash
if [ "$1" = "list" ]; then
    echo "packages/apps/Demo"
    exit 0
fi
echo "unexpected repo $*" >&2
exit 1
EOF
chmod +x "$WORK/bin/repo"
export PATH="$WORK/bin:$PATH"

make_repo "$WORK/remotes/demo.git" "$WORK/workspace/packages/apps/Demo"
make_repo "$WORK/remotes/manifests.git" "$WORK/workspace/.repo/manifests"

if run_check >"$WORK/clean.log" 2>&1; then
    pass "clean pushed checkouts pass --tree-sync"
else
    fail "clean fixture should pass"
    cat "$WORK/clean.log"
fi

echo dirt >> "$WORK/workspace/packages/apps/Demo/README"
if run_check >"$WORK/dirty.log" 2>&1; then
    fail "dirty checkout should fail"
else
    if grep -q 'DIRTY' "$WORK/dirty.log" && grep -q 'NEEDS_COMMIT' "$WORK/dirty.log" && grep -q 'packages/apps/Demo' "$WORK/dirty.log"; then
        pass "dirty checkout fails --tree-sync"
    else
        fail "dirty output missing DIRTY"
        cat "$WORK/dirty.log"
    fi
fi
git -C "$WORK/workspace/packages/apps/Demo" checkout -q -- README

git -C "$WORK/workspace/packages/apps/Demo" commit -q --allow-empty -m "unpushed"
if run_check >"$WORK/unpushed.log" 2>&1; then
    fail "unpushed commit should fail"
else
    if grep -q 'UNPUSHED' "$WORK/unpushed.log" && grep -q 'packages/apps/Demo' "$WORK/unpushed.log"; then
        pass "unpushed commit fails --tree-sync"
    else
        fail "unpushed output missing UNPUSHED"
        cat "$WORK/unpushed.log"
    fi
    origin_url="$(git -C "$WORK/workspace/packages/apps/Demo" config --get remote.origin.url)"
    if grep -Fq "remote origin  ${origin_url}" "$WORK/unpushed.log"; then
        pass "unpushed report spells out remote name and URL"
    else
        fail "unpushed output missing remote name/URL"
        cat "$WORK/unpushed.log"
    fi
fi

# Filesystem remote only: HEAD is on that local origin, but it is not a publish remote.
git clone -q "$WORK/workspace/packages/apps/Demo" "$WORK/local-src"
rm -rf "$WORK/workspace/packages/apps/Demo"
git clone -q "$WORK/local-src" "$WORK/workspace/packages/apps/Demo"
if run_check >"$WORK/local.log" 2>&1; then
    pass "local-only remote is reported without failing by default"
else
    fail "local-only remote should not fail without --fail-local-remote"
    cat "$WORK/local.log"
fi
if grep -q 'LOCAL_REMOTE' "$WORK/local.log"; then
    pass "local-only remote is labeled LOCAL_REMOTE"
else
    fail "local-only remote missing LOCAL_REMOTE"
    cat "$WORK/local.log"
fi
if run_check --fail-local-remote >"$WORK/local-fail.log" 2>&1; then
    fail "--fail-local-remote should fail"
else
    pass "--fail-local-remote fails on filesystem remotes"
fi

if [ "$FAIL" -ne 0 ]; then
    echo "$FAIL fixture assertion(s) failed"
    exit 1
fi
echo "all fixture assertions passed"
