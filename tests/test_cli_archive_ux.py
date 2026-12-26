"""Tests for interactive confirmation UX on ``e3 archive``."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from e3_sdk import cli
from e3_sdk.archive import ArchiveReport


@pytest.fixture
def isolated_home(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("E3_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


@pytest.mark.parametrize("reply", ["", "n", "no"])
def test_archive_interactive_cancel_skips_lock_and_run(isolated_home, monkeypatch, capsys, reply):
    out_dir = isolated_home / "target-archive"
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: reply)
    monkeypatch.setattr(
        cli,
        "run_with_client",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not call run_with_client")),
    )

    args = cli.build_parser().parse_args(["archive", "--output", str(out_dir)])
    assert cli._cmd_archive(args) == 0
    assert not out_dir.exists()
    captured = capsys.readouterr()
    assert captured.out == ""
    err = captured.err
    assert "Proceed with archive?" in err
    assert "cancelled" in err.lower()
    assert str(out_dir) in err


def test_archive_interactive_yes_proceeds(isolated_home, monkeypatch):
    out_dir = isolated_home / "target-archive"
    called = []
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: "y")
    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(object()))
    monkeypatch.setattr(
        cli,
        "run_archive_with_ui",
        lambda client, options, **kw: (called.append(options), ArchiveReport(options.output_dir))[1],
    )

    args = cli.build_parser().parse_args(["archive", "--output", str(out_dir)])
    assert cli._cmd_archive(args) == 0
    assert len(called) == 1
    assert called[0].output_dir == out_dir


def test_archive_yes_flag_skips_prompt(isolated_home, monkeypatch):
    out_dir = isolated_home / "target-archive"
    called = []
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(
        "builtins.input",
        lambda *a: (_ for _ in ()).throw(AssertionError("must not prompt with --yes")),
    )
    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(object()))
    monkeypatch.setattr(
        cli,
        "run_archive_with_ui",
        lambda client, options, **kw: (called.append(options), ArchiveReport(options.output_dir))[1],
    )

    args = cli.build_parser().parse_args(["archive", "--output", str(out_dir), "--yes"])
    assert cli._cmd_archive(args) == 0
    assert len(called) == 1


@pytest.mark.parametrize(
    "argv,env_no_input,is_tty",
    [
        (["archive", "--quiet"], None, False),
        (["archive", "--no-input", "--quiet"], None, True),
        (["archive", "--quiet"], "1", True),
        (["archive", "--json"], None, True),
    ],
)
def test_archive_non_interactive_skips_prompt(isolated_home, monkeypatch, argv, env_no_input, is_tty):
    out_dir = isolated_home / "target-archive"
    if env_no_input is not None:
        monkeypatch.setenv("E3_NO_INPUT", env_no_input)
    monkeypatch.setattr("sys.stdin.isatty", lambda: is_tty)
    monkeypatch.setattr("sys.stdout.isatty", lambda: is_tty)
    monkeypatch.setattr(
        "builtins.input",
        lambda *a: (_ for _ in ()).throw(AssertionError("must not prompt non-interactively")),
    )
    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(object()))
    monkeypatch.setattr(
        cli,
        "run_archive_with_ui",
        lambda client, options, **kw: ArchiveReport(options.output_dir),
    )

    args = cli.build_parser().parse_args([*argv, "--output", str(out_dir)])
    assert cli._cmd_archive(args) == 0
