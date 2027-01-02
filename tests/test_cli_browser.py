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
    build_calendar_root,
    build_course_grades_root,
    build_grades_overview_root,
    build_mail_root,
    build_materials_root,
    build_quizzes_root,
    build_roster_root,
    build_workspace_root,
    collect_export_plan,
    execute_export_plan,
)
from e3_sdk.core.errors import E3Error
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
    assert labels == ["overview", "courses", "announcements", "grades", "site_news", "mail", "calendar"]
    assert root.load_children()[0].auto_preview_children is False
    assert root.load_children()[0].downloadable is False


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
    assert mails[0].downloadable is True
    assert "preserve read state" in mails[0].load_preview()
    m_plan = collect_export_plan([mail_root], tmp_path / "m")
    assert any(g.dest_path.name == "inbox.json" for g in m_plan.generated)
    assert any(g.dest_path.name == "inbox.md" for g in m_plan.generated)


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
        lambda client, root, *, output_dir=None, copy_config=None: (
            seen.append((root.label, output_dir)) or 0
        ),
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
        from e3_sdk import _cli_browser

        left_w = max(_cli_browser._LEFT_MIN_WIDTH, int(cols * _cli_browser._LEFT_RATIO))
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
        _assert_frame_borders(grid, cols, lines, dual=(cols >= _cli_browser._DUAL_PANE_MIN_WIDTH))


def test_narrow_terminal_shows_list_pane_by_default(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console

    from e3_sdk import _cli_browser

    # Two-stage shrink: medium widths clamp left pane at _LEFT_MIN_WIDTH while shrinking right pane.
    med_w = _cli_browser._DUAL_PANE_MIN_WIDTH + 8
    med_left, med_right = _cli_browser._compute_pane_widths(
        med_w, wide_preview=False, show_help=False
    )
    assert med_left == max(_cli_browser._LEFT_MIN_WIDTH, int(med_w * _cli_browser._LEFT_RATIO))
    assert med_right == med_w - med_left
    assert med_right > 0

    item = VfsNode(
        id="item1",
        label="Lecture01.pdf",
        kind="file",
        badge="PDF",
        preview_loader=lambda: "PREVIEW_BODY_MARKER",
    )
    root = VfsNode(
        id="root",
        label="CourseFiles",
        kind="dir",
        is_dir=True,
        children_loader=lambda: [item],
    )
    state = BrowserState(root=root)

    cols, lines = max(24, _cli_browser._DUAL_PANE_MIN_WIDTH - 8), 16
    monkeypatch.setattr(
        _cli_browser.shutil,
        "get_terminal_size",
        lambda fallback: os.terminal_size((cols, lines)),
    )
    console = Console(width=cols, height=lines, force_terminal=True, color_system=None)

    # Default narrow terminal (< _DUAL_PANE_MIN_WIDTH) renders single full-width list pane.
    frame = _cli_browser._render_frame(state, console)
    grid = _apply_ansi_to_grid(frame, cols, lines)
    _assert_frame_borders(grid, cols, lines, dual=False)
    rendered_text = "\n".join("".join(row) for row in grid)
    assert "CourseFiles" in rendered_text
    assert "Lecture01.pdf" in rendered_text
    assert "Preview:" not in rendered_text
    assert "PREVIEW_BODY_MARKER" not in rendered_text
    narrow_res = _cli_browser._build_frame_rows(state, console, size=(cols, lines))
    assert narrow_res.kitty_overlay == ""

    # Pressing 'Tab' toggles full-width preview on narrow terminals.
    state.handle_key("TAB")
    assert state.wide_preview is True
    preview_frame = _cli_browser._render_frame(state, console)
    preview_grid = _apply_ansi_to_grid(preview_frame, cols, lines)
    _assert_frame_borders(preview_grid, cols, lines, dual=False)
    preview_text = "\n".join("".join(row) for row in preview_grid)
    assert "Preview:" in preview_text
    assert "PREVIEW_BODY_MARKER" in preview_text


def test_semantic_metadata_priority_and_abbreviations():
    from e3_sdk import _cli_browser

    # Assignment: LATE prioritizes status over date; TODO prioritizes date over badge.
    late_assign = VfsNode(
        id="a1",
        label="HW3: Linked List Implementation",
        kind="assignment",
        badge="LATE",
        timestamp=1790697600,
    )
    todo_assign = VfsNode(
        id="a2",
        label="HW4: Binary Trees Implementation",
        kind="assignment",
        badge="TODO",
        timestamp=1790697600,
    )
    _, _, late_info = _cli_browser._format_list_row(late_assign, is_sel=False, inner_width=24)
    _, _, todo_info = _cli_browser._format_list_row(todo_assign, is_sel=False, inner_width=24)
    assert "LATE" in late_info
    assert "09-30" in todo_info

    # Submitted assignment abbreviates to SUB when tight while keeping status priority.
    sub_assign = VfsNode(
        id="a3",
        label="HW2: Pointers and Arrays",
        kind="assignment",
        badge="SUBMITTED",
        timestamp=1790697600,
    )
    _, _, sub_info = _cli_browser._format_list_row(sub_assign, is_sel=False, inner_width=24)
    assert sub_info == "SUB"

    # Event: DEADLINE/DUE prioritizes date over badge; USER drops badge when tight.
    due_ev = VfsNode(
        id="e1",
        label="Midterm Exam Preparation",
        kind="event",
        badge="DEADLINE",
        timestamp=1790697600,
    )
    user_ev = VfsNode(
        id="e2",
        label="Personal Reminder Note",
        kind="event",
        badge="USER",
        timestamp=1790697600,
    )
    _, _, due_info = _cli_browser._format_list_row(due_ev, is_sel=False, inner_width=24)
    _, _, user_info = _cli_browser._format_list_row(user_ev, is_sel=False, inner_width=24)
    assert "09-30" in due_info
    assert "USER" not in user_info
    assert "09-30" in user_info

    # Mail: UNREAD abbreviates to NEW (status priority); READ drops badge when tight.
    unread_mail = VfsNode(
        id="m1",
        label="Re: Grading question for HW3",
        kind="mail",
        badge="UNREAD",
        timestamp=1790697600,
    )
    read_mail = VfsNode(
        id="m2",
        label="Re: Grading question for HW2",
        kind="mail",
        badge="READ",
        timestamp=1790697600,
    )
    _, _, unread_info = _cli_browser._format_list_row(unread_mail, is_sel=False, inner_width=24)
    _, _, read_info = _cli_browser._format_list_row(read_mail, is_sel=False, inner_width=24)
    assert "NEW" in unread_info
    assert "READ" not in read_info

    # Grade and grade_course always preserve score badge even on very narrow rows.
    grade_item = VfsNode(
        id="g1",
        label="115學年度新生啟航線上評量",
        kind="grade",
        badge="95.00",
    )
    grade_course = VfsNode(
        id="g2",
        label="計算機概論與程式設計",
        kind="grade_course",
        badge="92.50",
    )
    _, _, gi_info = _cli_browser._format_list_row(grade_item, is_sel=False, inner_width=20)
    _, _, gc_info = _cli_browser._format_list_row(grade_course, is_sel=False, inner_width=20)
    assert gi_info == "95.00"
    assert gc_info == "92.50"

    # Discussion prioritizes date and drops long author rather than truncating it.
    disc = VfsNode(
        id="d1",
        label="Midterm Exam Room Assignment",
        kind="discussion",
        badge="數位教學中心 楊宗瑋",
        timestamp=1790697600,
    )
    _, _, disc_info = _cli_browser._format_list_row(disc, is_sel=False, inner_width=32)
    assert disc_info == "09-30"
    assert "數位" not in disc_info

    # File prioritizes size -> badge -> date.
    fnode = VfsNode(
        id="f1",
        label="Lecture03_Pointers_and_Arrays.pdf",
        kind="file",
        badge="PDF",
        size=4 * 1024 * 1024,
        timestamp=1790697600,
    )
    _, _, file_info = _cli_browser._format_list_row(fnode, is_sel=False, inner_width=26)
    assert "4.0M" in file_info
    assert "09-30" not in file_info

    # Low-priority metadata on dir/section/roster drops completely when tight.
    for kind, label, badge in (
        ("dir", "announcements", "FORUM"),
        ("section", "Week 03 - Pointers", "6 items"),
        ("roster", "113550001 王小明", "student"),
    ):
        node = VfsNode(id=f"lp:{kind}", label=label, kind=kind, badge=badge)
        _, _, lp_info = _cli_browser._format_list_row(node, is_sel=False, inner_width=24)
        assert lp_info == "", f"expected {kind} metadata to drop when tight, got {lp_info!r}"


def test_semantic_metadata_fail_fast_unknown_kind_and_badge():
    from e3_sdk import _cli_browser

    unknown_kind = VfsNode(id="uk", label="mystery", kind="totally_unknown", badge="X")
    with pytest.raises(KeyError, match="totally_unknown"):
        _cli_browser._format_list_row(unknown_kind, is_sel=False, inner_width=40)

    unknown_badge = VfsNode(
        id="ub",
        label="HW1",
        kind="assignment",
        badge="BOGUS_STATE",
        timestamp=1790697600,
    )
    with pytest.raises(ValueError, match="BOGUS_STATE"):
        _cli_browser._format_list_row(unknown_badge, is_sel=False, inner_width=40)


def test_prefix_option_a_truncation_and_filter():
    from e3_sdk import _cli_browser

    node = VfsNode(
        id="ann1",
        label="Midterm Exam Room Assignment & Rules",
        kind="discussion",
        badge="王小明",
        timestamp=1790697600,
        meta={"prefix": "計算機概論與程式設計"},
    )
    # Wide: full prefix and label fit.
    _, wide_name, _ = _cli_browser._format_list_row(node, is_sel=False, inner_width=90)
    assert "[計算機概論與程式設計] Midterm Exam Room Assignment & Rules" in wide_name

    # Medium: prefix is independently capped so the title remains readable.
    _, med_name, _ = _cli_browser._format_list_row(node, is_sel=False, inner_width=44)
    assert "[" in med_name and "]" in med_name
    assert "Midterm" in med_name

    # Short label bonus: leftover width from short title ("HW2") goes back to prefix.
    short_title = VfsNode(
        id="cal1",
        label="HW2",
        kind="event",
        badge="DEADLINE",
        timestamp=1790697600,
        meta={"prefix": "計算機概論與程式設計"},
    )
    _, short_name, _ = _cli_browser._format_list_row(short_title, is_sel=False, inner_width=36)
    assert short_name.endswith("HW2")
    assert "計算機" in short_name

    # Ultra-narrow: prefix is hidden so the title can breathe.
    _, tiny_name, _ = _cli_browser._format_list_row(node, is_sel=False, inner_width=18)
    assert "[" not in tiny_name
    assert "Midterm" in tiny_name

    # Filter still matches against the course prefix.
    root = VfsNode(id="r", label="ann", kind="dir", is_dir=True, children_loader=lambda: [node])
    state = BrowserState(root=root)
    state.frame.filter_query = "計算機"
    assert [n.id for n in state.current_entries()] == ["ann1"]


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

    class _EmptyApiClient(_FakeClient):
        def get_site_info(self):
            return {"userid": 1}

        def call(self, *args, **kwargs):
            return [] if args and args[0] in ("core_course_get_contents", "mod_forum_get_forums_by_courses") else {}

    course = parse_course({"id": 42, "shortname": "1141.CS101", "fullname": "1141.CS101.Algorithms"})
    node = _cli_vfs.build_course_root(_EmptyApiClient(), course)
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
        assert state.status == "Refreshing..."
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        assert bypassed == [False, True]
        assert state.status == ""
    finally:
        loader.close()


def test_async_refresh_clears_status_line_when_complete():
    import threading
    import time

    from rich.console import Console

    from e3_sdk import _cli_browser

    dir_started = threading.Event()
    dir_release = threading.Event()
    prev_started = threading.Event()
    prev_release = threading.Event()
    dir_calls = 0
    prev_calls = 0

    def _load_preview() -> str:
        nonlocal prev_calls
        prev_calls += 1
        if prev_calls >= 2:
            prev_started.set()
            prev_release.wait(timeout=2.0)
        return f"preview v{prev_calls}"

    item = VfsNode(id="f1", label="Notes.txt", kind="file", preview_loader=_load_preview)

    def _load_dir() -> list[VfsNode]:
        nonlocal dir_calls
        dir_calls += 1
        if dir_calls >= 2:
            dir_started.set()
            dir_release.wait(timeout=2.0)
        return [item]

    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=_load_dir)
    console = Console(width=120, height=20, force_terminal=True, color_system=None)
    loader = _cli_browser._AsyncVfsLoader(preview_debounce=0.0, preload_debounce=0.0)
    try:
        state = BrowserState(root=root, loader=loader)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and (
            state.is_loading_entries() or state.is_loading_preview()
        ):
            time.sleep(0.01)
        assert state.highlighted is item

        # 1. Refresh starts: status is Refreshing... and rendered in footer.
        state.refresh()
        assert state.status == "Refreshing..."
        assert dir_started.wait(timeout=1.0)
        assert prev_started.wait(timeout=1.0)
        frame_refreshing = _cli_browser._render_frame(state, console, size=(120, 20))
        assert "Refreshing..." in frame_refreshing

        # 2. Directory finishes while preview is still running: keep Refreshing...
        dir_release.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        assert not state.is_loading_entries()
        assert state.is_loading_preview(item)
        assert state.status == "Refreshing..."

        # 3. Preview finishes: status clears and footer returns to normal hints.
        prev_release.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and loader.has_active_loads():
            time.sleep(0.01)
        assert not loader.has_active_loads()
        frame_done = _cli_browser._render_frame(state, console, size=(120, 20))
        assert state.status == ""
        assert "Refreshing..." not in frame_done
        assert "? help" in frame_done
        assert "q quit" in frame_done

        # 4. Another status message set during refresh is preserved after completion.
        dir_started.clear()
        dir_release.clear()
        prev_started.clear()
        prev_release.clear()
        state.refresh()
        assert state.status == "Refreshing..."
        assert dir_started.wait(timeout=1.0)
        state.handle_key("m")
        assert state.status == "Preview: raw text"
        dir_release.set()
        prev_release.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and loader.has_active_loads():
            time.sleep(0.01)
        _cli_browser._render_frame(state, console, size=(120, 20))
        assert state.status == "Preview: raw text"
    finally:
        dir_release.set()
        prev_release.set()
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
        _assert_frame_borders(grid, cols, lines, dual=(cols >= _cli_browser._DUAL_PANE_MIN_WIDTH))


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

    render_cache = _cli_browser._RenderCache()
    _cli_browser._render_frame(state, console, render_cache=render_cache)
    assert calls == 1
    assert len(render_cache.preview) == 1

    state.handle_key("J")
    _cli_browser._render_frame(state, console, render_cache=render_cache)
    state.handle_key("K")
    _cli_browser._render_frame(state, console, render_cache=render_cache)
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
    left_w = max(_cli_browser._LEFT_MIN_WIDTH, int(cols * _cli_browser._LEFT_RATIO))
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
        res = _cli_browser._build_frame_rows(state, console, size=size)
        patch = differ.diff(res.rows, res.size, force_full=force_full)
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
    res_same = _cli_browser._build_frame_rows(state, console, size=size)
    assert differ.diff(res_same.rows, res_same.size) == ""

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

    # 1. Real TTY dispatch enters main() -> is_no_input(args) -> _cmd_open -> onboarding
    rc, out = _run_in_pty({"E3_SITE": "ccu", "E3_TOKEN": ""})
    assert rc == 0
    assert "Traceback" not in out
    assert "TypeError" not in out
    assert "e3 sso --site ccu" in out
    assert "e3 -h" in out

    # 2. Real TTY with E3_NO_INPUT=1 falls back to printing help cleanly
    rc, out = _run_in_pty({"E3_NO_INPUT": "1"})
    assert rc == 0
    assert "Traceback" not in out
    assert "usage: e3" in out


def test_syntax_highlighting_json_and_code_with_fallback(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_preview import PreviewPayload

    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((90, 22))
    )
    console = Console(width=90, height=22, force_terminal=True, color_system="truecolor")

    json_node = VfsNode(
        id="j_color",
        label="course.json",
        kind="meta",
        rel_path="course.json",
        preview_loader=lambda: json.dumps({"title": "**keep_literal**", "count": 42}, indent=2),
    )
    py_node = VfsNode(
        id="py_1",
        label="main.py",
        kind="file",
        rel_path="main.py",
        preview_loader=lambda: "def hello(name: str) -> str:\n    return f'hi {name}'\n",
    )
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [json_node, py_node])
    state = BrowserState(root=root)

    # JSON gets ANSI color highlighting while preserving literal **keep_literal**
    frame = _cli_browser._render_frame(state, console)
    assert "\x1b[94m" in frame or "\x1b[38;" in frame or "\x1b[34m" in frame or "\x1b[92m" in frame
    grid = _apply_ansi_to_grid(frame, 90, 22)
    assert "**keep_literal**" in _grid_text(grid)
    assert "[json]" in _grid_text(grid)
    _assert_frame_borders(grid, 90, 22, dual=True)

    # Raw mode disables syntax coloring
    state.handle_key("m")
    raw_frame = _cli_browser._render_frame(state, console)
    raw_grid = _apply_ansi_to_grid(raw_frame, 90, 22)
    assert "[RAW]" in _grid_text(raw_grid)
    assert "[json]" not in _grid_text(raw_grid)

    # Remote syntax payload for .py highlights and falls back cleanly on render error
    state.handle_key("m")
    state.handle_key("DOWN")

    class _PayloadLoader:
        def get_children_state(self, node):
            return ("ready", [json_node, py_node], None)

        def get_preview_state(self, node):
            return ("ready", py_node.load_preview())

        def get_preview_payload(self, node):
            if node.id == "py_1":
                return PreviewPayload(
                    text=py_node.load_preview(),
                    mode="syntax",
                    lexer="python",
                    badge="python",
                )
            return None

        def schedule_preload(self, reqs):
            pass

    state.loader = _PayloadLoader()  # type: ignore[assignment]
    py_frame = _cli_browser._render_frame(state, console)
    assert "[python]" in _grid_text(_apply_ansi_to_grid(py_frame, 90, 22))
    assert "\x1b[94m" in py_frame or "\x1b[34m" in py_frame or "\x1b[38;" in py_frame or "\x1b[92m" in py_frame

    # Force Syntax render failure -> graceful plain-text fallback preserving borders
    def _boom_syntax(*args, **kwargs):
        raise RuntimeError("syntax failed")

    monkeypatch.setattr(_cli_browser, "_render_syntax_lines", _boom_syntax)
    fb_frame = _cli_browser._render_frame(state, console)
    fb_grid = _apply_ansi_to_grid(fb_frame, 90, 22)
    assert "def hello" in _grid_text(fb_grid)
    _assert_frame_borders(fb_grid, 90, 22, dual=True)


def test_remote_text_preload_cache_limits_binary_and_big5(tmp_path: Path):
    from e3_sdk._cli_preview import (
        TEXT_PREVIEW_MAX_BYTES,
        PreviewTempCache,
        TerminalCapabilities,
        decode_text_preview,
        load_remote_file_preview,
    )
    from e3_sdk.core.errors import MoodleError

    caps = TerminalCapabilities(
        color_system="truecolor",
        no_color=False,
        kitty_graphics=False,
        has_pdftoppm=False,
        has_pdftotext=False,
        has_pdfinfo=False,
        has_mutool=False,
        has_chafa=False,
    )

    class _FetchClient:
        def __init__(self, payloads: dict[str, bytes | Exception]) -> None:
            self.payloads = payloads
            self.calls: list[str] = []

        def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
            self.calls.append(url)
            val = self.payloads[url]
            if isinstance(val, Exception):
                raise val
            if max_bytes is not None and len(val) > max_bytes:
                raise MoodleError("Response exceeded max_bytes", errorcode="toolarge")
            return val

    cache = PreviewTempCache()
    client = _FetchClient(
        {
            "https://e3.example/app.py": b"print('hello')\n",
            "https://e3.example/notes.txt": "中文測試".encode("cp950"),
            "https://e3.example/fake.txt": b"PK\x03\x04\x00\x00binary",
            "https://e3.example/big.txt": b"x" * 10,
            "https://e3.example/server_big.txt": MoodleError("too large", errorcode="toolarge"),
        }
    )

    try:
        # Cached on repeat fetch
        p1 = load_remote_file_preview(
            client,
            {"url": "https://e3.example/app.py", "filename": "app.py", "size": 15, "mimetype": "text/x-python"},
            fallback_md="# app.py",
            temp_cache=cache,
            caps=caps,
        )
        p2 = load_remote_file_preview(
            client,
            {"url": "https://e3.example/app.py", "filename": "app.py", "size": 15, "mimetype": "text/x-python"},
            fallback_md="# app.py",
            temp_cache=cache,
            caps=caps,
        )
        assert p1.mode == "syntax" and p1.lexer == "python"
        assert p2.text == "print('hello')\n"
        assert client.calls.count("https://e3.example/app.py") == 1
        assert cache._tmpdir is not None
        tmpdir_path = Path(cache._tmpdir.name)
        assert tmpdir_path.exists()

        # CP950/Big5 decoding
        decoded, trunc = decode_text_preview("中文測試".encode("cp950"))
        assert decoded == "中文測試" and trunc is False
        p_big5 = load_remote_file_preview(
            client,
            {"url": "https://e3.example/notes.txt", "filename": "notes.txt", "size": 8, "mimetype": "text/plain"},
            fallback_md="# notes.txt",
            temp_cache=cache,
            caps=caps,
        )
        assert p_big5.mode == "plain" and "中文測試" in p_big5.text

        # Binary sniffing
        p_bin = load_remote_file_preview(
            client,
            {"url": "https://e3.example/fake.txt", "filename": "fake.txt", "size": 12, "mimetype": "text/plain"},
            fallback_md="# fake.txt",
            temp_cache=cache,
            caps=caps,
        )
        assert p_bin.mode == "markdown" and "Binary file detected" in p_bin.text

        # Pre-check size limit skips network call
        p_big = load_remote_file_preview(
            client,
            {
                "url": "https://e3.example/big.txt",
                "filename": "big.txt",
                "size": TEXT_PREVIEW_MAX_BYTES + 1,
                "mimetype": "text/plain",
            },
            fallback_md="# big.txt",
            temp_cache=cache,
            caps=caps,
        )
        assert "exceeds" in p_big.text
        assert "https://e3.example/big.txt" not in client.calls

        # Server-side toolarge error handled cleanly
        p_sbig = load_remote_file_preview(
            client,
            {"url": "https://e3.example/server_big.txt", "filename": "server_big.txt", "size": 100, "mimetype": "text/plain"},
            fallback_md="# server_big.txt",
            temp_cache=cache,
            caps=caps,
        )
        assert "too large" in p_sbig.text
    finally:
        cache.close()

    assert not tmpdir_path.exists()


