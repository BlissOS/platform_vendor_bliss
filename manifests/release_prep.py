#!/usr/bin/env python3
# Copyright (C) 2026 Navotpala Tech (Bliss Co-Labs Inc.)
# SPDX-License-Identifier: Apache-2.0
"""
Retarget living Bliss manifests for a branch-based release.

Uses the latest revisional snapshot plus checkout remotes from the
publish helpers. Living files stay branch-based; SHA pins remain only
in android-x86/snapshots/.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import workspace_revs as wr

LIVING_FILES = (
    "default.xml",
    "android-x86/00-remotes.xml",
    "android-x86/01-remove.xml",
    "android-x86/02-android-x86.xml",
    "android-x86/03-extras.xml",
    "android-x86/04-custom.xml",
    "android-x86/05-modified.xml",
    "android-x86/blissos.xml",
)
SNIPPET_FILES = ("snippets/bliss.xml",)
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{7,39})$")


def is_commit_sha(rev: str) -> bool:
    text = (rev or "").strip()
    if not SHA_RE.match(text):
        return False
    # Date-like revisions such as 20240619 are branch/tag names, not SHAs.
    return len(text) == 40 or bool(re.search(r"[a-f]", text))
OPEN_TAG_RE = re.compile(
    r"<(?P<tag>project|extend-project|remote)\b(?P<attrs>[^>]*?)(?P<end>/?)>",
    re.DOTALL,
)
ATTR_RE = re.compile(r'([:\w.-]+)="([^"]*)"')
BOS_REMOTE = {
    "name": "bos",
    "fetch": "https://github.com/BlissOS",
    "revision": wr.BLISSOS_BRANCH,
}


def die(msg: str, code: int = 1) -> None:
    wr.die(msg, code)


def living_paths(manifests: Path) -> list[Path]:
    return [manifests / rel for rel in LIVING_FILES]


def declared_remotes(manifests: Path) -> dict[str, dict[str, str]]:
    remotes: dict[str, dict[str, str]] = {}
    for rel in ("default.xml", *SNIPPET_FILES, *LIVING_FILES):
        path = manifests / rel
        if not path.is_file():
            continue
        root = wr.parse_xml(path)
        for el in root:
            if el.tag == "remote" and el.get("name"):
                remotes[el.get("name") or ""] = {
                    "name": el.get("name") or "",
                    "fetch": el.get("fetch") or "",
                    "revision": el.get("revision") or "",
                }
    return remotes


def parse_attrs(attr_text: str) -> dict[str, str]:
    return {key: value for key, value in ATTR_RE.findall(attr_text)}


def render_attrs(attrs: dict[str, str], original: str) -> str:
    """Rewrite attributes while keeping the original attribute order."""
    seen: set[str] = set()
    parts: list[str] = []
    for key, _old in ATTR_RE.findall(original):
        if key in attrs:
            parts.append(f'{key}="{attrs[key]}"')
            seen.add(key)
    for key, value in attrs.items():
        if key not in seen:
            parts.append(f'{key}="{value}"')
    prefix = " " if original[:1].isspace() or original == "" else " "
    if original.startswith("\n") or "\n" in original:
        return original
    return prefix + " ".join(parts) if parts else original


def branch_tip_for_sha(checkout: Path, sha: str) -> str:
    if not checkout.is_dir() or not sha:
        return ""
    rc, out = wr.git(
        checkout,
        "for-each-ref",
        "--format=%(objectname) %(refname:short)",
        "refs/heads",
        "refs/remotes",
    )
    if rc != 0:
        return ""
    preferred = (
        wr.BLISSOS_BRANCH,
        f"{wr.BLISSOS_BRANCH}-celadon",
        "main",
        "master",
        "lineage-24.0",
    )
    matches: list[str] = []
    for line in out.splitlines():
        tip, _, ref = line.partition(" ")
        if tip != sha or not ref or ref.endswith("/HEAD") or ref.startswith("m/"):
            continue
        name = wr.strip_ref(ref.split("/", 1)[-1] if ref.startswith(("bos/", "ghub/", "aosp/", "m/")) else ref)
        if "/" in name and name.split("/", 1)[0] in {"bos", "ghub", "aosp", "origin", "bass-core", "BlissRoms"}:
            name = name.split("/", 1)[1]
        if name and name not in matches:
            matches.append(name)
    for candidate in preferred:
        if candidate in matches:
            return candidate
    return matches[0] if matches else ""


def sha_on_ref(checkout: Path, sha: str, ref: str) -> bool:
    if not checkout.is_dir() or not sha or not ref:
        return False
    for candidate in (ref, f"refs/tags/{wr.strip_ref(ref)}", f"aosp/{wr.strip_ref(ref)}"):
        rc, _ = wr.git(checkout, "rev-parse", "--verify", candidate)
        if rc != 0:
            continue
        rc_anc, _ = wr.git(checkout, "merge-base", "--is-ancestor", sha, candidate)
        if rc_anc == 0:
            return True
    return False


def snapshot_branch(snap: dict[str, str], living_rev: str, checkout: Path) -> str:
    dest = wr.strip_ref(snap.get("dest_branch") or snap.get("upstream") or "")
    if dest and dest != "HEAD":
        return dest
    sha = snap.get("revision") or living_rev
    if is_commit_sha(sha or ""):
        found = branch_tip_for_sha(checkout, sha)
        if found:
            return found
    if living_rev and not is_commit_sha(living_rev):
        return wr.strip_ref(living_rev)
    return ""


def blissos_ready(repo: str, branch: str) -> bool:
    if not repo or not branch:
        return False
    return wr.github_repo_exists(wr.BLISSOS_ORG, repo) and wr.github_branch_exists(
        wr.BLISSOS_ORG, repo, branch
    )


def android_generic_ready(repo: str, branch: str) -> bool:
    if not repo or not branch:
        return False
    return wr.github_repo_exists(wr.ANDROID_GENERIC_ORG, repo) and wr.github_branch_exists(
        wr.ANDROID_GENERIC_ORG, repo, branch
    )


def publish_repo_for(snap: dict[str, str]) -> str:
    owner, repo = wr.github_owner_repo(snap.get("clone_url") or "")
    return wr.blissos_publish_repo(snap.get("name") or "", owner, repo)


def living_already_published(living: dict[str, str], path: str = "") -> bool:
    remote = living.get("remote") or ""
    name = living.get("name") or ""
    revision = wr.strip_ref(living.get("revision") or "")
    ag_repo = wr.android_generic_publish_repo(path or living.get("path") or "", name)
    if ag_repo:
        return remote in {wr.ANDROID_GENERIC_REMOTE_NAME, "ag", "ag-github"} and revision in (
            "",
            wr.ANDROID_GENERIC_BRANCH,
            f"{wr.ANDROID_GENERIC_BRANCH}-celadon",
        )
    if remote == "bos" and revision in ("", wr.BLISSOS_BRANCH, f"{wr.BLISSOS_BRANCH}-celadon"):
        return True
    parts = [part for part in name.split("/") if part]
    owner = parts[0] if len(parts) >= 2 else ""
    if owner and wr.is_writable_org(owner) and revision in (
        wr.BLISSOS_BRANCH,
        f"{wr.BLISSOS_BRANCH}-celadon",
    ):
        return True
    return False


def needs_retarget(snap: dict[str, str], living: dict[str, str] | str = "") -> bool:
    if isinstance(living, str):
        living = {"remote": living}
    if living_already_published(living, snap.get("path") or living.get("path") or ""):
        return False
    living_remote = living.get("remote") or ""
    remote = living_remote or snap.get("remote") or ""
    url = snap.get("clone_url") or ""
    if wr.is_readonly_remote(remote, url) or wr.is_readonly_remote(snap.get("remote") or "", url):
        return True
    owner, _repo = wr.github_owner_repo(url)
    if owner and not wr.is_writable_org(owner):
        return True
    return remote in wr.READONLY_REMOTE_NAMES


def desired_project(
    *,
    path: str,
    living: dict[str, str],
    snap: dict[str, str],
    remotes: dict[str, dict[str, str]],
    workspace: Path,
) -> dict[str, Any]:
    checkout = workspace / path if path else Path()
    living_remote = living.get("remote") or snap.get("remote") or ""
    living_rev = living.get("revision") or ""
    living_name = living.get("name") or snap.get("name") or ""
    branch = snapshot_branch(snap, living_rev, checkout)
    remote_default = wr.strip_ref((remotes.get(living_remote) or {}).get("revision") or "")
    sha = snap.get("revision") or living_rev
    if remote_default and is_commit_sha(sha or "") and sha_on_ref(checkout, sha, remote_default):
        # Prefer the remote's declared default tag/branch over a coincidental
        # local tracking name such as m/xylobium-x86.
        if not branch or branch == wr.BLISSOS_BRANCH or is_commit_sha(branch):
            branch = remote_default
    plan = {
        "path": path,
        "name": living_name,
        "remote": living_remote,
        "revision": living_rev,
        "action": "keep",
        "reason": "",
    }
    if living_already_published(living, path) and not is_commit_sha(living_rev):
        return plan
    ag_repo = wr.android_generic_publish_repo(path, living_name or snap.get("name") or "")
    if ag_repo:
        dest = wr.ANDROID_GENERIC_BRANCH
        if path.endswith("_celadon") or (snap.get("dest_branch") or "").endswith("celadon"):
            dest = f"{wr.ANDROID_GENERIC_BRANCH}-celadon"
        if android_generic_ready(ag_repo, dest):
            plan.update(
                {
                    "name": ag_repo,
                    "remote": wr.ANDROID_GENERIC_REMOTE_NAME,
                    "revision": dest,
                    "action": "retarget",
                    "reason": f"android-generic/{ag_repo} {dest}",
                }
            )
            return plan
        plan["action"] = "skip-retarget"
        plan["reason"] = f"android-generic/{ag_repo} {dest} missing"
        return plan
    retarget = needs_retarget(snap, living)
    if retarget:
        repo = publish_repo_for(snap)
        dest = wr.BLISSOS_BRANCH
        if path.endswith("_celadon") or (snap.get("dest_branch") or "").endswith("celadon"):
            dest = f"{wr.BLISSOS_BRANCH}-celadon"
        if blissos_ready(repo, dest):
            plan.update(
                {
                    "name": repo,
                    "remote": "bos",
                    "revision": dest,
                    "action": "retarget",
                    "reason": f"BlissOS/{repo} {dest}",
                }
            )
            return plan
        plan["action"] = "skip-retarget"
        plan["reason"] = f"BlissOS/{repo} {dest} missing"
    if living_rev and is_commit_sha(living_rev):
        if branch and not is_commit_sha(branch):
            plan["revision"] = branch
            plan["action"] = "branch"
            plan["reason"] = f"SHA {living_rev[:12]} -> {branch}"
        else:
            plan["action"] = "keep-sha"
            plan["reason"] = f"no branch for SHA {living_rev[:12]}"
    elif not living_rev and branch and not is_commit_sha(branch) and retarget:
        plan["revision"] = branch
    return plan


def collect_living_projects(manifests: Path) -> dict[str, dict[str, str]]:
    projects: dict[str, dict[str, str]] = {}
    # Later includes override earlier ones, matching default.xml.
    for rel in ("default.xml", *SNIPPET_FILES, *[item for item in LIVING_FILES if item != "default.xml"]):
        path = manifests / rel
        if not path.is_file():
            continue
        root = wr.parse_xml(path)
        for el in root:
            if el.tag not in ("project", "extend-project"):
                continue
            key = el.get("path") or el.get("name") or ""
            if not key:
                continue
            projects[key] = {
                "file": rel,
                "tag": el.tag,
                "path": el.get("path") or "",
                "name": el.get("name") or "",
                "remote": el.get("remote") or "",
                "revision": el.get("revision") or "",
            }
    return projects


def existing_extends(manifests: Path) -> set[str]:
    path = manifests / "android-x86" / "blissos.xml"
    names: set[str] = set()
    if not path.is_file():
        return names
    root = wr.parse_xml(path)
    for el in root:
        if el.tag == "extend-project" and el.get("name"):
            names.add(el.get("name") or "")
    return names


def blissos_replaced_paths(manifests: Path) -> set[str]:
    path = manifests / "android-x86" / "blissos.xml"
    found: set[str] = set()
    if not path.is_file():
        return found
    root = wr.parse_xml(path)
    for el in root:
        if el.tag == "project" and el.get("path"):
            found.add(el.get("path") or "")
    return found


def build_plan(workspace: Path, snapshot: Path) -> dict[str, Any]:
    manifests = workspace / ".repo" / "manifests"
    if not manifests.is_dir():
        die(f"manifests checkout missing: {manifests}")
    snaps = wr.load_static_projects(snapshot)
    living = collect_living_projects(manifests)
    remotes = declared_remotes(manifests)
    extends = existing_extends(manifests)
    replaced_paths = blissos_replaced_paths(manifests)
    updates: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    paths = sorted(set(snaps) | set(living))
    jobs = min(16, max(1, len(paths)))

    def one(path: str) -> dict[str, Any] | None:
        snap = snaps.get(path) or {}
        live = living.get(path) or living.get(snap.get("name") or "") or {}
        if not snap and not live:
            return None
        if not live and path not in snaps:
            return None
        # Snippet-only BlissRoms projects are retargeted with extend-project.
        target_file = live.get("file") or ""
        plan = desired_project(
            path=snap.get("path") or live.get("path") or path,
            living=live or {"name": snap.get("name") or "", "remote": snap.get("remote") or "", "revision": ""},
            snap=snap or {"name": live.get("name") or "", "remote": live.get("remote") or "", "clone_url": ""},
            remotes=remotes,
            workspace=workspace,
        )
        plan["file"] = target_file
        plan["tag"] = live.get("tag") or "project"
        plan["snippet"] = target_file in SNIPPET_FILES
        # Skip a no-op rewrite when the living file already matches the plan.
        if (
            plan.get("action") not in ("keep", "keep-sha", "skip-retarget")
            and live
            and (plan.get("remote") or live.get("remote") or "") == (live.get("remote") or "")
            and (plan.get("revision") or live.get("revision") or "") == (live.get("revision") or "")
            and (plan.get("name") or live.get("name") or "") == (live.get("name") or "")
        ):
            plan["action"] = "keep"
            plan["reason"] = ""
        return plan

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futs = [pool.submit(one, path) for path in paths]
        for fut in as_completed(futs):
            item = fut.result()
            if not item:
                continue
            if item["action"] in ("keep",) and not item.get("reason"):
                continue
            if item["action"] in ("keep-sha", "skip-retarget"):
                skipped.append(item)
                continue
            if item["snippet"] and item["action"] != "retarget":
                continue
            if item["snippet"] and (item.get("path") or "") in replaced_paths:
                continue
            if item["snippet"] and item["name"] in extends and item["action"] == "retarget":
                # Already retargeted in blissos.xml.
                continue
            if item["snippet"] and item["action"] == "retarget":
                item["file"] = "android-x86/blissos.xml"
                item["tag"] = "extend-project"
                item["add_extend"] = True
            if item["action"] != "keep":
                updates.append(item)

    remotes_file = manifests / "android-x86" / "00-remotes.xml"
    missing_remote = True
    if remotes_file.is_file():
        missing_remote = 'name="bos"' not in remotes_file.read_text(encoding="utf-8")
    return {
        "snapshot": snapshot,
        "updates": sorted(updates, key=lambda item: (item.get("file") or "", item.get("path") or item.get("name") or "")),
        "skipped": skipped,
        "missing_bos_remote": missing_remote,
    }


def apply_project_update(text: str, item: dict[str, Any]) -> str:
    path = item.get("path") or ""
    name = item.get("name") or ""
    tag = item.get("tag") or "project"

    def repl(match: re.Match[str]) -> str:
        if match.group("tag") != tag:
            return match.group(0)
        attrs = parse_attrs(match.group("attrs"))
        if path and attrs.get("path") != path and not (tag == "extend-project" and attrs.get("name") == name):
            if attrs.get("name") != name:
                return match.group(0)
        if tag == "extend-project" and attrs.get("name") not in {name, item.get("old_name") or name}:
            if path and attrs.get("path") != path:
                return match.group(0)
        if path and attrs.get("path") and attrs.get("path") != path:
            return match.group(0)
        if not path and attrs.get("name") != name:
            return match.group(0)
        if item.get("remote"):
            attrs["remote"] = item["remote"]
        if item.get("revision"):
            attrs["revision"] = item["revision"]
        if item.get("name") and tag == "project":
            attrs["name"] = item["name"]
        new_attrs = render_attrs(attrs, match.group("attrs"))
        end = match.group("end") or ""
        spacer = " " if end and not new_attrs.endswith(" ") else ""
        return f"<{tag}{new_attrs}{spacer}{end}>"

    return OPEN_TAG_RE.sub(repl, text)


def ensure_bos_remote(text: str) -> str:
    if re.search(r'<remote\b[^>]*\bname="bos"', text):
        return text
    block = (
        '  <remote name="bos"\n'
        '          fetch="https://github.com/BlissOS"\n'
        f'          revision="{wr.BLISSOS_BRANCH}" />\n'
    )
    if "</manifest>" not in text:
        return text + "\n" + block
    return text.replace("</manifest>", block + "\n</manifest>", 1)


def add_extend_project(text: str, item: dict[str, Any]) -> str:
    name = item.get("name") or ""
    if not name or re.search(rf'<extend-project\b[^>]*\bname="{re.escape(name)}"', text):
        return apply_project_update(text, item)
    line = (
        f'  <extend-project name="{name}" remote="{item.get("remote") or "bos"}" '
        f'revision="{item.get("revision") or wr.BLISSOS_BRANCH}" />\n'
    )
    if "<!-- Release prep: BlissOS branch retarget. -->" in text:
        return text.replace("</manifest>", line + "</manifest>", 1)
    return text.replace(
        "</manifest>",
        "\n  <!-- Release prep: BlissOS branch retarget. -->\n" + line + "</manifest>",
        1,
    )


def apply_plan(workspace: Path, plan: dict[str, Any], *, dry_run: bool) -> list[str]:
    manifests = workspace / ".repo" / "manifests"
    changed: list[str] = []
    files: dict[str, str] = {}
    for rel in LIVING_FILES:
        path = manifests / rel
        if path.is_file():
            files[rel] = path.read_text(encoding="utf-8")

    if plan.get("missing_bos_remote"):
        rel = "android-x86/00-remotes.xml"
        files[rel] = ensure_bos_remote(files[rel])
        print(f"[REMOTE] add bos to {rel}")

    for item in plan["updates"]:
        rel = item.get("file") or ""
        if rel not in files:
            continue
        before = files[rel]
        if item.get("add_extend"):
            files[rel] = add_extend_project(files[rel], item)
        else:
            files[rel] = apply_project_update(files[rel], item)
        label = item.get("path") or item.get("name")
        print(f"[{item['action'].upper()}] {label}  {item.get('reason')}")
        if files[rel] != before and rel not in changed:
            changed.append(rel)

    if plan.get("missing_bos_remote") and "android-x86/00-remotes.xml" not in changed:
        if files["android-x86/00-remotes.xml"] != (manifests / "android-x86/00-remotes.xml").read_text(encoding="utf-8"):
            changed.append("android-x86/00-remotes.xml")

    for item in plan["skipped"]:
        label = "KEEP-SHA" if item.get("action") == "keep-sha" else "SKIP"
        print(f"[{label}] {item.get('path') or item.get('name')}  {item.get('reason')}")

    if dry_run:
        print("summary: dry-run only; living manifests unchanged")
        return changed

    for rel in changed:
        (manifests / rel).write_text(files[rel], encoding="utf-8")
        print(f"wrote {manifests / rel}")
    print(f"summary: updated {len(changed)} living manifest file(s)")
    return changed


def cmd_release_prep(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve()
    snapshot = Path(args.snapshot).resolve() if args.snapshot else wr.latest_static_manifest(workspace)
    if snapshot is None or not snapshot.is_file():
        die("no static snapshot found; run manifests/update-snapshot.sh first")
    print(f"=== release prep from {snapshot}")
    plan = build_plan(workspace, snapshot)
    print(f"planned updates: {len(plan['updates'])}")
    apply_plan(workspace, plan, dry_run=bool(args.dry_run))
    return 0


def main() -> int:
    vendor_default = Path(__file__).resolve().parents[1]
    workspace_default = wr.default_workspace(vendor_default)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--vendor", default=str(vendor_default))
    ap.add_argument("--workspace", default=str(workspace_default))
    ap.add_argument("--snapshot", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    return cmd_release_prep(args)


if __name__ == "__main__":
    raise SystemExit(main())
