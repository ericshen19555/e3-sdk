# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Optional Rich terminal output for the CLI and archive runner."""

from __future__ import annotations

import sys
import threading
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from e3_sdk.archive.exporter import ArchiveOptions, ArchiveReport
from e3_sdk._cli_theme import DEFAULT_THEME as _THEME, no_color_active
from e3_sdk.core.client import MoodleClient

try:
    from rich.console import Console, Group
    from rich.live import Live
    from rich.panel import Panel
    from rich.progress import (
        BarColumn, DownloadColumn, MofNCompleteColumn, Progress, SpinnerColumn,
        TextColumn, TimeElapsedColumn, TimeRemainingColumn, TransferSpeedColumn,
    )
    from rich.table import Table
    from rich.text import Text

    HAS_RICH = True
except ImportError:
    HAS_RICH = False

_TAIPEI_TZ = timezone(timedelta(hours=8))


def _fmt_ts(ts: int | None) -> str:
    if not ts or ts <= 0:
        return "-"
    return datetime.fromtimestamp(int(ts), tz=_TAIPEI_TZ).strftime("%Y-%m-%d %H:%M")


def _fmt_date(ts: int | None) -> str:
    if not ts or ts <= 0:
        return "---- -- --"
    return datetime.fromtimestamp(int(ts), tz=_TAIPEI_TZ).strftime("%Y-%m-%d")


def _can_rich_stream(stream: Any) -> bool:
    return HAS_RICH and bool(stream.isatty())


def _can_rich_tty(*, stderr: bool = False) -> bool:
    return _can_rich_stream(sys.stderr if stderr else sys.stdout)


def render_message(
    message: str,
    *,
    level: Literal["success", "note", "warning", "error"] = "note",
    file: Any | None = None,
) -> None:
    """Print a CLI status message, using color only on a Rich-capable TTY."""
    stream = file if file is not None else (sys.stdout if level == "success" else sys.stderr)
    styles = {
        "success": _THEME.status_success_strong,
        "note": _THEME.status_info,
        "warning": _THEME.status_warning_strong,
        "error": _THEME.status_error_strong,
    }
    prefix = f"{level}: "
    if _can_rich_stream(stream):
        Console(
            file=stream,
            markup=False,
            highlight=False,
            force_terminal=True,
            color_system=None if no_color_active() else "standard",
        ).print(Text(prefix, style=styles[level]) + Text(message))
    else:
        print(prefix + message, file=stream)


def render_onboarding(
    *,
    site_label: str,
    sso_only: bool = False,
    file: Any | None = None,
) -> None:
    """Display a friendly first-run guide for both TUI and CLI users."""
    stream = file if file is not None else sys.stderr
    header = f"No saved credentials found for {site_label}."
    if sso_only:
        sign_in_line = f"Sign in:  e3 sso --site {site_label}"
    else:
        sign_in_line = (
            "Sign in:  e3 login   (or 'e3 sso --site <id>' for SSO-only sites; 'e3 sites' to list)"
        )
    tui_line = "TUI:      e3         (opens the interactive browser once signed in)"
    cli_line = "CLI:      e3 -h      (list all headless commands: get, archive, config, ws, ...)"

    if _can_rich_stream(stream):
        body = Text()
        body.append(header, style=_THEME.text_strong)
        body.append("\n\n")
        for label, rest in (
            ("Sign in:  ", sign_in_line[len("Sign in:  "):]),
            ("TUI:      ", tui_line[len("TUI:      "):]),
            ("CLI:      ", cli_line[len("CLI:      "):]),
        ):
            body.append(label, style=_THEME.status_info)
            body.append(rest)
            if label != "CLI:      ":
                body.append("\n")
        Console(
            file=stream,
            markup=False,
            highlight=False,
            force_terminal=True,
            color_system=None if no_color_active() else "standard",
        ).print(Panel.fit(body, title="Welcome to e3", border_style=_THEME.panel_border))
    else:
        print(header, file=stream)
        print(file=stream)
        print(sign_in_line, file=stream)
        print(tui_line, file=stream)
        print(cli_line, file=stream)


