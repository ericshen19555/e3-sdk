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

"""Explicit ``e3 update`` command and non-blocking Git Smart HTTP update check."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import requests

from e3_sdk._cli_prompt import is_no_input
from e3_sdk._cli_ui import render_json_pretty, render_message
from e3_sdk.core.errors import E3Error

DEFAULT_REPO_URL = "https://github.com/ericshen19555/e3-sdk.git"
CHECK_TTL_SECONDS = 24 * 60 * 60
ERROR_BACKOFF_SECONDS = 3 * 60 * 60
DEFAULT_TIMEOUT_SECONDS = 2.5

_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})
_SUPPRESSED_COMMANDS = frozenset({"completion", "schedule", "update"})
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$|^[0-9a-fA-F]{64}$")

InstallKind = Literal["git", "editable", "other"]


@dataclass(frozen=True)
class InstallInfo:
    """Metadata describing how ``e3-sdk`` is installed in the current environment."""

    version: str
    install_kind: InstallKind
    repo_url: str | None = None
    commit_id: str | None = None
    requested_revision: str | None = None


@dataclass(frozen=True)
class UpdateStatus:
    """Result of comparing the installed commit against a remote Git ref."""

    update_available: bool
    local_commit: str
    remote_commit: str
    ref: str
    repo_url: str
    checked_at: float
    from_cache: bool = False


def default_update_cache_path() -> Path:
    """Return the standalone update-check cache path respecting ``XDG_CACHE_HOME``."""
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "e3-sdk" / "update-check.json"


def _is_sha(value: str | None) -> bool:
    return bool(value and _SHA_RE.fullmatch(value.strip()))


def _normalize_git_http_url(repo_url: str) -> str:
    url = repo_url.strip()
    if url.startswith("git+"):
        url = url[4:]
    url = url.rstrip("/")
    if url.startswith(("https://", "http://")) and not url.endswith(".git"):
        url = f"{url}.git"
    return url


def detect_install_info(dist_name: str = "e3-sdk") -> InstallInfo:
    """Inspect PEP 610 ``direct_url.json`` to determine how ``e3-sdk`` was installed."""
    try:
        dist = importlib.metadata.distribution(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return InstallInfo(version="unknown", install_kind="other")

    version = str(getattr(dist, "version", "unknown") or "unknown")
    raw = dist.read_text("direct_url.json")
    if not raw:
        return InstallInfo(version=version, install_kind="other")
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return InstallInfo(version=version, install_kind="other")
    if not isinstance(data, dict):
        return InstallInfo(version=version, install_kind="other")

    url = data.get("url")
    url_str = str(url).strip() if isinstance(url, str) and url.strip() else None
    dir_info = data.get("dir_info")
    if (isinstance(dir_info, dict) and dir_info.get("editable")) or (
        url_str is not None and url_str.startswith("file://")
    ):
        return InstallInfo(version=version, install_kind="editable", repo_url=url_str)

    vcs_info = data.get("vcs_info")
    if isinstance(vcs_info, dict) and str(vcs_info.get("vcs") or "").lower() == "git":
        commit_id = vcs_info.get("commit_id")
        requested_rev = vcs_info.get("requested_revision")
        return InstallInfo(
            version=version,
            install_kind="git",
            repo_url=url_str,
            commit_id=str(commit_id).strip() if isinstance(commit_id, str) and commit_id.strip() else None,
            requested_revision=(
                str(requested_rev).strip()
                if isinstance(requested_rev, str) and requested_rev.strip()
                else None
            ),
        )

    return InstallInfo(version=version, install_kind="other", repo_url=url_str)


def parse_pkt_line_refs(payload: bytes) -> dict[str, str]:
    """Parse Git Smart HTTP ``git-upload-pack`` pkt-line ref advertisement."""
    refs: dict[str, str] = {}
    pos = 0
    total = len(payload)
    while pos + 4 <= total:
        len_hex = payload[pos : pos + 4]
        try:
            length = int(len_hex.decode("ascii"), 16)
        except (UnicodeDecodeError, ValueError):
            break
        pos += 4
        if length == 0:
            # Flush packet (0000) separates header and ref list.
            continue
        if length < 4:
            break
        data_len = length - 4
        if pos + data_len > total:
            break
        frame = payload[pos : pos + data_len]
        pos += data_len

        if frame.startswith(b"# service="):
            continue
        # Discard server capabilities after the first NUL byte.
        line = frame.split(b"\x00", 1)[0].rstrip(b"\r\n")
        if not line:
            continue
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            continue
        parts = text.split(None, 1)
        if len(parts) != 2:
            continue
        sha, refname = parts[0].strip(), parts[1].strip()
        if _is_sha(sha) and refname:
            refs[refname] = sha.lower()
    return refs


def fetch_remote_refs(
    repo_url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> dict[str, str]:
    """Discover remote Git refs using Smart HTTP (avoids GitHub REST API rate limits)."""
    normalized = _normalize_git_http_url(repo_url)
    endpoint = f"{normalized}/info/refs?service=git-upload-pack"
    headers = {
        "Accept": "application/x-git-upload-pack-advertisement",
        "User-Agent": "e3-sdk",
    }
    requester = session if session is not None else requests
    resp = requester.get(endpoint, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return parse_pkt_line_refs(resp.content)


def resolve_target_ref(
    refs: Mapping[str, str],
    requested_revision: str | None,
) -> tuple[str, str] | None:
    """Resolve the remote ``(refname, sha)`` corresponding to an installed revision."""
    if not requested_revision or not requested_revision.strip():
        sha = refs.get("HEAD")
        return ("HEAD", sha) if sha else None

    rev = requested_revision.strip()
    if _is_sha(rev):
        # Pinned commit installs are intentionally fixed; do not nag.
        return None

    candidates: list[str]
    if rev.startswith("refs/"):
        candidates = [rev]
    else:
        candidates = [
            f"refs/heads/{rev}",
            f"refs/tags/{rev}^{{}}",
            f"refs/tags/{rev}",
        ]
    for name in candidates:
        sha = refs.get(name)
        if sha:
            return (name, sha)
    return None


def read_update_cache(path: Path | None = None) -> dict[str, Any] | None:
    """Read cached update-check metadata from disk, returning ``None`` if absent or invalid."""
    target = path if path is not None else default_update_cache_path()
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def write_update_cache(data: Mapping[str, Any], path: Path | None = None) -> None:
    """Atomically write update-check metadata to disk with private permissions."""
    target = path if path is not None else default_update_cache_path()
    tmp_path: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent),
            prefix=".update-check-",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        payload = json.dumps(dict(data), ensure_ascii=False, indent=2)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def clear_update_cache(path: Path | None = None) -> None:
    """Remove the local update-check cache file if it exists."""
    target = path if path is not None else default_update_cache_path()
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass


def get_cached_update_status(
    info: InstallInfo,
    *,
    cache_path: Path | None = None,
    now: float | None = None,
) -> tuple[UpdateStatus | None, bool]:
    """Return ``(cached_status, is_fresh)`` for *info*, invalidating on local commit changes."""
    if info.install_kind != "git" or not info.commit_id or not info.repo_url:
        return (None, False)
    data = read_update_cache(cache_path)
    if data is None:
        return (None, False)

    norm_repo = _normalize_git_http_url(info.repo_url)
    cached_repo = data.get("repo_url")
    cached_local = data.get("local_commit")
    if (
        not isinstance(cached_repo, str)
        or _normalize_git_http_url(cached_repo) != norm_repo
        or not isinstance(cached_local, str)
        or cached_local.lower() != info.commit_id.lower()
    ):
        return (None, False)

    try:
        checked_at = float(data.get("checked_at", 0.0))
    except (TypeError, ValueError):
        return (None, False)

    current = time.time() if now is None else now
    age = current - checked_at
    if age < 0:
        return (None, False)

    ok = bool(data.get("ok"))
    if not ok:
        is_fresh = age < ERROR_BACKOFF_SECONDS
        return (None, is_fresh)

    remote_commit = data.get("remote_commit")
    ref = data.get("ref")
    if not isinstance(remote_commit, str) or not isinstance(ref, str):
        return (None, False)

    is_fresh = age < CHECK_TTL_SECONDS
    status = UpdateStatus(
        update_available=bool(remote_commit.lower() != info.commit_id.lower()),
        local_commit=info.commit_id.lower(),
        remote_commit=remote_commit.lower(),
        ref=ref,
        repo_url=norm_repo,
        checked_at=checked_at,
        from_cache=True,
    )
    return (status, is_fresh)


def check_for_update(
    *,
    install_info: InstallInfo | None = None,
    cache_path: Path | None = None,
    force: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
    raise_on_error: bool = False,
) -> UpdateStatus | None:
    """Check whether a newer commit is available on the installed remote Git ref."""
    info = install_info if install_info is not None else detect_install_info()
    if info.install_kind != "git" or not info.commit_id or not info.repo_url:
        return None

    norm_repo = _normalize_git_http_url(info.repo_url)
    local_commit = info.commit_id.lower()

    if not force:
        cached, is_fresh = get_cached_update_status(info, cache_path=cache_path)
        if is_fresh:
            return cached

    now = time.time()
    try:
        refs = fetch_remote_refs(norm_repo, timeout=timeout, session=session)
    except (requests.RequestException, ValueError) as exc:
        write_update_cache(
            {
                "ok": False,
                "repo_url": norm_repo,
                "local_commit": local_commit,
                "checked_at": now,
                "error": str(exc),
            },
            cache_path,
        )
        if raise_on_error:
            raise E3Error(f"Failed to check for updates: {exc}") from exc
        return None

    resolved = resolve_target_ref(refs, info.requested_revision)
    if resolved is None:
        return None
    ref_name, remote_commit = resolved
    status = UpdateStatus(
        update_available=remote_commit.lower() != local_commit,
        local_commit=local_commit,
        remote_commit=remote_commit.lower(),
        ref=ref_name,
        repo_url=norm_repo,
        checked_at=now,
        from_cache=False,
    )
    write_update_cache(
        {
            "ok": True,
            "repo_url": norm_repo,
            "local_commit": local_commit,
            "remote_commit": status.remote_commit,
            "ref": status.ref,
            "checked_at": now,
        },
        cache_path,
    )
    return status


def should_check_updates(
    args: argparse.Namespace,
    *,
    stderr_isatty: bool | None = None,
    config_check: bool | None = None,
) -> bool:
    """Return True when background update checking is appropriate for this CLI invocation."""
    if os.environ.get("E3_NO_UPDATE_CHECK", "").strip().lower() in _TRUTHY_ENV:
        return False
    if config_check is False:
        return False
    if is_no_input(args):
        return False
    if getattr(args, "json", False) or getattr(args, "quiet", False) or getattr(args, "print_token", False):
        return False
    if getattr(args, "command", None) in _SUPPRESSED_COMMANDS:
        return False
    isatty = sys.stderr.isatty() if stderr_isatty is None else stderr_isatty
    return bool(isatty)


class BackgroundUpdateCheck:
    """Non-blocking cache-first update checker shared by CLI commands and the TUI."""

    def __init__(
        self,
        *,
        install_info: InstallInfo | None = None,
        cache_path: Path | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._install_info = install_info
        self._cache_path = cache_path
        self._timeout = timeout
        self._lock = threading.Lock()
        self._status: UpdateStatus | None = None
        self._listener: Callable[[UpdateStatus], None] | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Read cache synchronously and refresh on a daemon thread only when stale."""
        info = self._install_info if self._install_info is not None else detect_install_info()
        self._install_info = info
        if info.install_kind != "git" or not info.commit_id or not info.repo_url:
            return
        cached, is_fresh = get_cached_update_status(info, cache_path=self._cache_path)
        if is_fresh:
            if cached is not None:
                with self._lock:
                    self._status = cached
            return
        thread = threading.Thread(
            target=self._run,
            args=(info,),
            name="e3-update-check",
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def _run(self, info: InstallInfo) -> None:
        status = check_for_update(
            install_info=info,
            cache_path=self._cache_path,
            force=True,
            timeout=self._timeout,
        )
        if status is None:
            return
        listener: Callable[[UpdateStatus], None] | None
        with self._lock:
            self._status = status
            listener = self._listener
        if status.update_available and listener is not None:
            try:
                listener(status)
            except Exception:
                pass

    def set_listener(self, cb: Callable[[UpdateStatus], None] | None) -> None:
        """Register or clear a callback notified when an update is known to be available."""
        notify_status: UpdateStatus | None = None
        with self._lock:
            self._listener = cb
            if cb is not None and self._status is not None and self._status.update_available:
                notify_status = self._status
        if cb is not None and notify_status is not None:
            try:
                cb(notify_status)
            except Exception:
                pass

    def current_update(self) -> UpdateStatus | None:
        """Return the available update status without blocking, or ``None``."""
        with self._lock:
            if self._status is not None and self._status.update_available:
                return self._status
            return None


def format_update_notice(status: UpdateStatus) -> str:
    """Format a concise CLI update notification message for stderr."""
    return (
        f"A new version of e3-sdk is available "
        f"({status.local_commit[:7]} -> {status.remote_commit[:7]}). "
        "Run 'e3 update' to upgrade."
    )


def format_tui_update_badge(_status: UpdateStatus) -> str:
    """Format a compact update badge suitable for the TUI header."""
    return "[update: e3 update]"


def _build_check_payload(info: InstallInfo, status: UpdateStatus | None) -> dict[str, Any]:
    return {
        "install_kind": info.install_kind,
        "version": info.version,
        "repo_url": status.repo_url if status is not None else info.repo_url,
        "local_commit": status.local_commit if status is not None else info.commit_id,
        "remote_commit": status.remote_commit if status is not None else None,
        "ref": status.ref if status is not None else info.requested_revision,
        "update_available": status.update_available if status is not None else False,
    }


def run_update(args: argparse.Namespace) -> int:
    """Execute the ``e3 update`` command (check-only or upgrade via ``uv``)."""
    info = detect_install_info()
    if getattr(args, "check", False):
        status: UpdateStatus | None = None
        if info.install_kind == "git" and info.commit_id and info.repo_url:
            status = check_for_update(
                install_info=info,
                force=True,
                raise_on_error=True,
            )
        if getattr(args, "json", False):
            render_json_pretty(_build_check_payload(info, status))
            return 0
        if info.install_kind == "editable":
            render_message(
                "e3-sdk is installed in editable mode; update with: git pull && uv sync",
                level="note",
                file=sys.stdout,
            )
            return 0
        if info.install_kind != "git" or not info.commit_id or not info.repo_url:
            render_message(
                f"e3-sdk {info.version} is not a Git URL install; remote commit check is unavailable.",
                level="note",
                file=sys.stdout,
            )
            return 0
        if status is None:
            render_message(
                f"e3-sdk is pinned to {info.commit_id[:7]}; no automatic update target.",
                level="note",
                file=sys.stdout,
            )
            return 0
        if status.update_available:
            render_message(
                format_update_notice(status),
                level="note",
                file=sys.stdout,
            )
        else:
            render_message(
                f"e3-sdk is up to date ({status.local_commit[:7]} on {status.ref}).",
                level="success",
                file=sys.stdout,
            )
        return 0

    if info.install_kind == "editable":
        render_message(
            "e3-sdk is installed in editable mode; update with: git pull && uv sync",
            level="note",
        )
        return 0

    uv_bin = shutil.which("uv")
    if uv_bin is None:
        raise E3Error(
            "'uv' was not found on PATH. Re-run install.sh or install uv from https://docs.astral.sh/uv/."
        )

    reinstall = bool(getattr(args, "reinstall", False))
    ref_arg = getattr(args, "ref", None)
    if ref_arg:
        ref = str(ref_arg).lstrip("@")
        repo = _normalize_git_http_url(info.repo_url or DEFAULT_REPO_URL)
        spec = f"e3-sdk[cli] @ git+{repo}@{ref}"
        cmd = [uv_bin, "tool", "install", "--upgrade"]
        if reinstall:
            cmd.append("--reinstall")
        cmd.append(spec)
    else:
        cmd = [uv_bin, "tool", "upgrade"]
        if reinstall:
            cmd.append("--reinstall")
        cmd.append("e3-sdk")

    result = subprocess.run(cmd, check=False)
    if result.returncode != 0:
        raise E3Error(f"Update failed (exit code {result.returncode}).")

    clear_update_cache()
    render_message("e3-sdk updated successfully.", level="success")
    return 0