def test_pdf_capabilities_and_multilevel_preview(monkeypatch, tmp_path: Path):
    pytest.importorskip("rich")
    import os
    import subprocess
    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_preview import (
        PDF_PREVIEW_MAX_BYTES,
        PreviewPayload,
        PreviewTempCache,
        TerminalCapabilities,
        detect_pdf_preview_level,
        detect_terminal_capabilities,
        inspect_pdf_basic,
        load_remote_file_preview,
    )

    class _FakeConsole:
        def __init__(self, color_system: str | None, no_color: bool = False) -> None:
            self.color_system = color_system
            self.no_color = no_color

    def _which_map(available: set[str]):
        return lambda name: f"/usr/bin/{name}" if name in available else None

    # Capability matrix across env + tools
    monkeypatch.setattr(_cli_browser.shutil, "which", _which_map({"pdftoppm", "pdftotext", "pdfinfo"}))
    caps_kitty = detect_terminal_capabilities(_FakeConsole("truecolor"), env={"KITTY_WINDOW_ID": "1"})
    assert detect_pdf_preview_level(caps_kitty) == "kitty"

    caps_ghostty = detect_terminal_capabilities(_FakeConsole("truecolor"), env={"TERM_PROGRAM": "ghostty"})
    assert detect_pdf_preview_level(caps_ghostty) == "kitty"

    caps_tmux = detect_terminal_capabilities(
        _FakeConsole("truecolor"), env={"KITTY_WINDOW_ID": "1", "TMUX": "/tmp/tmux-1"}
    )
    assert detect_pdf_preview_level(caps_tmux) == "halfblock"

    caps_nocolor = detect_terminal_capabilities(
        _FakeConsole("truecolor", no_color=True), env={"KITTY_WINDOW_ID": "1"}
    )
    assert detect_pdf_preview_level(caps_nocolor) == "text"

    caps_256 = detect_terminal_capabilities(_FakeConsole("256"), env={})
    assert detect_pdf_preview_level(caps_256) == "halfblock"

    monkeypatch.setattr(_cli_browser.shutil, "which", _which_map({"pdftotext"}))
    caps_text = detect_terminal_capabilities(_FakeConsole("truecolor"), env={})
    assert detect_pdf_preview_level(caps_text) == "text"

    monkeypatch.setattr(_cli_browser.shutil, "which", _which_map(set()))
    caps_basic = detect_terminal_capabilities(_FakeConsole("truecolor"), env={})
    assert detect_pdf_preview_level(caps_basic) == "basic"

    # Level 1: pure-Python basic inspection
    sample_pdf = (
        b"%PDF-1.7\n"
        b"1 0 obj << /Title (Week 1 Slides) /Author (Prof. Lin) >> endobj\n"
        b"2 0 obj << /Type /Page >> endobj\n"
        b"3 0 obj << /Type /Page >> endobj\n"
        b"4 0 obj << /Type /Pages /Count 2 >> endobj\n"
    )
    info = inspect_pdf_basic(sample_pdf)
    assert info["version"] == "1.7"
    assert info["pages"] == "2"
    assert info["title"] == "Week 1 Slides"
    assert info["author"] == "Prof. Lin"

    # Level 2: text extraction via stubbed pdfinfo + pdftotext
    def _fake_subprocess(args, **kwargs):
        cmd = args[0]
        if cmd == "pdfinfo":
            return subprocess.CompletedProcess(
                args, 0, stdout=b"Title: Demo Doc\nPages: 3\nPage size: 612 x 792 pts\n"
            )
        if cmd == "pdftotext":
            return subprocess.CompletedProcess(args, 0, stdout=b"Hello PDF world\x0cPage 2 text")
        if cmd == "pdftoppm":
            if "-png" in args:
                return subprocess.CompletedProcess(args, 0, stdout=b"\x89PNG\r\n\x1a\nFAKEPNGDATA")
            # Minimal valid 4x4 PPM P6 image
            header = b"P6\n4 4\n255\n"
            pixels = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0] * 4)
            return subprocess.CompletedProcess(args, 0, stdout=header + pixels)
        return subprocess.CompletedProcess(args, 1, stdout=b"")

    monkeypatch.setattr("e3_sdk._cli_preview.subprocess.run", _fake_subprocess)

    class _PdfClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
            self.calls.append(url)
            return sample_pdf

    pdf_client = _PdfClient()
    cache = PreviewTempCache()
    try:
        # Oversized PDF skipped without fetch
        big_p = load_remote_file_preview(
            pdf_client,
            {
                "url": "https://e3.example/huge.pdf",
                "filename": "huge.pdf",
                "size": PDF_PREVIEW_MAX_BYTES + 1,
                "mimetype": "application/pdf",
            },
            fallback_md="# huge.pdf",
            temp_cache=cache,
            caps=caps_text,
        )
        assert "exceeds" in big_p.text
        assert "https://e3.example/huge.pdf" not in pdf_client.calls

        # Eligible PDF loads metadata & extracted text
        pdf_payload = load_remote_file_preview(
            pdf_client,
            {
                "url": "https://e3.example/week1.pdf",
                "filename": "week1.pdf",
                "size": len(sample_pdf),
                "mimetype": "application/pdf",
            },
            fallback_md="# week1.pdf",
            temp_cache=cache,
            caps=TerminalCapabilities(
                color_system="truecolor",
                no_color=False,
                kitty_graphics=False,
                has_pdftoppm=True,
                has_pdftotext=True,
                has_pdfinfo=True,
                has_mutool=False,
                has_chafa=False,
            ),
        )
        assert pdf_payload.mode == "pdf"
        assert pdf_payload.pdf_pages == 3
        assert "Hello PDF world" in pdf_payload.text
        assert "Demo Doc" in pdf_payload.text

        # Level 3: halfblock truecolor & 256-color render cleanly inside frame borders
        pdf_node = VfsNode(
            id="pdf1",
            label="week1.pdf",
            kind="file",
            rel_path="week1.pdf",
            preview_loader=lambda: pdf_payload.text,
        )
        root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [pdf_node])

        class _StaticPdfLoader:
            def __init__(self, caps: TerminalCapabilities) -> None:
                self._caps = caps

            def get_children_state(self, node):
                return ("ready", [pdf_node], None)

            def get_preview_state(self, node):
                return ("ready", pdf_payload.text)

            def get_preview_payload(self, node) -> PreviewPayload | None:
                return pdf_payload if node.id == "pdf1" else None

            def schedule_preload(self, reqs):
                pass

        monkeypatch.setattr(
            _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((90, 24))
        )
        hb_caps = TerminalCapabilities(
            color_system="truecolor",
            no_color=False,
            kitty_graphics=False,
            has_pdftoppm=True,
            has_pdftotext=True,
            has_pdfinfo=True,
            has_mutool=False,
            has_chafa=False,
        )
        state = BrowserState(root=root, loader=_StaticPdfLoader(hb_caps))  # type: ignore[arg-type]
        tc_console = Console(width=90, height=24, force_terminal=True, color_system="truecolor")
        hb_frame = _cli_browser._render_frame(state, tc_console)
        assert "▀" in hb_frame
        assert "\x1b[38;2;" in hb_frame
        hb_grid = _apply_ansi_to_grid(hb_frame, 90, 24)
        _assert_frame_borders(hb_grid, 90, 24, dual=True)

        hb_256_caps = TerminalCapabilities(
            color_system="256",
            no_color=False,
            kitty_graphics=False,
            has_pdftoppm=True,
            has_pdftotext=True,
            has_pdfinfo=True,
            has_mutool=False,
            has_chafa=False,
        )
        state_256 = BrowserState(root=root, loader=_StaticPdfLoader(hb_256_caps))  # type: ignore[arg-type]
        c256 = Console(width=90, height=24, force_terminal=True, color_system="256")
        hb256_frame = _cli_browser._render_frame(state_256, c256)
        assert "\x1b[38;5;" in hb256_frame
        _assert_frame_borders(_apply_ansi_to_grid(hb256_frame, 90, 24), 90, 24, dual=True)

        # Level 4: kitty APC overlay at scroll==0, cleared when scrolled down
        kitty_caps = TerminalCapabilities(
            color_system="truecolor",
            no_color=False,
            kitty_graphics=True,
            has_pdftoppm=True,
            has_pdftotext=True,
            has_pdfinfo=True,
            has_mutool=False,
            has_chafa=False,
        )
        state_k = BrowserState(root=root, loader=_StaticPdfLoader(kitty_caps))  # type: ignore[arg-type]
        k_res = _cli_browser._build_frame_rows(state_k, tc_console)
        state_k.apply_frame_feedback(k_res.feedback)
        assert k_res.kitty_overlay.startswith("\x1b[")
        assert "\x1b_Ga=T,f=100," in k_res.kitty_overlay

        # Page navigation [ and ] clamps to 1..3
        state_k.handle_key("[")
        assert state_k.pdf_page == 1
        state_k.handle_key("]")
        assert state_k.pdf_page == 2
        state_k.handle_key("]")
        assert state_k.pdf_page == 3
        state_k.handle_key("]")
        assert state_k.pdf_page == 3
        state_k.handle_key("[")
        assert state_k.pdf_page == 2

        state_k.preview_scroll = 2
        k_res_scrolled = _cli_browser._build_frame_rows(state_k, tc_console)
        assert k_res_scrolled.kitty_overlay == ""
    finally:
        cache.close()


def test_browser_copy_text_action_and_states(monkeypatch: pytest.MonkeyPatch) -> None:
    from e3_sdk import _cli_browser
    from e3_sdk._cli_preview import PreviewPayload

    root = VfsNode(id="root", label="Root", kind="root", is_dir=True)
    item = VfsNode(
        id="item",
        label="Notes",
        kind="page",
        preview_loader=lambda: "Hello preview content",
    )
    root.children_loader = lambda: [item]

    # 1. handle_key("y") triggers copy_default
    state = BrowserState(root=root)
    assert state.handle_key("y") == "copy_default"
    assert state.handle_key("Y") == "copy_reverse"
    assert state.resolve_copy_text() == ("Hello preview content", None)

    # 2. Error and empty states without loader
    err_item = VfsNode(
        id="err",
        label="Broken",
        kind="page",
        preview_loader=lambda: (_ for _ in ()).throw(E3Error("boom")),
    )
    empty_item = VfsNode(id="empty", label="Empty", kind="page", preview_loader=lambda: "   ")
    root_err = VfsNode(id="re", label="Root", kind="root", is_dir=True, children_loader=lambda: [err_item])
    assert BrowserState(root=root_err).resolve_copy_text() == (None, "Preview unavailable: boom")
    root_empty = VfsNode(id="rem", label="Root", kind="root", is_dir=True, children_loader=lambda: [empty_item])
    assert BrowserState(root=root_empty).resolve_copy_text() == (None, "Nothing to copy.")

    # 3. With async loader: loading never queues; error & PDF payload behave cleanly
    class _StubLoader:
        def __init__(self, status: str, text: str, payload: PreviewPayload | None = None) -> None:
            self._status = status
            self._text = text
            self._payload = payload

        def get_children_state(self, node: VfsNode) -> tuple[str, list[VfsNode], str | None]:
            return ("ready", [item], None)

        def get_preview_state(self, node: VfsNode) -> tuple[str, str]:
            return (self._status, self._text)

        def get_preview_payload(self, node: VfsNode) -> PreviewPayload | None:
            return self._payload

    loading_state = BrowserState(root=root, loader=_StubLoader("loading", ""))  # type: ignore[arg-type]
    assert loading_state.resolve_copy_text() == (
        None,
        "Preview is still loading; try again once loaded.",
    )
    _cli_browser._run_copy_text_action(loading_state)
    assert loading_state.status == "Preview is still loading; try again once loaded."

    err_state = BrowserState(root=root, loader=_StubLoader("error", "timeout"))  # type: ignore[arg-type]
    assert err_state.resolve_copy_text() == (None, "Preview unavailable; nothing to copy.")

    pdf_with_text = PreviewPayload(
        text="# Markdown summary",
        mode="pdf",
        pdf_text="Extracted PDF body",
    )
    pdf_state = BrowserState(
        root=root,
        loader=_StubLoader("ready", "# Markdown summary", pdf_with_text),  # type: ignore[arg-type]
    )
    assert pdf_state.resolve_copy_text() == ("Extracted PDF body", None)

    pdf_without_text = PreviewPayload(
        text="# Markdown fallback",
        mode="pdf",
        pdf_text="   ",
    )
    pdf_fb_state = BrowserState(
        root=root,
        loader=_StubLoader("ready", "# Markdown fallback", pdf_without_text),  # type: ignore[arg-type]
    )
    assert pdf_fb_state.resolve_copy_text() == ("# Markdown fallback", None)

    # 4. _run_copy_text_action copies via OSC 52 fallback when native tools are absent
    monkeypatch.setenv("SSH_TTY", "/dev/pts/0")
    emitted: list[str] = []
    _cli_browser._run_copy_text_action(state, write_tty=emitted.append)
    assert len(emitted) == 1
    assert emitted[0].startswith("\x1b]52;c;")
    assert "Copied" in state.status
    assert "OSC 52" in state.status


def test_decide_copy_mode_confirm_and_post_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import patch

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig, ClipboardResult, ClipboardStagingCache
    from e3_sdk._cli_preview import PreviewPayload
    from e3_sdk._cli_vfs import ExportPlan, ExportResult, GeneratedFile

    dir_node = VfsNode(id="dir", label="Folder", kind="folder", is_dir=True)
    text_only = VfsNode(id="ann", label="Announcement", kind="page")
    py_node = VfsNode(
        id="py",
        label="main.py",
        kind="file",
        meta={"remote_file": {"url": "https://e3.example/main.py", "filename": "main.py", "size": 100, "mimetype": "text/x-python"}},
    )
    zip_node = VfsNode(
        id="zip",
        label="data.zip",
        kind="file",
        meta={"remote_file": {"url": "https://e3.example/data.zip", "filename": "data.zip", "size": 100, "mimetype": "application/zip"}},
    )
    pdf_node = VfsNode(
        id="pdf",
        label="slides.pdf",
        kind="file",
        meta={"remote_file": {"url": "https://e3.example/slides.pdf", "filename": "slides.pdf", "size": 100, "mimetype": "application/pdf"}},
    )

    cfg = BrowseCopyConfig()
    assert _cli_browser.decide_copy_mode(dir_node, cfg)[0] == "error"
    assert _cli_browser.decide_copy_mode(text_only, cfg) == ("content", None)
    assert _cli_browser.decide_copy_mode(py_node, cfg) == ("content", None)
    assert _cli_browser.decide_copy_mode(py_node, cfg, reverse=True) == ("file", None)
    assert _cli_browser.decide_copy_mode(zip_node, cfg) == ("file", None)
    assert _cli_browser.decide_copy_mode(zip_node, cfg, reverse=True) == ("file", None)
    assert _cli_browser.decide_copy_mode(pdf_node, cfg) == ("file", None)
    assert _cli_browser.decide_copy_mode(pdf_node, cfg, reverse=True) == ("content", None)

    cfg_custom = BrowseCopyConfig(text_default="file", ext_rules={".pdf": "content"})
    assert _cli_browser.decide_copy_mode(py_node, cfg_custom) == ("file", None)
    assert _cli_browser.decide_copy_mode(py_node, cfg_custom, reverse=True) == ("content", None)
    assert _cli_browser.decide_copy_mode(pdf_node, cfg_custom) == ("content", None)
    assert _cli_browser.decide_copy_mode(pdf_node, cfg_custom, reverse=True) == ("file", None)

    # Confirm prompt state machine
    root = VfsNode(id="root", label="Root", kind="root", is_dir=True, children_loader=lambda: [pdf_node])
    state = BrowserState(root=root)
    state.pending_copy_confirm = _cli_browser._PendingCopyConfirm(
        node=pdf_node, evict_names=("old.pdf",)
    )
    assert state.handle_key("y") == "copy_confirm_yes"
    assert state.handle_key("n") is None
    assert state.pending_copy_confirm is None
    assert state.status == "Copy cancelled."

    # PDF reverse copy falls back to file copy when pdf_text is empty
    class _EmptyPdfLoader:
        def get_children_state(self, node: VfsNode) -> tuple[str, list[VfsNode], str | None]:
            return ("ready", [pdf_node], None)

        def get_preview_state(self, node: VfsNode) -> tuple[str, str]:
            return ("ready", "# PDF")

        def get_preview_payload(self, node: VfsNode) -> PreviewPayload | None:
            return PreviewPayload(text="# PDF", mode="pdf", pdf_text="   ")

    monkeypatch.delenv("SSH_TTY", raising=False)
    monkeypatch.delenv("SSH_CLIENT", raising=False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)

    class _BytesClient:
        def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
            return b"%PDF-1.4"

    pdf_state = BrowserState(root=root, loader=_EmptyPdfLoader())  # type: ignore[arg-type]
    cache = ClipboardStagingCache(cache_dir=tmp_path / "clip-cache")
    with patch.object(
        _cli_browser,
        "copy_files",
        return_value=ClipboardResult(True, "wl-copy", "Copied slides.pdf (wl-copy).", 1),
    ):
        _cli_browser._run_copy_action(
            pdf_state,
            reverse=True,
            client=_BytesClient(),  # type: ignore[arg-type]
            staging_cache=cache,
        )
    assert pdf_state.status.startswith("No extractable PDF text;")
    assert "Copied slides.pdf" in pdf_state.status

    # ExportResult records produced paths
    out_dir = tmp_path / "export"
    gen_file = out_dir / "note.md"
    plan = ExportPlan(generated=[GeneratedFile(dest_path=gen_file, content="hello")])
    exp_res = execute_export_plan(_FakeClient(), plan, out_dir)  # type: ignore[arg-type]
    assert exp_res.written_paths == [gen_file.resolve()]
    assert exp_res.downloaded_paths == []

    # Post-download actions: 0 produced does nothing; 1 copies & opens file; dir copies dir
    with (
        patch.object(_cli_browser, "copy_files") as mock_copy,
        patch.object(_cli_browser, "open_path") as mock_open,
    ):
        assert (
            _cli_browser._post_download_actions(
                ExportResult(output_dir=out_dir),
                targets=[pdf_node],
                config=BrowseCopyConfig(copy_on_download=True, open_on_download=True),
            )
            == []
        )
        mock_copy.assert_not_called()
        mock_open.assert_not_called()

        mock_copy.return_value = ClipboardResult(True, "wl-copy", "Copied note.md.", 1)
        mock_open.return_value = (True, "Opened note.md.")
        msgs = _cli_browser._post_download_actions(
            exp_res,
            targets=[pdf_node],
            config=BrowseCopyConfig(copy_on_download=True, open_on_download=True),
        )
        mock_copy.assert_called_once_with([gen_file.resolve()])
        mock_open.assert_called_once_with(gen_file.resolve())
        assert msgs == ["Copied note.md.", "Opened note.md."]

        mock_copy.reset_mock()
        mock_open.reset_mock()
        multi_res = ExportResult(
            output_dir=out_dir,
            written_paths=[out_dir / "a.md", out_dir / "b.md"],
        )
        _cli_browser._post_download_actions(
            multi_res,
            targets=[dir_node],
            config=BrowseCopyConfig(copy_on_download=True, open_on_download=True),
        )
        mock_copy.assert_called_once_with([out_dir])
        mock_open.assert_called_once_with(out_dir)


def test_selective_structured_list_exports(monkeypatch, tmp_path: Path):
    client = _FakeClient()

    # Grades: selecting 2 of 4 exports only those 2 (including feedback)
    grade_items_c1 = [
        {"itemname": "HW1", "gradeformatted": "95", "rangeformatted": "0-100", "percentageformatted": "95%", "weightformatted": "20%", "gradeishidden": False, "feedback": "<p>Great job</p>"},
        {"itemname": "HW2", "gradeformatted": "80", "rangeformatted": "0-100", "percentageformatted": "80%", "weightformatted": "20%", "gradeishidden": False},
        {"itemname": "Midterm", "gradeformatted": "88", "rangeformatted": "0-100", "percentageformatted": "88%", "weightformatted": "30%", "gradeishidden": False},
        {"itemname": "Final", "gradeformatted": "92", "rangeformatted": "0-100", "percentageformatted": "92%", "weightformatted": "30%", "gradeishidden": True},
    ]
    grade_items_c2 = [
        {"itemname": "Lab1", "gradeformatted": "100", "rangeformatted": "0-100", "percentageformatted": "100%", "weightformatted": "50%", "gradeishidden": False},
    ]
    monkeypatch.setattr(
        _cli_vfs,
        "get_course_grade_items",
        lambda c, cid, **kw: grade_items_c1 if cid == 101 else grade_items_c2,
    )

    g1_root = build_course_grades_root(client, 101, course_name="Algorithms")
    g1_nodes = g1_root.load_children()
    g2_root = build_course_grades_root(client, 202, course_name="OS")
    g2_nodes = g2_root.load_children()

    plan_same = collect_export_plan([g1_nodes[0], g1_nodes[2]], tmp_path / "g_same")
    by_name = {g.dest_path.name: g.content for g in plan_same.generated}
    assert set(by_name) == {"grades.json", "grades.md"}
    exported_json = json.loads(by_name["grades.json"])
    assert [it["itemname"] for it in exported_json] == ["HW1", "Midterm"]
    assert "| HW1 |" in by_name["grades.md"]
    assert "| Midterm |" in by_name["grades.md"]
    assert "HW2" not in by_name["grades.md"]
    assert "Final" not in by_name["grades.md"]
    assert "## Feedback" in by_name["grades.md"]
    assert "Great job" in by_name["grades.md"]

    # Grades across 2 courses write into separate collision-safe subfolders
    plan_multi = collect_export_plan([g1_nodes[0], g2_nodes[0]], tmp_path / "g_multi")
    rel_paths = sorted(str(g.dest_path.relative_to(tmp_path / "g_multi")) for g in plan_multi.generated)
    assert rel_paths == [
        "Algorithms/grades.json",
        "Algorithms/grades.md",
        "OS/grades.json",
        "OS/grades.md",
    ]

    # Mail: selecting 1 of 2 exports only that 1 with read-state note
    monkeypatch.setattr(
        _cli_vfs,
        "list_mail",
        lambda c, **kw: {
            "folder": "inbox",
            "messages": [
                {"subject": "First", "sender": {"fullname": "Alice"}, "course": {"shortname": "CS101"}, "unread": True, "time": 1700000000, "attachments": 1},
                {"subject": "Second", "sender": {"fullname": "Bob"}, "course": {"shortname": "CS102"}, "unread": False, "time": 1700000100, "attachments": 0},
            ],
        },
    )
    mail_root = build_mail_root(client)
    mails = mail_root.load_children()
    mail_plan = collect_export_plan([mails[0]], tmp_path / "mail")
    mail_files = {g.dest_path.name: g.content for g in mail_plan.generated}
    assert set(mail_files) == {"inbox.json", "inbox.md"}
    assert [m["subject"] for m in json.loads(mail_files["inbox.json"])] == ["First"]
    assert "| First |" in mail_files["inbox.md"]
    assert "Second" not in mail_files["inbox.md"]
    assert "preserve read state" in mail_files["inbox.md"]

    # Calendar: selecting 1 of 2 exports only that 1 with details
    monkeypatch.setattr(
        _cli_vfs,
        "get_action_events",
        lambda c, **kw: [
            {"name": "Due A", "course": {"shortname": "CS101"}, "timesort": 1700000000, "eventtype": "due", "url": "https://e3.example/a", "description": "<p>Desc A</p>"},
            {"name": "Due B", "course": {"shortname": "CS102"}, "timesort": 1700000100, "eventtype": "due"},
        ],
    )
    cal_root = build_calendar_root(client)
    events = cal_root.load_children()
    assert all(ev.downloadable for ev in events)
    cal_plan = collect_export_plan([events[0]], tmp_path / "cal")
    cal_files = {g.dest_path.name: g.content for g in cal_plan.generated}
    assert set(cal_files) == {"calendar.json", "calendar.md"}
    assert [ev["name"] for ev in json.loads(cal_files["calendar.json"])] == ["Due A"]
    assert "| CS101 | Due A |" in cal_files["calendar.md"]
    assert "Due B" not in cal_files["calendar.md"]
    assert "Desc A" in cal_files["calendar.md"]

    # Roster: selecting 1 of 2 exports only that 1
    monkeypatch.setattr(
        _cli_vfs,
        "get_enrolled_roster",
        lambda c, cid: [
            {"student_id": "111001", "display_name": "Carol", "roles": ["student"], "email": "carol@example.edu"},
            {"student_id": "111002", "display_name": "Dave", "roles": ["teacher"], "email": "dave@example.edu"},
        ],
    )
    roster_root = build_roster_root(client, 101)
    roster = roster_root.load_children()
    assert all(r.downloadable for r in roster)
    r_plan = collect_export_plan([roster[1]], tmp_path / "roster")
    r_files = {g.dest_path.name: g.content for g in r_plan.generated}
    assert set(r_files) == {"roster.json", "roster.md"}
    assert [p["display_name"] for p in json.loads(r_files["roster.json"])] == ["Dave"]
    assert "Carol" not in r_files["roster.md"]
    assert "Dave" in r_files["roster.md"]


def test_collect_export_plan_deduplicates_ancestors_and_paths(tmp_path: Path):
    from e3_sdk._cli_vfs import ExportPlan, GeneratedFile
    from e3_sdk.archive.downloader import DownloadTask

    def _file_export(name: str, url: str):
        return lambda dest_root: ExportPlan(
            downloads=[DownloadTask(url=url, dest_path=dest_root / name)]
        )

    child = VfsNode(
        id="dir:child",
        label="slide.pdf",
        kind="file",
        export_collector=_file_export("slide.pdf", "https://e3.example/slide.pdf"),
    )
    parent = VfsNode(
        id="dir",
        label="Week 1",
        kind="section",
        is_dir=True,
        rel_path="Week 1",
        children_loader=lambda: [child],
    )

    out_dir = tmp_path / "out"
    plan = collect_export_plan([parent, child, child], out_dir)
    assert [d.dest_path for d in plan.downloads] == [out_dir / "Week 1" / "slide.pdf"]

    # Duplicate dest_path across distinct nodes is also deduplicated
    dup_a = VfsNode(
        id="gen:a",
        label="note.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "note.md", "first")]),
    )
    dup_b = VfsNode(
        id="gen:b",
        label="note.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "note.md", "second")]),
    )
    dup_plan = collect_export_plan([dup_a, dup_b], out_dir)
    assert len(dup_plan.generated) == 1
    assert dup_plan.generated[0].content == "first"


def test_download_action_selection_first_and_clear_policy(monkeypatch, tmp_path: Path):
    from unittest.mock import patch

    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_vfs import ExportPlan, GeneratedFile

    client = _FakeClient()
    node_a = VfsNode(
        id="a",
        label="a.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "a.md", "A")]),
    )
    node_b = VfsNode(
        id="b",
        label="b.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "b.md", "B")]),
    )
    node_c = VfsNode(
        id="c",
        label="c.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "c.md", "C")]),
    )
    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [node_a, node_b, node_c])
    console = Console(force_terminal=False, width=80)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "")
    monkeypatch.setattr(_cli_browser, "_prompt_output_dir", lambda default_dir: default_dir)

    # 1. batch=False with empty selection downloads only highlighted
    state = BrowserState(root=root, output_dir=tmp_path / "dl1")
    with patch.object(_cli_browser, "_post_download_actions", return_value=[]):
        _cli_browser._run_download_action(client, state, batch=False, console=console)  # type: ignore[arg-type]
    assert (tmp_path / "dl1" / "a.md").exists()
    assert not (tmp_path / "dl1" / "b.md").exists()

    # 2. batch=False with selection downloads selected and clears on success
    state2 = BrowserState(root=root, output_dir=tmp_path / "dl2")
    state2.selected = {"a": node_a, "b": node_b}
    with patch.object(_cli_browser, "_post_download_actions", return_value=[]):
        _cli_browser._run_download_action(client, state2, batch=False, console=console)  # type: ignore[arg-type]
    assert (tmp_path / "dl2" / "a.md").exists()
    assert (tmp_path / "dl2" / "b.md").exists()
    assert not (tmp_path / "dl2" / "c.md").exists()
    assert state2.selected == {}

    # 3. Cancelled download preserves selection
    state3 = BrowserState(root=root, output_dir=tmp_path / "dl3")
    state3.selected = {"a": node_a, "b": node_b}
    with patch.object(_cli_browser, "_prompt_output_dir", return_value=None):
        _cli_browser._run_download_action(client, state3, batch=False, console=console)  # type: ignore[arg-type]
    assert state3.status == "Download cancelled."
    assert set(state3.selected) == {"a", "b"}

    # 4. Failed download preserves selection
    state4 = BrowserState(root=root, output_dir=tmp_path / "dl4")
    state4.selected = {"a": node_a, "b": node_b}
    with (
        patch.object(_cli_browser, "execute_export_plan", return_value=_cli_browser.ExportResult(output_dir=tmp_path / "dl4", failed=1, errors=["boom"])),
        patch.object(_cli_browser, "_post_download_actions", return_value=[]),
    ):
        _cli_browser._run_download_action(client, state4, batch=False, console=console)  # type: ignore[arg-type]
    assert set(state4.selected) == {"a", "b"}


