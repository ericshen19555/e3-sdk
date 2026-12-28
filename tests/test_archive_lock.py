"""Tests for per-directory archive locking and default archive config loading."""

from __future__ import annotations

import subprocess
from pathlib import Path

from e3_sdk import cli
from e3_sdk._cli_config import default_config_path
from e3_sdk.archive import ArchiveReport
from e3_sdk.archive.config import (
    default_archive_config_path,
    load_archive_config,
    write_archive_config,
)
from e3_sdk.archive.git_sync import _ARCHIVE_GITIGNORE, GitArchive
from e3_sdk.archive.lock import LOCK_FILENAME, archive_lock


def test_archive_lock_excludes_concurrent_acquire_and_releases(tmp_path):
    with archive_lock(tmp_path) as first:
        assert first is True
        assert (tmp_path / LOCK_FILENAME).exists()
        with archive_lock(tmp_path) as second:
            assert second is False

    with archive_lock(tmp_path) as third:
        assert third is True


def test_gitignore_and_changed_paths_ignore_lockfile(tmp_path):
    assert LOCK_FILENAME in _ARCHIVE_GITIGNORE
    repo = GitArchive(tmp_path)
    repo.init_if_needed()
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    (tmp_path / LOCK_FILENAME).write_text("1234\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("hello\n", encoding="utf-8")
    # Force-track-ignore check: changed_paths must filter lockfile even without .gitignore entry.
    (tmp_path / ".gitignore").write_text("", encoding="utf-8")
    changed = repo.changed_paths()
    assert LOCK_FILENAME not in changed
    assert "notes.md" in changed


def test_write_archive_config_round_trip(tmp_path):
    cfg_path = tmp_path / "nested" / "archive.toml"
    out_dir = tmp_path / "my-archive"
    written = write_archive_config(
        cfg_path,
        {
            "output_dir": out_dir,
            "max_workers": 4,
            "include_mail": True,
            "include_grades": False,
            "commit_locale": "zh",
            "exclude_course_ids": [27532, 7528],
        },
    )
    assert written == cfg_path
    loaded = load_archive_config(cfg_path)
    assert loaded == {
        "output_dir": out_dir,
        "max_workers": 4,
        "include_mail": True,
        "include_grades": False,
        "commit_locale": "zh",
        "exclude_course_ids": [27532, 7528],
    }


def test_cmd_archive_loads_default_config_when_no_config_or_output(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    out_dir = tmp_path / "default-archive"
    write_archive_config(
        default_config_path(),
        {"output_dir": out_dir, "max_workers": 2, "include_mail": True},
    )
    captured = []
    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(object()))
    monkeypatch.setattr(
        cli,
        "run_archive_with_ui",
        lambda client, options, **kw: (captured.append(options), ArchiveReport(options.output_dir))[1],
    )

    args = cli.build_parser().parse_args(["archive", "--quiet"])
    assert cli._cmd_archive(args) == 0
    assert captured[0].output_dir == out_dir
    assert captured[0].max_workers == 2
    assert captured[0].include_mail is True


def test_cmd_archive_ignores_default_config_when_output_given(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    write_archive_config(
        default_config_path(),
        {"output_dir": tmp_path / "default-archive", "include_mail": True},
    )
    explicit_out = tmp_path / "explicit-archive"
    captured = []
    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(object()))
    monkeypatch.setattr(
        cli,
        "run_archive_with_ui",
        lambda client, options, **kw: (captured.append(options), ArchiveReport(options.output_dir))[1],
    )

    args = cli.build_parser().parse_args(["archive", "--output", str(explicit_out), "--quiet"])
    assert cli._cmd_archive(args) == 0
    assert captured[0].output_dir == explicit_out
    assert captured[0].include_mail is False


def test_cmd_archive_skips_cleanly_when_locked(tmp_path, monkeypatch, capsys):
    out_dir = tmp_path / "busy-archive"
    called = False

    def unexpected(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("run_with_client must not run while locked")

    monkeypatch.setattr(cli, "run_with_client", unexpected)
    with archive_lock(out_dir) as acquired:
        assert acquired is True
        args = cli.build_parser().parse_args(["archive", "--output", str(out_dir), "--quiet"])
        assert cli._cmd_archive(args) == 0
    assert called is False
    assert "already running" in capsys.readouterr().err
