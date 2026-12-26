"""Tests for cross-platform ``e3 schedule`` management."""

from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from e3_sdk import _cli_schedule as sched
from e3_sdk.core.errors import E3Error


@pytest.mark.parametrize(
    "spec,expected",
    [
        ("30m", 30),
        ("1h", 60),
        ("2H", 120),
        ("2d", 2880),
        ("45", 45),
        ("5m", 5),
        ("7d", 10080),
    ],
)
def test_parse_interval_minutes_valid(spec, expected):
    assert sched.parse_interval_minutes(spec) == expected


@pytest.mark.parametrize("spec", ["1m", "0m", "30d", "abc", "", "-5m"])
def test_parse_interval_minutes_invalid(spec):
    with pytest.raises(E3Error):
        sched.parse_interval_minutes(spec)


def test_linux_systemd_install_status_uninstall(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sched.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if "is-enabled" in cmd:
            return SimpleNamespace(returncode=0, stdout="enabled\n", stderr="")
        if "is-active" in cmd:
            return SimpleNamespace(returncode=0, stdout="active\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(sched.subprocess, "run", fake_run)

    cfg = tmp_path / "archive.toml"
    env_file = tmp_path / "custom.env"
    assert (
        sched.install_schedule(
            every="30m",
            config_path=cfg,
            env_file=env_file,
            e3_bin="/home/user/.local/bin/e3",
            platform="linux",
        )
        == 0
    )

    unit_dir = tmp_path / ".config" / "systemd" / "user"
    service = (unit_dir / "e3-archive.service").read_text(encoding="utf-8")
    timer = (unit_dir / "e3-archive.timer").read_text(encoding="utf-8")
    assert "ExecStart=/home/user/.local/bin/e3 archive --yes --quiet" in service
    assert f"--config {cfg.resolve()}" in service
    assert f"--env-file {env_file.resolve()}" in service
    assert "OnUnitActiveSec=30min" in timer
    assert "Persistent=true" in timer
    assert ["systemctl", "--user", "daemon-reload"] in calls
    assert ["systemctl", "--user", "enable", "--now", "e3-archive.timer"] in calls

    assert sched.schedule_status(platform="linux") == 0
    out = capsys.readouterr().out
    assert "enabled" in out
    assert "active" in out

    assert sched.uninstall_schedule(platform="linux") == 0
    assert not (unit_dir / "e3-archive.service").exists()
    assert not (unit_dir / "e3-archive.timer").exists()
    assert ["systemctl", "--user", "disable", "--now", "e3-archive.timer"] in calls


def test_linux_install_warns_with_crontab_fallback_when_no_systemctl(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sched.shutil, "which", lambda name: None)

    assert (
        sched.install_schedule(
            every="30m",
            e3_bin="/usr/local/bin/e3",
            platform="linux",
        )
        == 0
    )
    err = capsys.readouterr().err
    assert "systemctl" in err
    assert "*/30 * * * *" in err


def test_macos_launchd_install_status_uninstall(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(sched.subprocess, "run", fake_run)

    assert (
        sched.install_schedule(
            every="30m",
            e3_bin="/opt/bin/e3",
            platform="darwin",
        )
        == 0
    )
    plist_path = tmp_path / "Library" / "LaunchAgents" / "com.e3sdk.archive.plist"
    data = plistlib.loads(plist_path.read_bytes())
    assert data["Label"] == "com.e3sdk.archive"
    assert data["StartInterval"] == 1800
    assert data["RunAtLoad"] is True
    assert data["ProgramArguments"] == ["/opt/bin/e3", "archive", "--yes", "--quiet"]
    assert ["launchctl", "load", "-w", str(plist_path)] in calls

    assert sched.schedule_status(platform="darwin") == 0
    assert "Loaded: yes" in capsys.readouterr().out

    assert sched.uninstall_schedule(platform="darwin") == 0
    assert not plist_path.exists()
    assert ["launchctl", "unload", "-w", str(plist_path)] in calls


def test_windows_schtasks_install_status_uninstall(monkeypatch, capsys):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="TaskName: e3-sdk-archive\n", stderr="")

    monkeypatch.setattr(sched.subprocess, "run", fake_run)

    assert (
        sched.install_schedule(
            every="30m",
            e3_bin="C:\\tools\\e3.exe",
            platform="win32",
        )
        == 0
    )
    create_cmd = calls[0]
    assert create_cmd[:3] == ["schtasks", "/Create", "/F"]
    assert "/SC" in create_cmd and "MINUTE" in create_cmd and "30" in create_cmd
    assert "/TN" in create_cmd and "e3-sdk-archive" in create_cmd
    expected_tr = subprocess.list2cmdline(["C:\\tools\\e3.exe", "archive", "--yes", "--quiet"])
    assert expected_tr in create_cmd

    assert sched.schedule_status(platform="win32") == 0
    assert "e3-sdk-archive" in capsys.readouterr().out

    assert sched.uninstall_schedule(platform="win32") == 0
    assert calls[-1] == ["schtasks", "/Delete", "/F", "/TN", "e3-sdk-archive"]
