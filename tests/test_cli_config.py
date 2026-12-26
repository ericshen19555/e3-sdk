"""Tests for ``e3 config show`` and ``e3 config edit``."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from e3_sdk import cli
from e3_sdk.archive.config import default_archive_config_path, load_archive_config


def test_config_show_missing_and_present(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert cli.main(["config", "show"]) == 0
    out = capsys.readouterr().out
    assert str(default_archive_config_path()) in out
    assert "not configured" in out

    cfg_path = default_archive_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text('[archive]\noutput_dir = "/tmp/arch"\ninclude_mail = true\n', encoding="utf-8")
    assert cli.main(["config", "show"]) == 0
    out = capsys.readouterr().out
    assert 'output_dir = "/tmp/arch"' in out
    assert "include_mail = true" in out


def test_config_edit_seeds_defaults_and_splits_editor_args(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("VISUAL", "")
    monkeypatch.setenv("EDITOR", "code --wait")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.main(["config", "edit"]) == 0
    cfg_path = default_archive_config_path()
    assert cfg_path.exists()
    assert calls == [["code", "--wait", str(cfg_path)]]
    assert load_archive_config(cfg_path) == {
        "output_dir": tmp_path / "e3-archive",
        "max_workers": 4,
        "include_mail": False,
        "include_grades": True,
        "commit_locale": "zh",
    }


def test_config_edit_warns_on_invalid_config(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("VISUAL", "")
    monkeypatch.setenv("EDITOR", "fake-editor")
    cfg_path = tmp_path / "bad.toml"

    def fake_run(cmd, **kw):
        Path(cmd[-1]).write_text("[archive]\nunknown_key = 1\n", encoding="utf-8")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.main(["config", "edit", "--config", str(cfg_path)]) == 1
    assert "Invalid archive config" in capsys.readouterr().err
