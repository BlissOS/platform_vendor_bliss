# blissify (Bliss build helper)

`blissify` lives in `vendor/bliss/build/envsetup.sh` (sourced via `build/envsetup.sh`).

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
| `--ota` | Also produce the OTA zip (x86: `iso_img` + `otapackage`; phones: `mka blissify`) |
| `--ota-uri=URL` | Set `bliss.updater.uri` for the build; with `--ota` also write JSON + `ota-upload/` |
| `--ota-channel=NAME` | Set `ro.bliss.ota.channel` for `{channel}` in the URI template |

When `--ota-uri` is omitted, BlissUpdater uses its default:

`https://downloads.blissroms.org/api/v1/updater/blissroms/{device}/{variant}/`

Helpers:

- `vendor/bliss/build/tools/generate_ota_updater_manifest.{sh,py}`
- `vendor/bliss/build/tools/package_bliss_x86_images.sh`
