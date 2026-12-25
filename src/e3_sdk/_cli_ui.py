# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Optional Rich terminal output for the CLI and archive runner."""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from e3_sdk.archive.exporter import ArchiveOptions, ArchiveReport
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
        "success": "bold green",
        "note": "cyan",
        "warning": "bold yellow",
        "error": "bold red",
    }
    prefix = f"{level}: "
    if _can_rich_stream(stream):
        color_system = (
            None if "NO_COLOR" in os.environ or os.environ.get("TERM") == "dumb" else "standard"
        )
        Console(
            file=stream,
            markup=False,
            highlight=False,
            force_terminal=True,
            color_system=color_system,
        ).print(Text(prefix, style=styles[level]) + Text(message))
    else:
        print(prefix + message, file=stream)


def _table(title: str, columns: Sequence[str], rows: Sequence[Sequence[str]]) -> None:
    table = Table(title=Text(title), header_style="bold cyan")
    for column in columns:
        table.add_column(column)
    for row in rows:
        table.add_row(*(Text(str(value)) for value in row))
    Console().print(table)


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
        _table(f"Enrolled Courses ({len(courses)})", ("ID", "Term", "Code", "Title", "Archive Path"),
               [(str(c.id), c.term or "-", c.code or "-", c.display_title, c.archive_path) for c in courses])
    else:
        for c in courses:
            print(f"{c.id:<8} {c.archive_path:<32} {c.display_title}")


def render_mail(result: dict[str, Any]) -> None:
    messages = result.get("messages") or []
    title = f"Mail ({result.get('folder', 'inbox')}"
    if result.get("totalcount") is not None:
        title += f", total={result['totalcount']}"
    title += ")"
    if _can_rich_tty():
        _table(title, ("ID", "State", "Course", "Sender", "Subject", "Time"), [
            (str(m.id), "unread" if m.unread else "read", m.course.shortname or "-",
             m.sender.fullname or "-", m.subject + (f" (attachments: {m.attachments})" if m.attachments else ""),
             _fmt_ts(m.time)) for m in messages
        ])
    else:
        print(title)
        for m in messages:
            print(f"[{'*' if m.unread else ' '}] {m.id:<8} {_fmt_ts(m.time)}  {m.sender.fullname}  {m.subject}")


def render_calendar(events: Sequence[dict[str, Any]], *, upcoming: bool = False) -> None:
    title = "Upcoming Calendar Events" if upcoming else "Actionable Calendar Events"
    if _can_rich_tty():
        rows = []
        for ev in events:
            course = ev.get("course") or {}
            rows.append((_fmt_ts(ev.get("timesort") or ev.get("timestart")),
                         ev.get("reminder_kind") or ev.get("eventtype") or "-",
                         course.get("shortname") or course.get("fullname") or "-",
                         ev.get("normalized_name") or ev.get("name") or "-",
                         str(ev["cmid"]) if ev.get("cmid") is not None else "-"))
        _table(f"{title} ({len(events)})", ("Due / Start", "Kind", "Course", "Activity", "cmid"), rows)
    else:
        for ev in events:
            print(f"{_fmt_ts(ev.get('timesort') or ev.get('timestart'))}  "
                  f"{ev.get('normalized_name') or ev.get('name') or '-'}")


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
                console.print(f"skip  {ev['course']} (no updates)")
            elif kind == "course_start":
                current_course = str(ev["course"])
                overall.update(course_task, description=current_course)
            elif kind == "course_stage":
                overall.update(course_task, description=f"{current_course} ({ev['stage']})")
            elif kind == "course_done":
                overall.advance(course_task)
                console.print(f"✓  {ev['course']}")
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
                            title="e3-sdk Archive Sync", border_style="cyan"))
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
        table.add_column("Metric", style="bold cyan")
        table.add_column("Value")
        table.add_row("Courses", f"{report.courses_processed} processed, {report.courses_skipped_unchanged} unchanged")
        table.add_row("Files", f"{report.files_downloaded} downloaded, {report.files_skipped} skipped, "
                      f"{report.files_failed} failed")
        table.add_row("Supervideo", f"{report.supervideos_skipped} skipped (no read-only URL)")
        table.add_row("Git commits", Text(f"{len(report.commits)} " + ", ".join(report.commits[:5])))
        Console().print(Panel(table, title="Archive Summary", border_style="red" if report.files_failed else "green"))
    for warning in report.warnings:
        render_message(warning, level="warning")
