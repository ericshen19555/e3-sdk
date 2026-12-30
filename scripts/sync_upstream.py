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
from collections.abc import Mapping
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "scripts" / "upstream_manifest.json"
DEFAULT_ENV_PATH = ROOT / ".env.local"
GITHUB_API_BASE = "https://api.github.com"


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


def load_dotenv_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def load_runtime_env(dotenv_path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    env = load_dotenv_file(dotenv_path)
    env.update(os.environ)
    return env


def resolve_upstream_repo(
    manifest: dict[str, Any],
    cli_override: str | None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    source = env if env is not None else os.environ
    raw = (
        cli_override
        or source.get("EM3_REPO")
        or manifest.get("upstream_repo")
        or ""
    ).strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def resolve_github_token(env: Mapping[str, str] | None = None) -> str | None:
    source = env if env is not None else os.environ
    token = (source.get("GITHUB_TOKEN") or source.get("GH_TOKEN") or "").strip()
    return token or None


def parse_github_repo(upstream_url: str) -> tuple[str, str] | None:
    parsed = urllib.parse.urlparse(upstream_url.strip())
    if parsed.netloc.lower() not in ("github.com", "www.github.com"):
        return None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    return owner, repo


def _github_request(
    url: str,
    *,
    token: str | None,
    accept: str = "application/vnd.github+json",
    timeout: float = 15.0,
) -> bytes:
    headers = {
        "Accept": accept,
        "User-Agent": "e3-sdk-sync-upstream",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _format_github_http_error(err: urllib.error.HTTPError, *, strict: bool) -> int:
    try:
        body = err.read().decode("utf-8", errors="replace")
    except Exception:
        body = ""
    headers = err.headers
    remaining = headers.get("X-RateLimit-Remaining") if headers is not None else None
    is_rate_limit = err.code in (403, 429) and (
        remaining == "0" or "rate limit" in body.lower()
    )
    if is_rate_limit:
        print(
            "[sync-upstream] warning: GitHub API rate limit exceeded. "
            "Set GITHUB_TOKEN (or GH_TOKEN) in your environment or .env.local "
            "to raise the limit to 5,000 req/hr, or set EM3_REPO to a local clone.",
            file=sys.stderr,
        )
        return 1 if strict else 0
    if err.code == 401:
        print(
            "[sync-upstream] error: GitHub API authentication failed (HTTP 401). "
            "Check GITHUB_TOKEN / GH_TOKEN.",
            file=sys.stderr,
        )
        return 1
    if err.code in (404, 422):
        print(
            f"[sync-upstream] error: GitHub API returned HTTP {err.code} "
            "(repository or pinned_commit not found).",
            file=sys.stderr,
        )
        return 1
    print(
        f"[sync-upstream] warning: GitHub API request failed (HTTP {err.code}).",
        file=sys.stderr,
    )
    return 1 if strict else 0


def _collect_whitelist_paths(manifest: dict[str, Any]) -> tuple[list[str], set[str]]:
    all_paths: list[str] = []
    data_paths: set[str] = set()
    for entry in manifest.get("data_files", []):
        all_paths.append(entry["upstream"])
        data_paths.add(entry["upstream"])
    for entry in manifest.get("adapted_files", []):
        all_paths.append(entry["upstream"])
    return all_paths, data_paths


def check_upstream_github(
    manifest: dict[str, Any],
    *,
    token: str | None = None,
    show_diff: bool = False,
    strict: bool = False,
) -> int:
    parsed = parse_github_repo(manifest.get("upstream_url", ""))
    if parsed is None:
        print(
            "[sync-upstream] error: upstream_url is not a valid GitHub repository URL.",
            file=sys.stderr,
        )
        return 1
    owner, repo_name = parsed
    pinned = manifest["pinned_commit"]
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo_name}/compare/{pinned}...HEAD"
    try:
        payload = _github_request(url, token=token)
    except urllib.error.HTTPError as err:
        return _format_github_http_error(err, strict=strict)
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        print(
            f"[sync-upstream] warning: unable to reach GitHub API ({err}).",
            file=sys.stderr,
        )
        return 1 if strict else 0

    data = json.loads(payload.decode("utf-8"))
    status = data.get("status", "")
    commits = data.get("commits", [])
    head = (
        commits[-1]["sha"]
        if commits
        else data.get("base_commit", {}).get("sha", pinned)
    )
    if status == "identical" or head == pinned:
        print(f"[sync-upstream] up to date with EM3 @ {pinned[:7]} (via GitHub API)")
        return 0

    all_paths, data_paths = _collect_whitelist_paths(manifest)
    files_by_name = {
        f["filename"]: f for f in data.get("files", []) if "filename" in f
    }
    changed_data: list[str] = []
    changed_adapted: list[str] = []
    for rel in all_paths:
        if rel in files_by_name:
            if rel in data_paths:
                changed_data.append(rel)
            else:
                changed_adapted.append(rel)

    if not changed_data and not changed_adapted:
        print(
            f"[sync-upstream] EM3 moved {pinned[:7]} -> {head[:7]}, "
            "but no tracked whitelist files changed. (via GitHub API)"
        )
        return 0

    tracked_set = set(all_paths)
    commit_lines: list[str] = []
    for c in commits:
        sha = str(c.get("sha", ""))[:7]
        msg = str(c.get("commit", {}).get("message", "")).splitlines()
        summary = msg[0] if msg else ""
        # GitHub compare response commits do not list per-commit files, so show all
        # commits only when the response didn't include per-commit file metadata.
        c_files = c.get("files")
        if c_files is None or any(f.get("filename") in tracked_set for f in c_files):
            commit_lines.append(f"{sha} {summary}".strip())

    print(f"[sync-upstream] EM3 updates detected ({pinned[:7]} -> {head[:7]}) (via GitHub API):")
    if commit_lines:
        print("  Commits touching whitelist:")
        for line in commit_lines:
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
            patch = files_by_name[rel].get("patch")
            print(f"\n--- DIFF: {rel} ---")
            print(patch.rstrip() if patch else "(patch omitted by GitHub API)")

    return 1 if strict else 0


def update_pin_github(
    manifest: dict[str, Any],
    manifest_path: Path = MANIFEST_PATH,
    *,
    token: str | None = None,
) -> int:
    parsed = parse_github_repo(manifest.get("upstream_url", ""))
    if parsed is None:
        print(
            "[sync-upstream] error: upstream_url is not a valid GitHub repository URL.",
            file=sys.stderr,
        )
        return 1
    owner, repo_name = parsed
    head_url = f"{GITHUB_API_BASE}/repos/{owner}/{repo_name}/commits/HEAD"
    try:
        head_data = json.loads(_github_request(head_url, token=token).decode("utf-8"))
        head = str(head_data["sha"])
        new_hashes: dict[str, str] = {}
        for entry in manifest.get("data_files", []):
            rel = entry["upstream"]
            quoted = urllib.parse.quote(rel)
            content_url = (
                f"{GITHUB_API_BASE}/repos/{owner}/{repo_name}/contents/{quoted}?ref={head}"
            )
            raw_bytes = _github_request(
                content_url,
                token=token,
                accept="application/vnd.github.raw+json",
            )
            new_hashes[rel] = hashlib.sha256(raw_bytes).hexdigest()
    except urllib.error.HTTPError as err:
        return _format_github_http_error(err, strict=True)
    except (urllib.error.URLError, TimeoutError, OSError, KeyError, json.JSONDecodeError) as err:
        print(f"[sync-upstream] error: GitHub API update-pin failed ({err}).", file=sys.stderr)
        return 1

    manifest["pinned_commit"] = head
    for entry in manifest.get("data_files", []):
        if entry["upstream"] in new_hashes:
            entry["sha256"] = new_hashes[entry["upstream"]]
    save_manifest(manifest, manifest_path)
    print(f"[sync-upstream] updated pin to EM3 @ {head[:7]} (via GitHub API)")
    return 0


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
    parser.add_argument(
        "--remote",
        action="store_true",
        help="Force GitHub API check instead of using a local EM3 clone",
    )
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
    env = load_runtime_env()
    token = resolve_github_token(env)

    if args.remote:
        if args.update_pin:
            return update_pin_github(manifest, args.manifest, token=token)
        return check_upstream_github(manifest, token=token, show_diff=args.diff, strict=args.strict)

    repo = resolve_upstream_repo(manifest, args.upstream, env)
    if args.upstream is not None:
        assert repo is not None
        if args.update_pin:
            return update_pin(manifest, repo, args.manifest)
        return check_upstream(manifest, repo, show_diff=args.diff, strict=args.strict)

    if repo is not None and (repo / ".git").exists():
        if args.update_pin:
            return update_pin(manifest, repo, args.manifest)
        return check_upstream(manifest, repo, show_diff=args.diff, strict=args.strict)

    if repo is not None:
        print(
            f"[sync-upstream] note: local EM3_REPO not found at {repo}; "
            "falling back to GitHub API",
            file=sys.stderr,
        )
    if args.update_pin:
        return update_pin_github(manifest, args.manifest, token=token)
    return check_upstream_github(manifest, token=token, show_diff=args.diff, strict=args.strict)


if __name__ == "__main__":
    raise SystemExit(main())
