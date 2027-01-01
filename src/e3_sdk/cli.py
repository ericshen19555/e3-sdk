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
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from e3_sdk import _cli_env
from e3_sdk._cli_env import NotLoggedInError, resolve_config, run_with_client, save_login_token
from e3_sdk._cli_prompt import is_interactive, is_no_input, resolve_course_id, resolve_item
from e3_sdk._cli_vfs import (
    build_course_root,
    build_workspace_root,
)
from e3_sdk._cli_ui import (
    render_archive_summary,
    render_assignments,
    render_calendar,
    render_courses,
    render_discussion_posts,
    render_discussions,
    render_grade_items,
    render_grades_overview,
    render_json_pretty,
    render_mail,
    render_materials,
    render_message,
    render_onboarding,
    render_quiz_review,
    render_quizzes,
    render_roster,
    render_sites,
    render_teaching_courses,
    render_teaching_submissions,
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
from dataclasses import asdict
from e3_sdk.domains.announcements import (
    get_all_announcements,
    get_course_announcements,
    get_discussion_posts,
    get_site_news,
)
from e3_sdk.domains.assignments import get_course_assignments
from e3_sdk.domains.courses import get_enrolled_courses, parse_course
from e3_sdk.domains.grades import get_course_grade_items, get_overview_grades
from e3_sdk.domains.mail import list_mail
from e3_sdk.domains.materials import get_course_materials, get_pages_by_courses
from e3_sdk.domains.notifications import get_action_events, get_upcoming_events
from e3_sdk.domains.quizzes import get_attempt_review, get_course_quizzes
from e3_sdk.domains.teaching import (
    get_assignment_teaching_bundle,
    get_enrolled_roster,
    get_teaching_courses,
)


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _browser_output_dir(args: argparse.Namespace) -> Path | None:
    raw = getattr(args, "output", None)
    return Path(raw) if raw else None


def run_browser(
    client: Any,
    root: Any,
    *,
    output_dir: Path | None = None,
    update_check: Any | None = None,
    copy_config: Any | None = None,
    startup_error: str | None = None,
) -> int:
    """Lazily import and launch the interactive TUI browser."""
    from e3_sdk._cli_browser import run_browser as _run_browser

    kwargs: dict[str, Any] = {
        "output_dir": output_dir,
        "update_check": update_check,
        "copy_config": copy_config,
    }
    if startup_error is not None:
        kwargs["startup_error"] = startup_error
    return _run_browser(client, root, **kwargs)


def _handle_open_onboarding(
    args: argparse.Namespace,
    config: _cli_env.CliEnvConfig,
    run_fn: Any,
) -> int:
    render_onboarding(
        site_label=config.site_id or config.base_url,
        sso_only=config.sso_only,
    )
    if config.sso_only:
        return 0
    try:
        print("Sign in now to open the TUI? [Y/n] ", end="", file=sys.stderr, flush=True)
        answer = input("").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        return 0
    if answer not in {"", "y", "yes"}:
        return 0
    try:
        print(f"Username ({config.base_url}): ", end="", file=sys.stderr, flush=True)
        username = input("").strip()
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        return 0
    if not username:
        return 0
    try:
        password = getpass.getpass(f"Password for {username}: ")
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        return 0
    with MoodleClient.login(config.base_url, username, password, read_only=True) as client:
        assert client.token is not None
        saved_path = save_login_token(
            args,
            config,
            client.token,
            private_token=client.private_token,
        )
        render_message(
            f"Login successful for {config.site_id or config.base_url}. Saved token to {saved_path}.",
            level="success",
        )
        _cli_env.offer_password_save(config, username, password, interactive=True)
    return run_with_client(args, run_fn)


def _cmd_open(args: argparse.Namespace) -> int:
    from e3_sdk._cli_clipboard import load_browse_copy_config
    from e3_sdk._cli_config import (
        format_config_error,
        load_config_lenient,
        resolve_tui_download_dir,
        resolve_tui_overview_include,
        resolve_tui_overview_terms,
    )

    loaded = getattr(args, "_loaded_config", None) or load_config_lenient()
    startup_error = format_config_error(loaded, compact=True) if loaded.issues else None

    if not is_interactive(args) or not sys.stdout.isatty():
        if loaded.issues:
            render_message(format_config_error(loaded), level="error")
        raise E3Error("Interactive browser requires a TTY (and cannot be used with --no-input or --json).")

    copy_config = load_browse_copy_config(toml_values=loaded.sections.get("tui", {}))
    overview_include = resolve_tui_overview_include(loaded)
    overview_terms = resolve_tui_overview_terms(loaded)
    entered_browser = False

    def _run(client: MoodleClient) -> int:
        nonlocal entered_browser
        if args.course:
            course_id = resolve_course_id(
                client,
                args.course,
                interactive=True,
                include_test_zone=args.include_test_zone,
            )
            raw = get_enrolled_courses(client, include_test_zone=True, strip_images=True)
            match = next((parse_course(c) for c in raw if int(c.get("id") or 0) == course_id), None)
            if match is None:
                raise E3Error(f"Course {course_id} not found.")
            root = build_course_root(client, match, overview_include=overview_include)
        else:
            root = build_workspace_root(
                client,
                include_test_zone=args.include_test_zone,
                overview_include=overview_include,
                overview_terms=overview_terms,
            )
        update_check = getattr(args, "_update_check", None)
        resolved_out = _browser_output_dir(args) or resolve_tui_download_dir(loaded)
        kwargs: dict[str, Any] = {
            "output_dir": resolved_out,
            "copy_config": copy_config,
        }
        if update_check is not None:
            kwargs["update_check"] = update_check
        if startup_error is not None:
            kwargs["startup_error"] = startup_error
        entered_browser = True
        return run_browser(client, root, **kwargs)

    try:
        return run_with_client(args, _run)
    except NotLoggedInError:
        if not entered_browser:
            config = resolve_config(args)
            if config.env_enabled and not config.explicit_token:
                return _handle_open_onboarding(args, config, _run)
        if not entered_browser and loaded.issues:
            render_message(format_config_error(loaded), level="error")
        raise
    except E3Error:
        if not entered_browser and loaded.issues:
            render_message(format_config_error(loaded), level="error")
        raise


def _course_name_map(client: MoodleClient) -> dict[int, str]:
    try:
        raw = get_enrolled_courses(client, include_test_zone=True, strip_images=True)
    except E3Error:
        return {}
    return {
        course.id: course.display_title
        for course in (parse_course(item) for item in raw)
        if course.display_title
    }


def _course_display_name(client: MoodleClient, course_id: int) -> str | None:
    return _course_name_map(client).get(course_id)


def _cmd_sites(_args: argparse.Namespace) -> int:
    render_sites(BUILTIN_SITES)
    return 0


def _cmd_login(args: argparse.Namespace) -> int:
    config = resolve_config(args, require_explicit_exists=False)
    interactive = is_interactive(args)
    base_url = config.base_url
    username = config.username
    if not username:
        if not interactive:
            raise E3Error(
                "No username available in non-interactive mode (--no-input). "
                "Pass --username or set E3_USERNAME."
            )
        print(f"Username ({base_url}): ", end="", file=sys.stderr, flush=True)
        username = input("").strip()
    password = config.password if not args.prompt_password else None
    password_entered_interactively = False
    if not password:
        if not interactive:
            raise E3Error(
                "No password available in non-interactive mode (--no-input). "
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
            saved_path = save_login_token(
                args,
                config,
                client.token,
                private_token=client.private_token,
            )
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
            if password_entered_interactively and interactive:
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
    output = sys.stderr if (args.print_token or args.json) else sys.stdout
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
        if is_no_input(args):
            raise E3Error(
                "SSO callback prompt disabled by --no-input; use --listen instead."
            )
        prompt = "Paste the redirect callback URL (moodlemobile://token=...): "
        print(prompt, end="", file=output, flush=True)
        callback_url = input("").strip()

    creds = parse_sso_callback(callback_url, base_url, passport)
    if args.print_token:
        if args.json:
            raise E3Error("--print-token cannot be combined with --json.")
        print(creds["token"])
    elif not args.no_save:
        saved_path = save_login_token(
            args,
            config,
            creds["token"],
            private_token=creds.get("privatetoken"),
        )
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


def _confirm_archive(
    args: argparse.Namespace,
    *,
    settings: dict[str, Any],
    include_ids: list[int] | None,
    course_queries: list[str],
    exclude_ids: list[int],
    exclude_queries: list[str],
) -> bool:
    """Show a concise archive preflight summary on stderr and ask ``[y/N]``."""
    config = resolve_config(args)
    output_dir = Path(settings["output_dir"]).expanduser()
    is_existing = (output_dir / ".git").exists() or (output_dir / ".e3-archive-state.json").exists()
    mode_label = "incremental" if settings.get("incremental", True) else "full"
    dir_label = f"{output_dir} ({'existing archive' if is_existing else 'new directory'}, {mode_label})"

    if include_ids is not None or course_queries:
        parts = []
        if include_ids:
            parts.append(f"{len(include_ids)} ID(s)")
        if course_queries:
            parts.append(f"{len(course_queries)} query/queries")
        course_label = "selected (" + ", ".join(parts) + ")"
    else:
        course_label = "all enrolled courses"
    excluded_total = len(exclude_ids) + len(exclude_queries)
    if excluded_total:
        course_label += f", excluding {excluded_total}"

    extras = []
    if settings.get("include_mail", False):
        extras.append("mail")
    if settings.get("include_grades", True):
        extras.append("grades")
    if settings.get("include_quizzes", True):
        extras.append("quizzes")
    if settings.get("include_site_news", True):
        extras.append("site news")
    if settings.get("git_commit", True):
        extras.append("git")
    workers = settings.get("max_workers", 4)

    print(f"Site: {config.site_id or config.base_url}", file=sys.stderr)
    print(f"Output: {dir_label}", file=sys.stderr)
    print(f"Courses: {course_label}", file=sys.stderr)
    print(f"Options: workers={workers}, {', '.join(extras) or 'materials only'}", file=sys.stderr)
    try:
        print("Proceed with archive? [y/N] ", end="", file=sys.stderr, flush=True)
        answer = input("").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print(file=sys.stderr)
        return False
    return answer in {"y", "yes"}


def _cmd_archive(args: argparse.Namespace) -> int:
    if getattr(args, "archive_action", None) == "init":
        from e3_sdk._cli_archive_init import run_archive_init

        return run_archive_init(args)

    from e3_sdk._cli_config import (
        archive_config_issues,
        archive_settings_from_loaded,
        format_archive_config_error,
        format_config_error,
        legacy_archive_config_warning,
        load_config_lenient,
    )
    from e3_sdk.archive.exporter import ArchiveOptions
    from e3_sdk.archive.lock import archive_lock

    legacy_warning: str | None = None
    if args.config:
        cfg_path = Path(args.config).expanduser()
        if not cfg_path.exists():
            raise E3Error(f"Cannot read archive config {cfg_path}: file not found")
        loaded = load_config_lenient(cfg_path)
        arch_issues = archive_config_issues(loaded)
        if arch_issues:
            raise E3Error(format_archive_config_error(loaded, arch_issues))
        if loaded.issues:
            render_message(format_config_error(loaded), level="error")
        settings = archive_settings_from_loaded(loaded)
    elif args.output is None and not getattr(args, "no_env_file", False):
        legacy_warning = legacy_archive_config_warning()
        if legacy_warning:
            render_message(legacy_warning, level="warning")
        loaded = getattr(args, "_loaded_config", None) or load_config_lenient()
        arch_issues = archive_config_issues(loaded)
        if arch_issues:
            raise E3Error(format_archive_config_error(loaded, arch_issues))
        if loaded.issues and not getattr(args, "_config_error_reported", False):
            render_message(format_config_error(loaded), level="error")
        settings = archive_settings_from_loaded(loaded) if loaded.exists else {}
    else:
        settings = {}
    include_ids = settings.pop("include_course_ids", None)
    exclude_ids = settings.pop("exclude_course_ids", [])
    if args.course_id is not None:
        include_ids = list(args.course_id)
    exclude_ids = list(dict.fromkeys([*exclude_ids, *(args.exclude_course_id or [])]))
    if any(cid <= 0 for cid in [*(include_ids or []), *exclude_ids]):
        raise E3Error("Course IDs must be positive integers.")
    if args.output is not None:
        settings["output_dir"] = Path(args.output)
    if "output_dir" not in settings:
        if args.config:
            raise E3Error(
                f"No archive output_dir configured in {Path(args.config).expanduser()}. "
                "Set [archive].output_dir or pass --output <dir>."
            )
        if legacy_warning:
            raise E3Error(
                "No archive output_dir configured in ~/.config/e3-sdk/config.toml. "
                "Migrate your settings from archive.toml (or run 'e3 config edit'), "
                "or pass --output <dir>."
            )
        raise E3Error(
            "No archive output_dir configured. Run 'e3 archive init' "
            "(or set [archive].output_dir via 'e3 config edit'), or pass --output <dir>."
        )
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
    interactive = is_interactive(args)
    course_queries = args.course or []
    exclude_queries = args.exclude_course or []
    include_test_zone = bool(settings.get("include_test_zone", False))

    if interactive and not args.yes:
        if not _confirm_archive(
            args,
            settings=settings,
            include_ids=include_ids,
            course_queries=course_queries,
            exclude_ids=exclude_ids,
            exclude_queries=exclude_queries,
        ):
            render_message("Archive cancelled.", level="note")
            return 0

    def _run_archive(client: MoodleClient) -> Any:
        resolved_include = list(include_ids) if include_ids is not None else ([] if course_queries else None)
        if course_queries:
            resolved_include = list(dict.fromkeys([
                *(resolved_include or []),
                *(
                    resolve_course_id(
                        client,
                        query,
                        interactive=interactive,
                        include_test_zone=include_test_zone,
                    )
                    for query in course_queries
                ),
            ]))
        resolved_exclude = list(exclude_ids)
        if exclude_queries:
            resolved_exclude = list(dict.fromkeys([
                *resolved_exclude,
                *(
                    resolve_course_id(
                        client,
                        query,
                        interactive=interactive,
                        include_test_zone=include_test_zone,
                    )
                    for query in exclude_queries
                ),
            ]))
        options = ArchiveOptions(
            **settings,
            course_ids=resolved_include,
            exclude_course_ids=resolved_exclude,
            progress_callback=None if args.quiet else lambda msg: print(msg, file=sys.stderr),
        )
        return run_archive_with_ui(client, options, quiet=args.quiet, json_output=args.json)

    with archive_lock(settings["output_dir"]) as acquired:
        if not acquired:
            if args.json:
                _print_json({"output_dir": str(settings["output_dir"]), "skipped_locked": True})
            else:
                render_message(
                    f"Another archive sync is already running for {settings['output_dir']}; skipping.",
                    level="note",
                )
            return 0
        report = run_with_client(args, _run_archive)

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


def _cmd_news(args: argparse.Namespace) -> int:
    if args.limit < 1:
        raise E3Error("Limit must be a positive integer.")
    perpage = max(args.limit, 50) if args.all_pages else args.limit
    discussions = run_with_client(
        args,
        lambda client: get_site_news(
            client,
            forum_id=1,
            perpage=perpage,
            include_posts=args.posts,
            filter_expired=not args.include_expired,
            all_pages=args.all_pages,
        ),
    )
    if args.json:
        _print_json(discussions)
    else:
        render_discussions(discussions, title="Site News", show_posts=args.posts)
    return 0


def _cmd_materials(args: argparse.Namespace) -> int:
    interactive = is_interactive(args)

    def _fetch(client: MoodleClient) -> tuple[Any, list[dict[str, Any]] | None, str | None]:
        course_id = resolve_course_id(client, args.course, interactive=interactive)
        materials = get_course_materials(client, course_id)
        pages = None
        if args.pages and materials.pages:
            pages = get_pages_by_courses(client, [course_id])
        course_name = None if args.json else _course_display_name(client, course_id)
        return materials, pages, course_name

    materials, pages, course_name = run_with_client(args, _fetch)
    if args.json:
        payload = asdict(materials)
        if pages is not None:
            payload["page_contents"] = pages
        _print_json(payload)
    else:
        render_materials(materials, pages=pages, course_name=course_name)
    return 0


def _cmd_announcements(args: argparse.Namespace) -> int:
    if args.discussion_id is not None:
        posts = run_with_client(args, lambda client: get_discussion_posts(client, args.discussion_id))
        if args.json:
            _print_json(posts)
        else:
            render_discussion_posts(posts, discussion_id=args.discussion_id)
        return 0
    interactive = is_interactive(args)

    if args.course is None:
        def _fetch_all(client: MoodleClient) -> tuple[list[dict[str, Any]], int | None, list[dict[str, Any]] | None]:
            discussions = get_all_announcements(
                client,
                include_posts=args.posts and not args.short,
                include_qa=args.qa,
                filter_expired=not args.include_expired,
                all_pages=args.all_pages,
            )
            if args.topic is not None:
                selected = resolve_item(
                    discussions,
                    args.topic or None,
                    interactive=interactive,
                    title="Select a discussion",
                    label_fn=lambda d: (
                        f"[{d.get('course_name') or d.get('course_id')}] "
                        f"{d.get('subject') or d.get('name') or d.get('discussion') or d.get('id') or '-'}"
                    ),
                    id_fn=lambda d: d.get("discussion") or d.get("id"),
                    kind="discussion",
                )
                did = int(selected.get("discussion") or selected.get("id") or 0)
                topic_posts = get_discussion_posts(client, did)
                return discussions, did, topic_posts
            return discussions, None, None

        discussions, discussion_id, topic_posts = run_with_client(args, _fetch_all)
        if discussion_id is not None and topic_posts is not None:
            if args.json:
                _print_json(topic_posts)
            else:
                render_discussion_posts(topic_posts, discussion_id=discussion_id)
            return 0
        if args.json:
            _print_json(discussions)
        else:
            render_discussions(
                discussions,
                title="Announcements",
                show_course=True,
                show_forum=args.qa,
                show_posts=args.posts,
                short=args.short,
            )
        return 0

    def _fetch(client: MoodleClient) -> tuple[int, dict[str, Any], str | None, int | None, list[dict[str, Any]] | None]:
        course_id = resolve_course_id(client, args.course, interactive=interactive)
        data = get_course_announcements(
            client,
            course_id,
            include_posts=args.posts and not args.short,
            include_qa=args.qa,
            filter_expired=not args.include_expired,
            all_pages=args.all_pages,
        )
        course_name = None if args.json else _course_display_name(client, course_id)
        if args.topic is not None:
            discussions = data.get("discussions") or []
            selected = resolve_item(
                discussions,
                args.topic or None,
                interactive=interactive,
                title=f"Select a discussion ({course_name or course_id})",
                label_fn=lambda d: str(d.get("subject") or d.get("name") or d.get("discussion") or d.get("id") or "-"),
                id_fn=lambda d: d.get("discussion") or d.get("id"),
                kind="discussion",
            )
            did = int(selected.get("discussion") or selected.get("id") or 0)
            topic_posts = get_discussion_posts(client, did)
            return course_id, data, course_name, did, topic_posts
        return course_id, data, course_name, None, None

    course_id, data, course_name, discussion_id, topic_posts = run_with_client(args, _fetch)
    if discussion_id is not None and topic_posts is not None:
        if args.json:
            _print_json(topic_posts)
        else:
            render_discussion_posts(topic_posts, discussion_id=discussion_id)
        return 0
    if args.json:
        _print_json(data)
    else:
        render_discussions(
            data.get("discussions") or [],
            title=f"Announcements — {course_name or course_id}",
            show_forum=args.qa,
            show_posts=args.posts,
            short=args.short,
        )
    return 0


def _cmd_assignments(args: argparse.Namespace) -> int:
    interactive = is_interactive(args)

    def _fetch(client: MoodleClient) -> tuple[int, list[dict[str, Any]], str | None]:
        course_id = resolve_course_id(client, args.course, interactive=interactive)
        assignments = get_course_assignments(client, course_id, include_status=not args.no_status)
        course_name = None if args.json else _course_display_name(client, course_id)
        return course_id, assignments, course_name

    course_id, assignments, course_name = run_with_client(args, _fetch)
    if args.json:
        _print_json(assignments)
    else:
        render_assignments(assignments, course_id=course_id, course_name=course_name)
    return 0


def _cmd_quizzes(args: argparse.Namespace) -> int:
    if args.review is not None and args.review.isdigit() and args.course is None:
        attempt_id = int(args.review)
        review = run_with_client(args, lambda client: get_attempt_review(client, attempt_id))
        if args.json:
            _print_json(review)
        else:
            render_quiz_review(review, attempt_id=attempt_id)
        return 0
    interactive = is_interactive(args)

    def _fetch(client: MoodleClient) -> tuple[int, list[dict[str, Any]], str | None, int | None, dict[str, Any] | None]:
        course_id = resolve_course_id(client, args.course, interactive=interactive)
        quizzes = get_course_quizzes(client, course_id, include_reviews=False)
        course_name = None if args.json else _course_display_name(client, course_id)
        if args.review is not None:
            quiz = resolve_item(
                quizzes,
                args.review or None,
                interactive=interactive,
                title=f"Select a quiz ({course_name or course_id})",
                label_fn=lambda q: str(q.get("name") or q.get("id") or "-"),
                id_fn=lambda q: q.get("id"),
                kind="quiz",
            )
            attempts = quiz.get("attempts_list") or []
            if not attempts:
                raise E3Error(f"No attempts found for quiz {quiz.get('name') or quiz.get('id')}.")
            attempt = resolve_item(
                attempts,
                None,
                interactive=interactive,
                title=f"Select an attempt ({quiz.get('name') or quiz.get('id')})",
                label_fn=lambda a: f"#{a.get('attempt')} state={a.get('state')} sumgrades={a.get('sumgrades')}",
                id_fn=lambda a: a.get("id"),
                kind="attempt",
            )
            rev_attempt_id = int(attempt["id"])
            rev_data = get_attempt_review(client, rev_attempt_id)
            return course_id, quizzes, course_name, rev_attempt_id, rev_data
        return course_id, quizzes, course_name, None, None

    course_id, quizzes, course_name, rev_attempt_id, rev_data = run_with_client(args, _fetch)
    if rev_attempt_id is not None and rev_data is not None:
        if args.json:
            _print_json(rev_data)
        else:
            render_quiz_review(rev_data, attempt_id=rev_attempt_id)
        return 0
    if args.json:
        _print_json(quizzes)
    else:
        render_quizzes(quizzes, course_id=course_id, show_attempts=args.attempts, course_name=course_name)
    return 0


def _cmd_grades(args: argparse.Namespace) -> int:
    if args.course is None:
        def _fetch_overview(client: MoodleClient) -> tuple[list[dict[str, Any]], dict[int, str]]:
            grades = get_overview_grades(client)
            course_names = {} if args.json else _course_name_map(client)
            return grades, course_names

        grades, course_names = run_with_client(args, _fetch_overview)
        if args.json:
            _print_json(grades)
        else:
            render_grades_overview(grades, course_names=course_names)
        return 0
    interactive = is_interactive(args)

    def _fetch(client: MoodleClient) -> tuple[int, list[dict[str, Any]], str | None]:
        course_id = resolve_course_id(client, args.course, interactive=interactive)
        items = get_course_grade_items(
            client,
            course_id,
            include_hidden=not args.no_hidden,
            include_categories=args.include_categories,
        )
        course_name = None if args.json else _course_display_name(client, course_id)
        return course_id, items, course_name

    course_id, items, course_name = run_with_client(args, _fetch)
    if args.json:
        _print_json(items)
    else:
        render_grade_items(items, course_id=course_id, course_name=course_name)
    return 0


def _cmd_teaching_courses(args: argparse.Namespace) -> int:
    def _fetch(client: MoodleClient) -> list[dict[str, Any]]:
        raw = get_enrolled_courses(client, include_test_zone=args.include_test_zone, strip_images=True)
        parsed = [parse_course(c) for c in raw]
        access = get_teaching_courses(client, [c.id for c in parsed]) if parsed else {}
        out = []
        for c in parsed:
            flags = access.get(c.id) or {}
            if flags.get("can_manage") or flags.get("is_teacher") or any(flags.values()):
                out.append({
                    "id": c.id,
                    "shortname": c.shortname,
                    "term": c.term,
                    "code": c.code,
                    "display_title": c.display_title,
                    "archive_path": c.archive_path,
                    **flags,
                })
        return out

    courses = run_with_client(args, _fetch)
    if args.json:
        _print_json(courses)
    else:
        render_teaching_courses(courses)
    return 0


def _cmd_teaching_roster(args: argparse.Namespace) -> int:
    interactive = is_interactive(args)

    def _fetch(client: MoodleClient) -> tuple[int, list[dict[str, Any]], str | None]:
        course_id = resolve_course_id(client, args.course, interactive=interactive)
        roster = get_enrolled_roster(client, course_id)
        course_name = None if args.json else _course_display_name(client, course_id)
        return course_id, roster, course_name

    course_id, roster, course_name = run_with_client(args, _fetch)
    if args.json:
        _print_json(roster)
    else:
        render_roster(roster, course_id=course_id, course_name=course_name)
    return 0


def _cmd_teaching_submissions(args: argparse.Namespace) -> int:
    interactive = is_interactive(args)

    def _fetch(client: MoodleClient) -> tuple[dict[str, Any], str | None, str | None]:
        course_id = resolve_course_id(client, args.course, interactive=interactive)
        course_name = None if args.json else _course_display_name(client, course_id)
        raw_assignment = args.assignment
        assign_name: str | None = None
        if raw_assignment is not None and raw_assignment.strip().isdigit():
            assign_id = int(raw_assignment.strip())
            if not args.json:
                try:
                    for assign in get_course_assignments(client, course_id, include_status=False):
                        if assign.get("id") == assign_id:
                            assign_name = assign.get("name") or None
                            break
                except E3Error:
                    pass
        else:
            assignments = get_course_assignments(client, course_id, include_status=False)
            selected = resolve_item(
                assignments,
                raw_assignment,
                interactive=interactive,
                title=f"Select an assignment ({course_name or course_id})",
                label_fn=lambda a: str(a.get("name") or a.get("id") or "-"),
                id_fn=lambda a: a.get("id"),
                kind="assignment",
            )
            assign_id = int(selected["id"])
            assign_name = selected.get("name") or None
        bundle = get_assignment_teaching_bundle(
            client,
            course_id,
            assign_id,
            fetch_statuses=args.with_statuses,
        )
        return bundle, course_name, assign_name

    bundle, course_name, assign_name = run_with_client(args, _fetch)
    if args.json:
        _print_json(bundle)
    else:
        render_teaching_submissions(bundle, course_name=course_name, assign_name=assign_name)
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
    parser.add_argument(
        "--no-input",
        action="store_true",
        help="Disable interactive prompts and menus (or set E3_NO_INPUT=1)",
    )


def _cmd_cache_status(_args: argparse.Namespace) -> int:
    from e3_sdk._cli_cache import DiskCacheStore, default_cache_path

    store = DiskCacheStore(default_cache_path())
    try:
        info = store.stats()
    finally:
        store.close()
    print(f"Cache file: {info['path']}")
    print(f"Entries: {info['entries']}")
    print(f"Payload bytes: {info['payload_bytes']}")
    print(f"File bytes: {info['file_bytes']}")
    return 0


def _cmd_cache_clear(_args: argparse.Namespace) -> int:
    from e3_sdk._cli_cache import DiskCacheStore, default_cache_path

    store = DiskCacheStore(default_cache_path())
    try:
        removed = store.clear()
    finally:
        store.close()
    render_message(f"Cleared {removed} cached entries from {default_cache_path()}.", level="success")
    return 0


def _cmd_schedule_install(args: argparse.Namespace) -> int:
    from e3_sdk._cli_schedule import install_schedule

    return install_schedule(
        every=args.every,
        config_path=args.config,
        env_file=args.env_file,
    )


def _cmd_schedule_status(_args: argparse.Namespace) -> int:
    from e3_sdk._cli_schedule import schedule_status

    return schedule_status()


def _cmd_schedule_uninstall(_args: argparse.Namespace) -> int:
    from e3_sdk._cli_schedule import uninstall_schedule

    return uninstall_schedule()


def _resolve_config_write_path(args: argparse.Namespace) -> Path:
    from e3_sdk._cli_config import default_config_path

    return Path(args.config).expanduser() if args.config else default_config_path()


def _load_cli_config_target(args: argparse.Namespace, *, require_explicit_exists: bool = False) -> Any:
    from e3_sdk._cli_config import load_config_lenient

    if args.config:
        cfg_path = Path(args.config).expanduser()
        if require_explicit_exists and not cfg_path.exists():
            raise E3Error(f"Config file not found: {cfg_path}")
        return load_config_lenient(cfg_path)
    return getattr(args, "_loaded_config", None) or load_config_lenient()


def _cmd_config_show(args: argparse.Namespace) -> int:
    from e3_sdk._cli_config import (
        CONFIG_SCHEMA,
        format_config_error,
        format_config_value,
        legacy_archive_config_warning,
        render_default_config_template,
        resolve_effective_entries,
    )
    from e3_sdk._cli_ui import _can_rich_tty, _table

    if getattr(args, "default", False):
        if getattr(args, "json", False):
            render_json_pretty(
                [
                    {
                        "key": f.key,
                        "default": list(f.default) if isinstance(f.default, list) else (
                            dict(f.default) if isinstance(f.default, dict) else f.default
                        ),
                        "description": f.description,
                        "env_var": f.env_var,
                    }
                    for f in CONFIG_SCHEMA
                ]
            )
        else:
            print(render_default_config_template(), end="")
        return 0

    if not args.config:
        legacy_warning = legacy_archive_config_warning()
        if legacy_warning:
            render_message(legacy_warning, level="warning")

    loaded = _load_cli_config_target(args, require_explicit_exists=True)
    if loaded.issues:
        render_message(format_config_error(loaded), level="error")
    entries = resolve_effective_entries(loaded)
    if getattr(args, "json", False):
        render_json_pretty(
            {
                "path": str(loaded.path),
                "exists": loaded.exists,
                "entries": entries,
            }
        )
        return 0

    rows = [
        (
            str(entry["key"]),
            format_config_value(entry["value"]),
            str(entry["source"]),
            str(entry["description"]),
        )
        for entry in entries
    ]
    title = (
        f"Configuration ({loaded.path})"
        if loaded.exists
        else f"Configuration ({loaded.path}, not created — using defaults)"
    )
    if _can_rich_tty():
        _table(title, ("Key", "Value", "Source", "Description"), rows)
    else:
        print(title)
        for key, value, source, desc in rows:
            print(f"{key:<28} {value:<18} [{source}]  {desc}")
    return 0


def _cmd_config_edit(args: argparse.Namespace) -> int:
    from e3_sdk._cli_config import (
        format_config_error,
        legacy_archive_config_warning,
        load_config_lenient,
        write_default_config_template,
    )

    cfg_path = _resolve_config_write_path(args)
    if not cfg_path.exists():
        if not args.config:
            legacy_warning = legacy_archive_config_warning()
            if legacy_warning:
                render_message(legacy_warning, level="warning")
                return 0
        write_default_config_template(cfg_path)
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if editor:
        editor_cmd = shlex.split(editor)
    else:
        fallback = shutil.which("nano") or shutil.which("vi")
        if not fallback:
            raise E3Error(f"No editor found; set $EDITOR or edit {cfg_path} manually.")
        editor_cmd = [fallback]

    subprocess.run([*editor_cmd, str(cfg_path)], check=False)
    loaded = load_config_lenient(cfg_path)
    if loaded.issues:
        render_message(f"Invalid config: {format_config_error(loaded)}", level="error")
        return 1
    return 0


def _add_auth_args(parser: argparse.ArgumentParser) -> None:
    _add_site_args(parser)
    parser.add_argument("--token", help="Moodle mobile token (or E3_TOKEN env)")
    parser.add_argument("--username", help="Username for token login (or E3_USERNAME env)")
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Disable local request cache for this invocation",
    )


def _cmd_completion(args: argparse.Namespace) -> int:
    print(shell_script(args.shell), end="")
    return 0


def _cmd_update(args: argparse.Namespace) -> int:
    from e3_sdk._cli_update import run_update

    return run_update(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="e3",
        description="Read-only interactive TUI (e3 / e3 open) and headless CLI (e3 get, e3 archive, e3 ws) for NYCU E3 and compatible Moodle systems.",
    )
    sub = parser.add_subparsers(dest="command", required=False)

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

    p_cache = sub.add_parser("cache", help="Inspect or clear the local read-only request cache")
    cache_sub = p_cache.add_subparsers(dest="cache_command", required=True)
    p_cache_status = cache_sub.add_parser("status", help="Show cache path, entry count, and size")
    p_cache_status.set_defaults(func=_cmd_cache_status)
    p_cache_clear = cache_sub.add_parser("clear", help="Clear all cached responses")
    p_cache_clear.set_defaults(func=_cmd_cache_clear)

    p_open = sub.add_parser("open", help="Open interactive Superfile-style browser over all E3 content or a specific course")
    _add_auth_args(p_open)
    p_open.add_argument("course", nargs="?", metavar="COURSE", help="Optional course ID or query to open directly")
    p_open.add_argument("--include-test-zone", action="store_true", help="Include ICT.0112-NN test zone")
    p_open.add_argument("-o", "--output", help="Default download directory (default: ~/Downloads)")
    p_open.set_defaults(func=_cmd_open)

    p_get = sub.add_parser("get", help="Query normalized E3 data (headless / --json)")
    get_sub = p_get.add_subparsers(dest="get_command", required=True)

    p_courses = get_sub.add_parser("courses", help="List enrolled courses with parsed archive paths")
    _add_auth_args(p_courses)
    p_courses.add_argument("--include-test-zone", action="store_true", help="Include ICT.0112-NN test zone")
    p_courses.add_argument("--json", action="store_true", help="Output JSON")
    p_courses.set_defaults(func=_cmd_courses)

    p_archive = sub.add_parser("archive", help="Archive enrolled courses into a Git repository")
    _add_auth_args(p_archive)
    p_archive.add_argument(
        "archive_action",
        nargs="?",
        choices=("init",),
        metavar="init",
        help="Run interactive archive setup wizard",
    )
    p_archive.add_argument("-o", "--output", help="Archive output directory")
    p_archive.add_argument("--workers", type=int, help="Max concurrent downloads (default: 4)")
    p_archive.add_argument("--config", type=Path, help="Load archive options from a TOML file")
    p_archive.add_argument("--course", action="append", metavar="COURSE", help="Archive only matching course(s) (ID or query)")
    p_archive.add_argument("--exclude-course", action="append", metavar="COURSE", help="Exclude matching course(s) (ID or query)")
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
    p_archive.add_argument("-y", "--yes", action="store_true", help="Skip interactive confirmation prompt")
    p_archive.add_argument("--quiet", action="store_true", help="Suppress progress output")
    p_archive.add_argument("--json", action="store_true", help="Print JSON summary report")
    p_archive.set_defaults(func=_cmd_archive)

    p_schedule = sub.add_parser("schedule", help="Install, inspect, or remove periodic background archive sync")
    schedule_sub = p_schedule.add_subparsers(dest="schedule_command", required=True)
    p_sched_install = schedule_sub.add_parser("install", help="Install a periodic background archive schedule")
    p_sched_install.add_argument("--every", default="30m", help="Sync interval (e.g. 30m, 2h, 1d; default: 30m)")
    p_sched_install.add_argument("--config", type=Path, help="Optional archive TOML config path to forward")
    p_sched_install.add_argument("--env-file", type=Path, help="Optional env file path to forward")
    p_sched_install.set_defaults(func=_cmd_schedule_install)
    p_sched_status = schedule_sub.add_parser("status", help="Show the installed schedule status")
    p_sched_status.set_defaults(func=_cmd_schedule_status)
    p_sched_uninstall = schedule_sub.add_parser("uninstall", help="Remove the installed schedule")
    p_sched_uninstall.set_defaults(func=_cmd_schedule_uninstall)

    p_config = sub.add_parser("config", help="Inspect or edit unified TOML configuration")
    config_sub = p_config.add_subparsers(dest="config_command", required=True)
    p_cfg_show = config_sub.add_parser("show", help="Show active settings or the default config template")
    p_cfg_show.add_argument("--config", type=Path, help="Path to TOML config file")
    p_cfg_show.add_argument(
        "--default",
        action="store_true",
        help="Print the commented default config.toml template for this version",
    )
    p_cfg_show.add_argument("--json", action="store_true", help="Output JSON")
    p_cfg_show.set_defaults(func=_cmd_config_show)
    p_cfg_edit = config_sub.add_parser("edit", help="Open config.toml in $EDITOR (creates template if missing)")
    p_cfg_edit.add_argument("--config", type=Path, help="Path to TOML config file")
    p_cfg_edit.set_defaults(func=_cmd_config_edit)

    p_update = sub.add_parser("update", help="Check for or install e3-sdk updates")
    p_update.add_argument("--check", action="store_true", help="Check for updates without upgrading")
    p_update.add_argument("--ref", help="Upgrade to a specific branch, tag, or commit")
    p_update.add_argument("--reinstall", action="store_true", help="Force reinstall via uv")
    p_update.add_argument("--json", action="store_true", help="Output JSON (for --check)")
    p_update.set_defaults(func=_cmd_update)

    p_ws = sub.add_parser("ws", help="Call a read-only Moodle Web Service function directly")
    _add_auth_args(p_ws)
    p_ws.add_argument("wsfunction", help="Moodle WS function name (read-only enforced)")
    p_ws.add_argument("params", nargs="*", help="Parameters as key=value (Moodle bracket syntax supported)")
    p_ws.set_defaults(func=_cmd_ws)

    p_mail = get_sub.add_parser("mail", help="List internal mail index (does not open messages)")
    _add_auth_args(p_mail)
    p_mail.add_argument("--folder", default="inbox", help="Mail folder (inbox, sent, starred, ...)")
    p_mail.add_argument("--limit", type=int, default=30, help="Max messages to list")
    p_mail.add_argument("--plugin", help="Override mail plugin (dcpcmail or local_mail)")
    p_mail.add_argument("--json", action="store_true", help="Output JSON")
    p_mail.set_defaults(func=_cmd_mail)

    p_cal = get_sub.add_parser("calendar", help="List action or upcoming calendar events")
    _add_auth_args(p_cal)
    p_cal.add_argument("--upcoming", action="store_true", help="Fetch upcoming view instead of action events")
    p_cal.add_argument("--limit", type=int, default=50, help="Max action events to return")
    p_cal.add_argument("--json", action="store_true", help="Output JSON")
    p_cal.set_defaults(func=_cmd_calendar)

    p_news = get_sub.add_parser("news", help="List site-wide announcements (forumid=1)")
    _add_auth_args(p_news)
    p_news.add_argument("--limit", type=int, default=20, help="Max announcements per page")
    p_news.add_argument("--posts", action="store_true", help="Include post contents")
    p_news.add_argument("--include-expired", action="store_true", help="Include expired announcements")
    p_news.add_argument("--all-pages", action="store_true", help="Fetch all discussion pages")
    p_news.add_argument("--json", action="store_true", help="Output JSON")
    p_news.set_defaults(func=_cmd_news)

    p_materials = get_sub.add_parser("materials", help="List course materials, links, pages, and skipped videos")
    _add_auth_args(p_materials)
    p_materials.add_argument("course", nargs="?", metavar="COURSE", help="Course ID or subsequence query")
    p_materials.add_argument("--pages", action="store_true", help="Fetch Moodle page bodies")
    p_materials.add_argument("--json", action="store_true", help="Output JSON")
    p_materials.set_defaults(func=_cmd_materials)

    p_ann = get_sub.add_parser("announcements", help="List announcements across all courses or a single course")
    _add_auth_args(p_ann)
    p_ann.add_argument("course", nargs="?", metavar="COURSE", help="Optional course ID or subsequence query (omit for all courses)")
    p_ann.add_argument("--qa", action="store_true", help="Include general and Q&A forums")
    p_ann.add_argument("--posts", action="store_true", help="Include post contents")
    p_ann.add_argument("--short", action="store_true", help="Compact one-line format (like git log --oneline)")
    p_ann.add_argument("--topic", nargs="?", const="", metavar="QUERY", help="Open posts for a discussion matching title (or pick interactively)")
    p_ann.add_argument("--discussion-id", type=int, help="Fetch posts for a single discussion")
    p_ann.add_argument("--include-expired", action="store_true", help="Include expired discussions")
    p_ann.add_argument("--all-pages", action="store_true", help="Fetch all discussion pages")
    p_ann.add_argument("--json", action="store_true", help="Output JSON")
    p_ann.set_defaults(func=_cmd_announcements)

    p_assign = get_sub.add_parser("assignments", help="List course assignments and submission status")
    _add_auth_args(p_assign)
    p_assign.add_argument("course", nargs="?", metavar="COURSE", help="Course ID or subsequence query")
    p_assign.add_argument("--no-status", action="store_true", help="Skip fetching submission statuses")
    p_assign.add_argument("--json", action="store_true", help="Output JSON")
    p_assign.set_defaults(func=_cmd_assignments)

    p_quiz = get_sub.add_parser("quizzes", help="List course quizzes, attempts, or review an attempt")
    _add_auth_args(p_quiz)
    p_quiz.add_argument("course", nargs="?", metavar="COURSE", help="Course ID or subsequence query")
    p_quiz.add_argument("--attempts", action="store_true", help="Show attempt list per quiz")
    p_quiz.add_argument("--review", nargs="?", const="", metavar="ATTEMPT_ID_OR_QUIZ", help="Read-only review by attempt ID, quiz name, or interactive selection")
    p_quiz.add_argument("--json", action="store_true", help="Output JSON")
    p_quiz.set_defaults(func=_cmd_quizzes)

    p_grades = get_sub.add_parser("grades", help="Show grade overview or single-course grade items")
    _add_auth_args(p_grades)
    p_grades.add_argument("course", nargs="?", metavar="COURSE", help="Optional course ID or subsequence query")
    p_grades.add_argument("--no-hidden", action="store_true", help="Exclude hidden grade items")
    p_grades.add_argument("--include-categories", action="store_true", help="Include category rows")
    p_grades.add_argument("--json", action="store_true", help="Output JSON")
    p_grades.set_defaults(func=_cmd_grades)

    p_teaching = get_sub.add_parser("teaching", help="Teacher/TA read-only course, roster, and submission queries")
    teaching_sub = p_teaching.add_subparsers(dest="teaching_command", required=True)

    p_t_courses = teaching_sub.add_parser("courses", help="List courses where you have teaching permissions")
    _add_auth_args(p_t_courses)
    p_t_courses.add_argument("--include-test-zone", action="store_true", help="Include ICT.0112-NN test zone")
    p_t_courses.add_argument("--json", action="store_true", help="Output JSON")
    p_t_courses.set_defaults(func=_cmd_teaching_courses)

    p_t_roster = teaching_sub.add_parser("roster", help="List enrolled course roster (teacher/TA)")
    _add_auth_args(p_t_roster)
    p_t_roster.add_argument("course", nargs="?", metavar="COURSE", help="Course ID or subsequence query")
    p_t_roster.add_argument("--json", action="store_true", help="Output JSON")
    p_t_roster.set_defaults(func=_cmd_teaching_roster)

    p_t_subs = teaching_sub.add_parser("submissions", help="List assignment submission bundle (teacher/TA)")
    _add_auth_args(p_t_subs)
    p_t_subs.add_argument("course", nargs="?", metavar="COURSE", help="Course ID or subsequence query")
    p_t_subs.add_argument("assignment", nargs="?", metavar="ASSIGNMENT", help="Assignment ID or name query")
    p_t_subs.add_argument("--with-statuses", action="store_true", help="Fetch per-student submission status details")
    p_t_subs.add_argument("--json", action="store_true", help="Output JSON")
    p_t_subs.set_defaults(func=_cmd_teaching_submissions)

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
    if args.command is None:
        if sys.stdin.isatty() and sys.stdout.isatty() and not is_no_input(args):
            args = parser.parse_args(["open"])
        else:
            parser.print_help()
            return 0
    from e3_sdk._cli_config import (
        format_config_error,
        legacy_archive_config_warning,
        load_config_lenient,
    )
    from e3_sdk._cli_update import BackgroundUpdateCheck, format_update_notice, should_check_updates

    loaded_cfg = load_config_lenient()
    args._loaded_config = loaded_cfg
    args._config_error_reported = False
    if args.command not in ("open", "config", "archive", "completion"):
        legacy_warning = legacy_archive_config_warning()
        if legacy_warning:
            render_message(legacy_warning, level="warning")
    if loaded_cfg.issues and args.command not in ("open", "config", "archive", "completion"):
        render_message(format_config_error(loaded_cfg), level="error")
        args._config_error_reported = True

    bg_update: Any = None
    config_check = loaded_cfg.sections.get("update", {}).get("check")
    if should_check_updates(args, config_check=config_check):
        bg_update = BackgroundUpdateCheck()
        bg_update.start()
        args._update_check = bg_update
    try:
        rc = int(args.func(args))
    except E3Error as exc:
        render_message(str(exc), level="error")
        return 1
    except KeyboardInterrupt:
        render_message("aborted", level="warning")
        return 130
    if rc == 0 and bg_update is not None:
        update_status = bg_update.current_update()
        if update_status is not None:
            render_message(format_update_notice(update_status), level="note", file=sys.stderr)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