def test_multi_select_copy_markdown_files_and_rejections(monkeypatch, tmp_path: Path):
    from unittest.mock import patch

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig, ClipboardResult, ClipboardStagingCache

    monkeypatch.delenv("SSH_TTY", raising=False)
    monkeypatch.delenv("SSH_CLIENT", raising=False)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)

    client = _FakeClient()

    # 1. Multi-select grades -> ONE clean Markdown table, selection preserved
    monkeypatch.setattr(
        _cli_vfs,
        "get_course_grade_items",
        lambda c, cid, **kw: [
            {"itemname": "HW1", "gradeformatted": "95", "rangeformatted": "0-100", "percentageformatted": "95%", "weightformatted": "20%", "gradeishidden": False},
            {"itemname": "HW2", "gradeformatted": "80", "rangeformatted": "0-100", "percentageformatted": "80%", "weightformatted": "20%", "gradeishidden": False},
            {"itemname": "Midterm", "gradeformatted": "88", "rangeformatted": "0-100", "percentageformatted": "88%", "weightformatted": "30%", "gradeishidden": False},
        ],
    )
    g_root = build_course_grades_root(client, 101, course_name="Algorithms")
    g_nodes = g_root.load_children()
    g_state = BrowserState(root=g_root)
    g_state.selected = {g_nodes[0].id: g_nodes[0], g_nodes[2].id: g_nodes[2]}

    with patch.object(
        _cli_browser,
        "copy_text",
        return_value=ClipboardResult(True, "wl-copy", "Copied.", 10),
    ) as mock_copy_text:
        _cli_browser._run_copy_action(g_state, client=client)  # type: ignore[arg-type]
    mock_copy_text.assert_called_once()
    copied_md = mock_copy_text.call_args[0][0]
    assert copied_md.count("# Grades — Algorithms") == 1
    assert "| HW1 |" in copied_md
    assert "| Midterm |" in copied_md
    assert "HW2" not in copied_md
    assert set(g_state.selected) == {g_nodes[0].id, g_nodes[2].id}

    # 2. Multi-select discussion + code file -> Markdown separated by --- with fenced code
    disc = VfsNode(id="d1", label="Announcement 1", kind="discussion", preview_loader=lambda: "# Announcement 1\n\nHello")
    code = VfsNode(
        id="f1",
        label="sol.py",
        kind="file",
        meta={"remote_file": {"url": "https://e3.example/sol.py", "filename": "sol.py", "size": 12, "mimetype": "text/x-python"}},
    )

    class _BytesClient(_FakeClient):
        def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
            if url.endswith(".py"):
                return b"print('hi')\n"
            return f"bin:{url}".encode("utf-8")

    bclient = _BytesClient()
    root_text = VfsNode(id="rt", label="Root", kind="dir", is_dir=True, children_loader=lambda: [disc, code])
    t_state = BrowserState(root=root_text, copy_config=BrowseCopyConfig())
    t_state.selected = {"d1": disc, "f1": code}
    with patch.object(
        _cli_browser,
        "copy_text",
        return_value=ClipboardResult(True, "wl-copy", "Copied.", 20),
    ) as mock_copy_text:
        _cli_browser._run_copy_action(t_state, client=bclient)  # type: ignore[arg-type]
    mock_copy_text.assert_called_once()
    merged = mock_copy_text.call_args[0][0]
    assert "# Announcement 1\n\nHello" in merged
    assert "\n\n---\n\n" in merged
    assert "```python\nprint('hi')\n```" in merged
    assert set(t_state.selected) == {"d1", "f1"}

    # 3. Multi-select binary/PDF files -> stages all and calls copy_files once
    pdf1 = VfsNode(
        id="p1",
        label="one.pdf",
        kind="file",
        meta={"remote_file": {"url": "https://e3.example/one.pdf", "filename": "one.pdf", "size": 10, "mimetype": "application/pdf"}},
    )
    pdf2 = VfsNode(
        id="p2",
        label="two.pdf",
        kind="file",
        meta={"remote_file": {"url": "https://e3.example/two.pdf", "filename": "two.pdf", "size": 10, "mimetype": "application/pdf"}},
    )
    root_pdf = VfsNode(id="rp", label="Root", kind="dir", is_dir=True, children_loader=lambda: [pdf1, pdf2])
    p_state = BrowserState(root=root_pdf)
    p_state.selected = {"p1": pdf1, "p2": pdf2}
    cache = ClipboardStagingCache(cache_dir=tmp_path / "clip-cache")
    with patch.object(
        _cli_browser,
        "copy_files",
        return_value=ClipboardResult(True, "wl-copy", "Copied 2 files.", 2),
    ) as mock_copy_files:
        _cli_browser._run_copy_action(p_state, client=bclient, staging_cache=cache)  # type: ignore[arg-type]
    mock_copy_files.assert_called_once()
    staged_arg = mock_copy_files.call_args[0][0]
    assert [p.name for p in staged_arg] == ["one.pdf", "two.pdf"]
    assert set(p_state.selected) == {"p1", "p2"}

    # 4. Mixed text + binary selection is rejected
    mixed_state = BrowserState(root=root_pdf)
    mixed_state.selected = {"d1": disc, "p1": pdf1}
    with (
        patch.object(_cli_browser, "copy_text") as mock_ct,
        patch.object(_cli_browser, "copy_files") as mock_cf,
    ):
        _cli_browser._run_copy_action(mixed_state, client=bclient, staging_cache=cache)  # type: ignore[arg-type]
    assert "Cannot mix" in mixed_state.status
    mock_ct.assert_not_called()
    mock_cf.assert_not_called()

    # 5. Folder inside selection is rejected
    dir_state = BrowserState(root=root_pdf)
    dir_state.selected = {"rp": root_pdf, "p1": pdf1}
    with (
        patch.object(_cli_browser, "copy_text") as mock_ct,
        patch.object(_cli_browser, "copy_files") as mock_cf,
    ):
        _cli_browser._run_copy_action(dir_state, client=bclient, staging_cache=cache)  # type: ignore[arg-type]
    assert "Cannot copy folders" in dir_state.status
    mock_ct.assert_not_called()
    mock_cf.assert_not_called()


def test_plain_browser_selection_parity(monkeypatch, tmp_path: Path):
    from unittest.mock import patch

    from e3_sdk import _cli_browser
    from e3_sdk._cli_vfs import ExportPlan, GeneratedFile

    client = _FakeClient()
    n1 = VfsNode(
        id="n1",
        label="n1.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "n1.md", "1")]),
    )
    n2 = VfsNode(
        id="n2",
        label="n2.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "n2.md", "2")]),
    )
    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [n1, n2])
    state = BrowserState(root=root, output_dir=tmp_path / "plain")

    cmds = iter(["a", "c", "a", "d", "q"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(cmds))
    monkeypatch.setattr(_cli_browser, "_prompt_output_dir", lambda default_dir: default_dir)
    with patch.object(_cli_browser, "_post_download_actions", return_value=[]):
        rc = _cli_browser._run_plain_browser(client, state)  # type: ignore[arg-type]
    assert rc == 0
    assert (tmp_path / "plain" / "n1.md").exists()
    assert (tmp_path / "plain" / "n2.md").exists()
    assert state.selected == {}

    # D clears selection on success
    state2 = BrowserState(root=root, output_dir=tmp_path / "plain2")
    cmds2 = iter(["s1", "D", "q"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(cmds2))
    with patch.object(_cli_browser, "_post_download_actions", return_value=[]):
        rc2 = _cli_browser._run_plain_browser(client, state2)  # type: ignore[arg-type]
    assert rc2 == 0
    assert (tmp_path / "plain2" / "n1.md").exists()
    assert not (tmp_path / "plain2" / "n2.md").exists()
    assert state2.selected == {}


def test_status_light_ttl_and_folder_switch_protection():
    from rich.console import Console

    from e3_sdk import _cli_browser

    now = [100.0]
    leaf = VfsNode(id="leaf", label="notes.md", kind="page", preview_loader=lambda: "hello")
    sub = VfsNode(id="sub", label="Week 1", kind="dir", is_dir=True, children_loader=lambda: [leaf])
    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [sub])
    state = BrowserState(root=root, _clock=lambda: now[0])
    console = Console(width=120, height=20, force_terminal=True, color_system=None)

    # Toggle raw preview -> light status at t=100.0
    state.handle_key("m")
    assert state.status == "Preview: raw text"
    assert state.status_kind == "light"

    # Survives keypress and folder switch before 3s
    now[0] = 101.5
    state.handle_key("ENTER")
    assert state.breadcrumbs == "Root / Week 1"
    assert state.status == "Preview: raw text"

    now[0] = 102.9
    state.handle_key("BACKSPACE")
    assert state.breadcrumbs == "Root"
    assert state.status == "Preview: raw text"

    # Auto-clears at 3s on idle expiration / render
    now[0] = 103.0
    frame = _cli_browser._render_frame(state, console, size=(120, 20))
    assert state.status == ""
    assert "Preview: raw text" not in frame
    assert "? help" in frame


def test_status_sticky_min_hold_keypress_and_max_ttl():
    from e3_sdk import _cli_browser

    now = [50.0]
    leaf = VfsNode(id="leaf", label="notes.md", kind="page", preview_loader=lambda: "hello")
    sub = VfsNode(id="sub", label="Week 1", kind="dir", is_dir=True, children_loader=lambda: [leaf])
    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [sub])
    state = BrowserState(root=root, _clock=lambda: now[0])

    # Sticky status survives keypress and folder switch before 3s
    state.set_status("Copied slides.pdf (wl-copy).", kind="sticky")
    now[0] = 52.0
    state.handle_key("ENTER")
    assert state.status == "Copied slides.pdf (wl-copy)."

    # Remains visible between 3s and 12s when idle
    now[0] = 55.0
    assert state.expire_status(on_keypress=False) is False
    assert state.status == "Copied slides.pdf (wl-copy)."

    # Clears on any keypress once >= 3s
    state.handle_key("j")
    assert state.status == ""

    # Auto-clears at 12s even without any keypress
    state.set_status("Copy failed: network error", kind="sticky")
    now[0] = 66.9
    assert state.expire_status(on_keypress=False) is False
    assert state.status == "Copy failed: network error"
    now[0] = 67.0
    assert state.expire_status(on_keypress=False) is True
    assert state.status == ""

    # Local zero-network copy guard is light (3s); runtime backend failure is sticky
    ok_res = _cli_browser.ClipboardResult(True, "wl-copy", "Copied 5 bytes (wl-copy).", 5)
    none_res = _cli_browser.ClipboardResult(False, "none", "No clipboard utility found.")
    size_res = _cli_browser.ClipboardResult(False, "osc52", "Content exceeds 74 KB OSC 52 limit.")
    fail_res = _cli_browser.ClipboardResult(False, "wl-copy", "Clipboard copy failed (wl-copy): err")
    assert _cli_browser._copy_text_status_kind(ok_res) == "light"
    assert _cli_browser._copy_text_status_kind(none_res) == "light"
    assert _cli_browser._copy_text_status_kind(size_res) == "light"
    assert _cli_browser._copy_text_status_kind(fail_res) == "sticky"


def test_status_passive_overwrite_is_never_blocked():
    from e3_sdk import _cli_browser

    now = [10.0]
    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [])
    state = BrowserState(root=root, _clock=lambda: now[0])

    state.set_status("Copied slides.pdf (wl-copy).", kind="sticky")
    now[0] = 10.5
    state.handle_key("m")
    assert state.status == "Preview: raw text"
    assert state.status_kind == "light"
    assert state.status_set_at == 10.5

    class _FakeLoader:
        def consume_copy_events(self):
            return [("Copy failed: timeout", "sticky", None)]

    now[0] = 11.0
    _cli_browser._apply_copy_events(state, _FakeLoader())  # type: ignore[arg-type]
    assert state.status == "Copy failed: timeout"
    assert state.status_kind == "sticky"
    assert state.status_set_at == 11.0


def test_status_esc_priority_order_and_busy_protection():
    from e3_sdk import _cli_browser

    now = [0.0]
    leaf = VfsNode(id="leaf", label="notes.md", kind="page", preview_loader=lambda: "hello")
    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [leaf])
    state = BrowserState(root=root, _clock=lambda: now[0])

    state.set_status("Copied notes.md.", kind="sticky")
    state.show_help = True
    state.pending_copy_confirm = _cli_browser._PendingCopyConfirm(
        node=leaf, evict_names=("old.pdf",)
    )
    state.filtering = True
    state.frame.filter_query = "no"
    state.wide_preview = True

    # 1. show_help
    state.handle_key("ESC")
    assert state.show_help is False
    assert state.pending_copy_confirm is not None
    assert state.status == "Copied notes.md."

    # 2. pending_copy_confirm
    state.handle_key("ESC")
    assert state.pending_copy_confirm is None
    assert state.status == "Copy cancelled."
    assert state.filtering is True

    # 3. active filtering
    state.handle_key("ESC")
    assert state.filtering is False
    assert state.frame.filter_query == ""
    assert state.wide_preview is True
    assert state.status == "Copy cancelled."

    # Re-apply filter query to verify applied filter clears before wide_preview and status
    state.frame.filter_query = "no"
    state.handle_key("ESC")
    assert state.frame.filter_query == ""
    assert state.wide_preview is True
    assert state.status == "Copy cancelled."

    # 4. wide_preview
    state.handle_key("ESC")
    assert state.wide_preview is False
    assert state.status == "Copy cancelled."

    # 5. non-busy status (even < 3s)
    state.handle_key("ESC")
    assert state.status == ""

    # 6. busy status is NOT cleared by ESC
    state.set_status("Refreshing...", kind="busy")
    state.handle_key("ESC")
    assert state.status == "Refreshing..."
    assert state.status_kind == "busy"


def test_download_summary_status_clock_starts_after_pause(monkeypatch, tmp_path: Path):
    from unittest.mock import patch

    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_vfs import ExportPlan, GeneratedFile

    now = [200.0]
    node = VfsNode(
        id="n1",
        label="n1.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "n1.md", "hi")]),
    )
    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [node])
    state = BrowserState(root=root, output_dir=tmp_path / "dl", _clock=lambda: now[0])
    console = Console(width=100, height=20, force_terminal=True, color_system=None)

    def _fake_input(_prompt: str = "") -> str:
        # Simulate user reading download summary for 20s before pressing Enter.
        assert state.status == ""
        now[0] += 20.0
        return ""

    monkeypatch.setattr("builtins.input", _fake_input)
    monkeypatch.setattr(_cli_browser, "_prompt_output_dir", lambda default_dir: default_dir)
    with patch.object(_cli_browser, "_post_download_actions", return_value=[]):
        _cli_browser._run_download_action(_FakeClient(), state, batch=False, console=console)  # type: ignore[arg-type]

    assert state.status.startswith("Done:")
    assert state.status_kind == "sticky"
    assert state.status_set_at == 220.0
    now[0] = 222.5
    assert state.expire_status(on_keypress=True) is False
    assert state.status.startswith("Done:")
    now[0] = 223.0
    assert state.expire_status(on_keypress=True) is True
    assert state.status == ""


def test_format_dir_preview_and_sync_load_preview():
    from e3_sdk._cli_vfs import format_dir_preview

    empty = VfsNode(id="e", label="Empty", kind="dir", is_dir=True, badge="FORUM", children_loader=lambda: [])
    empty_md = empty.load_preview()
    assert "# Empty" in empty_md
    assert "_FORUM · empty_" in empty_md
    assert "Type: `dir`" not in empty_md

    kids = [
        VfsNode(id="d1", label="Week 1", kind="section", is_dir=True, badge="3 items"),
        VfsNode(id="f1", label="syllabus.pdf", kind="file", is_dir=False, badge="PDF", size=2048),
        VfsNode(id="f2", label="notes.txt", kind="file", is_dir=False),
    ]
    folder = VfsNode(id="m", label="materials", kind="dir", is_dir=True, badge="MATERIALS", children_loader=lambda: kids)
    md = folder.load_preview()
    assert "# materials" in md
    assert "_3 items_" in md
    assert "- **Week 1/** — `3 items`" in md
    assert "- syllabus.pdf — `PDF` · 2.0 KB" in md
    assert "- notes.txt" in md
    assert "Type: `dir`" not in md

    many = [VfsNode(id=f"x{i}", label=f"Item {i}", kind="file") for i in range(65)]
    trunc = format_dir_preview(folder, many, max_items=10)
    assert "Item 9" in trunc
    assert "Item 10" not in trunc
    assert "55 more items (press Enter to browse)" in trunc


def test_auto_preview_children_false_skips_children_loader():
    calls = 0

    def _load():
        nonlocal calls
        calls += 1
        return [VfsNode(id="c1", label="Child 1", kind="file")]

    node = VfsNode(
        id="heavy",
        label="submissions",
        kind="dir",
        is_dir=True,
        badge="TEACHING",
        auto_preview_children=False,
        children_loader=_load,
    )
    assert node.wants_dir_preview() is False
    md = node.load_preview()
    assert calls == 0
    assert "Type: `dir`" in md
    assert "_Press Enter to load contents._" in md


def test_async_dir_preview_debounce_and_shared_cache():
    import threading
    import time

    from e3_sdk import _cli_browser

    calls: dict[str, int] = {}
    calls_lock = threading.Lock()

    def _make_dir(idx: int) -> VfsNode:
        did = f"d{idx}"

        def _load():
            with calls_lock:
                calls[did] = calls.get(did, 0) + 1
            return [VfsNode(id=f"{did}:c1", label=f"Child {idx}", kind="file")]

        return VfsNode(id=did, label=f"Dir {idx}", kind="dir", is_dir=True, badge="DIR", children_loader=_load)

    dirs = [_make_dir(i) for i in range(5)]
    root = VfsNode(id="r", label="Root", kind="dir", is_dir=True, children_loader=lambda: dirs)
    loader = _cli_browser._AsyncVfsLoader(preview_debounce=0.06, preload_debounce=0.5)
    try:
        state = BrowserState(root=root, loader=loader)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)

        # Scroll rapidly through dirs; only final highlighted dir should fetch preview.
        state.handle_key("DOWN")
        state.handle_key("DOWN")
        state.handle_key("DOWN")
        state.handle_key("DOWN")

        deadline = time.monotonic() + 1.5
        preview = ""
        while time.monotonic() < deadline:
            preview = state.current_preview_text()
            if "Child 4" in preview:
                break
            time.sleep(0.01)

        assert "Child 4" in preview
        assert calls.get("d4") == 1
        assert "d1" not in calls and "d2" not in calls and "d3" not in calls

        # Pressing Enter reuses _dir_results with 0 additional children_loader calls.
        state.enter()
        entries = state.current_entries()
        assert [e.label for e in entries] == ["Child 4"]
        assert calls["d4"] == 1

        # Go back and trigger refresh on highlighted dir d4; preview updates.
        state.back()
        state.refresh()
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and calls.get("d4", 0) < 2:
            time.sleep(0.01)
        assert calls["d4"] == 2
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            status, refreshed_text = loader.get_preview_state(dirs[4])
            if status == "ready" and "Child 4" in refreshed_text:
                break
            time.sleep(0.01)
        assert status == "ready"
        assert "Child 4" in refreshed_text
    finally:
        loader.close()


def test_async_dir_preview_dedups_inflight_dir_worker():
    import threading
    import time

    from e3_sdk import _cli_browser

    started = threading.Event()
    release = threading.Event()
    calls = 0

    def _load():
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=2.0)
        return [VfsNode(id="item", label="Loaded Item", kind="file")]

    node = VfsNode(id="slow", label="SlowDir", kind="dir", is_dir=True, children_loader=_load)
    loader = _cli_browser._AsyncVfsLoader(preview_debounce=0.0, preload_debounce=0.5)
    try:
        loader.request_children(node, refresh=False)
        assert started.wait(timeout=1.0)
        # While _dir_worker is in flight, get_preview_state must not queue a duplicate fetch.
        status, _ = loader.get_preview_state(node)
        assert status == "loading"
        release.set()

        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            status, text = loader.get_preview_state(node)
            if status == "ready":
                assert "Loaded Item" in text
                break
            time.sleep(0.01)
        assert status == "ready"
        assert calls == 1
    finally:
        loader.close()


def test_window_preload_multi_requests_cursor_outward_and_dir_radius():
    import threading
    import time

    from e3_sdk import _cli_browser

    batches: list[list[tuple[str, dict[str, Any]]]] = []
    done = threading.Event()

    class _CaptureClient:
        def call_many_safe(self, reqs):
            batches.append(list(reqs))
            done.set()
            return [{"ok": True, "data": {}} for _ in reqs]

    # 1. Directory items use tighter radius (±2) and flatten preload_requests.
    dir_items = [
        VfsNode(
            id=f"dir{i}",
            label=f"Dir {i}",
            kind="dir",
            is_dir=True,
            preload_requests=(
                ("fn_a", {"i": i}),
                ("fn_b", {"i": i}),
            ),
        )
        for i in range(10)
    ]
    dir_root = VfsNode(id="dr", label="dirs", kind="dir", is_dir=True, children_loader=lambda: dir_items)
    loader = _cli_browser._AsyncVfsLoader(client=_CaptureClient(), preview_debounce=0.5, preload_debounce=0.03)
    try:
        state = BrowserState(root=dir_root, loader=loader)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        state.frame.cursor = 5
        state._schedule_window_preload(dir_items)
        assert done.wait(timeout=1.5)
        order = [p["i"] for _, p in batches[0]]
        # Radius 2 outward from 5: 5, 6, 4, 7, 3 (each twice: fn_a, fn_b).
        assert order == [5, 5, 6, 6, 4, 4, 7, 7, 3, 3]
    finally:
        loader.close()

    # 2. Leaf items keep radius (±5) and 12-request cap prioritizes nearest cursor.
    batches.clear()
    done.clear()
    leaf_items = [
        VfsNode(
            id=f"l{i}",
            label=f"Leaf {i}",
            kind="page",
            preload_requests=(("fn_x", {"i": i}), ("fn_y", {"i": i})),
        )
        for i in range(20)
    ]
    leaf_root = VfsNode(id="lr", label="leaves", kind="dir", is_dir=True, children_loader=lambda: leaf_items)
    loader2 = _cli_browser._AsyncVfsLoader(client=_CaptureClient(), preview_debounce=0.5, preload_debounce=0.03)
    try:
        state2 = BrowserState(root=leaf_root, loader=loader2)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state2.is_loading_entries():
            time.sleep(0.01)
        state2.frame.cursor = 10
        state2._schedule_window_preload(leaf_items)
        assert done.wait(timeout=1.5)
        assert len(batches[0]) == 12
        ids_seen = {p["i"] for _, p in batches[0]}
        assert ids_seen == {10, 11, 9, 12, 8, 13}
    finally:
        loader2.close()


def test_vfs_builder_preload_hints_and_course_preview(monkeypatch):
    from e3_sdk import _cli_vfs
    from e3_sdk._cli_vfs import (
        build_announcements_root,
        build_assignments_root,
        build_course_root,
        build_grades_overview_root,
        build_materials_root,
        build_quizzes_root,
        build_roster_root,
        build_teaching_submissions_root,
    )
    from e3_sdk.domains.courses import ParsedCourse

    class _NoCallClient:
        base_url = "https://e3.example"

        def get_site_info(self):
            return {"userid": 1}

        def call(self, *args, **kwargs):
            raise AssertionError(f"unexpected call: {args} {kwargs}")

    client = _NoCallClient()
    mat = build_materials_root(client, 42)  # type: ignore[arg-type]
    assert mat.iter_preload_requests() == [
        ("core_course_get_contents", {"courseid": 42}),
        ("mod_folder_get_folders_by_courses", {"courseids": [42]}),
    ]
    ann_c = build_announcements_root(client, course_id=42)  # type: ignore[arg-type]
    assert ann_c.iter_preload_requests() == [
        ("mod_forum_get_forums_by_courses", {"courseids": [42]}),
    ]
    ann_all = build_announcements_root(client, course_id=None)  # type: ignore[arg-type]
    assert ann_all.iter_preload_requests() == []

    assign = build_assignments_root(client, 42)  # type: ignore[arg-type]
    assert assign.iter_preload_requests() == [
        ("mod_assign_get_assignments", {"courseids": [42]}),
    ]
    quiz = build_quizzes_root(client, 42)  # type: ignore[arg-type]
    assert quiz.iter_preload_requests() == [
        ("mod_quiz_get_quizzes_by_courses", {"courseids": [42]}),
    ]
    grades_ov = build_grades_overview_root(client)  # type: ignore[arg-type]
    assert grades_ov.iter_preload_requests() == [
        ("gradereport_overview_get_course_grades", {}),
    ]
    roster = build_roster_root(client, 42)  # type: ignore[arg-type]
    assert roster.iter_preload_requests() == [
        ("core_enrol_get_enrolled_users", {"courseid": 42}),
        ("core_grades_get_gradable_users", {"courseid": 42, "groupid": 0, "onlyactive": False}),
    ]

    sub_heavy = build_teaching_submissions_root(client, 42, 7, fetch_statuses=True)  # type: ignore[arg-type]
    assert sub_heavy.auto_preview_children is False
    sub_light = build_teaching_submissions_root(client, 42, 7, fetch_statuses=False)  # type: ignore[arg-type]
    assert sub_light.auto_preview_children is True

    monkeypatch.setattr(
        _cli_vfs,
        "get_assignment_teaching_bundle",
        lambda _c, _cid, _aid, *, fetch_statuses=False: {
            "participants": [
                {
                    "id": 10,
                    "student_id": "1140002",
                    "display_name": "Bob",
                    "submitted": True,
                    "is_graded": True,
                    "grade": 88,
                }
            ]
        },
    )
    light_children = sub_light.load_children()
    assert len(light_children) == 1
    light_preview = light_children[0].load_preview()
    assert "Graded: yes" in light_preview
    assert "Submission files, online text, and feedback were not fetched." in light_preview

    course = ParsedCourse(
        id=42,
        shortname="CS101",
        fullname="Intro to CS",
        term="1141",
        code="CS101",
        title_zh="計算機概論",
        title_en="Intro to CS",
        display_title="計算機概論",
        category="CS",
        is_test_zone=False,
        is_ict=False,
        archive_path="1141/CS101",
    )
    course_node = build_course_root(client, course, overview_include=())  # type: ignore[arg-type]
    assert course_node.preview_delegate is not None
    assert course_node.preview_delegate.id == "c:42:overview"
    assert course_node.wants_dir_preview() is True
    md = course_node.load_preview()
    assert "計算機概論" in md
    assert "empty" in md.lower()
    monkeypatch.setattr(_cli_vfs, "get_user_course_roles", lambda _c, _cid: ["student"])
    children = course_node.load_children()
    assert [c.label for c in children] == [
        "overview",
        "materials",
        "announcements",
        "assignments",
        "quizzes",
        "grades",
        "course.json",
    ]
    assert children[0].downloadable is False


