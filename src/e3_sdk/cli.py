# Copyright (c) 2026 e3-sdk Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Headless CLI entrypoint (``e3``) for NYCU E3 and compatible Moodle sites."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path
from typing import Any

from e3_sdk import _cli_env
from e3_sdk._cli_env import resolve_config, run_with_client, save_login_token
from e3_sdk._cli_ui import (
    render_archive_summary,
    render_calendar,
    render_courses,
    render_json_pretty,
    render_mail,
    render_message,
    render_sites,
    run_archive_with_ui,
)
from e3_sdk.completion import SHELLS, candidates, shell_script
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error
from e3_sdk.core.guard import assert_read_only
from e3_sdk.core.sites import BUILTIN_SITES, DEFAULT_MOODLE_URL
from e3_sdk.core.sso import (
    SsoCallbackServer,
    build_sso_launch_url,
    generate_passport,
    parse_sso_callback,
)
from e3_sdk.domains.courses import get_enrolled_courses, parse_course
from e3_sdk.domains.mail import list_mail
from e3_sdk.domains.notifications import get_action_events, get_upcoming_events


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_sites(_args: argparse.Namespace) -> int:
    render_sites(BUILTIN_SITES)
    return 0


def _cmd_login(args: argparse.Namespace) -> int:
    config = resolve_config(args, require_explicit_exists=False)
    base_url = config.base_url
    username = config.username
    if not username:
        if not sys.stdin.isatty():
            raise E3Error(
                "No username available in non-interactive mode. "
                "Pass --username or set E3_USERNAME."
            )
        username = input(f"Username ({base_url}): ").strip()
    password = config.password if not args.prompt_password else None
    password_entered_interactively = False
    if not password:
        if not sys.stdin.isatty():
            raise E3Error(
                "No password available in non-interactive mode. "
                "Configure ~/.config/e3-sdk/env or set E3_PASSWORD."
            )
        password = getpass.getpass(f"Password for {username}: ")
        password_entered_interactively = True
    with MoodleClient.login(base_url, username, password, service=args.service) as client:
        assert client.token is not None
        if args.print_token:
            if args.json:
                raise E3Error("--print-token cannot be combined with --json.")
            print(client.token)
        elif not args.no_save:
            saved_path = save_login_token(args, config, client.token)
            if args.json:
                info = client.get_site_info()
                _print_json(
                    {
                        "base_url": client.base_url,
                        "userid": info.get("userid"),
                        "fullname": info.get("fullname"),
                        "saved_to": str(saved_path),
                    }
                )
            else:
                render_message(
                    f"Login successful for {config.site_id or base_url}. Saved token to {saved_path}.",
                    level="success",
                )
            if password_entered_interactively:
                _cli_env.offer_password_save(
                    config,
                    username,
                    password,
                    interactive=True,
                )
        elif args.json:
            info = client.get_site_info()
            _print_json(
                {
                    "base_url": client.base_url,
                    "userid": info.get("userid"),
                    "fullname": info.get("fullname"),
                }
            )
        else:
            render_message(
                f"Login successful for {config.site_id or base_url}. Token was not saved.",
                level="success",
            )
    return 0


def _cmd_sso(args: argparse.Namespace) -> int:
    config = resolve_config(args, require_explicit_exists=False)
    base_url = config.base_url
    passport = generate_passport()
    launch_url = build_sso_launch_url(base_url, passport, service=args.service)
    output = sys.stderr if args.print_token else sys.stdout
    print("Open this URL in your browser to sign in via SSO:", file=output)
    print(f"  {launch_url}", file=output)

    if args.listen:
        with SsoCallbackServer(port=args.port) as server:
            print(
                f"Listening locally on port {server.port} (timeout {args.timeout:.0f}s)...",
                file=output,
            )
            callback_url = server.wait(timeout=args.timeout)
    else:
        prompt = "Paste the redirect callback URL (moodlemobile://token=...): "
        if args.print_token:
            print(prompt, file=sys.stderr)
        callback_url = input(prompt if not args.print_token else "").strip()

    creds = parse_sso_callback(callback_url, base_url, passport)
    if args.print_token:
        if args.json:
            raise E3Error("--print-token cannot be combined with --json.")
        print(creds["token"])
    elif not args.no_save:
        saved_path = save_login_token(args, config, creds["token"])
        if args.json:
            _print_json({"base_url": base_url, "saved_to": str(saved_path)})
        else:
            render_message(f"Login successful for {config.site_id or base_url}. Saved token to {saved_path}.", level="success")
    elif args.json:
        _print_json({"base_url": base_url, "saved": False})
    else:
        render_message(f"Login successful for {config.site_id or base_url}. Token was not saved.", level="success")
    return 0


