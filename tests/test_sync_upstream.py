"""Tests for scripts/sync_upstream.py."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "sync_upstream.py"

_SPEC = importlib.util.spec_from_file_location("sync_upstream", SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
sync_upstream = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sync_upstream)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> str:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "sites.ts").write_text("export const sites = [];\n", encoding="utf-8")
    (repo / "api.ts").write_text("export const api = 1;\n", encoding="utf-8")
    (repo / "other.txt").write_text("initial\n", encoding="utf-8")
    _git(repo, "add", "sites.ts", "api.ts", "other.txt")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def test_check_upstream_missing_pinned_commit_returns_error(tmp_path: Path, capsys) -> None:
    _init_repo(tmp_path)
    missing = "0" * 40
    manifest = {
        "pinned_commit": missing,
        "data_files": [{"upstream": "sites.ts"}],
        "adapted_files": [{"upstream": "api.ts"}],
    }

    for strict in (False, True):
        rc = sync_upstream.check_upstream(manifest, tmp_path, strict=strict)
        captured = capsys.readouterr()
        assert rc == 1
        assert "git diff failed for sites.ts" in captured.err
        assert "no tracked whitelist files changed" not in captured.out


def test_check_upstream_missing_pinned_commit_empty_whitelist_returns_error(
    tmp_path: Path, capsys
) -> None:
    _init_repo(tmp_path)
    manifest = {
        "pinned_commit": "0" * 40,
        "data_files": [],
        "adapted_files": [],
    }

    rc = sync_upstream.check_upstream(manifest, tmp_path, strict=True)
    captured = capsys.readouterr()
    assert rc == 1
    assert "git log failed" in captured.err
    assert "no tracked whitelist files changed" not in captured.out


def test_check_upstream_no_whitelist_changes_returns_zero(tmp_path: Path, capsys) -> None:
    pinned = _init_repo(tmp_path)
    (tmp_path / "other.txt").write_text("updated\n", encoding="utf-8")
    _git(tmp_path, "add", "other.txt")
    _git(tmp_path, "commit", "-m", "update unrelated file")

    manifest = {
        "pinned_commit": pinned,
        "data_files": [{"upstream": "sites.ts"}],
        "adapted_files": [{"upstream": "api.ts"}],
    }

    rc = sync_upstream.check_upstream(manifest, tmp_path, strict=True)
    captured = capsys.readouterr()
    assert rc == 0
    assert "no tracked whitelist files changed" in captured.out


def test_check_upstream_changed_whitelist_file_detected(tmp_path: Path, capsys) -> None:
    pinned = _init_repo(tmp_path)
    (tmp_path / "sites.ts").write_text("export const sites = ['nycu'];\n", encoding="utf-8")
    _git(tmp_path, "add", "sites.ts")
    _git(tmp_path, "commit", "-m", "update sites")

    manifest = {
        "pinned_commit": pinned,
        "data_files": [{"upstream": "sites.ts"}],
        "adapted_files": [{"upstream": "api.ts"}],
    }

    rc_warn = sync_upstream.check_upstream(manifest, tmp_path, strict=False)
    out_warn = capsys.readouterr().out
    assert rc_warn == 0
    assert "EM3 updates detected" in out_warn
    assert "* sites.ts" in out_warn
    assert "* api.ts" not in out_warn

    rc_strict = sync_upstream.check_upstream(manifest, tmp_path, strict=True)
    out_strict = capsys.readouterr().out
    assert rc_strict == 1
    assert "EM3 updates detected" in out_strict
    assert "* sites.ts" in out_strict
