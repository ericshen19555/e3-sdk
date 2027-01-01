"""Tests for optional archive progress and terminal output."""

from pathlib import Path

from e3_sdk.archive import ConcurrentDownloader, DownloadTask
from e3_sdk.core import MoodleClient


def test_stream_reports_bytes_and_total(tmp_path):
    class Response:
        ok = True
        headers = {"Content-Length": "6"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, chunk_size):
            yield b"abc"
            yield b"def"

    class Session:
        def get(self, *args, **kwargs):
            return Response()

    events = []
    client = MoodleClient("https://example.com", session=Session())
    assert client.download_stream(
        "https://example.com/file", tmp_path / "file",
        progress_callback=lambda delta, total: events.append((delta, total)),
    ) == 6
    assert events == [(3, 6), (3, 6)]


def test_downloader_reports_lifecycle_with_legacy_client(tmp_path):
    class Client:
        def download_stream(self, url, dest, chunk_size):
            dest.write_bytes(b"abc")
            return 3

    events = []
    downloader = ConcurrentDownloader(Client(), max_workers=1, progress_callback=events.append)
    task = DownloadTask("https://example.com/file", tmp_path / "file")
    downloader.download_all([task])
    downloader.download_all([task])
    assert [e["phase"] for e in events] == ["start", "done", "done"]
    assert events[-1]["result"].status == "skipped"


def test_downloader_forwards_byte_progress(tmp_path):
    class Client:
        SUPPORTS_PROGRESS = True

        def download_stream(self, url, dest, chunk_size, progress_callback):
            progress_callback(3, 3)
            return 3

    events = []
    downloader = ConcurrentDownloader(Client(), max_workers=1)
    task = DownloadTask("https://example.com/file", tmp_path / "file")
    downloader.download_all([task], progress_callback=events.append)
    assert [e["phase"] for e in events] == ["start", "bytes", "done"]
    assert events[1]["delta"] == 3
    assert events[1]["total_bytes"] == 3


def test_mail_and_calendar_accept_json_flags():
    from e3_sdk.cli import build_parser

    parser = build_parser()
    assert parser.parse_args(["get", "mail", "--json"]).json
    assert parser.parse_args(["get", "calendar", "--json"]).json


def test_plain_summary(tmp_path, capsys):
    from e3_sdk._cli_ui import render_archive_summary
    from e3_sdk.archive import ArchiveReport

    render_archive_summary(ArchiveReport(output_dir=Path(tmp_path), files_failed=1))
    assert "failed=1" in capsys.readouterr().out


def test_archive_emits_course_stages(tmp_path, monkeypatch):
    from e3_sdk.archive import ArchiveOptions, CourseArchiver, exporter

    course = {"id": 10, "shortname": "1151.123456", "fullname": "1151.123456.Calculus"}
    monkeypatch.setattr(exporter, "get_enrolled_courses", lambda *a, **kw: [course])
    monkeypatch.setattr(exporter, "get_user_course_roles", lambda *a: [])
    monkeypatch.setattr(exporter, "get_course_materials", lambda *a: [])

    class Archiver(CourseArchiver):
        def _archive_materials(self, *args):
            pass

        def _archive_pages(self, *args):
            pass

        def _archive_announcements(self, *args):
            pass

        def _archive_assignments(self, *args):
            pass

    events = []
    options = ArchiveOptions(tmp_path, include_site_news=False, include_quizzes=False,
                             include_grades=False, git_commit=False, event_callback=events.append)
    Archiver(object(), options).run()
    assert [e["type"] for e in events] == [
        "courses_listed", "course_start", "course_stage", "course_stage", "course_stage", "course_done",
    ]
    assert [e["stage"] for e in events if e["type"] == "course_stage"] == [
        "materials", "announcements", "assignments",
    ]


def test_retry_reports_reset_before_new_bytes(tmp_path):
    from e3_sdk.core.errors import MoodleError

    class Client:
        SUPPORTS_PROGRESS = True
        attempts = 0

        def download_stream(self, url, dest, chunk_size, progress_callback):
            self.attempts += 1
            progress_callback(2, 4)
            if self.attempts == 1:
                raise MoodleError("temporary")
            progress_callback(2, 4)
            return 4

    events = []
    downloader = ConcurrentDownloader(Client(), max_workers=1, retry_backoff=0, progress_callback=events.append)
    result = downloader.download_all([DownloadTask("https://example.com/file", tmp_path / "file")])[0]
    assert result.status == "downloaded"
    assert [e["phase"] for e in events] == ["start", "bytes", "retry", "bytes", "bytes", "done"]


def test_rich_tables_and_live_progress_accept_brackets(tmp_path, monkeypatch):
    import pytest
    from e3_sdk import _cli_ui
    from e3_sdk.archive import ArchiveOptions, ArchiveReport

    pytest.importorskip("rich")
    monkeypatch.setattr(_cli_ui, "_can_rich_tty", lambda **kw: True)
    _cli_ui.render_courses([type("Course", (), {
        "id": 1, "term": "1151", "code": "ABC", "display_title": "[Lab] 測試",
        "archive_path": "1151/ABC",
    })()])

    class Archiver:
        def __init__(self, client, options):
            self.options = options

        def run(self):
            for event in [
                {"type": "courses_listed", "total": 1},
                {"type": "course_start", "course": "[Lab] 測試"},
                {"type": "course_stage", "stage": "materials"},
                {"type": "course_done", "course": "[Lab] 測試"},
            ]:
                self.options.event_callback(event)
            return ArchiveReport(tmp_path)

    from e3_sdk.archive import exporter
    monkeypatch.setattr(exporter, "CourseArchiver", Archiver)
    client = type("Client", (), {"base_url": "https://example.com"})()
    assert _cli_ui.run_archive_with_ui(client, ArchiveOptions(tmp_path)).files_failed == 0