def test_format_preview_list_row_truncation_and_right_align():
    import re
    from rich.console import Console

    from e3_sdk import _cli_browser

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=100, height=20, force_terminal=True, color_system=None)
    # 2026-12-25 12:00 Asia/Taipei
    ts = 1798171200
    node = VfsNode(
        id="d1",
        label="A very long announcement title that definitely exceeds the narrow preview pane width",
        kind="discussion",
        badge="Prof. Lin",
        size=4096,
        timestamp=ts,
    )
    row = _cli_browser._format_preview_list_row(node, prefix="", width=52, console=console)
    plain = ansi_re.sub("", row)
    assert "…" in plain
    assert plain.endswith("Prof. Lin 12-25")
    assert _cli_browser._display_width(plain) == 52
    assert "\n" not in plain

    # Even very narrow width with tree prefix must never overflow.
    narrow = _cli_browser._format_preview_list_row(node, prefix="├─ ", width=12, console=console)
    narrow_plain = ansi_re.sub("", narrow)
    assert _cli_browser._display_width(narrow_plain) <= 12


def test_render_dir_preview_lines_header_shallow_tree_and_no_lazy_load():
    import re
    from collections import OrderedDict
    from rich.console import Console

    from e3_sdk import _cli_browser

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=100, height=24, force_terminal=True, color_system=None)

    lazy_calls = 0

    def _lazy_load():
        nonlocal lazy_calls
        lazy_calls += 1
        return [VfsNode(id="never", label="ShouldNotLoad", kind="file")]

    lazy_dir = VfsNode(
        id="lazy",
        label="LazyCourse",
        kind="course",
        is_dir=True,
        badge="1141",
        children_loader=_lazy_load,
    )
    sec_kids = [
        VfsNode(id=f"f{i}", label=f"lecture_{i}.pdf", kind="file", badge="PDF", size=1024 * (i + 1))
        for i in range(7)
    ]
    in_mem_dir = VfsNode(
        id="sec1",
        label="Week 1",
        kind="section",
        is_dir=True,
        badge="7 items",
        children_loader=lambda: sec_kids,
        expand_in_tree=True,
    )
    parent = VfsNode(
        id="mat",
        label="materials",
        kind="dir",
        is_dir=True,
        meta={"dir_preview_header": "Line 1\n\nLine 2\n\nLine 3\n\nLine 4\n\nLine 5\n\nLine 6"},
    )
    lines = _cli_browser._render_dir_preview_lines(
        parent,
        [in_mem_dir, lazy_dir],
        50,
        console,
        OrderedDict(),
    )
    plain_lines = [ansi_re.sub("", ln) for ln in lines]

    # Header is capped at 4 lines (3 content + ellipsis) followed by divider.
    div_idx = next(i for i, ln in enumerate(plain_lines) if ln.startswith("─"))
    assert div_idx == 4
    assert plain_lines[div_idx - 1].strip() == "…"

    # Single expandable in-memory section expands all 7 items (scrollable).
    body = plain_lines[div_idx + 1 :]
    assert any("Week 1" in ln for ln in body)
    assert sum(1 for ln in body if "lecture_" in ln) == 7
    assert any("├─ " in ln and "lecture_0.pdf" in ln for ln in body)
    assert any("└─ " in ln and "lecture_6.pdf" in ln for ln in body)
    assert not any("more" in ln for ln in body)

    # Lazy non-cached dir MUST NOT invoke children_loader.
    assert any("LazyCourse" in ln for ln in body)
    assert not any("ShouldNotLoad" in ln for ln in body)
    assert lazy_calls == 0


def test_allocate_tree_quotas_and_weighted_multi_dir_preview():
    import re
    from collections import OrderedDict
    from rich.console import Console

    from e3_sdk import _cli_browser

    # Single expandable directory expands completely even when larger than budget.
    assert _cli_browser._allocate_tree_quotas([25], budget=6) == [25]
    assert _cli_browser._allocate_tree_quotas([], budget=10) == []

    # Fits completely within budget -> no truncation.
    assert _cli_browser._allocate_tree_quotas([4, 3, 2], budget=20) == [4, 3, 2]

    # Exceeds budget -> weighted allocation fills budget exactly, floor 3, no +1 more.
    counts = [30, 10, 5]
    alloc = _cli_browser._allocate_tree_quotas(counts, budget=19, min_per_dir=3)
    used = sum(_cli_browser._tree_rows_used(a, n) for a, n in zip(alloc, counts))
    assert used == 19
    assert alloc[0] > alloc[1] >= alloc[2] >= 3
    for a, n in zip(alloc, counts):
        assert a != n - 1

    # Very tight budget still respects min_per_dir=3 floor (or total when < 3).
    tight = _cli_browser._allocate_tree_quotas([10, 10, 2], budget=4, min_per_dir=3)
    assert tight == [3, 3, 2]

    # Integration with _render_dir_preview_lines(max_rows=20) across 3 dirs (3 dir rows + 17 budget).
    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=100, height=24, force_terminal=True, color_system=None)

    def _mk_dir(did: str, n: int) -> VfsNode:
        kids = [VfsNode(id=f"{did}:{i}", label=f"{did}_f{i}.pdf", kind="file") for i in range(n)]
        return VfsNode(
            id=did,
            label=did,
            kind="section",
            is_dir=True,
            children_loader=lambda _k=kids: list(_k),
            expand_in_tree=True,
        )

    parent = VfsNode(id="mat", label="materials", kind="dir", is_dir=True)
    dirs = [_mk_dir("big", 20), _mk_dir("mid", 8), _mk_dir("small", 4)]
    lines = _cli_browser._render_dir_preview_lines(
        parent, dirs, 50, console, OrderedDict(), max_rows=20
    )
    plain = [ansi_re.sub("", ln) for ln in lines]
    assert len(plain) == 20
    big_n = sum(1 for ln in plain if "big_f" in ln)
    mid_n = sum(1 for ln in plain if "mid_f" in ln)
    small_n = sum(1 for ln in plain if "small_f" in ln)
    assert big_n > mid_n >= small_n >= 3
    assert big_n != 19 and mid_n != 7 and small_n != 3


def test_build_frame_rows_dir_preview_and_raw_toggle():
    import re
    from rich.console import Console

    from e3_sdk import _cli_browser

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=100, height=20, force_terminal=True, color_system=None)

    ts = 1798171200  # 2026-12-25
    posts = [
        VfsNode(
            id="p1",
            label="Very important announcement regarding the final exam schedule and room assignments",
            kind="discussion",
            badge="TA Wu",
            timestamp=ts,
        ),
        VfsNode(
            id="p2",
            label="Homework 3 deadline extended",
            kind="discussion",
            badge="Prof. Lin",
            timestamp=ts,
        ),
    ]
    ann_dir = VfsNode(
        id="ann",
        label="announcements",
        kind="dir",
        is_dir=True,
        badge="FORUM",
        children_loader=lambda: posts,
    )
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [ann_dir])
    state = BrowserState(root=root, loader=None)
    # Sync load root & ann_dir children cache.
    state.current_entries()
    ann_dir.load_children()

    rows = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    frame_plain = ansi_re.sub("", "\n".join(rows))
    assert "[2 items]" in frame_plain
    assert "announcements/" in frame_plain
    assert "TA Wu 12-25" in frame_plain
    assert "Prof. Lin 12-25" in frame_plain
    assert "✦" not in frame_plain

    # Toggling raw mode switches back to raw Markdown format_dir_preview text.
    state.raw_preview = True
    raw_rows = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    raw_plain = ansi_re.sub("", "\n".join(raw_rows))
    assert "[RAW]" in raw_plain
    assert "# announcements" in raw_plain


def test_materials_section_preview_and_nested_folder_tree_export(tmp_path: Path):
    from e3_sdk._cli_vfs import collect_export_plan
    from e3_sdk.domains.materials import CourseMaterials, MaterialFile, MaterialItem

    def _mf(name: str, filepath: str, size: int) -> MaterialFile:
        return MaterialFile(
            key=f"{filepath}{name}",
            filename=name,
            filepath=filepath,
            url=f"https://e3.example/files{filepath}{name}",
            size=size,
            timemodified=1798171200,
            server_mimetype="application/pdf" if name.endswith(".pdf") else "text/plain",
            ext=".pdf" if name.endswith(".pdf") else ".txt",
            kind="pdf" if name.endswith(".pdf") else "text",
            is_video=False,
            is_intro_file=False,
        )

    folder_item = MaterialItem(
        cmid=201,
        instance=1,
        modname="folder",
        kind="folder",
        title="Lab Pack",
        section_id=1,
        section_name="Week 1",
        visible=True,
        description="<p>Read instructions carefully.</p>",
        afterlink="",
        url="https://e3.example/mod/folder/view.php?id=201",
        href="https://e3.example/mod/folder/view.php?id=201",
        files=[
            _mf("ch1.pdf", "/week1/slides/", 1024),
            _mf("hw.pdf", "/week1/", 2048),
            _mf("readme.txt", "/", 128),
        ],
        intro_files=[],
        dates={},
        raw_dates=[],
        timemodified=1798171200,
    )
    mats = CourseMaterials(
        course_id=42,
        sections=[{"id": 1, "name": "Week 1", "section": 1}],
        items=[folder_item],
        folders=[folder_item],
        resources=[],
        urls=[],
        pages=[],
        labels=[],
        supervideo_items=[],
    )
    client = _FakeClient()
    mat_root = build_materials_root(client, 42, materials=mats)
    sections = mat_root.load_children()
    assert len(sections) == 1
    sec = sections[0]
    assert sec.wants_dir_preview() is True
    assert sec.expand_in_tree is True

    sec_items = sec.load_children()
    assert len(sec_items) == 1
    folder_node = sec_items[0]
    assert folder_node.wants_dir_preview() is True
    assert folder_node.expand_in_tree is True
    assert "Read instructions carefully." in str(folder_node.meta.get("dir_preview_header"))

    # Nested filepath subdirectories are restored as real subdir VfsNodes.
    top_children = folder_node.load_children()
    assert [c.label for c in top_children] == ["week1", "readme.txt"]
    week1 = top_children[0]
    assert week1.is_dir is True
    assert week1.kind == "subdir"
    assert week1.expand_in_tree is True

    week1_children = week1.load_children()
    assert [c.label for c in week1_children] == ["slides", "hw.pdf"]
    slides = week1_children[0]
    assert slides.is_dir is True
    assert [c.label for c in slides.load_children()] == ["ch1.pdf"]

    # Exporting nested subdir or individual file must NOT double-nest paths.
    plan_week1 = collect_export_plan([week1], tmp_path / "out_sub")
    rel_week1 = sorted(str(t.dest_path.relative_to(tmp_path / "out_sub")) for t in plan_week1.downloads)
    assert rel_week1 == ["week1/hw.pdf", "week1/slides/ch1.pdf"]

    plan_folder = collect_export_plan([folder_node], tmp_path / "out_all")
    rel_folder = sorted(str(t.dest_path.relative_to(tmp_path / "out_all")) for t in plan_folder.downloads)
    assert rel_folder == [
        "201_Lab Pack/readme.txt",
        "201_Lab Pack/week1/hw.pdf",
        "201_Lab Pack/week1/slides/ch1.pdf",
    ]


def test_flat_index_cached_children_do_not_expand_in_parent_preview():
    import re
    from collections import OrderedDict
    from rich.console import Console

    from e3_sdk import _cli_browser

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=100, height=24, force_terminal=True, color_system=None)

    course = VfsNode(
        id="course:1",
        label="CS101",
        kind="course",
        is_dir=True,
        badge="1141",
        expand_in_tree=False,
        children_loader=lambda: [
            VfsNode(id="c:1:materials", label="materials", kind="dir", is_dir=True),
            VfsNode(id="c:1:grades", label="grades", kind="dir", is_dir=True),
        ],
    )
    # Populate _children_cache as if user visited the course earlier.
    assert [c.label for c in course.load_children()] == ["materials", "grades"]

    courses_root = VfsNode(id="courses", label="courses", kind="dir", is_dir=True, badge="COURSES")
    lines = _cli_browser._render_dir_preview_lines(
        courses_root, [course], 60, console, OrderedDict(), max_rows=20
    )
    plain = [ansi_re.sub("", ln) for ln in lines]
    assert len(plain) == 1
    assert "CS101" in plain[0]
    assert not any("materials" in ln or "grades" in ln for ln in plain)


def test_assignment_node_feedback_dict_files_and_rules():
    from e3_sdk._cli_vfs import _assignment_node

    assign = {
        "id": 51352,
        "name": "Final - graded answer sheets",
        "duedate": 0,
        "state": "graded",
        "is_late": False,
        "is_grade_only": False,
        "submissiondrafts": True,
        "grading_status": "readyforreview",
        "marking_workflow": True,
        "allowed_filetypes": ["c", "cpp"],
        "rules": {
            "file_enabled": True,
            "text_enabled": False,
            "max_files": 3,
            "max_bytes": 10240,
            "allowed_filetypes": ["c", "cpp"],
            "word_limit": None,
        },
        "intro": "",
        "intro_attachments": [],
        "submitted_files": [],
        "editpdf_files": [],
        "feedback_files": [
            {
                "filename": "05-4.pdf",
                "fileurl": "https://e3.example/05-4.pdf",
                "filesize": 1303360,
                "mimetype": "application/pdf",
            }
        ],
        "feedback": {
            "grade": {"id": 1444295, "grade": None},
            "grade_for_display": None,
            "graded_date": 1798616401,
            "comments": "<p>Good job</p>",
            "files": [{"filename": "05-4.pdf", "fileurl": "https://e3.example/05-4.pdf", "filesize": 1303360}],
            "editpdf_files": [],
        },
    }
    node = _assignment_node(_FakeClient(), 25287, assign)
    md = node.load_preview()
    assert "{'grade'" not in md
    assert "Good job" in md
    assert "05-4.pdf" in md
    assert "## Feedback Files" in md
    assert "readyforreview" in md
    assert ".c, .cpp" in md
    assert "max 3 files" in md
    assert "drafts confirmation required" in md

    children = node.load_children()
    assert [c.label for c in children] == ["05-4.pdf"]
    assert children[0].badge == "FEEDBACK"


def test_quiz_attempt_markdown_and_course_json_card(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console
    from e3_sdk import _cli_browser
    from e3_sdk._cli_vfs import build_course_root
    from e3_sdk.domains.courses import parse_course

    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((90, 22))
    )
    console = Console(width=90, height=22, force_terminal=True, color_system="truecolor")

    attempt_node = VfsNode(
        id="att:1",
        label="Attempt #1",
        kind="attempt",
        rel_path="attempt_1.json",
        preview_loader=lambda: "# Quiz — Attempt #1\n\n- State: `finished`\n",
    )
    assert _cli_browser._should_render_markdown(attempt_node, attempt_node.load_preview()) is True

    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [attempt_node])
    state = BrowserState(root=root)
    att_text = _grid_text(_apply_ansi_to_grid(_cli_browser._render_frame(state, console), 90, 22))
    assert "[json]" not in att_text
    assert "Attempt #1" in att_text

    # course.json built by build_course_root renders formatted [CARD] by default, raw JSON with 'm'
    class _CourseClient(_FakeClient):
        def get_site_info(self):
            return {"userid": 7}

        def call(self, wsfunction, params=None):
            if wsfunction == "core_user_get_course_user_profiles":
                return [{"roles": [{"shortname": "student"}]}]
            return super().call(wsfunction, params)

    course = parse_course({"id": 25287, "shortname": "1151.515509", "fullname": "1151.515509.計算機網路概論 Intro. to Computer Networks"})
    c_root = build_course_root(_CourseClient(), course)
    meta_node = next(n for n in c_root.load_children() if n.label == "course.json")
    assert callable(meta_node.meta.get("formatted_preview"))

    state_meta = BrowserState(root=VfsNode(id="rm", label="rm", kind="dir", is_dir=True, children_loader=lambda: [meta_node]))
    card_text = _grid_text(_apply_ansi_to_grid(_cli_browser._render_frame(state_meta, console), 90, 22))
    assert "[CARD]" in card_text
    assert "25287" in card_text
    assert "student" in card_text

    state_meta.handle_key("m")
    raw_text = _grid_text(_apply_ansi_to_grid(_cli_browser._render_frame(state_meta, console), 90, 22))
    assert "[RAW]" in raw_text
    assert '"id": 25287' in raw_text


def test_loading_preview_and_json_fallback_do_not_run_json_syntax_highlighter(monkeypatch):
    pytest.importorskip("rich")
    import os
    from rich.console import Console
    from e3_sdk import _cli_browser

    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((90, 22))
    )
    console = Console(width=90, height=22, force_terminal=True, color_system="truecolor")

    class _LoadingLoader:
        def get_children_state(self, node):
            return ("ready", node.load_children(), None)

        def get_preview_state(self, node):
            if node.id == "meta:loading":
                return ("loading", "")
            return ("ready", node.load_preview())

        def get_preview_payload(self, node):
            return None

        def get_preview_dir_children(self, node):
            return None

        def has_active_loads(self):
            return True

    meta_loading = VfsNode(
        id="meta:loading",
        label="course.json",
        kind="meta",
        rel_path="course.json",
        preview_loader=lambda: '{"id": 1}',
        meta={"formatted_preview": lambda: "# Should not render while loading\n"},
    )
    remote_json_fallback = VfsNode(
        id="file:json_fallback",
        label="config.json",
        kind="file",
        rel_path="config.json",
        preview_loader=lambda: "# config.json\n\n- Size: 50 MB\n\nPress `d` to download.",
    )
    root = VfsNode(
        id="r",
        label="root",
        kind="dir",
        is_dir=True,
        children_loader=lambda: [meta_loading, remote_json_fallback],
    )
    state = BrowserState(root=root, loader=_LoadingLoader())

    # 1. While course.json is loading: no [json], no [CARD], shows (loading...) and Loading preview...
    loading_text = _grid_text(_apply_ansi_to_grid(_cli_browser._render_frame(state, console), 90, 22))
    assert "(loading...)" in loading_text
    assert "Loading preview..." in loading_text
    assert "[json]" not in loading_text
    assert "[CARD]" not in loading_text
    assert "Should not render while loading" not in loading_text

    # 2. Remote .json file with Markdown fallback (payload=None) renders as Markdown, not JSON syntax
    state.handle_key("DOWN")
    assert _cli_browser._should_render_markdown(remote_json_fallback, remote_json_fallback.load_preview()) is True
    fallback_text = _grid_text(_apply_ansi_to_grid(_cli_browser._render_frame(state, console), 90, 22))
    assert "[json]" not in fallback_text
    assert "Size: 50 MB" in fallback_text


def test_request_preview_refresh_clears_dir_inflight():
    import threading
    import time

    from e3_sdk._cli_browser import _AsyncVfsLoader

    entered = threading.Event()
    release = threading.Event()
    call_count = 0
    count_lock = threading.Lock()

    def _load_children() -> list[VfsNode]:
        nonlocal call_count
        with count_lock:
            call_count += 1
            n = call_count
        if n == 1:
            entered.set()
            release.wait(timeout=2.0)
        return [VfsNode(id=f"child:{n}", label=f"item-{n}", kind="file")]

    dir_node = VfsNode(
        id="dir:race",
        label="race-dir",
        kind="dir",
        is_dir=True,
        children_loader=_load_children,
    )
    loader = _AsyncVfsLoader(preview_debounce=0.0, preload_debounce=0.0)
    try:
        status, _, _ = loader.get_children_state(dir_node)
        assert status == "loading"
        assert entered.wait(timeout=2.0)
        assert dir_node.id in loader._dir_inflight

        # Refreshing directory preview while dir load is inflight must not strand _dir_inflight.
        loader.request_preview(dir_node, refresh=True)
        assert dir_node.id not in loader._dir_inflight

        release.set()

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            st, entries, _ = loader.get_children_state(dir_node)
            if st == "ready" and entries and dir_node.id not in loader._dir_inflight:
                break
            time.sleep(0.02)

        st, entries, err = loader.get_children_state(dir_node)
        assert err is None
        assert dir_node.id not in loader._dir_inflight
        assert st == "ready"
        assert entries
    finally:
        release.set()
        loader.close()


def test_async_refresh_preserves_cursor_scroll_and_page_and_tracks_reorder():
    import threading
    import time

    from rich.console import Console

    from e3_sdk import _cli_browser

    release = threading.Event()
    started = threading.Event()
    phase = 0

    def _make_item(nid: str, label: str) -> VfsNode:
        return VfsNode(
            id=nid,
            label=label,
            kind="file",
            preview_loader=lambda: "\n".join(f"line {i}" for i in range(60)),
        )

    items_v1 = [_make_item(f"i{i}", f"Item {i}") for i in range(5)]
    items_v2 = [_make_item("new0", "New 0"), *items_v1]
    items_v3 = [n for n in items_v2 if n.id != "i3"]

    def _load_dir() -> list[VfsNode]:
        nonlocal phase
        phase += 1
        if phase == 1:
            return items_v1
        started.set()
        release.wait(timeout=2.0)
        return items_v2 if phase == 2 else items_v3

    root = VfsNode(id="root", label="root", kind="dir", is_dir=True, children_loader=_load_dir)
    console = Console(width=100, height=16, force_terminal=True, color_system=None)
    loader = _cli_browser._AsyncVfsLoader(preview_debounce=0.0, preload_debounce=0.0)
    try:
        state = BrowserState(root=root, loader=loader)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        state.move(3)
        state.frame.scroll = 2
        state.preview_scroll = 12
        state.pdf_page = 3
        assert state.highlighted is not None and state.highlighted.id == "i3"

        # 1. Refresh while same item survives (shifted down by new0).
        state.refresh()
        assert started.wait(timeout=1.0)
        # Render during loading must NOT reset cursor, scroll, preview_scroll, or pdf_page.
        _cli_browser._render_frame(state, console, size=(100, 16))
        assert state.frame.cursor == 3
        assert state.frame.scroll == 2
        assert state.preview_scroll == 12
        assert state.pdf_page == 3

        release.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        assert state.highlighted is not None and state.highlighted.id == "i3"
        assert state.frame.cursor == 4
        assert state.preview_scroll == 12
        assert state.pdf_page == 3

        # 2. Refresh when highlighted item disappears -> clamp near old index & reset preview/page.
        started.clear()
        release.clear()
        state.refresh()
        assert started.wait(timeout=1.0)
        release.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        assert state.frame.cursor == 4
        assert state.highlighted is not None and state.highlighted.id == "i4"
        assert state.preview_scroll == 0
        assert state.pdf_page == 1
    finally:
        release.set()
        loader.close()


def test_filter_keeps_anchor_on_typing_backspace_and_esc():
    items = [
        VfsNode(id=f"n{i}", label=lbl, kind="file", preview_loader=lambda: "line\n" * 30)
        for i, lbl in enumerate(["Alpha", "Beta", "Gamma", "HW1", "HW2", "HW3", "Omega"])
    ]
    root = VfsNode(id="root", label="root", kind="dir", is_dir=True, children_loader=lambda: items)
    state = BrowserState(root=root)
    state.move(5)
    state.preview_scroll = 9
    state.pdf_page = 2
    assert state.highlighted is not None and state.highlighted.id == "n5"

    # Typing a matching filter keeps anchor and preview state.
    state.handle_key("/")
    state.handle_key("h")
    state.handle_key("w")
    assert [n.id for n in state.current_entries()] == ["n3", "n4", "n5"]
    assert state.highlighted is not None and state.highlighted.id == "n5"
    assert state.frame.cursor == 2
    assert state.preview_scroll == 9
    assert state.pdf_page == 2

    # Pressing ESC clears filter while staying anchored on n5 in full list.
    state.handle_key("ESC")
    assert state.frame.filter_query == ""
    assert state.highlighted is not None and state.highlighted.id == "n5"
    assert state.frame.cursor == 5
    assert state.preview_scroll == 9
    assert state.pdf_page == 2

    # Filtering to 0 matches then ESC restores pre-filter item (n5).
    state.handle_key("/")
    state.handle_key("z")
    state.handle_key("z")
    assert state.current_entries() == []
    assert state.preview_scroll == 0
    assert state.pdf_page == 1
    state.handle_key("ESC")
    assert state.highlighted is not None and state.highlighted.id == "n5"
    assert state.frame.cursor == 5

    # Filtering to another match, then BACKSPACE keeps anchored on the new match.
    state.handle_key("/")
    for ch in "bet":
        state.handle_key(ch)
    assert state.highlighted is not None and state.highlighted.id == "n1"
    assert state.preview_scroll == 0
    state.preview_scroll = 4
    state.handle_key("BACKSPACE")
    state.handle_key("BACKSPACE")
    assert state.highlighted is not None and state.highlighted.id == "n1"
    assert state.preview_scroll == 4
    state.handle_key("ESC")
    assert state.highlighted is not None and state.highlighted.id == "n1"
    assert state.frame.cursor == 1


def test_directory_history_and_filter_dropped_on_navigation():
    import time

    from e3_sdk import _cli_browser

    sub_items = [VfsNode(id=f"s{i}", label=f"Sub {i}", kind="file") for i in range(6)]
    sub_dir = VfsNode(
        id="sub", label="TargetDir", kind="dir", is_dir=True, children_loader=lambda: sub_items
    )
    other_dir = VfsNode(
        id="other", label="OtherDir", kind="dir", is_dir=True, children_loader=lambda: []
    )
    parent_items = [
        VfsNode(id="p0", label="Intro", kind="file"),
        VfsNode(id="p1", label="Notes", kind="file"),
        sub_dir,
        other_dir,
    ]
    root = VfsNode(
        id="root", label="root", kind="dir", is_dir=True, children_loader=lambda: parent_items
    )

    # Sync check: enter from filtered parent drops filter; back + re-enter restores cursor/scroll.
    state = BrowserState(root=root)
    state.handle_key("/")
    for ch in "tar":
        state.handle_key(ch)
    state.handle_key("ENTER")  # finish filtering
    assert state.highlighted is sub_dir
    state.handle_key("ENTER")  # enter sub_dir
    assert state.current_node is sub_dir
    assert state.frame.filter_query == ""

    state.move(4)
    state.frame.scroll = 2
    assert state.highlighted is not None and state.highlighted.id == "s4"

    state.back()
    assert state.current_node is root
    assert state.frame.filter_query == ""
    assert state.highlighted is sub_dir
    assert state.frame.cursor == 2

    state.enter()
    assert state.current_node is sub_dir
    assert state.highlighted is not None and state.highlighted.id == "s4"
    assert state.frame.cursor == 4
    assert state.frame.scroll == 2

    # Async re-enter restores saved cursor memory even after async load completes.
    loader = _cli_browser._AsyncVfsLoader(preview_debounce=0.0, preload_debounce=0.0)
    try:
        astate = BrowserState(root=root, loader=loader)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and astate.is_loading_entries():
            time.sleep(0.01)
        astate.move(2)
        astate.enter()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and astate.is_loading_entries():
            time.sleep(0.01)
        astate.move(3)
        astate.frame.scroll = 1
        astate.back()
        astate._entries_cache.pop(sub_dir.id, None)
        astate.enter()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and astate.is_loading_entries():
            time.sleep(0.01)
        assert astate.highlighted is not None and astate.highlighted.id == "s3"
        assert astate.frame.cursor == 3
        assert astate.frame.scroll == 1
    finally:
        loader.close()


