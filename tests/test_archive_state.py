"""Tests for local archive synchronization state."""

import json
import subprocess

from e3_sdk.archive import ArchiveOptions, CourseArchiver
from e3_sdk.archive import exporter


def test_git_archive_keeps_sync_state_out_of_commits(tmp_path, monkeypatch):
    monkeypatch.setattr(exporter, "get_enrolled_courses", lambda *a, **kw: [])
    clock = iter([100, 200])
    monkeypatch.setattr(exporter.time, "time", lambda: next(clock))
    archiver = CourseArchiver(object(), ArchiveOptions(tmp_path, include_site_news=False))
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    first = archiver.run()
    second = archiver.run()

    assert len(first.commits) == 1  # Initial .gitignore
    assert second.commits == []
    assert not (tmp_path / ".e3-archive-state.json").exists()
    assert json.loads((tmp_path / ".git" / "e3-archive-state.json").read_text())["last_run"] == 200
    assert archiver.git.changed_paths() == []


def test_legacy_state_is_migrated_without_losing_course_watermarks(tmp_path, monkeypatch):
    archiver = CourseArchiver(object(), ArchiveOptions(tmp_path, include_site_news=False))
    archiver.git.init_if_needed()
    legacy = tmp_path / ".e3-archive-state.json"
    legacy.write_text(json.dumps({"courses": {"10": {"last_sync": 123, "needs_retry": True}}, "last_run": 125}))
    monkeypatch.setattr(exporter, "get_enrolled_courses", lambda *a, **kw: [])
    archiver.options.git_commit = False
    archiver.run()

    assert not legacy.exists()
    state = json.loads((tmp_path / ".git" / "e3-archive-state.json").read_text())
    assert state["courses"]["10"] == {"last_sync": 123, "needs_retry": True}


def test_archive_checkpoints_commit_and_state_after_each_course(tmp_path, monkeypatch):
    import pytest

    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    monkeypatch.setattr(exporter.time, "time", lambda: 500)
    monkeypatch.setattr(exporter, "get_enrolled_courses", lambda *a, **kw: [
        {"id": 1, "shortname": "1151.101", "fullname": "1151.101.First"},
        {"id": 2, "shortname": "1151.202", "fullname": "1151.202.Second"},
    ])
    monkeypatch.setattr(exporter, "get_user_course_roles", lambda *a: ["student"])

    def fake_materials(client, course_id):
        if course_id == 2:
            raise KeyboardInterrupt
        return None

    monkeypatch.setattr(exporter, "get_course_materials", fake_materials)

    class MinimalArchiver(CourseArchiver):
        def _archive_materials(self, *args):
            pass

        def _archive_pages(self, *args):
            pass

        def _archive_announcements(self, *args):
            pass

        def _archive_assignments(self, *args):
            pass

    archiver = MinimalArchiver(object(), ArchiveOptions(
        tmp_path, include_site_news=False, include_quizzes=False, include_grades=False,
    ))
    with pytest.raises(KeyboardInterrupt):
        archiver.run()

    state = json.loads((tmp_path / ".git" / "e3-archive-state.json").read_text())
    assert state["courses"]["1"]["last_sync"] == 500
    assert "2" not in state["courses"]

    log = subprocess.check_output(["git", "log", "--format=%s"], cwd=tmp_path, text=True)
    assert "First" in log
    assert "Second" not in log


def _init_git_repo(repo_dir):
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)


