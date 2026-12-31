#!/bin/bash
# Fixture test: --prepare retargets BlissRoms checkouts, adds SSH remotes,
# rewrites local-only clones onto the manifest URL, and unshallows history.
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
    git -C "$1" config user.name "Prepare Publish"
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
    git -C "$work" branch -M xylobium
    git -C "$work" remote add BlissRoms "$bare"
    git -C "$work" push -q -u BlissRoms HEAD
}

run_check() {
    python3 "${VENDOR_DIR}/manifests/workspace_revs.py" \
        --vendor "$WORK/vendor" \
        --workspace "$WORK/workspace" \
        check --snapshot-drift --static-manifest "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" "$@"
}

mkdir -p "$WORK/vendor/manifests" "$WORK/workspace/.repo/manifests/android-x86/snapshots" \
    "$WORK/workspace/packages/apps/Demo" "$WORK/remotes" "$WORK/blissos" "$WORK/bin"
cp "$VENDOR_DIR/manifests/update-snapshot.sh" "$WORK/vendor/manifests/update-snapshot.sh"
chmod +x "$WORK/vendor/manifests/update-snapshot.sh"

cat > "$WORK/bin/repo" <<'EOF'
#!/bin/bash
if [ "$1" = "list" ]; then
    echo "packages/apps/Demo"
    [ -d vendor/intel/mediasdk_c2 ] && echo "vendor/intel/mediasdk_c2"
    exit 0
fi
echo "unexpected repo $*" >&2
exit 1
EOF
chmod +x "$WORK/bin/repo"
export PATH="$WORK/bin:$PATH"
export BLISS_SKIP_GH=1
export BLISSOS_REMOTE_BASE="$WORK/blissos"

make_repo "$WORK/remotes/platform_demo.git" "$WORK/workspace/packages/apps/Demo"
old="$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse HEAD)"
git -C "$WORK/workspace/packages/apps/Demo" commit -q --allow-empty -m "x86 work"
moved="$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse HEAD)"

cat > "$WORK/workspace/.repo/manifests/default.xml" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="BlissRoms" fetch="ssh://git@github.com/BlissRoms"/>
  <project path="packages/apps/Demo" name="platform_demo" remote="BlissRoms" revision="xylobium"/>
</manifest>
EOF
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="BlissRoms" fetch="${WORK}/remotes"/>
  <project path="packages/apps/Demo" name="platform_demo" remote="BlissRoms" revision="${moved}" dest-branch="xylobium" upstream="xylobium"/>
</manifest>
EOF

if run_check >"$WORK/drift.log" 2>&1; then
    fail "BlissRoms ahead checkout should fail --snapshot-drift"
else
    if grep -q 'NEEDS_RETARGET' "$WORK/drift.log" && grep -q 'NEEDS_FORK' "$WORK/drift.log" && grep -q 'NEEDS_PUSH' "$WORK/drift.log"; then
        pass "BlissRoms checkout is retargeted and marked for a BlissOS fork"
    else
        fail "BlissRoms drift output missing NEEDS_RETARGET/NEEDS_FORK"
        cat "$WORK/drift.log"
    fi
    if grep -q 'repos that need a fork:' "$WORK/drift.log" && grep -q 'repos that need a push:' "$WORK/drift.log"; then
        pass "BlissRoms summary lists fork and push separately"
    else
        fail "BlissRoms summary missing fork/push lists"
        cat "$WORK/drift.log"
    fi
    if grep -q 'BlissRoms' "$WORK/drift.log" && grep -q "${WORK}/blissos/platform_demo" "$WORK/drift.log"; then
        pass "report names the BlissRoms remote and BlissOS publish URL"
    else
        fail "report missing BlissRoms/BlissOS URLs"
        cat "$WORK/drift.log"
    fi
fi

# A leftover bos remote must not hide a missing BlissOS destination.
git -C "$WORK/workspace/packages/apps/Demo" remote add bos "$WORK/blissos/platform_demo"
if run_check >"$WORK/stale-bos.log" 2>&1; then
    fail "stale bos remote should still fail --snapshot-drift"
else
    if grep -q 'NEEDS_FORK' "$WORK/stale-bos.log"; then
        pass "local bos remote does not hide a missing BlissOS repo"
    else
        fail "stale bos remote was treated as an existing BlissOS repo"
        cat "$WORK/stale-bos.log"
    fi
fi
if run_check --push --yes --no-regen >"$WORK/stale-push.log" 2>&1; then
    fail "push should refuse a missing BlissOS destination"