def _cmd_auth_status(args: argparse.Namespace) -> int:
    config = resolve_config(args)
    if not config.env_enabled:
        print(f"Site: {config.site_id or config.base_url}\nLocal credential storage: disabled")
        return 0
    print(f"Site: {config.site_id or config.base_url}")
    print(f"Config file: {config.env_path}")
    print(f"Token: {'saved' if config.saved_token else 'not saved'}")
    print(f"Password: {'saved' if config.saved_password else 'not saved'}")
    return 0


def _cmd_auth_logout(args: argparse.Namespace) -> int:
    env_path, env_enabled = _cli_env.resolve_env_path(args, require_explicit_exists=False)
    if not env_enabled or env_path is None:
        print("Local credential storage is disabled; no saved credentials were changed.")
        return 0
    _cli_env.clear_saved_credentials(env_path)
    print(f"Logged out. Cleared token, username, and password from {env_path}.")
    return 0


def _cmd_courses(args: argparse.Namespace) -> int:
    raw = run_with_client(
        args,
        lambda client: get_enrolled_courses(
            client,
            include_test_zone=args.include_test_zone,
            strip_images=True,
        ),
    )
    parsed = [parse_course(c) for c in raw]
    if args.json:
        _print_json(
            [
                {
                    "id": c.id,
                    "shortname": c.shortname,
                    "term": c.term,
                    "code": c.code,
                    "display_title": c.display_title,
                    "archive_path": c.archive_path,
                    "is_test_zone": c.is_test_zone,
                }
                for c in parsed
            ]
        )
    else:
        render_courses(parsed)
    return 0


def _cmd_archive(args: argparse.Namespace) -> int:
    from e3_sdk.archive.config import load_archive_config
    from e3_sdk.archive.exporter import ArchiveOptions

    try:
        settings = load_archive_config(args.config) if args.config else {}
    except ValueError as exc:
        raise E3Error(str(exc)) from exc
    include_ids = settings.pop("include_course_ids", None)
    exclude_ids = settings.pop("exclude_course_ids", [])
    if args.course_id is not None:
        include_ids = args.course_id
    exclude_ids = list(dict.fromkeys([*exclude_ids, *(args.exclude_course_id or [])]))
    if any(cid <= 0 for cid in [*(include_ids or []), *exclude_ids]):
        raise E3Error("Course IDs must be positive integers.")
    if args.output is not None:
        settings["output_dir"] = Path(args.output)
    settings.setdefault("output_dir", Path("./archive"))
    if args.workers is not None:
        if args.workers < 1:
            raise E3Error("Workers must be a positive integer.")
        settings["max_workers"] = args.workers
    if args.commit_locale is not None:
        settings["commit_locale"] = args.commit_locale
    for flag, option, value in (
        (args.full, "incremental", False),
        (args.overwrite_files, "skip_existing_files", False),
        (args.include_test_zone, "include_test_zone", True),
        (args.include_mail, "include_mail", True),
        (args.no_site_news, "include_site_news", False),
        (args.no_quizzes, "include_quizzes", False),
        (args.no_grades, "include_grades", False),
        (args.no_teaching, "include_teaching", False),
        (args.no_git, "git_commit", False),
    ):
        if flag:
            settings[option] = value
    options = ArchiveOptions(
        **settings,
        course_ids=include_ids,
        exclude_course_ids=exclude_ids,
        progress_callback=None if args.quiet else lambda msg: print(msg, file=sys.stderr),
    )
    report = run_with_client(
        args,
        lambda client: run_archive_with_ui(client, options, quiet=args.quiet, json_output=args.json),
    )

    if args.json:
        _print_json(
            {
                "output_dir": str(report.output_dir),
                "courses_processed": report.courses_processed,
                "courses_skipped_unchanged": report.courses_skipped_unchanged,
                "files_downloaded": report.files_downloaded,
                "files_skipped": report.files_skipped,
                "files_failed": report.files_failed,
                "supervideos_skipped": report.supervideos_skipped,
                "commits": report.commits,
                "warnings": report.warnings,
            }
        )
    else:
        render_archive_summary(report)
    return 0 if report.files_failed == 0 else 1


