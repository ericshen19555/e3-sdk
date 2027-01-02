"""Tests for course overview timeline, folder compaction DP, config, adaptive preview, and jump nav."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Any

import pytest

from e3_sdk._cli_config import (
    OVERVIEW_INCLUDE_CHOICES,
    load_config_lenient,
    render_default_config_template,
    resolve_effective_entries,
    resolve_tui_overview_include,
)
from e3_sdk._cli_overview import (
    FolderEvent,
    build_course_overview_root,
    cluster_folder_item_events,
    compact_timeline_folder_events,
)
from e3_sdk._cli_vfs import VfsNode, build_course_root
from e3_sdk.domains.courses import ParsedCourse
from e3_sdk.domains.materials import MaterialFile, MaterialItem, build_course_materials


def _make_course(cid: int = 101) -> ParsedCourse:
    return ParsedCourse(
        id=cid,
        shortname="1151.CS101",
        fullname="1151.CS101.Networks",
        term="1151",
        code="CS101",
        title_zh="計算機網路",
        title_en="Networks",
        display_title="計算機網路",
        category="CS",
        is_test_zone=False,
        is_ict=False,
        archive_path="1151/CS101",
    )


def _mf(name: str, filepath: str, ts: int) -> MaterialFile:
    return MaterialFile(
        key=f"{filepath}{name}",
        filename=name,
        filepath=filepath,
        url=f"https://e3.example/files/{name}",
        size=1024,
        ext="pdf",
        kind="doc",
        is_video=False,
        timemodified=ts,
    )


def _folder_item(cmid: int, title: str, files: list[MaterialFile], *, timemodified: int = 0) -> MaterialItem:
    return MaterialItem(
        cmid=cmid,
        instance=cmid,
        modname="folder",
        kind="folder",
        title=title,
        section_id=1,
        section_name="Week 1",
        visible=True,
        description="",
        afterlink="",
        url=None,
        href=None,
        files=files,
        intro_files=[],
        dates={},
        raw_dates=[],
        timemodified=timemodified,
    )


def test_build_course_materials_backfills_folder_timemodified():
    sections = [
        {
            "id": 1,
            "name": "General",
            "modules": [
                {
                    "id": 500,
                    "instance": 10,
                    "modname": "folder",
                    "name": "Empty Folder",
                    "contents": [],
                    "contentsinfo": {},
                }
            ],
        }
    ]
    mat = build_course_materials(
        101,
        sections,
        folder_map={500: {"coursemodule": 500, "intro": "<p>hi</p>", "timemodified": 1700001234, "introfiles": []}},
    )
    assert len(mat.items) == 1
    assert mat.items[0].timemodified == 1700001234


def test_overview_config_validation_env_and_template(tmp_path: Path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        '[tui]\noverview_include = ["Announcements", "bad_type", "grades", "grades"]\n',
        encoding="utf-8",
    )
    loaded = load_config_lenient(cfg_path)
    assert "overview_open_mode" not in loaded.sections.get("tui", {})
    assert loaded.sections["tui"]["overview_include"] == ["announcements", "grades"]
    assert any("bad_type" in issue.message for issue in loaded.issues)

    inc = resolve_tui_overview_include(loaded, environ={})
    assert inc == ("announcements", "grades")

    # Env overrides TOML
    inc2 = resolve_tui_overview_include(
        loaded,
        environ={"E3_OVERVIEW_INCLUDE": "quizzes,mail"},
    )
    assert inc2 == ("quizzes", "mail")

    # Empty env string clears list
    inc3 = resolve_tui_overview_include(loaded, environ={"E3_OVERVIEW_INCLUDE": ""})
    assert inc3 == ()

    entries = {
        e["key"]: e
        for e in resolve_effective_entries(
            loaded,
            environ={"E3_OVERVIEW_INCLUDE": "quizzes"},
        )
    }
    assert "tui.overview_open_mode" not in entries
    assert entries["tui.overview_include"]["value"] == ["quizzes"]

    tmpl = render_default_config_template()
    assert "overview_open_mode" not in tmpl
    for choice in OVERVIEW_INCLUDE_CHOICES:
        assert f'"{choice}"' in tmpl


def test_stage1_cluster_folder_events_24h_greedy():
    base = 1_800_000_000
    item = _folder_item(
        10,
        "Slides",
        [
            _mf("a.pdf", "/", base),
            _mf("b.pdf", "/", base - 3600),         # within 24h -> merges into base
            _mf("c.pdf", "/", base - 24 * 3600),    # exact boundary 24h -> merges into base
            _mf("d.pdf", "/", base - 48 * 3600),    # >24h -> new batch
            _mf("e.pdf", "/", base - 48 * 3600 - 60),
        ],
    )
    events = cluster_folder_item_events(item)
    assert len(events) == 2
    assert events[0].timestamp == base
    assert events[0].file_count == 3
    assert events[1].timestamp == base - 48 * 3600
    assert events[1].file_count == 2


def test_stage2_dp_compaction_rules():
    base = 1_800_000_000
    # 1. Nested subdirs under same mod_folder within 24h -> merges to LCA ("Lab1",)
    nested = [
        (base, "folder_event", FolderEvent(10, "Labs", "sec", ("Lab1", "src"), base, 2)),
        (base - 300, "folder_event", FolderEvent(10, "Labs", "sec", ("Lab1", "docs"), base - 300, 1)),
    ]
    res = compact_timeline_folder_events(nested)
    assert len(res) == 1
    ev = res[0][2]
    assert ev.cmid == 10
    assert ev.subdir_parts == ("Lab1",)
    assert ev.file_count == 3
    assert ev.is_merged is True

    # 2. Weekly subdirs > 24h apart -> NOT merged
    weekly = [
        (base, "folder_event", FolderEvent(10, "Course", "sec", ("Week02",), base, 1)),
        (base - 7 * 86400, "folder_event", FolderEvent(10, "Course", "sec", ("Week01",), base - 7 * 86400, 1)),
    ]
    res_weekly = compact_timeline_folder_events(weekly)
    assert len(res_weekly) == 2

    # 3. Different mod_folders within 1 minute -> NOT merged (depth 1 boundary)
    diff_mods = [
        (base, "folder_event", FolderEvent(10, "FolderA", "sec", (), base, 1)),
        (base - 60, "folder_event", FolderEvent(11, "FolderB", "sec", (), base - 60, 1)),
    ]
    assert len(compact_timeline_folder_events(diff_mods)) == 2

    # 4. Interleaved non-material event -> hard boundary, NOT merged
    interleaved = [
        (base, "folder_event", FolderEvent(10, "Labs", "sec", ("Lab1", "src"), base, 1)),
        (base - 10, "discussion", {"subject": "Update"}),
        (base - 20, "folder_event", FolderEvent(10, "Labs", "sec", ("Lab1", "docs"), base - 20, 1)),
    ]
    res_inter = compact_timeline_folder_events(interleaved)
    assert [k for _, k, _ in res_inter] == ["folder_event", "discussion", "folder_event"]

    # 5. Depth diff > 2 -> NOT merged
    too_deep = [
        (base, "folder_event", FolderEvent(10, "Repo", "sec", ("a", "b", "c"), base, 1)),
        (base - 30, "folder_event", FolderEvent(10, "Repo", "sec", (), base - 30, 1)),
    ]
    assert len(compact_timeline_folder_events(too_deep)) == 2


class _StubOverviewClient:
    base_url = "https://e3.example"

    def __init__(self, responses: dict[str, Any]):
        self.responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get_site_info(self) -> dict[str, Any]:
        return {"userid": 7}

    def call(self, wsfn: str, params: dict[str, Any] | None = None) -> Any:
        p = dict(params or {})
        self.calls.append((wsfn, p))
        if wsfn == "mod_forum_get_forum_discussions":
            fid = int(p.get("forumid") or 0)
            return self.responses.get(f"disc:{fid}", {"discussions": []})
        return self.responses.get(wsfn, {})

    def call_many_safe(self, reqs):
        out = []
        for wsfn, params in reqs:
            try:
                out.append({"ok": True, "data": self.call(wsfn, params)})
            except Exception as exc:  # pragma: no cover
                out.append({"ok": False, "error": str(exc)})
        return out


def test_overview_filtering_quiz_grade_and_ordering():
    now = 1_800_000_000
    client = _StubOverviewClient(
        {
            "core_course_get_contents": [
                {
                    "id": 1,
                    "name": "General",
                    "modules": [
                        {
                            "id": 201,
                            "instance": 201,
                            "modname": "folder",
                            "name": "Week 1",
                            "contents": [
                                {
                                    "type": "file",
                                    "filename": "notes.pdf",
                                    "filepath": "/",
                                    "fileurl": "https://e3.example/notes.pdf",
                                    "filesize": 100,
                                    "timemodified": now - 5000,
                                }
                            ],
                        },
                        {
                            "id": 202,
                            "instance": 202,
                            "modname": "supervideo",
                            "name": "Video 1",
                            "contents": [],
                        },
                    ],
                }
            ],
            "mod_folder_get_folders_by_courses": {"folders": []},
            "mod_forum_get_forums_by_courses": [
                {"id": 31, "course": 101, "name": "News", "type": "news"},
                {"id": 32, "course": 101, "name": "Q&A", "type": "general"},
            ],
            "disc:31": {
                "discussions": [
                    {
                        "discussion": 1,
                        "subject": "Old Pinned",
                        "pinned": True,
                        "created": now - 90000,
                        "timemodified": now - 90000,
                        "numreplies": 0,
                        "message": "<p>hi</p>",
                        "userfullname": "Prof",
                    },
                    {
                        "discussion": 2,
                        "subject": "Fresh Announcement",
                        "pinned": False,
                        "created": now - 100,
                        "timemodified": now - 100,
                        "numreplies": 0,
                        "message": "<p>yo</p>",
                        "userfullname": "TA",
                    },
                ]
            },
            "disc:32": {
                "discussions": [
                    {
                        "discussion": 3,
                        "subject": "Question 1",
                        "pinned": False,
                        "created": now - 2000,
                        "timemodified": now - 2000,
                        "numreplies": 2,
                        "userfullname": "Alice",
                    }
                ]
            },
            "mod_assign_get_assignments": {
                "courses": [
                    {
                        "id": 101,
                        "assignments": [
                            {
                                "id": 401,
                                "cmid": 401,
                                "name": "Due Soon",
                                "duedate": now + 3600,
                                "allowsubmissionsfromdate": now - 3600,
                                "timemodified": now - 3600,
                            },
                            {
                                "id": 402,
                                "cmid": 402,
                                "name": "Due Later",
                                "duedate": now + 7200,
                                "allowsubmissionsfromdate": now - 3600,
                                "timemodified": now - 3600,
                            },
                        ],
                    }
                ]
            },
            "mod_quiz_get_quizzes_by_courses": {
                "quizzes": [
                    # Real E3 quiz with timeclose -> INCLUDED
                    {
                        "id": 501,
                        "course": 101,
                        "coursemodule": 501,
                        "name": "Online HW1",
                        "timeopen": now - 10000,
                        "timeclose": now - 3000,
                        "sumgrades": 100,
                        "hasquestions": None,
                    },
                    # Grade-only paper-exam shell (sumgrades == 0) -> EXCLUDED from [QUIZ]
                    {
                        "id": 502,
                        "course": 101,
                        "coursemodule": 502,
                        "name": "Paper Exam 1",
                        "timeopen": 0,
                        "timeclose": now - 4000,
                        "sumgrades": 0,
                        "hasquestions": None,
                    },
                    # Real E3 quiz with NO timeclose -> EXCLUDED
                    {
                        "id": 503,
                        "course": 101,
                        "coursemodule": 503,
                        "name": "Untimed Quiz",
                        "timeopen": 0,
                        "timeclose": 0,
                        "sumgrades": 50,
                        "hasquestions": True,
                    },
                ]
            },
            "gradereport_user_get_grade_items": {
                "usergrades": [
                    {
                        "courseid": 101,
                        "gradeitems": [
                            {
                                "id": 601,
                                "itemname": "Paper Exam 1",
                                "itemtype": "mod",
                                "itemmodule": "quiz",
                                "gradeformatted": '<i class="icon fa fa-check"></i>92.00',
                                "graderaw": 92.0,
                                "gradedategraded": now - 500,
                            },
                            {
                                "id": 602,
                                "itemname": "Online HW1",
                                "itemtype": "mod",
                                "itemmodule": "quiz",
                                "gradeformatted": "100.00",
                                "graderaw": 100.0,
                                "gradedategraded": now - 200,
                            },
                        ],
                    }
                ]
            },
            "local_dcpcmail_get_index": {"messages": []},
            "core_calendar_get_action_events_by_timesort": {"events": []},
        }
    )

    ov = build_course_overview_root(client, _make_course(), now=now)  # type: ignore[arg-type]
    assert ov.downloadable is False
    items = ov.load_children()

    # Stage 2 batches per-assignment submission status checks (empty stub keeps Stage 1 neutral)
    status_calls = [p for ws, p in client.calls if ws == "mod_assign_get_submission_status"]
    assert len(status_calls) == 2
    assert {int(p["assignid"]) for p in status_calls} == {401, 402}

    # Ordering: Upcoming ascending ("Due Soon" before "Due Later"), then Recent descending
    # Adjacent grades within 48h merge into a 2g grade_batch directory
    labels_and_prefixes = [(n.meta.get("prefix"), n.label) for n in items]
    assert labels_and_prefixes[:2] == [("ASSIGN", "Due Soon"), ("ASSIGN", "Due Later")]
    assert labels_and_prefixes[2:] == [
        ("ANNO", "Fresh Announcement"),
        ("GRADE", "Grades (Online HW1, Paper Exam 1)"),
        ("Q&A", "Question 1"),
        ("QUIZ", "Online HW1"),
        ("FILE", "Week 1"),
        ("ANNO", "Old Pinned"),
    ]
    # Merged grade batch previews children cleanly with HTML stripped in grade badge
    grade_batch = next(n for n in items if n.kind == "grade_batch")
    assert grade_batch.badge == "2g"
    assert grade_batch.auto_preview_children is True
    batch_kids = grade_batch.load_children()
    assert [k.label for k in batch_kids] == ["Online HW1", "Paper Exam 1"]
    assert batch_kids[1].badge == "92.00"
    assert "prefix" not in batch_kids[1].meta
    pinned = next(n for n in items if n.label == "Old Pinned")
    assert "PIN" in pinned.badge


def test_adaptive_overview_preview_heights_and_no_plus_one():
    pytest.importorskip("rich")
    from rich.console import Console
    from e3_sdk._cli_browser import _render_dir_preview_lines

    console = Console(width=70, height=30, force_terminal=True, color_system=None)
    now = 1_800_000_000
    upcoming = [
        VfsNode(
            id=f"u{i}",
            label=f"Up {i}",
            kind="assignment",
            badge="TODO",
            timestamp=now + 3600 * (i + 1),
            meta={"prefix": "ASSIGN", "overview_bucket": "upcoming"},
        )
        for i in range(5)
    ]
    recent = [
        VfsNode(
            id=f"r{i}",
            label=f"Rec {i}",
            kind="discussion",
            badge="TA",
            timestamp=now - 3600 * (i + 1),
            meta={"prefix": "ANNO", "overview_bucket": "recent"},
        )
        for i in range(10)
    ]
    ov = VfsNode(
        id="course:101",
        label="Course",
        kind="course",
        is_dir=True,
        meta={"overview_sections": True},
    )

    # Normal height (H >= 9): both ruled section headers shown, Upcoming stays capped, all Recent rendered
    lines_tall = _render_dir_preview_lines(ov, upcoming + recent, 70, console, OrderedDict(), max_rows=12)
    joined_tall = "\n".join(lines_tall)
    assert "── Upcoming (5) ──" in joined_tall
    assert "── Recent ──" in joined_tall
    assert "… +3 more" in joined_tall
    assert "+1 more" not in joined_tall
    assert all(f"Rec {i}" in joined_tall for i in range(10))
    assert lines_tall[1].startswith("[ASSIGN]")

    # Color mode uses bold yellow for Upcoming rule, bold for Recent rule, yellow metadata for Upcoming
    color_console = Console(width=70, height=30, force_terminal=True, color_system="truecolor")
    color_lines = _render_dir_preview_lines(ov, upcoming + recent, 70, color_console, OrderedDict(), max_rows=12)
    assert "\x1b[1;33mUpcoming (5)\x1b[0m" in color_lines[0]
    assert "\x1b[33m" in color_lines[1]
    assert "\x1b[1mRecent\x1b[0m" in "\n".join(color_lines)

    # Short height (5 <= H <= 8): Recent rule only (no top "Upcoming" header), all Recent rendered
    lines_short = _render_dir_preview_lines(ov, upcoming + recent, 70, console, OrderedDict(), max_rows=6)
    joined_short = "\n".join(lines_short)
    assert "Upcoming" not in joined_short
    assert "── Recent ──" in joined_short
    assert "… +5 more" in joined_short
    assert "+1 more" not in joined_short
    assert all(f"Rec {i}" in joined_short for i in range(10))

    # Ultra-short height (H <= 4): no section headers at all, all Recent rendered
    lines_tiny = _render_dir_preview_lines(ov, upcoming + recent, 70, console, OrderedDict(), max_rows=3)
    joined_tiny = "\n".join(lines_tiny)
    assert "Upcoming" not in joined_tiny
    assert "Recent" not in joined_tiny
    assert all(f"Rec {i}" in joined_tiny for i in range(10))

    # No upcoming: no section headers, all Recent rendered
    lines_no_up = _render_dir_preview_lines(ov, recent, 70, console, OrderedDict(), max_rows=10)
    joined_no_up = "\n".join(lines_no_up)
    assert "Upcoming" not in joined_no_up
    assert "Recent" not in joined_no_up
    assert "+1 more" not in joined_no_up
    assert all(f"Rec {i}" in joined_no_up for i in range(10))


def test_overview_stay_and_jump_navigation():
    from e3_sdk._cli_browser import BrowserState

    leaf_canon = VfsNode(id="c:101:ann:disc:9", label="Notice", kind="discussion", preview_loader=lambda: "body")
    ann_dir = VfsNode(id="c:101:announcements", label="announcements", kind="dir", is_dir=True, children_loader=lambda: [leaf_canon])

    sub_canon = VfsNode(id="c:101:m:20:subdir:Lab1", label="Lab1", kind="subdir", is_dir=True, children_loader=lambda: [])
    mat_folder = VfsNode(id="c:101:m:20", label="Labs", kind="folder", is_dir=True, children_loader=lambda: [sub_canon])
    sec_dir = VfsNode(id="c:101:sec:w1", label="Week 1", kind="section", is_dir=True, children_loader=lambda: [mat_folder])
    mat_dir = VfsNode(id="c:101:materials", label="materials", kind="dir", is_dir=True, children_loader=lambda: [sec_dir])

    ov_leaf = VfsNode(
        id="ov:101:disc:9",
        label="Notice",
        kind="discussion",
        meta={"overview_jump": {"domain": "announcements", "target_id": leaf_canon.id, "path_ids": [ann_dir.id, leaf_canon.id]}},
    )
    ov_dir = VfsNode(
        id="ov:101:mat:20:Lab1:100",
        label="Labs/Lab1",
        kind="subdir",
        is_dir=True,
        children_loader=lambda: [],
        meta={
            "overview_jump": {
                "domain": "materials",
                "target_id": sub_canon.id,
                "path_ids": [mat_dir.id, sec_dir.id, mat_folder.id, sub_canon.id],
            }
        },
    )
    ov_missing = VfsNode(
        id="ov:101:missing",
        label="Ghost",
        kind="folder",
        is_dir=True,
        children_loader=lambda: [],
        meta={"overview_jump": {"domain": "materials", "target_id": "nope", "path_ids": [mat_dir.id, "nope"]}},
    )
    ov_root = VfsNode(id="c:101:overview", label="overview", kind="overview", is_dir=True, children_loader=lambda: [ov_leaf, ov_dir, ov_missing])
    course_node = VfsNode(id="course:101", label="CS101", kind="course", is_dir=True, children_loader=lambda: [ov_root, mat_dir, ann_dir])

    # Enter always stays inside overview
    st_stay = BrowserState(root=course_node)
    st_stay.enter()  # into overview
    st_stay.move(1)  # ov_dir
    st_stay.enter()
    assert [f.node.id for f in st_stay.stack] == ["course:101", "c:101:overview", "ov:101:mat:20:Lab1:100"]

    # Pressing L on a directory lands in its parent folder, focusing & highlighting the target
    st_jump = BrowserState(root=course_node)
    st_jump.enter()  # into overview
    st_jump.move(1)  # ov_dir
    st_jump.handle_key("L")
    assert [f.node.id for f in st_jump.stack] == [
        "course:101",
        "c:101:materials",
        "c:101:sec:w1",
        "c:101:m:20",
    ]
    assert st_jump.highlighted is not None and st_jump.highlighted.id == "c:101:m:20:subdir:Lab1"
    assert st_jump.frame.highlight_ids == frozenset({"c:101:m:20:subdir:Lab1"})
    assert st_jump.selected == {}
    assert st_jump.wide_preview is False
    st_jump.enter()
    assert st_jump.current_node.id == "c:101:m:20:subdir:Lab1"
    st_jump.back()
    assert st_jump.current_node.id == "c:101:m:20"
    st_jump.back()
    assert st_jump.current_node.id == "c:101:sec:w1"
    assert st_jump.highlighted is not None and st_jump.highlighted.id == "c:101:m:20"

    # Pressing L on a leaf keeps split-pane, focuses & transiently highlights canonical leaf
    st_leaf = BrowserState(root=course_node)
    st_leaf.enter()  # into overview
    st_leaf.handle_key("L")  # ov_leaf (cursor 0)
    assert [f.node.id for f in st_leaf.stack] == ["course:101", "c:101:announcements"]
    assert st_leaf.highlighted is not None and st_leaf.highlighted.id == leaf_canon.id
    assert st_leaf.wide_preview is False
    assert st_leaf.frame.highlight_ids == frozenset({leaf_canon.id})
    assert st_leaf.selected == {}

    # Pressing h from canonical leaf returns to course with cursor on announcements (not overview)
    st_leaf.back()
    assert st_leaf.current_node.id == "course:101"
    assert st_leaf.highlighted is not None and st_leaf.highlighted.id == "c:101:announcements"
    st_leaf.enter()
    assert st_leaf.current_node.id == "c:101:announcements"

    # Pressing L outside any overview path is a quiet no-op
    before_stack = [f.node.id for f in st_leaf.stack]
    st_leaf.handle_key("L")
    assert [f.node.id for f in st_leaf.stack] == before_stack

    # Missing canonical target leaves state in overview without crashing
    st_fb = BrowserState(root=course_node)
    st_fb.enter()
    st_fb.move(2)  # ov_missing
    st_fb.handle_key("L")
    assert [f.node.id for f in st_fb.stack] == ["course:101", "c:101:overview"]
    st_fb.enter()
    assert [f.node.id for f in st_fb.stack] == ["course:101", "c:101:overview", "ov:101:missing"]


def test_course_preview_delegate_shares_cache():
    calls = 0

    def _load_ov():
        nonlocal calls
        calls += 1
        return [VfsNode(id="ov:1", label="Hello", kind="discussion")]

    ov = VfsNode(id="c:1:overview", label="overview", kind="overview", is_dir=True, children_loader=_load_ov)
    course = VfsNode(
        id="course:1",
        label="CS101",
        kind="course",
        is_dir=True,
        children_loader=lambda: [ov],
        preview_delegate=ov,
    )
    assert course.wants_dir_preview() is True
    assert "Hello" in course.load_preview()
    assert calls == 1
    assert [n.id for n in ov.load_children()] == ["ov:1"]
    assert calls == 1
    course.clear_cache()
    assert ov._children_cache is None


def test_overview_left_pane_highlights_upcoming_metadata_yellow():
    pytest.importorskip("rich")
    from rich.console import Console
    from e3_sdk._cli_browser import BrowserState, _build_frame_rows

    now = 1_800_000_000
    up_item = VfsNode(
        id="ov:u1",
        label="Due Soon",
        kind="assignment",
        badge="TODO",
        timestamp=now + 3600,
        meta={"prefix": "ASSIGN", "overview_bucket": "upcoming"},
    )
    rec_item = VfsNode(
        id="ov:r1",
        label="Past Post",
        kind="discussion",
        badge="TA",
        timestamp=now - 3600,
        meta={"prefix": "ANNO", "overview_bucket": "recent"},
    )
    ov = VfsNode(
        id="c:101:overview",
        label="overview",
        kind="overview",
        is_dir=True,
        children_loader=lambda: [up_item, rec_item],
        meta={"overview_sections": True},
    )
    state = BrowserState(root=ov)
    console = Console(width=100, height=20, force_terminal=True, color_system="truecolor")
    res = _build_frame_rows(state, console, size=(100, 20))
    rows = res.rows
    up_row = next(r for r in rows if "Due Soon" in r and "Preview:" not in r)
    rec_row = next(r for r in rows if "Past Post" in r and "Preview:" not in r)
    assert "\x1b[33m" in up_row
    assert "\x1b[33m" not in rec_row
    assert "\x1b[2m" in rec_row

    # Also verify non-current upcoming row stays yellow
    state.move(1)
    res_after = _build_frame_rows(state, console, size=(100, 20))
    rows_after = res_after.rows
    up_row_inactive = next(r for r in rows_after if "Due Soon" in r and "Preview:" not in r)
    assert "\x1b[33m" in up_row_inactive


def test_overview_terms_config_validation_and_env(tmp_path: Path):
    from e3_sdk._cli_config import resolve_tui_overview_terms

    cfg_zero = tmp_path / "c0.toml"
    cfg_zero.write_text("[tui]\noverview_terms = 0\n", encoding="utf-8")
    loaded0 = load_config_lenient(cfg_zero)
    assert not loaded0.issues
    assert resolve_tui_overview_terms(loaded0, environ={}) == 0

    cfg_neg = tmp_path / "cn.toml"
    cfg_neg.write_text("[tui]\noverview_terms = -1\n", encoding="utf-8")
    loadedn = load_config_lenient(cfg_neg)
    assert any("overview_terms" in i.message for i in loadedn.issues)
    assert resolve_tui_overview_terms(loadedn, environ={}) == 1

    assert resolve_tui_overview_terms(loaded0, environ={"E3_OVERVIEW_TERMS": "3"}) == 3
    assert resolve_tui_overview_terms(loaded0, environ={"E3_OVERVIEW_TERMS": "0"}) == 0
    assert resolve_tui_overview_terms(loadedn, environ={"E3_OVERVIEW_TERMS": "bad"}) == 1

    tmpl = render_default_config_template()
    assert "# overview_terms = 1" in tmpl


def test_select_overview_courses_term_selection():
    from datetime import datetime, timedelta, timezone
    from e3_sdk._cli_overview import select_overview_courses

    tw = timezone(timedelta(hours=8))

    def _ts(y: int, m: int, d: int) -> int:
        return int(datetime(y, m, d, tzinfo=tw).timestamp())

    now = _ts(2026, 12, 31)
    raw = [
        # Perennial 18-year course (excluded when max_terms > 0)
        {
            "id": 1,
            "shortname": "GEEOC2022",
            "fullname": "Gender Equity",
            "startdate": _ts(2022, 8, 1),
            "enddate": _ts(2040, 8, 1),
        },
        # Ended previous term 1142
        {
            "id": 2,
            "shortname": "1142.CS100",
            "fullname": "1142.CS100.Old",
            "startdate": _ts(2026, 2, 16),
            "enddate": _ts(2026, 6, 30),
        },
        # Currently active term 1151
        {
            "id": 3,
            "shortname": "1151.CS101",
            "fullname": "1151.CS101.Networks",
            "startdate": _ts(2026, 9, 7),
            "enddate": _ts(2027, 2, 28),
        },
        # Future term 1152 (> 14 days away)
        {
            "id": 4,
            "shortname": "1152.CS102",
            "fullname": "1152.CS102.DS",
            "startdate": _ts(2027, 2, 15),
            "enddate": _ts(2027, 9, 12),
        },
    ]

    assert [c.id for c in select_overview_courses(raw, max_terms=1, now=now)] == [3]
    assert [c.id for c in select_overview_courses(raw, max_terms=2, now=now)] == [2, 3]
    assert [c.id for c in select_overview_courses(raw, max_terms=0, now=now)] == [1, 2, 3, 4]

    # Future term starting within 14 days is also included alongside active term
    soon_future = list(raw) + [
        {
            "id": 5,
            "shortname": "115W.CS199",
            "fullname": "115W.CS199.Winter",
            "startdate": _ts(2027, 1, 10),
            "enddate": _ts(2027, 2, 10),
        }
    ]
    assert [c.id for c in select_overview_courses(soon_future, max_terms=1, now=now)] == [3, 5]

    # Fallback when NO courses have started yet
    only_future = [raw[3]]
    assert [c.id for c in select_overview_courses(only_future, max_terms=1, now=now)] == [4]


def test_global_overview_prefixes_badges_and_ordering():
    import time
    from e3_sdk._cli_browser import _format_row_metadata
    from e3_sdk._cli_overview import build_global_overview_root

    now = int(time.time())
    term_start = now - 30 * 86400
    term_end = now + 30 * 86400

    class _GlobalStub(_StubOverviewClient):
        base_url = "https://e3p.nycu.edu.tw"

        def call(self, wsfn: str, params: dict[str, Any] | None = None) -> Any:
            if wsfn == "core_enrol_get_users_courses":
                return [
                    {
                        "id": 101,
                        "shortname": "1151.CS101",
                        "fullname": "1151.CS101.Networks",
                        "startdate": term_start,
                        "enddate": term_end,
                    }
                ]
            if wsfn == "local_dcpcmail_get_index":
                return {
                    "messages": [
                        {
                            "id": 91,
                            "subject": "Quiz Moved",
                            "sender": {"id": 2, "fullname": "Prof"},
                            "course": {"id": 101, "shortname": "1151.CS101"},
                            "time": now - 500,
                            "unread": False,
                            "attachments": 0,
                        },
                        {
                            "id": 92,
                            "subject": "Unread Alert",
                            "sender": {"id": 2, "fullname": "Prof"},
                            "course": {"id": 101, "shortname": "1151.CS101"},
                            "time": now - 100,
                            "unread": True,
                            "attachments": 0,
                        },
                    ]
                }
            return super().call(wsfn, params)

    client = _GlobalStub(
        {
            "core_course_get_contents": [],
            "mod_folder_get_folders_by_courses": {"folders": []},
            "mod_forum_get_forums_by_courses": [
                {"id": 31, "course": 101, "name": "News", "type": "news"},
                {"id": 32, "course": 101, "name": "Q&A", "type": "general"},
            ],
            "disc:31": {
                "discussions": [
                    {
                        "discussion": 1,
                        "subject": "Exam Note",
                        "pinned": True,
                        "created": now - 200,
                        "timemodified": now - 200,
                        "numreplies": 0,
                        "message": "<p>hi</p>",
                        "userfullname": "Prof",
                    }
                ]
            },
            "disc:32": {
                "discussions": [
                    {
                        "discussion": 2,
                        "subject": "Question",
                        "pinned": False,
                        "created": now - 300,
                        "timemodified": now - 300,
                        "numreplies": 3,
                        "userfullname": "Alice",
                    }
                ]
            },
            "mod_assign_get_assignments": {
                "courses": [
                    {
                        "id": 101,
                        "assignments": [
                            {
                                "id": 401,
                                "cmid": 401,
                                "name": "Lab 5",
                                "duedate": now + 3600,
                                "allowsubmissionsfromdate": now - 3600,
                                "timemodified": now - 3600,
                            }
                        ],
                    }
                ]
            },
            "mod_quiz_get_quizzes_by_courses": {"quizzes": []},
            "gradereport_user_get_grade_items": {"usergrades": []},
            "core_calendar_get_action_events_by_timesort": {"events": []},
        }
    )

    gov = build_global_overview_root(client, max_terms=1, now=now)  # type: ignore[arg-type]
    assert gov.auto_preview_children is False
    assert gov.downloadable is False

    items = gov.load_children()
    assert [(n.label, n.meta.get("prefix"), n.badge) for n in items] == [
        ("Lab 5", "Networks", "OPEN"),
        ("Unread Alert", "Networks", "UNREAD"),
        ("Exam Note", "Networks", "ANNO PIN"),
        ("Question", "Networks", "Q&A 3r"),
        ("Quiz Moved", "Networks", "MAIL"),
    ]
    # Verify _format_row_metadata accepts all badges including MAIL without raising
    for node in items:
        _format_row_metadata(node, avail=40, name_need=15, margin_gap=1)
    # Jump path starts with ["courses", "course:101", ...]
    exam = next(n for n in items if n.label == "Exam Note")
    assert exam.meta["overview_jump"]["path_ids"][:2] == ["courses", "course:101"]


def test_overview_past_due_assignment_uses_neutral_badge_and_unknown_late():
    from e3_sdk._cli_browser import _format_row_metadata

    now = 1_700_000_000
    client = _StubOverviewClient(
        {
            "core_course_get_contents": [],
            "mod_folder_get_folders_by_courses": {"folders": []},
            "mod_forum_get_forums_by_courses": [],
            "mod_assign_get_assignments": {
                "courses": [
                    {
                        "id": 101,
                        "assignments": [
                            {
                                "id": 499,
                                "cmid": 499,
                                "name": "Old HW",
                                "duedate": now - 3600,
                                "allowsubmissionsfromdate": now - 7200,
                                "cutoffdate": 0,
                                "timemodified": now - 7200,
                                "configs": [
                                    {
                                        "subtype": "assignsubmission",
                                        "plugin": "file",
                                        "name": "enabled",
                                        "value": "1",
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
            "mod_quiz_get_quizzes_by_courses": {"quizzes": []},
            "gradereport_user_get_grade_items": {"usergrades": []},
            "local_dcpcmail_get_index": {"messages": []},
            "core_calendar_get_action_events_by_timesort": {"events": []},
        }
    )

    ov = build_course_overview_root(client, _make_course(), now=now)  # type: ignore[arg-type]
    items = ov.load_children()
    assert len(items) == 1
    hw = items[0]
    assert hw.badge == "PAST_DUE"
    assert hw.badge != "LATE"
    _format_row_metadata(hw, avail=40, name_need=15, margin_gap=1)
    preview = hw.load_preview()
    assert "State: `past_due`" in preview
    assert "Late: `unknown (submission status not fetched)`" in preview
    assert "Late: `True`" not in preview


def test_course_overview_two_stage_progressive_hydrates_assignments():
    import time

    now = int(time.time())
    file_cfg = [{"subtype": "assignsubmission", "plugin": "file", "name": "enabled", "value": "1"}]

    class _StatusStub(_StubOverviewClient):
        def call(self, wsfn: str, params: dict[str, Any] | None = None) -> Any:
            p = dict(params or {})
            self.calls.append((wsfn, p))
            if wsfn == "mod_assign_get_submission_status":
                aid = int(p.get("assignid") or 0)
                if aid == 401:
                    return {
                        "lastattempt": {
                            "submission": {"status": "submitted", "timemodified": now - 7200}
                        }
                    }
                if aid == 402:
                    return {"lastattempt": {"submission": {"status": "new", "timemodified": 0}}}
            return self.responses.get(wsfn, {})

    client = _StatusStub(
        {
            "core_course_get_contents": [],
            "mod_folder_get_folders_by_courses": {"folders": []},
            "mod_forum_get_forums_by_courses": [],
            "mod_assign_get_assignments": {
                "courses": [
                    {
                        "id": 101,
                        "assignments": [
                            {
                                "id": 401,
                                "cmid": 401,
                                "name": "Past Submitted",
                                "duedate": now - 3600,
                                "allowsubmissionsfromdate": now - 10000,
                                "cutoffdate": 0,
                                "timemodified": now - 10000,
                                "configs": file_cfg,
                            },
                            {
                                "id": 402,
                                "cmid": 402,
                                "name": "Upcoming Open",
                                "duedate": now + 3600,
                                "allowsubmissionsfromdate": now - 3600,
                                "cutoffdate": 0,
                                "timemodified": now - 3600,
                                "configs": file_cfg,
                            },
                        ],
                    }
                ]
            },
            "mod_quiz_get_quizzes_by_courses": {"quizzes": []},
            "gradereport_user_get_grade_items": {"usergrades": []},
            "local_dcpcmail_get_index": {"messages": []},
            "core_calendar_get_action_events_by_timesort": {"events": []},
        }
    )

    snapshots: list[tuple[list[tuple[str, str]], str | None]] = []

    def _on_progress(nodes: list[Any], msg: str | None) -> None:
        snapshots.append(([(n.label, n.badge) for n in nodes], msg))

    ov = build_course_overview_root(client, _make_course(), now=now)  # type: ignore[arg-type]
    final_items = ov.load_children(on_progress=_on_progress)

    assert len(snapshots) == 1
    snap_pairs, snap_msg = snapshots[0]
    assert snap_msg == "Syncing assignment statuses..."
    assert dict(snap_pairs) == {"Past Submitted": "PAST_DUE", "Upcoming Open": "OPEN"}

    final_by_label = {n.label: n for n in final_items}
    assert final_by_label["Past Submitted"].badge == "SUBMITTED"
    assert final_by_label["Upcoming Open"].badge == "TODO"
    preview = final_by_label["Past Submitted"].load_preview()
    assert "Late: `False`" in preview


def test_overview_stage2_keeps_neutral_badge_for_teacher_gradingsummary():
    now = 1_700_000_000
    file_cfg = [{"subtype": "assignsubmission", "plugin": "file", "name": "enabled", "value": "1"}]

    class _TeacherStub(_StubOverviewClient):
        def call(self, wsfn: str, params: dict[str, Any] | None = None) -> Any:
            p = dict(params or {})
            self.calls.append((wsfn, p))
            if wsfn == "mod_assign_get_submission_status":
                return {"gradingsummary": {"participantcount": 30}}
            return self.responses.get(wsfn, {})

    client = _TeacherStub(
        {
            "core_course_get_contents": [],
            "mod_folder_get_folders_by_courses": {"folders": []},
            "mod_forum_get_forums_by_courses": [],
            "mod_assign_get_assignments": {
                "courses": [
                    {
                        "id": 101,
                        "assignments": [
                            {
                                "id": 499,
                                "cmid": 499,
                                "name": "Teacher HW",
                                "duedate": now - 3600,
                                "allowsubmissionsfromdate": now - 7200,
                                "cutoffdate": 0,
                                "timemodified": now - 7200,
                                "configs": file_cfg,
                            }
                        ],
                    }
                ]
            },
            "mod_quiz_get_quizzes_by_courses": {"quizzes": []},
            "gradereport_user_get_grade_items": {"usergrades": []},
            "local_dcpcmail_get_index": {"messages": []},
            "core_calendar_get_action_events_by_timesort": {"events": []},
        }
    )

    ov = build_course_overview_root(client, _make_course(), now=now)  # type: ignore[arg-type]
    items = ov.load_children()
    assert len(items) == 1
    assert items[0].badge == "PAST_DUE"


def test_global_overview_concurrent_per_course_progressive_and_hydration():
    import time
    from e3_sdk._cli_overview import build_global_overview_root

    now = int(time.time())
    term_start = now - 30 * 86400
    term_end = now + 30 * 86400
    file_cfg = [{"subtype": "assignsubmission", "plugin": "file", "name": "enabled", "value": "1"}]

    class _GlobalHydrateStub(_StubOverviewClient):
        base_url = "https://e3p.nycu.edu.tw"

        def call(self, wsfn: str, params: dict[str, Any] | None = None) -> Any:
            p = dict(params or {})
            self.calls.append((wsfn, p))
            if wsfn == "core_enrol_get_users_courses":
                return [
                    {
                        "id": 101,
                        "shortname": "1141.CS101",
                        "fullname": "1141.CS101 Algorithms",
                        "startdate": term_start,
                        "enddate": term_end,
                    },
                    {
                        "id": 102,
                        "shortname": "1141.CS102",
                        "fullname": "1141.CS102 Networks",
                        "startdate": term_start,
                        "enddate": term_end,
                    },
                ]
            if wsfn == "mod_assign_get_assignments":
                cids = p.get("courseids") or []
                if 101 in cids:
                    return {
                        "courses": [
                            {
                                "id": 101,
                                "assignments": [
                                    {
                                        "id": 501,
                                        "cmid": 501,
                                        "name": "Algo HW1",
                                        "duedate": now - 3600,
                                        "allowsubmissionsfromdate": now - 7200,
                                        "cutoffdate": 0,
                                        "timemodified": now - 7200,
                                        "configs": file_cfg,
                                    }
                                ],
                            }
                        ]
                    }
                if 102 in cids:
                    return {
                        "courses": [
                            {
                                "id": 102,
                                "assignments": [
                                    {
                                        "id": 502,
                                        "cmid": 502,
                                        "name": "Net HW1",
                                        "duedate": now - 1800,
                                        "allowsubmissionsfromdate": now - 7200,
                                        "cutoffdate": 0,
                                        "timemodified": now - 7200,
                                        "configs": file_cfg,
                                    }
                                ],
                            }
                        ]
                    }
            if wsfn == "mod_assign_get_submission_status":
                aid = int(p.get("assignid") or 0)
                if aid == 501:
                    return {
                        "lastattempt": {
                            "submission": {"status": "submitted", "timemodified": now - 4000}
                        }
                    }
                if aid == 502:
                    return {
                        "lastattempt": {"submission": {"status": "new", "timemodified": 0}}
                    }
            return self.responses.get(wsfn, {})

    client = _GlobalHydrateStub(
        {
            "core_course_get_contents": [],
            "mod_folder_get_folders_by_courses": {"folders": []},
            "mod_forum_get_forums_by_courses": [],
            "mod_quiz_get_quizzes_by_courses": {"quizzes": []},
            "gradereport_user_get_grade_items": {"usergrades": []},
            "local_dcpcmail_get_index": {"messages": []},
            "core_calendar_get_action_events_by_timesort": {"events": []},
        }
    )

    progress_events: list[tuple[list[Any] | None, str | None]] = []
    gov = build_global_overview_root(client, max_terms=1, now=now)  # type: ignore[arg-type]
    final_items = gov.load_children(
        on_progress=lambda nodes, msg: progress_events.append((nodes, msg))
    )

    by_msg = {msg: nodes for nodes, msg in progress_events}
    assert "Loading overview (0/2 courses)..." in by_msg
    assert "Loading overview (1/2 courses)..." in by_msg
    assert by_msg["Loading overview (0/2 courses)..."] is None
    assert by_msg["Loading overview (1/2 courses)..."] is None
    assert "Syncing assignment statuses..." in by_msg
    stage1_nodes = by_msg["Syncing assignment statuses..."]
    assert stage1_nodes is not None
    assert len(stage1_nodes) == 2
    assert {n.label: n.badge for n in stage1_nodes} == {
        "Algo HW1": "PAST_DUE",
        "Net HW1": "PAST_DUE",
    }
    assert any(m and m.startswith("Syncing assignment statuses (1/2") for _, m in progress_events)
    badges = {n.label: n.badge for n in final_items}
    assert badges == {"Algo HW1": "SUBMITTED", "Net HW1": "LATE"}


def test_deferred_dir_preview_and_r_force_preview_and_global_jump():
    import time
    from e3_sdk._cli_browser import BrowserState, _AsyncVfsLoader

    load_count = 0

    def _load_gov():
        nonlocal load_count
        load_count += 1
        return [
            VfsNode(
                id="gov:101:disc:9",
                label="Global Notice",
                kind="discussion",
                meta={
                    "prefix": "CS101",
                    "overview_bucket": "recent",
                    "overview_jump": {
                        "domain": "announcements",
                        "target_id": "c:101:ann:disc:9",
                        "path_ids": ["courses", "course:101", "c:101:announcements", "c:101:ann:disc:9"],
                    },
                },
            )
        ]

    leaf_canon = VfsNode(id="c:101:ann:disc:9", label="Global Notice", kind="discussion", preview_loader=lambda: "body")
    ann_dir = VfsNode(id="c:101:announcements", label="announcements", kind="dir", is_dir=True, children_loader=lambda: [leaf_canon])
    course_node = VfsNode(id="course:101", label="CS101", kind="course", is_dir=True, children_loader=lambda: [ann_dir])
    courses_dir = VfsNode(id="courses", label="courses", kind="dir", is_dir=True, children_loader=lambda: [course_node])
    gov = VfsNode(
        id="overview:global",
        label="overview",
        kind="overview",
        is_dir=True,
        auto_preview_children=False,
        children_loader=_load_gov,
        meta={"overview_sections": True},
    )
    root = VfsNode(id="root", label="e3", kind="dir", is_dir=True, children_loader=lambda: [gov, courses_dir])

    # Async hover triggers ZERO loads on deferred dir
    loader = _AsyncVfsLoader(client=None, preview_debounce=0.01)  # type: ignore[arg-type]
    try:
        state = BrowserState(root=root, loader=loader)
        # Wait for root's async children list so cursor lands on `overview`
        init_deadline = time.monotonic() + 2.0
        while time.monotonic() < init_deadline:
            if state.highlighted is not None:
                break
            time.sleep(0.01)
        assert state.highlighted is not None and state.highlighted.id == "overview:global"
        # Hovering on deferred dir triggers ZERO loads
        txt = state.current_preview_text()
        assert "Press Enter to load contents." in txt
        time.sleep(0.05)
        assert load_count == 0
        assert state.current_preview_dir_children() is None

        # Pressing `r` force-loads the deferred directory preview
        state.refresh()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if state.current_preview_dir_children() is not None:
                break
            time.sleep(0.02)
        assert load_count == 1
        kids = state.current_preview_dir_children()
        assert kids is not None and [k.label for k in kids] == ["Global Notice"]
    finally:
        loader.close()

    # Global L locate from e3 > overview/ into courses > course:101 > announcements (split-pane)
    sync_state = BrowserState(root=root)
    sync_state.enter()  # into global overview
    sync_state.handle_key("L")  # locate Global Notice
    assert [f.node.id for f in sync_state.stack] == ["root", "courses", "course:101", "c:101:announcements"]
    assert sync_state.highlighted is not None and sync_state.highlighted.id == "c:101:ann:disc:9"
    assert sync_state.wide_preview is False
    assert sync_state.frame.highlight_ids == frozenset({"c:101:ann:disc:9"})


def test_compact_overview_grade_batches_rules_and_export(tmp_path: Path):
    from e3_sdk._cli_browser import _format_row_metadata
    from e3_sdk._cli_overview import compact_overview_grade_batches

    client = _StubOverviewClient({})
    base = 1_800_000_000

    def _g(cid: int, title: str, gid: str, name: str, score: str, ts: int) -> VfsNode:
        return VfsNode(
            id=f"ov:{cid}:grade:{gid}",
            label=name,
            kind="grade",
            badge=score,
            timestamp=ts,
            meta={
                "prefix": title,
                "overview_course_id": cid,
                "overview_course_title": title,
                "overview_bucket": "recent",
                "overview_jump": {
                    "domain": "grades",
                    "target_id": f"c:{cid}:grade:{gid}",
                    "path_ids": [f"c:{cid}:grades", f"c:{cid}:grade:{gid}"],
                },
                "overview_grade_record": {
                    "itemname": name,
                    "gradeformatted": score,
                    "rangeformatted": "0-100",
                    "percentageformatted": f"{score}%",
                    "weightformatted": "-",
                    "gradeishidden": False,
                },
            },
        )

    other = VfsNode(id="disc:1", label="Break", kind="discussion", timestamp=base - 7200)
    nodes = [
        # Course 101: 3 contiguous grades within 48h -> 1 batch (3g)
        _g(101, "Networks", "1", "Final", "97.00", base),
        _g(101, "Networks", "2", "HW 2", "100.00", base - 3600),
        _g(101, "Networks", "3", "Lab 3", "100.00", base - 48 * 3600),
        # Course 101: > 48h older single grade -> stays unmerged
        _g(101, "Networks", "4", "Midterm", "85.00", base - 49 * 3600),
        # Hard boundary: discussion
        other,
        # Course 101 + Course 202 interleaved -> cannot merge across courses
        _g(101, "Networks", "5", "Lab 1", "100.00", base - 8000),
        _g(202, "Calculus", "1", "Quiz-1", "70.00", base - 8100),
        _g(202, "Calculus", "2", "Quiz-2", "80.00", base - 8200),
    ]

    # Single-course mode: includes first 2 names + remainder count
    sc = compact_overview_grade_batches(nodes, client=client, global_mode=False)  # type: ignore[arg-type]
    assert sc[0].kind == "grade_batch"
    assert sc[0].label == "Grades (Final, HW 2 +1)"
    assert sc[0].badge == "3g"
    assert sc[0].meta["prefix"] == "GRADE"
    assert sc[0].meta["overview_jump"]["path_ids"] == ["c:101:grades"]
    assert sc[0].meta["overview_jump"]["focus_id"] == "c:101:grade:1"
    assert sc[0].meta["overview_jump"]["highlight_ids"] == [
        "c:101:grade:1",
        "c:101:grade:2",
        "c:101:grade:3",
    ]
    assert sc[1].kind == "grade" and sc[1].label == "Midterm"
    assert sc[2].id == "disc:1"
    assert sc[3].kind == "grade" and sc[3].label == "Lab 1"
    assert sc[4].kind == "grade_batch" and sc[4].label == "Grades (Quiz-1, Quiz-2)"

    # Global mode: minimal label "Grades" preserves full course prefix; jump starts at courses
    gl = compact_overview_grade_batches(nodes, client=client, global_mode=True)  # type: ignore[arg-type]
    assert gl[0].label == "Grades"
    assert gl[0].meta["prefix"] == "Networks"
    assert gl[0].meta["overview_jump"]["path_ids"] == ["courses", "course:101", "c:101:grades"]
    _format_row_metadata(gl[0], avail=40, name_need=16, margin_gap=1)

    # Export collector writes grades.json and grades.md with all 3 records
    plan = gl[0].export_collector(tmp_path)  # type: ignore[misc]
    paths = {gf.dest_path.name: gf.content for gf in plan.generated}
    assert set(paths.keys()) == {"grades.json", "grades.md"}
    assert "Final" in paths["grades.md"] and "HW 2" in paths["grades.md"] and "Lab 3" in paths["grades.md"]
    assert '"Final"' in paths["grades.json"]


def test_locate_from_overview_grade_batch_subtree_and_root_domains():
    pytest.importorskip("rich")
    from rich.console import Console
    from e3_sdk._cli_browser import BrowserState, _build_frame_rows

    # Canonical course grades (with extra sibling to verify split-pane context)
    g0 = VfsNode(id="c:101:grade:0", label="Midterm", kind="grade", badge="85")
    g1 = VfsNode(id="c:101:grade:1", label="Final", kind="grade", badge="97")
    g2 = VfsNode(id="c:101:grade:2", label="HW 2", kind="grade", badge="100")
    grades_dir = VfsNode(id="c:101:grades", label="grades", kind="dir", is_dir=True, children_loader=lambda: [g0, g1, g2])

    # Canonical materials subtree for in-place expansion
    pdf_node = VfsNode(id="c:101:f:slides", label="slides.pdf", kind="file", preview_loader=lambda: "pdf")
    sub_dir = VfsNode(id="c:101:m:20:subdir:Week1", label="Week1", kind="subdir", is_dir=True, children_loader=lambda: [pdf_node])
    mat_folder = VfsNode(id="c:101:m:20", label="Slides", kind="folder", is_dir=True, children_loader=lambda: [sub_dir])
    sec_dir = VfsNode(id="c:101:sec:w1", label="Week 1", kind="section", is_dir=True, children_loader=lambda: [mat_folder])
    mat_dir = VfsNode(id="c:101:materials", label="materials", kind="dir", is_dir=True, children_loader=lambda: [sec_dir])

    course_node = VfsNode(id="course:101", label="CS101", kind="course", is_dir=True, children_loader=lambda: [grades_dir, mat_dir])
    courses_dir = VfsNode(id="courses", label="courses", kind="dir", is_dir=True, children_loader=lambda: [course_node])

    # Root-anchored mail & calendar canonical targets
    m0 = VfsNode(id="mail:inbox:0", label="Other Mail", kind="mail", badge="READ")
    m1 = VfsNode(id="mail:inbox:1", label="Course Notice", kind="mail", badge="UNREAD")
    mail_dir = VfsNode(id="mail:inbox", label="inbox", kind="dir", is_dir=True, children_loader=lambda: [m0, m1])

    e0 = VfsNode(id="cal:0", label="Other Event", kind="event", badge="DUE")
    e1 = VfsNode(id="cal:1", label="Lab Demo", kind="event", badge="DUE")
    cal_dir = VfsNode(id="calendar", label="calendar", kind="dir", is_dir=True, children_loader=lambda: [e0, e1])

    # Overview nodes
    bg1 = VfsNode(
        id="gov:101:grade:1",
        label="Final",
        kind="grade",
        badge="97",
        meta={
            "overview_jump": {
                "domain": "grades",
                "target_id": "c:101:grade:1",
                "path_ids": ["courses", "course:101", "c:101:grades", "c:101:grade:1"],
            }
        },
    )
    bg2 = VfsNode(
        id="gov:101:grade:2",
        label="HW 2",
        kind="grade",
        badge="100",
        meta={
            "overview_jump": {
                "domain": "grades",
                "target_id": "c:101:grade:2",
                "path_ids": ["courses", "course:101", "c:101:grades", "c:101:grade:2"],
            }
        },
    )
    ov_batch = VfsNode(
        id="gov:101:grade_batch:1:2:0",
        label="Grades",
        kind="grade_batch",
        is_dir=True,
        badge="2g",
        children_loader=lambda: [bg1, bg2],
        meta={
            "prefix": "CS101",
            "overview_jump": {
                "domain": "grades",
                "target_id": "c:101:grade:1",
                "path_ids": ["courses", "course:101", "c:101:grades"],
                "focus_id": "c:101:grade:1",
                "highlight_ids": ["c:101:grade:1", "c:101:grade:2"],
            },
        },
    )
    ov_folder = VfsNode(
        id="gov:101:mat:20::1",
        label="Slides",
        kind="folder",
        is_dir=True,
        children_loader=lambda: [sub_dir],
        meta={
            "prefix": "CS101",
            "overview_jump": {
                "domain": "materials",
                "target_id": "c:101:m:20",
                "path_ids": ["courses", "course:101", "c:101:materials", "c:101:sec:w1", "c:101:m:20"],
            },
        },
    )
    ov_mail = VfsNode(
        id="gov:101:mail:99",
        label="Course Notice",
        kind="mail",
        badge="UNREAD",
        meta={
            "prefix": "CS101",
            "overview_jump": {
                "domain": "mail",
                "target_id": "mail:inbox:1",
                "path_ids": ["mail:inbox", "mail:inbox:1"],
                "anchor": "root",
            },
        },
    )
    ov_cal = VfsNode(
        id="gov:101:cal:88",
        label="Lab Demo",
        kind="event",
        badge="DUE",
        meta={
            "prefix": "CS101",
            "overview_jump": {
                "domain": "calendar",
                "target_id": "cal:1",
                "path_ids": ["calendar", "cal:1"],
                "anchor": "root",
            },
        },
    )
    gov = VfsNode(
        id="overview:global",
        label="overview",
        kind="overview",
        is_dir=True,
        children_loader=lambda: [ov_batch, ov_folder, ov_mail, ov_cal],
    )
    root = VfsNode(id="root", label="e3", kind="dir", is_dir=True, children_loader=lambda: [gov, courses_dir, mail_dir, cal_dir])

    # 1. Enter on grade_batch stays in overview (no special-casing)
    st_batch = BrowserState(root=root)
    st_batch.enter()  # into overview
    st_batch.enter()  # into grade_batch
    assert [f.node.id for f in st_batch.stack] == ["root", "overview:global", ov_batch.id]

    # Inside grade_batch, pressing L while hovering bg2 focuses c:101:grade:2 in grades/
    st_batch.move(1)  # bg2
    st_batch.handle_key("L")
    assert [f.node.id for f in st_batch.stack] == ["root", "courses", "course:101", "c:101:grades"]
    assert st_batch.highlighted is not None and st_batch.highlighted.id == "c:101:grade:2"
    assert st_batch.wide_preview is False
    assert st_batch.selected == {}

    # 2. Pressing L on grade_batch directly focuses first grade & highlights all batch grades
    st_hl = BrowserState(root=root)
    st_hl.enter()  # into overview
    st_hl.handle_key("L")  # on ov_batch
    assert [f.node.id for f in st_hl.stack] == ["root", "courses", "course:101", "c:101:grades"]
    assert st_hl.highlighted is not None and st_hl.highlighted.id == "c:101:grade:1"
    assert st_hl.frame.highlight_ids == frozenset({"c:101:grade:1", "c:101:grade:2"})
    assert st_hl.selected == {}
    assert st_hl.wide_preview is False
    assert "Located 2 items" in st_hl.status

    # Verify non-cursor highlighted row renders yellow bullet marker `•`
    console = Console(force_terminal=True, color_system="truecolor", width=100, markup=False, highlight=False)
    res = _build_frame_rows(st_hl, console, size=(100, 20))
    rows = res.rows
    hw_row = next(r for r in rows if "HW 2" in r)
    assert "•" in hw_row
    assert "\x1b[1;33m" in hw_row or "\x1b[33m" in hw_row

    # Verify h/l retraces every ancestor along the jumped canonical path
    st_hl.back()
    assert st_hl.current_node.id == "course:101"
    assert st_hl.highlighted is not None and st_hl.highlighted.id == "c:101:grades"
    st_hl.enter()
    assert st_hl.current_node.id == "c:101:grades"

    st_hl.back()
    st_hl.back()
    assert st_hl.current_node.id == "courses"
    assert st_hl.highlighted is not None and st_hl.highlighted.id == "course:101"
    st_hl.enter()
    assert st_hl.current_node.id == "course:101"

    st_hl.back()
    st_hl.back()
    assert st_hl.current_node.id == "root"
    assert st_hl.highlighted is not None and st_hl.highlighted.id == "courses"
    st_hl.enter()
    assert st_hl.current_node.id == "courses"

    # 3. Inside a folder/subdir opened from overview, L expands full breadcrumb keeping cursor on slides.pdf
    st_sub = BrowserState(root=root)
    st_sub.enter()  # overview
    st_sub.move(1)  # ov_folder
    st_sub.enter()  # Slides
    st_sub.enter()  # Week1
    assert st_sub.highlighted is not None and st_sub.highlighted.id == "c:101:f:slides"
    st_sub.handle_key("L")
    assert [f.node.id for f in st_sub.stack] == [
        "root",
        "courses",
        "course:101",
        "c:101:materials",
        "c:101:sec:w1",
        "c:101:m:20",
        "c:101:m:20:subdir:Week1",
    ]
    assert st_sub.highlighted is not None and st_sub.highlighted.id == "c:101:f:slides"
    assert st_sub.wide_preview is False

    # 4. Mail & Calendar in overview jump to root-anchored canonical folders with split-pane
    st_mail = BrowserState(root=root)
    st_mail.enter()
    st_mail.move(2)  # ov_mail
    st_mail.handle_key("L")
    assert [f.node.id for f in st_mail.stack] == ["root", "mail:inbox"]
    assert st_mail.highlighted is not None and st_mail.highlighted.id == "mail:inbox:1"
    assert st_mail.wide_preview is False

    st_cal = BrowserState(root=root)
    st_cal.enter()
    st_cal.move(3)  # ov_cal
    st_cal.handle_key("L")
    assert [f.node.id for f in st_cal.stack] == ["root", "calendar"]
    assert st_cal.highlighted is not None and st_cal.highlighted.id == "cal:1"
    assert st_cal.wide_preview is False