else
    if grep -q 'needs fork\|missing publish\|publish remote missing\|cannot read' "$WORK/stale-push.log" \
        && ! grep -q 'PUSH_FAIL' "$WORK/stale-push.log"; then
        pass "--push refuses a missing BlissOS repo instead of failing the git push"
    else
        fail "--push did not refuse the missing BlissOS destination"
        cat "$WORK/stale-push.log"
    fi
fi
git -C "$WORK/workspace/packages/apps/Demo" remote remove bos

if run_check --prepare --fork --yes --dry-run >"$WORK/prepare-dry.log" 2>&1; then
    :
fi
if grep -q 'DRY-RUN' "$WORK/prepare-dry.log" && grep -q 'git clone --bare' "$WORK/prepare-dry.log"; then
    pass "--prepare --fork --dry-run shows the fork clone"
else
    fail "prepare dry-run missing fork command"
    cat "$WORK/prepare-dry.log"
fi

if run_check --prepare --fork --yes >"$WORK/prepare.log" 2>&1; then
    :
fi
if [ -d "$WORK/blissos/platform_demo" ] && git -C "$WORK/workspace/packages/apps/Demo" remote | grep -qx bos; then
    pass "--prepare --fork creates the BlissOS remote and local bos remote"
else
    fail "prepare did not create BlissOS fork/remote"
    cat "$WORK/prepare.log"
    git -C "$WORK/workspace/packages/apps/Demo" remote -v
fi

# HTTPS-only GitHub remote should grow an SSH push remote.
git -C "$WORK/workspace/packages/apps/Demo" remote remove bos
git -C "$WORK/workspace/packages/apps/Demo" remote add ghub "https://github.com/BlissOS/platform_demo"
if run_check >"$WORK/https.log" 2>&1; then
    :
fi
if grep -q 'NEEDS_SSH' "$WORK/https.log" && grep -q 'git@github.com:BlissOS/platform_demo.git' "$WORK/https.log"; then
    pass "HTTPS-only checkout is marked NEEDS_SSH"
else
    fail "HTTPS-only checkout missing NEEDS_SSH"
    cat "$WORK/https.log"
fi
if run_check --prepare --yes >"$WORK/ssh.log" 2>&1; then
    :
fi
ssh_url="$(git -C "$WORK/workspace/packages/apps/Demo" remote get-url ghub-ssh 2>/dev/null || true)"
https_url="$(git -C "$WORK/workspace/packages/apps/Demo" remote get-url ghub 2>/dev/null || true)"
if [ "$ssh_url" = "git@github.com:BlissOS/platform_demo.git" ] && [ "$https_url" = "https://github.com/BlissOS/platform_demo" ]; then
    pass "--prepare creates ghub-ssh for an HTTPS-only remote"
else
    fail "prepare did not add ghub-ssh (got '$ssh_url', https '$https_url')"
    git -C "$WORK/workspace/packages/apps/Demo" remote -v
    cat "$WORK/ssh.log"
fi

# Local-only clone of another working tree.
git clone -q "$WORK/workspace/packages/apps/Demo" "$WORK/local-src"
rm -rf "$WORK/workspace/packages/apps/Demo"
git clone -q "$WORK/local-src" "$WORK/workspace/packages/apps/Demo"
if run_check >"$WORK/local.log" 2>&1; then
    fail "local-only clone should fail --snapshot-drift"
else
    if grep -q 'LOCAL_REMOTE' "$WORK/local.log"; then
        pass "local-only clone is reported as LOCAL_REMOTE"
    else
        fail "local-only clone missing LOCAL_REMOTE"
        cat "$WORK/local.log"
    fi
fi
if run_check --prepare --yes >"$WORK/local-prepare.log" 2>&1; then
    :
fi
if git -C "$WORK/workspace/packages/apps/Demo" remote get-url ghub >/dev/null 2>&1 \
    || git -C "$WORK/workspace/packages/apps/Demo" remote get-url BlissRoms >/dev/null 2>&1; then
    pass "--prepare adds a network remote for a local-only clone"
else
    fail "prepare did not add a network remote"
    git -C "$WORK/workspace/packages/apps/Demo" remote -v
    cat "$WORK/local-prepare.log"
fi