def test_render_message_uses_rich_style_on_tty(monkeypatch):
    import io

    import pytest
    from e3_sdk import _cli_ui

    pytest.importorskip("rich")

    class TtyBuffer(io.StringIO):
        def isatty(self):
            return True

    stream = TtyBuffer()
    monkeypatch.setattr(_cli_ui.sys, "stderr", stream)
    monkeypatch.setattr(_cli_ui, "HAS_RICH", True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    _cli_ui.render_message("check permissions", level="warning")
    assert "check permissions" in stream.getvalue()
    assert "\x1b[" in stream.getvalue()


def test_render_message_keeps_plain_text_without_tty(monkeypatch):
    from e3_sdk import _cli_ui

    monkeypatch.setattr(_cli_ui.sys, "stderr", type("Stream", (), {
        "isatty": lambda self: False,
        "write": lambda self, value: writes.append(value),
        "flush": lambda self: None,
    })())
    writes = []
    _cli_ui.render_message("check permissions", level="warning")
    assert "".join(writes) == "warning: check permissions\n"


def test_render_message_honors_no_color(monkeypatch):
    import io

    import pytest
    from e3_sdk import _cli_ui

    pytest.importorskip("rich")

    class TtyBuffer(io.StringIO):
        def isatty(self):
            return True

    stream = TtyBuffer()
    monkeypatch.setattr(_cli_ui.sys, "stderr", stream)
    monkeypatch.setattr(_cli_ui, "HAS_RICH", True)
    monkeypatch.setenv("NO_COLOR", "1")
    _cli_ui.render_message("check permissions", level="warning")
    assert "check permissions" in stream.getvalue()
    assert "\x1b[" not in stream.getvalue()


def test_no_color_active_follows_spec():
    from e3_sdk._cli_theme import no_color_active

    assert no_color_active({}) is False
    assert no_color_active({"NO_COLOR": ""}) is False
    assert no_color_active({"NO_COLOR": "1"}) is True
    assert no_color_active({"TERM": "dumb"}) is True
    assert no_color_active({"TERM": "xterm-256color"}) is False


def test_default_theme_avoids_white_foregrounds():
    from dataclasses import fields

    from e3_sdk._cli_theme import DEFAULT_THEME

    for f in fields(DEFAULT_THEME):
        val = str(getattr(DEFAULT_THEME, f.name))
        fg = val.split(" on ", 1)[0]
        assert "white" not in fg.split(), f"{f.name} uses white foreground: {val!r}"


def test_render_assignments_and_mail_semantic_coloring(monkeypatch):
    import io
    from types import SimpleNamespace

    import pytest
    from e3_sdk import _cli_ui

    pytest.importorskip("rich")
    from rich.console import Console

    class TtyBuffer(io.StringIO):
        def isatty(self):
            return True

    # Rich TTY mode emits semantic ANSI styles
    buf = TtyBuffer()
    monkeypatch.setattr(_cli_ui.sys, "stdout", buf)
    monkeypatch.setattr(_cli_ui, "HAS_RICH", True)
    monkeypatch.setattr(
        _cli_ui,
        "Console",
        lambda *args, **kwargs: Console(file=buf, force_terminal=True, color_system="truecolor", width=120),
    )
    _cli_ui.render_assignments(
        [{"state": "LATE", "duedate": 1700000000, "is_late": True, "grade_for_display": "-", "name": "HW1"}],
        course_id=1,
        course_name="CS101",
    )
    out = buf.getvalue()
    assert "\x1b[1;31mLATE" in out
    assert "\x1b[1;31myes" in out

    buf_mail = TtyBuffer()
    monkeypatch.setattr(_cli_ui.sys, "stdout", buf_mail)
    monkeypatch.setattr(
        _cli_ui,
        "Console",
        lambda *args, **kwargs: Console(file=buf_mail, force_terminal=True, color_system="truecolor", width=120),
    )
    msg = SimpleNamespace(
        unread=True,
        course=SimpleNamespace(shortname="CS101"),
        sender=SimpleNamespace(fullname="Prof"),
        subject="Hello",
        attachments=0,
        time=1700000000,
    )
    _cli_ui.render_mail({"folder": "inbox", "messages": [msg]})
    mail_out = buf_mail.getvalue()
    assert "\x1b[1;33munread" in mail_out

    # Non-TTY stays plain text without ANSI escapes
    plain_buf = io.StringIO()
    monkeypatch.setattr(_cli_ui.sys, "stdout", plain_buf)
    _cli_ui.render_assignments(
        [{"state": "LATE", "duedate": 1700000000, "is_late": True, "grade_for_display": "-", "name": "HW1"}],
        course_id=1,
        course_name="CS101",
    )
    assert "\x1b[" not in plain_buf.getvalue()
    assert "LATE" in plain_buf.getvalue()
