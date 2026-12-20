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