def _table(title: str, columns: Sequence[str], rows: Sequence[Sequence[str | Text]]) -> None:
    table = Table(title=Text(title), header_style=_THEME.table_header)
    for column in columns:
        table.add_column(column)
    for row in rows:
        table.add_row(*(value if isinstance(value, Text) else Text(str(value)) for value in row))
    Console().print(table)


def _status_text(label: str, style: str | None) -> Text:
    return Text(label, style=style) if style else Text(label)


def _state_style(state: str) -> str | None:
    key = state.strip().upper()
    if key == "LATE":
        return _THEME.status_error_strong
    if key in ("TODO", "UPCOMING"):
        return _THEME.status_warning
    if key == "OPEN":
        return _THEME.status_info
    if key in ("GRADED", "SUBMITTED"):
        return _THEME.status_success
    if key in ("CLOSED", "PAST_DUE"):
        return _THEME.text_muted
    return None


def _bool_style(flag: bool, *, yes_style: str) -> str:
    return yes_style if flag else _THEME.text_muted


def render_sites(sites: Sequence[Any]) -> None:
    rows = []
    for site in sites:
        flags = (["sso-only"] if site.sso_only else [])
        if site.mail_plugin:
            flags.append(f"mail={site.mail_plugin}")
        label = f"{site.label} ({site.name_zh})" if getattr(site, "name_zh", None) else site.label
        rows.append((site.id, site.origin, label, ", ".join(flags) or "-"))
    if _can_rich_tty():
        _table("Built-in Moodle Sites", ("ID", "Origin", "Institution", "Capabilities"), rows)
    else:
        for site in sites:
            flags = (["sso-only"] if site.sso_only else [])
            if site.mail_plugin:
                flags.append(f"mail={site.mail_plugin}")
            suffix = f"  [{', '.join(flags)}]" if flags else ""
            print(f"{site.id:<10} {site.origin:<36} {site.label}{suffix}")


def render_courses(courses: Sequence[Any]) -> None:
    if _can_rich_tty():
        _table(f"Enrolled Courses ({len(courses)})", ("Term", "Code", "Title", "Archive Path"),
               [(c.term or "-", c.code or "-", c.display_title, c.archive_path) for c in courses])
    else:
        for c in courses:
            print(f"{c.archive_path:<32} {c.display_title}")


def render_mail(result: dict[str, Any]) -> None:
    messages = result.get("messages") or []
    title = f"Mail ({result.get('folder', 'inbox')}"
    if result.get("totalcount") is not None:
        title += f", total={result['totalcount']}"
    title += ")"
    if _can_rich_tty():
        _table(title, ("State", "Course", "Sender", "Subject", "Time"), [
            (_status_text("unread" if m.unread else "read",
                          _THEME.status_warning_strong if m.unread else _THEME.text_muted),
             m.course.shortname or "-",
             m.sender.fullname or "-", m.subject + (f" (attachments: {m.attachments})" if m.attachments else ""),
             _fmt_ts(m.time)) for m in messages
        ])
    else:
        print(title)
        for m in messages:
            print(f"[{'*' if m.unread else ' '}] {_fmt_ts(m.time)}  {m.sender.fullname}  {m.subject}")


def render_calendar(events: Sequence[dict[str, Any]], *, upcoming: bool = False) -> None:
    title = "Upcoming Calendar Events" if upcoming else "Actionable Calendar Events"
    if _can_rich_tty():
        rows = []
        for ev in events:
            course = ev.get("course") or {}
            rows.append((_fmt_ts(ev.get("timesort") or ev.get("timestart")),
                         ev.get("reminder_kind") or ev.get("eventtype") or "-",
                         course.get("shortname") or course.get("fullname") or "-",
                         ev.get("normalized_name") or ev.get("name") or "-"))
        _table(f"{title} ({len(events)})", ("Due / Start", "Kind", "Course", "Activity"), rows)
    else:
        for ev in events:
            print(f"{_fmt_ts(ev.get('timesort') or ev.get('timestart'))}  "
                  f"{ev.get('normalized_name') or ev.get('name') or '-'}")


def _discussion_author(item: dict[str, Any]) -> str:
    raw = item.get("author_clean") or item.get("author") or item.get("userfullname")
    if isinstance(raw, dict):
        raw = raw.get("fullname")
    return str(raw).strip() if raw else "-"


