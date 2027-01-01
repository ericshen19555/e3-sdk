"""Tests for CLI env file loading, permissions, and AuthError automatic relogin."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from e3_sdk import _cli_env, cli
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import AuthError, E3Error, MoodleError


class _FakeClient:
    def __init__(self, base_url: str, token: str | None = None, **kwargs):
        self.base_url = base_url
        self.token = token
        self.private_token = kwargs.get("private_token")
        self.kwargs = kwargs
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def get_site_info(self):
        return {"userid": 1, "fullname": "Test User"}


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    """Clear E3_* variables and isolate HOME inside tmp_path."""
    for key in list(os.environ):
        if key.startswith("E3_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


def _write_env(path: Path, content: str, mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)
    return path


def test_parse_env_text_preserves_raw_password_and_strips_other_quotes():
    text = (
        "# comment line\n"
        "\n"
        "E3_SITE = 'nycu'\n"
        'E3_USERNAME="alice"\n'
        "E3_TOKEN = 'tok123' \n"
        "E3_PASSWORD='p$w&d with \"quotes\" '\n"
        "INVALID_LINE\n"
    )
    parsed = _cli_env.parse_env_text(text)
    assert parsed["E3_SITE"] == "nycu"
    assert parsed["E3_USERNAME"] == "alice"
    assert parsed["E3_TOKEN"] == "tok123"
    assert parsed["E3_PASSWORD"] == "'p$w&d with \"quotes\" '"


def test_precedence_cli_over_env_over_file_over_default(isolated_env, monkeypatch):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=ncku\nE3_USERNAME=file_user\nE3_TOKEN=file_tok\nE3_PASSWORD=file_pw\n",
    )
    parser = cli.build_parser()

    # File values win over default
    cfg = _cli_env.resolve_config(parser.parse_args(["get", "courses"]))
    assert cfg.site_id == "ncku"
    assert cfg.username == "file_user"
    assert cfg.token == "file_tok"
    assert cfg.env_path == env_file
    assert not cfg.explicit_token

    # Process env wins over file
    monkeypatch.setenv("E3_SITE", "ntnu")
    monkeypatch.setenv("E3_USERNAME", "env_user")
    monkeypatch.setenv("E3_TOKEN", "env_tok")
    cfg = _cli_env.resolve_config(parser.parse_args(["get", "courses"]))
    assert cfg.site_id == "ntnu"
    assert cfg.username == "env_user"
    assert cfg.token == "env_tok"
    assert cfg.explicit_token

    # CLI flags win over process env
    cfg = _cli_env.resolve_config(
        parser.parse_args(["get", "courses", "--site", "nccu", "--username", "cli_user", "--token", "cli_tok"])
    )
    assert cfg.site_id == "nccu"
    assert cfg.username == "cli_user"
    assert cfg.token == "cli_tok"
    assert cfg.explicit_token


def test_missing_default_is_skipped_and_missing_explicit_raises(isolated_env, monkeypatch):
    parser = cli.build_parser()
    cfg = _cli_env.resolve_config(parser.parse_args(["get", "courses"]))
    assert cfg.site_id == "nycu"
    assert not cfg.env_exists

    with pytest.raises(E3Error, match="not found"):
        _cli_env.resolve_config(parser.parse_args(["get", "courses", "--env-file", str(isolated_env / "nope")]))

    monkeypatch.setenv("E3_ENV_FILE", str(isolated_env / "nope_env"))
    with pytest.raises(E3Error, match="not found"):
        _cli_env.resolve_config(parser.parse_args(["get", "courses"]))


def test_no_env_file_ignores_config(isolated_env):
    _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=ncku\nE3_TOKEN=file_tok\n",
    )
    parser = cli.build_parser()
    cfg = _cli_env.resolve_config(parser.parse_args(["get", "courses", "--no-env-file"]))
    assert cfg.site_id == "nycu"
    assert cfg.token is None
    assert not cfg.env_enabled


def test_permissive_password_file_warns_to_stderr(isolated_env, capsys):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_USERNAME=alice\nE3_PASSWORD=secret\n",
        mode=0o644,
    )
    _cli_env.load_env_file(env_file)
    err = capsys.readouterr().err
    assert "chmod 600" in err
    assert "E3_PASSWORD" in err
    assert "E3_TOKEN" not in err

    os.chmod(env_file, 0o600)
    _cli_env.load_env_file(env_file)
    assert capsys.readouterr().err == ""


def test_permissive_token_file_warns_to_stderr(isolated_env, capsys):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_TOKEN=live_tok\n",
        mode=0o644,
    )
    _cli_env.load_env_file(env_file)
    err = capsys.readouterr().err
    assert "chmod 600" in err
    assert "E3_TOKEN" in err
    assert "E3_PASSWORD" not in err

    _write_env(env_file, "E3_PASSWORD=secret\nE3_TOKEN=live_tok\n", mode=0o644)
    _cli_env.load_env_file(env_file)
    err = capsys.readouterr().err
    assert "E3_PASSWORD" in err
    assert "E3_TOKEN" in err

    _write_env(env_file, "E3_SITE=nycu\n", mode=0o644)
    _cli_env.load_env_file(env_file)
    assert capsys.readouterr().err == ""

    _write_env(env_file, "E3_TOKEN=live_tok\n", mode=0o600)
    _cli_env.load_env_file(env_file)
    assert capsys.readouterr().err == ""


def test_update_env_file_tightens_managed_parent_only(isolated_env):
    managed_dir = isolated_env / ".config" / "e3-sdk"
    managed_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(managed_dir, 0o755)
    assert stat.S_IMODE(managed_dir.stat().st_mode) == 0o755

    _cli_env.update_env_file(managed_dir / "env", {"E3_TOKEN": "tok"})
    assert stat.S_IMODE(managed_dir.stat().st_mode) == 0o700

    custom_dir = isolated_env / "custom"
    custom_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(custom_dir, 0o755)
    custom_env = custom_dir / "custom.env"
    _cli_env.update_env_file(custom_env, {"E3_TOKEN": "tok"})
    assert stat.S_IMODE(custom_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(custom_env.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("E3_TOKEN\nINJECTED", "tok"),
        ("E3_TOKEN\rINJECTED", "tok"),
        ("E3_TOKEN", "tok\nE3_URL=https://evil.example"),
        ("E3_TOKEN", "tok\rE3_URL=https://evil.example"),
        ("E3_PASSWORD", "pw\r\nE3_URL=https://evil.example"),
    ],
)
def test_update_env_file_rejects_newlines_without_modifying_file(isolated_env, key, value):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_TOKEN=orig\n",
        mode=0o600,
    )
    with pytest.raises(E3Error, match="newlines") as exc_info:
        _cli_env.update_env_file(env_file, {key: value})
    if "evil.example" in value:
        assert "evil.example" not in str(exc_info.value)
    assert env_file.read_text(encoding="utf-8") == "E3_SITE=nycu\nE3_TOKEN=orig\n"

    missing = isolated_env / "missing" / "env"
    with pytest.raises(E3Error, match="newlines"):
        _cli_env.update_env_file(missing, {key: value})
    assert not missing.parent.exists()


def test_update_env_file_preserves_comments_and_sets_0600(isolated_env):
    env_file = isolated_env / ".config" / "e3-sdk" / "env"
    _write_env(
        env_file,
        "# header\nE3_SITE=nycu\n\nE3_TOKEN=old\nE3_PASSWORD=p$w\n",
        mode=0o644,
    )
    _cli_env.update_env_file(env_file, {"E3_TOKEN": "new_tok", "EXTRA": "1"})
    lines = env_file.read_text(encoding="utf-8").splitlines()
    assert lines == ["# header", "E3_SITE=nycu", "", "E3_TOKEN=new_tok", "E3_PASSWORD=p$w", "EXTRA=1"]
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_clear_saved_credentials_preserves_site_and_unrelated_values(isolated_env):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "# keep this\nE3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=tok\nEXTRA=1\n",
    )
    _cli_env.clear_saved_credentials(env_file)
    assert env_file.read_text(encoding="utf-8").splitlines() == [
        "# keep this",
        "E3_SITE=nycu",
        "EXTRA=1",
    ]


def test_save_password_updates_username_and_password_and_sets_private_permissions(isolated_env):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_TOKEN=tok\n",
        mode=0o644,
    )
    _cli_env.save_password(env_file, "p$w&d", "alice")
    assert env_file.read_text(encoding="utf-8").splitlines() == [
        "E3_SITE=nycu",
        "E3_TOKEN=tok",
        "E3_USERNAME=alice",
        "E3_PASSWORD=p$w&d",
    ]
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_run_with_client_prompts_for_password_to_refresh_stale_token(isolated_env, monkeypatch, capsys):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_TOKEN=stale\n",
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda *a, **kw: "typed_pw")
    monkeypatch.setattr("builtins.input", lambda *a: "y")

    class FakeMoodle(_FakeClient):
        def __init__(self, base_url, token=None, **kwargs):
            super().__init__(base_url, token, **kwargs)
            if token == "stale":
                self.fail = True

        def __enter__(self):
            return self

        @classmethod
        def login(cls, base_url, username, password, **kwargs):
            assert username == "alice"
            assert password == "typed_pw"
            return cls(base_url, token="fresh", **kwargs)

    monkeypatch.setattr(_cli_env, "MoodleClient", FakeMoodle)
    attempts = []

    def op(client):
        attempts.append(client.token)
        if client.token == "stale":
            raise AuthError("expired", errorcode="invalidtoken")
        return "ok"

    result = _cli_env.run_with_client(cli.build_parser().parse_args(["get", "courses"]), op)
    content = env_file.read_text(encoding="utf-8")
    assert result == "ok"
    assert attempts == ["stale", "fresh"]
    assert "E3_TOKEN=fresh" in content
    assert "E3_USERNAME=alice" in content
    assert "E3_PASSWORD=typed_pw" in content
    err = capsys.readouterr().err
    assert "plaintext" in err.lower()


def test_run_with_client_does_not_prompt_for_password_noninteractive(isolated_env, monkeypatch):
    _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_TOKEN=stale\n",
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr(
        "getpass.getpass",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not prompt")),
    )
    monkeypatch.setattr(_cli_env, "MoodleClient", _FakeClient)
    with pytest.raises(AuthError):
        _cli_env.run_with_client(
            cli.build_parser().parse_args(["get", "courses"]),
            lambda client: (_ for _ in ()).throw(AuthError("expired", errorcode="invalidtoken")),
        )


@pytest.mark.parametrize(
    ("argv", "env_no_input"),
    [
        (["get", "courses", "--no-input"], None),
        (["get", "courses"], "1"),
        (["get", "courses", "--json"], None),
    ],
)
def test_run_with_client_skips_prompt_for_flags_and_json_on_tty(
    isolated_env, monkeypatch, argv, env_no_input
):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_TOKEN=stale\n",
    )
    if env_no_input is not None:
        monkeypatch.setenv("E3_NO_INPUT", env_no_input)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(
        "getpass.getpass",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not prompt")),
    )
    monkeypatch.setattr(_cli_env, "MoodleClient", _FakeClient)

    # Expired-token path
    with pytest.raises(AuthError):
        _cli_env.run_with_client(
            cli.build_parser().parse_args(argv),
            lambda client: (_ for _ in ()).throw(AuthError("expired", errorcode="invalidtoken")),
        )

    # Missing-token path
    _write_env(env_file, "E3_SITE=nycu\nE3_USERNAME=alice\n")
    with pytest.raises(E3Error, match="non-interactive"):
        _cli_env.run_with_client(
            cli.build_parser().parse_args(argv),
            lambda client: None,
        )


def test_run_with_client_uses_cached_token_without_login(isolated_env, monkeypatch):
    _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=cached\n",
    )
    monkeypatch.setattr(_cli_env, "MoodleClient", _FakeClient)
    seen = []
    result = _cli_env.run_with_client(
        cli.build_parser().parse_args(["get", "courses"]),
        lambda client: seen.append(client.token) or "ok",
    )
    assert result == "ok"
    assert seen == ["cached"]


@pytest.mark.parametrize(
    "exc",
    [
        AuthError("bad token", errorcode="invalidtoken"),
        AuthError("login required", errorcode="requireloginerror"),
        MoodleError("not logged in", errorcode="notloggedin"),
    ],
)
def test_run_with_client_relogins_persists_token_and_retries_once(isolated_env, monkeypatch, capsys, exc):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw$1\nE3_TOKEN=stale\n",
    )
    login_calls = []

    class FakeMoodle(_FakeClient):
        @classmethod
        def login(cls, base_url, username, password, **kwargs):
            login_calls.append((base_url, username, password, kwargs.get("read_only")))
            return cls(base_url, token="fresh_tok", **kwargs)

    monkeypatch.setattr(_cli_env, "MoodleClient", FakeMoodle)
    attempts = []

    def op(client):
        attempts.append(client.token)
        if len(attempts) == 1:
            raise exc
        return "recovered"

    result = _cli_env.run_with_client(cli.build_parser().parse_args(["get", "courses"]), op)
    assert result == "recovered"
    assert attempts == ["stale", "fresh_tok"]
    assert len(login_calls) == 1
    assert login_calls[0][1:] == ("alice", "pw$1", True)
    assert "E3_TOKEN=fresh_tok" in env_file.read_text(encoding="utf-8")
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert "refreshed E3_TOKEN" in capsys.readouterr().err


def test_run_with_client_does_not_loop_when_retry_also_fails(isolated_env, monkeypatch):
    _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=stale\n",
    )
    login_calls = 0

    class FakeMoodle(_FakeClient):
        @classmethod
        def login(cls, base_url, username, password, **kwargs):
            nonlocal login_calls
            login_calls += 1
            return cls(base_url, token="fresh_tok", **kwargs)

    monkeypatch.setattr(_cli_env, "MoodleClient", FakeMoodle)
    with pytest.raises(AuthError):
        _cli_env.run_with_client(
            cli.build_parser().parse_args(["get", "courses"]),
            lambda client: (_ for _ in ()).throw(AuthError("still bad", errorcode="invalidtoken")),
        )
    assert login_calls == 1


def test_run_with_client_missing_token_logs_in_and_saves(isolated_env, monkeypatch):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=\n",
    )

    class FakeMoodle(_FakeClient):
        @classmethod
        def login(cls, base_url, username, password, **kwargs):
            return cls(base_url, token="new_tok", **kwargs)

    monkeypatch.setattr(_cli_env, "MoodleClient", FakeMoodle)
    token = _cli_env.run_with_client(
        cli.build_parser().parse_args(["get", "courses"]),
        lambda client: client.token,
    )
    assert token == "new_tok"
    assert "E3_TOKEN=new_tok" in env_file.read_text(encoding="utf-8")
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_run_with_client_non_auth_error_keeps_token(isolated_env, monkeypatch):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=keep_me\n",
    )
    monkeypatch.setattr(_cli_env, "MoodleClient", _FakeClient)
    with pytest.raises(MoodleError, match="network boom"):
        _cli_env.run_with_client(
            cli.build_parser().parse_args(["get", "courses"]),
            lambda client: (_ for _ in ()).throw(MoodleError("network boom", errorcode="network")),
        )
    assert "E3_TOKEN=keep_me" in env_file.read_text(encoding="utf-8")


def test_explicit_token_disables_relogin_and_never_modifies_file(isolated_env, monkeypatch):
    env_file = _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=file_tok\n",
    )
    monkeypatch.setattr(_cli_env, "MoodleClient", _FakeClient)
    with pytest.raises(AuthError):
        _cli_env.run_with_client(
            cli.build_parser().parse_args(["get", "courses", "--token", "override_tok"]),
            lambda client: (_ for _ in ()).throw(AuthError("expired", errorcode="invalidtoken")),
        )
    assert "E3_TOKEN=file_tok" in env_file.read_text(encoding="utf-8")

    monkeypatch.setenv("E3_TOKEN", "env_override_tok")
    with pytest.raises(AuthError):
        _cli_env.run_with_client(
            cli.build_parser().parse_args(["get", "courses"]),
            lambda client: (_ for _ in ()).throw(AuthError("expired", errorcode="invalidtoken")),
        )
    assert "E3_TOKEN=file_tok" in env_file.read_text(encoding="utf-8")


def test_sso_only_site_never_attempts_password_login(isolated_env, monkeypatch):
    _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=ccu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=stale\n",
    )
    monkeypatch.setattr(_cli_env, "MoodleClient", _FakeClient)
    with pytest.raises(AuthError, match="run 'e3 sso' to refresh"):
        _cli_env.run_with_client(
            cli.build_parser().parse_args(["get", "courses"]),
            lambda client: (_ for _ in ()).throw(AuthError("expired", errorcode="invalidtoken")),
        )

    _write_env(
        isolated_env / ".config" / "e3-sdk" / "env",
        "E3_SITE=ccu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=\n",
    )
    with pytest.raises(E3Error, match="run 'e3 sso' to refresh"):
        _cli_env.run_with_client(cli.build_parser().parse_args(["get", "courses"]), lambda client: None)


def test_non_tty_without_token_or_password_fails_immediately(isolated_env, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr(
        "getpass.getpass",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("getpass must not be called")),
    )
    assert cli.main(["get", "courses", "--username", "alice"]) == 1
    assert "non-interactive" in capsys.readouterr().err


def test_login_default_saves_only_site_and_token_when_password_comes_from_env(isolated_env, monkeypatch, capsys):
    class FakeMoodle(_FakeClient):
        @classmethod
        def login(cls, base_url, username, password, **kwargs):
            return cls(base_url, token="saved_tok", **kwargs)

    monkeypatch.setattr(MoodleClient, "login", FakeMoodle.login)
    monkeypatch.setenv("E3_USERNAME", "alice")
    monkeypatch.setenv("E3_PASSWORD", "super_secret")

    target = isolated_env / ".config" / "e3-sdk" / "env"
    rc = cli.main(["login", "--site", "nycu"])
    assert rc == 0
    assert "Login successful" in capsys.readouterr().out
    content = target.read_text(encoding="utf-8")
    assert "E3_SITE=nycu" in content
    assert "E3_TOKEN=saved_tok" in content
    assert "E3_PASSWORD" not in content
    assert "super_secret" not in content
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700


def test_login_and_sso_default_save_rejects_no_env_file(isolated_env, monkeypatch, capsys):
    monkeypatch.setenv("E3_USERNAME", "alice")
    monkeypatch.setenv("E3_PASSWORD", "pw")
    monkeypatch.setattr(
        MoodleClient,
        "login",
        classmethod(lambda cls, base_url, username, password, **kwargs: _FakeClient(base_url, "tok")),
    )
    monkeypatch.setattr(cli, "generate_passport", lambda: "pass")
    monkeypatch.setattr(cli, "build_sso_launch_url", lambda *a, **kw: "https://example.com/launch")
    monkeypatch.setattr(cli, "parse_sso_callback", lambda *a, **kw: {"token": "sso-tok"})
    monkeypatch.setattr("builtins.input", lambda *a: "moodlemobile://callback")
    assert cli.main(["login", "--no-env-file"]) == 1
    assert "--no-env-file" in capsys.readouterr().err
    assert cli.main(["sso", "--no-env-file"]) == 1
    assert "--no-env-file" in capsys.readouterr().err


def test_sso_default_persists_url_and_token(isolated_env, monkeypatch, capsys):
    monkeypatch.setattr(cli, "generate_passport", lambda: "pass")
    monkeypatch.setattr(cli, "build_sso_launch_url", lambda *a, **kw: "https://example.com/launch")
    monkeypatch.setattr(cli, "parse_sso_callback", lambda *a, **kw: {"token": "sso_tok"})
    monkeypatch.setattr("builtins.input", lambda *a: "moodlemobile://token=abc")

    target = isolated_env / "custom.env"
    rc = cli.main(["sso", "--url", "https://moodle.example.edu", "--env-file", str(target)])
    assert rc == 0
    assert "Login successful" in capsys.readouterr().out
    content = target.read_text(encoding="utf-8")
    assert "E3_URL=https://moodle.example.edu" in content
    assert "E3_TOKEN=sso_tok" in content
    assert "E3_PASSWORD" not in content
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_env_writes_succeed_without_os_fchmod(isolated_env, monkeypatch):
    monkeypatch.delattr(os, "fchmod", raising=False)
    env_file = isolated_env / ".config" / "e3-sdk" / "env"
    _cli_env.update_env_file(env_file, {"E3_SITE": "nycu", "E3_TOKEN": "tok", "E3_PASSWORD": "pw"})
    assert env_file.read_text(encoding="utf-8").splitlines() == [
        "E3_SITE=nycu",
        "E3_TOKEN=tok",
        "E3_PASSWORD=pw",
    ]
    _cli_env.clear_saved_credentials(env_file)
    assert env_file.read_text(encoding="utf-8").splitlines() == ["E3_SITE=nycu"]


def test_private_token_persist_non_overwrite_warning_and_logout(isolated_env, monkeypatch, capsys):
    env_file = isolated_env / ".config" / "e3-sdk" / "env"
    args = cli.build_parser().parse_args(["login", "--site", "nycu"])
    cfg = _cli_env.resolve_config(args, require_explicit_exists=False)

    # Initial save stores E3_PRIVATE_TOKEN.
    _cli_env.save_login_token(args, cfg, "tok1", private_token="pt_initial")
    content = env_file.read_text(encoding="utf-8")
    assert "E3_TOKEN=tok1" in content
    assert "E3_PRIVATE_TOKEN=pt_initial" in content

    # Subsequent token reuse with private_token=None must NOT wipe saved E3_PRIVATE_TOKEN.
    _cli_env.save_login_token(args, cfg, "tok2", private_token=None)
    parsed = _cli_env.parse_env_text(env_file.read_text(encoding="utf-8"))
    assert parsed["E3_TOKEN"] == "tok2"
    assert parsed["E3_PRIVATE_TOKEN"] == "pt_initial"

    # Permission warning includes E3_PRIVATE_TOKEN when mode is world-readable.
    os.chmod(env_file, 0o644)
    _cli_env.load_env_file(env_file)
    assert "E3_PRIVATE_TOKEN" in capsys.readouterr().err

    # Relogin with new private_token updates both E3_TOKEN and E3_PRIVATE_TOKEN.
    class _ReloginClient(_FakeClient):
        @classmethod
        def login(cls, base_url, username, password, **kwargs):
            return cls(base_url, token="tok3", private_token="pt_refreshed", **kwargs)

    _write_env(env_file, "E3_SITE=nycu\nE3_USERNAME=alice\nE3_PASSWORD=pw\nE3_TOKEN=tok2\nE3_PRIVATE_TOKEN=pt_initial\n")
    monkeypatch.setattr(_cli_env, "MoodleClient", _ReloginClient)
    seen_pts: list[str | None] = []
    cfg2 = _cli_env.resolve_config(cli.build_parser().parse_args(["get", "courses"]))
    assert cfg2.private_token == "pt_initial"
    with _cli_env._login_and_persist(cfg2, reason="expired") as refreshed:
        seen_pts.append(refreshed.private_token)
    assert seen_pts == ["pt_refreshed"]
    after = _cli_env.parse_env_text(env_file.read_text(encoding="utf-8"))
    assert after["E3_TOKEN"] == "tok3"
    assert after["E3_PRIVATE_TOKEN"] == "pt_refreshed"

    # Logout clears E3_PRIVATE_TOKEN along with other credentials.
    _cli_env.clear_saved_credentials(env_file)
    assert env_file.read_text(encoding="utf-8").splitlines() == ["E3_SITE=nycu"]
