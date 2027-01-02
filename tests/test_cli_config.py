"""Tests for unified commented ``config.toml``, ``e3 config show/edit``, and error handling."""

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path
from types import SimpleNamespace

from e3_sdk import cli
from e3_sdk._cli_browser import BrowserState, _build_frame_rows
from e3_sdk._cli_config import (
    CONFIG_SCHEMA,
    default_config_path,
    load_config_lenient,
    render_default_config_template,
)
from e3_sdk._cli_vfs import VfsNode
from e3_sdk.archive import ArchiveReport


def test_default_config_template_is_valid_and_comments_optional_keys():
    rendered = render_default_config_template()
    parsed = tomllib.loads(rendered)
    # Without an explicit output_dir, all keys remain commented out.
    assert parsed == {
        "archive": {},
        "tui": {},
        "update": {},
    }
    assert '# output_dir = "/path/to/e3-archive"' in rendered
    assert "# max_workers = 4" in rendered
    assert "# copy_text_default = \"content\"" in rendered
    assert "# check = true" in rendered
    assert ".git/e3-archive-policy.toml" in rendered
    assert "e3 config show --default" in rendered

    with_output = render_default_config_template(output_dir="/tmp/custom-arch")
    assert tomllib.loads(with_output) == {
        "archive": {"output_dir": "/tmp/custom-arch"},
        "tui": {},
        "update": {},
    }

    with_excludes = render_default_config_template(
        output_dir="/tmp/custom-arch",
        exclude_course_ids=[303, 101],
    )
    assert tomllib.loads(with_excludes) == {
        "archive": {"output_dir": "/tmp/custom-arch", "exclude_course_ids": [101, 303]},
        "tui": {},
        "update": {},
    }