def _plain_excerpt(html_text: str, limit: int = 240) -> str:
    if not html_text:
        return ""
    import re
    from html import unescape

    text = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", html_text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    text = unescape(text)
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    joined = " / ".join(lines)
    return joined if len(joined) <= limit else joined[: limit - 1] + "…"


def _fmt_size(size: int | None) -> str:
    if not size:
        return "-"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def render_discussions(
    discussions: Sequence[dict[str, Any]],
    *,
    title: str = "Discussions",
    show_forum: bool = False,
    show_course: bool = False,
    show_posts: bool = False,
    short: bool = False,
) -> None:
    if short:
        if _can_rich_tty():
            console = Console(markup=False, highlight=False)
            for disc in discussions:
                line = Text()
                ts = _fmt_date(disc.get("post_time") or disc.get("timestart") or disc.get("created"))
                line.append(ts, style=_THEME.status_warning)
                line.append(" ")
                if show_course:
                    course = str(disc.get("course_name") or disc.get("course_id") or "-")
                    line.append(f"[{course}]", style=_THEME.item_prefix)
                    line.append(" ")
                if show_forum:
                    forum = str(disc.get("forum_name") or disc.get("forum_type") or "-")
                    line.append(f"[{forum}]", style=_THEME.item_forum)
                    line.append(" ")
                subject = str(disc.get("subject") or disc.get("name") or "-")
                line.append(subject)
                author = _discussion_author(disc)
                if author and author != "-":
                    line.append(f" ({author})", style=_THEME.text_muted)
                console.print(line)
        else:
            for disc in discussions:
                ts = _fmt_date(disc.get("post_time") or disc.get("timestart") or disc.get("created"))
                course = f"[{disc.get('course_name') or disc.get('course_id') or '-'}] " if show_course else ""
                forum = f"[{disc.get('forum_name') or disc.get('forum_type') or '-'}] " if show_forum else ""
                subject = str(disc.get("subject") or disc.get("name") or "-")
                author = _discussion_author(disc)
                author_part = f" ({author})" if author and author != "-" else ""
                print(f"{ts} {course}{forum}{subject}{author_part}")
        return

    if _can_rich_tty():
        columns: list[str] = []
        if show_course:
            columns.append("Course")
        if show_forum:
            columns.append("Forum")
        columns.extend(("Subject", "Author", "Time"))
        rows = []
        for disc in discussions:
            row: list[str] = []
            if show_course:
                row.append(str(disc.get("course_name") or disc.get("course_id") or "-"))
            if show_forum:
                row.append(str(disc.get("forum_name") or disc.get("forum_type") or "-"))
            row.append(str(disc.get("subject") or disc.get("name") or "-"))
            row.append(_discussion_author(disc))
            row.append(_fmt_ts(disc.get("post_time") or disc.get("timestart") or disc.get("created")))
            rows.append(tuple(row))
        _table(f"{title} ({len(discussions)})", columns, rows)
    else:
        for disc in discussions:
            subject = str(disc.get("subject") or disc.get("name") or "-")
            author = _discussion_author(disc)
            ts = _fmt_ts(disc.get("post_time") or disc.get("timestart") or disc.get("created"))
            course = f"[{disc.get('course_name') or disc.get('course_id') or '-'}] " if show_course else ""
            forum = f"[{disc.get('forum_name') or disc.get('forum_type') or '-'}] " if show_forum else ""
            print(f"{ts}  {course}{forum}{subject}  ({author})")
    if show_posts:
        from e3_sdk.domains.announcements import flatten_thread

        for disc in discussions:
            posts = flatten_thread(disc.get("posts") or []) if disc.get("posts") else []
            if not posts:
                continue
            print(f"\n# {disc.get('subject') or disc.get('name') or '-'}")
            for post in posts:
                depth = int(post.get("depth", 0) or 0)
                indent = "  " * depth
                excerpt = _plain_excerpt(str(post.get("message") or ""))
                print(f"{indent}- {_discussion_author(post)} ({_fmt_ts(post.get('created') or post.get('timecreated'))})")
                if excerpt:
                    print(f"{indent}  {excerpt}")


