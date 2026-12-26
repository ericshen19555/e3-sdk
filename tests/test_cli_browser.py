"""Tests for the Superfile-style interactive browser, VFS nodes, and CLI dispatch."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from e3_sdk import _cli_vfs, cli
from e3_sdk._cli_browser import BrowserState
from e3_sdk._cli_vfs import (
    VfsNode,
    build_announcements_root,
    build_assignments_root,
    build_course_grades_root,
    build_grades_overview_root,
    build_mail_root,
    build_materials_root,
    build_quizzes_root,
    build_workspace_root,
    collect_export_plan,
    execute_export_plan,
)
from e3_sdk.domains.materials import CourseMaterials, MaterialFile, MaterialItem


class _FakeClient:
    base_url = "https://e3.example"

    def __init__(self) -> None:
        self.downloaded: list[tuple[str, Path]] = []

    def download_stream(self, url: str, dest: Path, chunk_size: int = 1024, **kw: Any) -> int:
        content = f"bytes:{url}".encode("utf-8")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        self.downloaded.append((url, dest))
        return len(content)


def _sample_materials() -> CourseMaterials:
    slide = MaterialFile(
        key="k1",
        filename="week1.pdf",
        filepath="/",
        url="https://e3.example/webservice/pluginfile.php/1/week1.pdf",
        size=100,
        ext="pdf",
        kind="pdf",
        is_video=False,
        timemodified=1700000000,
    )
    return CourseMaterials(
        course_id=42,
        sections=[],
        items=[
            MaterialItem(
                cmid=101,
                instance=1,
                modname="resource",
                kind="resource",
                title="Week 1 Slides",
                section_id=1,
                section_name="Week 1",
                visible=True,
                description="<p>Intro slides</p>",
                afterlink="",
                url=None,
                href=None,
                files=[slide],
                intro_files=[],
                dates={},
                raw_dates=[],
                timemodified=1700000000,
            ),
            MaterialItem(
                cmid=102,
                instance=2,
                modname="supervideo",
                kind="video",
                title="Recorded Lecture",
                section_id=1,
                section_name="Week 1",
                visible=True,
                description="",
                afterlink="",
                url=None,
                href="https://e3.example/mod/supervideo/view.php?id=102",
                files=[],
                intro_files=[],
                dates={},
                raw_dates=[],
                timemodified=0,
                skipped_reason="mod_supervideo exposes no read-only source URL",
            ),
            MaterialItem(
                cmid=103,
                instance=3,
                modname="url",
                kind="url",
                title="Course Website",
                section_id=1,
                section_name="Week 1",
                visible=True,
                description="<p>External site</p>",
                afterlink="",
                url="https://example.edu",
                href="https://example.edu",
                files=[],
                intro_files=[],
                dates={},
                raw_dates=[],
                timemodified=0,
            ),
        ],
        folders=[],
        resources=[],
        urls=[],
        pages=[],
        labels=[],
        supervideo_items=[],
    )


def test_workspace_root_contains_archive_domains():
    root = build_workspace_root(_FakeClient())
    labels = [n.label for n in root.load_children()]
    assert labels == ["courses", "announcements", "grades", "site_news", "mail", "calendar"]


def test_materials_vfs_and_selective_export(tmp_path: Path):
    client = _FakeClient()
    mat_root = build_materials_root(client, 42, materials=_sample_materials())
    sections = mat_root.load_children()
    assert len(sections) == 1
    assert sections[0].label == "Week 1"

    items = sections[0].load_children()
    assert [it.label for it in items] == ["Week 1 Slides", "Recorded Lecture", "Course Website"]
    assert items[1].downloadable is False
    assert "SKIP" in items[1].badge
    assert "mod_supervideo" in items[1].load_preview()

    plan = collect_export_plan(items, tmp_path)
    assert len(plan.downloads) == 1
    assert any(g.dest_path.name == "link.md" for g in plan.generated)
    assert any(g.dest_path.name == "intro.md" for g in plan.generated)
    assert len(plan.skipped) == 1
    assert "Recorded Lecture" in plan.skipped[0]

    res = execute_export_plan(client, plan, tmp_path)
    assert res.downloaded == 1
    assert res.written_files == 2
    assert res.failed == 0
    assert (tmp_path / "101_Week 1 Slides" / "week1.pdf").exists()
    assert (tmp_path / "103_Course Website" / "link.md").read_text(encoding="utf-8").find("https://example.edu") != -1


def test_grades_announcements_assignments_quizzes_mail_roots(monkeypatch, tmp_path: Path):
    client = _FakeClient()

    monkeypatch.setattr(
        _cli_vfs,
        "get_overview_grades",
        lambda c: [{"courseid": 42, "grade_decoded": "95.00", "is_graded": True}],
    )
    monkeypatch.setattr(
        _cli_vfs,
        "get_enrolled_courses",
        lambda c, **kw: [{"id": 42, "shortname": "CS101_1141", "fullname": "CS101 Algorithms"}],
    )
    monkeypatch.setattr(
        _cli_vfs,
        "get_course_grade_items",
        lambda c, cid, **kw: [
            {"itemname": "Midterm", "gradeformatted": "90", "rangeformatted": "0-100", "percentageformatted": "90%", "weightformatted": "40%", "gradeishidden": False}
        ],
    )
    grades_overview = build_grades_overview_root(client)
    courses = grades_overview.load_children()
    assert len(courses) == 1
    assert courses[0].badge == "95.00"
    grade_items = courses[0].load_children()
    assert grade_items[0].label == "Midterm"

    grade_plan = collect_export_plan([courses[0]], tmp_path / "g")
    grade_res = execute_export_plan(client, grade_plan, tmp_path / "g")
    assert grade_res.written_files == 2

    monkeypatch.setattr(
        _cli_vfs,
        "get_all_announcements",
        lambda c, **kw: [
            {"discussion": 7, "course_id": 42, "course_name": "Algorithms", "subject": "HW1", "author_clean": "TA", "post_time": 1700000000}
        ],
    )
    monkeypatch.setattr(
        _cli_vfs,
        "get_discussion_posts",
        lambda c, did: [{"id": 1, "depth": 0, "author_clean": "TA", "created": 1700000000, "message": "<p>Hello</p>", "attachments": []}],
    )
    ann_root = build_announcements_root(client, course_id=None)
    discs = ann_root.load_children()
    assert len(discs) == 1
    assert "Hello" in discs[0].load_preview()

    monkeypatch.setattr(
        _cli_vfs,
        "get_course_assignments",
        lambda c, cid, **kw: [
            {"id": 5, "name": "Lab 1", "state": "todo", "duedate": 1700000000, "intro": "<p>Do lab</p>", "intro_attachments": []}
        ],
    )
    assign_root = build_assignments_root(client, 42)
    assigns = assign_root.load_children()
    assert assigns[0].label == "Lab 1"
    assert "Do lab" in assigns[0].load_preview()

    monkeypatch.setattr(
        _cli_vfs,
        "get_course_quizzes",
        lambda c, cid, **kw: [
            {"id": 8, "name": "Quiz 1", "state": "finished", "attempts_list": [{"id": 500, "attempt": 1, "state": "finished", "sumgrades": 9.0}]}
        ],
    )
    monkeypatch.setattr(
        _cli_vfs,
        "get_attempt_review",
        lambda c, aid: {"attempt": {"state": "finished"}, "grade": 90, "questions": [{"slot": 1, "type": "multichoice", "status": "Correct", "mark": "1"}]},
    )
    quiz_root = build_quizzes_root(client, 42)
    quizzes = quiz_root.load_children()
    attempts = quizzes[0].load_children()
    assert "Correct" in attempts[0].load_preview()
    q_plan = collect_export_plan([quizzes[0]], tmp_path / "q")
    names = {g.dest_path.name for g in q_plan.generated}
    assert {"quiz.md", "attempt_1.json", "attempt_1_review.json"} <= names

    monkeypatch.setattr(
        _cli_vfs,
        "list_mail",
        lambda c, **kw: {
            "folder": "inbox",
            "messages": [{"subject": "Welcome", "sender": {"fullname": "Admin"}, "course": {"shortname": "CS101"}, "unread": True, "time": 1700000000, "attachments": 0}],
        },
    )
    mail_root = build_mail_root(client)
    mails = mail_root.load_children()
    assert mails[0].downloadable is False
    assert "preserve read state" in mails[0].load_preview()
    m_plan = collect_export_plan([mail_root], tmp_path / "m")
    assert any(g.dest_path.name == "inbox.json" for g in m_plan.generated)


def test_browser_state_navigation_filter_and_selection():
    leaf_a = VfsNode(id="a", label="Alpha Guide.pdf", kind="file", badge="PDF", preview_loader=lambda: "line\n" * 20)
    leaf_b = VfsNode(id="b", label="Beta Video", kind="supervideo", badge="SKIP", downloadable=False)
    sub = VfsNode(id="sub", label="Week 1", kind="section", is_dir=True, children_loader=lambda: [leaf_a, leaf_b])
    root = VfsNode(id="root", label="root", kind="dir", is_dir=True, children_loader=lambda: [sub])

    state = BrowserState(root=root)
    assert state.breadcrumbs == "root"
    state.handle_key("ENTER")
    assert state.breadcrumbs == "root / Week 1"
    assert len(state.current_entries()) == 2

    # Select first item (advances cursor to second)
    state.handle_key(" ")
    assert "a" in state.selected
    assert state.highlighted is leaf_b

    # Non-downloadable cannot be selected
    state.handle_key(" ")
    assert "b" not in state.selected
    assert "Cannot select" in state.status

    # Select-all toggles only downloadable items
    state.handle_key("a")
    assert "a" not in state.selected
    state.handle_key("a")
    assert "a" in state.selected

    # Filter narrows list
    state.handle_key("/")
    for ch in "alp":
        state.handle_key(ch)
    state.handle_key("ENTER")
    assert [n.id for n in state.current_entries()] == ["a"]
    state.handle_key("ESC")
    assert len(state.current_entries()) == 2

    # Preview scroll and wide preview
    state.handle_key("J")
    assert state.preview_scroll == 8
    state.handle_key("K")
    assert state.preview_scroll == 0
    state.handle_key("TAB")
    assert state.wide_preview is True
    state.handle_key("h")
    assert state.wide_preview is False

    # Download / batch / quit actions
    assert state.handle_key("d") == "download_current"
    assert state.handle_key("D") == "download_batch"
    assert state.handle_key("q") == "quit"

    # Help overlay
    state.handle_key("?")
    assert state.show_help is True
    state.handle_key("x")
    assert state.show_help is False

    # Back returns to parent
    state.handle_key("h")
    assert state.breadcrumbs == "root"


def test_cli_tui_dispatch_and_get_headless(monkeypatch, tmp_path: Path, capsys):
    seen: list[tuple[str, Path | None]] = []

    monkeypatch.setattr(cli, "run_with_client", lambda args, fn: fn(_FakeClient()))
    monkeypatch.setattr(
        cli,
        "run_browser",
        lambda client, root, *, output_dir=None: (seen.append((root.label, output_dir)) or 0),
    )
    monkeypatch.setattr(
        cli,
        "get_enrolled_courses",
        lambda client, **kw: [{"id": 42, "shortname": "1141.CS101", "fullname": "1141.CS101.Algorithms"}],
    )
    monkeypatch.delenv("E3_NO_INPUT", raising=False)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)

    # Bare `e3` on a TTY launches the TUI
    assert cli.main([]) == 0
    assert seen == [("e3", None)]

    # Explicit `e3 open` with -o and with course query
    seen.clear()
    assert cli.main(["open", "-o", str(tmp_path)]) == 0
    assert cli.main(["open", "42"]) == 0
    assert [label for label, _ in seen] == ["e3", "Algorithms"]
    assert seen[0][1] == tmp_path

    # Old `browse` subcommand is removed
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["browse"])

    # Bare `e3` on non-TTY prints help and does not launch TUI
    seen.clear()
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: False)
    assert cli.main([]) == 0
    assert seen == []
    assert "usage: e3" in capsys.readouterr().out

    # Bare `e3` with E3_NO_INPUT prints help even on TTY
    import re

    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("E3_NO_INPUT", "1")
    assert cli.main([]) == 0
    assert seen == []
    assert "usage: e3" in re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out)

    # Default download directory is ~/Downloads
    from e3_sdk import _cli_browser

    assert _cli_browser._DEFAULT_DOWNLOAD_DIR == Path.home() / "Downloads"

    # `e3 get ...` is strictly headless even on a TTY
    monkeypatch.delenv("E3_NO_INPUT", raising=False)
    monkeypatch.setattr(cli, "get_overview_grades", lambda client: [{"courseid": 42, "grade_decoded": "95.00", "is_graded": True}])
    seen.clear()
    assert cli.main(["get", "grades"]) == 0
    assert seen == []

    # `--no-tui` flag is removed
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["get", "grades", "--no-tui"])


def _apply_ansi_to_grid(
    ansi: str,
    cols: int,
    lines: int,
    grid: list[list[str]] | None = None,
    *,
    width_fn: Any = None,
) -> list[list[str]]:
    """Minimal VT100/ANSI screen simulator for coordinate-level TUI assertions."""
    import re
    from e3_sdk import _cli_browser

    if width_fn is None:
        width_fn = _cli_browser._grapheme_width
    buf = (
        [row[:] for row in grid]
        if grid is not None and len(grid) == lines and all(len(r) == cols for r in grid)
        else [[" " for _ in range(cols)] for _ in range(lines)]
    )
    token_re = re.compile(
        r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC (e.g. OSC-8 hyperlinks)
        r"|\x1b\[([?]?)([0-9;]*)([A-Za-z])"   # CSI
        r"|([^\x1b]+)"                        # printable text run
    )
    row = 0
    col = 0
    autowrap = True
    for m in token_re.finditer(ansi):
        priv, params, cmd, text = m.group(1), m.group(2), m.group(3), m.group(4)
        if cmd:
            if priv == "?":
                if cmd == "l" and params == "7":
                    autowrap = False
                elif cmd == "h" and params == "7":
                    autowrap = True
                continue
            if cmd in ("H", "f"):
                parts = params.split(";") if params else []
                r_val = int(parts[0]) if len(parts) >= 1 and parts[0] else 1
                c_val = int(parts[1]) if len(parts) >= 2 and parts[1] else 1
                row = max(0, min(lines - 1, r_val - 1))
                col = max(0, min(cols - 1, c_val - 1))
            elif cmd == "K":
                mode = int(params) if params else 0
                if mode == 2:
                    buf[row] = [" " for _ in range(cols)]
                elif mode == 0:
                    for c_idx in range(col, cols):
                        buf[row][c_idx] = " "
                elif mode == 1:
                    for c_idx in range(0, min(col + 1, cols)):
                        buf[row][c_idx] = " "
            elif cmd == "J" and params == "2":
                buf = [[" " for _ in range(cols)] for _ in range(lines)]
            continue
        if text is None:
            continue
        for g in _cli_browser._iter_graphemes(text):
            if g == "\n":
                if row < lines - 1:
                    row += 1
                col = 0
                continue
            if g == "\r":
                col = 0
                continue
            w = width_fn(g)
            if w <= 0:
                continue
            if col >= cols:
                if autowrap:
                    col = 0
                    if row < lines - 1:
                        row += 1
                else:
                    continue
            # Clear overwritten continuation cells if landing inside a wide glyph.
            if buf[row][col] == "":
                back = col - 1
                while back >= 0 and buf[row][back] == "":
                    buf[row][back] = " "
                    back -= 1
                if back >= 0:
                    buf[row][back] = " "
            # Clear partner continuation cells of any wide glyph starting at col.
            nxt = col + 1
            while nxt < cols and buf[row][nxt] == "":
                buf[row][nxt] = " "
                nxt += 1
            buf[row][col] = g
            for extra in range(1, w):
                if col + extra < cols:
                    buf[row][col + extra] = ""
            col += w
            if not autowrap and col >= cols:
                col = cols
    return buf


def _grid_text(grid: list[list[str]]) -> str:
    return "\n".join("".join(cell for cell in row if cell != "") for row in grid)


def _assert_frame_borders(grid: list[list[str]], cols: int, lines: int, *, dual: bool) -> None:
    assert len(grid) == lines
    assert all(len(r) == cols for r in grid)
    # Header box (rows 0..2)
    assert grid[0][0] == "╭" and grid[0][cols - 1] == "╮"
    assert grid[1][0] == "│" and grid[1][cols - 1] == "│"
    assert grid[2][0] == "╰" and grid[2][cols - 1] == "╯"
    # Footer box (rows lines-3..lines-1)
    assert grid[lines - 3][0] == "╭" and grid[lines - 3][cols - 1] == "╮"
    assert grid[lines - 2][0] == "│" and grid[lines - 2][cols - 1] == "│"
    assert grid[lines - 1][0] == "╰" and grid[lines - 1][cols - 1] == "╯"
    # Body box (rows 3..lines-4)
    body_top = 3
    body_bot = lines - 4
    if dual:
        left_w = max(24, int(cols * 0.45))
        assert grid[body_top][0] == "╭"
        assert grid[body_top][left_w - 1] == "╮"
        assert grid[body_top][left_w] == "╭"
        assert grid[body_top][cols - 1] == "╮"
        assert grid[body_bot][0] == "╰"
        assert grid[body_bot][left_w - 1] == "╯"
        assert grid[body_bot][left_w] == "╰"
        assert grid[body_bot][cols - 1] == "╯"
        for r in range(body_top + 1, body_bot):
            assert grid[r][0] == "│", f"row {r} left outer border broken: {grid[r][0]!r}"
            assert grid[r][left_w - 1] == "│", f"row {r} left inner border broken: {grid[r][left_w - 1]!r}"
            assert grid[r][left_w] == "│", f"row {r} right inner border broken: {grid[r][left_w]!r}"
            assert grid[r][cols - 1] == "│", f"row {r} right outer border broken: {grid[r][cols - 1]!r}"
    else:
        assert grid[body_top][0] == "╭" and grid[body_top][cols - 1] == "╮"
        assert grid[body_bot][0] == "╰" and grid[body_bot][cols - 1] == "╯"
        for r in range(body_top + 1, body_bot):
            assert grid[r][0] == "│"
            assert grid[r][cols - 1] == "│"


def test_render_rich_respects_terminal_bounds_and_resize(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console

    from e3_sdk import _cli_browser

    long_item = VfsNode(
        id="long",
        label="這是一個非常非常長的中文課程檔案名稱_with_extra_long_suffix_1234567890.pdf",
        kind="file",
        badge="INTRO/SLIDES",
        size=12 * 1024 * 1024,
        timestamp=1700000000,
        preview_loader=lambda: "這是一段很長的預覽內容 " * 40,
    )
    root = VfsNode(id="r", label="超長根目錄名稱" * 6, kind="dir", is_dir=True, children_loader=lambda: [long_item])
    state = BrowserState(root=root)

    for cols, lines in ((100, 28), (72, 20), (48, 16)):
        monkeypatch.setattr(_cli_browser.shutil, "get_terminal_size", lambda fallback, _c=cols, _l=lines: os.terminal_size((_c, _l)))
        console = Console(width=cols, height=lines, force_terminal=True, color_system=None, record=True)
        frame = _cli_browser._render_frame(state, console)
        assert frame.startswith("\x1b[?2026h\x1b[?7l\x1b[?25l")
        assert frame.endswith("\x1b[0m\x1b[?7h\x1b[?2026l")
        grid = _apply_ansi_to_grid(frame, cols, lines)
        _assert_frame_borders(grid, cols, lines, dual=(cols >= 56))


def test_set_input_raw_keep_opost_preserves_onlcr(monkeypatch):
    import termios

    from e3_sdk import _cli_browser

    saved: list[Any] = []
    initial = [
        termios.ICRNL | termios.IXON,
        0,  # even if OPOST/ONLCR were off, helper enables them
        0,
        termios.ICANON | termios.ECHO | termios.IEXTEN | termios.ISIG,
        0,
        0,
        [0] * 32,
    ]
    monkeypatch.setattr(_cli_browser.termios, "tcgetattr", lambda fd: [x[:] if isinstance(x, list) else x for x in initial])
    monkeypatch.setattr(_cli_browser.termios, "tcsetattr", lambda fd, when, attrs: saved.append(attrs))

    _cli_browser._set_input_raw_keep_opost(0)
    assert len(saved) == 1
    iflag, oflag, _cflag, lflag, _ispeed, _ospeed, cc = saved[0]
    assert not (iflag & (termios.ICRNL | termios.IXON))
    assert (oflag & termios.OPOST) and (oflag & termios.ONLCR)
    assert not (lflag & (termios.ICANON | termios.ECHO | termios.IEXTEN | termios.ISIG))
    assert cc[termios.VMIN] == 1
    assert cc[termios.VTIME] == 0


def test_discussion_node_skips_fetch_when_inline_and_zero_replies(monkeypatch):
    calls: list[int] = []

    def _fake_posts(client, did):
        calls.append(did)
        return [{"id": 1, "depth": 0, "author_clean": "TA", "created": 1700000000, "message": "<p>Fetched</p>"}]

    monkeypatch.setattr(_cli_vfs, "get_discussion_posts", _fake_posts)
    client = _FakeClient()

    inline = _cli_vfs._discussion_node(
        client,
        {
            "discussion": 10,
            "subject": "Notice",
            "message": "<p>Inline body</p>",
            "numreplies": 0,
            "author_clean": "Prof",
        },
        prefix="ann:all",
    )
    assert "Inline body" in inline.load_preview()
    assert calls == []

    with_replies = _cli_vfs._discussion_node(
        client,
        {
            "discussion": 11,
            "subject": "Thread",
            "message": "<p>Root</p>",
            "numreplies": 2,
            "author_clean": "Prof",
        },
        prefix="ann:all",
    )
    assert "Fetched" in with_replies.load_preview()
    assert calls == [11]


def test_course_root_preview_defers_roles_lookup(monkeypatch):
    called = False

    def _fake_roles(client, cid):
        nonlocal called
        called = True
        return ["student"]

    monkeypatch.setattr(_cli_vfs, "get_user_course_roles", _fake_roles)
    from e3_sdk.domains.courses import parse_course

    course = parse_course({"id": 42, "shortname": "1141.CS101", "fullname": "1141.CS101.Algorithms"})
    node = _cli_vfs.build_course_root(_FakeClient(), course)
    preview = node.load_preview()
    assert "Algorithms" in preview
    assert called is False


def test_async_vfs_loader_keeps_keys_non_blocking_with_loading_state(monkeypatch):
    pytest.importorskip("rich")
    import os
    import threading
    import time
    from rich.console import Console

    from e3_sdk import _cli_browser

    release = threading.Event()
    child = VfsNode(
        id="c1",
        label="Item 1",
        kind="discussion",
        preview_loader=lambda: (release.wait(2.0), "Loaded preview body")[1],
    )
    root = VfsNode(
        id="root",
        label="announcements",
        kind="dir",
        is_dir=True,
        children_loader=lambda: (release.wait(2.0), [child])[1],
    )

    monkeypatch.setattr(
        _cli_browser.shutil,
        "get_terminal_size",
        lambda fallback: os.terminal_size((80, 24)),
    )
    console = Console(width=80, height=24, force_terminal=True, color_system=None)
    loader = _cli_browser._AsyncVfsLoader(preview_debounce=0.0)
    try:
        state = BrowserState(root=root, loader=loader)
        t0 = time.monotonic()
        frame = _cli_browser._render_frame(state, console)
        assert time.monotonic() - t0 < 0.2
        assert state.is_loading_entries() is True
        assert "Loading" in _grid_text(_apply_ansi_to_grid(frame, 80, 24))

        # Key presses must return immediately even while loaders are blocked.
        t1 = time.monotonic()
        state.handle_key("DOWN")
        state.handle_key("UP")
        assert time.monotonic() - t1 < 0.1

        release.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        assert [n.id for n in state.current_entries()] == ["c1"]

        # Trigger preview load and wait for it to finish.
        assert state.is_loading_preview() is True
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and state.is_loading_preview():
            time.sleep(0.01)
        assert "Loaded preview body" in state.current_preview_text()
    finally:
        release.set()
        loader.close()


def test_preload_debounces_rapid_cursor_movement_into_one_batch():
    import threading
    import time

    from e3_sdk import _cli_browser

    preload_batches: list[list[tuple[str, dict[str, Any]]]] = []
    done = threading.Event()

    class _PreloadClient:
        def call_many_safe(self, reqs):
            preload_batches.append(list(reqs))
            done.set()
            return [{"ok": True, "data": {}} for _ in reqs]

    items = [
        VfsNode(
            id=f"d{i}",
            label=f"Disc {i}",
            kind="discussion",
            preload_request=("mod_forum_get_discussion_posts", {"discussionid": i}),
        )
        for i in range(20)
    ]
    root = VfsNode(id="r", label="ann", kind="dir", is_dir=True, children_loader=lambda: items)
    loader = _cli_browser._AsyncVfsLoader(
        client=_PreloadClient(),
        preview_debounce=0.0,
        preload_debounce=0.08,
    )
    try:
        state = BrowserState(root=root, loader=loader)
        # Wait for directory to finish loading.
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        assert len(state.current_entries()) == 20

        # Rapidly scroll down 15 times within < 80ms; debounce must reset each time.
        for _ in range(15):
            state.handle_key("DOWN")
            time.sleep(0.002)
        assert preload_batches == []

        assert done.wait(timeout=1.5)
        time.sleep(0.05)
        assert len(preload_batches) == 1
        dids = [p["discussionid"] for _, p in preload_batches[0]]
        assert 15 in dids
        assert len(dids) <= 12
    finally:
        loader.close()


def test_async_refresh_calls_bypass_cache():
    import threading
    import time
    from contextlib import contextmanager

    from e3_sdk import _cli_browser

    bypassed: list[bool] = []
    in_bypass = threading.local()

    class _BypassClient:
        @contextmanager
        def bypass_cache(self):
            in_bypass.active = True
            try:
                yield
            finally:
                in_bypass.active = False

    loads = 0

    def _load_dir():
        nonlocal loads
        loads += 1
        bypassed.append(bool(getattr(in_bypass, "active", False)))
        return [VfsNode(id="x", label="X", kind="file")]

    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=_load_dir)
    loader = _cli_browser._AsyncVfsLoader(client=_BypassClient(), preview_debounce=0.0)
    try:
        state = BrowserState(root=root, loader=loader)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        assert bypassed == [False]

        state.refresh()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        assert bypassed == [False, True]
    finally:
        loader.close()


def test_browser_refresh_clears_vfs_closure_caches():
    class _RefreshingClient:
        base_url = "https://e3.example"
        token = "tok"
        read_only = True

        def __init__(self) -> None:
            self.section_name = "Week 1"
            self.contents_calls = 0

        def call(self, wsfunction: str, params: dict[str, Any] | None = None) -> Any:
            if wsfunction == "core_course_get_contents":
                self.contents_calls += 1
                return [
                    {
                        "id": 1,
                        "name": self.section_name,
                        "modules": [
                            {
                                "id": 101,
                                "instance": 1,
                                "modname": "url",
                                "name": f"Link {self.contents_calls}",
                                "visible": 1,
                                "url": "https://e3.example/mod/url/view.php?id=101",
                                "contents": [{"fileurl": "https://example.edu"}],
                            }
                        ],
                    }
                ]
            if wsfunction == "mod_page_get_pages_by_courses":
                return {"pages": []}
            return {}

        def call_many_safe(self, requests_list):
            return [{"ok": True, "data": self.call(fn, p)} for fn, p in requests_list]

    client = _RefreshingClient()
    mat_root = build_materials_root(client, 42)
    state = BrowserState(root=mat_root)

    first = state.raw_entries()
    assert [n.label for n in first] == ["Week 1"]
    assert client.contents_calls == 1

    client.section_name = "Week 2"
    state.refresh()

    second = state.raw_entries()
    assert [n.label for n in second] == ["Week 2"]
    assert client.contents_calls == 2


def test_async_loader_close_joins_workers_and_run_browser_handles_tcgetattr_error(monkeypatch):
    import threading

    from e3_sdk import _cli_browser
    from e3_sdk._cli_cache import CachingMoodleClient

    entered = threading.Event()
    release = threading.Event()

    def _blocking_load() -> list[VfsNode]:
        entered.set()
        release.wait(timeout=2.0)
        return [VfsNode(id="a", label="A", kind="file")]

    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=_blocking_load)
    loader = _cli_browser._AsyncVfsLoader(preview_debounce=0.0, preload_debounce=0.0)
    loader.request_children(root, refresh=True)
    assert entered.wait(timeout=2.0)

    closer = threading.Thread(target=loader.close)
    closer.start()
    assert closer.is_alive()
    release.set()
    closer.join(timeout=2.0)
    assert not closer.is_alive()
    assert not loader._dir_thread.is_alive()
    assert not loader._prev_thread.is_alive()
    assert not loader._preload_thread.is_alive()

    if _cli_browser.HAS_RICH and _cli_browser.termios is not None:
        class _InnerClient:
            base_url = "https://e3.example"
            token = "tok"
            timeout = 30.0
            read_only = True
            user_agent = None

        def _orig_cb(_key: str) -> None:
            pass

        caching = CachingMoodleClient(_InnerClient(), allow_stale=False, on_revalidate=_orig_cb)

        def _boom(_fd: int) -> Any:
            raise OSError("not a tty")

        class _FakeStdin:
            def fileno(self) -> int:
                return 0

        monkeypatch.setattr(_cli_browser.sys, "stdin", _FakeStdin())
        monkeypatch.setattr(_cli_browser.termios, "tcgetattr", _boom)
        before_threads = {t.name for t in threading.enumerate()}
        with pytest.raises(OSError, match="not a tty"):
            _cli_browser.run_browser(caching, VfsNode(id="root", label="root", kind="dir", is_dir=True))
        assert caching.allow_stale is False
        assert caching.on_revalidate is _orig_cb
        after_threads = {t.name for t in threading.enumerate()}
        assert not ({"e3-vfs-dir", "e3-vfs-preview", "e3-vfs-preload"} & (after_threads - before_threads))


def test_cli_cache_commands_and_no_cache_flag(monkeypatch, tmp_path: Path, capsys):
    from e3_sdk import _cli_cache

    db_path = tmp_path / "cache.db"
    monkeypatch.setattr(_cli_cache, "default_cache_path", lambda: db_path)

    parser = cli.build_parser()
    parsed = parser.parse_args(["get", "announcements", "--no-cache"])
    assert parsed.no_cache is True

    store = _cli_cache.DiskCacheStore(db_path)
    store.put("s1", "k1", "core_webservice_get_site_info", {"userid": 1})
    store.close()

    assert cli.main(["cache", "status"]) == 0
    out = capsys.readouterr().out
    assert "Entries: 1" in out

    assert cli.main(["cache", "clear"]) == 0
    store = _cli_cache.DiskCacheStore(db_path)
    assert store.stats()["entries"] == 0
    store.close()


def test_markdown_preview_styles_hyperlinks_and_bounds(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console

    from e3_sdk import _cli_browser

    md_text = (
        "# Heading One\n\n"
        "## Heading Two\n\n"
        "**bold** and *italic* and `inline_code`\n\n"
        "Link: [NYCU E3](https://e3.nycu.edu.tw)\n\n"
        "| 欄位名稱很長很長 | Description Column |\n"
        "| --- | --- |\n"
        "| 中文測試內容超級長 | 123456789012345678901234567890 |\n"
    )
    node = VfsNode(id="md", label="Notes.md", kind="page", preview_loader=lambda: md_text)
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [node])
    state = BrowserState(root=root)

    # Verify OSC-8 hyperlinks, ANSI bold/italic styling, and compact H1 (no inner Panel box).
    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((100, 28))
    )
    color_console = Console(width=100, height=28, force_terminal=True, color_system="truecolor")
    ansi_out = _cli_browser._render_frame(state, color_console)
    assert "\x1b]8;" in ansi_out
    assert "https://e3.nycu.edu.tw" in ansi_out
    assert "\x1b[1m" in ansi_out
    assert "\x1b[3m" in ansi_out
    assert ansi_out.count("╭") == 4  # header + footer + left + right panels only

    # Verify strict height and border coordinate invariants across terminal sizes.
    for cols, lines in ((100, 28), (72, 20), (48, 16)):
        monkeypatch.setattr(
            _cli_browser.shutil,
            "get_terminal_size",
            lambda fallback, _c=cols, _l=lines: os.terminal_size((_c, _l)),
        )
        console = Console(width=cols, height=lines, force_terminal=True, color_system=None)
        frame = _cli_browser._render_frame(state, console)
        grid = _apply_ansi_to_grid(frame, cols, lines)
        _assert_frame_borders(grid, cols, lines, dual=(cols >= 56))


def test_markdown_preview_cache_reuses_rendered_lines(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console

    from e3_sdk import _cli_browser

    calls = 0
    real_md = _cli_browser._PreviewMarkdown

    def _counting_md(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_md(*args, **kwargs)

    monkeypatch.setattr(_cli_browser, "_PreviewMarkdown", _counting_md)
    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((80, 20))
    )

    body = "\n\n".join(f"Paragraph {i} with **bold** text." for i in range(25))
    node = VfsNode(id="doc", label="Long.md", kind="page", preview_loader=lambda: body)
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [node])
    state = BrowserState(root=root)
    console = Console(width=80, height=20, force_terminal=True, color_system=None)

    _cli_browser._render_frame(state, console)
    assert calls == 1
    assert len(state._preview_render_cache) == 1

    state.handle_key("J")
    _cli_browser._render_frame(state, console)
    state.handle_key("K")
    _cli_browser._render_frame(state, console)
    assert calls == 1


def test_markdown_preview_raw_toggle_and_json_gating(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console

    from e3_sdk import _cli_browser

    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((90, 22))
    )
    console = Console(width=90, height=22, force_terminal=True, color_system=None)

    md_node = VfsNode(id="m1", label="Note.md", kind="page", preview_loader=lambda: "Hello **bold**!")
    json_node = VfsNode(
        id="j1",
        label="course.json",
        kind="meta",
        rel_path="course.json",
        preview_loader=lambda: json.dumps({"title": "**keep_literal**"}, indent=2),
    )
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [md_node, json_node])
    state = BrowserState(root=root)

    # Default: Markdown strips ** markers
    rendered = _grid_text(_apply_ansi_to_grid(_cli_browser._render_frame(state, console), 90, 22))
    assert "**bold**" not in rendered
    assert "bold" in rendered

    # Toggle raw mode with 'm'
    state.preview_scroll = 5
    state.handle_key("m")
    assert state.raw_preview is True
    assert state.preview_scroll == 0
    raw_out = _grid_text(_apply_ansi_to_grid(_cli_browser._render_frame(state, console), 90, 22))
    assert "[RAW]" in raw_out
    assert "**bold**" in raw_out

    # Toggle back to Markdown and move to JSON meta node: JSON bypasses Markdown rendering
    state.handle_key("m")
    assert state.raw_preview is False
    state.handle_key("DOWN")
    assert _cli_browser._should_render_markdown(json_node, json_node.load_preview()) is False
    json_out = _grid_text(_apply_ansi_to_grid(_cli_browser._render_frame(state, console), 90, 22))
    assert "**keep_literal**" in json_out


def test_markdown_preview_falls_back_to_plain_text_on_error(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console

    from e3_sdk import _cli_browser

    def _boom(*args, **kwargs):
        raise RuntimeError("markdown parse failed")

    monkeypatch.setattr(_cli_browser, "_render_markdown_lines", _boom)
    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((80, 20))
    )
    console = Console(width=80, height=20, force_terminal=True, color_system=None)

    node = VfsNode(id="x", label="Doc.md", kind="page", preview_loader=lambda: "Fallback **body**")
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [node])
    state = BrowserState(root=root)

    frame = _cli_browser._render_frame(state, console)
    grid = _apply_ansi_to_grid(frame, 80, 20)
    assert "Fallback **body**" in _grid_text(grid)
    _assert_frame_borders(grid, 80, 20, dual=True)


def test_emoji_and_control_chars_never_shift_borders(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console

    from e3_sdk import _cli_browser

    nasty_preview = (
        "⚠️ Warning 1️⃣ Family 👨‍👩‍👧‍👦 Flag 🇹🇼 Skin 👍🏽\n"
        + ("⚠️" * 40)
        + "\n"
        + "Injected \x1b[31mRED\x1b[0m and\rCR and \u202eBIDI"
    )
    emoji_node = VfsNode(
        id="em",
        label="⚠️ 1️⃣ 公告 👨‍👩‍👧‍👦 🇹🇼 👍🏽",
        kind="page",
        badge="NEW",
        size=2048,
        timestamp=1700000000,
        preview_loader=lambda: nasty_preview,
    )
    plain_node = VfsNode(
        id="pl",
        label="plain.txt",
        kind="file",
        badge="OK",
        size=1024,
        timestamp=1700000000,
        preview_loader=lambda: "safe",
    )
    root = VfsNode(
        id="r",
        label="⚠️ 課程根目錄 🇹🇼",
        kind="dir",
        is_dir=True,
        children_loader=lambda: [emoji_node, plain_node],
    )
    state = BrowserState(root=root)
    state.raw_preview = True

    cols, lines = 84, 22
    left_w = max(24, int(cols * 0.45))
    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((cols, lines))
    )
    console = Console(width=cols, height=lines, force_terminal=True, color_system=None)
    frame = _cli_browser._render_frame(state, console)

    # Emojis preserved; raw injected escape/control/bidi stripped.
    assert "⚠️" in frame
    assert "1️⃣" in frame
    assert "👨‍👩‍👧‍👦" in frame
    assert "🇹🇼" in frame
    assert "👍🏽" in frame
    assert "\x1b[31m" not in frame
    assert "\r" not in frame
    assert "\u202e" not in frame

    # Normal terminal width model: all borders and right-aligned info match exact columns.
    grid = _apply_ansi_to_grid(frame, cols, lines)
    _assert_frame_borders(grid, cols, lines, dual=True)
    # Both rows' info strings end strictly at col left_w - 2 (0-based left_w - 3).
    row0_info = "NEW 2.0K 11-15"
    row1_info = "OK 1.0K 11-15"
    assert "".join(grid[4][left_w - 2 - len(row0_info) : left_w - 2]) == row0_info
    assert "".join(grid[5][left_w - 2 - len(row1_info) : left_w - 2]) == row1_info

    # Adversarial terminal width model: every emoji renders 3 cells wide.
    def _adversarial_width(cluster: str) -> int:
        if any(ord(c) > 0x2000 for c in cluster) and cluster not in ("╭", "╮", "╰", "╯", "─", "│", "…"):
            return 3
        return _cli_browser._grapheme_width(cluster)

    adv_grid = _apply_ansi_to_grid(frame, cols, lines, width_fn=_adversarial_width)
    _assert_frame_borders(adv_grid, cols, lines, dual=True)


def test_grapheme_wrap_and_truncate_never_split_emoji():
    from e3_sdk import _cli_browser

    samples = ["⚠️", "1️⃣", "👨‍👩‍👧‍👦", "🇹🇼", "👍🏽"]
    text = " ".join(samples * 4)
    wrapped = _cli_browser._wrap_visual_lines(text, 10)
    for line in wrapped:
        assert not line.startswith("\u200d")
        assert not line.startswith("\ufe0f")
        assert not line.startswith("\u20e3")
        assert not line.endswith("\u200d")
    rejoined = "".join(wrapped).replace(" ", "")
    assert rejoined == "".join(samples * 4)

    for s in samples:
        trunc = _cli_browser._truncate_cells(f"a{s}b{s}c", 5)
        assert "\u200d" not in trunc[-2:] or s == "👨‍👩‍👧‍👦"
        assert _cli_browser._display_width(trunc) <= 5
        assert s in trunc


def test_row_diff_matches_full_render_across_interactions():
    pytest.importorskip("rich")
    import re
    from rich.console import Console

    from e3_sdk import _cli_browser

    items = [
        VfsNode(
            id=f"n{i}",
            label=f"⚠️ Note {i} 🇹🇼" if i % 2 == 0 else f"plain_{i}.md",
            kind="page",
            badge="DOC",
            size=1024 * (i + 1),
            timestamp=1700000000,
            preview_loader=lambda _i=i: f"# Heading {_i}\n\nParagraph with **bold** text and ⚠️ emoji.",
        )
        for i in range(6)
    ]
    root = VfsNode(id="r", label="courses", kind="dir", is_dir=True, children_loader=lambda: items)
    state = BrowserState(root=root)
    differ = _cli_browser._FrameDiffer()
    console = Console(width=90, height=24, force_terminal=True, color_system="truecolor")

    def _emitted_row_count(payload: str) -> int:
        return len(re.findall(r"\x1b\[\d+;1H\x1b\[0m\x1b\[2K", payload))

    def _step(size: tuple[int, int], *, force_full: bool = False, prev_grid: list[list[str]] | None = None):
        cols, lines = size
        rows, sz = _cli_browser._build_frame_rows(state, console, size=size)
        patch = differ.diff(rows, sz, force_full=force_full)
        inc_grid = _apply_ansi_to_grid(patch, cols, lines, grid=prev_grid)
        full_grid = _apply_ansi_to_grid(
            _cli_browser._render_frame(state, console, size=size, clear_screen=force_full),
            cols,
            lines,
        )
        assert inc_grid == full_grid
        return patch, inc_grid

    size = (90, 24)
    patch, grid = _step(size)
    assert _emitted_row_count(patch) == 24

    # Identical re-render emits 0 bytes.
    rows, sz = _cli_browser._build_frame_rows(state, console, size=size)
    assert differ.diff(rows, sz) == ""

    # Cursor move DOWN/UP updates strictly fewer rows than term_h.
    state.handle_key("DOWN")
    patch, grid = _step(size, prev_grid=grid)
    assert 0 < _emitted_row_count(patch) < 24

    state.handle_key("UP")
    patch, grid = _step(size, prev_grid=grid)
    assert 0 < _emitted_row_count(patch) < 24

    # Spinner tick during loading updates strictly fewer rows than term_h.
    class _LoadingStub:
        def get_children_state(self, node):
            return ("loading", [], None)

        def get_preview_state(self, node):
            return ("loading", "")

        def schedule_preload(self, reqs):
            pass

    saved_loader = state.loader
    state.loader = _LoadingStub()  # type: ignore[assignment]
    try:
        patch, grid = _step(size, prev_grid=grid)
        state.spinner_tick += 1
        patch, grid = _step(size, prev_grid=grid)
        assert 0 < _emitted_row_count(patch) < 24
    finally:
        state.loader = saved_loader

    # Toggle raw mode, wide preview, back to dual pane, then resize.
    state.handle_key("m")
    _, grid = _step(size, prev_grid=grid)
    state.handle_key("TAB")
    _, grid = _step(size, prev_grid=grid)
    state.handle_key("TAB")
    _, grid = _step(size, prev_grid=grid)

    new_size = (72, 20)
    patch, grid = _step(new_size, force_full=True, prev_grid=grid)
    assert "\x1b[2J" in patch
    assert _emitted_row_count(patch) == 20
    _assert_frame_borders(grid, 72, 20, dual=True)


def test_bare_e3_pty_smoke(tmp_path: Path):
    """Run bare `e3` attached to a real PTY to guard the end-to-end TTY dispatch path."""
    import errno
    import os
    import re
    import select
    import subprocess
    import sys
    import time

    pty = pytest.importorskip("pty")
    repo_src = str(Path(__file__).resolve().parents[1] / "src")
    ansi_re = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

    def _run_in_pty(extra_env: dict[str, str]) -> tuple[int, str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "XDG_CONFIG_HOME": str(tmp_path),
            "PYTHONPATH": repo_src,
            "TERM": "xterm-256color",
            **extra_env,
        }
        master_fd, slave_fd = pty.openpty()
        proc: subprocess.Popen[bytes] | None = None
        chunks: list[bytes] = []
        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "e3_sdk.cli"],
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env=env,
                close_fds=True,
            )
            os.close(slave_fd)
            slave_fd = -1
            deadline = time.monotonic() + 5.0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    raise TimeoutError("bare `e3` PTY smoke test timed out")
                ready, _, _ = select.select([master_fd], [], [], min(0.1, remaining))
                if ready:
                    try:
                        data = os.read(master_fd, 4096)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not data:
                        break
                    chunks.append(data)
                elif proc.poll() is not None:
                    break
            rc = proc.wait(timeout=2.0)
        finally:
            if slave_fd != -1:
                os.close(slave_fd)
            os.close(master_fd)
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)
        text = ansi_re.sub("", b"".join(chunks).decode("utf-8", errors="replace"))
        return rc, text

    # 1. Real TTY dispatch enters main() -> is_no_input(args) -> _cmd_open -> run_with_client
    rc, out = _run_in_pty({"E3_SITE": "ccu", "E3_TOKEN": ""})
    assert rc == 1
    assert "Traceback" not in out
    assert "TypeError" not in out
    assert "run 'e3 sso' to refresh" in out

    # 2. Real TTY with E3_NO_INPUT=1 falls back to printing help cleanly
    rc, out = _run_in_pty({"E3_NO_INPUT": "1"})
    assert rc == 0
    assert "Traceback" not in out
    assert "usage: e3" in out
