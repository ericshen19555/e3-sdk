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

"""Git version-control workflow for structured course archives."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .lock import LOCK_FILENAME

_ARCHIVE_GITIGNORE = """# Temporary downloads & local credentials
*.part
*.token
session.json
credentials.json
.env
.env.*
.e3-archive.lock
.DS_Store
Thumbs.db
"""

_TYPE_LABELS_ZH = {
    "materials": "教材",
    "announcements": "公告",
    "assignments": "作業",
    "quizzes": "測驗",
    "grades": "成績",
    "mail": "站內信",
    "site_news": "全站公告",
    "course": "課程",
}


@dataclass(frozen=True, slots=True)
class PendingCommit:
    """One logical commit batch inside an archive repository."""

    course: str
    change_type: str
    message: str
    paths: tuple[str, ...]


def format_commit_subject(course: str, change_type: str, message: str, *, max_len: int = 120) -> str:
    """Format an archive commit subject as ``[course](type): msg``."""
    clean_course = re.sub(r"[\[\]\r\n]+", " ", course).strip() or "archive"
    clean_type = re.sub(r"[()\r\n]+", " ", change_type).strip() or "update"
    clean_msg = re.sub(r"\s+", " ", message).strip() or "sync updates"
    prefix = f"[{clean_course}]({clean_type}): "
    available = max(20, max_len - len(prefix))
    if len(clean_msg) > available:
        clean_msg = clean_msg[: available - 3].rstrip() + "..."
    return prefix + clean_msg


def localize_change_type(change_type: str, locale: str = "zh") -> str:
    """Return a localized change type label for commit subjects."""
    if locale == "zh":
        return _TYPE_LABELS_ZH.get(change_type, change_type)
    return change_type


class GitArchive:
    """Minimal ``git`` subprocess wrapper scoped strictly to an archive directory."""

    def __init__(self, repo_dir: Path | str) -> None:
        self.repo_dir = Path(repo_dir).resolve()

    def _run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=self.repo_dir,
            capture_output=True,
            text=True,
            check=check,
        )

    def init_if_needed(self) -> bool:
        """Initialize a Git repository with branch ``main`` if not already present."""
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        gitignore = self.repo_dir / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(_ARCHIVE_GITIGNORE, encoding="utf-8")

        if (self.repo_dir / ".git").exists():
            return False

        init = self._run("init", "-b", "main", check=False)
        if init.returncode != 0:
            self._run("init")
        return True

    def local_path(self, name: str) -> Path | None:
        """Resolve a path inside this repository's Git directory, if initialized."""
        if not (self.repo_dir / ".git").exists():
            return None
        result = self._run("rev-parse", "--git-path", name)
        return (self.repo_dir / result.stdout.strip()).resolve()

    def changed_paths(self) -> list[str]:
        """Return repository-relative paths with staged, unstaged, or untracked changes."""
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "-uall"],
            cwd=self.repo_dir,
            capture_output=True,
            check=True,
        )
        entries = iter(proc.stdout.split(b"\0"))
        paths: list[str] = []
        for entry in entries:
            if len(entry) < 4:
                continue
            path = os.fsdecode(entry[3:])
            if b"R" in entry[:2] or b"C" in entry[:2]:
                # In porcelain v1 -z, the original path follows the destination.
                next(entries, None)
            if path == LOCK_FILENAME or os.path.basename(path) == LOCK_FILENAME:
                continue
            paths.append(path)
        return paths

    def _has_staged_diff(self, paths: Sequence[str]) -> bool:
        proc = self._run("--literal-pathspecs", "diff", "--cached", "--quiet", "--", *paths, check=False)
        return proc.returncode != 0

    def commit_batch(self, pending: PendingCommit) -> str | None:
        """Stage *pending.paths* and create one commit; return short SHA or ``None``."""
        valid_paths = [
            p for p in pending.paths if (self.repo_dir / p).exists() or self.is_tracked(p)
        ]
        if not valid_paths:
            return None

        self._run("--literal-pathspecs", "add", "-A", "--", *valid_paths)
        if not self._has_staged_diff(valid_paths):
            return None

        subject = format_commit_subject(pending.course, pending.change_type, pending.message)
        self._run("--literal-pathspecs", "commit", "--only", "-m", subject, "--", *valid_paths)
        sha = self._run("rev-parse", "--short", "HEAD").stdout.strip()
        return sha or None

    def is_tracked(self, rel_path: str) -> bool:
        """Return whether *rel_path* is currently tracked in the Git index."""
        proc = self._run("--literal-pathspecs", "ls-files", "--error-unmatch", "--", rel_path, check=False)
        return proc.returncode == 0

    def commit_all_grouped(self, groups: Sequence[PendingCommit]) -> list[str]:
        """Commit each logical update batch separately and return created short SHAs."""
        shas: list[str] = []
        for group in groups:
            sha = self.commit_batch(group)
            if sha is not None:
                shas.append(sha)
        return shas

    def commit_remaining(
        self,
        *,
        course: str = "archive",
        change_type: str = "sync",
        message: str = "update remaining archive metadata",
    ) -> str | None:
        """Commit any leftover modified/untracked files (e.g. state JSON, index)."""
        remaining = self.changed_paths()
        if not remaining:
            return None
        return self.commit_batch(
            PendingCommit(
                course=course,
                change_type=change_type,
                message=message,
                paths=tuple(remaining),
            )
        )