def render_discussion_posts(posts: Sequence[dict[str, Any]], *, discussion_id: int) -> None:
    from e3_sdk.domains.announcements import flatten_thread

    flat = flatten_thread(posts)
    if not flat:
        render_message(f"No posts found for discussion {discussion_id}.", level="note", file=sys.stdout)
        return
    if _can_rich_tty():
        console = Console(markup=False, highlight=False)
        for post in flat:
            depth = int(post.get("depth", 0) or 0)
            prefix = "  " * depth
            header = f"{prefix}{_discussion_author(post)} ({_fmt_ts(post.get('created') or post.get('timecreated'))})"
            console.print(Text(header, style=_THEME.status_info_strong))
            body = _plain_excerpt(str(post.get("message") or ""), limit=2000)
            if body:
                console.print(Text(f"{prefix}{body}"))
            attachments = post.get("attachments") or []
            for att in attachments:
                console.print(Text(f"{prefix}  [attachment] {att.get('filename') or '-'} ({_fmt_size(att.get('filesize'))})"))
    else:
        for post in flat:
            depth = int(post.get("depth", 0) or 0)
            prefix = "  " * depth
            print(f"{prefix}{_discussion_author(post)} ({_fmt_ts(post.get('created') or post.get('timecreated'))})")
            body = _plain_excerpt(str(post.get("message") or ""), limit=2000)
            if body:
                print(f"{prefix}{body}")
            for att in post.get("attachments") or []:
                print(f"{prefix}  [attachment] {att.get('filename') or '-'} ({_fmt_size(att.get('filesize'))})")


def render_materials(
    materials: Any,
    *,
    pages: Sequence[dict[str, Any]] | None = None,
    course_name: str | None = None,
) -> None:
    rows = []
    for item in materials.items:
        if item.modname == "supervideo":
            info = f"skipped: {item.skipped_reason}"
        elif item.kind == "url":
            info = item.url or item.href or "-"
        elif item.files:
            total = sum(f.size or 0 for f in item.files)
            info = f"{len(item.files)} file(s), {_fmt_size(total)}"
        else:
            info = item.kind
        rows.append((
            item.section_name or f"section_{item.section_id}",
            item.kind,
            item.title,
            info,
        ))
    label = course_name or str(materials.course_id)
    if _can_rich_tty():
        _table(
            f"Course Materials — {label} ({len(rows)})",
            ("Section", "Kind", "Title", "Details"),
            rows,
        )
    else:
        for sec, kind, title, info in rows:
            print(f"[{kind:<10}] {sec}  {title}  ({info})")
    if pages:
        print(f"\nPages ({len(pages)}):")
        for page in pages:
            excerpt = _plain_excerpt(str(page.get("content") or ""))
            print(f"- {page.get('name') or '-'}")
            if excerpt:
                print(f"  {excerpt}")


def render_assignments(
    assignments: Sequence[dict[str, Any]],
    *,
    course_id: int,
    course_name: str | None = None,
) -> None:
    rows = []
    for assign in assignments:
        due = _fmt_ts(assign.get("duedate"))
        if assign.get("due_is_midnight"):
            due += " *"
        is_late_val = assign.get("is_late")
        late_str = "-" if is_late_val is None else ("yes" if is_late_val else "no")
        rows.append((
            str(assign.get("state") or "-"),
            due,
            late_str,
            str(assign.get("grade_for_display") or "-"),
            str(assign.get("name") or "-"),
        ))
    label = course_name or str(course_id)
    if _can_rich_tty():
        styled_rows: list[tuple[str | Text, ...]] = []
        for assign in assignments:
            state_str = str(assign.get("state") or "-")
            is_late_val = assign.get("is_late")
            if is_late_val is None:
                late_text = _status_text("-", _THEME.text_muted)
            else:
                is_late = bool(is_late_val)
                late_text = _status_text(
                    "yes" if is_late else "no",
                    _bool_style(is_late, yes_style=_THEME.status_error_strong),
                )
            due = _fmt_ts(assign.get("duedate"))
            if assign.get("due_is_midnight"):
                due += " *"
            styled_rows.append((
                _status_text(state_str, _state_style(state_str)),
                due,
                late_text,
                str(assign.get("grade_for_display") or "-"),
                str(assign.get("name") or "-"),
            ))
        _table(
            f"Assignments — {label} ({len(styled_rows)})",
            ("State", "Due", "Late", "Grade", "Name"),
            styled_rows,
        )
    else:
        for state, due, late, grade, name in rows:
            print(f"{state:<10} {due:<18} late={late:<3} grade={grade:<10} {name}")