def _cmd_ws(args: argparse.Namespace) -> int:
    assert_read_only(args.wsfunction)
    params: dict[str, Any] = {}
    for pair in args.params:
        if "=" not in pair:
            raise E3Error(f"Expected key=value parameter, got {pair!r}")
        key, value = pair.split("=", 1)
        params[key] = value
    result = run_with_client(args, lambda client: client.call(args.wsfunction, params))
    render_json_pretty(result)
    return 0


def _cmd_mail(args: argparse.Namespace) -> int:
    result = run_with_client(
        args,
        lambda client: list_mail(client, folder=args.folder, limit=args.limit, plugin=args.plugin),
    )
    serializable = {
        **result,
        "messages": [m.to_dict() if hasattr(m, "to_dict") else m for m in result.get("messages", [])],
    }
    if args.json:
        _print_json(serializable)
    else:
        render_mail(result)
    return 0


def _cmd_calendar(args: argparse.Namespace) -> int:
    data = run_with_client(
        args,
        lambda client: (
            get_upcoming_events(client, strip_course_images=True)
            if args.upcoming
            else get_action_events(client, limit=args.limit)
        ),
    )
    if args.json:
        _print_json(data)
    else:
        render_calendar(data, upcoming=args.upcoming)
    return 0


def _add_site_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--site", help="Built-in site ID (default: nycu or E3_SITE)")
    parser.add_argument("--url", help=f"Custom HTTPS Moodle base URL (e.g. {DEFAULT_MOODLE_URL})")
    parser.add_argument(
        "--env-file",
        type=Path,
        help="Path to env config file (default: ~/.config/e3-sdk/env or E3_ENV_FILE)",
    )
    parser.add_argument(
        "--no-env-file",
        action="store_true",
        help="Ignore local env config file",
    )


def _add_auth_args(parser: argparse.ArgumentParser) -> None:
    _add_site_args(parser)
    parser.add_argument("--token", help="Moodle mobile token (or E3_TOKEN env)")
    parser.add_argument("--username", help="Username for token login (or E3_USERNAME env)")


