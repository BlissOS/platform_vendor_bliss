# blissify (Bliss build helper)

`blissify` lives in `vendor/bliss/build/envsetup.sh` (sourced via `build/envsetup.sh`).

Each real `blissify` invocation (not `--help`) writes the workspace-root
`.last_command` and appends a timestamped line to `.build_args_list`, matching
Bass `vendor/ax86-lite/tools/build.sh`.

## OFFICIAL x86 allowlist

Devices in `BLISS_X86_OFFICIAL_DEVICES` (currently `x86_64_tablet`):

- Auto-export `BLISS_BUILDTYPE=OFFICIAL` when the env var is unset.
- Build `iso_img` and copy artifacts under `$ANDROID_BUILD_TOP/images/`.
- Still require matching keys in `vendor/bliss-priv` (`config/bliss.mk` demotes to UNOFFICIAL otherwise). Sync that private project via `.repo/local_manifests/bliss-priv.xml` (`BlissLabs-Infra/vendor_bliss-priv`, branch `xylobium`).

Override with an explicit export, e.g. `export BLISS_BUILDTYPE=UNOFFICIAL`, before calling blissify.

## GApps vs vanilla (Bliss OS x86)

Release ISOs are **vanilla**. Do not use `-g` for shipping builds. Distribute GApps as the recovery-flashable zip from [BlissOS/vendor_gapps](https://github.com/BlissOS/vendor_gapps/releases). `blissify -g` still inherits `vendor/gapps/x86_64` for local testing.

## OTA flags

| Flag | Effect |
|------|--------|
| `--ota` | Also produce the OTA zip (x86: `iso_img` + `otapackage`; phones: `mka blissify`). Defaults `bliss.updater.uri` + `bliss.updater.uri2` to blissos-x86 / blissos-dev SF check URLs (`sf.net`, ≤91 bytes each) when `--ota-uri` is omitted. |
| `--ota-uri=URL` | Override `bliss.updater.uri` (≤91 bytes; set `BLISS_UPDATER_URI_2` for a second host); with `--ota` also write JSON + `ota-upload/` |
| `--codename=NAME` | OTA channel (alias: `--ota-channel`). Sets `ro.bliss.ota.channel`, `{channel}` in the URI, and inserts the token into the ISO/zip filename |
| `--ota-channel=NAME` | Same as `--codename` |

Example:

```bash
blissify --ota --codename=DesktopAlpha x86_64_tablet
# alias: blissify --ota --codename=DesktopAlpha x86_iso
```

Filename becomes e.g. `BlissOS-v20.2-x86_64_tablet-OFFICIAL-vanilla-DesktopAlpha-2026120415` (date + hour so same-day builds do not collide).

Default x86 check URLs (tried in order by BlissUpdater):

```text
https://downloads.sf.net/project/blissos-x86/OTA/{channel}/{device}/{variant}/builds
https://downloads.sf.net/project/blissos-dev/OTA/{channel}/{device}/{variant}/builds
```

Upload with `vendor/bliss-tools/upload_images_sf.sh` (dev) or `--release` (blissos-x86). Missing catalogs are logged and skipped; Updater fails gracefully with an empty list.

Helpers:

- `vendor/bliss/build/tools/generate_ota_updater_manifest.{sh,py}`
- `vendor/bliss/build/tools/package_bliss_x86_images.sh`
