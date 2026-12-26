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

"""Interactive setup wizard for ``e3 archive init``."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path
from typing import Any

from e3_sdk._cli_env import (
    offer_password_save,
    resolve_config,
    run_with_client,
    save_login_token,
    save_password,
)
from e3_sdk._cli_prompt import is_interactive
from e3_sdk._cli_ui import render_message
from e3_sdk.archive.config import (
    default_archive_config_path,
    load_archive_config,
    write_archive_config,
)
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error
from e3_sdk.core.sites import BUILTIN_SITES
from e3_sdk.domains.courses import get_enrolled_courses, parse_course


def _prompt_text(label: str, *, default: str | None = None) -> str:
    suffix = f" [{default}]" if default else ""
    try:
        raw = input(f"{label}{suffix}: ").strip()
    except (EOFError, KeyboardInterrupt) as exc:
        print(file=sys.stderr)
        raise E3Error("Archive setup cancelled.") from exc
    return raw or (default or "")


def _prompt_yes_no(label: str, *, default: bool = False) -> bool:
    hint = "Y/n" if default else "y/N"
    try:
        raw = input(f"{label} [{hint}] ").strip().lower()
    except (EOFError, KeyboardInterrupt) as exc:
        print(file=sys.stderr)
        raise E3Error("Archive setup cancelled.") from exc
    if not raw:
        return default
    return raw in {"y", "yes"}


def _prompt_positive_int(label: str, *, default: int) -> int:
    while True:
        raw = _prompt_text(label, default=str(default))
        if raw.isdigit() and int(raw) >= 1:
            return int(raw)
        render_message("Please enter a positive integer.", level="warning")


def _prompt_locale(default: str) -> str:
    while True:
        raw = _prompt_text("Commit message type locale (zh/en)", default=default).lower()
        if raw in {"zh", "en"}:
            return raw
        render_message("Please enter 'zh' or 'en'.", level="warning")


def _parse_exclusion_indices(raw: str, max_index: int) -> list[int]:
    """Parse comma/space-separated 1-based indices into unique sorted integers."""
    if not raw.strip():
        return []
    indices: list[int] = []
    tokens = raw.replace(",", " ").split()
    for token in tokens:
        if not token.isdigit():
            raise ValueError(f"Invalid selection {token!r}; expected numbers like '1,3'.")
        idx = int(token)
        if idx < 1 or idx > max_index:
            raise ValueError(f"Selection {idx} is out of range (1..{max_index}).")
        if idx not in indices:
            indices.append(idx)
    return sorted(indices)


def run_archive_init(args: argparse.Namespace) -> int:
    """Guide an interactive user through auth, archive settings, and exclusions."""
    if not is_interactive(args):
        raise E3Error("e3 archive init requires an interactive terminal.")

    config = resolve_config(args, require_explicit_exists=False)
    site_ids = ", ".join(site.id for site in BUILTIN_SITES)
    print(f"Available built-in sites: {site_ids}", file=sys.stderr)
    current_site = config.site_id or config.base_url
    chosen_site = _prompt_text("Site ID or HTTPS Moodle URL", default=current_site)

    if chosen_site != current_site:
        if chosen_site.startswith(("http://", "https://")):
            args.url = chosen_site
            args.site = None
        else:
            args.site = chosen_site
            args.url = None
        config = resolve_config(args, require_explicit_exists=False)

    if config.sso_only:
        render_message(
            f"Site {config.site_id or config.base_url!r} is SSO-only and cannot auto-refresh "
            "credentials in the background.",
            level="warning",
        )
        if not config.saved_token:
            raise E3Error(
                f"Run 'e3 sso --site {config.site_id or config.base_url}' first, "
                "then re-run 'e3 archive init'."
            )
    elif not config.saved_token:
        username = _prompt_text("Username", default=config.username)
        if not username:
            raise E3Error("Username is required.")
        try:
            password = getpass.getpass(f"Password for {username} ({config.base_url}): ")
        except (EOFError, KeyboardInterrupt) as exc:
            print(file=sys.stderr)
            raise E3Error("Archive setup cancelled.") from exc
        with MoodleClient.login(config.base_url, username, password, read_only=True) as client:
            token = client.token or ""
        if config.env_enabled:
            saved_path = save_login_token(args, config, token)
            render_message(f"Saved token to {saved_path}", level="success")
            render_message(
                "Scheduled background sync needs a saved password to refresh expired tokens.",
                level="note",
            )
            offer_password_save(config, username, password, interactive=True)
        else:
            render_message("Login succeeded (local credential storage is disabled).", level="success")
        config = resolve_config(args, require_explicit_exists=False)
    elif not config.saved_password and config.env_enabled and config.env_path is not None:
        render_message(
            "Scheduled background sync needs a saved password to refresh expired tokens.",
            level="note",
        )
        if _prompt_yes_no("Save password for background auto-refresh?", default=False):
            username = _prompt_text("Username", default=config.username)
            if not username:
                raise E3Error("Username is required.")
            try:
                password = getpass.getpass(f"Password for {username} ({config.base_url}): ")
            except (EOFError, KeyboardInterrupt) as exc:
                print(file=sys.stderr)
                raise E3Error("Archive setup cancelled.") from exc
            with MoodleClient.login(config.base_url, username, password, read_only=True) as client:
                if client.token:
                    save_login_token(args, config, client.token)
            render_message(
                "saving your password stores it as plaintext in the local env file. "
                "The file is restricted to your OS user (0600), but processes running as you, "
                "root, and exposed backups can still read it.",
                level="warning",
            )
            save_password(config.env_path, password, username)
            render_message(f"saved E3_USERNAME and E3_PASSWORD to {config.env_path}", level="note")

    config_path = Path(args.config).expanduser() if args.config else default_archive_config_path()
    existing: dict[str, Any] = {}
    if config_path.exists():
        try:
            existing = load_archive_config(config_path)
        except ValueError as exc:
            render_message(f"Ignoring invalid existing config {config_path}: {exc}", level="warning")

    default_out = str(existing.get("output_dir") or (Path.home() / "e3-archive"))
    output_dir = Path(_prompt_text("Archive output directory", default=default_out)).expanduser()
    max_workers = _prompt_positive_int(
        "Max concurrent downloads",
        default=int(existing.get("max_workers", 4)),
    )
    include_mail = _prompt_yes_no(
        "Include internal mail index?",
        default=bool(existing.get("include_mail", False)),
    )
    include_grades = _prompt_yes_no(
        "Include gradebooks?",
        default=bool(existing.get("include_grades", True)),
    )
    commit_locale = _prompt_locale(str(existing.get("commit_locale", "zh")))

    exclude_course_ids: list[int] = list(existing.get("exclude_course_ids", []))
    try:
        raw_courses = run_with_client(
            args,
            lambda client: get_enrolled_courses(
                client,
                include_test_zone=False,
                strip_images=True,
            ),
        )
        courses = [parse_course(c) for c in raw_courses]
    except E3Error as exc:
        render_message(f"Skipping course exclusion picker: {exc}", level="warning")
        courses = []

    if courses:
        print("\nEnrolled courses:", file=sys.stderr)
        for idx, course in enumerate(courses, start=1):
            label = course.display_title or course.shortname or str(course.id)
            prefix = f"{course.term} " if course.term else ""
            print(f"  {idx:>2}. {prefix}{label}", file=sys.stderr)
        while True:
            raw_sel = _prompt_text(
                "Exclude any courses? Enter numbers (e.g. 1,3) or press Enter for none",
                default="",
            )
            try:
                indices = _parse_exclusion_indices(raw_sel, len(courses))
            except ValueError as exc:
                render_message(str(exc), level="warning")
                continue
            exclude_course_ids = sorted({courses[i - 1].id for i in indices})
            break

    settings: dict[str, Any] = {
        "output_dir": str(output_dir),
        "max_workers": max_workers,
        "include_mail": include_mail,
        "include_grades": include_grades,
        "commit_locale": commit_locale,
    }
    if exclude_course_ids:
        settings["exclude_course_ids"] = exclude_course_ids
    elif "include_course_ids" in existing:
        settings["include_course_ids"] = list(existing["include_course_ids"])

    written = write_archive_config(config_path, settings)
    render_message(f"Saved archive config to {written}", level="success")
    print("Next steps:", file=sys.stderr)
    print("  1. Run 'e3 archive' to sync your courses once.", file=sys.stderr)
    print("  2. Run 'e3 schedule install --every 30m' for automatic background sync.", file=sys.stderr)
    return 0
