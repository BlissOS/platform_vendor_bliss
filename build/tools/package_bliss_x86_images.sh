#!/bin/bash
# Package x86 ISO (+ optional OTA / Updater JSON) into images/<buildname>/.
# Usage (AOSP root, after lunch + iso_img):
#   vendor/bliss/build/tools/package_bliss_x86_images.sh [--with-ota]
# Env: BLISS_UPDATER_URI, BLISS_OTA_CHANNEL, PRODUCT_OUT (optional)

set -euo pipefail

WITH_OTA=0
while [ $# -gt 0 ]; do
    case "$1" in
        --with-ota) WITH_OTA=1 ;;
        -h|--help)
            echo "Usage: $0 [--with-ota]"
            exit 0
            ;;
        *)
            echo "[ERROR] Unknown arg: $1" >&2
            exit 1
            ;;
    esac
    shift
done

AOSP_ROOT="${ANDROID_BUILD_TOP:-$PWD}"
SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
PRODUCT_OUT="${PRODUCT_OUT:-}"

if [ -z "$PRODUCT_OUT" ] && command -v get_build_var >/dev/null 2>&1; then
    PRODUCT_OUT="$(get_build_var PRODUCT_OUT 2>/dev/null || true)"
fi

if [ -z "$PRODUCT_OUT" ] || [ ! -d "$PRODUCT_OUT" ]; then
    echo "[ERROR] PRODUCT_OUT is empty or missing — lunch first?" >&2
    exit 1
fi

ISO_FILE="$(find "$PRODUCT_OUT" -maxdepth 1 -type f -name "*.iso" 2>/dev/null | head -n 1)"
if [ -z "$ISO_FILE" ] || [ ! -f "$ISO_FILE" ]; then
    echo "[ERROR] No *.iso under $PRODUCT_OUT — build iso_img first" >&2
    exit 1
fi

ISO_NAME="$(basename "$ISO_FILE")"
BUILD_FILENAME="$(basename -s .iso "$ISO_NAME")"
ISO_DIR="$(dirname "$ISO_FILE")"
IMAGES_DIR="$AOSP_ROOT/images"

if [ -f "$PRODUCT_OUT/Changelog.txt" ]; then
    cp -f "$PRODUCT_OUT/Changelog.txt" \
        "$PRODUCT_OUT/Changelog-${BUILD_FILENAME}.txt"
fi

if [ "$WITH_OTA" -eq 1 ]; then
    OTA_SRC="$(find "$PRODUCT_OUT" -maxdepth 1 -type f \( \
        -name 'Bliss-*.zip' -o -name '*-ota.zip' -o -name '*-ota-*.zip' \
        \) ! -name '*-target_files-*.zip' ! -name '*.sha256' 2>/dev/null | head -n 1)"
    if [ -n "$OTA_SRC" ] && [ -f "$OTA_SRC" ]; then
        OTA_DST="$ISO_DIR/${BUILD_FILENAME}.zip"
        if [ "$(readlink -f "$OTA_SRC")" != "$(readlink -f "$OTA_DST")" ]; then
            ln -f "$OTA_SRC" "$OTA_DST" 2>/dev/null || cp -f "$OTA_SRC" "$OTA_DST"
        fi
        (
            cd "$ISO_DIR" || exit 0
            sha256sum "${BUILD_FILENAME}.zip" > "${BUILD_FILENAME}.zip.sha256sum"
        )
        echo "=> OTA named like ISO: $OTA_DST"
        if [ -z "${BLISS_UPDATER_URI:-}" ]; then
            # Match blissify --ota defaults (≤91-byte props; uri + uri2).
            # Avoid ${VAR:-...{brace}...}: bash truncates :- defaults at the first '}'.
            BLISS_UPDATER_URI='https://sf.net/projects/blissos-x86/files/OTA/{channel}/{device}/{variant}/builds/download'
            if [ -z "${BLISS_UPDATER_URI_2:-}" ]; then
                BLISS_UPDATER_URI_2='https://sf.net/projects/blissos-dev/files/OTA/{channel}/{device}/{variant}/builds/download'
            fi
            echo "=> BLISS_UPDATER_URI defaulted for packaging"
        fi
        PRODUCT_OUT="$PRODUCT_OUT" BLISS_UPDATER_URI="$BLISS_UPDATER_URI" \
            BLISS_UPDATER_URI_2="${BLISS_UPDATER_URI_2:-}" \
            BLISS_OTA_CHANNEL="${BLISS_OTA_CHANNEL:-stable}" \
            bash "$SCRIPT_DIR/generate_ota_updater_manifest.sh" "$OTA_DST" "$ISO_DIR" || \
            echo "[WARN] Updater JSON generation failed — OTA zip is still valid"
    else
        echo "[WARN] --with-ota was set but no Bliss/OTA zip found under $PRODUCT_OUT"
    fi
fi

echo "=> Creating $IMAGES_DIR/$BUILD_FILENAME/"
mkdir -p "$IMAGES_DIR/$BUILD_FILENAME"

echo "=> Copying build artifacts to $IMAGES_DIR/$BUILD_FILENAME/"
cp -v "$ISO_FILE" "$IMAGES_DIR/$BUILD_FILENAME/"
for extra in "$ISO_DIR"/*.sha256 "$ISO_DIR"/*.sha256sum "$ISO_DIR"/*.json "$ISO_DIR"/Changelog*; do
    [ -f "$extra" ] || continue
    case "$(basename "$extra")" in
        installed-files.json|installed-files-*.json|Changelog.txt) continue ;;
    esac
    cp -v "$extra" "$IMAGES_DIR/$BUILD_FILENAME/"
done
if [ -d "$ISO_DIR/ota-upload" ]; then
    cp -a "$ISO_DIR/ota-upload" "$IMAGES_DIR/$BUILD_FILENAME/"
fi
if [ -f "$ISO_DIR/${BUILD_FILENAME}.zip" ]; then
    cp -v "$ISO_DIR/${BUILD_FILENAME}.zip" "$IMAGES_DIR/$BUILD_FILENAME/"
    [ -f "$ISO_DIR/${BUILD_FILENAME}.zip.sha256sum" ] && \
        cp -v "$ISO_DIR/${BUILD_FILENAME}.zip.sha256sum" "$IMAGES_DIR/$BUILD_FILENAME/"
fi

echo "=> ISO packaged: $IMAGES_DIR/$BUILD_FILENAME/$ISO_NAME"
if [ -f "$IMAGES_DIR/$BUILD_FILENAME/${BUILD_FILENAME}.zip" ]; then
    echo "=> OTA packaged: $IMAGES_DIR/$BUILD_FILENAME/${BUILD_FILENAME}.zip"
fi
if [ -f "$IMAGES_DIR/$BUILD_FILENAME/${BUILD_FILENAME}.json" ]; then
    echo "=> Updater JSON: $IMAGES_DIR/$BUILD_FILENAME/${BUILD_FILENAME}.json"
fi
if [ -d "$IMAGES_DIR/$BUILD_FILENAME/ota-upload" ]; then
    echo "=> OTA upload tree: $IMAGES_DIR/$BUILD_FILENAME/ota-upload/"
fi
