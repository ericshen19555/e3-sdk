"""Tests for the interactive ``e3 archive init`` setup wizard."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from e3_sdk import cli
from e3_sdk._cli_config import archive_settings_from_loaded, default_config_path, load_config_lenient
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error


@pytest.fixture
def isolated_home(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("E3_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


class _FakeClient:
    def __init__(self, base_url, token=None, **kwargs):
        self.base_url = base_url
        self.token = token

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


def test_archive_init_rejects_non_interactive(isolated_home, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    args = cli.build_parser().parse_args(["archive", "init"])
    with pytest.raises(E3Error, match="interactive"):
        cli._cmd_archive(args)


def _fake_transport(monkeypatch, courses):
    def fake_call(self, wsfunction, params=None, **kw):
        if wsfunction == "core_webservice_get_site_info":
            return {"userid": 8, "fullname": "Alice Example"}
        if wsfunction == "core_enrol_get_users_courses":
            return courses
        raise AssertionError(f"Unexpected WS call: {wsfunction}")

    monkeypatch.setattr(MoodleClient, "call", fake_call)


def test_archive_init_full_wizard_writes_env_and_config(isolated_home, monkeypatch):
    out_dir = isolated_home / "my-courses"
    answers = iter([
        "nycu",           # site
        "alice",          # username
        "y",              # offer_password_save
        str(out_dir),     # output_dir
        "1, 3",           # exclude indices
    ])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda *a, **kw: "secret_pw")
    monkeypatch.setattr(
        MoodleClient,
        "login",
        classmethod(lambda cls, base_url, username, password, **kw: _FakeClient(base_url, "tok-123")),
    )
    _fake_transport(
        monkeypatch,
        [
            {"id": 101, "shortname": "1151.101", "fullname": "1151.101.Alpha"},
            {"id": 202, "shortname": "1151.202", "fullname": "1151.202.Beta"},
            {"id": 303, "shortname": "1151.303", "fullname": "1151.303.Gamma"},
        ],
    )

    args = cli.build_parser().parse_args(["archive", "init"])
    assert cli._cmd_archive(args) == 0

    env_path = isolated_home / ".config" / "e3-sdk" / "env"
    env_text = env_path.read_text(encoding="utf-8")
    assert "E3_TOKEN=tok-123" in env_text
    assert "E3_USERNAME=alice" in env_text
    assert "E3_PASSWORD=secret_pw" in env_text
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600

    cfg_path = default_config_path()
    text = cfg_path.read_text(encoding="utf-8")
    assert "# max_workers = 4" in text
    assert "# include_mail = false" in text
    loaded = load_config_lenient(cfg_path)
    assert not loaded.issues
    assert archive_settings_from_loaded(loaded) == {
        "output_dir": out_dir.resolve(),
        "exclude_course_ids": [101, 303],
    }


def test_archive_init_expands_default_relative_output_dir(isolated_home, monkeypatch):
    work_dir = isolated_home / "workspace"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)
    env_path = isolated_home / ".config" / "e3-sdk" / "env"
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text("E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=existing\n", encoding="utf-8")
    env_path.chmod(0o600)

    answers = iter([
        "",  # keep default site
        "",  # accept default ./e3-archive
        "",  # no exclusions
    ])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    _fake_transport(monkeypatch, [{"id": 101, "shortname": "1151.101", "fullname": "Alpha"}])

    args = cli.build_parser().parse_args(["archive", "init"])
    assert cli._cmd_archive(args) == 0
    loaded = load_config_lenient(default_config_path())
    assert not loaded.issues
    expected = (work_dir / "e3-archive").resolve()
    assert loaded.sections["archive"] == {"output_dir": str(expected)}
    assert Path(loaded.sections["archive"]["output_dir"]).is_absolute()


def test_archive_init_warns_on_legacy_archive_toml_without_creating_dual_config(
    isolated_home, monkeypatch, capsys
):
    from e3_sdk.archive.config import default_archive_config_path

    legacy = default_archive_config_path()
    legacy.parent.mkdir(parents=True)
    legacy.write_text('[archive]\noutput_dir = "/tmp/old"\n', encoding="utf-8")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

    args = cli.build_parser().parse_args(["archive", "init"])
    assert cli._cmd_archive(args) == 0
    assert "warning:" in capsys.readouterr().err
    assert not default_config_path().exists()


def test_archive_init_refuses_to_overwrite_existing_config(isolated_home, monkeypatch):
    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text("# user comment\n[archive]\noutput_dir = \"~/keep\"\n", encoding="utf-8")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

    args = cli.build_parser().parse_args(["archive", "init"])
    with pytest.raises(E3Error, match="already exists"):
        cli._cmd_archive(args)
    assert "# user comment" in cfg_path.read_text(encoding="utf-8")


def test_archive_init_custom_config_path_works_when_default_exists(isolated_home, monkeypatch):
    default_cfg = default_config_path()
    default_cfg.parent.mkdir(parents=True)
    default_cfg.write_text('[archive]\noutput_dir = "~/default"\n', encoding="utf-8")

    env_path = isolated_home / ".config" / "e3-sdk" / "env"
    env_path.parent.mkdir(parents=True, exist_ok=True)
    env_path.write_text(
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=existing\n",
        encoding="utf-8",
    )
    env_path.chmod(0o600)
    custom_cfg = isolated_home / "custom-config.toml"
    custom_out = isolated_home / "custom-out"
    answers = iter([
        "",               # keep default site
        str(custom_out),  # output_dir
        "",               # no exclusions
    ])
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    monkeypatch.setattr(
        MoodleClient,
        "login",
        classmethod(lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not re-login"))),
    )
    _fake_transport(monkeypatch, [{"id": 101, "shortname": "1151.101", "fullname": "Alpha"}])

    args = cli.build_parser().parse_args(["archive", "init", "--config", str(custom_cfg)])
    assert cli._cmd_archive(args) == 0
    loaded = load_config_lenient(custom_cfg)
    assert not loaded.issues
    assert archive_settings_from_loaded(loaded) == {"output_dir": custom_out}
    assert default_cfg.read_text(encoding="utf-8") == '[archive]\noutput_dir = "~/default"\n'