def test_swr_entries_prepend_keeps_cursor_anchored():
    import time

    from e3_sdk import _cli_browser

    v1 = [VfsNode(id=f"a{i}", label=f"A{i}", kind="file") for i in range(4)]
    v2 = [VfsNode(id="new", label="New", kind="file"), *v1]
    holder = [v1]
    root = VfsNode(id="swr_root", label="root", kind="dir", is_dir=True, children_loader=lambda: holder[0])

    loader = _cli_browser._AsyncVfsLoader(preview_debounce=0.0, preload_debounce=0.0)
    try:
        state = BrowserState(root=root, loader=loader)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        state.move(2)
        assert state.highlighted is not None and state.highlighted.id == "a2"

        # Simulate background SWR replacing _dir_results with a prepended entry.
        with loader._lock:
            loader._dir_results[root.id] = v2
        entries = state.raw_entries()
        assert [n.id for n in entries] == ["new", "a0", "a1", "a2", "a3"]
        assert state.highlighted is not None and state.highlighted.id == "a2"
        assert state.frame.cursor == 3
    finally:
        loader.close()


def test_format_list_row_conditional_checkbox():
    from e3_sdk import _cli_browser

    dl_node = VfsNode(
        id="f_dl",
        label="Lecture01_Introduction_to_Systems_Programming.pdf",
        kind="file",
        downloadable=True,
    )
    nondl_node = VfsNode(
        id="f_nodl",
        label="ExternalVideoModule",
        kind="file",
        downloadable=False,
    )

    chk_hidden_dl, name_hidden_dl, _ = _cli_browser._format_list_row(
        dl_node, is_sel=False, inner_width=28, show_checkbox=False
    )
    chk_shown_dl, name_shown_dl, _ = _cli_browser._format_list_row(
        dl_node, is_sel=False, inner_width=28, show_checkbox=True
    )
    assert chk_hidden_dl == ""
    assert chk_shown_dl == "[ ]"
    # Hiding the 3-cell mark + 1-cell gap reclaims 4 display cells for the label.
    assert _cli_browser._display_width(name_hidden_dl) == _cli_browser._display_width(name_shown_dl) + 4

    chk_hidden_nodl, _, _ = _cli_browser._format_list_row(
        nondl_node, is_sel=False, inner_width=28, show_checkbox=False
    )
    chk_shown_nodl, _, _ = _cli_browser._format_list_row(
        nondl_node, is_sel=False, inner_width=28, show_checkbox=True
    )
    assert chk_hidden_nodl == ""
    assert chk_shown_nodl == " · "

    # Defensive invariant: a selected item always shows [x].
    chk_sel, _, _ = _cli_browser._format_list_row(
        dl_node, is_sel=True, inner_width=28, show_checkbox=False
    )
    assert chk_sel == "[x]"


def test_build_frame_rows_hides_checkboxes_when_none_selected():
    import re
    from rich.console import Console

    from e3_sdk import _cli_browser

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=100, height=20, force_terminal=True, color_system=None)

    f1 = VfsNode(id="f1", label="Alpha.pdf", kind="file", downloadable=True)
    f2 = VfsNode(id="f2", label="BetaDir", kind="dir", is_dir=True, downloadable=True)
    f3 = VfsNode(id="f3", label="Locked.mp4", kind="file", downloadable=False)
    other = VfsNode(id="other", label="OtherFolderItem.pdf", kind="file", downloadable=True)
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [f1, f2, f3])
    state = BrowserState(root=root, loader=None)
    state.current_entries()

    # When nothing is selected: no [ ] / [x] / ·, no prefix icons, '▎' cursor bar at col 3
    # on active row only, text at col 4, and trailing '/' on directories.
    rows = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    body_rows = rows[4:7]
    for idx, (node, row) in enumerate(zip((f1, f2, f3), body_rows, strict=True)):
        plain = ansi_re.sub("", row)
        assert "[ ]" not in plain
        assert "[x]" not in plain
        assert " · " not in plain
        row_num = 5 + idx
        if idx == 0:
            assert f"\x1b[{row_num};3H▎" in plain
        else:
            assert "▎" not in plain
        expected_name = f"{node.label}/" if node.is_dir else node.label
        assert f"\x1b[{row_num};4H{expected_name}" in plain

    # Active row uses left cursor indicator rather than reverse-video ANSI styling.
    color_console = Console(width=100, height=20, force_terminal=True, color_system="truecolor")
    color_rows = _cli_browser._build_frame_rows(state, color_console, size=(100, 20)).rows
    assert "▎" in ansi_re.sub("", color_rows[4])
    assert "\x1b[7" not in color_rows[4]
    assert ";7m" not in color_rows[4]

    # Selecting an item in the current folder shows [x] / [ ] / · at col 4.
    state.selected[f1.id] = f1
    sel_rows = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    assert "\x1b[5;4H[x] Alpha.pdf" in ansi_re.sub("", sel_rows[4])
    assert "\x1b[6;4H[ ] BetaDir/" in ansi_re.sub("", sel_rows[5])
    assert "\x1b[7;4H ·  Locked.mp4" in ansi_re.sub("", sel_rows[6])

    # Cross-folder / filtered-out selection keeps checkboxes visible globally.
    state.selected.clear()
    state.selected[other.id] = other
    cross_rows = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    assert "[ ]" in ansi_re.sub("", cross_rows[4])
    assert "[ ]" in ansi_re.sub("", cross_rows[5])
    assert " · " in ansi_re.sub("", cross_rows[6])

    state.frame.filter_query = "Beta"
    filtered_rows = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    assert "[ ]" in ansi_re.sub("", filtered_rows[4])
    assert "BetaDir/" in ansi_re.sub("", filtered_rows[4])


def test_list_and_preview_rows_omit_icons_and_suffix_dirs():
    import re
    from rich.console import Console

    from e3_sdk import _cli_browser

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=60, height=12, force_terminal=True, color_system=None)

    long_dir = VfsNode(
        id="d_long",
        label="Week 01 - Very Long Lecture Materials Folder Name",
        kind="section",
        is_dir=True,
    )
    slashed_dir = VfsNode(id="d_slash", label="notes/", kind="subdir", is_dir=True)
    url_node = VfsNode(id="u1", label="Course Syllabus", kind="url", badge="URL")
    sv_node = VfsNode(id="sv1", label="Lecture Recording", kind="supervideo", badge="VIDEO")

    _, long_name, _ = _cli_browser._format_list_row(
        long_dir, is_sel=False, inner_width=24, show_checkbox=False
    )
    assert long_name.endswith("/")
    assert not long_name.startswith("▸")
    assert _cli_browser._display_width(long_name) <= 24

    _, slashed_name, _ = _cli_browser._format_list_row(
        slashed_dir, is_sel=False, inner_width=24, show_checkbox=False
    )
    assert slashed_name == "notes/"

    _, url_name, _ = _cli_browser._format_list_row(
        url_node, is_sel=False, inner_width=40, show_checkbox=False
    )
    _, sv_name, _ = _cli_browser._format_list_row(
        sv_node, is_sel=False, inner_width=40, show_checkbox=False
    )
    assert url_name == "Course Syllabus"
    assert sv_name == "Lecture Recording"

    preview_dir = ansi_re.sub(
        "",
        _cli_browser._format_preview_list_row(long_dir, prefix="", width=24, console=console),
    )
    assert preview_dir.endswith("/")
    assert "▸" not in preview_dir

    preview_url = ansi_re.sub(
        "",
        _cli_browser._format_preview_list_row(url_node, prefix="", width=30, console=console),
    )
    assert preview_url.startswith("Course Syllabus")
    assert "↗" not in preview_url
    assert preview_url.endswith("URL")


def test_classify_url_and_unique_links_dedup():
    from e3_sdk import _cli_browser

    assert _cli_browser._classify_url("https://e3.nycu.edu.tw/course/1", "https://e3.nycu.edu.tw") == (
        "[E3]",
        "bold green",
        True,
    )
    assert _cli_browser._classify_url("https://github.com/org/repo", "https://e3.nycu.edu.tw") == (
        "[EXT]",
        "bold yellow",
        True,
    )
    assert _cli_browser._classify_url("http://insecure.example.com", "https://e3.nycu.edu.tw") == (
        "[HTTP]",
        "bold red",
        True,
    )
    assert _cli_browser._classify_url("https://140.113.1.1/login", "https://e3.nycu.edu.tw") == (
        "[WARN]",
        "bold red",
        True,
    )
    assert _cli_browser._classify_url("mailto:ta@nycu.edu.tw", "https://e3.nycu.edu.tw") == (
        "[MAIL]",
        "dim",
        True,
    )
    assert _cli_browser._classify_url("javascript:alert(1)", "https://e3.nycu.edu.tw") == (
        "[BLOCKED]",
        "bold red",
        False,
    )

    links = [
        _cli_browser._PreviewLink(url="https://a.example", label="https://a.example", line=0, col_start=0, col_end=17),
        _cli_browser._PreviewLink(url="https://b.example", label="Docs", line=1, col_start=0, col_end=4),
        _cli_browser._PreviewLink(url="https://a.example", label="Site A", line=2, col_start=0, col_end=6),
    ]
    unique = _cli_browser._build_unique_links(links)
    assert len(unique) == 2
    assert unique[0].url == "https://a.example"
    assert unique[0].label == "Site A"
    assert unique[0].count == 2
    assert unique[0].first_index == 0
    assert unique[1].url == "https://b.example"
    assert unique[1].label == "Docs"
    assert unique[1].count == 1


def test_extract_links_from_segments_merged_wrap_and_bare_urls():
    from rich.segment import Segment
    from rich.style import Style

    from e3_sdk import _cli_browser

    st_link = Style(link="https://example.com/long-path")
    seg_lines = [
        [Segment("See "), Segment("Long Link", st_link)],
        [Segment("Continuation", st_link), Segment(" and https://bare.example/page.")],
        # Separate bullet list item with same URL must stay a separate link.
        [Segment("• "), Segment("Again", st_link)],
    ]
    found = _cli_browser._extract_links_from_segment_lines(seg_lines)
    assert len(found) == 3
    assert found[0].url == "https://example.com/long-path"
    assert found[0].label == "Long Link Continuation"
    assert found[0].spans == ((0, 4, 13), (1, 0, 12))
    assert found[1].url == "https://bare.example/page"
    assert found[2].url == "https://example.com/long-path"
    assert found[2].line == 2


def test_inline_hint_overlay_preserves_cjk_width():
    import re
    from rich.console import Console
    from rich.segment import Segment
    from rich.style import Style

    from e3_sdk import _cli_browser

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=80, height=20, force_terminal=True, color_system="truecolor")
    segs = [Segment("看 "), Segment("課程講義", Style(link="https://e3.nycu.edu.tw/a")), Segment(" 內容")]
    baseline = ansi_re.sub(
        "",
        _cli_browser._ANSI_OSC_RE.sub("", _cli_browser._render_segment_line(segs, console)),
    )
    lnk = _cli_browser._PreviewLink(
        url="https://e3.nycu.edu.tw/a", label="課程講義", line=0, col_start=3, col_end=11
    )
    rendered = _cli_browser._render_segment_line_with_links(
        segs, console, line_idx=0, focused_link=lnk, hint_overlays={3: ("1", True)}
    )
    plain = ansi_re.sub("", rendered)
    assert _cli_browser._display_width(plain) == _cli_browser._display_width(baseline)
    assert "1 " in plain
    assert "\x1b[" in rendered


def test_link_mode_navigation_view_toggle_auto_expand_and_exit_on_open():
    import re
    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=100, height=18, force_terminal=True, color_system="truecolor")

    body_lines = [f"Filler line {i}" for i in range(25)]
    md_doc = (
        "# Notice\n\n"
        "- [Course Portal](https://e3.nycu.edu.tw/course/42)\n"
        "- [Survey](https://forms.gle/xyz)\n"
        "- [Portal Again](https://e3.nycu.edu.tw/course/42)\n\n"
        + "\n\n".join(body_lines)
        + "\n\n- [Bottom Link](http://legacy.example.edu/info)\n"
    )
    leaf_links = VfsNode(id="leaf:links", label="notice.md", kind="discussion", preview_loader=lambda: md_doc)
    leaf_empty = VfsNode(id="leaf:empty", label="plain.md", kind="discussion", preview_loader=lambda: "No URLs here.")
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [leaf_links, leaf_empty])

    # 1. Default config: no auto-expand, stays in link mode after open.
    state = BrowserState(root=root, base_url="https://e3.nycu.edu.tw", loader=None)
    state.current_entries()
    res = _cli_browser._build_frame_rows(state, console, size=(100, 18))
    state.apply_frame_feedback(res.feedback)
    assert len(state._preview_links) == 4
    assert len(state._unique_links) == 3

    assert state.handle_key("f") is None
    assert state.link_mode == "focus"
    assert state.wide_preview is False
    assert state.link_cursor == 0

    res_foc = _cli_browser._build_frame_rows(state, console, size=(100, 18))
    state.apply_frame_feedback(res_foc.feedback)
    plain_foc = ansi_re.sub("", "\n".join(res_foc.rows))
    assert "[LINKS]" in plain_foc
    assert "[1/4] [E3]" in plain_foc
    assert "e3.nycu.edu.tw" in plain_foc

    # 1-9 jumps focus without opening.
    assert state.handle_key("2") is None
    assert state.link_cursor == 1
    assert state.focused_link() is not None and state.focused_link().url == "https://forms.gle/xyz"

    # Toggle to Unique Links View preserves matching URL.
    assert state.handle_key("u") is None
    assert state.link_mode == "list"
    assert state.link_list_cursor == 1
    res_list = _cli_browser._build_frame_rows(state, console, size=(100, 18))
    state.apply_frame_feedback(res_list.feedback)
    plain_list = ansi_re.sub("", "\n".join(res_list.rows))
    assert "[LINKS:LIST]" in plain_list
    assert "3 unique" in plain_list
    assert "×2" in plain_list
    assert "[EXT]" in plain_list

    # Toggle back to focus mode preserves URL, then G scrolls to bottom HTTP link.
    assert state.handle_key("u") is None
    assert state.link_mode == "focus"
    assert state.focused_link() is not None and state.focused_link().url == "https://forms.gle/xyz"

    assert state.handle_key("G") is None
    assert state.link_cursor == 3
    res_bottom = _cli_browser._build_frame_rows(state, console, size=(100, 18))
    state.apply_frame_feedback(res_bottom.feedback)
    assert state.preview_scroll > 0

    # Open link stays in link mode when link_exit_on_open is False.
    assert state.handle_key("ENTER") == "open_focused_link"
    opened_urls: list[str] = []
    _cli_browser._run_open_link_action(
        state,
        opener=lambda u: (opened_urls.append(u) or True, "Opened legacy.example.edu."),
    )
    assert opened_urls == ["http://legacy.example.edu/info"]
    assert state.link_mode == "focus"

    # Tab manually toggles wide_preview inside link mode and exit does not revert it.
    state.handle_key("TAB")
    assert state.wide_preview is True
    state.handle_key("ESC")
    assert state.link_mode is None
    assert state.wide_preview is True

    # Moving to a linkless node shows status on f.
    state.wide_preview = False
    state.handle_key("DOWN")
    res_empty = _cli_browser._build_frame_rows(state, console, size=(100, 18))
    state.apply_frame_feedback(res_empty.feedback)
    state.handle_key("f")
    assert state.link_mode is None
    assert "No links" in state.status

    # 2. link_auto_expand=True & link_exit_on_open=True
    cfg_auto = BrowseCopyConfig(link_auto_expand=True, link_exit_on_open=True)
    state2 = BrowserState(root=root, base_url="https://e3.nycu.edu.tw", copy_config=cfg_auto, loader=None)
    state2.current_entries()
    res2 = _cli_browser._build_frame_rows(state2, console, size=(100, 18))
    state2.apply_frame_feedback(res2.feedback)
    state2.handle_key("f")
    assert state2.link_mode == "focus"
    assert state2.wide_preview is True
    assert state2._link_auto_expanded is True
    _cli_browser._run_open_link_action(state2, opener=lambda _u: (True, "Opened."))
    assert state2.link_mode is None
    assert state2.wide_preview is False

    # Already-wide preview is NOT collapsed when exiting auto-expand mode.
    state2.wide_preview = True
    state2.handle_key("f")
    assert state2._link_auto_expanded is False
    state2.handle_key("q")
    assert state2.link_mode is None
    assert state2.wide_preview is True

    # 3. Narrow terminal forces temporary wide_preview even when link_auto_expand=False.
    state3 = BrowserState(root=root, base_url="https://e3.nycu.edu.tw", loader=None)
    state3.current_entries()
    state3._last_term_w = 40
    state3.handle_key("f")
    assert state3.link_mode == "focus"
    assert state3.wide_preview is True
    state3.handle_key("f")
    assert state3.link_mode is None
    assert state3.wide_preview is False

    # 4. Blocked URL scheme sets error status and does not invoke opener.
    blocked_leaf = VfsNode(
        id="leaf:blocked",
        label="bad.md",
        kind="discussion",
        preview_loader=lambda: "[Click](javascript:alert(1))",
    )
    state4 = BrowserState(
        root=VfsNode(id="rb", label="rb", kind="dir", is_dir=True, children_loader=lambda: [blocked_leaf]),
        copy_config=BrowseCopyConfig(link_exit_on_open=True),
        loader=None,
    )
    state4.current_entries()
    state4.handle_key("f")
    called = False

    def _never_call(_u: str) -> tuple[bool, str]:
        nonlocal called
        called = True
        return (True, "bad")

    _cli_browser._run_open_link_action(state4, opener=_never_call)
    assert not called
    assert state4.status_level == "error"
    assert "[BLOCKED]" in state4.status
    assert state4.link_mode == "focus"


def test_vfs_metadata_urls_wrapped_as_markdown_autolinks():
    from e3_sdk._cli_vfs import _material_item_node, _ClosureCache
    from e3_sdk.domains.materials import MaterialItem

    url_item = MaterialItem(
        cmid=1,
        instance=1,
        modname="url",
        kind="url",
        title="Syllabus",
        section_id=1,
        section_name="General",
        visible=True,
        description="",
        afterlink="",
        url="https://example.edu/syllabus",
        href="https://e3.nycu.edu.tw/mod/url/view.php?id=1",
        files=[],
        intro_files=[],
        dates={},
        raw_dates=[],
        timemodified=0,
    )
    url_node = _material_item_node(_FakeClient(), 10, url_item, page_cache=_ClosureCache())
    assert "- URL: <https://example.edu/syllabus>" in url_node.load_preview()

    sv_item = MaterialItem(
        cmid=2,
        instance=2,
        modname="supervideo",
        kind="supervideo",
        title="Lecture 1",
        section_id=1,
        section_name="General",
        visible=True,
        description="",
        afterlink="",
        url="",
        href="https://e3.nycu.edu.tw/mod/supervideo/view.php?id=2",
        files=[],
        intro_files=[],
        dates={},
        raw_dates=[],
        timemodified=0,
        skipped_reason="no source url",
    )
    sv_node = _material_item_node(_FakeClient(), 10, sv_item, page_cache=_ClosureCache())
    assert "- Browser URL: <https://e3.nycu.edu.tw/mod/supervideo/view.php?id=2>" in sv_node.load_preview()


def test_dir_preview_header_links_extracted_and_focusable():
    import re
    from rich.console import Console

    from e3_sdk import _cli_browser

    ansi_re = re.compile(r"\x1b\[[0-9;]*m")
    console = Console(width=90, height=18, force_terminal=True, color_system="truecolor")
    folder = VfsNode(
        id="folder:1",
        label="Readings",
        kind="folder",
        is_dir=True,
        children_loader=lambda: [VfsNode(id="f1", label="paper.pdf", kind="file", badge="PDF")],
        meta={"dir_preview_header": "See [Course Notes](https://e3.nycu.edu.tw/notes)"},
    )
    root = VfsNode(id="rf", label="rf", kind="dir", is_dir=True, children_loader=lambda: [folder])
    state = BrowserState(root=root, base_url="https://e3.nycu.edu.tw", loader=None)
    state.current_entries()
    folder.load_children()

    res_dir = _cli_browser._build_frame_rows(state, console, size=(90, 18))
    state.apply_frame_feedback(res_dir.feedback)
    assert len(state._preview_links) == 1
    assert state._preview_links[0].url == "https://e3.nycu.edu.tw/notes"
    assert state._preview_links[0].label == "Course Notes"

    state.handle_key("f")
    rows = _cli_browser._build_frame_rows(state, console, size=(90, 18)).rows
    plain = ansi_re.sub("", "\n".join(rows))
    assert "[1/1] [E3]" in plain
    assert "e3.nycu.edu.tw" in plain


def test_left_pane_folder_badge_and_prefix_coloring():
    from rich.console import Console

    from e3_sdk import _cli_browser

    dir_node = VfsNode(id="d1", label="Lectures", kind="folder", is_dir=True, badge="3")
    late_assign = VfsNode(
        id="a1",
        label="HW1",
        kind="assignment",
        badge="LATE",
        timestamp=1700000000,
        meta={"prefix": "CS101"},
    )
    graded_assign = VfsNode(
        id="a2",
        label="HW2",
        kind="assignment",
        badge="GRADED",
        timestamp=1700000000,
        meta={"prefix": "CS101"},
    )
    todo_assign = VfsNode(
        id="a3",
        label="HW3",
        kind="assignment",
        badge="TODO",
        timestamp=1700000000,
        meta={"overview_bucket": "upcoming"},
    )
    unread_mail = VfsNode(
        id="m1",
        label="Welcome",
        kind="mail",
        badge="UNREAD",
        timestamp=1700000000,
    )
    root = VfsNode(
        id="r:colors",
        label="root",
        kind="dir",
        is_dir=True,
        children_loader=lambda: [dir_node, late_assign, graded_assign, todo_assign, unread_mail],
    )
    state = BrowserState(root=root)
    console = Console(width=100, height=20, force_terminal=True, color_system="truecolor")

    def _left_row(rows_list: list[str], needle: str) -> str:
        # Match left pane only (columns before right pane x=46) so preview markdown does not shadow rows.
        return next(r for r in rows_list if ";46H" in r and needle in r.split(";46H", 1)[0])

    # Cursor on folder -> bold cyan
    rows = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    dir_row_cur = _left_row(rows, "Lectures/")
    assert "\x1b[1;36mLectures/\x1b[0m" in dir_row_cur

    # Move cursor off folder -> cyan; check semantic badges & [prefix]
    state.move(1)
    rows = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    dir_row = _left_row(rows, "Lectures/")
    late_row = _left_row(rows, "HW1")
    graded_row = _left_row(rows, "HW2")
    todo_row = _left_row(rows, "HW3")
    mail_row = _left_row(rows, "Welcome")
    assert "\x1b[36mLectures/\x1b[0m" in dir_row
    assert "\x1b[1;31mLATE\x1b[0m" in late_row
    assert "\x1b[1;36m[CS101]\x1b[0m" in late_row  # cursor row prefix
    assert "\x1b[32mGRADED\x1b[0m" in graded_row
    assert "\x1b[36m[CS101]\x1b[0m" in graded_row  # non-cursor row prefix
    assert "\x1b[33mTODO\x1b[0m" in todo_row
    assert "\x1b[33mUNREAD\x1b[0m" in mail_row

    # Selection green & highlight yellow override folder cyan
    state.selected[dir_node.id] = dir_node
    rows_sel = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    dir_row_sel = _left_row(rows_sel, "Lectures/")
    assert "\x1b[32mLectures/\x1b[0m" in dir_row_sel
    state.selected.clear()
    state.frame.highlight_ids = frozenset({dir_node.id})
    rows_hl = _cli_browser._build_frame_rows(state, console, size=(100, 20)).rows
    dir_row_hl = _left_row(rows_hl, "Lectures/")
    assert "\x1b[33mLectures/\x1b[0m" in dir_row_hl

    # Tight width where badge is dropped must NOT mis-color the remaining date
    styled_tight = _cli_browser._style_row_metadata(late_assign, "11-15", "dim", console)
    assert "\x1b[1;31m" not in styled_tight
    assert "\x1b[2m11-15\x1b[0m" in styled_tight

    # Grid border alignment stays exact with styled prefixes and badges
    cols, lines = 100, 20
    frame = _cli_browser._render_frame(state, console, size=(cols, lines))
    grid = _apply_ansi_to_grid(frame, cols, lines)
    _assert_frame_borders(grid, cols, lines, dual=True)


def test_help_overlay_styled_headers_and_keys_within_frame():
    from rich.console import Console

    from e3_sdk import _cli_browser

    root = VfsNode(id="r:help", label="root", kind="dir", is_dir=True, children_loader=lambda: [])
    state = BrowserState(root=root)
    state.show_help = True
    cols, lines = 80, 26
    console = Console(width=cols, height=lines, force_terminal=True, color_system="truecolor")
    frame = _cli_browser._render_frame(state, console, size=(cols, lines))
    assert "\x1b[1;36mNavigation\x1b[0m" in frame
    assert "\x1b[1;36m  g / G\x1b[0m" in frame
    grid = _apply_ansi_to_grid(frame, cols, lines)
    _assert_frame_borders(grid, cols, lines, dual=False)


