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
  manifests/verify-snapshot-pins.sh [snapshot.xml]
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urljoin


SCHEMA_VENDOR = "bliss.workspace-revs/v1"
SCHEMA_TREE = "bliss.tree-revs/v1"
DEFAULT_VENDOR_REL = "private/manifests/workspace-revs.yaml"
DEFAULT_TREE_REL = "private/manifests/tree-revs.yaml"
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def die(msg: str, code: int = 1) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    raise SystemExit(code)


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
    if getattr(args, "snapshot_drift", False):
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
        if sha == head:
            return True
        tips.append(sha)

    seen: set[str] = set()
    for sha in tips:
        if sha in seen:
            continue
        seen.add(sha)
        rc_anc, _ = git(path, "merge-base", "--is-ancestor", head, sha)
        if rc_anc == 0:
            return True
    return False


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
    remote_ref, remote_sha = resolve_remote_tip(abs_path, snap)
    ahead, behind = remote_ahead_counts(abs_path, remote_ref)
    published = False
    if remote_sha and have == remote_sha:
        published = True
    elif ahead == 0 and remote_sha:
        published = True
    elif remotes:
        published = head_is_on_network_remote(abs_path, remotes)
    remote, branch = choose_push_target(abs_path, snap)
    remotes = listed_remotes(abs_path)
    return {
        "have": have if rc == 0 else "",
        "published": published,
        "dirty": checkout_is_dirty(abs_path),
        "remote": remote,
        "remote_url": remote_url_for(abs_path, remote),
        "branch": branch,
        "remote_ref": remote_ref,
        "remote_sha": remote_sha,
        "ahead": ahead,
        "behind": behind,
        "needs_push": (ahead > 0) or (not published),
        "remotes": remotes,
        "snapshot_remote": (snap or {}).get("remote") or "",
    }