# Shallow clone needs --unshallow before push.
git init -q "$WORK/shallow-src"
git_id "$WORK/shallow-src"
echo seed > "$WORK/shallow-src/README"
git -C "$WORK/shallow-src" add README
git -C "$WORK/shallow-src" commit -q -m "seed"
git -C "$WORK/shallow-src" commit -q --allow-empty -m "second"
git -C "$WORK/shallow-src" branch -M xylobium
git init -q --bare "$WORK/remotes/shallow.git"
git -C "$WORK/remotes/shallow.git" symbolic-ref HEAD refs/heads/xylobium
git -C "$WORK/shallow-src" push -q "$WORK/remotes/shallow.git" xylobium
rm -rf "$WORK/workspace/packages/apps/Demo"
git clone -q --depth 1 "file://$WORK/remotes/shallow.git" "$WORK/workspace/packages/apps/Demo"
git_id "$WORK/workspace/packages/apps/Demo"
git -C "$WORK/workspace/packages/apps/Demo" checkout -q -B xylobium
git -C "$WORK/workspace/packages/apps/Demo" commit -q --allow-empty -m "shallow work"
if [ "$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse --is-shallow-repository)" != "true" ]; then
    fail "shallow fixture clone is not shallow"
    git -C "$WORK/workspace/packages/apps/Demo" status -sb
    git -C "$WORK/remotes/shallow.git" log --oneline --all
fi
shallow_head="$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse HEAD)"
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="BlissRoms" fetch="${WORK}/remotes"/>
  <project path="packages/apps/Demo" name="platform_demo" remote="BlissRoms" revision="${shallow_head}" dest-branch="xylobium" upstream="xylobium"/>
</manifest>
EOF
if run_check >"$WORK/shallow.log" 2>&1; then
    fail "shallow checkout should fail --snapshot-drift"
else
    if grep -q 'SHALLOW' "$WORK/shallow.log"; then
        pass "shallow checkout is reported as SHALLOW"
    else
        fail "shallow checkout missing SHALLOW"
        cat "$WORK/shallow.log"
    fi
fi
if run_check --prepare --yes >"$WORK/shallow-prepare.log" 2>&1; then
    :
fi
if [ "$(git -C "$WORK/workspace/packages/apps/Demo" rev-parse --is-shallow-repository)" = "false" ] \
    && grep -q 'SHALLOW' "$WORK/shallow.log"; then
    pass "--prepare unshallows a shallow checkout"
else
    fail "prepare did not unshallow the checkout"
    cat "$WORK/shallow-prepare.log"
fi

# bass-core / los-tv-x86 remotes must be forked into BlissOS, not pushed upstream.
git init -q --bare "$WORK/remotes/external_minigbm.git"
git -C "$WORK/remotes/external_minigbm.git" symbolic-ref HEAD refs/heads/lineage-24.0
rm -rf "$WORK/workspace/external/minigbm"
mkdir -p "$WORK/workspace/external/minigbm"
git init -q "$WORK/workspace/external/minigbm"
git_id "$WORK/workspace/external/minigbm"
echo seed > "$WORK/workspace/external/minigbm/README"
git -C "$WORK/workspace/external/minigbm" add README
git -C "$WORK/workspace/external/minigbm" commit -q -m "seed"
git -C "$WORK/workspace/external/minigbm" branch -M lineage-24.0
git -C "$WORK/workspace/external/minigbm" remote add bass-core "$WORK/remotes/external_minigbm.git"
git -C "$WORK/workspace/external/minigbm" push -q -u bass-core HEAD
git -C "$WORK/workspace/external/minigbm" commit -q --allow-empty -m "x86 work"
bass_head="$(git -C "$WORK/workspace/external/minigbm" rev-parse HEAD)"
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="bass-core" fetch="https://github.com/los-tv-x86"/>
  <project path="external/minigbm" name="external_minigbm" remote="bass-core" revision="${bass_head}" dest-branch="lineage-24.0" upstream="lineage-24.0"/>
</manifest>
EOF
if run_check >"$WORK/bass.log" 2>&1; then
    fail "bass-core ahead checkout should fail --snapshot-drift"
else
    if grep -q 'NEEDS_RETARGET' "$WORK/bass.log" && grep -q 'NEEDS_FORK' "$WORK/bass.log" \
        && grep -q 'los-tv-x86/external_minigbm' "$WORK/bass.log" \
        && grep -q 'BlissOS/external_minigbm' "$WORK/bass.log"; then
        pass "bass-core checkout is forked toward BlissOS instead of los-tv-x86"
    else
        fail "bass-core drift output missing BlissOS fork/retarget"
        cat "$WORK/bass.log"
    fi
    if grep -q 'push bass-core' "$WORK/bass.log"; then
        fail "bass-core drift output still proposes a los-tv-x86 push"
        cat "$WORK/bass.log"
    else
        pass "bass-core drift output does not propose pushing to los-tv-x86"
    fi