def _cmd_completion(args: argparse.Namespace) -> int:
    print(shell_script(args.shell), end="")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="e3",
        description="Headless, read-only SDK CLI for NYCU E3 and compatible Moodle systems.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_completion = sub.add_parser("completion", help="Print a shell completion script")
    p_completion.add_argument("shell", choices=SHELLS, help="Shell to configure")
    p_completion.set_defaults(func=_cmd_completion)

    p_sites = sub.add_parser("sites", help="List built-in university Moodle presets")
    p_sites.set_defaults(func=_cmd_sites)

    p_login = sub.add_parser("login", help="Exchange username/password for a Moodle token")
    _add_site_args(p_login)
    p_login.add_argument("--username", help="Account username")
    p_login.add_argument("--service", default="moodle_mobile_app", help="Moodle WS service name")
    p_login.add_argument("--prompt-password", action="store_true", help="Ignore E3_PASSWORD and prompt")
    p_login.add_argument("--no-save", action="store_true", help="Do not persist token or site settings")
    p_login.add_argument("--print-token", action="store_true", help="Print only the token and do not persist credentials")
    p_login.add_argument("--json", action="store_true", help="Output JSON with site user info (without token)")
    p_login.set_defaults(func=_cmd_login)

    p_sso = sub.add_parser("sso", help="Authenticate via Moodle SSO launch flow")
    _add_site_args(p_sso)
    p_sso.add_argument("--service", default="moodle_mobile_app", help="Moodle WS service name")
    p_sso.add_argument("--listen", action="store_true", help="Wait for callback on localhost")
    p_sso.add_argument("--port", type=int, default=0, help="Local listener port (0 = ephemeral)")
    p_sso.add_argument("--timeout", type=float, default=180.0, help="Listener timeout in seconds")
    p_sso.add_argument("--no-save", action="store_true", help="Do not persist token or site settings")
    p_sso.add_argument("--print-token", action="store_true", help="Print only the token and do not persist credentials")
    p_sso.add_argument("--json", action="store_true", help="Output JSON payload")
    p_sso.set_defaults(func=_cmd_sso)

    p_auth = sub.add_parser("auth", help="Inspect or clear locally saved credentials")
    auth_sub = p_auth.add_subparsers(dest="auth_command", required=True)
    p_auth_status = auth_sub.add_parser("status", help="Show the active site and saved credential state")
    _add_site_args(p_auth_status)
    p_auth_status.set_defaults(func=_cmd_auth_status)
    p_auth_logout = auth_sub.add_parser("logout", help="Clear the saved token, account, and password")
    _add_site_args(p_auth_logout)
    p_auth_logout.set_defaults(func=_cmd_auth_logout)

    p_courses = sub.add_parser("courses", help="List enrolled courses with parsed archive paths")
    _add_auth_args(p_courses)
    p_courses.add_argument("--include-test-zone", action="store_true", help="Include ICT.0112-NN test zone")
    p_courses.add_argument("--json", action="store_true", help="Output JSON")
    p_courses.set_defaults(func=_cmd_courses)

    p_archive = sub.add_parser("archive", help="Archive enrolled courses into a Git repository")
    _add_auth_args(p_archive)
    p_archive.add_argument("-o", "--output", help="Archive output directory")
    p_archive.add_argument("--workers", type=int, help="Max concurrent downloads (default: 4)")
    p_archive.add_argument("--config", type=Path, help="Load archive options from a TOML file")
    p_archive.add_argument("--exclude-course-id", type=int, action="append", help="Exclude course ID(s)")
    p_archive.add_argument("--course-id", type=int, action="append", help="Archive only specific course ID(s)")
    p_archive.add_argument("--full", action="store_true", help="Ignore incremental updates_since state")
    p_archive.add_argument("--overwrite-files", action="store_true", help="Re-download existing files")
    p_archive.add_argument("--include-test-zone", action="store_true", help="Include ICT.0112-NN test zone")
    p_archive.add_argument("--include-mail", action="store_true", help="Archive mail inbox index (read-safe)")
    p_archive.add_argument("--no-site-news", action="store_true", help="Skip site news (forumid=1)")
    p_archive.add_argument("--no-quizzes", action="store_true", help="Skip quizzes")
    p_archive.add_argument("--no-grades", action="store_true", help="Skip gradebooks")
    p_archive.add_argument("--no-teaching", action="store_true", help="Skip teacher/TA roster & bundles")
    p_archive.add_argument("--no-git", action="store_true", help="Disable Git commits")
    p_archive.add_argument("--commit-locale", choices=("zh", "en"), help="Commit type label language")
    p_archive.add_argument("--quiet", action="store_true", help="Suppress progress output")
    p_archive.add_argument("--json", action="store_true", help="Print JSON summary report")
    p_archive.set_defaults(func=_cmd_archive)

    p_ws = sub.add_parser("ws", help="Call a read-only Moodle Web Service function directly")
    _add_auth_args(p_ws)
    p_ws.add_argument("wsfunction", help="Moodle WS function name (read-only enforced)")
    p_ws.add_argument("params", nargs="*", help="Parameters as key=value (Moodle bracket syntax supported)")
    p_ws.set_defaults(func=_cmd_ws)

    p_mail = sub.add_parser("mail", help="List internal mail index (does not open messages)")
    _add_auth_args(p_mail)
    p_mail.add_argument("--folder", default="inbox", help="Mail folder (inbox, sent, starred, ...)")
    p_mail.add_argument("--limit", type=int, default=30, help="Max messages to list")
    p_mail.add_argument("--plugin", help="Override mail plugin (dcpcmail or local_mail)")
    p_mail.add_argument("--json", action="store_true", help="Output JSON")
    p_mail.set_defaults(func=_cmd_mail)

    p_cal = sub.add_parser("calendar", help="List action or upcoming calendar events")
    _add_auth_args(p_cal)
    p_cal.add_argument("--upcoming", action="store_true", help="Fetch upcoming view instead of action events")
    p_cal.add_argument("--limit", type=int, default=50, help="Max action events to return")
    p_cal.add_argument("--json", action="store_true", help="Output JSON")
    p_cal.set_defaults(func=_cmd_calendar)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["__complete"]:
        words = argv[2:] if argv[1:2] == ["--"] else argv[1:]
        for candidate in candidates(parser, words):
            print(candidate)
        return 0
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except E3Error as exc:
        render_message(str(exc), level="error")
        return 1
    except KeyboardInterrupt:
        render_message("aborted", level="warning")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
