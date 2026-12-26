#!/usr/bin/env python3
# Copyright (c) 2026 e3-sdk Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Monitor EM3 upstream whitelist diffs and track zero-dependency data file hashes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "scripts" / "upstream_manifest.json"


def load_manifest(path: Path = MANIFEST_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def save_manifest(manifest: dict[str, Any], path: Path = MANIFEST_PATH) -> None:
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def resolve_upstream_repo(manifest: dict[str, Any], cli_override: str | None) -> Path:
    raw = cli_override or os.environ.get("EM3_REPO") or manifest.get("upstream_repo", "")
    return Path(raw).expanduser().resolve()


def check_upstream(
    manifest: dict[str, Any],
    repo: Path,
    *,
    show_diff: bool = False,
    strict: bool = False,
) -> int:
    if not (repo / ".git").exists():
        print(f"[sync-upstream] skipped: upstream repo not found at {repo}")
        return 0

    pinned = manifest["pinned_commit"]
    head_proc = run_git(repo, "rev-parse", "HEAD")
    if head_proc.returncode != 0:
        print(f"[sync-upstream] warning: unable to read HEAD in {repo}", file=sys.stderr)
        return 1 if strict else 0
    head = head_proc.stdout.strip()

    if head == pinned:
        print(f"[sync-upstream] up to date with EM3 @ {pinned[:7]}")
        return 0

    all_paths: list[str] = []
    data_paths: set[str] = set()
    for entry in manifest.get("data_files", []):
        all_paths.append(entry["upstream"])
        data_paths.add(entry["upstream"])
    for entry in manifest.get("adapted_files", []):
        all_paths.append(entry["upstream"])

    changed_data: list[str] = []
    changed_adapted: list[str] = []

    for rel in all_paths:
        diff_stat = run_git(repo, "diff", "--quiet", pinned, head, "--", rel)
        if diff_stat.returncode == 1:
            if rel in data_paths:
                changed_data.append(rel)
            else:
                changed_adapted.append(rel)
        elif diff_stat.returncode != 0:
            detail = diff_stat.stderr.strip() or f"exit {diff_stat.returncode}"
            print(
                f"[sync-upstream] error: git diff failed for {rel}: {detail}",
                file=sys.stderr,
            )
            return 1

    log_proc = run_git(repo, "log", "--oneline", f"{pinned}..{head}", "--", *all_paths)
    if log_proc.returncode != 0:
        detail = log_proc.stderr.strip() or f"exit {log_proc.returncode}"
        print(f"[sync-upstream] error: git log failed: {detail}", file=sys.stderr)
        return 1
    commits = [line for line in log_proc.stdout.splitlines() if line.strip()]

    if not changed_data and not changed_adapted:
        print(
            f"[sync-upstream] EM3 moved {pinned[:7]} -> {head[:7]}, "
            "but no tracked whitelist files changed."
        )
        return 0

    print(f"[sync-upstream] EM3 updates detected ({pinned[:7]} -> {head[:7]}):")
    if commits:
        print("  Commits touching whitelist:")
        for line in commits:
            print(f"    - {line}")
    if changed_data:
        print("  Zero-dep data files changed (review & sync, then --update-pin):")
        for rel in changed_data:
            print(f"    * {rel}")
    if changed_adapted:
        print("  Adapted files changed (translate diff into Python modules + sibling .md):")
        for rel in changed_adapted:
            print(f"    * {rel}")

    if show_diff:
        for rel in [*changed_data, *changed_adapted]:
            diff_proc = run_git(repo, "diff", f"{pinned}..{head}", "--", rel)
            if diff_proc.stdout.strip():
                print(f"\n--- DIFF: {rel} ---")
                print(diff_proc.stdout.rstrip())

    return 1 if strict else 0


def update_pin(manifest: dict[str, Any], repo: Path, manifest_path: Path = MANIFEST_PATH) -> int:
    if not (repo / ".git").exists():
        print(f"[sync-upstream] error: upstream repo not found at {repo}", file=sys.stderr)
        return 1
    head_proc = run_git(repo, "rev-parse", "HEAD")
    if head_proc.returncode != 0:
        print(f"[sync-upstream] error: failed to read HEAD in {repo}", file=sys.stderr)
        return 1
    head = head_proc.stdout.strip()
    manifest["pinned_commit"] = head
    for entry in manifest.get("data_files", []):
        fpath = repo / entry["upstream"]
        if fpath.is_file():
            entry["sha256"] = sha256_file(fpath)
    save_manifest(manifest, manifest_path)
    print(f"[sync-upstream] updated pin to EM3 @ {head[:7]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", help="Path to local EM3 clone (overrides EM3_REPO env)")
    parser.add_argument("--manifest", type=Path, default=MANIFEST_PATH, help="Manifest JSON path")
    parser.add_argument("--check", action="store_true", help="Check for upstream whitelist changes")
    parser.add_argument("--diff", action="store_true", help="Print diffs for changed whitelist files")
    parser.add_argument("--strict", action="store_true", help="Exit 1 when upstream changes are pending")
    parser.add_argument(
        "--update-pin",
        action="store_true",
        help="Update pinned_commit and data_files SHA-256 hashes to upstream HEAD",
    )
    args = parser.parse_args(argv)

    manifest = load_manifest(args.manifest)
    repo = resolve_upstream_repo(manifest, args.upstream)

    if args.update_pin:
        return update_pin(manifest, repo, args.manifest)
    return check_upstream(manifest, repo, show_diff=args.diff, strict=args.strict)


if __name__ == "__main__":
    raise SystemExit(main())
