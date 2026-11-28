#!/usr/bin/env python3
# Generate BlissUpdater JSON next to an OTA zip.
# The device GETs bliss.updater.uri; this writes that document and a zip URL
# on the same host/path (folder or subdomain from --uri).
#
# Placeholders in --uri: {device} {variant} {type} {incr} {channel}

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlparse, urlunparse


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_metadata_from_zip(zip_path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with zipfile.ZipFile(zip_path) as zf:
            name = None
            for candidate in (
                "META-INF/com/android/metadata",
                "META-INF/com/android/metadata.txt",
            ):
                if candidate in zf.namelist():
                    name = candidate
                    break
            if not name:
                return out
            for raw in zf.read(name).decode("utf-8", errors="replace").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                out[key.strip()] = val.strip()
    except (OSError, zipfile.BadZipFile) as exc:
        print(f"[WARN] Could not read OTA metadata: {exc}", file=sys.stderr)
    return out


def parse_prop_file(path: Path) -> dict[str, str]:
    props: dict[str, str] = {}
    if not path.is_file():
        return props
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        props[key.strip()] = val.strip()
    return props


def first(*vals: str | None) -> str:
    for v in vals:
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


def path_token(value: str, fallback: str) -> str:
    cleaned = "".join(
        c if c.isalnum() or c in "._-" else "-" for c in value.strip().lower()
    ).strip("-")
    return cleaned or fallback


def resolve_uri(
    template: str, device: str, reltype: str, incr: str, channel: str, variant: str
) -> str:
    return (
        template.replace("{device}", device)
        .replace("{variant}", variant)
        .replace("{type}", reltype.lower())
        .replace("{incr}", incr)
        .replace("{channel}", channel)
    )


def zip_download_url(resolved_check_uri: str, filename: str) -> str:
    parsed = urlparse(resolved_check_uri)
    path = parsed.path.rstrip("/") or "/"
    parent = path.rsplit("/", 1)[0] if "/" in path else ""
    zip_path = f"{parent}/{filename}" if parent else f"/{filename}"
    if not zip_path.startswith("/"):
        zip_path = "/" + zip_path
    return urlunparse((parsed.scheme, parsed.netloc, zip_path, "", "", ""))


def upload_relpath(resolved_check_uri: str) -> str:
    parsed = urlparse(resolved_check_uri)
    path = parsed.path.lstrip("/")
    return path or "builds"


def main() -> int:
    ap = argparse.ArgumentParser(description="Write BlissUpdater OTA JSON for a zip")
    ap.add_argument("--zip", required=True, type=Path)
    ap.add_argument("--uri", required=True, help="bliss.updater.uri template (HTTPS)")
    ap.add_argument("--out-dir", required=True, type=Path)
    ap.add_argument("--prop-file", action="append", default=[], type=Path)
    ap.add_argument("--device", default="")
    ap.add_argument("--type", dest="reltype", default="")
    ap.add_argument("--incr", default="")
    ap.add_argument("--channel", default="")
    ap.add_argument("--variant", default="")
    ap.add_argument("--version", default="")
    ap.add_argument("--datetime", default="")
    ap.add_argument("--sdk", default="")
    ap.add_argument("--patch-level", default="")
    args = ap.parse_args()

    zip_path = args.zip.resolve()
    if not zip_path.is_file():
        print(f"[ERROR] OTA zip not found: {zip_path}", file=sys.stderr)
        return 1

    props: dict[str, str] = {}
    for pf in args.prop_file:
        props.update(parse_prop_file(pf))
    meta = parse_metadata_from_zip(zip_path)

    device = first(
        args.device,
        props.get("ro.bliss.device"),
        props.get("ro.lineage.device"),
        props.get("ro.product.device"),
        meta.get("pre-device"),
    )
    reltype = first(
        args.reltype,
        props.get("ro.bliss.build.status"),
        props.get("ro.lineage.releasetype"),
        "UNOFFICIAL",
    )
    variant = path_token(
        first(
            args.variant,
            props.get("ro.bliss.build.variant"),
            "vanilla",
        ),
        "vanilla",
    )
    incr = first(
        args.incr,
        props.get("ro.build.version.incremental"),
        props.get("ro.bliss.version"),
        props.get("ro.lineage.version"),
    )
    channel = path_token(
        first(args.channel, props.get("ro.bliss.ota.channel"), "stable"),
        "stable",
    )
    version = first(
        args.version,
        props.get("ro.bliss.version"),
        props.get("ro.lineage.build.version"),
        "20.2",
    )
    datetime_s = first(
        args.datetime,
        meta.get("post-timestamp"),
        props.get("ro.build.date.utc"),
    )
    try:
        datetime = int(datetime_s)
    except ValueError:
        datetime = int(zip_path.stat().st_mtime)

    patch_level = first(
        args.patch_level,
        meta.get("post-security-patch-level"),
        props.get("ro.build.version.security_patch"),
    )
    sdk_s = first(args.sdk, props.get("ro.build.version.sdk"))
    sdk = int(sdk_s) if sdk_s.isdigit() else None

    filename = zip_path.name
    size = zip_path.stat().st_size
    digest = sha256_file(zip_path)
    ota_props = meta.get("ota-property-files", "")

    resolved = resolve_uri(
        args.uri.strip(), device, reltype, incr, channel, variant
    )
    if not resolved.startswith("https://"):
        print(f"[ERROR] OTA URI must be HTTPS: {resolved}", file=sys.stderr)
        return 1
    file_url = zip_download_url(resolved, filename)

    entry: dict = {
        "datetime": datetime,
        "files": [
            {
                "filename": filename,
                "sha256": digest,
                "size": size,
                "url": file_url,
            }
        ],
        "type": reltype,
        "version": version,
    }
    file0 = entry["files"][0]
    if patch_level:
        file0["os_patch_level"] = patch_level
    if sdk is not None:
        file0["os_sdk_level"] = sdk
    if ota_props:
        file0["ota_property_files"] = ota_props

    payload = [entry]
    text = json.dumps(payload, indent=2) + "\n"

    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    named_json = out_dir / f"{zip_path.stem}.json"
    named_json.write_text(text, encoding="utf-8")

    upload_root = out_dir / "ota-upload"
    check_rel = upload_relpath(resolved)
    check_path = upload_root / check_rel
    check_path.parent.mkdir(parents=True, exist_ok=True)
    check_path.write_text(text, encoding="utf-8")

    zip_rel = Path(urlparse(file_url).path.lstrip("/"))
    zip_dest = upload_root / zip_rel
    zip_dest.parent.mkdir(parents=True, exist_ok=True)
    if zip_dest.resolve() != zip_path:
        try:
            os.link(zip_path, zip_dest)
        except OSError:
            subprocess.run(["cp", "-f", str(zip_path), str(zip_dest)], check=True)

    print(f"=> Updater JSON: {named_json}")
    print(f"=> Serve check URL: {resolved}")
    print(f"=>   file: {check_path}")
    print(f"=> Zip download URL: {file_url}")
    print(f"=>   file: {zip_dest}")
    print(f"=> Upload tree: {upload_root}/  (rsync to the HTTPS vhost docroot)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
