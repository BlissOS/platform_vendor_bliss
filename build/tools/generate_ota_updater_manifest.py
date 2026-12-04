#!/usr/bin/env python3
# Generate BlissUpdater JSON next to an OTA zip.
# The device GETs bliss.updater.uri (comma-separated templates OK); this writes
# that document and zip URLs matching each template's host/path.
#
# Placeholders in --uri: {device} {variant} {type} {incr} {channel}
#
# SourceForge templates should end with /builds/download so the public check URL
# hits the file; FRS upload paths strip the trailing /download and the
# /projects/<name>/files prefix.

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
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


def sf_host(netloc: str) -> str:
    return netloc.lower().split(":")[0]


def is_sourceforge(netloc: str) -> bool:
    # Bliss props use short sf.net hosts (≤91 bytes); FRS/public URLs use sourceforge.net.
    host = sf_host(netloc)
    return (
        host == "sourceforge.net"
        or host.endswith(".sourceforge.net")
        or host == "sf.net"
        or host.endswith(".sf.net")
    )


def is_sf_cdn(netloc: str) -> bool:
    """downloads.sf.net / downloads.sourceforge.net serve files directly (no /download)."""
    host = sf_host(netloc)
    return host.startswith("downloads.") and is_sourceforge(netloc)


def strip_download_suffix(path: str) -> str:
    if path.endswith("/download"):
        return path[: -len("/download")]
    if path.endswith("download") and path.count("/") >= 1:
        # .../builds/download without trailing concepts already handled
        pass
    return path


def ensure_sf_download(url: str) -> str:
    """Web /files/… URLs need trailing /download; CDN hosts do not."""
    parsed = urlparse(url)
    if not is_sourceforge(parsed.netloc) or is_sf_cdn(parsed.netloc):
        return url
    path = parsed.path.rstrip("/")
    if path.endswith("/download"):
        return urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))
    return urlunparse((parsed.scheme, parsed.netloc, path + "/download", "", "", ""))


def zip_download_url(resolved_check_uri: str, filename: str) -> str:
    parsed = urlparse(resolved_check_uri)
    path = strip_download_suffix(parsed.path.rstrip("/") or "/")
    parent = path.rsplit("/", 1)[0] if "/" in path else ""
    zip_path = f"{parent}/{filename}" if parent else f"/{filename}"
    if not zip_path.startswith("/"):
        zip_path = "/" + zip_path
    url = urlunparse((parsed.scheme, parsed.netloc, zip_path, "", "", ""))
    return ensure_sf_download(url) if is_sourceforge(parsed.netloc) else url


def sf_project_and_frs_rel(resolved_check_uri: str) -> tuple[str | None, str]:
    """
    Map a public SF files URL to (project, FRS-relative path without /download).

    https://sourceforge.net/projects/blissos-dev/files/OTA/…/builds/download
      → ("blissos-dev", "OTA/…/builds")
    https://downloads.sf.net/project/blissos-dev/OTA/…/builds
      → ("blissos-dev", "OTA/…/builds")
    Non-SF → (None, path.lstrip('/'))
    """
    parsed = urlparse(resolved_check_uri)
    path = strip_download_suffix(parsed.path.rstrip("/")).lstrip("/")
    if is_sourceforge(parsed.netloc):
        m = re.match(r"^projects/([^/]+)/files/(.*)$", path)
        if m:
            return m.group(1), m.group(2)
        m = re.match(r"^project/([^/]+)/(.*)$", path)
        if m:
            return m.group(1), m.group(2)
    return None, path or "builds"


def upload_relpath(resolved_check_uri: str) -> str:
    project, frs_rel = sf_project_and_frs_rel(resolved_check_uri)
    if project:
        return f"{project}/{frs_rel}"
    return frs_rel or "builds"


def link_or_copy(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    if dest.resolve() == src.resolve():
        return
    try:
        os.link(src, dest)
    except OSError:
        subprocess.run(["cp", "-f", str(src), str(dest)], check=True)


def split_uri_templates(raw: str) -> list[str]:
    parts = [p.strip() for p in raw.split(",")]
    return [p for p in parts if p]


def main() -> int:
    ap = argparse.ArgumentParser(description="Write BlissUpdater OTA JSON for a zip")
    ap.add_argument("--zip", required=True, type=Path)
    ap.add_argument(
        "--uri",
        required=True,
        help="bliss.updater.uri template(s), comma-separated HTTPS",
    )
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
    # Keep original casing in filename token via props; path_token lowercases for URI.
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

    templates = split_uri_templates(args.uri)
    if not templates:
        print("[ERROR] --uri is empty", file=sys.stderr)
        return 1

    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    upload_root = out_dir / "ota-upload"
    primary_text = ""

    for template in templates:
        resolved = resolve_uri(template, device, reltype, incr, channel, variant)
        if not resolved.startswith("https://"):
            print(f"[ERROR] OTA URI must be HTTPS: {resolved}", file=sys.stderr)
            return 1
        resolved = ensure_sf_download(resolved) if is_sourceforge(urlparse(resolved).netloc) else resolved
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

        text = json.dumps([entry], indent=2) + "\n"
        if not primary_text:
            primary_text = text

        check_rel = upload_relpath(resolved)
        # Drop a trailing "download" segment if present in relpath
        check_rel = strip_download_suffix(check_rel)
        check_path = upload_root / check_rel
        check_path.parent.mkdir(parents=True, exist_ok=True)
        check_path.write_text(text, encoding="utf-8")

        # Zip beside the check file under the same FRS folder
        zip_dest = check_path.parent / filename
        link_or_copy(zip_path, zip_dest)

        print(f"=> Serve check URL: {resolved}")
        print(f"=>   file: {check_path}")
        print(f"=> Zip download URL: {file_url}")
        print(f"=>   file: {zip_dest}")

    named_json = out_dir / f"{zip_path.stem}.json"
    named_json.write_text(primary_text, encoding="utf-8")
    print(f"=> Updater JSON: {named_json}")
    print(f"=> Upload tree: {upload_root}/  (per-SF-project dirs for upload_images_sf.sh)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