def render_quizzes(
    quizzes: Sequence[dict[str, Any]],
    *,
    course_id: int,
    show_attempts: bool = False,
    course_name: str | None = None,
) -> None:
    rows = []
    for quiz in quizzes:
        rows.append((
            str(quiz.get("state") or "-"),
            _fmt_ts(quiz.get("timeopen")),
            _fmt_ts(quiz.get("timeclose")),
            str(len(quiz.get("attempts_list") or [])),
            str(quiz.get("computed_grade") if quiz.get("computed_grade") is not None else "-"),
            str(quiz.get("name") or "-"),
        ))
    label = course_name or str(course_id)
    if _can_rich_tty():
        styled_rows: list[tuple[str | Text, ...]] = [
            (_status_text(state, _state_style(state)), opened, closed, attempts, grade, name)
            for state, opened, closed, attempts, grade, name in rows
        ]
        _table(
            f"Quizzes — {label} ({len(styled_rows)})",
            ("State", "Open", "Close", "Attempts", "Grade", "Name"),
            styled_rows,
        )
    else:
        for state, opened, closed, attempts, grade, name in rows:
            print(f"{state:<10} open={opened:<16} close={closed:<16} attempts={attempts} grade={grade}  {name}")
    if show_attempts:
        for quiz in quizzes:
            attempts_list = quiz.get("attempts_list") or []
            if not attempts_list:
                continue
            print(f"\nAttempts for {quiz.get('name') or quiz.get('id')}:")
            for att in attempts_list:
                print(
                    f"  #{att.get('attempt')} state={att.get('state')} "
                    f"sumgrades={att.get('sumgrades')} finished={_fmt_ts(att.get('timefinish'))}"
                )


def render_quiz_review(review: dict[str, Any], *, attempt_id: int) -> None:
    attempt = review.get("attempt") or {}
    questions = review.get("questions") or []
    grade = review.get("grade")
    summary = (
        f"Quiz attempt {attempt_id}: state={attempt.get('state') or '-'}, "
        f"grade={grade if grade is not None else '-'}, questions={len(questions)}"
    )
    if _can_rich_tty():
        Console().print(Panel.fit(Text(summary), title="Quiz Attempt Review", border_style=_THEME.panel_border))
        rows = []
        for q in questions:
            rows.append((
                str(q.get("slot") or "-"),
                str(q.get("type") or "-"),
                str(q.get("status") or "-"),
                str(q.get("mark") if q.get("mark") is not None else "-"),
            ))
        if rows:
            _table("Questions", ("Slot", "Type", "Status", "Mark"), rows)
    else:
        print(summary)
        for q in questions:
            print(
                f"  slot={q.get('slot')} type={q.get('type')} "
                f"status={q.get('status')} mark={q.get('mark')}"
            )


def render_grades_overview(
    grades: Sequence[dict[str, Any]],
    *,
    course_names: dict[int, str] | None = None,
) -> None:
    names = course_names or {}
    rows = []
    for entry in grades:
        cid = entry.get("courseid")
        course_label = names.get(cid) if cid is not None else None
        rows.append((
            course_label or (str(cid) if cid is not None else "-"),
            str(entry.get("grade_decoded") or entry.get("grade") or "-"),
            "yes" if entry.get("is_graded") else "no",
            str(entry.get("rank") if entry.get("rank") is not None else "-"),
        ))
    if _can_rich_tty():
        styled_rows: list[tuple[str | Text, ...]] = [
            (course_label, grade,
             _status_text(graded, _bool_style(graded == "yes", yes_style=_THEME.status_success)),
             rank)
            for course_label, grade, graded, rank in rows
        ]
        _table(f"Grade Overview ({len(styled_rows)})", ("Course", "Grade", "Graded", "Rank"), styled_rows)
    else:
        for course_label, grade, graded, rank in rows:
            print(f"{course_label:<28} grade={grade:<12} graded={graded:<3} rank={rank}")