def test_config_show_default_and_active_table_and_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for key in (
        "E3_COPY_MAX_MB",
        "E3_COPY_CACHE_MB",
        "E3_COPY_TEXT_DEFAULT",
        "E3_COPY_EXT_RULES",
        "E3_COPY_ON_DOWNLOAD",
        "E3_OPEN_ON_DOWNLOAD",
        "E3_LINK_AUTO_EXPAND",
        "E3_LINK_EXIT_ON_OPEN",
        "E3_BROWSER_AUTOLOGIN",
        "E3_BROWSER_AUTOLOGIN_COOLDOWN",
        "E3_NO_UPDATE_CHECK",
    ):
        monkeypatch.delenv(key, raising=False)

    assert cli.main(["config", "show", "--default"]) == 0
    default_out = capsys.readouterr().out
    assert tomllib.loads(default_out) == {"archive": {}, "tui": {}, "update": {}}
    assert '# output_dir = "/path/to/e3-archive"' in default_out

    assert cli.main(["config", "show", "--default", "--json"]) == 0
    schema_json = json.loads(capsys.readouterr().out)
    assert len(schema_json) == len(CONFIG_SCHEMA) == 29
    by_default_key = {item["key"]: item for item in schema_json}
    assert by_default_key["archive.output_dir"]["default"] is None
    assert by_default_key["tui.download_dir"]["default"] is None

    # Missing config file shows defaults (and archive.output_dir as unset)
    assert cli.main(["config", "show"]) == 0
    missing_out = capsys.readouterr().out
    assert "not created" in missing_out
    assert "(unset)" in missing_out
    assert "archive.max_workers" in missing_out
    assert "update.check" in missing_out

    assert cli.main(["config", "show", "--json"]) == 0
    missing_payload = json.loads(capsys.readouterr().out)
    missing_by_key = {item["key"]: item for item in missing_payload["entries"]}
    assert missing_by_key["archive.output_dir"]["value"] is None
    assert missing_by_key["archive.output_dir"]["source"] == "unset"

    # Present config file + process env override
    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(
        '[archive]\noutput_dir = "/tmp/arch"\ninclude_mail = true\n'
        "[tui]\ncopy_max_mb = 80\n"
        "[update]\ncheck = false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("E3_COPY_MAX_MB", "120")

    assert cli.main(["config", "show", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["exists"] is True
    by_key = {item["key"]: item for item in payload["entries"]}
    assert by_key["archive.output_dir"]["value"] == "/tmp/arch"
    assert by_key["archive.include_mail"]["value"] is True
    assert by_key["archive.include_mail"]["source"] == "config.toml"
    assert by_key["tui.copy_max_mb"]["value"] == 120
    assert by_key["tui.copy_max_mb"]["source"] == "env (E3_COPY_MAX_MB)"
    assert by_key["update.check"]["value"] is False

    # Falsy E3_NO_UPDATE_CHECK must not override [update] check = false
    monkeypatch.setenv("E3_NO_UPDATE_CHECK", "0")
    assert cli.main(["config", "show", "--json"]) == 0
    by_key_falsy = {item["key"]: item for item in json.loads(capsys.readouterr().out)["entries"]}
    assert by_key_falsy["update.check"]["value"] is False
    assert by_key_falsy["update.check"]["source"] == "config.toml"

    # Truthy E3_NO_UPDATE_CHECK overrides [update] check = true
    cfg_path.write_text("[update]\ncheck = true\n", encoding="utf-8")
    monkeypatch.setenv("E3_NO_UPDATE_CHECK", "1")
    assert cli.main(["config", "show", "--json"]) == 0
    by_key_truthy = {item["key"]: item for item in json.loads(capsys.readouterr().out)["entries"]}
    assert by_key_truthy["update.check"]["value"] is False
    assert by_key_truthy["update.check"]["source"] == "env (E3_NO_UPDATE_CHECK)"


def test_config_show_explicit_missing_fails(tmp_path, capsys):
    missing = tmp_path / "does-not-exist.toml"
    assert cli.main(["config", "show", "--config", str(missing)]) == 1
    assert "Config file not found" in capsys.readouterr().err


def test_config_edit_seeds_commented_template_and_preserves_existing(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("VISUAL", "")
    monkeypatch.setenv("EDITOR", "code --wait")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.main(["config", "edit"]) == 0
    cfg_path = default_config_path()
    assert cfg_path.exists()
    assert calls == [["code", "--wait", str(cfg_path)]]
    text = cfg_path.read_text(encoding="utf-8")
    assert '# output_dir = "/path/to/e3-archive"' in text
    assert "# max_workers = 4" in text
    assert tomllib.loads(text) == {
        "archive": {},
        "tui": {},
        "update": {},
    }
    assert not load_config_lenient(cfg_path).issues


def test_config_edit_does_not_overwrite_corrupted_file_and_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("VISUAL", "")
    monkeypatch.setenv("EDITOR", "fake-editor")
    cfg_path = tmp_path / "bad.toml"
    broken = "[archive\n# keep my comment\nbroken = ["
    cfg_path.write_text(broken, encoding="utf-8")
    seen_before = []

    def fake_run(cmd, **kw):
        seen_before.append(Path(cmd[-1]).read_text(encoding="utf-8"))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.main(["config", "edit", "--config", str(cfg_path)]) == 1
    assert seen_before == [broken]
    err = capsys.readouterr().err
    assert "error:" in err
    assert "Invalid config" in err


def test_config_partial_fallback_and_cli_error_reporting(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(
        "[archive]\n"
        "max_workers = 0\n"
        "include_mail = true\n"
        "[tui]\n"
        "copy_max_mb = \"oops\"\n"
        "copy_ext_rules = { \".md\" = \"content\", \".bad\" = \"nope\" }\n"
        "[bogus]\n"
        "x = 1\n",
        encoding="utf-8",
    )

    loaded = load_config_lenient()
    assert loaded.raw_valid is True
    assert loaded.sections["archive"] == {"include_mail": True}
    assert loaded.sections["tui"] == {"copy_ext_rules": {".md": "content"}}
    assert len(loaded.issues) >= 4

    assert cli.main(["config", "show", "--json"]) == 0
    captured = capsys.readouterr()
    assert "error:" in captured.err
    payload = json.loads(captured.out)
    by_key = {item["key"]: item for item in payload["entries"]}
    assert by_key["archive.max_workers"]["value"] == 4
    assert by_key["archive.max_workers"]["source"] == "default (fallback)"
    assert by_key["archive.include_mail"]["value"] is True

    # e3 archive fails fast on [archive] validation errors without touching client/fs
    called = False

    def unexpected(*a, **kw):
        nonlocal called
        called = True
        raise AssertionError("archive must not run on invalid [archive] config")

    monkeypatch.setattr(cli, "run_with_client", unexpected)
    monkeypatch.setattr(cli, "run_archive_with_ui", unexpected)
    assert cli.main(["archive", "--quiet"]) == 1
    err = capsys.readouterr().err
    assert "error:" in err
    assert "Invalid [archive] config" in err
    assert "max_workers" in err
    assert called is False
    assert not (tmp_path / "e3-archive").exists()


def test_archive_requires_explicit_output_dir_without_fallback(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)

    def unexpected(*a, **kw):
        raise AssertionError("archive must not run without output_dir")

    monkeypatch.setattr(cli, "run_with_client", unexpected)
    monkeypatch.setattr(cli, "run_archive_with_ui", unexpected)

    assert cli.main(["archive", "--quiet"]) == 1
    err = capsys.readouterr().err
    assert "e3 archive init" in err
    assert "--output" in err
    assert not (tmp_path / "e3-archive").exists()


def test_archive_legacy_toml_and_unset_output_dir_fail_fast(tmp_path, monkeypatch, capsys):
    from e3_sdk.archive.config import default_archive_config_path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    legacy = default_archive_config_path()
    legacy.parent.mkdir(parents=True)
    legacy.write_text('[archive]\noutput_dir = "/tmp/old"\n', encoding="utf-8")

    def unexpected(*a, **kw):
        raise AssertionError("archive must not fall back to ./e3-archive")

    monkeypatch.setattr(cli, "run_with_client", unexpected)
    monkeypatch.setattr(cli, "run_archive_with_ui", unexpected)

    # Legacy archive.toml only
    assert cli.main(["archive", "--quiet"]) == 1
    err = capsys.readouterr().err
    assert "warning:" in err
    assert "archive.toml" in err
    assert "Migrate your settings from archive.toml" in err
    assert not (tmp_path / "e3-archive").exists()

    # Legacy archive.toml alongside commented config.toml lacking output_dir
    cfg_path = default_config_path()
    cfg_path.write_text(render_default_config_template(), encoding="utf-8")
    assert cli.main(["archive", "--quiet"]) == 1
    err = capsys.readouterr().err
    assert "warning:" in err
    assert "archive.toml" in err
    assert "Migrate your settings from archive.toml" in err
    assert not (tmp_path / "e3-archive").exists()


def test_archive_fails_fast_on_toml_syntax_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text("[archive\nbroken", encoding="utf-8")

    def unexpected(*a, **kw):
        raise AssertionError("archive must not run on broken TOML syntax")

    monkeypatch.setattr(cli, "run_with_client", unexpected)
    monkeypatch.setattr(cli, "run_archive_with_ui", unexpected)

    assert cli.main(["archive", "--quiet"]) == 1
    err = capsys.readouterr().err
    assert "Invalid config" in err
    assert "e3 config edit" in err
    assert not (tmp_path / "e3-archive").exists()


def test_archive_warns_on_invalid_tui_section_but_runs_valid_archive(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    out_dir = tmp_path / "real-archive"
    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(
        f'[archive]\noutput_dir = "{out_dir}"\ninclude_mail = true\n'
        '[tui]\ncopy_max_mb = "oops"\n',
        encoding="utf-8",
    )

    seen = []
    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(object()))
    monkeypatch.setattr(
        cli,
        "run_archive_with_ui",
        lambda client, options, **kw: (seen.append(options), ArchiveReport(options.output_dir))[1],
    )

    assert cli.main(["archive", "--quiet"]) == 0
    err = capsys.readouterr().err
    assert "error:" in err
    assert "copy_max_mb" in err
    assert len(seen) == 1
    assert seen[0].output_dir == out_dir
    assert seen[0].include_mail is True


def test_archive_explicit_config_requires_output_dir_unless_flag_passed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    cfg_path = tmp_path / "custom.toml"
    cfg_path.write_text("[archive]\ninclude_mail = true\n", encoding="utf-8")

    seen = []
    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(object()))
    monkeypatch.setattr(
        cli,
        "run_archive_with_ui",
        lambda client, options, **kw: (seen.append(options), ArchiveReport(options.output_dir))[1],
    )

    assert cli.main(["archive", "--config", str(cfg_path), "--quiet"]) == 1
    err = capsys.readouterr().err
    assert f"No archive output_dir configured in {cfg_path}" in err
    assert "--output" in err
    assert seen == []
    assert not (tmp_path / "e3-archive").exists()

    explicit_out = tmp_path / "override-archive"
    assert cli.main(["archive", "--config", str(cfg_path), "--output", str(explicit_out), "--quiet"]) == 0
    assert len(seen) == 1
    assert seen[0].output_dir == explicit_out
    assert seen[0].include_mail is True


def test_cli_non_config_command_reports_corrupted_config_before_running(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text("[archive\nbroken", encoding="utf-8")

    assert cli.main(["sites"]) == 0
    captured = capsys.readouterr()
    assert "nycu" in captured.out
    assert "error:" in captured.err


def test_legacy_archive_toml_emits_soft_warning_without_dual_config(tmp_path, monkeypatch, capsys):
    from e3_sdk.archive.config import default_archive_config_path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    legacy = default_archive_config_path()
    legacy.parent.mkdir(parents=True)
    legacy.write_text('[archive]\noutput_dir = "/tmp/old"\n', encoding="utf-8")

    # Non-config command warns softly
    assert cli.main(["sites"]) == 0
    err = capsys.readouterr().err
    assert "warning:" in err
    assert "archive.toml" in err
    assert not default_config_path().exists()

    # e3 config show warns softly without loading archive.toml
    assert cli.main(["config", "show", "--json"]) == 0
    captured = capsys.readouterr()
    assert "warning:" in captured.err
    payload = json.loads(captured.out)
    assert payload["exists"] is False

    # e3 config edit warns and refuses to create a dual config.toml
    called = False
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not launch editor")))
    assert cli.main(["config", "edit"]) == 0
    assert "warning:" in capsys.readouterr().err
    assert not default_config_path().exists()
    assert called is False


def test_tui_status_error_level_renders_red_sticky_and_open_passes_startup_error(
    tmp_path, monkeypatch, capsys
):
    from rich.console import Console

    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [])
    state = BrowserState(root=root)
    state.set_status("Config error in config.toml: bad value", kind="sticky", level="error")
    assert state.status_kind == "sticky"
    assert state.status_level == "error"

    console = Console(force_terminal=True, color_system="standard", width=80, height=24)
    res = _build_frame_rows(state, console, size=(80, 24))
    rows = res.rows
    joined = "\n".join(rows)
    assert "Config error in config.toml: bad value" in joined
    assert "\x1b[1;31m" in joined  # bold red ANSI SGR

    state.clear_status()
    assert state.status_level == "normal"

    # Fatal startup failure (non-TTY) reports config error in red before raising E3Error
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text("[archive\nbroken", encoding="utf-8")
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    assert cli.main(["open"]) == 1
    err = capsys.readouterr().err
    assert "Config error" in err
    assert "Interactive browser requires a TTY" in err

    # Successful launch passes startup_error to run_browser instead of printing to stderr
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(object()))
    monkeypatch.setattr(cli, "build_workspace_root", lambda *a, **kw: root)
    captured_kwargs = {}

    def fake_run_browser(client, r, **kw):
        captured_kwargs.update(kw)
        return 0

    monkeypatch.setattr(cli, "run_browser", fake_run_browser)
    assert cli.main(["open"]) == 0
    assert "Config error in config.toml" in captured_kwargs["startup_error"]
    assert capsys.readouterr().err == ""


def test_tui_link_config_defaults_toml_and_env_overrides(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("E3_LINK_AUTO_EXPAND", raising=False)
    monkeypatch.delenv("E3_LINK_EXIT_ON_OPEN", raising=False)

    assert cli.main(["config", "show", "--json"]) == 0
    by_key = {item["key"]: item for item in json.loads(capsys.readouterr().out)["entries"]}
    assert by_key["tui.link_auto_expand"]["value"] is False
    assert by_key["tui.link_exit_on_open"]["value"] is False

    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(
        "[tui]\nlink_auto_expand = true\nlink_exit_on_open = true\n",
        encoding="utf-8",
    )
    assert cli.main(["config", "show", "--json"]) == 0
    by_key_toml = {item["key"]: item for item in json.loads(capsys.readouterr().out)["entries"]}
    assert by_key_toml["tui.link_auto_expand"]["value"] is True
    assert by_key_toml["tui.link_auto_expand"]["source"] == "config.toml"
    assert by_key_toml["tui.link_exit_on_open"]["value"] is True
    assert by_key_toml["tui.link_exit_on_open"]["source"] == "config.toml"

    monkeypatch.setenv("E3_LINK_AUTO_EXPAND", "0")
    monkeypatch.setenv("E3_LINK_EXIT_ON_OPEN", "false")
    assert cli.main(["config", "show", "--json"]) == 0
    by_key_env = {item["key"]: item for item in json.loads(capsys.readouterr().out)["entries"]}
    assert by_key_env["tui.link_auto_expand"]["value"] is False
    assert by_key_env["tui.link_auto_expand"]["source"] == "env (E3_LINK_AUTO_EXPAND)"
    assert by_key_env["tui.link_exit_on_open"]["value"] is False
    assert by_key_env["tui.link_exit_on_open"]["source"] == "env (E3_LINK_EXIT_ON_OPEN)"


def test_tui_browser_autologin_config_defaults_floor_and_env(tmp_path, monkeypatch, capsys):
    from e3_sdk._cli_clipboard import load_browse_copy_config
    from e3_sdk._cli_config import load_config_lenient

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("E3_BROWSER_AUTOLOGIN", raising=False)
    monkeypatch.delenv("E3_BROWSER_AUTOLOGIN_COOLDOWN", raising=False)

    assert cli.main(["config", "show", "--json"]) == 0
    by_key = {item["key"]: item for item in json.loads(capsys.readouterr().out)["entries"]}
    assert by_key["tui.browser_autologin"]["value"] is True
    assert by_key["tui.browser_autologin_cooldown"]["value"] == 1800

    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(
        "[tui]\nbrowser_autologin = false\nbrowser_autologin_cooldown = 120\n",
        encoding="utf-8",
    )
    loaded = load_config_lenient(cfg_path)
    assert loaded.sections["tui"]["browser_autologin"] is False
    assert "browser_autologin_cooldown" not in loaded.sections["tui"]
    assert any("tui.browser_autologin_cooldown" in iss.location and "360" in iss.message for iss in loaded.issues)

    # Env override clamps cooldown >= 360 in BrowseCopyConfig.
    cc = load_browse_copy_config(
        toml_values={"browser_autologin": True},
        environ={"E3_BROWSER_AUTOLOGIN": "1", "E3_BROWSER_AUTOLOGIN_COOLDOWN": "60"},
    )
    assert cc.browser_autologin is True
    assert cc.browser_autologin_cooldown == 360


def test_tui_open_file_default_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    import json

    from e3_sdk import cli
    from e3_sdk._cli_clipboard import load_browse_copy_config
    from e3_sdk._cli_config import default_config_path, load_config_lenient

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("E3_OPEN_FILE_DEFAULT", raising=False)

    assert cli.main(["config", "show", "--json"]) == 0
    by_key = {item["key"]: item for item in json.loads(capsys.readouterr().out)["entries"]}
    assert by_key["tui.open_file_default"]["value"] == "browser"

    cfg_path = default_config_path()
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text('[tui]\nopen_file_default = "local"\n', encoding="utf-8")
    loaded = load_config_lenient(cfg_path)
    assert loaded.sections["tui"]["open_file_default"] == "local"
    assert not loaded.issues

    cc = load_browse_copy_config(
        toml_values={"open_file_default": "local"},
        environ={"E3_OPEN_FILE_DEFAULT": "browser"},
    )
    assert cc.open_file_default == "browser"