def test_save_state_writes_atomically_and_preserves_existing_on_failure(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    import tempfile

    import pytest

    _init_git_repo(tmp_path)
    archiver = CourseArchiver(object(), ArchiveOptions(tmp_path, include_site_news=False))
    state_path = archiver._state_path()
    initial = {"courses": {"1": {"last_sync": 100}}, "last_run": 100}

    mkstemp_calls: list[dict] = []
    real_mkstemp = tempfile.mkstemp
    real_replace = os.replace

    def tracking_mkstemp(*args, **kwargs):
        mkstemp_calls.append(kwargs)
        return real_mkstemp(*args, **kwargs)

    replace_calls: list[tuple[Path, Path]] = []

    def tracking_replace(src, dst):
        replace_calls.append((Path(src), Path(dst)))
        return real_replace(src, dst)

    monkeypatch.setattr(exporter.tempfile, "mkstemp", tracking_mkstemp)
    monkeypatch.setattr(exporter.os, "replace", tracking_replace)

    archiver._save_state(initial)
    assert len(mkstemp_calls) == 1
    assert Path(mkstemp_calls[0]["dir"]) == state_path.parent
    assert len(replace_calls) == 1
    assert replace_calls[0][0].parent == state_path.parent
    assert replace_calls[0][1] == state_path
    assert json.loads(state_path.read_text(encoding="utf-8")) == initial
    assert list(state_path.parent.glob("*.tmp")) == []

    # Identical state is skipped without creating a temp file.
    archiver._save_state(initial)
    assert len(mkstemp_calls) == 1

    # Simulated failure during os.replace keeps existing state intact and cleans up temp file.
    def failing_replace(src, dst):
        if Path(dst) == state_path:
            raise OSError("disk full")
        return real_replace(src, dst)

    monkeypatch.setattr(exporter.os, "replace", failing_replace)
    updated = {"courses": {"1": {"last_sync": 200}}, "last_run": 200}
    with pytest.raises(OSError, match="disk full"):
        archiver._save_state(updated)

    assert json.loads(state_path.read_text(encoding="utf-8")) == initial
    assert list(state_path.parent.glob("*.tmp")) == []


def test_legacy_tracked_state_migration_commits_removal_cleanly(tmp_path):
    _init_git_repo(tmp_path)
    legacy_data = {"courses": {"10": {"last_sync": 123, "needs_retry": True}}, "last_run": 125}
    legacy = tmp_path / ".e3-archive-state.json"
    legacy.write_text(json.dumps(legacy_data), encoding="utf-8")
    keep = tmp_path / "keep.txt"
    keep.write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", ".e3-archive-state.json", "keep.txt"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=tmp_path, check=True, capture_output=True)

    # Create unrelated unstaged, staged, and untracked changes.
    keep.write_text("modified\n", encoding="utf-8")
    staged = tmp_path / "staged.txt"
    staged.write_text("staged\n", encoding="utf-8")
    subprocess.run(["git", "add", "staged.txt"], cwd=tmp_path, check=True)
    untracked = tmp_path / "notes.txt"
    untracked.write_text("notes\n", encoding="utf-8")

    archiver = CourseArchiver(object(), ArchiveOptions(tmp_path, include_site_news=False))
    state = archiver._load_state()

    assert state == legacy_data
    assert not legacy.exists()
    assert json.loads((tmp_path / ".git" / "e3-archive-state.json").read_text(encoding="utf-8")) == legacy_data

    status_lines = subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=tmp_path, text=True
    ).splitlines()
    assert not any(".e3-archive-state.json" in line for line in status_lines)
    assert " M keep.txt" in status_lines
    assert "A  staged.txt" in status_lines
    assert "?? notes.txt" in status_lines

    changed_in_head = subprocess.check_output(
        ["git", "show", "--name-only", "--format=", "HEAD"], cwd=tmp_path, text=True
    ).splitlines()
    assert changed_in_head == [".e3-archive-state.json"]


def test_legacy_untracked_state_migration_does_not_create_commit(tmp_path):
    _init_git_repo(tmp_path)
    (tmp_path / "keep.txt").write_text("original\n", encoding="utf-8")
    subprocess.run(["git", "add", "keep.txt"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=tmp_path, check=True, capture_output=True)

    legacy_data = {"courses": {"10": {"last_sync": 123, "needs_retry": True}}, "last_run": 125}
    legacy = tmp_path / ".e3-archive-state.json"
    legacy.write_text(json.dumps(legacy_data), encoding="utf-8")

    archiver = CourseArchiver(object(), ArchiveOptions(tmp_path, include_site_news=False))
    state = archiver._load_state()

    assert state == legacy_data
    assert not legacy.exists()
    assert json.loads((tmp_path / ".git" / "e3-archive-state.json").read_text(encoding="utf-8")) == legacy_data

    commit_count = int(
        subprocess.check_output(["git", "rev-list", "--count", "HEAD"], cwd=tmp_path, text=True).strip()
    )
    assert commit_count == 1
    assert subprocess.check_output(["git", "status", "--porcelain"], cwd=tmp_path, text=True) == ""
