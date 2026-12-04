#!/bin/bash
# Generate BlissUpdater JSON beside an OTA zip.
# Usage (AOSP root, after lunch):
#   vendor/bliss/build/tools/generate_ota_updater_manifest.sh <ota.zip> [out-dir]
# Env: BLISS_UPDATER_URI (required), BLISS_UPDATER_URI_2 (optional second host),
#      BLISS_OTA_CHANNEL, PRODUCT_OUT (optional)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
ZIP="${1:-}"
OUT_DIR="${2:-}"

if [ -z "$ZIP" ] || [ ! -f "$ZIP" ]; then
    echo "[ERROR] Usage: $0 <ota.zip> [out-dir]" >&2
    echo "        Requires BLISS_UPDATER_URI (HTTPS bliss.updater.uri template)." >&2
    exit 1
fi

if [ -z "${BLISS_UPDATER_URI:-}" ]; then
    echo "[WARN] BLISS_UPDATER_URI unset — skipping Updater JSON" >&2
    exit 0
fi

OUT_DIR="${OUT_DIR:-$(dirname "$ZIP")}"
PRODUCT_OUT="${PRODUCT_OUT:-}"

if [ -z "$PRODUCT_OUT" ] && command -v get_build_var >/dev/null 2>&1; then
    PRODUCT_OUT="$(get_build_var PRODUCT_OUT 2>/dev/null || true)"
fi

gv() {
    local v=""
    if command -v get_build_var >/dev/null 2>&1; then
        v="$(get_build_var "$1" 2>/dev/null || true)"
    fi
    printf '%s' "$v"
}

# BlissUpdater tries uri then uri2; write ota-upload trees for every host.
URI_COMBINED="$BLISS_UPDATER_URI"
if [ -n "${BLISS_UPDATER_URI_2:-}" ] && [[ "$URI_COMBINED" != *"$BLISS_UPDATER_URI_2"* ]]; then
    URI_COMBINED="${URI_COMBINED},${BLISS_UPDATER_URI_2}"
fi

ARGS=(
    --zip "$ZIP"
    --uri "$URI_COMBINED"
    --out-dir "$OUT_DIR"
)

DEVICE="$(gv BLISS_BUILD)"
[ -z "$DEVICE" ] && DEVICE="$(gv TARGET_DEVICE)"
TYPE="$(gv BLISS_BUILDTYPE)"
VARIANT="$(gv BLISS_BUILD_VARIANT)"
INCR="$(gv BUILD_NUMBER)"
[ -z "$INCR" ] && INCR="$(gv BUILD_VERSION_INCREMENTAL)"
VERSION="$(gv BLISS_VERSION)"
if [ -z "$VERSION" ]; then
    MAJ="$(gv BLISS_VERSION_MAJOR)"
    MIN="$(gv BLISS_VERSION_MINOR)"
    if [ -n "$MAJ" ] && [ -n "$MIN" ]; then
        VERSION="${MAJ}.${MIN}"
    elif [ -n "$MAJ" ]; then
        VERSION="$MAJ"
    fi
fi
DATETIME="$(gv BUILD_DATETIME)"
SDK="$(gv PLATFORM_SDK_VERSION)"
PATCH="$(gv PLATFORM_SECURITY_PATCH)"

[ -n "$DEVICE" ] && ARGS+=(--device "$DEVICE")
[ -n "$TYPE" ] && ARGS+=(--type "$TYPE")
[ -n "$VARIANT" ] && ARGS+=(--variant "$VARIANT")
[ -n "$INCR" ] && ARGS+=(--incr "$INCR")
[ -n "$VERSION" ] && ARGS+=(--version "$VERSION")
[ -n "$DATETIME" ] && ARGS+=(--datetime "$DATETIME")
[ -n "$SDK" ] && ARGS+=(--sdk "$SDK")
[ -n "$PATCH" ] && ARGS+=(--patch-level "$PATCH")
CHANNEL="${BLISS_OTA_CHANNEL:-}"
[ -n "$CHANNEL" ] && ARGS+=(--channel "$CHANNEL")

if [ -n "$PRODUCT_OUT" ]; then
    for pf in \
        "$PRODUCT_OUT/system/build.prop" \
        "$PRODUCT_OUT/system/system/build.prop" \
        "$PRODUCT_OUT/product/etc/build.prop" \
        "$PRODUCT_OUT/vendor/build.prop"; do
        [ -f "$pf" ] && ARGS+=(--prop-file "$pf")
    done
fi

python3 "$SCRIPT_DIR/generate_ota_updater_manifest.py" "${ARGS[@]}"
