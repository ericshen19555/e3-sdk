"""CLI auth command tests."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from e3_sdk import cli
from e3_sdk.core.client import MoodleClient


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("E3_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("E3_USERNAME", "alice")
    monkeypatch.setenv("E3_PASSWORD", "secret")
    return tmp_path


class _FakeClient:
    def __init__(self, base_url, token=None, **kwargs):
        self.base_url = base_url
        self.token = token
        self.private_token = kwargs.get("private_token")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get_site_info(self):
        return {"userid": 8, "fullname": "Alice Example"}


def _fake_login(monkeypatch):
    monkeypatch.setattr(
        MoodleClient,
        "login",
        classmethod(lambda cls, base_url, username, password, **kwargs: _FakeClient(base_url, "test-token")),
    )


def test_login_saves_by_default_without_printing_token(isolated_env, monkeypatch, capsys):
    _fake_login(monkeypatch)
    assert cli.main(["login", "--site", "nycu"]) == 0
    captured = capsys.readouterr()
    env_file = isolated_env / ".config/e3-sdk/env"
    assert "test-token" not in captured.out
    assert "Login successful" in captured.out
    assert "E3_TOKEN=test-token" in env_file.read_text(encoding="utf-8")
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_login_print_token_does_not_persist_anything(isolated_env, monkeypatch, capsys):
    _fake_login(monkeypatch)
    assert cli.main(["login", "--site", "nycu", "--print-token"]) == 0
    assert capsys.readouterr().out == "test-token\n"
    assert not (isolated_env / ".config/e3-sdk/env").exists()


def test_login_no_save_does_not_persist(isolated_env, monkeypatch, capsys):
    _fake_login(monkeypatch)
    assert cli.main(["login", "--site", "nycu", "--no-save"]) == 0
    assert "Login successful" in capsys.readouterr().out
    assert not (isolated_env / ".config/e3-sdk/env").exists()


def test_interactive_login_can_opt_in_to_plaintext_password_saving(isolated_env, monkeypatch, capsys):
    _fake_login(monkeypatch)
    monkeypatch.delenv("E3_PASSWORD")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda *a, **kw: "typed_pw")
    monkeypatch.setattr("builtins.input", lambda *a: "y")
    assert cli.main(["login", "--site", "nycu"]) == 0
    content = (isolated_env / ".config/e3-sdk/env").read_text(encoding="utf-8")
    assert "E3_USERNAME=alice" in content
    assert "E3_PASSWORD=typed_pw" in content
    output = capsys.readouterr()
    assert "plaintext" in output.err.lower()
    assert "Save password" in output.err
    assert "Save password" not in output.out


def test_interactive_login_defaults_to_not_saving_password(isolated_env, monkeypatch):
    _fake_login(monkeypatch)
    monkeypatch.delenv("E3_PASSWORD")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda *a, **kw: "typed_pw")
    monkeypatch.setattr("builtins.input", lambda *a: "")
    assert cli.main(["login", "--site", "nycu"]) == 0
    content = (isolated_env / ".config/e3-sdk/env").read_text(encoding="utf-8")
    assert "E3_TOKEN=test-token" in content
    assert "E3_PASSWORD" not in content


def test_interactive_login_no_save_skips_password_save_prompt(isolated_env, monkeypatch):
    _fake_login(monkeypatch)
    monkeypatch.delenv("E3_PASSWORD")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda *a, **kw: "typed_pw")
    monkeypatch.setattr(
        "builtins.input",
        lambda *a: (_ for _ in ()).throw(AssertionError("must not prompt for saving")),
    )
    assert cli.main(["login", "--site", "nycu", "--no-save"]) == 0
    assert not (isolated_env / ".config/e3-sdk/env").exists()


def test_status_redacts_token_password_and_username(isolated_env, capsys):
    env_file = isolated_env / ".config/e3-sdk/env"
    env_file.parent.mkdir(parents=True)
    env_file.write_text(
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=secret\nE3_TOKEN=private-token\n",
        encoding="utf-8",
    )
    assert cli.main(["auth", "status"]) == 0
    output = capsys.readouterr().out
    assert "nycu" in output
    assert str(env_file) in output
    assert "Token: saved" in output
    assert "Password: saved" in output
    assert "alice" not in output
    assert "secret" not in output
    assert "private-token" not in output


def test_logout_clears_credentials_and_preserves_site(isolated_env, capsys):
    env_file = isolated_env / ".config/e3-sdk/env"
    env_file.parent.mkdir(parents=True)
    env_file.write_text(
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=secret\nE3_TOKEN=private-token\nEXTRA=keep\n",
        encoding="utf-8",
    )
    assert cli.main(["auth", "logout"]) == 0
    assert env_file.read_text(encoding="utf-8").splitlines() == ["E3_SITE=nycu", "EXTRA=keep"]
    assert "Logged out" in capsys.readouterr().out


def test_auth_no_env_file_does_not_create_or_mutate_file(isolated_env, capsys):
    target = isolated_env / "custom.env"
    assert cli.main(["auth", "status", "--env-file", str(target), "--no-env-file"]) == 0
    assert "disabled" in capsys.readouterr().out.lower()
    assert cli.main(["auth", "logout", "--no-env-file"]) == 0
    assert not target.exists()


def test_save_flag_is_removed(isolated_env):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["login", "--save"])


def test_sso_saves_by_default_and_print_token_is_stateless(isolated_env, monkeypatch, capsys):
    monkeypatch.setattr(cli, "generate_passport", lambda: "pass")
    monkeypatch.setattr(cli, "build_sso_launch_url", lambda *a, **kw: "https://example.com/launch")
    monkeypatch.setattr(cli, "parse_sso_callback", lambda *a, **kw: {"token": "sso-token"})
    monkeypatch.setattr("builtins.input", lambda *a: "moodlemobile://callback")
    assert cli.main(["sso", "--site", "nycu"]) == 0
    assert "Login successful" in capsys.readouterr().out
    env_file = isolated_env / ".config/e3-sdk/env"
    assert "E3_TOKEN=sso-token" in env_file.read_text(encoding="utf-8")
    env_file.unlink()
    assert cli.main(["sso", "--site", "nycu", "--print-token"]) == 0
    assert capsys.readouterr().out == "sso-token\n"
    assert not env_file.exists()


def test_sso_listen_json_writes_only_json_to_stdout(isolated_env, monkeypatch, capsys):
    import json

    class _FakeCallbackServer:
        def __init__(self, port=0):
            self.port = 43210

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def wait(self, timeout=180.0):
            return "http://127.0.0.1:43210/?token=fake"

    monkeypatch.setattr(cli, "generate_passport", lambda: "pass")
    monkeypatch.setattr(cli, "build_sso_launch_url", lambda *a, **kw: "https://example.com/launch")
    monkeypatch.setattr(cli, "parse_sso_callback", lambda *a, **kw: {"token": "sso-json-token"})
    monkeypatch.setattr(cli, "SsoCallbackServer", _FakeCallbackServer)

    assert cli.main(["sso", "--site", "nycu", "--listen", "--json"]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["base_url"].startswith("https://")
    assert "saved_to" in payload
    assert "Open this URL" in captured.err
    assert "Listening locally" in captured.err


def test_cli_and_browser_import_without_termios():
    import subprocess
    import sys

    script = (
        "import sys\n"
        "sys.modules['termios'] = None\n"
        "import e3_sdk.cli as cli\n"
        "import e3_sdk._cli_browser as browser\n"
        "assert browser.termios is None\n"
        "try:\n"
        "    cli.main(['--help'])\n"
        "except SystemExit as exc:\n"
        "    assert exc.code == 0, exc.code\n"
        "else:\n"
        "    raise AssertionError('Expected SystemExit(0)')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