def test_async_loader_progressive_dir_updates_and_preview_invalidation():
    import threading
    import time

    from e3_sdk._cli_browser import _AsyncVfsLoader

    release_stage1 = threading.Event()
    loading_prog_emitted = threading.Event()
    release = threading.Event()
    stage1_emitted = threading.Event()

    stage1_child = VfsNode(
        id="ov:1:assign:1",
        label="HW1",
        kind="assignment",
        badge="PAST_DUE",
        preview_loader=lambda: "State: past_due",
    )
    stage2_child = VfsNode(
        id="ov:1:assign:1",
        label="HW1",
        kind="assignment",
        badge="SUBMITTED",
        preview_loader=lambda: "State: submitted",
    )
    remote_stage1 = VfsNode(
        id="ov:1:file:1",
        label="spec.txt",
        kind="file",
        badge="FILE",
        preview_loader=lambda: "Old remote",
        meta={"remote_file": {"url": "https://example.invalid/spec.txt"}},
    )
    remote_stage2 = VfsNode(
        id="ov:1:file:1",
        label="spec.txt",
        kind="file",
        badge="FILE",
        preview_loader=lambda: "New remote",
        meta={"remote_file": {"url": "https://example.invalid/spec.txt"}},
    )

    def _prog(on_progress):
        on_progress(None, "Loading overview (1/2 courses)...")
        loading_prog_emitted.set()
        release_stage1.wait(timeout=2.0)
        on_progress([stage1_child, remote_stage1], "Syncing assignment statuses...")
        stage1_emitted.set()
        release.wait(timeout=2.0)
        return [stage2_child, remote_stage2]

    root = VfsNode(
        id="ov:prog",
        label="overview",
        kind="overview",
        is_dir=True,
        children_loader=lambda: [stage2_child, remote_stage2],
        progressive_children_loader=_prog,
    )

    loader = _AsyncVfsLoader(preview_debounce=0.0)
    try:
        status, _, _ = loader.get_children_state(root)
        assert status == "loading"
        assert loading_prog_emitted.wait(timeout=2.0)
        status, items, err = loader.get_children_state(root)
        assert status == "loading"
        assert items == []
        assert err is None
        assert loader.get_dir_progress(root) == "Loading overview (1/2 courses)..."

        release_stage1.set()
        assert stage1_emitted.wait(timeout=2.0)

        status, items, err = loader.get_children_state(root)
        assert status == "ready"
        assert err is None
        assert [n.badge for n in items] == ["PAST_DUE", "FILE"]
        assert loader.get_dir_progress(root) == "Syncing assignment statuses..."

        # Populate cached previews for stage1_child (local) and remote_stage1 (remote)
        deadline = time.monotonic() + 2.0
        prev_status = "loading"
        prev_text = ""
        while time.monotonic() < deadline:
            prev_status, prev_text = loader.get_preview_state(stage1_child)
            if prev_status == "ready":
                break
            time.sleep(0.01)
        assert prev_status == "ready"
        assert prev_text == "State: past_due"
        with loader._lock:
            loader._prev_results[remote_stage1.id] = "Old remote"

        release.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            _, items, _ = loader.get_children_state(root)
            if items and items[0].badge == "SUBMITTED" and loader.get_dir_progress(root) is None:
                break
            time.sleep(0.01)

        assert [n.badge for n in items] == ["SUBMITTED", "FILE"]
        assert loader.get_dir_progress(root) is None
        # Local preview is atomically refreshed (no loading flash / debounce tick)
        assert loader.get_preview_state(stage2_child) == ("ready", "State: submitted")
        # Remote-file preview is invalidated instead of eagerly fetched
        with loader._lock:
            assert remote_stage2.id not in loader._prev_results
    finally:
        loader.close()


def test_read_key_wakes_immediately_on_wake_fd():
    import os
    import time

    from e3_sdk._cli_browser import _read_key

    r_in, w_in = os.pipe()
    wake_r, wake_w = os.pipe()
    try:
        os.set_blocking(wake_r, False)
        os.set_blocking(wake_w, False)
        os.write(wake_w, b"\x01")
        t0 = time.monotonic()
        assert _read_key(r_in, timeout=2.0, wake_fd=wake_r) is None
        assert time.monotonic() - t0 < 0.5
        # Verify wake pipe was drained
        try:
            leftover = os.read(wake_r, 16)
        except BlockingIOError:
            leftover = b""
        assert leftover == b""
    finally:
        for fd in (r_in, w_in, wake_r, wake_w):
            try:
                os.close(fd)
            except OSError:
                pass


def test_locate_from_overview_preserves_anchor_id_when_dest_loading():
    import threading
    import time

    from e3_sdk._cli_browser import _AsyncVfsLoader

    release = threading.Event()
    item0 = VfsNode(id="c:1:a:0", label="HW0", kind="assignment", badge="TODO")
    item1 = VfsNode(id="c:1:a:1", label="HW1", kind="assignment", badge="TODO")

    def _load_assigns():
        release.wait(timeout=2.0)
        return [item0, item1]

    assigns_dir = VfsNode(
        id="c:1:assignments",
        label="assignments",
        kind="dir",
        is_dir=True,
        children_loader=_load_assigns,
    )
    ov_item = VfsNode(
        id="ov:1:assign:1",
        label="HW1",
        kind="assignment",
        badge="TODO",
        meta={
            "overview_jump": {
                "domain": "assignments",
                "target_id": "c:1:a:1",
                "path_ids": ["c:1:assignments", "c:1:a:1"],
            }
        },
    )
    ov_dir = VfsNode(
        id="c:1:overview",
        label="overview",
        kind="overview",
        is_dir=True,
        children_loader=lambda: [ov_item],
    )
    course_dir = VfsNode(
        id="course:1",
        label="Course 1",
        kind="course",
        is_dir=True,
        children_loader=lambda: [ov_dir, assigns_dir],
    )

    loader = _AsyncVfsLoader(preview_debounce=0.0)
    try:
        state = BrowserState(root=course_dir, loader=loader)
        # Wait for course_dir and enter overview
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not state.current_entries():
            time.sleep(0.01)
        state.enter()
        while time.monotonic() < deadline and not state.current_entries():
            time.sleep(0.01)
        assert state.highlighted is not None and state.highlighted.id == "ov:1:assign:1"

        assert state.locate_from_overview() is True
        assert state.current_node.id == "c:1:assignments"
        assert state.frame.anchor_id == "c:1:a:1"

        release.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and state.is_loading_entries():
            time.sleep(0.01)
        assert state.highlighted is not None
        assert state.highlighted.id == "c:1:a:1"
    finally:
        release.set()
        loader.close()


def test_vfs_web_url_mapping_and_no_token_leakage():
    from e3_sdk import _cli_vfs
    from e3_sdk.core.client import MoodleClient
    from e3_sdk.domains.courses import ParsedCourse
    from e3_sdk.domains.materials import CourseMaterials, MaterialFile, MaterialItem

    base = "https://e3p.nycu.edu.tw"
    client = MoodleClient(base_url=base, token="SECRET_TOKEN_XYZ")

    root = _cli_vfs.build_workspace_root(client)
    assert root.meta["web_url"] == f"{base}/my/"

    course = ParsedCourse(
        id=42,
        shortname="1141.CS101",
        fullname="Intro to CS",
        term="1141",
        code="CS101",
        title_zh="計算機概論",
        title_en="Intro to CS",
        display_title="計算機概論",
        category="CS",
        is_ict=False,
        is_test_zone=False,
        archive_path="1141/CS101_Intro",
    )
    cnode = _cli_vfs.build_course_root(client, course)
    assert cnode.meta["web_url"] == f"{base}/course/view.php?id=42"

    # Materials: section (#section-N), resource, url, supervideo, file/subdir omit web_url.
    mf = MaterialFile(
        key="k1",
        filename="slides.pdf",
        filepath="/week1/",
        url=f"{base}/webservice/pluginfile.php/99/mod_folder/content/0/slides.pdf?token=SECRET_TOKEN_XYZ",
        size=1234,
        ext="pdf",
        kind="pdf",
        is_video=False,
        server_mimetype="application/pdf",
        timemodified=1700000000,
    )
    folder_item = MaterialItem(
        cmid=101,
        instance=1,
        modname="folder",
        kind="folder",
        title="Lecture Slides",
        section_id=7,
        section_name="Week 3",
        visible=True,
        description="",
        afterlink="",
        url=None,
        href=f"{base}/mod/folder/view.php?id=101",
        files=[mf],
        intro_files=[],
        dates={},
        raw_dates=[],
        timemodified=1700000000,
    )
    url_item = MaterialItem(
        cmid=102,
        instance=2,
        modname="url",
        kind="url",
        title="External Ref",
        section_id=7,
        section_name="Week 3",
        visible=True,
        description="",
        afterlink="",
        url="https://example.org/docs",
        href=f"{base}/mod/url/view.php?id=102",
        files=[],
        intro_files=[],
        dates={},
        raw_dates=[],
        timemodified=1700000000,
    )
    sv_item = MaterialItem(
        cmid=103,
        instance=3,
        modname="supervideo",
        kind="supervideo",
        title="Video 1",
        section_id=7,
        section_name="Week 3",
        visible=True,
        description="",
        afterlink="",
        url=None,
        href=None,
        files=[],
        intro_files=[],
        dates={},
        raw_dates=[],
        timemodified=1700000000,
        skipped_reason="supervideo unsupported",
    )
    mat = CourseMaterials(
        course_id=42,
        sections=[{"id": 7, "section": 3, "name": "Week 3"}],
        items=[folder_item, url_item, sv_item],
        folders=[folder_item],
        resources=[],
        urls=[url_item],
        pages=[],
        labels=[],
        supervideo_items=[sv_item],
    )
    mroot = _cli_vfs.build_materials_root(client, 42, materials=mat)
    assert mroot.meta["web_url"] == f"{base}/course/view.php?id=42"
    sec_node = mroot.load_children()[0]
    assert sec_node.meta["web_url"] == f"{base}/course/view.php?id=42#section-3"
    folder_node, url_node, sv_node = sec_node.load_children()
    assert folder_node.meta["web_url"] == f"{base}/mod/folder/view.php?id=101"
    assert url_node.meta["web_url"] == "https://example.org/docs"
    assert sv_node.meta["web_url"] == f"{base}/mod/supervideo/view.php?id=103"
    subdir_node = folder_node.load_children()[0]
    assert subdir_node.kind == "subdir"
    assert "web_url" not in subdir_node.meta
    file_node = subdir_node.load_children()[0]
    assert file_node.kind == "file"
    assert "web_url" not in file_node.meta

    # Discussion, assignment (with file + teaching_submissions), quiz/attempt.
    disc = _cli_vfs._discussion_node(client, {"discussion": 55, "subject": "Hello"}, prefix="c:42:ann")
    assert disc.meta["web_url"] == f"{base}/mod/forum/discuss.php?d=55"
    disc_ext = _cli_vfs._discussion_node(
        client, {"discussion": 56, "subject": "News", "url": f"{base}/blocks/dcpc_news/news/news_view.php?d=56"}, prefix="site_news"
    )
    assert disc_ext.meta["web_url"] == f"{base}/blocks/dcpc_news/news/news_view.php?d=56"

    assign = _cli_vfs._assignment_node(
        client,
        42,
        {
            "id": 9,
            "cmid": 901,
            "name": "HW1",
            "state": "todo",
            "intro_attachments": [
                {"filename": "spec.pdf", "fileurl": f"{base}/webservice/pluginfile.php/1/spec.pdf?token=SECRET", "filesize": 100}
            ],
        },
        is_staff=True,
    )
    assert assign.meta["web_url"] == f"{base}/mod/assign/view.php?id=901"
    a_children = assign.load_children()
    assert "web_url" not in a_children[0].meta  # attachment file node omits web_url
    assert a_children[1].meta["web_url"] == f"{base}/mod/assign/view.php?id=901&action=grading"

    quiz = _cli_vfs._quiz_node(
        client,
        42,
        {
            "id": 12,
            "coursemodule": 1201,
            "name": "Quiz 1",
            "state": "closed",
            "attempts_list": [{"id": 777, "attempt": 1, "state": "finished"}],
        },
    )
    assert quiz.meta["web_url"] == f"{base}/mod/quiz/view.php?id=1201"
    assert quiz.load_children()[0].meta["web_url"] == f"{base}/mod/quiz/review.php?attempt=777"

    # Grades, roster, calendar, mail, teaching submissions without cmid.
    g_root = _cli_vfs.build_course_grades_root(client, 42)
    assert g_root.meta["web_url"] == f"{base}/grade/report/user/index.php?id=42"
    g_ov = _cli_vfs.build_grades_overview_root(client)
    assert g_ov.meta["web_url"] == f"{base}/grade/report/overview/index.php"
    r_root = _cli_vfs.build_roster_root(client, 42)
    assert r_root.meta["web_url"] == f"{base}/user/index.php?id=42"
    cal_root = _cli_vfs.build_calendar_root(client)
    assert cal_root.meta["web_url"] == f"{base}/calendar/view.php?view=upcoming"
    mail_root = _cli_vfs.build_mail_root(client)
    assert mail_root.meta["web_url"] == f"{base}/local/dcpcmail/view.php?t=inbox&c=1"
    unknown_mail = _cli_vfs.build_mail_root(MoodleClient(base_url="https://unknown.example", token="t"))
    assert "web_url" not in unknown_mail.meta
    t_no_cmid = _cli_vfs.build_teaching_submissions_root(client, 42, 9)
    assert "web_url" not in t_no_cmid.meta


