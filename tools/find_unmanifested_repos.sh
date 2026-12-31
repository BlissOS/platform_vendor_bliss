#!/bin/bash
#
# tools/find_unmanifested_repos.sh
# Finds local git repositories that are not tracked by repo and optionally
# writes a local manifest. Adapted from vendor_ax86-lite.
#
# Run from the AOSP workspace root, or from anywhere with BLISS_WORKSPACE_DIR.
#
#   vendor/bliss/tools/find_unmanifested_repos.sh
#   vendor/bliss/tools/find_unmanifested_repos.sh --write
#
# This does not update the saved SHA snapshot. That is
# manifests/update-snapshot.sh.
#
set -euo pipefail

WRITE=0
ASSUME_YES=0
while [ $# -gt 0 ]; do
    case "$1" in
        --write) WRITE=1; ASSUME_YES=1; shift ;;
        --yes|-y) ASSUME_YES=1; shift ;;
        --help|-h)
            sed -n '2,16p' "$0"
            exit 0
            ;;
        *)
            echo "unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENDOR_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
WORKSPACE="${BLISS_WORKSPACE_DIR:-}"
if [ -z "$WORKSPACE" ]; then
    if [ -d .repo ]; then
        WORKSPACE="$(pwd)"
    else
        WORKSPACE="$(cd "$VENDOR_DIR/../.." && pwd)"
    fi
fi

if [ ! -d "${WORKSPACE}/.repo" ]; then
    echo "[ERROR] ${WORKSPACE} is not a repo workspace (.repo missing)."
    exit 1
fi

cd "$WORKSPACE"

echo "=> Fetching known repo paths from manifest..."
# repo list can omit local-manifest projects (vendor/bliss-priv). project.list
# is the checkout set repo actually synced. Also treat paths already named in
# the living manifests as known, even if they have not been synced yet.
KNOWN_PATHS="$(
    {
        [ -f .repo/project.list ] && cat .repo/project.list
        repo list --path 2>/dev/null || true
        python3 - <<'PY'
import os, xml.etree.ElementTree as ET
roots = [".repo/manifests/default.xml"]
local = ".repo/local_manifests"
if os.path.isdir(local):
    roots.extend(os.path.join(local, n) for n in sorted(os.listdir(local)) if n.endswith(".xml"))

def walk(path, seen):
    path = os.path.abspath(path)
    if path in seen or not os.path.isfile(path):
        return
    seen.add(path)
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return
    base = os.path.dirname(path)
    for el in root:
        if el.tag == "include" and el.get("name"):
            name = el.get("name")
            walk(name if os.path.isabs(name) else os.path.join(base, name), seen)
        elif el.tag == "project" and el.get("path"):
            print(el.get("path"))
walk(roots[0], set())
for extra in roots[1:]:
    walk(extra, set())
PY
    } | awk 'NF && !seen[$0]++'
)"

echo "=> Searching for untracked .git directories (this may take a moment)..."
FOUND_GITS="$(find . \
    \( -path './.repo' -o -path './out' -o -path './.repo/local_manifests' \) -prune -o \
    -type d -name '.git' -print)"

UNTRACKED_REPOS=()
while IFS= read -r git_dir; do
    [ -z "$git_dir" ] && continue
    repo_path="${git_dir#./}"
    repo_path="${repo_path%/.git}"
    if [ -z "$repo_path" ] || [ "$repo_path" = "." ]; then
        continue
    fi
    if ! printf '%s\n' "$KNOWN_PATHS" | grep -qx "$repo_path"; then
        UNTRACKED_REPOS+=("$repo_path")
    fi
done <<< "$FOUND_GITS"

if [ ${#UNTRACKED_REPOS[@]} -eq 0 ]; then
    echo "=> No untracked repositories found. Everything is in the manifest!"
    exit 0
fi

echo "========================================"
echo " Found ${#UNTRACKED_REPOS[@]} untracked repositories:"
echo "========================================"
for repo_path in "${UNTRACKED_REPOS[@]}"; do
    echo " - $repo_path"
done
echo "========================================"
echo ""

if [ "$WRITE" -eq 0 ] && [ "$ASSUME_YES" -eq 0 ]; then
    if [ -t 0 ]; then
        read -r -p "Do you want to generate a local manifest for these repositories? (y/N) " response
        if [[ ! "$response" =~ ^[Yy]$ ]]; then
            echo "Aborted."
            exit 0
        fi
    else
        echo "Re-run with --write to generate .repo/local_manifests/untracked_repos_*.xml"
        exit 2
    fi
fi

mkdir -p .repo/local_manifests
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
MANIFEST_FILE=".repo/local_manifests/untracked_repos_${TIMESTAMP}.xml"

echo "=> Generating $MANIFEST_FILE..."

FETCH_BASE="https://github.com/"
for repo_path in "${UNTRACKED_REPOS[@]}"; do
    test_branch="$(git -C "$repo_path" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
    test_remote="$(git -C "$repo_path" config --get branch."$test_branch".remote 2>/dev/null || true)"
    [ -z "$test_remote" ] && test_remote="$(git -C "$repo_path" remote | head -n 1)"
    test_url="$(git -C "$repo_path" config --get remote."$test_remote".url 2>/dev/null || true)"

    if [ -n "$test_url" ]; then
        if [[ "$test_url" == git@* ]]; then
            FETCH_BASE="$(echo "$test_url" | sed -E 's/^(git@[^:]+):.*/ssh:\/\/\1/')"
        elif [[ "$test_url" == ssh://* ]]; then
            FETCH_BASE="$(echo "$test_url" | sed -E 's|^(ssh://[^/]+)/.*|\1|')"
        elif [[ "$test_url" == https://* ]]; then
            FETCH_BASE="$(echo "$test_url" | sed -E 's|^(https://[^/]+)/.*|\1/|')"
        fi
        if [ "$FETCH_BASE" != "https://github.com/" ]; then
            break
        fi
    fi
done

cat <<EOF > "$MANIFEST_FILE"
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <!-- Auto-generated local manifest for previously untracked repositories -->
  <remote name="untracked_remote" fetch="$FETCH_BASE" />
EOF

for repo_path in "${UNTRACKED_REPOS[@]}"; do
    branch="$(git -C "$repo_path" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"

    if [ -z "$branch" ] || [ "$branch" = "HEAD" ]; then
        branch="$(git -C "$repo_path" rev-parse HEAD 2>/dev/null || echo main)"
    fi

    remote="$(git -C "$repo_path" config --get branch."$branch".remote 2>/dev/null || true)"
    if [ -z "$remote" ]; then
        remote="$(git -C "$repo_path" remote | head -n 1)"
    fi

    remote_url="$(git -C "$repo_path" config --get remote."$remote".url 2>/dev/null || true)"

    if [ -n "$remote_url" ]; then
        project_name="$(echo "$remote_url" | sed -E 's|.*://[^/]+/||; s|.*@[^:]+:||; s|\.git$||')"
        cat <<EOF >> "$MANIFEST_FILE"
  <project path="$repo_path" name="$project_name" remote="untracked_remote" revision="$branch" />
  <!-- Detected Remote URL: $remote_url -->
EOF
    else
        cat <<EOF >> "$MANIFEST_FILE"
  <project path="$repo_path" name="LOCAL/${repo_path//\//_}" remote="untracked_remote" revision="$branch" />
EOF
    fi
done

cat <<EOF >> "$MANIFEST_FILE"
</manifest>
EOF

echo "=> Success! Manifest saved to $MANIFEST_FILE"
echo "=> NOTE: Review name/remote, then add lasting projects to .repo/manifests rather than leaving them local-only."