fi

# Ananda-Aropa is a writable publish org, so aaropa stays on that remote.
export VENDOR_DIR
python3 - <<'PY' >"$WORK/policy.log" 2>&1
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(os.environ["VENDOR_DIR"]) / "manifests"))
import workspace_revs as w

assert w.is_writable_org("Ananda-Aropa"), w.WRITABLE_GITHUB_ORGS
assert not w.is_readonly_remote(
    "ghub", "https://github.com/Ananda-Aropa/bootable_aaropa"
)
assert w.is_readonly_remote("BlissRoms", "ssh://git@github.com/BlissRoms/platform_demo")
assert not w.is_writable_org("BlissOS-private")
assert w.is_readonly_remote(
    "bos-private", "ssh://git@github.com/BlissOS-private/platform_vendor_bliss"
)
print("default policy allows Ananda-Aropa and refuses BlissRoms")
PY
if [ $? -eq 0 ] && grep -q 'default policy allows Ananda-Aropa' "$WORK/policy.log"; then
    pass "publish-policy.json treats Ananda-Aropa as writable and BlissOS-private as fetch-only"
else
    fail "default publish policy did not allow Ananda-Aropa"
    cat "$WORK/policy.log"
fi

# An overridden policy that omits Ananda-Aropa should fork that org instead.
python3 - <<'PY' >"$WORK/policy-override.json"
import json
import os
from pathlib import Path
src = Path(os.environ["VENDOR_DIR"]) / "manifests" / "publish-policy.json"
data = json.loads(src.read_text())
data["writable_github_orgs"] = [
    org for org in data["writable_github_orgs"] if org.lower() != "ananda-aropa"
]
print(json.dumps(data))
PY
BLISS_PUBLISH_POLICY="$WORK/policy-override.json" python3 - <<'PY' >"$WORK/policy-override.log" 2>&1
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(os.environ["VENDOR_DIR"]) / "manifests"))
import workspace_revs as w

assert not w.is_writable_org("Ananda-Aropa")
assert w.is_readonly_remote(
    "ghub", "https://github.com/Ananda-Aropa/bootable_aaropa"
)
print("override policy treats Ananda-Aropa as fetch-only")
PY
if [ $? -eq 0 ] && grep -q 'override policy treats Ananda-Aropa as fetch-only' "$WORK/policy-override.log"; then
    pass "BLISS_PUBLISH_POLICY can drop an org from the writable list"
else
    fail "publish policy override did not make Ananda-Aropa readonly"
    cat "$WORK/policy-override.log"
fi

# A checkout that also has bos-private must publish to the public BlissOS remote.
mkdir -p "$WORK/private" "$WORK/workspace/vendor/bliss"
git init -q --bare "$WORK/remotes/platform_vendor_bliss.git"
git init -q --bare "$WORK/private/platform_vendor_bliss.git"
rm -rf "$WORK/workspace/packages/apps/Demo"
git init -q "$WORK/workspace/vendor/bliss"
git_id "$WORK/workspace/vendor/bliss"
echo seed > "$WORK/workspace/vendor/bliss/README"
git -C "$WORK/workspace/vendor/bliss" add README
git -C "$WORK/workspace/vendor/bliss" commit -q -m "seed"
git -C "$WORK/workspace/vendor/bliss" branch -M xylobium-x86
git -C "$WORK/workspace/vendor/bliss" remote add bos "$WORK/remotes/platform_vendor_bliss.git"
git -C "$WORK/workspace/vendor/bliss" remote add bos-private "$WORK/private/platform_vendor_bliss.git"
git -C "$WORK/workspace/vendor/bliss" push -q -u bos HEAD
git -C "$WORK/workspace/vendor/bliss" commit -q --allow-empty -m "public work"
git -C "$WORK/workspace/vendor/bliss" push -q bos-private HEAD
private_head="$(git -C "$WORK/workspace/vendor/bliss" rev-parse HEAD)"
cat > "$WORK/bin/repo" <<'EOF'
#!/bin/bash
if [ "$1" = "list" ]; then
    echo "vendor/bliss"
    exit 0