def test_open_in_browser_key_fallback_and_plain_mode(monkeypatch, capsys):
    from e3_sdk import _cli_browser

    base = "https://e3.nycu.edu.tw"
    file_leaf = VfsNode(id="f1", label="spec.pdf", kind="file")
    meta_leaf = VfsNode(id="m1", label="course.json", kind="meta")
    assign_dir = VfsNode(
        id="a1",
        label="HW1",
        kind="assignment",
        is_dir=True,
        children_loader=lambda: [file_leaf, meta_leaf],
        meta={"web_url": f"{base}/mod/assign/view.php?id=901"},
    )
    bad_leaf = VfsNode(id="bad", label="Bad", kind="url", meta={"web_url": "javascript:alert(1)"})
    root = VfsNode(
        id="root",
        label="e3",
        kind="dir",
        is_dir=True,
        children_loader=lambda: [assign_dir, bad_leaf],
    )
    state = BrowserState(root=root, base_url=base)

    # Normal mode binds lowercase `o` to browser and uppercase `O` to local read-only file open.
    assert state.handle_key("o") == "open_in_browser"
    assert state.handle_key("O") == "open_local_file"

    # Help text documents `o`.
    assert "Open current item in browser" in _cli_browser._help_text()

    # No web_url anywhere on stack.
    empty_state = BrowserState(
        root=VfsNode(id="empty_root", label="empty", kind="dir", is_dir=True, children_loader=lambda: []),
        base_url=base,
    )
    assert empty_state.resolve_browser_url() == (None, "No browser URL for this item.")
    _cli_browser._run_open_browser_action(empty_state, opener=lambda _u: (True, "should not run"))
    assert "No browser URL" in empty_state.status

    # Enter assignment -> highlight file_leaf -> falls back to assignment web_url.
    state.enter()
    assert state.highlighted is file_leaf
    assert state.resolve_browser_url() == (f"{base}/mod/assign/view.php?id=901", None)
    opened: list[str] = []
    _cli_browser._run_open_browser_action(state, opener=lambda u: (opened.append(u) or True, "Opened in browser."))
    assert opened == [f"{base}/mod/assign/view.php?id=901"]
    assert state.status == "Opened in browser."
    assert state.status_kind == "light"

    # Blocked scheme rejected with sticky error status.
    state.back()
    state.move(1)
    assert state.highlighted is bad_leaf
    _cli_browser._run_open_browser_action(state, opener=lambda _u: (True, "never"))
    assert state.status_kind == "sticky"
    assert state.status_level == "error"
    assert "Blocked" in state.status

    # Plain browser `o#` opens the selected node's resolved URL.
    plain_opened: list[str] = []
    monkeypatch.setattr(_cli_browser, "open_url", lambda u: (plain_opened.append(u) or True, f"Opened {u}"))
    inputs = iter(["o1", "q"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(inputs))
    pstate = BrowserState(root=root, base_url=base)
    assert _cli_browser._run_plain_browser(object(), pstate) == 0  # type: ignore[arg-type]
    assert plain_opened == [f"{base}/mod/assign/view.php?id=901"]
    assert f"Opened {base}/mod/assign/view.php?id=901" in capsys.readouterr().out


def test_open_in_browser_autologin_cooldown_lockout_and_async(tmp_path):
    import time

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig
    from e3_sdk.core.errors import MoodleError

    base = "https://e3p.nycu.edu.tw"
    target = f"{base}/mod/assign/view.php?id=901"
    ext_target = "https://example.org/docs"
    state_file = tmp_path / "autologin_state.json"

    class FakeClient:
        def __init__(self, private_token: str | None = "PT", error: Exception | None = None):
            self.base_url = base
            self.private_token = private_token
            self.error = error
            self.calls: list[tuple[str, float | None]] = []

        def get_autologin_url(self, url: str, *, timeout: float | None = 3.0) -> str:
            self.calls.append((url, timeout))
            if self.error is not None:
                raise self.error
            return f"{base}/admin/tool/mobile/autologin.php?key=ONCE&urltogo={url}"

    def _make_state(url: str, *, autologin: bool = True, cooldown: int = 1800) -> BrowserState:
        leaf = VfsNode(id="item", label="HW1", kind="assignment", meta={"web_url": url})
        root = VfsNode(id="root", label="e3", kind="dir", is_dir=True, children_loader=lambda: [leaf])
        return BrowserState(
            root=root,
            base_url=base,
            copy_config=BrowseCopyConfig(browser_autologin=autologin, browser_autologin_cooldown=cooldown),
        )

    now = [10000.0]
    opened: list[str] = []

    # 1. Success path uses autologin and records last_at.
    c1 = FakeClient(private_token="PT")
    st1 = _make_state(target)
    _cli_browser._run_open_browser_action(
        st1, client=c1, opener=lambda u: (opened.append(u) or True, "Opened."), state_path=state_file, now_fn=lambda: now[0]
    )
    assert len(c1.calls) == 1
    assert c1.calls[0] == (target, 3.0)
    assert opened[-1].startswith(f"{base}/admin/tool/mobile/autologin.php?key=ONCE")
    assert st1.status == "Opened in browser (auto-login)."

    # 2. Within cooldown window -> 0ms direct open (no API call).
    now[0] = 10500.0
    _cli_browser._run_open_browser_action(
        st1, client=c1, opener=lambda u: (opened.append(u) or True, "Opened direct."), state_path=state_file, now_fn=lambda: now[0]
    )
    assert len(c1.calls) == 1
    assert opened[-1] == target
    assert st1.status == "Opened direct."

    # 3. Missing private_token skips autologin even after cooldown.
    now[0] = 20000.0
    c_nopt = FakeClient(private_token=None)
    _cli_browser._run_open_browser_action(
        st1, client=c_nopt, opener=lambda u: (opened.append(u) or True, "Direct no PT."), state_path=state_file, now_fn=lambda: now[0]
    )
    assert c_nopt.calls == []
    assert opened[-1] == target

    # 4. External URL skips autologin.
    st_ext = _make_state(ext_target)
    _cli_browser._run_open_browser_action(
        st_ext, client=c1, opener=lambda u: (opened.append(u) or True, "Direct ext."), state_path=state_file, now_fn=lambda: now[0]
    )
    assert len(c1.calls) == 1
    assert opened[-1] == ext_target

    # 5. autologinkeygenerationlockout falls back silently and locks out for 360s.
    lockout_file = tmp_path / "lockout_state.json"
    c_lock = FakeClient(
        private_token="PT",
        error=MoodleError("locked", errorcode="autologinkeygenerationlockout"),
    )
    _cli_browser._run_open_browser_action(
        st1, client=c_lock, opener=lambda u: (opened.append(u) or True, "Fallback."), state_path=lockout_file, now_fn=lambda: now[0]
    )
    assert len(c_lock.calls) == 1
    assert opened[-1] == target
    assert st1.status == "Fallback."
    # 100s later still locked out -> skips API call.
    now[0] += 100.0
    _cli_browser._run_open_browser_action(
        st1, client=c_lock, opener=lambda u: (opened.append(u) or True, "Fallback 2."), state_path=lockout_file, now_fn=lambda: now[0]
    )
    assert len(c_lock.calls) == 1

    # 6. Async loader path sets busy status and delivers completion event.
    async_file = tmp_path / "async_state.json"
    c_async = FakeClient(private_token="PT")
    async_opened: list[str] = []
    loader = _cli_browser._AsyncVfsLoader(preview_debounce=0.0, preload_debounce=0.0)
    try:
        st_async = _make_state(target)
        _cli_browser._run_open_browser_action(
            st_async,
            client=c_async,
            opener=lambda u: (async_opened.append(u) or True, "Opened."),
            loader=loader,
            state_path=async_file,
            now_fn=lambda: 50000.0,
        )
        assert st_async.status == "Opening in browser..."
        assert st_async.status_kind == "busy"
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not async_opened:
            time.sleep(0.01)
        assert async_opened and async_opened[0].startswith(f"{base}/admin/tool/mobile/autologin.php")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and loader.has_active_loads():
            time.sleep(0.01)
        _cli_browser._apply_open_events(st_async, loader)
        assert st_async.status == "Opened in browser (auto-login)."
        assert st_async.status_kind == "light"
    finally:
        loader.close()


def test_link_mode_rewrites_webservice_pluginfile_and_uses_autologin(tmp_path):
    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig

    base = "https://e3p.nycu.edu.tw"
    ws_img = f"{base}/webservice/pluginfile.php/123/mod_forum/post/45/lost.png?token=SECRET"
    browser_img = f"{base}/pluginfile.php/123/mod_forum/post/45/lost.png"
    md = f"# Lost item\n\n![photo]({ws_img})\n\n[direct]({ws_img})\n\n<https://example.org/ext>\n"

    console = Console(force_terminal=True, color_system="standard", width=100, height=20)
    segs = _cli_browser._render_markdown_lines(md, 96, console, base_url=base)
    links = _cli_browser._extract_links_from_segment_lines(segs)
    urls = [lnk.url for lnk in links]
    assert browser_img in urls
    assert all("/webservice/pluginfile.php/" not in u for u in urls)
    assert all("SECRET" not in u for u in urls)
    assert "https://example.org/ext" in urls

    # Link mode open also normalizes /webservice/pluginfile.php/ and routes through auto-login.
    class FakeClient:
        def __init__(self) -> None:
            self.base_url = base
            self.private_token = "PT"
            self.calls: list[str] = []

        def get_autologin_url(self, url: str, *, timeout: float | None = 3.0) -> str:
            self.calls.append(url)
            return f"{base}/admin/tool/mobile/autologin.php?key=K&urltogo={url}"

    leaf = VfsNode(id="disc1", label="Lost item", kind="discussion", preview_loader=lambda: md)
    root = VfsNode(id="root", label="announcements", kind="dir", is_dir=True, children_loader=lambda: [leaf])
    state = BrowserState(
        root=root,
        base_url=base,
        copy_config=BrowseCopyConfig(browser_autologin=True, browser_autologin_cooldown=1800, link_exit_on_open=True),
    )
    state.enter_link_mode("focus")
    state._preview_links = [_cli_browser._PreviewLink(url=ws_img, label="lost.png", line=0, col_start=0, col_end=8)]
    state.link_cursor = 0

    fake_client = FakeClient()
    opened: list[str] = []
    _cli_browser._run_open_link_action(
        state,
        client=fake_client,
        opener=lambda u: (opened.append(u) or True, "Opened."),
        state_path=tmp_path / "autologin_link.json",
        now_fn=lambda: 10000.0,
    )
    assert fake_client.calls == [browser_img]
    assert opened == [f"{base}/admin/tool/mobile/autologin.php?key=K&urltogo={browser_img}"]
    assert state.status == "Opened in browser (auto-login)."
    assert state.link_mode is None


def test_discussion_node_rich_detail_folder_for_attachments(tmp_path):
    class _DiscClient(_FakeClient):
        def call(self, wsfunction, params=None):
            if wsfunction == "mod_forum_get_discussion_posts":
                return {
                    "posts": [
                        {
                            "id": 200,
                            "parentid": 0,
                            "timecreated": 1700000000,
                            "userfullname": "Prof",
                            "message": "<p>See attached</p>",
                            "attachments": [
                                {
                                    "filename": "seating.pdf",
                                    "filesize": 1234,
                                    "timemodified": 1700000010,
                                    "url": "https://e3.example/pluginfile.php/10/mod_forum/attachment/200/seating.pdf",
                                }
                            ],
                        }
                    ]
                }
            return {}

    client = _DiscClient()

    # 1. Inline 0-reply discussion with fileurl attachment -> Rich Detail folder.
    inline = _cli_vfs._discussion_node(
        client,
        {
            "discussion": 100,
            "subject": "Final Exam",
            "message": "<p>Details</p>",
            "numreplies": 0,
            "attachment": True,
            "attachments": [
                {
                    "filename": "Final_Exam_Seating_Chart.pdf",
                    "filesize": 173850,
                    "timemodified": 1797776479,
                    "mimetype": "application/pdf",
                    "fileurl": "https://e3.example/webservice/pluginfile.php/1/mod_forum/attachment/100/Final_Exam_Seating_Chart.pdf",
                }
            ],
            "author_clean": "TA",
        },
        prefix="c:1:ann",
    )
    assert inline.is_dir is True
    assert inline.wants_dir_preview() is False
    assert "Details" in inline.load_preview()
    assert "Final_Exam_Seating_Chart.pdf" in inline.load_preview()
    children = inline.load_children()
    assert len(children) == 1
    att = children[0]
    assert att.kind == "file"
    assert att.is_dir is False
    assert att.badge == "ATTACH"
    assert att.meta["remote_file"]["filename"] == "Final_Exam_Seating_Chart.pdf"
    assert att.meta["remote_file"]["mimetype"] == "application/pdf"
    child_plan = _cli_vfs.collect_export_plan([att], tmp_path / "single")
    assert len(child_plan.downloads) == 1
    assert child_plan.generated == []
    assert child_plan.downloads[0].dest_path == tmp_path / "single" / "Final_Exam_Seating_Chart.pdf"
    parent_plan = _cli_vfs.collect_export_plan([inline], tmp_path / "full")
    assert len(parent_plan.generated) == 1
    assert len(parent_plan.downloads) == 1
    assert parent_plan.downloads[0].dest_path == tmp_path / "full" / "assets" / "d_100" / "Final_Exam_Seating_Chart.pdf"

    # 2. Multi-reply discussion where list payload only has attachment=True and
    #    mod_forum_get_discussion_posts returns "url" without "fileurl".
    replied = _cli_vfs._discussion_node(
        client,
        {
            "discussion": 200,
            "subject": "Replied Notice",
            "numreplies": 2,
            "attachment": True,
            "author_clean": "Prof",
        },
        prefix="c:1:ann",
    )
    assert replied.is_dir is True
    assert replied.wants_dir_preview() is False
    replied_children = replied.load_children()
    assert len(replied_children) == 1
    assert replied_children[0].label == "seating.pdf"
    assert replied_children[0].badge == "ATTACH"
    assert replied_children[0].meta["remote_file"]["url"].endswith("/seating.pdf")
    replied_parent_plan = _cli_vfs.collect_export_plan([replied], tmp_path / "replied")
    assert len(replied_parent_plan.downloads) == 1
    assert replied_parent_plan.downloads[0].url.endswith("/seating.pdf")

    # 3. Discussion without attachments (even with inline image) stays a leaf.
    no_att = _cli_vfs._discussion_node(
        client,
        {
            "discussion": 300,
            "subject": "Inline Image Only",
            "message": '<p><img src="https://e3.example/pluginfile.php/1/mod_forum/post/300/pic.png"></p>',
            "numreplies": 0,
            "attachment": False,
            "attachments": [],
            "author_clean": "TA",
        },
        prefix="c:1:ann",
    )
    assert no_att.is_dir is False
    assert no_att.children_loader is None


def test_teaching_submissions_rich_detail_folder_for_files(monkeypatch):
    bundle = {
        "participants": [
            {
                "id": 1,
                "student_id": "1110001",
                "fullname": "Alice",
                "submitted": True,
                "is_graded": True,
                "grade": "95",
                "submitted_files": [
                    {
                        "filename": "hw1.pdf",
                        "fileurl": "https://e3.example/pluginfile.php/1/hw1.pdf",
                        "filesize": 512,
                        "mimetype": "application/pdf",
                        "timemodified": 1700000001,
                    }
                ],
                "feedback_files": [
                    {
                        "filename": "annotated.pdf",
                        "url": "https://e3.example/pluginfile.php/2/annotated.pdf",
                        "filesize": 640,
                    }
                ],
            },
            {
                "id": 2,
                "student_id": "1110002",
                "fullname": "Bob",
                "submitted": False,
                "is_graded": False,
                "submitted_files": [],
                "feedback_files": [],
            },
        ]
    }
    monkeypatch.setattr(_cli_vfs, "get_assignment_teaching_bundle", lambda *a, **kw: bundle)
    root = _cli_vfs.build_teaching_submissions_root(_FakeClient(), 42, 7, cmid=99, fetch_statuses=True)
    students = root.load_children()
    alice, bob = students
    assert alice.is_dir is True
    assert alice.wants_dir_preview() is False
    assert "hw1.pdf" in alice.load_preview()
    alice_files = alice.load_children()
    assert [f.badge for f in alice_files] == ["SUBMIT", "FEEDBACK"]
    assert [f.rel_path for f in alice_files] == ["files/hw1.pdf", "feedback/annotated.pdf"]
    assert alice_files[0].meta["remote_file"]["url"].endswith("/hw1.pdf")
    assert alice_files[1].meta["remote_file"]["url"].endswith("/annotated.pdf")
    assert bob.is_dir is False
    assert bob.children_loader is None


def test_material_item_node_with_single_intro_file_is_rich_detail_folder():
    from e3_sdk.domains.materials import MaterialFile, MaterialItem

    intro_mf = MaterialFile(
        key="k1",
        filename="guide.pdf",
        filepath="/",
        url="https://e3.example/pluginfile.php/5/intro/guide.pdf",
        size=2048,
        ext="pdf",
        kind="pdf",
        is_video=False,
        timemodified=1700000005,
        is_intro_file=True,
        server_mimetype="application/pdf",
    )
    page_item = MaterialItem(
        cmid=10,
        instance=1,
        modname="page",
        kind="page",
        title="Syllabus Page",
        section_id=1,
        section_name="General",
        visible=True,
        description="<p>Read guide</p>",
        afterlink="",
        url=None,
        href="https://e3.example/mod/page/view.php?id=10",
        files=[],
        intro_files=[intro_mf],
        dates={},
        raw_dates=[],
        timemodified=1700000005,
    )
    url_item = MaterialItem(
        cmid=11,
        instance=2,
        modname="url",
        kind="url",
        title="Course Video Link",
        section_id=1,
        section_name="General",
        visible=True,
        description="",
        afterlink="",
        url="https://example.com/video",
        href="https://e3.example/mod/url/view.php?id=11",
        files=[],
        intro_files=[intro_mf],
        dates={},
        raw_dates=[],
        timemodified=1700000005,
    )
    for item in (page_item, url_item):
        node = _cli_vfs._material_item_node(
            _FakeClient(), 42, item, page_cache=_cli_vfs._ClosureCache()
        )
        assert node.is_dir is True
        assert node.preview_loader is not None
        assert node.expand_in_tree is False
        assert node.wants_dir_preview() is False
        assert "dir_preview_header" not in node.meta
        children = node.load_children()
        assert len(children) == 1
        assert children[0].kind == "file"
        assert children[0].label == "guide.pdf"
        assert children[0].meta["remote_file"]["url"] == intro_mf.url


def test_plan_b_dual_pane_and_wide_preview_scrolling():
    from rich.console import Console

    from e3_sdk import _cli_browser

    long_body = "\n\n".join(f"Line {i}" for i in range(40))
    items = [
        VfsNode(id=f"item:{i}", label=f"Item {i}", kind="page", preview_loader=lambda b=long_body: b)
        for i in range(25)
    ]
    root = VfsNode(id="r:planb", label="root", kind="dir", is_dir=True, children_loader=lambda: items)
    state = BrowserState(root=root)

    # Render once to populate _last_inner_h (height=20 -> body_h=14 -> inner_h=12 -> half_page=6)
    console = Console(width=100, height=20, force_terminal=True, color_system="truecolor")
    _cli_browser._render_frame(state, console, size=(100, 20))
    assert state._last_inner_h == 12
    assert state.half_page_step() == 6
    assert state.preview_scroll_step() == 6

    # Dual-pane: PgDn/PgUp/Ctrl-d/Ctrl-u jump left list by half-page; Home/End jump top/bottom
    state.handle_key("PGDN")
    assert state.frame.cursor == 6
    state.handle_key("CTRL_D")
    assert state.frame.cursor == 12
    state.handle_key("PGUP")
    assert state.frame.cursor == 6
    state.handle_key("CTRL_U")
    assert state.frame.cursor == 0
    state.handle_key("END")
    assert state.frame.cursor == 24
    state.handle_key("HOME")
    assert state.frame.cursor == 0

    # Dual-pane: J/K scroll preview pane by half-page without moving cursor
    state.handle_key("J")
    assert state.preview_scroll == 6
    assert state.frame.cursor == 0
    state.handle_key("K")
    assert state.preview_scroll == 0

    # Wide preview pager mode
    state.handle_key("TAB")
    assert state.wide_preview is True
    _cli_browser._render_frame(state, console, size=(100, 20))
    expected_max = state._last_preview_max_scroll
    assert expected_max is not None and expected_max > 0

    # '/' is silently ignored in wide_preview
    state.handle_key("/")
    assert state.filtering is False

    # UP/DOWN/j/k scroll preview ±1 without moving list cursor
    state.handle_key("DOWN")
    assert state.preview_scroll == 1
    assert state.frame.cursor == 0
    state.handle_key("j")
    assert state.preview_scroll == 2
    state.handle_key("UP")
    assert state.preview_scroll == 1
    state.handle_key("k")
    assert state.preview_scroll == 0

    # PGDN/CTRL_D/J/PGUP/CTRL_U/K scroll preview by half-page
    state.handle_key("PGDN")
    assert state.preview_scroll == 6
    state.handle_key("CTRL_D")
    assert state.preview_scroll == 12
    state.handle_key("J")
    assert state.preview_scroll == 18
    state.handle_key("PGUP")
    assert state.preview_scroll == 12
    state.handle_key("CTRL_U")
    assert state.preview_scroll == 6
    state.handle_key("K")
    assert state.preview_scroll == 0

    # g/HOME and G/END jump preview top/bottom
    state.handle_key("G")
    assert state.preview_scroll == expected_max
    state.handle_key("g")
    assert state.preview_scroll == 0
    state.handle_key("END")
    assert state.preview_scroll == expected_max
    state.handle_key("HOME")
    assert state.preview_scroll == 0
    assert state.frame.cursor == 0

    # Leaving wide_preview restores list navigation and resets scroll on move
    state.handle_key("ESC")
    assert state.wide_preview is False
    state.handle_key("J")
    assert state.preview_scroll == 6
    state.handle_key("DOWN")
    assert state.frame.cursor == 1
    assert state.preview_scroll == 0
    assert state._last_preview_max_scroll is None

    # Tall terminal (height=50 -> inner_h=42): PgDn/PgUp jump half-page (21), J/K cap at 8
    _cli_browser._render_frame(state, console, size=(100, 50))
    assert state._last_inner_h == 42
    assert state.half_page_step() == 21
    assert state.preview_scroll_step() == 8
    state.handle_key("PGDN")
    assert state.frame.cursor == 22
    state.handle_key("PGUP")
    assert state.frame.cursor == 1
    state.handle_key("J")
    assert state.preview_scroll == 8
    state.handle_key("K")
    assert state.preview_scroll == 0


def test_help_overlay_scrolling():
    from rich.console import Console

    from e3_sdk import _cli_browser

    root = VfsNode(id="r:helpscroll", label="root", kind="dir", is_dir=True, children_loader=lambda: [])
    state = BrowserState(root=root)
    console = Console(width=80, height=18, force_terminal=True, color_system="truecolor")

    state.handle_key("?")
    assert state.show_help is True
    assert state.help_scroll == 0

    frame_top = _cli_browser._render_frame(state, console, size=(80, 18))
    assert state._last_help_max_scroll > 0
    assert f"(1/" in frame_top
    assert "Keybindings (↑/↓ scroll, Esc/? close)" in frame_top

    state.handle_key("DOWN")
    assert state.help_scroll == 1
    state.handle_key("j")
    assert state.help_scroll == 2
    state.handle_key("UP")
    assert state.help_scroll == 1
    state.handle_key("k")
    assert state.help_scroll == 0

    state.handle_key("PGDN")
    assert state.help_scroll == state.half_page_step()
    state.handle_key("CTRL_D")
    assert state.help_scroll == state.half_page_step() * 2
    state.handle_key("G")
    assert state.help_scroll == state._last_help_max_scroll
    frame_bot = _cli_browser._render_frame(state, console, size=(80, 18))
    assert "Quit" in frame_bot
    assert f"({state._last_help_max_scroll + 1}/" in frame_bot

    state.handle_key("g")
    assert state.help_scroll == 0

    # ESC / ? / arbitrary key close help and reset help_scroll
    state.handle_key("DOWN")
    assert state.help_scroll == 1
    state.handle_key("ESC")
    assert state.show_help is False
    assert state.help_scroll == 0

    state.handle_key("?")
    state.handle_key("j")
    state.handle_key("?")
    assert state.show_help is False
    assert state.help_scroll == 0


def test_read_key_decodes_ctrl_d_ctrl_u_and_home_end():
    import os

    from e3_sdk._cli_browser import _read_key

    cases = [
        (b"\x04", "CTRL_D"),
        (b"\x15", "CTRL_U"),
        (b"\x1b[1~", "HOME"),
        (b"\x1b[4~", "END"),
        (b"\x1b[7~", "HOME"),
        (b"\x1b[8~", "END"),
    ]
    r_fd, w_fd = os.pipe()
    try:
        for payload, expected in cases:
            os.write(w_fd, payload)
            assert _read_key(r_fd, timeout=0.5) == expected
    finally:
        os.close(r_fd)
        os.close(w_fd)


def _make_test_png(width: int, height: int, rgb: tuple[int, int, int] = (40, 160, 220)) -> bytes:
    import struct
    import zlib

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def test_standalone_image_preview_halfblock_and_kitty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_preview import HydratedImage, PreviewPayload, TerminalCapabilities, inspect_image_basic

    png_bytes = _make_test_png(20, 10)
    img_path = tmp_path / "photo.png"
    img_path.write_bytes(png_bytes)
    img_meta = inspect_image_basic(png_bytes, "photo.png")
    payload = PreviewPayload(
        text="# photo.png\n\n- Format: PNG\n- Dimensions: 20x10",
        mode="image",
        badge="IMG 20x10",
        image_path=img_path,
        image_meta=img_meta,
    )
    node = VfsNode(
        id="img1",
        label="photo.png",
        kind="file",
        rel_path="photo.png",
        preview_loader=lambda: payload.text,
    )
    root = VfsNode(
        id="root",
        label="root",
        kind="root",
        rel_path="",
        is_dir=True,
        children_loader=lambda: [node],
    )

    class _StaticImgLoader:
        def __init__(self, caps: TerminalCapabilities) -> None:
            self._caps = caps

        def get_children_state(self, n):
            return ("ready", [node], None)

        def get_preview_state(self, n):
            return ("ready", payload.text)

        def get_preview_payload(self, n):
            return payload if n.id == "img1" else None

        def schedule_preload(self, reqs):
            pass

    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((90, 24))
    )
    hb_caps = TerminalCapabilities(
        color_system="truecolor",
        no_color=False,
        kitty_graphics=False,
        has_pdftoppm=False,
        has_pdftotext=False,
        has_pdfinfo=False,
        has_mutool=False,
        has_chafa=False,
    )
    tc_console = Console(width=90, height=24, force_terminal=True, color_system="truecolor")
    state_hb = BrowserState(root=root, loader=_StaticImgLoader(hb_caps))  # type: ignore[arg-type]
    hb_frame = _cli_browser._render_frame(state_hb, tc_console)
    assert "IMG 20x10 · halfblock" in hb_frame
    assert "▀" in hb_frame
    _assert_frame_borders(_apply_ansi_to_grid(hb_frame, 90, 24), 90, 24, dual=True)

    # Kitty mode emits APC placement AND halfblock fallback
    kitty_caps = TerminalCapabilities(
        color_system="truecolor",
        no_color=False,
        kitty_graphics=True,
        has_pdftoppm=False,
        has_pdftotext=False,
        has_pdfinfo=False,
        has_mutool=False,
        has_chafa=False,
    )
    state_k = BrowserState(root=root, loader=_StaticImgLoader(kitty_caps))  # type: ignore[arg-type]
    k_res = _cli_browser._build_frame_rows(state_k, tc_console)
    state_k.apply_frame_feedback(k_res.feedback)
    k_frame = "".join(k_res.rows)
    assert "\x1b_Ga=T,f=100," in k_res.kitty_overlay
    assert "▀" in k_frame  # fallback pixels remain underneath

    # Raw mode suppresses image visualization
    state_k.raw_preview = True
    raw_res = _cli_browser._build_frame_rows(state_k, tc_console)
    state_k.apply_frame_feedback(raw_res.feedback)
    raw_frame = "".join(raw_res.rows)
    assert raw_res.kitty_overlay == ""
    assert "[RAW]" in raw_frame


def test_markdown_inline_images_scroll_clipping_and_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import re

    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_preview import HydratedImage, PreviewPayload, TerminalCapabilities, inspect_image_basic

    png_bytes = _make_test_png(16, 8, rgb=(220, 80, 40))
    img_path = tmp_path / "diag.png"
    img_path.write_bytes(png_bytes)
    img_meta = inspect_image_basic(png_bytes, "diag.png")
    url1 = "https://e3.example/img1.png"
    url2 = "https://e3.example/img2.png"
    md_text = "\n".join(
        [
            "# Notes",
            "",
            f"![First]({url1})",
            "",
            "Middle paragraph",
            "",
            f"![Second]({url2})",
            "",
            "See [Course Home](https://e3.example/course).",
        ]
    )
    payload = PreviewPayload(
        text=md_text,
        mode="markdown",
        badge="md",
        inline_images={
            url1: HydratedImage(path=img_path, meta=img_meta),
            url2: HydratedImage(path=img_path, meta=img_meta),
        },
    )
    node = VfsNode(
        id="md1",
        label="notes.md",
        kind="file",
        rel_path="notes.md",
        preview_loader=lambda: md_text,
    )
    root = VfsNode(
        id="root",
        label="root",
        kind="root",
        rel_path="",
        is_dir=True,
        children_loader=lambda: [node],
    )

    class _StaticMdLoader:
        def __init__(self, caps: TerminalCapabilities) -> None:
            self._caps = caps

        def get_children_state(self, n):
            return ("ready", [node], None)

        def get_preview_state(self, n):
            return ("ready", md_text)

        def get_preview_payload(self, n):
            return payload if n.id == "md1" else None

        def schedule_preload(self, reqs):
            pass

    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((90, 22))
    )
    kitty_caps = TerminalCapabilities(
        color_system="truecolor",
        no_color=False,
        kitty_graphics=True,
        has_pdftoppm=False,
        has_pdftotext=False,
        has_pdfinfo=False,
        has_mutool=False,
        has_chafa=False,
    )
    tc_console = Console(width=90, height=22, force_terminal=True, color_system="truecolor")
    state = BrowserState(root=root, loader=_StaticMdLoader(kitty_caps))  # type: ignore[arg-type]
    res0 = _cli_browser._build_frame_rows(state, tc_console, size=(90, 22))
    state.apply_frame_feedback(res0.feedback)
    frame0 = "".join(res0.rows)
    assert "2 img" in frame0
    assert "▀" in frame0
    # At scroll=0, first image is fully visible -> Kitty placement emitted
    placements_0 = re.findall(r"\x1b\[(\d+);(\d+)H\x1b_Ga=T,f=100,", res0.kitty_overlay)
    assert len(placements_0) >= 1
    first_row_0 = int(placements_0[0][0])

    # Link after inline images must have offset > 4 (shifted past image block rows)
    assert state._preview_links
    course_link = next(lnk for lnk in state._preview_links if "e3.example/course" in lnk.url)
    assert course_link.line > 10

    # Scroll down by 1 -> placement screen row shifts up by 1 (or gets clipped cleanly)
    state.preview_scroll = 1
    res1 = _cli_browser._build_frame_rows(state, tc_console, size=(90, 22))
    state.apply_frame_feedback(res1.feedback)
    placements_1 = re.findall(r"\x1b\[(\d+);(\d+)H\x1b_Ga=T,f=100,", res1.kitty_overlay)
    if placements_1:
        assert int(placements_1[0][0]) == first_row_0 - 1

    # Partial clip of top image (scroll past its caption + 1 row) omits top image from Kitty overlay
    state.preview_scroll = 4
    res_clipped = _cli_browser._build_frame_rows(state, tc_console, size=(90, 22))
    placements_clipped = re.findall(r"\x1b\[(\d+);(\d+)H\x1b_Ga=T,f=100,", res_clipped.kitty_overlay)
    for row_str, _col_str in placements_clipped:
        assert int(row_str) >= 5  # never above body_top_row + 1


def test_async_loader_progressively_hydrates_markdown_inline_images() -> None:
    import time

    from e3_sdk._cli_browser import _AsyncVfsLoader
    from e3_sdk._cli_preview import TerminalCapabilities

    png_bytes = _make_test_png(10, 6)
    img_url = "https://e3.nycu.edu.tw/pluginfile.php/1/mod_page/content/0/chart.png"
    md_text = f"# Report\n\n![Chart]({img_url})\n"

    class _SlowImageClient:
        base_url = "https://e3.nycu.edu.tw"

        def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
            assert url == img_url
            return png_bytes

    caps = TerminalCapabilities(
        color_system="truecolor",
        no_color=False,
        kitty_graphics=False,
        has_pdftoppm=False,
        has_pdftotext=False,
        has_pdfinfo=False,
        has_mutool=False,
        has_chafa=False,
    )
    node = VfsNode(
        id="page1",
        label="report.md",
        kind="page",
        rel_path="report.md",
        preview_loader=lambda: md_text,
    )
    loader = _AsyncVfsLoader(client=_SlowImageClient(), caps=caps, preview_debounce=0.0)
    try:
        loader.request_preview(node)
        deadline = time.monotonic() + 3.0
        hydrated = False
        while time.monotonic() < deadline:
            payload = loader.get_preview_payload(node)
            if payload is not None and img_url in payload.inline_images:
                hydrated = True
                break
            time.sleep(0.02)
        assert hydrated is True
        payload = loader.get_preview_payload(node)
        assert payload is not None
        assert payload.inline_images[img_url].path.exists()
        assert payload.inline_images[img_url].meta["dimensions"] == "10x6"
    finally:
        loader.close()


def test_preview_chrome_media_headers_and_status_styles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_preview import HydratedImage, PreviewPayload, TerminalCapabilities, inspect_image_basic

    monkeypatch.setattr(
        _cli_browser.shutil, "get_terminal_size", lambda fallback: os.terminal_size((90, 22))
    )
    tc_console = Console(width=90, height=22, force_terminal=True, color_system="truecolor")

    # 1. Media header helper emits ruled dim + cyan [IMG] / [PDF p.1/3]
    img_hdr = _cli_browser._format_preview_media_header("IMG", "photo.png · 20x10 · halfblock", 48, tc_console)
    assert "\x1b[2m── \x1b[0m" in img_hdr
    assert "\x1b[36m[IMG]\x1b[0m" in img_hdr
    assert "\x1b[2m photo.png · 20x10 · halfblock\x1b[0m" in img_hdr

    pdf_hdr = _cli_browser._format_preview_media_header("PDF p.1/3", "halfblock · [/] page, m raw", 48, tc_console)
    assert "\x1b[36m[PDF p.1/3]\x1b[0m" in pdf_hdr
    assert "\x1b[2m── \x1b[0m" in pdf_hdr

    # Verify standalone image frame uses styled header
    png_bytes = _make_test_png(20, 10)
    img_path = tmp_path / "photo.png"
    img_path.write_bytes(png_bytes)
    img_payload = PreviewPayload(
        text="# photo.png",
        mode="image",
        badge="IMG 20x10",
        image_path=img_path,
        image_meta=inspect_image_basic(png_bytes, "photo.png"),
    )
    img_node = VfsNode(id="img1", label="photo.png", kind="file", rel_path="photo.png", preview_loader=lambda: "# photo.png")
    root = VfsNode(id="root", label="root", kind="root", rel_path="", is_dir=True, children_loader=lambda: [img_node])
    caps = TerminalCapabilities(
        color_system="truecolor",
        no_color=False,
        kitty_graphics=False,
        has_pdftoppm=False,
        has_pdftotext=False,
        has_pdfinfo=False,
        has_mutool=False,
        has_chafa=False,
    )

    class _StatusLoader:
        def __init__(self, mode: str) -> None:
            self._caps = caps
            self._mode = mode

        def get_children_state(self, n):
            return ("ready", [img_node], None)

        def get_preview_state(self, n):
            if self._mode == "loading":
                return ("loading", "")
            if self._mode == "error":
                return ("error", "Preview unavailable: network timeout")
            return ("ready", img_payload.text)

        def get_preview_payload(self, n):
            return img_payload if self._mode == "image" and n.id == "img1" else None

        def schedule_preload(self, reqs):
            pass

    state_img = BrowserState(root=root, loader=_StatusLoader("image"))  # type: ignore[arg-type]
    frame_img = _cli_browser._render_frame(state_img, tc_console)
    assert "\x1b[36m[IMG]\x1b[0m" in frame_img
    assert "\x1b[2m── \x1b[0m" in frame_img

    # 2. PDF frame uses styled [PDF p.1/3] header
    pdf_path = tmp_path / "doc.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Page>>endobj\n")
    pdf_payload = PreviewPayload(text="# doc.pdf", mode="pdf", badge="PDF 3p", pdf_path=pdf_path, pdf_pages=3)
    pdf_caps = TerminalCapabilities(
        color_system="truecolor",
        no_color=False,
        kitty_graphics=False,
        has_pdftoppm=True,
        has_pdftotext=False,
        has_pdfinfo=False,
        has_mutool=False,
        has_chafa=False,
    )
    monkeypatch.setattr(
        _cli_browser, "render_pdf_page_halfblock", lambda *a, **kw: ["\x1b[38;2;1;2;3;48;2;4;5;6m▀\x1b[0m"]
    )

    class _PdfStyleLoader:
        _caps = pdf_caps

        def get_children_state(self, n):
            return ("ready", [img_node], None)

        def get_preview_state(self, n):
            return ("ready", pdf_payload.text)

        def get_preview_payload(self, n):
            return pdf_payload

        def schedule_preload(self, reqs):
            pass

    state_pdf = BrowserState(root=root, loader=_PdfStyleLoader())  # type: ignore[arg-type]
    frame_pdf = _cli_browser._render_frame(state_pdf, tc_console)
    assert "\x1b[36m[PDF p.1/3]\x1b[0m" in frame_pdf
    assert "\x1b[2m── \x1b[0m" in frame_pdf

    # 3. Right-pane loading renders metadata as formatted Markdown with cyan loading status
    state_load = BrowserState(root=root, loader=_StatusLoader("loading"))  # type: ignore[arg-type]
    frame_load = _cli_browser._render_frame(state_load, tc_console)
    assert "# " not in frame_load
    assert "\x1b[36m" in frame_load and "Loading preview..." in frame_load

    # 4. Right-pane Preview unavailable renders in bold red
    state_err = BrowserState(root=root, loader=_StatusLoader("error"))  # type: ignore[arg-type]
    frame_err = _cli_browser._render_frame(state_err, tc_console)
    assert "\x1b[1;31mPreview unavailable: network timeout\x1b[0m" in frame_err


