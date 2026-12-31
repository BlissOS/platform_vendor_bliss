#!/usr/bin/env python3
# Copyright (C) 2026 Navotpala Tech (Bliss Co-Labs Inc.)
# SPDX-License-Identifier: Apache-2.0
"""
Record and compare Bliss OS workspace git revisions.

Adapted from vendor_ax86-lite/manifests/workspace_revs.py for a repo-managed
Bliss tree (aosptree), where vendor/bliss lives inside the workspace.

Snapshots (gitignored under vendor/bliss/private/manifests/):

  workspace-revs.yaml  vendor/bliss + .repo/manifests
  tree-revs.yaml       every repo project from `repo forall`

Usage (prefer the thin shell wrappers):
  manifests/record-workspace-revs.sh [--label NAME] [--note TEXT] [--skip-tree]
  manifests/check-workspace-drift.sh [--push-review]
  manifests/check-workspace-drift.sh --tree-sync [--fetch]
  manifests/check-workspace-drift.sh --snapshot-drift [--push] [--regen]
  manifests/check-workspace-drift.sh --snapshot-drift --prepare [--fork]
  manifests/prepare-publish.sh [--fork] [--yes] [--dry-run]
  manifests/verify-snapshot-pins.sh [snapshot.xml] [--push] [--yes] [--dry-run]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
import urllib.parse

# repo resolves fetch=".." with urljoin(); ssh/git URLs need the same treatment.
urllib.parse.uses_relative.extend(["ssh", "git", "persistent-https"])
urllib.parse.uses_netloc.extend(["ssh", "git", "persistent-https"])


SCHEMA_VENDOR = "bliss.workspace-revs/v1"
SCHEMA_TREE = "bliss.tree-revs/v1"
DEFAULT_VENDOR_REL = "private/manifests/workspace-revs.yaml"
DEFAULT_TREE_REL = "private/manifests/tree-revs.yaml"
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
BLISSOS_ORG = "BlissOS"
BLISSOS_BRANCH = "xylobium-x86"
BLISS_BASS_ORG = "Bliss-Bass"
BLISS_BASS_BRANCH = "lineage-24.0"
ANDROID_GENERIC_ORG = "android-generic"
ANDROID_GENERIC_BRANCH = "xylobium-x86"
ANANDA_AROPA_ORG = "ananda-aropa"
PUBLISH_POLICY_NAME = "publish-policy.json"
WRITABLE_GITHUB_ORGS: set[str] = set()
READONLY_REMOTE_NAMES: set[str] = set()
READONLY_URL_MARKERS: tuple[str, ...] = ()
ANDROID_GENERIC_PUBLISH_PATHS: dict[str, str] = {}
ANDROID_GENERIC_REMOTE_NAME = "ag-github"
_GH_EXISTS: dict[str, bool] = {}
_GH_BRANCH: dict[str, bool] = {}
_LS_REMOTE_TIPS: dict[tuple[str, str], str] = {}
_LS_REMOTE_LOCK = threading.Lock()


def publish_policy_path() -> Path:
    override = os.environ.get("BLISS_PUBLISH_POLICY", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / PUBLISH_POLICY_NAME


def load_publish_policy(path: Path | None = None) -> dict[str, Any]:
    """Load writable orgs and fetch-only remotes from publish-policy.json."""
    policy_file = path or publish_policy_path()
    if not policy_file.is_file():
        die(f"missing publish policy {policy_file}")
    try:
        data = json.loads(policy_file.read_text())
    except json.JSONDecodeError as exc:
        die(f"invalid publish policy {policy_file}: {exc}")
    if not isinstance(data, dict):
        die(f"publish policy {policy_file} must be a JSON object")
    orgs = {str(item).strip().lower() for item in (data.get("writable_github_orgs") or []) if str(item).strip()}
    if not orgs:
        die(f"publish policy {policy_file} has no writable_github_orgs")
    names = {str(item).strip() for item in (data.get("readonly_remote_names") or []) if str(item).strip()}
    markers = tuple(
        str(item).strip().lower() for item in (data.get("readonly_url_markers") or []) if str(item).strip()
    )
    raw_ag = data.get("android_generic_publish_paths") or {}
    ag_paths: dict[str, str] = {}
    if isinstance(raw_ag, dict):
        for path, repo in raw_ag.items():
            rel = str(path).strip().strip("/")
            name = str(repo).strip()
            if rel and name:
                ag_paths[rel] = name
    elif isinstance(raw_ag, list):
        for path in raw_ag:
            rel = str(path).strip().strip("/")
            if rel:
                ag_paths[rel] = rel.rsplit("/", 1)[-1]
    return {
        "path": policy_file,
        "writable_github_orgs": orgs,
        "readonly_remote_names": names,
        "readonly_url_markers": markers,
        "android_generic_publish_paths": ag_paths,
    }


def apply_publish_policy(path: Path | None = None) -> dict[str, Any]:
    global WRITABLE_GITHUB_ORGS, READONLY_REMOTE_NAMES, READONLY_URL_MARKERS
    global ANDROID_GENERIC_PUBLISH_PATHS
    policy = load_publish_policy(path)
    WRITABLE_GITHUB_ORGS = set(policy["writable_github_orgs"])
    READONLY_REMOTE_NAMES = set(policy["readonly_remote_names"])
    READONLY_URL_MARKERS = tuple(policy["readonly_url_markers"])
    ANDROID_GENERIC_PUBLISH_PATHS = dict(policy["android_generic_publish_paths"])
    return policy


def die(msg: str, code: int = 1) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    raise SystemExit(code)


apply_publish_policy()


def run(cmd: list[str], cwd: Path | None = None) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        env=env,
    )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def git(cwd: Path, *args: str) -> tuple[int, str]:
    rc, out, _ = run(["git", "-C", str(cwd), *args])
    return rc, out


def is_git(path: Path) -> bool:
    return (path / ".git").exists() or (path / ".git").is_file()


def yaml_escape(value: str) -> str:
    if value == "":
        return '""'
    if any(c in value for c in ":#{}[]&*?|>!%@`'\"\n\t") or value.strip() != value:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def emit_yaml(doc: dict[str, Any]) -> str:
    lines: list[str] = [
        f"schema: {doc['schema']}",
        f"recorded_at: {doc['recorded_at']}",
        f"label: {yaml_escape(doc.get('label') or 'last-successful-build')}",
    ]
    if doc.get("note"):
        lines.append(f"note: {yaml_escape(doc['note'])}")
    if doc.get("vendor_root"):
        lines.append(f"vendor_root: {yaml_escape(doc['vendor_root'])}")
    if doc.get("workspace"):
        lines.append(f"workspace: {yaml_escape(doc['workspace'])}")
    lines.append("repos:")
    for repo in doc.get("repos") or []:
        lines.append(f"  - path: {yaml_escape(repo['path'])}")
        lines.append(f"    kind: {repo['kind']}")
        lines.append(f"    revision: {repo['revision']}")
        if repo.get("branch"):
            lines.append(f"    branch: {yaml_escape(repo['branch'])}")
        if "dirty" in repo:
            lines.append(f"    dirty: {'true' if repo.get('dirty') else 'false'}")
        if repo.get("upstream"):
            lines.append(f"    upstream: {yaml_escape(repo['upstream'])}")
        if "ahead" in repo and repo["ahead"] is not None:
            lines.append(f"    ahead: {int(repo['ahead'])}")
        if "behind" in repo and repo["behind"] is not None:
            lines.append(f"    behind: {int(repo['behind'])}")
        if repo.get("url"):
            lines.append(f"    url: {yaml_escape(repo['url'])}")
    lines.append("")
    return "\n".join(lines)


def parse_yaml(text: str) -> dict[str, Any]:
    doc: dict[str, Any] = {"repos": []}
    current: dict[str, Any] | None = None

    def unquote(v: str) -> str:
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] == '"':
            return bytes(v[1:-1], "utf-8").decode("unicode_escape")
        return v

    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith("repos:"):
            continue
        if raw.startswith("  - path:"):
            current = {"path": unquote(raw.split(":", 1)[1])}
            doc["repos"].append(current)
            continue
        if raw.startswith("    ") and current is not None:
            key, _, val = raw.strip().partition(":")
            val = unquote(val)
            if key == "dirty":
                current[key] = val.lower() in ("true", "yes", "1")
            elif key in ("ahead", "behind"):
                current[key] = int(val) if val else 0
            else:
                current[key] = val
            continue
        if raw.startswith(" ") or raw.startswith("-"):
            continue
        key, _, val = raw.partition(":")
        doc[key.strip()] = unquote(val)
    return doc


def describe_repo(
    abs_path: Path,
    rel_path: str,
    kind: str,
    *,
    light: bool = False,
) -> dict[str, Any] | None:
    if not is_git(abs_path):
        return None
    rc, rev = git(abs_path, "rev-parse", "HEAD")
    if rc != 0 or not rev:
        return None
    entry: dict[str, Any] = {
        "path": rel_path,
        "kind": kind,
        "revision": rev,
    }
    if light:
        return entry

    _, branch = git(abs_path, "rev-parse", "--abbrev-ref", "HEAD")
    rc_dirty, dirty_out = git(abs_path, "status", "--porcelain")
    dirty = rc_dirty == 0 and bool(dirty_out)
    upstream = ""
    ahead = behind = None
    rc_up, up = git(abs_path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if rc_up == 0 and up:
        upstream = up
        rc_ab, ab = git(abs_path, "rev-list", "--left-right", "--count", f"{up}...HEAD")
        if rc_ab == 0 and ab:
            parts = ab.split()
            if len(parts) == 2:
                behind, ahead = int(parts[0]), int(parts[1])
    url = ""
    rc_url, remote_url = git(abs_path, "config", "--get", "remote.origin.url")
    if rc_url != 0 or not remote_url:
        rc_names, names = git(abs_path, "remote")
        first = names.splitlines()[0] if rc_names == 0 and names else ""
        if first:
            rc_url, remote_url = git(abs_path, "config", "--get", f"remote.{first}.url")
    if rc_url == 0:
        url = remote_url
    entry.update(
        {
            "branch": branch or "HEAD",
            "dirty": dirty,
            "upstream": upstream,
            "ahead": ahead,
            "behind": behind,
            "url": url,
        }
    )
    return entry


def collect_vendor(vendor: Path, workspace: Path | None) -> list[dict[str, Any]]:
    repos: list[dict[str, Any]] = []
    vendor_entry = describe_repo(vendor, "vendor/bliss", "vendor")
    if vendor_entry:
        repos.append(vendor_entry)
    if workspace:
        manifests = workspace / ".repo" / "manifests"
        entry = describe_repo(manifests, ".repo/manifests", "manifests")
        if entry:
            repos.append(entry)
    return repos


def collect_tree(workspace: Path) -> list[dict[str, Any]]:
    """Pin every repo-managed project. Revisions only — dirty checks are opt-in."""
    if not (workspace / ".repo").is_dir():
        print(f"WARNING: no .repo under {workspace}; skipping tree-revs", file=sys.stderr)
        return []
    rc, out, err = run(
        ["repo", "forall", "-c", "printf '%s %s\\n' \"$REPO_PATH\" \"$(git rev-parse HEAD)\""],
        cwd=workspace,
    )
    if rc != 0:
        print(f"WARNING: repo forall failed; skipping tree-revs ({err or out})", file=sys.stderr)
        return []

    repos: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in out.splitlines():
        line = line.strip()
        if not line or " " not in line:
            continue
        path, rev = line.split(None, 1)
        path = path.strip()
        rev = rev.strip()
        if not path or path in seen:
            continue
        seen.add(path)
        repos.append({"path": path, "kind": "tree", "revision": rev})
    repos.sort(key=lambda r: r["path"])
    return repos


def write_doc(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(emit_yaml(doc))
    print(f"wrote {path} ({len(doc.get('repos') or [])} repos)", file=sys.stderr)
    print(path)


def cmd_record(args: argparse.Namespace) -> int:
    vendor = Path(args.vendor).resolve()
    workspace = Path(args.workspace).resolve() if args.workspace else None
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    common = {
        "recorded_at": stamp,
        "label": args.label,
        "note": args.note or "",
        "vendor_root": str(vendor),
        "workspace": str(workspace) if workspace else "",
    }

    vendor_out = Path(args.output).resolve() if args.output else vendor / DEFAULT_VENDOR_REL
    write_doc(
        vendor_out,
        {**common, "schema": SCHEMA_VENDOR, "repos": collect_vendor(vendor, workspace)},
    )

    if not args.skip_tree:
        if not workspace:
            print("WARNING: --workspace unset; skipping tree-revs", file=sys.stderr)
        else:
            tree_out = (
                Path(args.tree_output).resolve()
                if args.tree_output
                else vendor / DEFAULT_TREE_REL
            )
            tree_repos = collect_tree(workspace)
            if tree_repos:
                write_doc(tree_out, {**common, "schema": SCHEMA_TREE, "repos": tree_repos})
            else:
                print("NOTE: tree-revs not written (empty / no .repo)", file=sys.stderr)
    return 0


def resolve_repo_path(
    vendor: Path,
    workspace: Path | None,
    rel: str,
    *,
    scope: str,
) -> Path:
    if scope == "tree":
        base = workspace if workspace else vendor.parents[1]
        return base / rel
    if rel in (".", "vendor/bliss"):
        return vendor
    if rel == ".repo/manifests":
        base = workspace if workspace else vendor.parents[1]
        return base / rel
    if workspace:
        return workspace / rel
    return vendor / rel


def check_one_snapshot(
    snap_path: Path,
    vendor: Path,
    workspace: Path | None,
    args: argparse.Namespace,
    *,
    scope: str,
) -> tuple[int, dict[str, list[str]]]:
    if not snap_path.is_file():
        print(f"[SKIP] snapshot missing: {snap_path}")
        return 0, {"drifted": [], "dirty": [], "missing": [], "ahead": []}

    doc = parse_yaml(snap_path.read_text())
    expected = SCHEMA_TREE if scope == "tree" else SCHEMA_VENDOR
    if doc.get("schema") and doc.get("schema") != expected:
        print(f"WARNING: {snap_path.name} schema {doc.get('schema')!r} (expected {expected})", file=sys.stderr)

    drifted: list[str] = []
    dirty_now: list[str] = []
    missing: list[str] = []
    push_review: list[str] = []

    print(f"=== {scope}: {snap_path}")
    print(f"recorded: {doc.get('recorded_at', '?')}  label={doc.get('label', '?')}")
    if doc.get("note"):
        print(f"note: {doc['note']}")
    print("")

    check_dirty = scope != "tree" or args.tree_dirty
    check_ahead = args.push_review and (scope != "tree" or args.tree_dirty)

    for repo in doc.get("repos") or []:
        rel = repo["path"]
        want = repo.get("revision", "")
        abs_path = resolve_repo_path(vendor, workspace, rel, scope=scope)
        if not is_git(abs_path):
            missing.append(rel)
            print(f"[MISSING] {rel}")
            continue
        rc, have = git(abs_path, "rev-parse", "HEAD")
        if rc != 0:
            missing.append(rel)
            print(f"[MISSING] {rel}")
            continue

        status = "OK"
        if have != want:
            status = "DRIFT"
            drifted.append(rel)
            print(f"[DRIFT]   {rel}")
            print(f"          want {want[:12]}  have {have[:12]}")
        elif check_dirty:
            rc_d, dirty_out = git(abs_path, "status", "--porcelain")
            if rc_d == 0 and dirty_out:
                status = "DIRTY"
                dirty_now.append(rel)
                print(f"[DIRTY]   {rel} (same revision, uncommitted changes)")
        elif args.verbose:
            print(f"[OK]      {rel} {have[:12]}")

        if check_ahead and status in ("OK", "DIRTY", "DRIFT"):
            rc_up, up = git(abs_path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
            if rc_up == 0 and up:
                rc_ab, ab = git(abs_path, "rev-list", "--left-right", "--count", f"{up}...HEAD")
                if rc_ab == 0 and ab:
                    behind, ahead = (int(x) for x in ab.split())
                    if ahead > 0:
                        push_review.append(f"{rel} ahead={ahead} behind={behind} upstream={up}")
                        if status == "OK" and not args.verbose:
                            print(f"[AHEAD]   {rel} (+{ahead} / -{behind} vs {up})")

    print("")
    print(
        f"summary ({scope}): drift={len(drifted)} dirty={len(dirty_now)} "
        f"missing={len(missing)} ahead={len(push_review)}"
    )
    if drifted:
        print(f"review ({scope} drifted from last snapshot):")
        for rel in drifted:
            print(f"  - {rel}")
    if push_review and args.push_review:
        print(f"review ({scope} ahead of upstream):")
        for line in push_review:
            print(f"  - {line}")
    print("")

    rc = 0
    if drifted or missing:
        rc = 2
    elif args.fail_dirty and dirty_now:
        rc = 3
    elif args.push_review and push_review and args.fail_ahead:
        rc = 4
    return rc, {
        "drifted": drifted,
        "dirty": dirty_now,
        "missing": missing,
        "ahead": push_review,
    }


def cmd_check(args: argparse.Namespace) -> int:
    if getattr(args, "snapshot_drift", False) or getattr(args, "prepare", False):
        return cmd_snapshot_drift(args)
    if args.tree_sync:
        rc = cmd_tree_sync(args)
        drift_rc = cmd_snapshot_drift(args)
        return max(rc, drift_rc)
    vendor = Path(args.vendor).resolve()
    workspace = Path(args.workspace).resolve() if args.workspace else None
    vendor_snap = Path(args.snapshot).resolve() if args.snapshot else vendor / DEFAULT_VENDOR_REL
    tree_snap = (
        Path(args.tree_snapshot).resolve() if args.tree_snapshot else vendor / DEFAULT_TREE_REL
    )

    worst = 0
    if not args.tree_only:
        rc, _ = check_one_snapshot(vendor_snap, vendor, workspace, args, scope="vendor")
        worst = max(worst, rc)
    if not args.vendor_only:
        if tree_snap.is_file() or args.tree_only:
            if not tree_snap.is_file() and args.tree_only:
                die(f"tree snapshot not found: {tree_snap}")
            rc, _ = check_one_snapshot(tree_snap, vendor, workspace, args, scope="tree")
            worst = max(worst, rc)
        else:
            print(f"[SKIP] no {tree_snap.name} yet (record with --tree next)")
    return worst


def _filesystem_path(url: str) -> Path | None:
    if not url:
        return None
    if url.startswith("file://"):
        return Path(url[len("file://") :])
    if url.startswith("/") or url.startswith("./") or url.startswith("../"):
        return Path(url)
    if "://" not in url and not url.startswith("git@") and not (
        ":" in url.split("/")[0] and not url.startswith("/")
    ):
        path = Path(url)
        if path.exists():
            return path
    return None


def is_local_url(url: str) -> bool:
    """True for a clone of another working tree, not a bare/network remote.

    A checkout whose origin is `/other/tree/project` cannot be fetched by a
    peer. A bare `foo.git` path or https/ssh URL can.
    """
    path = _filesystem_path(url)
    if path is None:
        return not bool(url)
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    if (resolved / ".git").exists() or (resolved / ".git").is_file():
        return True
    return False


def remote_url_for(path: Path, name: str) -> str:
    if not name:
        return ""
    rc, url = git(path, "config", "--get", f"remote.{name}.url")
    return url if rc == 0 and url else ""


def listed_remotes(path: Path) -> list[dict[str, str]]:
    """Every configured remote as {name, url}, including filesystem clones."""
    rc, remotes = git(path, "remote")
    if rc != 0:
        return []
    out: list[dict[str, str]] = []
    for name in remotes.splitlines():
        name = name.strip()
        if not name:
            continue
        out.append({"name": name, "url": remote_url_for(path, name)})
    return out


def print_listed_remotes(remotes: list[dict[str, str]]) -> None:
    for remote in remotes:
        name = remote.get("name") or ""
        url = remote.get("url") or ""
        if name and url:
            print(f"           remote {name}  {url}")
        elif name:
            print(f"           remote {name}")


def format_remote_target(name: str, url: str, branch: str) -> str:
    parts = [part for part in (name, url, branch) if part]
    return " ".join(parts) if parts else "(no remote)"


def is_shallow_repo(path: Path) -> bool:
    rc, out = git(path, "rev-parse", "--is-shallow-repository")
    return rc == 0 and out == "true"


def is_writable_org(owner: str) -> bool:
    return (owner or "").lower() in WRITABLE_GITHUB_ORGS


def is_readonly_remote(name: str = "", url: str = "") -> bool:
    """True when this remote must not receive Bliss OS pushes.

    Writable GitHub orgs come from publish-policy.json. BlissOS-private,
    bass-core / los-tv-x86, and other fetch-only remotes are not push
    targets. Local fixture remotes with no GitHub owner stay writable
    unless the remote name itself is a known fetch-only remote such as
    BlissRoms or bos-private.
    """
    if name in READONLY_REMOTE_NAMES:
        return True
    owner, _repo = github_owner_repo(url)
    if owner:
        return not is_writable_org(owner)
    lowered = (url or "").lower()
    return any(marker in lowered for marker in READONLY_URL_MARKERS)


def android_generic_publish_branch(path: Path, snap: dict[str, str] | None) -> str:
    """Keep Bliss OS x86 branch names on android-generic remotes."""
    rc, cur = git(path, "rev-parse", "--abbrev-ref", "HEAD")
    current = cur if rc == 0 and cur and cur != "HEAD" else ""
    dest = ""
    if snap:
        dest = snap.get("dest_branch") or snap.get("upstream") or ""
    if dest == "celadon" or path.name.endswith("_celadon") or dest.endswith("-celadon"):
        return f"{ANDROID_GENERIC_BRANCH}-celadon"
    if current and ("x86" in current or current.startswith("xylobium")):
        return current
    return ANDROID_GENERIC_BRANCH


def blissos_publish_repo(project_name: str, source_owner: str, source_repo: str) -> str:
    if (source_owner or "").lower() == "blissroms" and project_name:
        return project_name
    if source_repo:
        return source_repo
    return (project_name or "").split("/")[-1]


def github_owner_repo(url: str) -> tuple[str, str]:
    text = (url or "").strip().rstrip("/")
    if text.endswith(".git"):
        text = text[:-4]
    for prefix in (
        "https://github.com/",
        "http://github.com/",
        "ssh://git@github.com/",
        "git@github.com:",
    ):
        if text.startswith(prefix):
            rest = text[len(prefix) :]
            parts = [part for part in rest.split("/") if part]
            if len(parts) >= 2:
                return parts[0], parts[1]
    return "", ""


def is_ssh_url(url: str) -> bool:
    text = (url or "").strip()
    return text.startswith("git@") or text.startswith("ssh://")


def is_https_url(url: str) -> bool:
    text = (url or "").strip().lower()
    return text.startswith("https://") or text.startswith("http://")


def github_ssh_url(owner: str, repo: str) -> str:
    if not owner or not repo:
        return ""
    return f"git@github.com:{owner}/{repo}.git"


def to_ssh_url(url: str) -> str:
    owner, repo = github_owner_repo(url)
    if owner and repo:
        return github_ssh_url(owner, repo)
    return url or ""


def blissos_clone_url(project_name: str) -> str:
    base = os.environ.get("BLISSOS_REMOTE_BASE", "").rstrip("/")
    if base:
        return f"{base}/{project_name}"
    return github_ssh_url(BLISSOS_ORG, project_name)


def android_generic_clone_url(project_name: str) -> str:
    base = os.environ.get("ANDROID_GENERIC_REMOTE_BASE", "").rstrip("/")
    repo = (project_name or "").split("/")[-1]
    if base:
        return f"{base}/{repo}"
    return github_ssh_url(ANDROID_GENERIC_ORG, repo)


def android_generic_publish_repo(path: Path | str, project_name: str = "") -> str:
    text = path.as_posix() if isinstance(path, Path) else str(path or "")
    text = text.replace("\\", "/").rstrip("/")
    for rel, repo in ANDROID_GENERIC_PUBLISH_PATHS.items():
        if text == rel or text.endswith("/" + rel):
            return repo
    name = (project_name or "").split("/")[-1]
    if name and name in ANDROID_GENERIC_PUBLISH_PATHS.values():
        return name
    return ""


def bliss_bass_clone_url(project_name: str) -> str:
    base = os.environ.get("BLISS_BASS_REMOTE_BASE", "").rstrip("/")
    repo = project_name.split("/")[-1] if project_name else project_name
    if base:
        return f"{base}/{repo}"
    return github_ssh_url(BLISS_BASS_ORG, repo)


def local_bare_or_dir(url: str) -> Path | None:
    path = _filesystem_path(url)
    if path is None:
        return None
    return path


def github_repo_exists(owner: str, repo: str) -> bool:
    if not owner or not repo:
        return False
    key = f"{owner}/{repo}"
    if key in _GH_EXISTS:
        return _GH_EXISTS[key]
    if os.environ.get("BLISS_SKIP_GH") == "1":
        url = ""
        if owner == BLISSOS_ORG:
            url = blissos_clone_url(repo)
        elif owner == BLISS_BASS_ORG:
            url = bliss_bass_clone_url(repo)
        elif owner.lower() == ANDROID_GENERIC_ORG:
            url = android_generic_clone_url(repo)
        path = local_bare_or_dir(url) if url else None
        exists = bool(path and path.exists())
        _GH_EXISTS[key] = exists
        return exists
    rc, out, _ = run(["gh", "api", f"repos/{owner}/{repo}", "--jq", ".name"])
    exists = rc == 0 and bool(out)
    if not exists:
        rc_ls, out_ls, _ = run(["git", "ls-remote", github_ssh_url(owner, repo), "HEAD"])
        exists = rc_ls == 0 and bool(out_ls)
    _GH_EXISTS[key] = exists
    return exists


def github_branch_exists(owner: str, repo: str, branch: str) -> bool:
    if not owner or not repo or not branch:
        return False
    key = f"{owner}/{repo}:{branch}"
    if key in _GH_BRANCH:
        return _GH_BRANCH[key]
    if os.environ.get("BLISS_SKIP_GH") == "1":
        if owner == BLISSOS_ORG:
            url = blissos_clone_url(repo)
        elif owner.lower() == ANDROID_GENERIC_ORG:
            url = android_generic_clone_url(repo)
        else:
            url = bliss_bass_clone_url(repo)
        rc, out, _ = run(["git", "ls-remote", "--heads", url, branch])
        exists = rc == 0 and bool(out)
        _GH_BRANCH[key] = exists
        return exists
    rc, out, _ = run(["gh", "api", f"repos/{owner}/{repo}/branches/{branch}", "--jq", ".name"])
    exists = rc == 0 and bool(out)
    _GH_BRANCH[key] = exists
    return exists


def remote_has_branch(path: Path, remote: str, branch: str) -> bool:
    if not remote or not branch:
        return False
    rc, sha = git(path, "rev-parse", "--verify", f"{remote}/{branch}")
    return rc == 0 and bool(sha)


def find_remote_by_url(path: Path, needle: str, *, ssh_only: bool = False) -> str:
    if not needle:
        return ""
    needle_l = needle.lower().rstrip("/").removesuffix(".git")
    matches: list[tuple[str, str]] = []
    for remote in listed_remotes(path):
        url = remote.get("url") or ""
        hay = url.lower().rstrip("/").removesuffix(".git")
        if needle_l and needle_l in hay:
            matches.append((remote.get("name") or "", url))
    if ssh_only:
        matches = [item for item in matches if is_ssh_url(item[1])]
    else:
        ssh_matches = [item for item in matches if is_ssh_url(item[1])]
        if ssh_matches:
            matches = ssh_matches
    preferred = ("blissos", "bos-ssh", "ghub-ssh", "ssh", "bos", "BlissOS", "ghub", "origin")
    names = [name for name, _url in matches]
    for candidate in preferred:
        if candidate in names:
            return candidate
    return names[0] if names else ""


def find_ssh_remote(path: Path, owner: str, repo: str) -> str:
    if not owner or not repo:
        return ""
    return find_remote_by_url(path, f"github.com/{owner}/{repo}", ssh_only=True) or find_remote_by_url(
        path, f"github.com:{owner}/{repo}", ssh_only=True
    )


def prefer_ssh_remote_name(path: Path, remote: str) -> str:
    url = remote_url_for(path, remote)
    owner, repo = github_owner_repo(url)
    ssh_name = find_ssh_remote(path, owner, repo)
    return ssh_name or remote


def ssh_remote_name_for(path: Path, current: str) -> str:
    names = {item.get("name") or "" for item in listed_remotes(path)}
    if current and f"{current}-ssh" not in names:
        return f"{current}-ssh"
    if "ssh" not in names:
        return "ssh"
    suffix = 2
    while f"ssh{suffix}" in names:
        suffix += 1
    return f"ssh{suffix}"


def sha_is_remote_tip(url: str, sha: str) -> bool:
    if not url or not sha:
        return False
    rc, out, _ = run(["git", "ls-remote", url])
    return rc == 0 and sha in out


def default_publish_branch(path: Path, snap: dict[str, str] | None, owner: str = "") -> str:
    rc, cur = git(path, "rev-parse", "--abbrev-ref", "HEAD")
    if rc == 0 and cur and cur != "HEAD":
        current = cur
    else:
        current = ""
    if owner == BLISSOS_ORG or (owner or "").lower() == ANANDA_AROPA_ORG:
        return BLISSOS_BRANCH
    if (owner or "").lower() == ANDROID_GENERIC_ORG:
        return ANDROID_GENERIC_BRANCH
    if owner == BLISS_BASS_ORG:
        return BLISS_BASS_BRANCH
    if current:
        return current
    if snap:
        dest = snap.get("dest_branch") or snap.get("upstream") or ""
        if dest:
            return dest
    return "HEAD"


def plan_publish(
    path: Path,
    snap: dict[str, str] | None,
    clone_url: str,
) -> dict[str, Any]:
    """Choose a writable publish remote, forking or adding an A17 branch when needed."""
    snap = snap or {}
    project_name = snap.get("name") or ""
    snapshot_remote = snap.get("remote") or ""
    remotes = listed_remotes(path)
    network = network_remote_names(path)
    local_only = bool(remotes) and not network
    shallow = is_shallow_repo(path)
    readonly_snapshot = is_readonly_remote(snapshot_remote, clone_url)

    owner = ""
    repo = ""
    publish_url = clone_url
    publish_remote = ""
    needs_fork = False
    needs_branch = False
    needs_retarget = False
    fork_source = ""
    branch = ""

    chosen_remote, chosen_branch = choose_push_target(path, snap)
    chosen_url = remote_url_for(path, chosen_remote) or clone_url
    source_url = clone_url or chosen_url
    source_owner, source_repo = github_owner_repo(source_url)
    foreign = is_readonly_remote(snapshot_remote, source_url) or is_readonly_remote(
        chosen_remote, chosen_url
    )

    ag_repo = android_generic_publish_repo(path, project_name or source_repo)
    if ag_repo:
        needs_retarget = True
        owner = ANDROID_GENERIC_ORG
        repo = ag_repo
        publish_url = android_generic_clone_url(repo)
        if source_owner and source_repo:
            fork_source = f"{source_owner}/{source_repo}"
        elif project_name:
            fork_source = project_name
        existing = find_ssh_remote(path, ANDROID_GENERIC_ORG, repo)
        if not existing:
            existing = find_remote_by_url(path, f"github.com/{ANDROID_GENERIC_ORG}/{repo}")
        if not existing:
            existing = find_remote_by_url(path, f"github.com:{ANDROID_GENERIC_ORG}/{repo}")
        if not existing:
            for candidate in (ANDROID_GENERIC_REMOTE_NAME, "ag", "android-generic"):
                if candidate in [item.get("name") for item in remotes]:
                    existing = candidate
                    break
        publish_remote = existing or ANDROID_GENERIC_REMOTE_NAME
        branch = ANDROID_GENERIC_BRANCH
        repo_exists = github_repo_exists(owner, repo)
        if not repo_exists:
            needs_fork = True
        elif not github_branch_exists(owner, repo, branch) and not remote_has_branch(
            path, publish_remote, branch
        ):
            needs_branch = True
        current_owner, current_repo = github_owner_repo(chosen_url)
        if (
            current_owner.lower() == ANDROID_GENERIC_ORG
            and current_repo == repo
            and not needs_fork
            and not needs_branch
        ):
            needs_retarget = False
    elif foreign:
        needs_retarget = True
        owner = BLISSOS_ORG
        repo = blissos_publish_repo(project_name, source_owner, source_repo or project_name)
        publish_url = blissos_clone_url(repo)
        if source_owner and source_repo:
            fork_source = f"{source_owner}/{source_repo}"
        elif snapshot_remote == "BlissRoms" and project_name:
            fork_source = f"BlissRoms/{project_name}"
        elif snapshot_remote in ("bass-core", "los-tv-x86") and project_name:
            fork_source = f"los-tv-x86/{project_name}"
        existing = find_ssh_remote(path, BLISSOS_ORG, repo)
        if not existing:
            existing = find_remote_by_url(path, f"github.com/{BLISSOS_ORG}/{repo}")
        if not existing:
            existing = find_remote_by_url(path, f"github.com:{BLISSOS_ORG}/{repo}")
        if not existing:
            for candidate in ("blissos", "bos", "BlissOS"):
                if candidate in [item.get("name") for item in remotes]:
                    existing = candidate
                    break
        publish_remote = existing or "bos"
        # A local bos remote is not proof the GitHub repo exists. --prepare
        # can add that remote before --fork creates the destination.
        repo_exists = github_repo_exists(owner, repo)
        if not repo_exists:
            needs_fork = True
        elif not github_branch_exists(owner, repo, BLISSOS_BRANCH) and not remote_has_branch(
            path, publish_remote, BLISSOS_BRANCH
        ):
            needs_branch = True
        branch = BLISSOS_BRANCH
    else:
        publish_remote, branch = chosen_remote, chosen_branch
        publish_url = chosen_url
        owner, repo = github_owner_repo(publish_url)
        if local_only and clone_url:
            publish_remote = find_remote_by_url(path, clone_url) or snapshot_remote or publish_remote or "ghub"
            publish_url = clone_url
            owner, repo = github_owner_repo(clone_url)
            branch = default_publish_branch(path, snap, owner)
        if (owner or "").lower() == ANDROID_GENERIC_ORG:
            branch = android_generic_publish_branch(path, snap)
            if not github_branch_exists(owner, repo, branch) and not remote_has_branch(
                path, publish_remote, branch
            ):
                needs_branch = True
        elif (owner or "").lower() == ANANDA_AROPA_ORG:
            branch = BLISSOS_BRANCH
            if not github_branch_exists(owner, repo, branch) and not remote_has_branch(
                path, publish_remote, branch
            ):
                needs_branch = True

    if not branch or branch == "HEAD":
        branch = default_publish_branch(path, snap, owner)

    if publish_remote:
        publish_remote = prefer_ssh_remote_name(path, publish_remote)
        current_url = remote_url_for(path, publish_remote)
        if current_url:
            publish_url = current_url
    owner_from_url, repo_from_url = github_owner_repo(publish_url or clone_url)
    if not owner:
        owner, repo = owner_from_url, repo_from_url
    ssh_name = find_ssh_remote(path, owner, repo) if owner and repo else ""
    needs_ssh = False
    ssh_url = ""
    if ssh_name:
        publish_remote = ssh_name
        publish_url = remote_url_for(path, ssh_name) or publish_url
    elif owner and repo:
        ssh_url = github_ssh_url(owner, repo)
        current_publish_url = remote_url_for(path, publish_remote) if publish_remote else publish_url
        if is_https_url(publish_url) or is_https_url(current_publish_url):
            needs_ssh = True
            publish_url = ssh_url
            if publish_remote and is_https_url(current_publish_url):
                publish_remote = ssh_remote_name_for(path, publish_remote)
            elif not publish_remote:
                publish_remote = "ssh"

    return {
        "local_only": local_only,
        "shallow": shallow,
        "needs_fork": needs_fork,
        "needs_branch": needs_branch,
        "needs_retarget": needs_retarget,
        "needs_ssh": needs_ssh,
        "needs_prepare": local_only or needs_ssh or needs_fork or (shallow and (needs_branch or needs_retarget or local_only or needs_ssh)),
        "publish_remote": publish_remote,
        "publish_url": publish_url,
        "publish_branch": branch,
        "ssh_url": ssh_url or (publish_url if is_ssh_url(publish_url) else ""),
        "fork_source": fork_source,
        "publish_owner": owner,
        "publish_repo": repo,
        "clone_url": clone_url,
    }


def network_remote_names(path: Path) -> list[str]:
    rc, remotes = git(path, "remote")
    names = [line.strip() for line in remotes.splitlines() if line.strip()]
    if rc != 0:
        return []
    out: list[str] = []
    for name in names:
        url = remote_url_for(path, name)
        if url and not is_local_url(url):
            out.append(name)
    return out


def writable_network_remote_names(path: Path) -> list[str]:
    """Network remotes that may receive Bliss OS pushes."""
    return [
        name
        for name in network_remote_names(path)
        if not is_readonly_remote(name, remote_url_for(path, name))
    ]


def fetch_network_remotes(path: Path) -> tuple[bool, str]:
    names = network_remote_names(path)
    if not names:
        return True, ""
    errors: list[str] = []
    for remote in names:
        frc, _, err = run(["git", "-C", str(path), "fetch", "--prune", "--quiet", remote])
        if frc != 0:
            tail = (err.splitlines()[-1] if err else "fetch failed")[:160]
            errors.append(f"{remote}: {tail}")
    if errors:
        return False, "; ".join(errors)
    return True, ""


def publish_ref_prefixes(path: Path, remotes: list[str]) -> tuple[str, ...]:
    """Network remotes plus repo's m/ manifest-revision refs."""
    prefixes = [f"{name}/" for name in remotes]
    prefixes.append("m/")
    return tuple(prefixes)