def inspect_tree_repo(path: Path, label: str, *, fetch: bool) -> dict[str, Any]:
    result: dict[str, Any] = {
        "label": label,
        "path": str(path),
        "dirty": False,
        "unpushed": False,
        "local_remote": False,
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

    if not head_is_on_network_remote(path, network):
        result["unpushed"] = True
        rc_head, head = git(path, "rev-parse", "--short=12", "HEAD")
        head_txt = head if rc_head == 0 else "HEAD"
        remotes = ",".join(network)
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
            flags.append("DIRTY")
        if item["unpushed"]:
            unpushed.append(label)
            flags.append("UNPUSHED")
        if item["local_remote"]:
            local_remote.append(label)
            flags.append("LOCAL_REMOTE")
        if flags:
            print(f"[{'+'.join(flags)}] {label}")
            print_listed_remotes(item.get("remotes") or [])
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
    projects: dict[str, dict[str, str]] = {}
    for el in root:
        if el.tag != "project":
            continue
        path = (el.get("path") or el.get("name") or "").strip()
        if not path:
            continue
        projects[path] = {
            "path": path,
            "name": el.get("name") or "",
            "revision": el.get("revision") or "",
            "remote": el.get("remote") or "",
            "upstream": strip_ref(el.get("upstream") or ""),
            "dest_branch": strip_ref(el.get("dest-branch") or el.get("upstream") or ""),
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


def regen_static_manifest(vendor: Path, workspace: Path) -> tuple[bool, str]:
    script = vendor / "manifests" / "update-snapshot.sh"
    env = os.environ.copy()
    env["BLISS_WORKSPACE_DIR"] = str(workspace)
    proc = subprocess.run(
        ["bash", str(script)],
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
        if not snapshot_drift and not info["needs_push"]:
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
        flags = []
        if snapshot_drift:
            flags.append("DRIFT")
        if info["ahead"] > 0:
            flags.append("AHEAD")
        if info["dirty"]:
            flags.append("DIRTY")
        if info["published"] and info["ahead"] == 0:
            flags.append("ON_REMOTE")
        else:
            flags.append("NEEDS_PUSH")
        print(f"[{'+'.join(flags)}] {path}")
        print(f"           snapshot {want[:12]}  checkout {have[:12]}")
        if info.get("snapshot_remote"):
            print(f"           snapshot remote {info['snapshot_remote']}")
        print_listed_remotes(info.get("remotes") or [])
        if info["remote_ref"]:
            print(
                f"           compared {info['remote_ref']} {info['remote_sha'][:12]}  "
                f"ahead={info['ahead']} behind={info['behind']}"
            )
        elif info["needs_push"]:
            print("           remote tip unknown; HEAD is not on a network remote")
        if info["remote"] and info["branch"]:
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
    needs_push = [item for item in drifted if item.get("needs_push") or not item["published"]]
    on_remote = [item for item in drifted if item["published"] and not item.get("needs_push")]
    ahead_n = len([item for item in drifted if item.get("ahead", 0) > 0])
    print(
        f"summary: drifted={len([i for i in drifted if i.get('want') and i.get('have') != i.get('want')])} "
        f"ahead={ahead_n} needs_push={len(needs_push)} "
        f"on_remote={len(on_remote)} missing={len(missing)} new={len(new_paths)}"
    )

    if not drifted and not missing and not new_paths:
        print("summary: every snapshot project matches the current checkout and remote")
        return 0

    if needs_push:
        print("repos with work to push:")
        for item in needs_push:
            print(
                f"  - {item['path']}  {item['have'][:12]}  -> "
                f"{format_remote_target(item.get('remote') or '', item.get('remote_url') or '', item.get('branch') or '')}"
            )

    rc = 2
    pushed_ok = False
    if getattr(args, "push", False) and needs_push:
        dirty_block = [item["path"] for item in needs_push if item["dirty"]]
        no_remote = [item["path"] for item in needs_push if not item["remote"] or item["branch"] == "HEAD"]
        pushable = [
            item
            for item in needs_push
            if not item["dirty"] and item["remote"] and item["branch"] != "HEAD"
        ]
        if dirty_block:
            print("skip dirty checkouts until they are committed:")
            for path in dirty_block:
                print(f"  - {path}")
        if no_remote:
            print("skip checkouts with no network remote/branch:")
            for path in no_remote:
                print(f"  - {path}")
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


def resolve_fetch(fetch: str, manifest_url: str = "") -> str:
    if not fetch:
        return ""
    if "://" in fetch or fetch.startswith("git@") or fetch.startswith("ssh:"):
        return fetch.rstrip("/")
    if not manifest_url:
        return fetch
    base = manifest_url.rstrip("/")
    if base.find(":") != base.find("/") - 1:
        joined = re.sub(r"^gopher://", "", urljoin("gopher://" + base, fetch))
    else:
        joined = urljoin(base, fetch)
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


def verify_one_pin(label: str, url: str, rev: str, *, verbose: bool) -> bool:
    rc, out, err = run(["git", "ls-remote", url, rev])
    if rc == 0 and out and (rev in out or not SHA_RE.match(rev)):
        print(f"[OK]       {label} {rev[:12] if SHA_RE.match(rev) else rev}")
        return True
    # GitHub often omits a raw SHA from ls-remote even when a branch contains it.
    if SHA_RE.match(rev):
        import tempfile

        tmp = tempfile.mkdtemp(prefix="bliss-verify-pin-")
        try:
            run(["git", "init", "-q", tmp])
            run(["git", "-C", tmp, "remote", "add", "origin", url])
            frc, _, ferr = run(["git", "-C", tmp, "fetch", "--depth", "1", "origin", rev])
            if frc == 0:
                print(f"[OK]       {label} {rev[:12]}")
                return True
            err = ferr or err
        finally:
            import shutil

            shutil.rmtree(tmp, ignore_errors=True)
    print(f"[UNPUSHED] {label} {rev[:12]}  {url}")
    if verbose and err:
        print(f"           {err.splitlines()[-1][:160]}")
    return False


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

    def one(el: ET.Element) -> tuple[str, str, str]:
        path = el.get("path") or el.get("name") or "?"
        rev = el.get("revision") or ""
        url = project_clone_url(root, el, manifest_url)
        return path, url, rev

    items = [one(el) for el in projects]
    workers = min(args.jobs, max(1, len(items)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(verify_one_pin, path, url, rev, verbose=args.verbose): path
            for path, url, rev in items
            if url and rev
        }
        for fut in as_completed(futs):
            checked += 1
            if not fut.result():
                failed += 1
            if checked % 50 == 0 or checked == len(futs):
                print(f"... verified {checked}/{len(futs)}", file=sys.stderr)

    skipped = len(items) - len([1 for _p, url, rev in items if url and rev])
    if skipped:
        print(f"skipped {skipped} project(s) with no clone URL or revision")
    if failed:
        print(f"summary: {failed} snapshot pin(s) not on remote")
        return 2
    print("summary: all snapshot pins reachable on remotes")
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
    ver.add_argument("--jobs", "-j", type=int, default=8)
    ver.add_argument("--verbose", "-v", action="store_true")
    ver.set_defaults(func=cmd_verify_pins)

    args = ap.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