def test_open_local_file_key_config_sync_async_and_cache_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import stat
    import time

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig, ClipboardStagingCache
    from e3_sdk._cli_preview import PreviewTempCache

    file_url = "https://e3.example/pluginfile.php/1/mod_resource/content/1/slides.pdf"
    file_bytes = b"%PDF-1.4\nhello local open"
    file_node = VfsNode(
        id="f1",
        label="slides.pdf",
        kind="file",
        rel_path="slides.pdf",
        downloadable=True,
        meta={"remote_file": {"url": file_url, "filename": "slides.pdf", "size": len(file_bytes)}},
    )
    dir_node = VfsNode(id="d1", label="folder", kind="folder", rel_path="folder", is_dir=True, children_loader=lambda: [])
    skip_node = VfsNode(
        id="s1",
        label="video",
        kind="supervideo",
        rel_path="video",
        downloadable=False,
        meta={"remote_file": {"url": "https://e3.example/v", "filename": "v"}, "skipped_reason": "supervideo skipped"},
    )
    root = VfsNode(
        id="root",
        label="root",
        kind="root",
        is_dir=True,
        children_loader=lambda: [file_node, dir_node, skip_node],
    )

    # open_file_default="local" flips o/O on remote files only; non-files keep o -> browser.
    cfg_local = BrowseCopyConfig(open_file_default="local")
    st_local = BrowserState(root=root, copy_config=cfg_local)
    assert st_local.highlighted is file_node
    assert st_local.handle_key("o") == "open_local_file"
    assert st_local.handle_key("O") == "open_in_browser"
    st_local.handle_key("j")  # dir_node
    assert st_local.highlighted is dir_node
    assert st_local.handle_key("o") == "open_in_browser"
    assert st_local.handle_key("O") == "open_local_file"

    # Guardrails: directory, non-downloadable, SSH, oversized.
    opened: list[Path] = []
    _cli_browser._run_open_local_file_action(st_local, opener=lambda p: (opened.append(p) or True, "ok"))
    assert "Cannot open a folder" in st_local.status
    st_local.handle_key("j")  # skip_node
    assert st_local.highlighted is skip_node
    _cli_browser._run_open_local_file_action(st_local, opener=lambda p: (opened.append(p) or True, "ok"))
    assert "supervideo skipped" in st_local.status
    st_local.handle_key("g")  # back to file_node
    assert st_local.highlighted is file_node
    monkeypatch.setattr(_cli_browser, "is_ssh_session", lambda: True)
    _cli_browser._run_open_local_file_action(st_local)
    assert "SSH session" in st_local.status
    monkeypatch.setattr(_cli_browser, "is_ssh_session", lambda: False)

    # Synchronous 3-tier reuse: temp_cache img: prefix hit -> zero network fetch, 0o444 read-only!
    open_cache = ClipboardStagingCache(cache_dir=tmp_path / "open", read_only=True)
    clip_cache = ClipboardStagingCache(cache_dir=tmp_path / "clip", read_only=False)
    temp_cache = PreviewTempCache()
    fetch_calls: list[str] = []

    class _CountingClient:
        def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
            fetch_calls.append(url)
            return file_bytes

    try:
        temp_cache.put_bytes(file_bytes, cache_key=f"img:{file_url}", suffix=".pdf")
        _cli_browser._run_open_local_file_action(
            st_local,
            client=_CountingClient(),
            opener=lambda p: (opened.append(p) or True, "ok"),
            open_cache=open_cache,
            staging_cache=clip_cache,
            temp_cache=temp_cache,
        )
        assert fetch_calls == []
        assert len(opened) == 1
        assert opened[0].parent.parent == (tmp_path / "open")
        assert opened[0].read_bytes() == file_bytes
        if os.name == "posix":
            assert stat.S_IMODE(opened[0].stat().st_mode) == 0o444
        assert "read-only; press d to save" in st_local.status
    finally:
        temp_cache.close()

    # Async loader: clipboard_cache hit reuses file with zero network fetch; cold miss fetches once.
    open_cache_a = ClipboardStagingCache(cache_dir=tmp_path / "open_a", read_only=True)
    clip_cache_a = ClipboardStagingCache(cache_dir=tmp_path / "clip_a", read_only=False)
    clip_cache_a.stage_bytes(file_bytes, cache_key=file_url, filename="slides.pdf")
    async_opened: list[Path] = []
    async_fetches: list[str] = []

    class _AsyncClient:
        def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
            async_fetches.append(url)
            return file_bytes

    loader = _cli_browser._AsyncVfsLoader(
        client=_AsyncClient(),
        staging_cache=clip_cache_a,
        open_cache=open_cache_a,
    )
    try:
        st_async = BrowserState(root=root, loader=loader)
        st_async.frame.cursor = 0
        _cli_browser._run_open_local_file_action(
            st_async,
            opener=lambda p: (async_opened.append(p) or True, "ok"),
            loader=loader,
        )
        deadline = time.monotonic() + 3.0
        events: list[tuple[str, str, str]] = []
        while time.monotonic() < deadline:
            events = loader.consume_open_events()
            if events:
                break
            time.sleep(0.02)
        assert events and "read-only; press d to save" in events[0][0]
        assert async_fetches == []
        assert len(async_opened) == 1
        assert async_opened[0].parent.parent == (tmp_path / "open_a")
        if os.name == "posix":
            assert stat.S_IMODE(async_opened[0].stat().st_mode) == 0o444
    finally:
        loader.close()


def test_open_local_file_rich_detail_single_and_multi_attachments(tmp_path: Path) -> None:
    import os
    import stat
    import time

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig, ClipboardStagingCache

    att1_url = "https://e3.example/pluginfile.php/1/mod_forum/attachment/1/notice.pdf"
    att2_url = "https://e3.example/pluginfile.php/1/mod_assign/introattachment/1/spec.pdf"
    att3_url = "https://e3.example/pluginfile.php/1/mod_assign/submission/1/hw1.pdf"
    pdf_bytes = b"%PDF-1.4\nattachment"

    att1 = VfsNode(
        id="att1",
        label="notice.pdf",
        kind="file",
        rel_path="notice.pdf",
        downloadable=True,
        meta={"remote_file": {"url": att1_url, "filename": "notice.pdf", "size": len(pdf_bytes)}},
    )
    att2 = VfsNode(
        id="att2",
        label="spec.pdf",
        kind="file",
        rel_path="spec.pdf",
        downloadable=True,
        meta={"remote_file": {"url": att2_url, "filename": "spec.pdf", "size": len(pdf_bytes)}},
    )
    att3 = VfsNode(
        id="att3",
        label="hw1.pdf",
        kind="file",
        rel_path="hw1.pdf",
        downloadable=True,
        meta={"remote_file": {"url": att3_url, "filename": "hw1.pdf", "size": len(pdf_bytes)}},
    )
    single_disc = VfsNode(
        id="disc1",
        label="Announcement",
        kind="discussion",
        is_dir=True,
        preview_loader=lambda: "# Announcement",
        children_loader=lambda: [att1],
    )
    multi_assign = VfsNode(
        id="asg1",
        label="HW1",
        kind="assignment",
        is_dir=True,
        preview_loader=lambda: "# HW1",
        children_loader=lambda: [att2, att3],
    )
    empty_page = VfsNode(
        id="pg1",
        label="Empty Page",
        kind="page",
        is_dir=True,
        preview_loader=lambda: "# Page",
        children_loader=lambda: [],
    )
    general_folder = VfsNode(
        id="fld1",
        label="Folder",
        kind="folder",
        is_dir=True,
        children_loader=lambda: [att1],
    )
    root = VfsNode(
        id="root",
        label="root",
        kind="root",
        is_dir=True,
        children_loader=lambda: [single_disc, multi_assign, empty_page, general_folder],
    )

    class _FakeClient:
        def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
            return pdf_bytes

    # Even with open_file_default="local", Rich Detail keeps o -> browser, O -> open_local_file.
    st = BrowserState(root=root, copy_config=BrowseCopyConfig(open_file_default="local"))
    assert st.highlighted is single_disc
    assert st.handle_key("o") == "open_in_browser"
    assert st.handle_key("O") == "open_local_file"

    # Synchronous single attachment opens read-only 0o444.
    open_cache = ClipboardStagingCache(cache_dir=tmp_path / "open", read_only=True)
    opened: list[Path] = []
    _cli_browser._run_open_local_file_action(
        st,
        client=_FakeClient(),
        opener=lambda p: (opened.append(p) or True, "ok"),
        open_cache=open_cache,
    )
    assert len(opened) == 1 and opened[0].name == "notice.pdf"
    if os.name == "posix":
        assert stat.S_IMODE(opened[0].stat().st_mode) == 0o444
    assert "Opened notice.pdf (read-only; press d to save)" == st.status

    # Multi-attachment assignment prompts user to press Enter.
    st.handle_key("j")
    assert st.highlighted is multi_assign
    _cli_browser._run_open_local_file_action(
        st,
        client=_FakeClient(),
        opener=lambda p: (opened.append(p) or True, "ok"),
        open_cache=open_cache,
    )
    assert len(opened) == 1
    assert st.status == "2 attachments; press Enter to choose."

    # Rich Detail with 0 downloadable attachments reports clearly.
    st.handle_key("j")
    assert st.highlighted is empty_page
    _cli_browser._run_open_local_file_action(
        st,
        client=_FakeClient(),
        opener=lambda p: (opened.append(p) or True, "ok"),
        open_cache=open_cache,
    )
    assert st.status == "No downloadable attachments; press o for browser."

    # General folder with 1 file still refuses local open.
    st.handle_key("j")
    assert st.highlighted is general_folder
    _cli_browser._run_open_local_file_action(
        st,
        client=_FakeClient(),
        opener=lambda p: (opened.append(p) or True, "ok"),
        open_cache=open_cache,
    )
    assert st.status == "Cannot open a folder locally; press o for browser or d to download."

    # Async loader resolves single attachment off-thread.
    loader = _cli_browser._AsyncVfsLoader(
        client=_FakeClient(),
        open_cache=ClipboardStagingCache(cache_dir=tmp_path / "open_async", read_only=True),
    )
    try:
        st_a = BrowserState(root=root, loader=loader)
        assert st_a.highlighted is single_disc
        async_opened: list[Path] = []
        _cli_browser._run_open_local_file_action(
            st_a,
            opener=lambda p: (async_opened.append(p) or True, "ok"),
            loader=loader,
        )
        deadline = time.monotonic() + 3.0
        events: list[tuple[str, str, str]] = []
        while time.monotonic() < deadline:
            events = loader.consume_open_events()
            if events:
                break
            time.sleep(0.02)
        assert events and events[0][0] == "Opened notice.pdf (read-only; press d to save)"
        assert len(async_opened) == 1 and async_opened[0].name == "notice.pdf"
    finally:
        loader.close()


def test_inline_image_link_mode_focus_and_open_local(tmp_path):
    import base64
    import stat

    from rich.console import Console

    from e3_sdk import _cli_browser, _cli_preview
    from e3_sdk._cli_clipboard import ClipboardStagingCache

    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )
    img_path = tmp_path / "cached_img.png"
    img_path.write_bytes(png_bytes)

    base = "https://e3.example"
    ws_img = f"{base}/webservice/pluginfile.php/10/mod_forum/post/1/bottle%20%281%29.jpg"
    browser_img = f"{base}/pluginfile.php/10/mod_forum/post/1/bottle%20%281%29.jpg"
    md = f"Lost water bottle\n\n![image]({ws_img})\n"
    leaf = VfsNode(id="disc_img", label="Lost bottle", kind="discussion", preview_loader=lambda: md)
    root = VfsNode(id="root", label="announcements", kind="dir", is_dir=True, children_loader=lambda: [leaf])
    payload = _cli_preview.PreviewPayload(
        mode="markdown",
        text=md,
        inline_images={
            ws_img: _cli_preview.HydratedImage(path=img_path, meta={"dimensions": "280x497"})
        },
    )

    class _PayloadLoader:
        def get_children_state(self, node):
            return ("ready", [leaf], None) if node.id == "root" else ("ready", [], None)

        def get_preview_state(self, node):
            return ("ready", payload.text)

        def get_preview_payload(self, node):
            return payload

        def request_children(self, node, **kw):
            pass

        def request_preview(self, node, **kw):
            pass

    state = BrowserState(root=root, loader=_PayloadLoader(), base_url=base)
    console = Console(width=120, height=30, force_terminal=True, color_system="truecolor")

    # Initial frame registers hydrated inline image header as a focusable link.
    init_res = _cli_browser._build_frame_rows(state, console, size=(120, 30))
    state.apply_frame_feedback(init_res.feedback)
    assert len(state._preview_links) == 1
    lnk = state._preview_links[0]
    assert lnk.url == browser_img
    assert lnk.local_path == img_path
    assert lnk.line == 1

    # Pressing f stays in focus mode after re-render and shows O in footer controls.
    state.handle_key("f")
    res_focus = _cli_browser._build_frame_rows(state, console, size=(120, 30))
    state.apply_frame_feedback(res_focus.feedback)
    rows_focus = res_focus.rows
    assert state.link_mode == "focus"
    assert "[LINKS]" in rows_focus[1]
    assert "Enter/O/y/u/Esc" in rows_focus[-2]
    rows_wide = _cli_browser._build_frame_rows(state, console, size=(160, 30)).rows
    assert "O local" in rows_wide[-2]

    # Pressing O in focus mode stages the image read-only (0o444) and opens it.
    assert state.handle_key("O") == "open_focused_link_local"
    open_cache = ClipboardStagingCache(cache_dir=tmp_path / "open_cache", read_only=True)
    opened: list[Path] = []
    _cli_browser._run_open_link_local_action(
        state,
        opener=lambda p: (opened.append(p) or True, "ok"),
        open_cache=open_cache,
    )
    assert len(opened) == 1
    assert opened[0].name == "bottle (1).jpg"
    assert stat.S_IMODE(opened[0].stat().st_mode) == 0o444
    assert state.status == "Opened bottle (1).jpg (read-only; press d to save)"

    # Switching to list view preserves local_path and supports O as well.
    state.handle_key("u")
    assert state.link_mode == "list"
    assert state.focused_link() is not None
    assert state.focused_link().local_path == img_path
    assert state.handle_key("O") == "open_focused_link_local"
    opened_list: list[Path] = []
    _cli_browser._run_open_link_local_action(
        state,
        opener=lambda p: (opened_list.append(p) or True, "ok"),
        open_cache=open_cache,
    )
    assert len(opened_list) == 1

    # Normal web link without local_path reports a clear light status on O.
    state._preview_links = [
        _cli_browser._PreviewLink(url="https://example.org", label="Example", line=0, col_start=0, col_end=7)
    ]
    state.link_mode = "focus"
    state.link_cursor = 0
    _cli_browser._run_open_link_local_action(
        state,
        opener=lambda p: (opened_list.append(p) or True, "ok"),
        open_cache=open_cache,
    )
    assert state.status == "Not a cached local image; press o to open in browser."
    assert len(opened_list) == 1


def test_link_mode_no_fallback_after_zero_link_render_and_rebuild_on_exit():
    from rich.console import Console

    from e3_sdk import _cli_browser, _cli_preview
    from e3_sdk._cli_clipboard import BrowseCopyConfig

    base = "https://e3.example"
    md_with_img = f"Notice\n\n![pic]({base}/pic.png)\n"
    leaf = VfsNode(id="item1", label="Notice", kind="discussion", preview_loader=lambda: md_with_img)
    root = VfsNode(id="root", label="announcements", kind="dir", is_dir=True, children_loader=lambda: [leaf])

    current_payload = {"val": _cli_preview.PreviewPayload(mode="markdown", text="Plain text only.")}

    class _DynLoader:
        def get_children_state(self, node):
            return ("ready", [leaf], None) if node.id == "root" else ("ready", [], None)

        def get_preview_state(self, node):
            return ("ready", current_payload["val"].text)

        def get_preview_payload(self, node):
            return current_payload["val"]

        def request_children(self, node, **kw):
            pass

        def request_preview(self, node, **kw):
            pass

    state = BrowserState(
        root=root,
        loader=_DynLoader(),
        base_url=base,
        copy_config=BrowseCopyConfig(link_auto_expand=True),
    )
    console = Console(width=120, height=30, force_terminal=True, color_system="truecolor")

    # 1. After rendering a 0-link preview, even if underlying raw text has markdown links,
    #    _ensure_preview_links_fallback must NOT override the synced 0-link result.
    res_zero = _cli_browser._build_frame_rows(state, console, size=(120, 30))
    state.apply_frame_feedback(res_zero.feedback)
    assert state._preview_links == []
    assert state._preview_links_synced_key == ("item1", False, 1)
    # Force preview text to contain a link without re-rendering first:
    current_payload["val"] = _cli_preview.PreviewPayload(mode="markdown", text=md_with_img)
    assert state.enter_link_mode("focus") is False
    assert state.link_mode is None
    assert state.status == "No links in preview."

    # 2. Switching preview mode (m) clears _preview_links_synced_key so fallback works again.
    state.handle_key("m")
    assert state._preview_links_synced_key is None
    assert state.enter_link_mode("focus") is True
    assert state.link_mode == "focus"
    assert state.wide_preview is True

    # 3. If links disappear on the next rendered frame, _build_frame_rows exits link mode
    #    and recomputes layout so neither [LINKS] nor yellow border remains in the returned frame.
    current_payload["val"] = _cli_preview.PreviewPayload(mode="markdown", text="No links now.")
    res_rebuilt = _cli_browser._build_frame_rows(state, console, size=(120, 30))
    # _build_frame_rows itself is strictly read-only until feedback is applied:
    assert state.link_mode == "focus"
    assert state.wide_preview is True
    rows_rebuilt = res_rebuilt.rows
    assert "[LINKS]" not in rows_rebuilt[1]
    assert "\x1b[33m╭" not in rows_rebuilt[3]
    # Dual-pane restored (both announcements list border and Preview border appear on row 3).
    assert "announcements (1)" in rows_rebuilt[3]
    assert "Preview: Notice" in rows_rebuilt[3]
    state.apply_frame_feedback(res_rebuilt.feedback)
    assert state.link_mode is None
    assert state.wide_preview is False


def test_target_change_restores_auto_expanded_wide_preview_before_layout():
    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig

    leaf1 = VfsNode(id="l1", label="First", kind="discussion", preview_loader=lambda: "See https://example.org")
    leaf2 = VfsNode(id="l2", label="Second", kind="discussion", preview_loader=lambda: "No links")
    root = VfsNode(id="root", label="announcements", kind="dir", is_dir=True, children_loader=lambda: [leaf1, leaf2])

    state = BrowserState(
        root=root,
        copy_config=BrowseCopyConfig(link_auto_expand=True),
    )
    console = Console(width=120, height=30, force_terminal=True, color_system="truecolor")

    init_res = _cli_browser._build_frame_rows(state, console, size=(120, 30))
    state.apply_frame_feedback(init_res.feedback)
    assert state.enter_link_mode("focus") is True
    assert state.wide_preview is True
    assert state._link_auto_expanded is True

    # Move cursor to leaf2 and render; frame must already be dual-pane (not wide_preview).
    state.move(1)
    assert state.highlighted is leaf2
    res = _cli_browser._build_frame_rows(state, console, size=(120, 30))
    rows = res.rows
    state.apply_frame_feedback(res.feedback)
    assert state.link_mode is None
    assert state.wide_preview is False
    assert state._link_auto_expanded is False
    assert "[LINKS]" not in rows[1]
    assert "announcements (2)" in rows[3]
    assert "Preview: Second" in rows[3]


def test_prepare_frame_and_pure_paint_frame_contract():
    from dataclasses import FrozenInstanceError

    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig

    leaf = VfsNode(id="p1", label="Item", kind="discussion", preview_loader=lambda: "Visit https://example.org")
    root = VfsNode(id="root", label="announcements", kind="dir", is_dir=True, children_loader=lambda: [leaf])
    state = BrowserState(root=root, copy_config=BrowseCopyConfig(link_auto_expand=True))
    console = Console(width=120, height=30, force_terminal=True, color_system="truecolor")

    assert state.enter_link_mode("focus") is True
    prepared, feedback = _cli_browser._prepare_frame(state, console, size=(120, 30))
    assert prepared.link_mode == "focus"
    assert prepared.wide_preview is True
    assert prepared.preview_border == _cli_browser._THEME.border_active_mode
    with pytest.raises(FrozenInstanceError):
        prepared.link_mode = None  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        feedback.last_term_w = 1  # type: ignore[misc]

    painted = _cli_browser._paint_frame(prepared, console)
    res = _cli_browser._build_frame_rows(state, console, size=(120, 30))
    assert res.size == (120, 30)
    assert painted == res.rows


def test_build_frame_rows_is_strictly_read_only_on_state():
    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_clipboard import BrowseCopyConfig

    now = [100.0]
    leaf1 = VfsNode(id="a1", label="First", kind="discussion", preview_loader=lambda: "See https://example.org")
    leaf2 = VfsNode(id="a2", label="Second", kind="discussion", preview_loader=lambda: "No links")
    root = VfsNode(id="root", label="announcements", kind="dir", is_dir=True, children_loader=lambda: [leaf1, leaf2])
    state = BrowserState(
        root=root,
        copy_config=BrowseCopyConfig(link_auto_expand=True),
        _clock=lambda: now[0],
    )
    console = Console(width=120, height=20, force_terminal=True, color_system="truecolor")

    # Seed initial state via normal commit.
    state.current_entries()
    init = _cli_browser._build_frame_rows(state, console, size=(120, 20))
    state.apply_frame_feedback(init.feedback)
    assert state.enter_link_mode("focus") is True

    # Set an expired status, oversized scroll, and move to leaf2 (target change).
    state.set_status("Transient note", kind="light")
    now[0] += 10.0  # past _STATUS_LIGHT_TTL
    state.preview_scroll = 99
    state.move(1)

    snapshot = (
        state.status,
        state.status_set_at,
        state.link_mode,
        state.wide_preview,
        state._link_auto_expanded,
        state.preview_scroll,
        state._last_preview_node_id,
        state._last_term_w,
        state._last_inner_h,
        list(state._preview_links),
        list(state._unique_links),
        state._preview_links_synced_key,
        state.frame.cursor,
        state.frame.scroll,
        state.frame.anchor_id,
    )

    res = _cli_browser._build_frame_rows(state, console, size=(100, 18))

    # Zero mutation to state or state.frame during _build_frame_rows.
    assert (
        state.status,
        state.status_set_at,
        state.link_mode,
        state.wide_preview,
        state._link_auto_expanded,
        state.preview_scroll,
        state._last_preview_node_id,
        state._last_term_w,
        state._last_inner_h,
        list(state._preview_links),
        list(state._unique_links),
        state._preview_links_synced_key,
        state.frame.cursor,
        state.frame.scroll,
        state.frame.anchor_id,
    ) == snapshot

    # Rendered output already reflects reconciled state (no stale note, no [LINKS], dual-pane).
    assert "Transient note" not in res.rows[-2]
    assert "[LINKS]" not in res.rows[1]
    assert "announcements (2)" in res.rows[3]

    # Applying feedback commits every reconciled field cleanly.
    state.apply_frame_feedback(res.feedback)
    assert state.status == ""
    assert state.link_mode is None
    assert state.wide_preview is False
    assert state._link_auto_expanded is False
    assert state._last_preview_node_id == "a2"
    assert state._last_term_w == 100
    assert state.preview_scroll == 0
    assert state._preview_links_synced_key == ("a2", False, 1)


def test_async_loader_cached_markdown_inline_image_preserves_meta() -> None:
    import time

    from e3_sdk._cli_browser import _AsyncVfsLoader
    from e3_sdk._cli_preview import TerminalCapabilities

    png_bytes = _make_test_png(12, 8)
    img_url = "https://e3.nycu.edu.tw/pluginfile.php/1/mod_page/content/0/cached.png"
    md = f"Header\n\n![cached]({img_url})\n"

    class _NoFetchClient:
        base_url = "https://e3.nycu.edu.tw"

        def fetch_bytes(self, url: str, *, max_bytes: int | None = None) -> bytes:
            raise AssertionError(f"Unexpected network fetch for cached image: {url}")

    caps = TerminalCapabilities(
        color_system="truecolor",
        no_color=False,
        kitty_graphics=True,
        has_pdftoppm=False,
        has_pdftotext=False,
        has_pdfinfo=False,
        has_mutool=False,
        has_chafa=False,
    )
    node = VfsNode(id="md:cached", label="note.md", kind="page", preview_loader=lambda: md)
    loader = _AsyncVfsLoader(client=_NoFetchClient(), caps=caps)
    try:
        # Pre-seed PreviewTempCache so Stage 2 takes the cached hit path only.
        loader._temp_cache.put_bytes(png_bytes, cache_key=f"img:{img_url}", suffix=".png")
        loader.request_preview(node, refresh=False)
        deadline = time.monotonic() + 3.0
        payload = None
        while time.monotonic() < deadline:
            payload = loader.get_preview_payload(node)
            if payload is not None and img_url in payload.inline_images:
                break
            time.sleep(0.02)
        assert payload is not None
        assert img_url in payload.inline_images
        meta = payload.inline_images[img_url].meta
        assert meta.get("width") == "12"
        assert meta.get("height") == "8"
        assert meta.get("dimensions") == "12x8"
    finally:
        loader.close()


def test_explicit_refresh_status_tag_and_preview_content_structure() -> None:
    from e3_sdk import _cli_browser

    class _StateLoader:
        def __init__(self, st: str, text: str = "") -> None:
            self.st = st
            self.text = text

        def get_children_state(self, node):
            return (self.st, [], None)

        def get_preview_state(self, node):
            return (self.st, self.text)

        def get_dir_progress(self, node):
            return None

        def has_active_loads(self) -> bool:
            return self.st == "loading"

        def request_children(self, node, *, refresh: bool = True) -> None:
            pass

        def request_preview(self, node, *, refresh: bool = True, force_dir: bool = False) -> None:
            pass

    leaf = VfsNode(id="n1", label="Note", kind="page", preview_loader=lambda: "# Note\n\nBody")
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [leaf])

    # Loading separates Markdown header and status line without string concatenation splitting.
    load_loader = _StateLoader("loading")
    st_load = BrowserState(root=root, loader=load_loader)  # type: ignore[arg-type]
    pc_load = _cli_browser._read_preview_content(st_load, leaf, spinner="⠋")
    assert pc_load.state == "loading"
    assert pc_load.loading_header_md.startswith("# Note")
    assert pc_load.loading_status == "⠋ Loading preview..."

    # Refresh status uses explicit status_tag == "refresh" (independent of display text).
    st_load.refresh()
    assert st_load.status_tag == "refresh"
    st_load.set_status("Still loading...", kind="busy", tag="refresh")
    load_loader.st = "ready"
    st_load._clear_completed_refresh_status()
    assert st_load.status == ""
    assert st_load.status_tag is None

    # Untagged "Refreshing..." busy status is NOT cleared by refresh completion.
    st_load.set_status("Refreshing...", kind="busy")
    assert st_load.status_tag is None
    st_load._clear_completed_refresh_status()
    assert st_load.status == "Refreshing..."

    # Error preview carries explicit state="error" and error_message.
    err_loader = _StateLoader("error", "Network down")
    st_err = BrowserState(root=root, loader=err_loader)  # type: ignore[arg-type]
    pc_err = _cli_browser._read_preview_content(st_err, leaf, spinner="⠋")
    assert pc_err.state == "error"
    assert pc_err.error_message == "Network down"







