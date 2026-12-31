#!/bin/bash
# Fixture test: blissify records .last_command and .build_args_list like Bass.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENVSETUP="${SCRIPT_DIR}/../envsetup.sh"

FAIL=0
pass() { echo "[PASS] $*"; }
fail() { echo "[FAIL] $*"; FAIL=$((FAIL + 1)); }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# Source only the recorder; envsetup.sh needs a full tree for clang/rust probes.
eval "$(sed -n '/^function bliss_record_build_command()/,/^}/p' "$ENVSETUP")"

if ! declare -F bliss_record_build_command >/dev/null; then
    echo "[FAIL] could not load bliss_record_build_command from envsetup.sh"
    exit 1
fi

bliss_record_build_command "$WORK" "blissify --ota --codename=DesktopAlpha x86_64_tablet"
if [ "$(cat "$WORK/.last_command")" = "blissify --ota --codename=DesktopAlpha x86_64_tablet" ]; then
    pass ".last_command stores the latest blissify invocation"
else
    fail ".last_command mismatch: $(cat "$WORK/.last_command" 2>/dev/null || true)"
fi

bliss_record_build_command "$WORK" "blissify -c x86_64_tablet"
if [ "$(cat "$WORK/.last_command")" = "blissify -c x86_64_tablet" ]; then
    pass ".last_command is overwritten by the next invocation"
else
    fail ".last_command was not overwritten"
fi

lines="$(wc -l < "$WORK/.build_args_list")"
if [ "$lines" -eq 2 ]; then
    pass ".build_args_list appends each invocation"
else
    fail ".build_args_list has $lines line(s), expected 2"
    cat "$WORK/.build_args_list"
fi
if grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} \| blissify --ota --codename=DesktopAlpha x86_64_tablet$' "$WORK/.build_args_list" \
    && grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} \| blissify -c x86_64_tablet$' "$WORK/.build_args_list"; then
    pass ".build_args_list uses Bass timestamp | command lines"
else
    fail ".build_args_list format mismatch"
    cat "$WORK/.build_args_list"
fi

if [ "$FAIL" -ne 0 ]; then
    echo "$FAIL fixture assertion(s) failed"
    exit 1
fi
echo "all fixture assertions passed"