fi
echo "unexpected repo $*" >&2
exit 1
EOF
chmod +x "$WORK/bin/repo"
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="bos" fetch="${WORK}/remotes"/>
  <project path="vendor/bliss" name="platform_vendor_bliss" remote="bos" revision="${private_head}" dest-branch="xylobium-x86" upstream="xylobium-x86"/>
</manifest>
EOF
if run_check >"$WORK/private.log" 2>&1; then
    fail "checkout pushed only to bos-private should still need a public push"
    cat "$WORK/private.log"
else
    if grep -q 'NEEDS_PUSH' "$WORK/private.log" && grep -q 'vendor/bliss' "$WORK/private.log"; then
        pass "HEAD present only on bos-private is still labeled NEEDS_PUSH"
    else
        fail "bos-private-only checkout missing NEEDS_PUSH"
        cat "$WORK/private.log"
    fi
    if grep -q 'bos-private' "$WORK/private.log" && grep -Eq 'push bos-private|-> bos-private' "$WORK/private.log"; then
        fail "drift output still proposes a BlissOS-private push"
        cat "$WORK/private.log"
    else
        pass "drift output does not propose pushing to bos-private"
    fi
    if grep -q -- "-> bos ${WORK}/remotes/platform_vendor_bliss.git xylobium-x86" "$WORK/private.log" \
        || grep -q "push bos ${WORK}/remotes/platform_vendor_bliss.git" "$WORK/private.log"; then
        pass "bos-private checkout retargets the push to the public bos remote"
    else
        fail "bos-private checkout did not target the public bos remote"
        cat "$WORK/private.log"
    fi
fi

# Intel codec paths listed for android-generic must not retarget to BlissOS.
mkdir -p "$WORK/workspace/vendor/intel/mediasdk_c2" "$WORK/android-generic"
git init -q --bare "$WORK/remotes/vendor_intel_mediasdk_c2.git"
git -C "$WORK/remotes/vendor_intel_mediasdk_c2.git" symbolic-ref HEAD refs/heads/main
git init -q "$WORK/workspace/vendor/intel/mediasdk_c2"
git_id "$WORK/workspace/vendor/intel/mediasdk_c2"
echo seed > "$WORK/workspace/vendor/intel/mediasdk_c2/README"
git -C "$WORK/workspace/vendor/intel/mediasdk_c2" add README
git -C "$WORK/workspace/vendor/intel/mediasdk_c2" commit -q -m "seed"
git -C "$WORK/workspace/vendor/intel/mediasdk_c2" branch -M main
git -C "$WORK/workspace/vendor/intel/mediasdk_c2" remote add ghub "$WORK/remotes/vendor_intel_mediasdk_c2.git"
git -C "$WORK/workspace/vendor/intel/mediasdk_c2" push -q -u ghub HEAD
git -C "$WORK/workspace/vendor/intel/mediasdk_c2" commit -q --allow-empty -m "x86 work"
codec_head="$(git -C "$WORK/workspace/vendor/intel/mediasdk_c2" rev-parse HEAD)"
export ANDROID_GENERIC_REMOTE_BASE="$WORK/android-generic"
cat > "$WORK/workspace/.repo/manifests/android-x86/snapshots/xylobium-x86-fixture.xml" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="ghub" fetch="https://github.com/"/>
  <project path="vendor/intel/mediasdk_c2" name="Bliss-Bass/vendor_intel_mediasdk_c2" remote="ghub" revision="${codec_head}" dest-branch="main" upstream="main"/>
</manifest>
EOF
if run_check >"$WORK/ag.log" 2>&1; then
    fail "android-generic codec checkout should fail --snapshot-drift"
else
    if grep -q 'NEEDS_RETARGET' "$WORK/ag.log" && grep -q 'NEEDS_FORK' "$WORK/ag.log" \
        && grep -q 'android-generic/vendor_intel_mediasdk_c2' "$WORK/ag.log"; then
        pass "listed Intel codec checkout is retargeted toward android-generic"
    else
        fail "android-generic codec drift output missing AG fork/retarget"
        cat "$WORK/ag.log"
    fi
    if grep -q 'BlissOS/vendor_intel_mediasdk_c2' "$WORK/ag.log"; then
        fail "android-generic codec drift output still proposes a BlissOS fork"
        cat "$WORK/ag.log"
    else
        pass "android-generic codec drift output does not propose a BlissOS fork"
    fi
fi

if [ "$FAIL" -ne 0 ]; then
    echo "$FAIL fixture assertion(s) failed"
    exit 1
fi
echo "all fixture assertions passed"