def render_grade_items(
    items: Sequence[dict[str, Any]],
    *,
    course_id: int,
    course_name: str | None = None,
) -> None:
    rows = []
    for item in items:
        rows.append((
            str(item.get("itemname") or item.get("itemtype") or "-"),
            str(item.get("gradeformatted") or "-"),
            str(item.get("rangeformatted") or "-"),
            str(item.get("percentageformatted") or "-"),
            str(item.get("weightformatted") or "-"),
            "yes" if item.get("gradeishidden") else "no",
        ))
    label = course_name or str(course_id)
    if _can_rich_tty():
        _table(
            f"Grades — {label} ({len(rows)})",
            ("Item", "Grade", "Range", "Percentage", "Weight", "Hidden"),
            rows,
        )
    else:
        for name, grade, rng, pct, wt, hidden in rows:
            print(f"{name:<32} {grade:<10} ({rng})  {pct:<8} weight={wt:<8} hidden={hidden}")


def render_teaching_courses(courses: Sequence[dict[str, Any]]) -> None:
    rows = []
    for c in courses:
        rows.append((
            str(c.get("archive_path") or "-"),
            "yes" if c.get("can_manage") else "no",
            str(c.get("display_title") or c.get("shortname") or "-"),
        ))
    if _can_rich_tty():
        _table(f"Teaching Courses ({len(rows)})", ("Archive Path", "Manage", "Title"), rows)
    else:
        for path, manage, title in rows:
            print(f"{path:<32} manage={manage:<3} {title}")


def render_roster(
    roster: Sequence[dict[str, Any]],
    *,
    course_id: int,
    course_name: str | None = None,
) -> None:
    rows = []
    for person in roster:
        roles = ", ".join(str(r) for r in (person.get("roles") or [])) or "-"
        rows.append((
            str(person.get("student_id") or "-"),
            str(person.get("display_name") or person.get("fullname") or "-"),
            roles,
            str(person.get("email") or "-"),
        ))
    label = course_name or str(course_id)
    if _can_rich_tty():
        _table(f"Roster — {label} ({len(rows)})", ("Student ID", "Name", "Roles", "Email"), rows)
    else:
        for sid, name, roles, email in rows:
            print(f"{sid:<12} {name:<16} [{roles}] {email}")


def render_teaching_submissions(
    bundle: dict[str, Any],
    *,
    course_name: str | None = None,
    assign_name: str | None = None,
) -> None:
    participants = bundle.get("participants") or []
    rows = []
    for p in participants:
        grade_val = p.get("grade")
        if isinstance(grade_val, dict):
            grade_str = str(grade_val.get("grade") or "-") if grade_val.get("is_graded") else "-"
        else:
            grade_str = str(grade_val) if grade_val is not None else "-"
        is_graded = bool(p.get("is_graded") if "is_graded" in p else p.get("graded"))
        rows.append((
            str(p.get("student_id") or "-"),
            str(p.get("display_name") or p.get("fullname") or "-"),
            "yes" if p.get("submitted") else "no",
            "yes" if is_graded else "no",
            grade_str,
            "yes" if p.get("outside_table") else "no",
        ))
    course_label = course_name or str(bundle.get("course_id"))
    assign_label = assign_name or str(bundle.get("assign_id"))
    if _can_rich_tty():
        styled_rows: list[tuple[str | Text, ...]] = [
            (sid, name,
             _status_text(submitted, _bool_style(submitted == "yes", yes_style=_THEME.status_success)),
             _status_text(graded, _bool_style(graded == "yes", yes_style=_THEME.status_success)),
             grade_str,
             _status_text(outside, _bool_style(outside == "yes", yes_style=_THEME.status_warning)))
            for sid, name, submitted, graded, grade_str, outside in rows
        ]
        _table(
            f"Submissions — {course_label} / {assign_label} ({len(styled_rows)})",
            ("Student ID", "Name", "Submitted", "Graded", "Grade", "Outside"),
            styled_rows,
        )
    else:
        for sid, name, submitted, graded, grade_str, outside in rows:
            print(f"{sid:<12} {name:<16} sub={submitted:<3} graded={graded:<3} grade={grade_str:<8} outside={outside}")