def rev_is_on_network_remote(path: Path, rev: str, remotes: list[str]) -> bool:
    """True when rev is already on a network remote or repo m/ ref."""
    if not rev:
        return False

    prefixes = publish_ref_prefixes(path, remotes)
    rc_names, names = git(path, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/remotes")
    if rc_names != 0 or not names:
        return False

    tips: list[str] = []
    for line in names.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        ref, sha = parts
        if ref.endswith("/HEAD"):
            continue
        if not ref.startswith(prefixes):
            continue
        if sha == rev:
            return True
        tips.append(sha)

    seen: set[str] = set()
    for sha in tips:
        if sha in seen:
            continue
        seen.add(sha)
        rc_anc, _ = git(path, "merge-base", "--is-ancestor", rev, sha)
        if rc_anc == 0:
            return True
    return False


def head_is_on_network_remote(path: Path, remotes: list[str]) -> bool:
    """True when HEAD is already on a network remote or repo m/ ref.

    AOSP repo checkouts are often detached or shallow, and `m/<revision>` is the
    ref repo actually updates. Treat HEAD as pushed when it equals a remote tip
    or is an ancestor of one. Avoid `for-each-ref --contains` and `rev-list
    --not --remotes`; both are too slow or fail on shallow prebuilts.
    """
    rc_head, head = git(path, "rev-parse", "HEAD")
    if rc_head != 0 or not head:
        return False
    return rev_is_on_network_remote(path, head, remotes)


def resolve_remote_tip(path: Path, snap: dict[str, str] | None) -> tuple[str, str]:
    """Return (remote-tracking ref, sha) for the branch this checkout publishes to."""
    rc_up, upstream = git(path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if rc_up == 0 and upstream:
        rc_sha, sha = git(path, "rev-parse", upstream)
        if rc_sha == 0 and sha:
            return upstream, sha

    remote, branch = choose_push_target(path, snap)
    candidates: list[str] = []
    if remote and branch and branch != "HEAD":
        candidates.append(f"{remote}/{branch}")
    dest = ""
    if snap:
        dest = snap.get("dest_branch") or snap.get("upstream") or ""
    if dest:
        if remote:
            candidates.append(f"{remote}/{dest}")
        candidates.append(f"m/{dest}")
        for name in network_remote_names(path):
            candidates.append(f"{name}/{dest}")
    seen: set[str] = set()
    for ref in candidates:
        if not ref or ref in seen:
            continue
        seen.add(ref)
        rc_sha, sha = git(path, "rev-parse", "--verify", ref)
        if rc_sha == 0 and sha:
            return ref, sha
    return "", ""


def remote_ahead_counts(path: Path, remote_ref: str) -> tuple[int, int]:
    if not remote_ref:
        return 0, 0
    rc, ab = git(path, "rev-list", "--left-right", "--count", f"{remote_ref}...HEAD")
    if rc != 0 or not ab:
        return 0, 0
    parts = ab.split()
    if len(parts) != 2:
        return 0, 0
    return int(parts[1]), int(parts[0])


def inspect_snapshot_checkout(
    abs_path: Path,
    snap: dict[str, str] | None,
    *,
    fetch: bool,
) -> dict[str, Any]:
    rc, have = git(abs_path, "rev-parse", "HEAD")
    remotes = network_remote_names(abs_path)
    if fetch and remotes:
        fetch_network_remotes(abs_path)
    clone_url = (snap or {}).get("clone_url") or ""
    plan = plan_publish(abs_path, snap, clone_url)
    remote = plan.get("publish_remote") or ""
    branch = plan.get("publish_branch") or ""
    remote_ref, remote_sha = "", ""
    if remote and branch and branch != "HEAD":
        candidate = f"{remote}/{branch}"
        rc_sha, sha = git(abs_path, "rev-parse", "--verify", candidate)
        if rc_sha == 0 and sha:
            remote_ref, remote_sha = candidate, sha
    if not remote_ref:
        remote_ref, remote_sha = resolve_remote_tip(abs_path, snap)
    ahead, behind = remote_ahead_counts(abs_path, remote_ref)
    published = False
    if remote_sha and have == remote_sha:
        published = True
    elif ahead == 0 and remote_sha:
        published = True
    elif remotes:
        published = head_is_on_network_remote(abs_path, writable_network_remote_names(abs_path))
    elif clone_url and have and not is_local_url(clone_url):
        published = sha_is_remote_tip(clone_url, have)
    needs_push = (ahead > 0) or (not published)
    snapshot_remote = (snap or {}).get("remote") or ""
    snapshot_url = remote_url_for(abs_path, snapshot_remote) or clone_url
    on_readonly = False
    if is_readonly_remote(snapshot_remote, snapshot_url) and have:
        readonly_ref = ""
        dest = (snap or {}).get("dest_branch") or (snap or {}).get("upstream") or ""
        if snapshot_remote and dest:
            readonly_ref = f"{snapshot_remote}/{dest}"
        rc_ro, ro_sha = git(abs_path, "rev-parse", "--verify", readonly_ref) if readonly_ref else (1, "")
        if rc_ro == 0 and ro_sha:
            on_readonly = have == ro_sha
            if not on_readonly:
                rc_anc, _ = git(abs_path, "merge-base", "--is-ancestor", have, ro_sha)
                on_readonly = rc_anc == 0
        elif clone_url:
            on_readonly = sha_is_remote_tip(clone_url, have)
    local_work = needs_push or ahead > 0 or not on_readonly and is_readonly_remote(snapshot_remote, snapshot_url)
    needs_retarget = bool(plan.get("needs_retarget")) and local_work
    needs_fork = bool(plan.get("needs_fork")) and local_work
    needs_branch = bool(plan.get("needs_branch")) and (local_work or needs_retarget)
    needs_ssh = bool(plan.get("needs_ssh")) and (needs_push or needs_retarget or bool(plan.get("local_only")))
    if needs_retarget and published and remote and not is_readonly_remote(
        remote, remote_url_for(abs_path, remote) or plan.get("publish_url") or ""
    ):
        needs_push = needs_push or needs_branch
    remotes_listed = listed_remotes(abs_path)
    needs_prepare = bool(
        plan.get("local_only")
        or needs_ssh
        or needs_fork
        or needs_retarget
        or (plan.get("shallow") and (needs_push or needs_retarget or needs_branch))
    )
    return {
        "have": have if rc == 0 else "",
        "published": published,
        "dirty": checkout_is_dirty(abs_path),
        "needs_commit": checkout_is_dirty(abs_path),
        "remote": remote,
        "remote_url": plan.get("publish_url") or remote_url_for(abs_path, remote),
        "publish_url": plan.get("publish_url") or remote_url_for(abs_path, remote),
        "branch": branch,
        "remote_ref": remote_ref,
        "remote_sha": remote_sha,
        "ahead": ahead,
        "behind": behind,
        "needs_push": needs_push,
        "needs_retarget": needs_retarget,
        "needs_fork": needs_fork,
        "needs_branch": needs_branch,
        "needs_ssh": needs_ssh,
        "needs_prepare": needs_prepare,
        "local_only": bool(plan.get("local_only")),
        "shallow": bool(plan.get("shallow")),
        "fork_source": plan.get("fork_source") or "",
        "ssh_url": plan.get("ssh_url") or "",
        "clone_url": clone_url,
        "publish_owner": plan.get("publish_owner") or "",
        "publish_repo": plan.get("publish_repo") or "",
        "remotes": remotes_listed,
        "snapshot_remote": (snap or {}).get("remote") or "",
    }


def inspect_tree_repo(path: Path, label: str, *, fetch: bool) -> dict[str, Any]:
    result: dict[str, Any] = {
        "label": label,
        "path": str(path),
        "dirty": False,
        "unpushed": False,
        "local_remote": False,
        "shallow": False,
        "missing": False,
        "fetch_failed": False,
        "detail": "",
        "remotes": [],
    }
    if not is_git(path):
        result["missing"] = True
        result["detail"] = "not a git checkout"
        return result
    result["remotes"] = listed_remotes(path)
    result["shallow"] = is_shallow_repo(path)
    rc, dirty_out = git(path, "status", "--porcelain")
    if rc == 0 and dirty_out:
        result["dirty"] = True
        shown = dirty_out.splitlines()[:4]
        extra = len(dirty_out.splitlines()) - len(shown)
        detail = "; ".join(shown)
        if extra > 0:
            detail += f"; … +{extra} more"
        result["detail"] = detail

    network = network_remote_names(path)
    writable = writable_network_remote_names(path)
    if fetch and network:
        ok, err = fetch_network_remotes(path)
        if not ok:
            result["fetch_failed"] = True
            result["unpushed"] = True
            result["detail"] = (result["detail"] + "; " if result["detail"] else "") + err
            return result

    if not network:
        # A repo-synced checkout can still prove the SHA via m/<revision>
        # even when origin is a filesystem clone.
        if head_is_on_network_remote(path, []):
            return result
        result["local_remote"] = True
        rc_head, head = git(path, "rev-parse", "--short=12", "HEAD")
        head_txt = head if rc_head == 0 else "HEAD"
        note = f"{head_txt} has only local remotes; verify against the manifest URL"
        result["detail"] = (result["detail"] + "; " if result["detail"] else "") + note
        return result

    if not head_is_on_network_remote(path, writable):
        result["unpushed"] = True
        rc_head, head = git(path, "rev-parse", "--short=12", "HEAD")
        head_txt = head if rc_head == 0 else "HEAD"
        remotes = ",".join(writable or network)
        note = f"{head_txt} is not on {remotes}"
        result["detail"] = (result["detail"] + "; " if result["detail"] else "") + note
    return result


def collect_tree_sync_repos(workspace: Path) -> list[tuple[str, Path]]:
    repos: list[tuple[str, Path]] = []
    seen: set[str] = set()
    listed: list[str] = []
    project_list = workspace / ".repo" / "project.list"
    if project_list.is_file():
        listed.extend(project_list.read_text().splitlines())
    rc, out, err = run(["repo", "list", "--path"], cwd=workspace)
    if rc != 0 and not listed:
        die(f"repo list failed: {err or out}")
    if rc == 0:
        listed.extend(out.splitlines())
    for line in listed:
        rel = line.strip()
        if not rel or rel in seen:
            continue
        seen.add(rel)
        repos.append((rel, workspace / rel))
    if ".repo/manifests" not in seen:
        repos.append((".repo/manifests", workspace / ".repo" / "manifests"))
        seen.add(".repo/manifests")
    # Manifest entries added since the last repo sync (C2, EthernetConfig, …)
    # still need a dirty/unpushed check when the checkout is already on disk.
    for rel in manifest_project_paths(workspace):
        if rel in seen:
            continue
        path = workspace / rel
        if is_git(path):
            seen.add(rel)
            repos.append((rel, path))
    repos.sort(key=lambda item: item[0])
    return repos


def manifest_project_paths(workspace: Path) -> list[str]:
    paths: list[str] = []
    seen_files: set[str] = set()

    def walk(path: Path) -> None:
        resolved = str(path.resolve()) if path.exists() else str(path)
        if resolved in seen_files or not path.is_file():
            return
        seen_files.add(resolved)
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError:
            return
        for el in root:
            if el.tag == "include" and el.get("name"):
                name = el.get("name") or ""
                walk(path.parent / name if not os.path.isabs(name) else Path(name))
            elif el.tag == "project" and el.get("path"):
                paths.append(el.get("path") or "")

    walk(workspace / ".repo" / "manifests" / "default.xml")
    local = workspace / ".repo" / "local_manifests"
    if local.is_dir():
        for name in sorted(os.listdir(local)):
            if name.endswith(".xml"):
                walk(local / name)
    out: list[str] = []
    seen: set[str] = set()
    for path in paths:
        if path and path not in seen:
            seen.add(path)
            out.append(path)
    return out


def cmd_tree_sync(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve() if args.workspace else None
    if not workspace or not (workspace / ".repo").is_dir():
        die(f"workspace is not a repo tree: {workspace}")
    fetch = args.fetch
    repos = collect_tree_sync_repos(workspace)

    print("=== tree sync: uncommitted or unpushed checkouts")
    print(f"workspace: {workspace}")
    print(f"fetch: {'yes' if fetch else 'no (use --fetch to update remotes)'}")
    print("")

    results: list[dict[str, Any]] = []

    def one(item: tuple[str, Path]) -> dict[str, Any]:
        label, path = item
        return inspect_tree_repo(path, label, fetch=fetch)

    workers = min(args.jobs, max(1, len(repos)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(one, item): item[0] for item in repos}
        by_label = {}
        done = 0
        total = len(repos)
        for fut in as_completed(futs):
            by_label[futs[fut]] = fut.result()
            done += 1
            if done % 100 == 0 or done == total:
                print(f"... scanned {done}/{total}", file=sys.stderr)
    for label, _path in repos:
        results.append(by_label[label])

    dirty: list[str] = []
    unpushed: list[str] = []
    local_remote: list[str] = []
    missing: list[str] = []
    for item in results:
        label = item["label"]
        if item["missing"]:
            missing.append(label)
            print(f"[MISSING]  {label}")
            continue
        flags = []
        if item["dirty"]:
            dirty.append(label)
            flags.append("NEEDS_COMMIT")
            flags.append("DIRTY")
        if item["unpushed"]:
            unpushed.append(label)
            flags.append("UNPUSHED")
        if item["local_remote"]:
            local_remote.append(label)
            flags.append("LOCAL_REMOTE")
        if item.get("shallow") and (item["unpushed"] or item["local_remote"] or item["dirty"]):
            flags.append("SHALLOW")
        if flags:
            print(f"[{'+'.join(flags)}] {label}")
            print_listed_remotes(item.get("remotes") or [])
            if item.get("dirty"):
                print("           uncommitted changes; commit before push")
            if item.get("detail"):
                print(f"           {item['detail']}")
        elif args.verbose:
            print(f"[OK]       {label}")
            print_listed_remotes(item.get("remotes") or [])

    print("")
    print(
        f"summary: checked={len(results)} dirty={len(dirty)} "
        f"unpushed={len(unpushed)} local_remote={len(local_remote)} missing={len(missing)}"
    )
    if dirty or unpushed or missing:
        print("review these checkouts before pinning or handing off the tree:")
        for label in dirty:
            print(f"  - dirty: {label}")
        for label in unpushed:
            print(f"  - unpushed: {label}")
        for label in missing:
            print(f"  - missing: {label}")
        if local_remote:
            print("local-only remotes (confirm the SHA is on the manifest URL):")
            for label in local_remote:
                print(f"  - local_remote: {label}")
        return 2
    if local_remote:
        print("local-only remotes (confirm the SHA is on the manifest URL):")
        for label in local_remote:
            print(f"  - local_remote: {label}")
        if args.fail_local_remote:
            return 2
    print("summary: every checkout is clean and HEAD is on a network remote")
    return 0


def strip_ref(ref: str) -> str:
    ref = (ref or "").strip()
    for prefix in ("refs/heads/", "refs/tags/"):
        if ref.startswith(prefix):
            return ref[len(prefix) :]
    return ref


def latest_static_manifest(workspace: Path) -> Path | None:
    snap_dir = workspace / ".repo" / "manifests" / "android-x86" / "snapshots"
    if not snap_dir.is_dir():
        return None
    snaps = sorted(snap_dir.glob("xylobium-x86-*.xml"))
    return snaps[-1] if snaps else None


def load_static_projects(snapshot: Path) -> dict[str, dict[str, str]]:
    root = flatten_includes(snapshot)
    remotes = {el.get("name"): el for el in root if el.tag == "remote" and el.get("name")}
    default = next((el for el in root if el.tag == "default"), None)
    default_remote = default.get("remote") if default is not None else ""
    projects: dict[str, dict[str, str]] = {}
    for el in root:
        if el.tag != "project":
            continue
        path = (el.get("path") or el.get("name") or "").strip()
        if not path:
            continue
        remote_name = el.get("remote") or default_remote or ""
        remote = remotes.get(remote_name)
        fetch = (remote.get("fetch") if remote is not None else "") or ""
        name = el.get("name") or ""
        clone_url = ""
        if fetch and name:
            fetch = fetch.rstrip("/")
            clone_url = f"{fetch}/{name.lstrip('/')}" if fetch.endswith("/") or name.startswith("/") else f"{fetch}/{name}"
            if fetch.endswith("/") is False and "github.com" in fetch and not fetch.endswith(name):
                clone_url = f"{fetch}/{name}"
        projects[path] = {
            "path": path,
            "name": name,
            "revision": el.get("revision") or "",
            "remote": remote_name,
            "upstream": strip_ref(el.get("upstream") or ""),
            "dest_branch": strip_ref(el.get("dest-branch") or el.get("upstream") or ""),
            "clone_url": clone_url,
        }
    return projects


def checkout_is_dirty(path: Path) -> bool:
    rc, out = git(path, "status", "--porcelain")
    return rc == 0 and bool(out)


def choose_push_target(path: Path, snap: dict[str, str] | None) -> tuple[str, str]:
    """Return (remote, branch) for a non-forced push of HEAD."""
    branch = ""
    rc, cur = git(path, "rev-parse", "--abbrev-ref", "HEAD")
    if rc == 0 and cur and cur != "HEAD":
        branch = cur
    if not branch and snap:
        branch = snap.get("dest_branch") or snap.get("upstream") or ""
    if not branch:
        branch = "HEAD"

    remote = ""
    if branch and branch != "HEAD":
        rc_r, tracked = git(path, "config", "--get", f"branch.{branch}.remote")
        if rc_r == 0 and tracked:
            remote = tracked
    if not remote and snap and snap.get("remote"):
        rc_remotes, names = git(path, "remote")
        if rc_remotes == 0 and snap["remote"] in names.splitlines():
            remote = snap["remote"]
    if not remote:
        network = network_remote_names(path)
        for candidate in ("blissos", "origin", "ghub", "bos", "bass-core"):
            if candidate in network:
                remote = candidate
                break
        if not remote and network:
            remote = network[0]
    if remote:
        remote = prefer_ssh_remote_name(path, remote)
        if is_readonly_remote(remote, remote_url_for(path, remote)):
            ssh_alt = ""
            https_alt = ""
            for item in listed_remotes(path):
                name = item.get("name") or ""
                url = item.get("url") or ""
                if not name or name == remote or is_readonly_remote(name, url):
                    continue
                if is_ssh_url(url):
                    ssh_alt = name
                    break
                if not https_alt:
                    https_alt = name
            remote = ssh_alt or https_alt or remote
    return remote, branch


def confirm(prompt: str, *, assume_yes: bool) -> bool:
    if assume_yes:
        print(f"{prompt} yes (--yes)")
        return True
    if not sys.stdin.isatty():
        print(f"{prompt} skipped (not a terminal; pass --yes)")
        return False
    try:
        answer = input(f"{prompt} [y/N] ").strip()
    except EOFError:
        return False
    return answer.lower() in ("y", "yes")


def git_push(path: Path, remote: str, branch: str, *, dry_run: bool) -> tuple[bool, str]:
    dest = f"HEAD:refs/heads/{branch}" if branch and branch != "HEAD" else "HEAD"
    cmd = ["git", "-C", str(path), "push", remote, dest]
    if dry_run:
        return True, " ".join(cmd)
    env = os.environ.copy()
    proc = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode == 0, out


def run_git(path: Path, *args: str, dry_run: bool) -> tuple[bool, str]:
    cmd = ["git", "-C", str(path), *args]
    if dry_run:
        return True, " ".join(cmd)
    rc, out, err = run(cmd)
    return rc == 0, (out or err)


def ensure_remote(path: Path, name: str, url: str, *, dry_run: bool) -> tuple[bool, str]:
    if not name or not url:
        return False, "missing remote name or URL"
    current = remote_url_for(path, name)
    if current == url:
        return True, f"remote {name} already {url}"
    if current:
        return run_git(path, "remote", "set-url", name, url, dry_run=dry_run)
    return run_git(path, "remote", "add", name, url, dry_run=dry_run)


def unshallow_checkout(path: Path, remotes: list[str], *, dry_run: bool) -> tuple[bool, str]:
    if not is_shallow_repo(path):
        return True, "already full history"
    errors: list[str] = []
    for remote in remotes:
        if not remote:
            continue
        ok, detail = run_git(path, "fetch", "--unshallow", remote, dry_run=dry_run)
        if ok and (dry_run or not is_shallow_repo(path)):
            return True, detail or f"unshallowed from {remote}"
        errors.append(f"{remote}: {detail}")
    return False, "; ".join(errors) or "no network remote for --unshallow"


def fork_publish_repo(item: dict[str, Any], *, dry_run: bool) -> tuple[bool, str]:
    source = item.get("fork_source") or ""
    owner = item.get("publish_owner") or ""
    repo = item.get("publish_repo") or ""
    if not source or not owner or not repo:
        return False, "missing fork source or destination"
    dest_url = item.get("publish_url") or item.get("remote_url") or ""
    base = os.environ.get("BLISSOS_REMOTE_BASE") or os.environ.get("BLISS_BASS_REMOTE_BASE")
    if base or os.environ.get("BLISS_SKIP_GH") == "1":
        dest = Path(dest_url) if dest_url else Path()
        cmd = f"git clone --bare {item.get('clone_url') or source} {dest}"
        if dry_run:
            return True, cmd
        if not dest_url:
            return False, "missing fixture fork destination"
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            return True, f"fork already present: {dest}"
        rc, out, err = run(["git", "clone", "--bare", item.get("clone_url") or "", str(dest)])
        _GH_EXISTS.pop(f"{owner}/{repo}", None)
        return rc == 0, (out or err)
    cmd = ["gh", "repo", "fork", source, "--org", owner, "--fork-name", repo, "--clone=false"]
    if dry_run:
        return True, " ".join(cmd)
    rc, out, err = run(cmd)
    _GH_EXISTS.pop(f"{owner}/{repo}", None)
    _GH_BRANCH.clear()
    if rc == 0 or github_repo_exists(owner, repo):
        return True, (out or err or f"forked {source} -> {owner}/{repo}")
    return False, (out or err or f"fork failed for {source}")


def publish_remote_ready(item: dict[str, Any]) -> tuple[bool, str]:
    """True when the planned publish destination can actually be read."""
    owner = item.get("publish_owner") or ""
    repo = item.get("publish_repo") or ""
    url = item.get("publish_url") or item.get("remote_url") or ""
    if owner and repo and not github_repo_exists(owner, repo) and not local_bare_or_dir(url):
        return False, f"missing publish repo {owner}/{repo}"
    if url:
        path = local_bare_or_dir(url)
        if path is not None and not path.exists():
            return False, f"missing publish remote {url}"
        rc, out, err = run(["git", "ls-remote", url, "HEAD"])
        if rc != 0:
            return False, (err or out or f"cannot read {url}")[:200]
    return True, ""


def prepare_publish_item(
    item: dict[str, Any],
    *,
    dry_run: bool,
    do_fork: bool,
) -> tuple[bool, list[str]]:
    path = item["abs"]
    notes: list[str] = []
    ok = True
    clone_url = item.get("clone_url") or ""
    snap_remote = item.get("snapshot_remote") or "ghub"

    if item.get("local_only") and clone_url:
        remote_name = snap_remote if snap_remote not in READONLY_REMOTE_NAMES else "ghub"
        added, detail = ensure_remote(path, remote_name, clone_url, dry_run=dry_run)
        notes.append(detail or f"add {remote_name} {clone_url}")
        ok = ok and added
        if added and not dry_run:
            run_git(path, "fetch", "--prune", remote_name, dry_run=False)

    owner = item.get("publish_owner") or ""
    repo = item.get("publish_repo") or ""
    missing_repo = bool(
        (item.get("needs_fork") or item.get("needs_retarget"))
        and is_writable_org(owner)
        and repo
        and not github_repo_exists(owner, repo)
    )
    if item.get("needs_fork") or missing_repo:
        if not do_fork:
            notes.append("NEEDS_FORK; re-run with --fork to create the writable repo")
            ok = False
        else:
            forked, detail = fork_publish_repo(item, dry_run=dry_run)
            notes.append(detail)
            ok = ok and forked
            if forked and not dry_run:
                _GH_EXISTS.pop(f"{owner}/{repo}", None)
                if owner and repo and not github_repo_exists(owner, repo):
                    notes.append(f"fork finished but {owner}/{repo} is still missing")
                    ok = False

    publish_url = item.get("ssh_url") or item.get("remote_url") or ""
    publish_remote = item.get("remote") or ""
    if item.get("needs_retarget") and publish_url:
        default_remote = ANDROID_GENERIC_REMOTE_NAME if (item.get("publish_owner") or "").lower() == ANDROID_GENERIC_ORG else "bos"
        remote_name = publish_remote or default_remote
        if item.get("needs_ssh") and not remote_name.endswith("-ssh") and remote_name != "ssh":
            remote_name = ssh_remote_name_for(
                path, remote_name if remote_url_for(path, remote_name) else default_remote
            )
        added, detail = ensure_remote(path, remote_name, to_ssh_url(publish_url) or publish_url, dry_run=dry_run)
        notes.append(detail or f"add {remote_name} {publish_url}")
        ok = ok and added
        publish_remote = remote_name

    if item.get("needs_ssh"):
        ssh_url = item.get("ssh_url") or to_ssh_url(item.get("remote_url") or clone_url)
        https_name = ""
        for remote in listed_remotes(path):
            if is_https_url(remote.get("url") or "") and github_owner_repo(remote.get("url") or "") == (
                item.get("publish_owner") or github_owner_repo(ssh_url)[0],
                item.get("publish_repo") or github_owner_repo(ssh_url)[1],
            ):
                https_name = remote.get("name") or ""
                break
        remote_name = ssh_remote_name_for(path, https_name or publish_remote or snap_remote or "ghub")
        added, detail = ensure_remote(path, remote_name, ssh_url, dry_run=dry_run)
        notes.append(detail or f"add {remote_name} {ssh_url}")
        ok = ok and added
        publish_remote = remote_name

    if item.get("shallow") or is_shallow_repo(path):
        fetch_remotes = []
        if publish_remote:
            fetch_remotes.append(publish_remote)
        fetch_remotes.extend(network_remote_names(path))
        # Keep order, drop duplicates.
        seen: set[str] = set()
        ordered = []
        for name in fetch_remotes:
            if name and name not in seen:
                seen.add(name)
                ordered.append(name)
        unshallowed, detail = unshallow_checkout(path, ordered, dry_run=dry_run)
        notes.append(detail)
        ok = ok and unshallowed

    if publish_remote and remote_url_for(path, publish_remote) and not dry_run:
        fetched, detail = run_git(path, "fetch", "--prune", publish_remote, dry_run=False)
        if not fetched:
            notes.append(detail or f"cannot fetch {publish_remote}")
            ok = False
    if not dry_run:
        ready, detail = publish_remote_ready(item)
        if not ready:
            notes.append(detail)
            ok = False
    return ok, notes


def snapshot_action_flags(info: dict[str, Any], snapshot_drift: bool) -> list[str]:
    flags: list[str] = []
    if snapshot_drift:
        flags.append("DRIFT")
    if info.get("ahead", 0) > 0:
        flags.append("AHEAD")
    if info.get("dirty") or info.get("needs_commit"):
        flags.append("NEEDS_COMMIT")
        flags.append("DIRTY")
    if info.get("local_only"):
        flags.append("LOCAL_REMOTE")
    if info.get("shallow") and (
        info.get("needs_push") or info.get("needs_prepare") or info.get("local_only")
    ):
        flags.append("SHALLOW")
    if info.get("needs_fork"):
        flags.append("NEEDS_FORK")
    if info.get("needs_branch"):
        flags.append("NEEDS_BRANCH")
    if info.get("needs_retarget"):
        flags.append("NEEDS_RETARGET")
    if info.get("needs_ssh"):
        flags.append("NEEDS_SSH")
    if info.get("published") and info.get("ahead", 0) == 0 and not info.get("needs_push"):
        flags.append("ON_REMOTE")
    elif info.get("needs_push"):
        flags.append("NEEDS_PUSH")
    return flags


def snapshot_item_actionable(info: dict[str, Any], snapshot_drift: bool) -> bool:
    return bool(
        snapshot_drift
        or info.get("needs_push")
        or info.get("needs_prepare")
        or info.get("needs_fork")
        or info.get("needs_branch")
        or info.get("needs_retarget")
        or info.get("needs_ssh")
        or info.get("local_only")
        or info.get("dirty")
        or info.get("needs_commit")
    )


def regen_static_manifest(vendor: Path, workspace: Path) -> tuple[bool, str]:
    script = vendor / "manifests" / "update-snapshot.sh"
    env = os.environ.copy()
    env["BLISS_WORKSPACE_DIR"] = str(workspace)
    proc = subprocess.run(
        ["bash", str(script), "--no-push"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    return proc.returncode == 0, out


def cmd_snapshot_drift(args: argparse.Namespace) -> int:
    vendor = Path(args.vendor).resolve()
    workspace = Path(args.workspace).resolve() if args.workspace else None
    if not workspace or not (workspace / ".repo").is_dir():
        die(f"workspace is not a repo tree: {workspace}")

    snapshot = Path(args.static_manifest).resolve() if getattr(args, "static_manifest", "") else None
    if snapshot is None:
        snapshot = latest_static_manifest(workspace)
    if snapshot is None or not snapshot.is_file():
        if getattr(args, "snapshot_drift", False) or getattr(args, "static_manifest", ""):
            die("no static snapshot found; run manifests/update-snapshot.sh first")
        print("[SKIP] no static snapshot yet (run manifests/update-snapshot.sh)")
        return 0

    pinned = load_static_projects(snapshot)
    print("=== snapshot drift: checkouts that moved since the last static manifest")
    print(f"snapshot: {snapshot}")
    print(f"pinned projects: {len(pinned)}")
    print("")

    drifted: list[dict[str, Any]] = []
    missing: list[str] = []
    new_paths: list[str] = []
    fetch = bool(getattr(args, "fetch", False))

    jobs = max(1, int(getattr(args, "jobs", 8) or 8))

    def inspect_pinned(item: tuple[str, dict[str, str]]) -> tuple[str, dict[str, str], Path, dict[str, Any] | None]:
        path, snap = item
        abs_path = workspace / path
        if not is_git(abs_path):
            return path, snap, abs_path, None
        info = inspect_snapshot_checkout(abs_path, snap, fetch=fetch)
        if not info["have"]:
            return path, snap, abs_path, None
        return path, snap, abs_path, info

    inspected: list[tuple[str, dict[str, str], Path, dict[str, Any] | None]] = []
    with ThreadPoolExecutor(max_workers=min(jobs, max(1, len(pinned)))) as pool:
        futs = [pool.submit(inspect_pinned, item) for item in pinned.items()]
        done = 0
        total = len(futs)
        for fut in as_completed(futs):
            inspected.append(fut.result())
            done += 1
            if done % 200 == 0 or done == total:
                print(f"... scanned {done}/{total}", file=sys.stderr)
    inspected.sort(key=lambda row: row[0])

    for path, snap, abs_path, info in inspected:
        if info is None:
            missing.append(path)
            print(f"[MISSING] {path}")
            continue
        want = snap.get("revision") or ""
        have = info["have"]
        snapshot_drift = have != want
        if not snapshot_item_actionable(info, snapshot_drift):
            if args.verbose:
                print(f"[OK]      {path} {have[:12]}")
            continue
        item = {
            "path": path,
            "abs": abs_path,
            "want": want,
            **info,
        }
        drifted.append(item)
        flags = snapshot_action_flags(info, snapshot_drift)
        print(f"[{'+'.join(flags)}] {path}")
        print(f"           snapshot {want[:12]}  checkout {have[:12]}")
        if info.get("snapshot_remote"):
            print(f"           snapshot remote {info['snapshot_remote']}")
        if info.get("clone_url"):
            print(f"           manifest {info['clone_url']}")
        print_listed_remotes(info.get("remotes") or [])
        if info["remote_ref"]:
            print(
                f"           compared {info['remote_ref']} {info['remote_sha'][:12]}  "
                f"ahead={info['ahead']} behind={info['behind']}"
            )
        elif info["needs_push"]:
            print("           remote tip unknown; HEAD is not on a network remote")
        if info.get("needs_fork"):
            print(f"           fork {info.get('fork_source') or '?'} -> {info.get('publish_owner')}/{info.get('publish_repo')}")
        if info.get("needs_branch"):
            print(f"           create branch {info.get('branch')} on {info.get('remote_url') or info.get('remote')}")
        if info.get("needs_ssh"):
            print(f"           create ssh remote {info.get('remote')}  {info.get('ssh_url') or info.get('remote_url')}")
        if info.get("shallow"):
            print("           shallow clone; fetch --unshallow before push")
        if info.get("needs_commit"):
            print("           uncommitted changes; commit before push")
        if (info.get("needs_push") or info.get("needs_branch")) and info["remote"] and info["branch"]:
            target = format_remote_target(
                info["remote"], info.get("remote_url") or "", f"HEAD:refs/heads/{info['branch']}"
            )
            print(f"           push {target}")

    living = set(manifest_project_paths(workspace))
    for path in sorted(living - set(pinned)):
        # Living manifests list groups this x86 checkout never syncs
        # (darwin prebuilts, unused Lineage extras). Only report a new
        # project when the checkout is actually present.
        if not (workspace / path).exists():
            continue
        new_paths.append(path)
        abs_path = workspace / path
        published = False
        dirty = False
        remote = branch = ""
        have = ""
        info: dict[str, Any] = {}
        if is_git(abs_path):
            info = inspect_snapshot_checkout(abs_path, None, fetch=fetch)
            published = info["published"]
            dirty = info["dirty"]
            remote, branch = info["remote"], info["branch"]
            have = info["have"]
            drifted.append(
                {
                    "path": path,
                    "abs": abs_path,
                    "want": "",
                    **info,
                }
            )
        flags = ["NEW"]
        if dirty:
            flags.append("DIRTY")
        if is_git(abs_path) and info.get("ahead", 0) > 0:
            flags.append("AHEAD")
        if is_git(abs_path):
            flags.append("ON_REMOTE" if published and not info.get("needs_push") else "NEEDS_PUSH")
        print(f"[{'+'.join(flags)}] {path} (checked out, not in the static snapshot)")
        if have:
            print(f"           checkout {have[:12]}")
        print_listed_remotes(info.get("remotes") or [])
        if remote and branch:
            target = format_remote_target(
                remote, info.get("remote_url") or "", f"HEAD:refs/heads/{branch}"
            )
            print(f"           push {target}")

    print("")
    needs_commit = [item for item in drifted if item.get("needs_commit") or item.get("dirty")]
    needs_fork = [item for item in drifted if item.get("needs_fork")]
    needs_push = [
        item
        for item in drifted
        if item.get("needs_push") or item.get("needs_branch") or not item["published"]
    ]
    needs_prepare = [
        item
        for item in drifted
        if item.get("needs_prepare")
        or item.get("needs_ssh")
        or item.get("needs_fork")
        or item.get("local_only")
        or item.get("shallow")
        or item.get("needs_retarget")
    ]
    on_remote = [item for item in drifted if item["published"] and not item.get("needs_push")]
    ahead_n = len([item for item in drifted if item.get("ahead", 0) > 0])
    print(
        f"summary: drifted={len([i for i in drifted if i.get('want') and i.get('have') != i.get('want')])} "
        f"ahead={ahead_n} needs_commit={len(needs_commit)} needs_fork={len(needs_fork)} "
        f"needs_push={len(needs_push)} prepare={len(needs_prepare)} on_remote={len(on_remote)} "
        f"missing={len(missing)} new={len(new_paths)}"
    )

    if not drifted and not missing and not new_paths:
        print("summary: every snapshot project matches the current checkout and remote")
        return 0

    if needs_commit:
        print("repos that need commits:")
        for item in needs_commit:
            print(f"  - {item['path']}  {item['have'][:12]}  NEEDS_COMMIT")

    if needs_fork:
        print("repos that need a fork:")
        for item in needs_fork:
            print(
                f"  - {item['path']}  {item.get('fork_source') or '?'} -> "
                f"{item.get('publish_owner') or 'BlissOS'}/{item.get('publish_repo') or '?'}"
            )

    if needs_prepare:
        print("repos that need prepare before push:")
        for item in needs_prepare:
            reasons = []
            if item.get("local_only"):
                reasons.append("LOCAL_REMOTE")
            if item.get("shallow"):
                reasons.append("SHALLOW")
            if item.get("needs_fork"):
                reasons.append("NEEDS_FORK")
            if item.get("needs_branch"):
                reasons.append("NEEDS_BRANCH")
            if item.get("needs_retarget"):
                reasons.append("NEEDS_RETARGET")
            if item.get("needs_ssh"):
                reasons.append("NEEDS_SSH")
            print(f"  - {item['path']}  {', '.join(reasons) or 'prepare'}")

    if needs_push:
        print("repos that need a push:")
        for item in needs_push:
            extra = "  NEEDS_COMMIT" if item.get("needs_commit") else ""
            print(
                f"  - {item['path']}  {item['have'][:12]}  -> "
                f"{format_remote_target(item.get('remote') or '', item.get('remote_url') or '', item.get('branch') or '')}"
                f"{extra}"
            )

    rc = 2
    prepared_ok = True
    if getattr(args, "prepare", False) or getattr(args, "push", False):
        prepare_list = needs_prepare
        if prepare_list and (
            getattr(args, "prepare", False)
            or confirm(f"Prepare {len(prepare_list)} repo(s) (remotes/history/forks)?", assume_yes=args.yes)
        ):
            failed = 0
            for item in prepare_list:
                ok, notes = prepare_publish_item(
                    item, dry_run=args.dry_run, do_fork=bool(getattr(args, "fork", False))
                )
                label = "DRY-RUN" if args.dry_run else ("PREPARED" if ok else "PREPARE_FAIL")
                print(f"[{label}] {item['path']}")
                for note in notes:
                    if note:
                        print(f"         {note}")
                if not ok:
                    failed += 1
            prepared_ok = failed == 0
            if failed:
                print(f"summary: {failed} prepare step(s) failed")
                if getattr(args, "prepare", False) and not getattr(args, "push", False):
                    return 2
        elif prepare_list:
            print("prepare skipped")
            prepared_ok = False
    elif needs_prepare:
        print("re-run with --prepare to add remotes, unshallow, and retarget forks")

    pushed_ok = False
    if getattr(args, "push", False) and needs_push:
        dirty_block = [item["path"] for item in needs_push if item["dirty"]]
        blocked = []
        pushable = []
        for item in needs_push:
            remote_url = remote_url_for(item["abs"], item.get("remote") or "") or item.get("remote_url") or ""
            if item["dirty"]:
                continue
            if item.get("needs_fork") and not getattr(args, "fork", False):
                blocked.append((item["path"], "needs fork"))
                continue
            if not args.dry_run:
                ready, detail = publish_remote_ready(item)
                if not ready:
                    blocked.append((item["path"], detail or "publish remote missing"))
                    continue
            if item.get("shallow") and is_shallow_repo(item["abs"]) and not args.dry_run:
                blocked.append((item["path"], "still shallow"))
                continue
            if is_readonly_remote(item.get("remote") or "", remote_url):
                blocked.append((item["path"], f"readonly remote {item.get('remote')} {remote_url}"))
                continue
            if item.get("needs_ssh") and not is_ssh_url(remote_url) and not args.dry_run:
                blocked.append((item["path"], "needs ssh remote"))
                continue
            if not item.get("remote") or item.get("branch") == "HEAD":
                blocked.append((item["path"], "no network remote/branch"))
                continue
            pushable.append(item)
        if dirty_block:
            print("skip dirty checkouts until they are committed:")
            for path in dirty_block:
                print(f"  - {path}")
        if blocked:
            print("skip checkouts that are not ready to push:")
            for path, reason in blocked:
                print(f"  - {path}: {reason}")
        if pushable and confirm(f"Push {len(pushable)} drifted repo(s)?", assume_yes=args.yes):
            failed = 0
            for item in pushable:
                ok, detail = git_push(
                    item["abs"], item["remote"], item["branch"], dry_run=args.dry_run
                )
                label = "DRY-RUN" if args.dry_run else ("PUSHED" if ok else "PUSH_FAIL")
                print(
                    f"[{label}] {item['path']}  "
                    f"{format_remote_target(item.get('remote') or '', item.get('remote_url') or '', item.get('branch') or '')}"
                )
                if detail:
                    for line in detail.splitlines()[-4:]:
                        print(f"         {line}")
                if not ok:
                    failed += 1
            pushed_ok = failed == 0
            if failed:
                print(f"summary: {failed} push(es) failed")
                return 2
        elif pushable:
            print("push skipped")
    elif needs_push and not getattr(args, "push", False):
        print("re-run with --push to offer pushing this list")

    want_regen = getattr(args, "regen", False) or (
        getattr(args, "push", False) and pushed_ok and not getattr(args, "no_regen", False)
    )
    if (drifted or new_paths) and (want_regen or getattr(args, "push", False)):
        should_regen = want_regen
        if getattr(args, "push", False) and not getattr(args, "regen", False) and not getattr(args, "no_regen", False):
            should_regen = pushed_ok and confirm(
                "Regenerate the static snapshot from the current checkouts?",
                assume_yes=args.yes,
            )
        if should_regen:
            if args.dry_run:
                print("[DRY-RUN] manifests/update-snapshot.sh")
            else:
                ok, detail = regen_static_manifest(vendor, workspace)
                print(detail)
                if not ok:
                    print("summary: snapshot regen failed")
                    return 2
                print("summary: static snapshot regenerated")
                rc = 0 if not missing else 2
    return rc


def parse_xml(path: Path) -> ET.Element:
    try:
        return ET.parse(path).getroot()
    except ET.ParseError as exc:
        die(f"{path}: {exc}")


def flatten_includes(path: Path, seen: set[str] | None = None) -> ET.Element:
    path = path.resolve()
    seen = seen or set()
    if str(path) in seen:
        die(f"manifest include loop at {path}")
    seen.add(str(path))
    root = parse_xml(path)
    if root.tag != "manifest":
        die(f"{path}: root element is <{root.tag}>, expected <manifest>")
    base = path.parent
    while True:
        include = next((el for el in list(root) if el.tag == "include"), None)
        if include is None:
            break
        name = include.get("name")
        if not name:
            die(f"{path}: <include> without name")
        sub_path = Path(name) if os.path.isabs(name) else base / name
        sub = flatten_includes(sub_path, seen)
        idx = list(root).index(include)
        root.remove(include)
        for child in list(sub):
            root.insert(idx, child)
            idx += 1
    return root


def normalize_manifest_url(url: str) -> str:
    """Match repo: strip trailing slashes and convert git@host:path to ssh://."""
    text = (url or "").rstrip("/")
    if not text:
        return ""
    if "://" not in text and re.match(r"^[^/:]+@[^/:]+:", text):
        return "ssh://" + text.replace(":", "/", 1)
    return text


def resolve_fetch(fetch: str, manifest_url: str = "") -> str:
    if not fetch:
        return ""
    if "://" in fetch or fetch.startswith("git@") or fetch.startswith("ssh:"):
        return fetch.rstrip("/")
    if not manifest_url:
        return fetch
    base = normalize_manifest_url(manifest_url)
    fetch_url = fetch
    if base.find(":") != base.find("/") - 1:
        joined = re.sub(r"^gopher://", "", urljoin("gopher://" + base, fetch_url))
    else:
        joined = urljoin(base, fetch_url)
    return joined.rstrip("/")


def project_clone_url(root: ET.Element, project: ET.Element, manifest_url: str = "") -> str:
    remotes = {el.get("name"): el for el in root if el.tag == "remote"}
    default = next((el for el in root if el.tag == "default"), None)
    remote_name = project.get("remote") or (default.get("remote") if default is not None else None)
    remote = remotes.get(remote_name or "")
    fetch = resolve_fetch(remote.get("fetch") if remote is not None else "", manifest_url)
    name = project.get("name") or ""
    if not fetch or not name:
        return ""
    if fetch.endswith("/") or name.startswith("/"):
        return f"{fetch.rstrip('/')}/{name.lstrip('/')}"
    return f"{fetch}/{name}"


def strip_ref_name(ref: str) -> str:
    text = (ref or "").strip()
    for prefix in ("refs/heads/", "refs/tags/"):
        if text.startswith(prefix):
            return text[len(prefix) :]
    return text


def pin_on_local_tracking_refs(checkout: Path, rev: str, dest_branch: str = "") -> bool:
    """True when the pin is already present on a local remote-tracking or m/ ref."""
    if not checkout or not is_git(checkout) or not rev:
        return False
    rc_names, names = git(checkout, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/remotes")
    if rc_names != 0 or not names:
        return False
    dest = strip_ref_name(dest_branch)
    dest_tips: list[str] = []
    for line in names.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        ref, sha = parts
        if ref.endswith("/HEAD"):
            continue
        if sha == rev:
            return True
        if dest and (ref == f"m/{dest}" or ref.endswith(f"/{dest}")):
            dest_tips.append(sha)
    rc_obj, _ = git(checkout, "cat-file", "-e", f"{rev}^{{commit}}")
    if rc_obj != 0:
        return False
    seen: set[str] = set()
    for sha in dest_tips:
        if sha in seen:
            continue
        seen.add(sha)
        rc_anc, _ = git(checkout, "merge-base", "--is-ancestor", rev, sha)
        if rc_anc == 0:
            return True
    return False


def ls_remote_tip(url: str, branch: str) -> str:
    if not url:
        return ""
    key = (url, branch or "HEAD")
    with _LS_REMOTE_LOCK:
        cached = _LS_REMOTE_TIPS.get(key)
    if cached is not None:
        return cached
    query = branch or "HEAD"
    rc, out, _ = run(["git", "ls-remote", url, query])
    tip = ""
    if rc == 0 and out:
        tip = out.split()[0]
    with _LS_REMOTE_LOCK:
        _LS_REMOTE_TIPS[key] = tip
    return tip


def verify_one_pin(
    label: str,
    url: str,
    rev: str,
    *,
    verbose: bool,
    checkout: Path | None = None,
    dest_branch: str = "",
) -> bool:
    shown = rev[:12] if SHA_RE.match(rev) else rev
    if checkout and pin_on_local_tracking_refs(checkout, rev, dest_branch):
        print(f"[OK]       {label} {shown}")
        return True

    urls: list[str] = []
    if url:
        urls.append(url)
    if checkout and is_git(checkout):
        for remote in listed_remotes(checkout):
            remote_url = remote.get("url") or ""
            if remote_url and remote_url not in urls and not is_local_url(remote_url):
                urls.append(remote_url)

    err = ""
    dest = strip_ref_name(dest_branch)
    for candidate in urls:
        tip = ls_remote_tip(candidate, dest)
        if tip and (tip == rev or not SHA_RE.match(rev)):
            print(f"[OK]       {label} {shown}")
            return True
        if (
            checkout
            and tip
            and SHA_RE.match(rev)
            and git(checkout, "cat-file", "-e", f"{rev}^{{commit}}")[0] == 0
            and git(checkout, "cat-file", "-e", f"{tip}^{{commit}}")[0] == 0
        ):
            rc_anc, _ = git(checkout, "merge-base", "--is-ancestor", rev, tip)
            if rc_anc == 0:
                print(f"[OK]       {label} {shown}")
                return True
        if not tip:
            err = f"no remote tip for {candidate} {dest or 'HEAD'}"

    print(f"[UNPUSHED] {label} {shown}  {url}")
    if verbose and err:
        print(f"           {err[:160]}")
    return False


def manifests_publish_remote(manifests: Path) -> tuple[str, str]:
    """Return the public BlissOS manifests remote used for snapshot branches."""
    preferred = ""
    https_name = ""
    rc, names = git(manifests, "remote")
    if rc != 0:
        return "", ""
    remote_names = names.splitlines()
    if "blissos" in remote_names:
        url = remote_url_for(manifests, "blissos")
        owner, repo = github_owner_repo(url)
        if _filesystem_path(url) or ((owner or "").lower() == "blissos" and repo == "platform_manifest"):
            return "blissos", url
    for name in remote_names:
        url = remote_url_for(manifests, name)
        owner, repo = github_owner_repo(url)
        if (owner or "").lower() != "blissos" or repo != "platform_manifest":
            continue
        if is_ssh_url(url):
            return name, url
        if not https_name:
            https_name = name
        preferred = preferred or name
    if https_name:
        return https_name, remote_url_for(manifests, https_name)
    return preferred, remote_url_for(manifests, preferred) if preferred else ("", "")


def snapshot_branch_name(snapshot: Path) -> str:
    return f"snapshots/{snapshot.stem}"


def pin_snapshot_default_xml(manifests: Path, snapshot: Path) -> Path:
    """Point a snapshots/* branch at the SHA-pinned snapshot manifest."""
    rel = snapshot.resolve().relative_to(manifests.resolve()).as_posix()
    default_xml = manifests / "default.xml"
    default_xml.write_text(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<!-- Pinned snapshot. Living branch manifests stay on xylobium-x86. -->\n"
        "<manifest>\n"
        f"  <include name=\"{rel}\" />\n"
        "</manifest>\n",
        encoding="utf-8",
    )
    return default_xml


def offer_snapshot_branch_push(
    workspace: Path,
    snapshot: Path,
    *,
    assume_yes: bool,
    dry_run: bool,
    force_push: bool,
) -> int:
    manifests = workspace / ".repo" / "manifests"
    if not is_git(manifests):
        die(f"manifests checkout missing: {manifests}")
    remote, remote_url = manifests_publish_remote(manifests)
    if not remote:
        die("no public BlissOS platform_manifest remote found")
    if is_readonly_remote(remote, remote_url):
        die(f"refusing to push snapshots to readonly remote {remote} {remote_url}")
    branch = snapshot_branch_name(snapshot)
    rel = snapshot.resolve().relative_to(manifests.resolve())
    print(f"snapshot branch: {remote} {remote_url} {branch}")
    if not force_push and not confirm(
        f"Push {rel} to {remote}/{branch}?",
        assume_yes=assume_yes,
    ):
        print("snapshot push skipped")
        return 0

    rc_branch, current = git(manifests, "rev-parse", "--abbrev-ref", "HEAD")
    previous = current if rc_branch == 0 and current and current != "HEAD" else ""
    rc_head, previous_sha = git(manifests, "rev-parse", "HEAD")
    if dry_run:
        print(f"[DRY-RUN] git -C {manifests} checkout -B {branch}")
        print(f"[DRY-RUN] rewrite {manifests / 'default.xml'} to include {rel}")
        print(f"[DRY-RUN] git -C {manifests} add {rel} default.xml")
        print(f"[DRY-RUN] git -C {manifests} commit -m 'x86: Pin {snapshot.stem} snapshot.'")
        print(f"[DRY-RUN] git -C {manifests} push {remote} HEAD:refs/heads/{branch}")
        print("[DRY-RUN] living xylobium-x86 and README are left unchanged")
        if previous:
            print(f"[DRY-RUN] git -C {manifests} checkout {previous}")
        return 0

    ok, detail = run_git(manifests, "checkout", "-B", branch, dry_run=False)
    if not ok:
        print(f"summary: could not create {branch}: {detail}")
        return 2
    pin_snapshot_default_xml(manifests, snapshot)
    run_git(manifests, "add", str(rel), "default.xml", dry_run=False)
    rc_dirty, dirty = git(manifests, "status", "--porcelain", "--", str(rel), "default.xml")
    if rc_dirty == 0 and dirty:
        ok, detail = run_git(
            manifests,
            "commit",
            "-m",
            f"x86: Pin {snapshot.stem} snapshot.",
            dry_run=False,
        )
        if not ok:
            print(f"summary: snapshot commit failed: {detail}")
            if previous:
                run_git(manifests, "checkout", previous, dry_run=False)
            elif rc_head == 0 and previous_sha:
                run_git(manifests, "checkout", previous_sha, dry_run=False)
            return 2
    pushed, detail = git_push(manifests, remote, branch, dry_run=False)
    label = "PUSHED" if pushed else "PUSH_FAIL"
    print(f"[{label}] {rel}  {remote} {remote_url} {branch}")
    if detail:
        for line in detail.splitlines()[-4:]:
            print(f"         {line}")
    if previous:
        run_git(manifests, "checkout", previous, dry_run=False)
    elif rc_head == 0 and previous_sha:
        run_git(manifests, "checkout", previous_sha, dry_run=False)
    return 0 if pushed else 2


def cmd_verify_pins(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve() if args.workspace else None
    snapshot = Path(args.snapshot).resolve() if args.snapshot else None
    if snapshot is None:
        if not workspace:
            die("--snapshot or --workspace is required")
        snap_dir = workspace / ".repo" / "manifests" / "android-x86" / "snapshots"
        snaps = sorted(snap_dir.glob("xylobium-x86-*.xml")) if snap_dir.is_dir() else []
        if not snaps:
            die(f"no snapshot under {snap_dir}")
        snapshot = snaps[-1]
    if not snapshot.is_file():
        die(f"snapshot not found: {snapshot}")

    root = flatten_includes(snapshot)
    manifest_url = ""
    if workspace:
        rc, url = git(workspace / ".repo" / "manifests", "remote", "get-url", "blissos")
        if rc == 0:
            manifest_url = url

    projects = [el for el in root if el.tag == "project"]
    print(f"=== verify snapshot pins: {snapshot}")
    print(f"projects: {len(projects)}")
    print("")

    failed = 0
    checked = 0

    def one(el: ET.Element) -> tuple[str, str, str, Path | None, str]:
        path = el.get("path") or el.get("name") or "?"
        rev = el.get("revision") or ""
        url = project_clone_url(root, el, manifest_url)
        checkout = (workspace / path) if workspace and path else None
        dest = el.get("dest-branch") or el.get("upstream") or ""
        return path, url, rev, checkout, dest

    items = [one(el) for el in projects]
    workers = min(args.jobs, max(1, len(items)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(
                verify_one_pin,
                path,
                url,
                rev,
                verbose=args.verbose,
                checkout=checkout if checkout and checkout.exists() else None,
                dest_branch=dest,
            ): path
            for path, url, rev, checkout, dest in items
            if url and rev
        }
        for fut in as_completed(futs):
            checked += 1
            if not fut.result():
                failed += 1
            if checked % 50 == 0 or checked == len(futs):
                print(f"... verified {checked}/{len(futs)}", file=sys.stderr)

    skipped = len(items) - len([1 for _p, url, rev, _c, _d in items if url and rev])
    if skipped:
        print(f"skipped {skipped} project(s) with no clone URL or revision")
    if failed:
        print(f"summary: {failed} snapshot pin(s) not on remote")
        return 2
    print("summary: all snapshot pins reachable on remotes")
    if workspace and not getattr(args, "no_push", False):
        return offer_snapshot_branch_push(
            workspace,
            snapshot,
            assume_yes=bool(getattr(args, "yes", False)),
            dry_run=bool(getattr(args, "dry_run", False)),
            force_push=bool(getattr(args, "push", False)),
        )
    return 0


def default_workspace(vendor: Path) -> Path:
    # vendor/bliss -> aosptree
    return vendor.parents[1]


def main() -> int:
    vendor_default = Path(__file__).resolve().parents[1]
    workspace_default = default_workspace(vendor_default)

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--vendor", default=str(vendor_default))
    ap.add_argument("--workspace", default=str(workspace_default))
    sub = ap.add_subparsers(dest="cmd", required=True)

    rec = sub.add_parser("record", help="Full scan → write vendor + tree YAML snapshots")
    rec.add_argument("--output", "-o", default="", help="vendor snapshot path")
    rec.add_argument("--tree-output", default="", help="tree snapshot path")
    rec.add_argument("--label", default="last-successful-build")
    rec.add_argument("--note", default="")
    rec.add_argument("--skip-tree", action="store_true", help="Only write workspace-revs.yaml")
    rec.set_defaults(func=cmd_record)

    chk = sub.add_parser("check", help="Fast compare current HEADs to snapshot(s)")
    chk.add_argument("--snapshot", "-s", default="", help="vendor snapshot path")
    chk.add_argument("--tree-snapshot", default="", help="tree snapshot path")
    chk.add_argument("--vendor-only", action="store_true")
    chk.add_argument("--tree-only", action="store_true")
    chk.add_argument("--tree-dirty", action="store_true", help="Also dirty/ahead-check tree repos")
    chk.add_argument("--push-review", action="store_true", help="List repos ahead of upstream")
    chk.add_argument("--fail-dirty", action="store_true")
    chk.add_argument("--fail-ahead", action="store_true")
    chk.add_argument(
        "--tree-sync",
        action="store_true",
        help="Check every repo project for uncommitted files or a HEAD not on a network remote",
    )
    chk.add_argument(
        "--fetch",
        action="store_true",
        help="With --tree-sync, git fetch network remotes before the unpushed check",
    )
    chk.add_argument(
        "--fail-local-remote",
        action="store_true",
        help="With --tree-sync, fail when a checkout only has filesystem remotes",
    )
    chk.add_argument(
        "--snapshot-drift",
        action="store_true",
        help="List manifest projects whose checkout differs from the last static snapshot",
    )
    chk.add_argument(
        "--static-manifest",
        default="",
        help="Static snapshot XML to compare against (default: newest xylobium-x86-*.xml)",
    )
    chk.add_argument(
        "--push",
        action="store_true",
        help="With --snapshot-drift or --tree-sync, offer to push drifted repos that are not on a remote",
    )
    chk.add_argument(
        "--prepare",
        action="store_true",
        help="Add network/SSH remotes, unshallow history, and retarget BlissRoms checkouts before push",
    )
    chk.add_argument(
        "--fork",
        action="store_true",
        help="With --prepare, create missing BlissOS/Bliss-Bass forks",
    )
    chk.add_argument("--yes", action="store_true", help="Accept push/regen prompts")
    chk.add_argument("--dry-run", action="store_true", help="Show push/regen actions without doing them")
    chk.add_argument(
        "--regen",
        action="store_true",
        help="Regenerate the static snapshot after the drift report",
    )
    chk.add_argument(
        "--no-regen",
        action="store_true",
        help="After a successful --push, do not offer to regenerate the snapshot",
    )
    chk.add_argument("--jobs", "-j", type=int, default=8)
    chk.add_argument("--verbose", "-v", action="store_true")
    chk.set_defaults(func=cmd_check)

    ver = sub.add_parser("verify-pins", help="Check snapshot SHAs exist on remotes")
    ver.add_argument("--snapshot", default="")
    ver.add_argument("--jobs", "-j", type=int, default=16)
    ver.add_argument("--verbose", "-v", action="store_true")
    ver.add_argument("--push", action="store_true", help="After a successful verify, push the snapshot branch")
    ver.add_argument("--no-push", action="store_true", help="Do not offer to push the snapshot branch")
    ver.add_argument("--yes", action="store_true", help="Accept the snapshot-branch push prompt")
    ver.add_argument("--dry-run", action="store_true", help="Show snapshot-branch push actions without doing them")
    ver.set_defaults(func=cmd_verify_pins)

    args = ap.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