def render_json_pretty(data: Any) -> None:
    import json

    if _can_rich_tty():
        Console().print_json(data=data)
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def run_archive_with_ui(
    client: MoodleClient, options: ArchiveOptions, *, quiet: bool = False, json_output: bool = False
) -> ArchiveReport:
    """Run the archive with live terminal progress when available."""
    from e3_sdk.archive.exporter import CourseArchiver
    if quiet or json_output or not _can_rich_tty(stderr=True):
        return CourseArchiver(client, options).run()

    console = Console(stderr=True, markup=False, highlight=False)
    overall = Progress(SpinnerColumn(), TextColumn("{task.description}", markup=False),
                       BarColumn(bar_width=28), MofNCompleteColumn(), TimeElapsedColumn(), console=console)
    downloads = Progress(SpinnerColumn(), TextColumn("  {task.description}", markup=False),
                         BarColumn(bar_width=24), DownloadColumn(), TransferSpeedColumn(),
                         TimeRemainingColumn(), console=console)
    lock = threading.Lock()
    course_task = overall.add_task("Fetching enrolled courses...", total=None)
    download_tasks: dict[int, Any] = {}
    current_course = ""

    def on_event(ev: dict[str, Any]) -> None:
        nonlocal current_course
        with lock:
            kind = ev.get("type")
            if kind == "courses_listed":
                overall.update(course_task, total=int(ev["total"]), description="Syncing courses")
            elif kind == "course_skip":
                overall.advance(course_task)
                console.print(Text(f"skip  {ev['course']} (no updates)", style=_THEME.text_muted))
            elif kind == "course_start":
                current_course = str(ev["course"])
                overall.update(course_task, description=current_course)
            elif kind == "course_stage":
                overall.update(course_task, description=f"{current_course} ({ev['stage']})")
            elif kind == "course_done":
                overall.advance(course_task)
                console.print(Text("✓  ", style=_THEME.status_success_strong) + Text(str(ev["course"])))
            elif kind == "git_start":
                overall.update(course_task, description=f"Committing to Git ({ev['count']} batches)")
            elif kind == "download":
                phase, index = ev.get("phase"), ev["index"]
                if phase == "start":
                    task = ev["task"]
                    download_tasks[index] = downloads.add_task(
                        task.dest_path.name, total=task.expected_size or None)
                elif phase == "bytes" and index in download_tasks:
                    tid = download_tasks[index]
                    if ev.get("total_bytes") is not None:
                        downloads.update(tid, total=ev["total_bytes"])
                    downloads.advance(tid, ev["delta"])
                elif phase == "retry" and index in download_tasks:
                    downloads.reset(download_tasks[index])
                elif phase == "done" and index in download_tasks:
                    downloads.remove_task(download_tasks.pop(index))

    def combined_event(ev: dict[str, Any]) -> None:
        on_event(ev)
        if options.event_callback is not None:
            options.event_callback(ev)

    ui_options = replace(options, progress_callback=None, event_callback=combined_event)
    console.print(Panel.fit(Text(f"Source: {client.base_url}\nTarget: {options.output_dir}"),
                            title="e3-sdk Archive Sync", border_style=_THEME.panel_border))
    with Live(Group(overall, downloads), console=console, refresh_per_second=10):
        return CourseArchiver(client, ui_options).run()


def render_archive_summary(report: ArchiveReport) -> None:
    if not _can_rich_tty():
        print(f"Archived {report.courses_processed} course(s) "
              f"({report.courses_skipped_unchanged} unchanged); "
              f"downloaded={report.files_downloaded}, skipped={report.files_skipped}, "
              f"failed={report.files_failed}, supervideos_skipped={report.supervideos_skipped}, "
              f"commits={len(report.commits)}")
    else:
        table = Table(show_header=False, box=None, padding=(0, 2))
        table.add_column("Metric", style=_THEME.table_header)
        table.add_column("Value")
        table.add_row("Courses", f"{report.courses_processed} processed, {report.courses_skipped_unchanged} unchanged")
        table.add_row("Files", f"{report.files_downloaded} downloaded, {report.files_skipped} skipped, "
                      f"{report.files_failed} failed")
        table.add_row("Supervideo", f"{report.supervideos_skipped} skipped (no read-only URL)")
        table.add_row("Git commits", Text(f"{len(report.commits)} " + ", ".join(report.commits[:5])))
        Console().print(Panel(table, title="Archive Summary",
                              border_style=_THEME.panel_border_err if report.files_failed else _THEME.panel_border_ok))
    for warning in report.warnings:
        render_message(warning, level="warning")
