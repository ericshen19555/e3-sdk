"""Tests for Plan C read-only query CLI subcommands."""

from __future__ import annotations

import json

import pytest

from e3_sdk import cli
from e3_sdk.domains.materials import CourseMaterials, MaterialFile, MaterialItem


@pytest.fixture(autouse=True)
def _stub_client(monkeypatch):
    def fake_run_with_client(args, fn):
        return fn(object())

    monkeypatch.setattr(cli, "run_with_client", fake_run_with_client)
    monkeypatch.setattr(
        cli,
        "get_enrolled_courses",
        lambda client, **kw: [
            {"id": 42, "shortname": "1141.CS101", "fullname": "1141.CS101.Algorithms"},
        ],
    )


def test_news_json_and_plain(monkeypatch, capsys):
    seen = {}

    def fake_site_news(client, **kwargs):
        seen.update(kwargs)
        return [
            {
                "discussion": 10,
                "subject": "System Maintenance",
                "author_clean": "Admin",
                "created": 1700000000,
                "posts": [{"id": 1, "depth": 0, "author_clean": "Admin", "message": "<p>Downtime</p>"}],
            }
        ]

    monkeypatch.setattr(cli, "get_site_news", fake_site_news)
    assert cli.main(["get", "news", "--limit", "5", "--posts", "--include-expired", "--json"]) == 0
    assert seen["perpage"] == 5
    assert seen["include_posts"] is True
    assert seen["filter_expired"] is False
    assert json.loads(capsys.readouterr().out)[0]["subject"] == "System Maintenance"

    assert cli.main(["get", "news", "--posts"]) == 0
    out = capsys.readouterr().out
    assert "System Maintenance" in out
    assert "Downtime" in out


def test_materials_json_and_plain(monkeypatch, capsys):
    mat = CourseMaterials(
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
                description="",
                afterlink="",
                url=None,
                href=None,
                intro_files=[],
                dates=[],
                raw_dates=[],
                timemodified=0,
                files=[
                    MaterialFile(
                        key="k1",
                        filename="slides.pdf",
                        filepath="/",
                        url="https://e3.example/slides.pdf",
                        size=2048,
                        ext="pdf",
                        kind="pdf",
                        is_video=False,
                        timemodified=0,
                    )
                ],
            ),
            MaterialItem(
                cmid=102,
                instance=2,
                modname="supervideo",
                kind="supervideo",
                title="Recorded Lecture",
                section_id=1,
                section_name="Week 1",
                visible=True,
                description="",
                afterlink="",
                url=None,
                href=None,
                intro_files=[],
                dates=[],
                raw_dates=[],
                timemodified=0,
                files=[],
                skipped_reason="mod_supervideo exposes no read-only source URL",
            ),
        ],
        folders=[],
        resources=[],
        urls=[],
        pages=[
            MaterialItem(
                cmid=103,
                instance=3,
                modname="page",
                kind="page",
                title="Syllabus",
                section_id=1,
                section_name="Week 1",
                visible=True,
                description="",
                afterlink="",
                url=None,
                href=None,
                intro_files=[],
                dates=[],
                raw_dates=[],
                timemodified=0,
                files=[],
            )
        ],
        labels=[],
        supervideo_items=[],
    )
    monkeypatch.setattr(cli, "get_course_materials", lambda client, cid: mat)
    monkeypatch.setattr(
        cli,
        "get_pages_by_courses",
        lambda client, cids: [{"name": "Syllabus", "coursemodule": 103, "content": "<p>Hello</p>"}],
    )

    assert cli.main(["get", "materials", "42", "--pages", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["course_id"] == 42
    assert payload["page_contents"][0]["name"] == "Syllabus"

    assert cli.main(["get", "materials", "42", "--pages"]) == 0
    out = capsys.readouterr().out
    assert "Week 1 Slides" in out
    assert "skipped:" in out
    assert "Syllabus" in out


def test_announcements_list_and_single_discussion(monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "get_course_announcements",
        lambda client, cid, **kw: {
            "course_id": cid,
            "discussions": [
                {
                    "discussion": 7,
                    "forum_name": "Q&A",
                    "subject": "Homework 1 question",
                    "author_clean": "Student",
                    "created": 1700000000,
                }
            ],
        },
    )
    monkeypatch.setattr(
        cli,
        "get_discussion_posts",
        lambda client, did: [
            {
                "id": 99,
                "depth": 0,
                "author_clean": "TA",
                "created": 1700000000,
                "message": "<p>See slide 5.</p>",
                "attachments": [],
            }
        ],
    )

    assert cli.main(["get", "announcements", "42", "--qa"]) == 0
    assert "Homework 1 question" in capsys.readouterr().out

    assert cli.main(["get", "announcements", "--discussion-id", "7"]) == 0
    out = capsys.readouterr().out
    assert "TA" in out
    assert "See slide 5." in out

    assert cli.main(["get", "announcements", "42", "--topic", "hw1"]) == 0
    out = capsys.readouterr().out
    assert "TA" in out
    assert "See slide 5." in out

    monkeypatch.setattr(
        cli,
        "get_all_announcements",
        lambda client, **kw: [
            {
                "discussion": 12,
                "course_id": 42,
                "course_name": "Algorithms",
                "forum_name": "公告",
                "subject": "Final exam info",
                "author_clean": "Prof. Lin",
                "post_time": 1700003600,
                "created": 1700003600,
            },
            {
                "discussion": 7,
                "course_id": 99,
                "course_name": "Operating Systems",
                "forum_name": "公告",
                "subject": "Homework 1 question",
                "author_clean": "Student",
                "post_time": 1700000000,
                "created": 1700000000,
            },
        ],
    )
    assert cli.main(["get", "announcements"]) == 0
    out = capsys.readouterr().out
    assert "Algorithms" in out
    assert "Final exam info" in out
    assert "Operating Systems" in out
    assert out.index("Final exam info") < out.index("Homework 1 question")

    assert cli.main(["get", "announcements", "--short"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2
    assert lines[0] == "2023-11-15 [Algorithms] Final exam info (Prof. Lin)"
    assert lines[1] == "2023-11-15 [Operating Systems] Homework 1 question (Student)"

    assert cli.main(["get", "announcements", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [item["discussion"] for item in payload] == [12, 7]

    assert cli.main(["get", "announcements", "--topic", "hw1"]) == 0
    out = capsys.readouterr().out
    assert "TA" in out
    assert "See slide 5." in out


def test_get_all_announcements_sorts_newest_first_and_batches(monkeypatch):
    from e3_sdk.domains import announcements as ann_mod

    calls: list[tuple[str, object]] = []

    class FakeClient:
        base_url = "https://e3.example"

        def call(self, wsfunction, params=None):
            calls.append((wsfunction, params))
            if wsfunction == "mod_forum_get_forums_by_courses":
                return [
                    {"id": 10, "course": 1, "type": "news", "name": "公告", "cmid": 101},
                    {"id": 11, "course": 1, "type": "qanda", "name": "Q&A", "cmid": 102},
                    {"id": 20, "course": 2, "type": "news", "name": "News", "cmid": 201},
                ]
            raise AssertionError(f"Unexpected call: {wsfunction}")

        def call_many_safe(self, requests):
            calls.append(("call_many_safe", requests))
            out = []
            for _ws, params in requests:
                fid = params["forumid"]
                if fid == 10:
                    out.append({
                        "ok": True,
                        "data": {
                            "discussions": [
                                {"discussion": 1, "subject": "Old", "created": 1000, "timestart": 0, "timeend": 0, "userfullname": "資工系 / CS Alice"},
                                {"discussion": 2, "subject": "Expired", "created": 5000, "timestart": 0, "timeend": 100, "userfullname": "資工系 / CS Alice"},
                            ]
                        },
                    })
                elif fid == 20:
                    out.append({
                        "ok": True,
                        "data": {
                            "discussions": [
                                {"discussion": 3, "subject": "Newest", "created": 3000, "timestart": 4000, "timeend": 0, "userfullname": "電機系 / EE Bob"},
                            ]
                        },
                    })
            return out

    items = ann_mod.get_all_announcements(
        FakeClient(),
        course_ids=[1, 2],
        course_names={1: "Algorithms", 2: "Networks"},
    )
    assert [i["subject"] for i in items] == ["Newest", "Old"]
    assert items[0]["course_name"] == "Networks"
    assert items[0]["author_clean"] == "Bob"
    assert items[1]["course_name"] == "Algorithms"
    assert items[1]["author_clean"] == "Alice"
    assert [name for name, _ in calls] == ["mod_forum_get_forums_by_courses", "call_many_safe"]
    assert len(calls[1][1]) == 2  # qanda skipped when include_qa=False


def test_assignments_and_quizzes(monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "get_course_assignments",
        lambda client, cid, **kw: [
            {
                "id": 5,
                "name": "Lab 1",
                "state": "todo",
                "duedate": 1700000000,
                "due_is_midnight": True,
                "is_late": False,
                "grade_for_display": None,
            }
        ],
    )
    assert cli.main(["get", "assignments", "42"]) == 0
    out = capsys.readouterr().out
    assert "Lab 1" in out
    assert "todo" in out

    monkeypatch.setattr(
        cli,
        "get_course_quizzes",
        lambda client, cid, **kw: [
            {
                "id": 8,
                "name": "Midterm Quiz",
                "state": "finished",
                "timeopen": 1700000000,
                "timeclose": 1700003600,
                "computed_grade": 90.0,
                "attempts_list": [
                    {"attempt": 1, "id": 500, "state": "finished", "sumgrades": 9.0, "timefinish": 1700002000}
                ],
            }
        ],
    )
    assert cli.main(["get", "quizzes", "42", "--attempts"]) == 0
    out = capsys.readouterr().out
    assert "Midterm Quiz" in out
    assert "#1 state=finished" in out
    assert "id=500" not in out

    monkeypatch.setattr(
        cli,
        "get_attempt_review",
        lambda client, aid: {
            "attempt": {"state": "finished"},
            "grade": 90.0,
            "questions": [{"slot": 1, "type": "multichoice", "status": "Correct", "mark": "1.00"}],
        },
    )
    assert cli.main(["get", "quizzes", "--review", "500"]) == 0
    out = capsys.readouterr().out
    assert "Quiz attempt 500" in out
    assert "Correct" in out

    assert cli.main(["get", "quizzes", "42", "--review", "midterm"]) == 0
    out = capsys.readouterr().out
    assert "Quiz attempt 500" in out
    assert "Correct" in out


def test_grades_overview_and_course(monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "get_overview_grades",
        lambda client: [{"courseid": 42, "grade_decoded": "95.00", "is_graded": True, "rank": 1}],
    )
    assert cli.main(["get", "grades"]) == 0
    out = capsys.readouterr().out
    assert "Algorithms" in out
    assert "95.00" in out

    monkeypatch.setattr(
        cli,
        "get_course_grade_items",
        lambda client, cid, **kw: [
            {
                "itemname": "Exam",
                "gradeformatted": "88",
                "rangeformatted": "0–100",
                "percentageformatted": "88 %",
                "weightformatted": "50 %",
                "gradeishidden": False,
            }
        ],
    )
    assert cli.main(["get", "grades", "42", "--no-hidden"]) == 0
    out = capsys.readouterr().out
    assert "Exam" in out
    assert "88" in out


def test_teaching_subcommands(monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "get_enrolled_courses",
        lambda client, **kw: [{"id": 42, "shortname": "CS101_1141", "fullname": "CS101 Algorithms"}],
    )
    monkeypatch.setattr(
        cli,
        "get_teaching_courses",
        lambda client, cids: {42: {"can_manage": True}},
    )
    assert cli.main(["get", "teaching", "courses"]) == 0
    out = capsys.readouterr().out
    assert "CS101 Algorithms" in out
    assert "42" not in out

    monkeypatch.setattr(
        cli,
        "get_enrolled_roster",
        lambda client, cid: [
            {
                "id": 7,
                "student_id": "1140001",
                "display_name": "Alice",
                "roles": ["student"],
                "email": "a@example.edu",
            }
        ],
    )
    assert cli.main(["get", "teaching", "roster", "42"]) == 0
    out = capsys.readouterr().out
    assert "1140001" in out
    assert "Alice" in out

    monkeypatch.setattr(
        cli,
        "get_assignment_teaching_bundle",
        lambda client, cid, aid, **kw: {
            "course_id": cid,
            "assign_id": aid,
            "participants": [
                {
                    "id": 7,
                    "student_id": "1140001",
                    "display_name": "Alice",
                    "submitted": True,
                    "graded": True,
                    "grade": {"grade": "95", "is_graded": True},
                    "outside_table": False,
                }
            ],
        },
    )
    monkeypatch.setattr(
        cli,
        "get_course_assignments",
        lambda client, cid, **kw: [{"id": 5, "name": "Homework 1"}],
    )
    assert cli.main(["get", "teaching", "submissions", "42", "5", "--with-statuses"]) == 0
    out = capsys.readouterr().out
    assert "1140001" in out
    assert "95" in out
    assert "\n7 " not in out

    assert cli.main(["get", "teaching", "submissions", "42", "homew", "--with-statuses"]) == 0
    out = capsys.readouterr().out
    assert "1140001" in out
    assert "95" in out


def test_rich_tables_hide_internal_ids_and_show_names(monkeypatch, capsys):
    pytest.importorskip("rich")
    from types import SimpleNamespace

    from e3_sdk import _cli_ui

    monkeypatch.setattr(_cli_ui, "_can_rich_tty", lambda **kw: True)

    _cli_ui.render_mail({
        "folder": "inbox",
        "messages": [SimpleNamespace(
            id=999,
            unread=True,
            course=SimpleNamespace(shortname="CS101"),
            sender=SimpleNamespace(fullname="Alice"),
            subject="Hello",
            attachments=0,
            time=1700000000,
        )],
    })
    out = capsys.readouterr().out
    assert "999" not in out
    assert "Hello" in out

    _cli_ui.render_calendar([{
        "timesort": 1700000000,
        "reminder_kind": "assign",
        "course": {"shortname": "CS101"},
        "normalized_name": "HW1",
        "cmid": 888,
    }])
    out = capsys.readouterr().out
    assert "888" not in out
    assert "cmid" not in out
    assert "HW1" in out

    _cli_ui.render_grades_overview(
        [{"courseid": 42, "grade_decoded": "95.00", "is_graded": True, "rank": 1}],
        course_names={42: "Algorithms"},
    )
    out = capsys.readouterr().out
    assert "Algorithms" in out
    assert "Course ID" not in out
    assert "42" not in out

    _cli_ui.render_roster(
        [{"id": 777, "student_id": "1140001", "display_name": "Alice", "roles": ["student"], "email": "a@example.edu"}],
        course_id=42,
        course_name="Algorithms",
    )
    out = capsys.readouterr().out
    assert "Algorithms" in out
    assert "User ID" not in out
    assert "777" not in out
    assert "1140001" in out

    _cli_ui.render_teaching_submissions(
        {
            "course_id": 42,
            "assign_id": 5,
            "participants": [{
                "id": 777,
                "student_id": "1140001",
                "display_name": "Alice",
                "submitted": True,
                "graded": True,
                "grade": {"grade": "95", "is_graded": True},
                "outside_table": False,
            }],
        },
        course_name="Algorithms",
        assign_name="Lab 1",
    )
    out = capsys.readouterr().out
    assert "Algorithms / Lab 1" in out
    assert "User ID" not in out
    assert "777" not in out
    assert "1140001" in out


def test_render_assignments_unknown_late_and_teaching_is_graded(monkeypatch, capsys):
    from e3_sdk import _cli_ui

    monkeypatch.setattr(_cli_ui, "_can_rich_tty", lambda **kw: False)
    _cli_ui.render_assignments(
        [
            {
                "id": 9,
                "name": "HW Unknown",
                "state": "past_due",
                "duedate": 1700000000,
                "due_is_midnight": False,
                "is_late": None,
                "grade_for_display": None,
            }
        ],
        course_id=42,
        course_name="Algorithms",
    )
    out = capsys.readouterr().out
    assert "past_due" in out
    assert "late=-" in out
    assert "late=no" not in out

    _cli_ui.render_teaching_submissions(
        {
            "course_id": 42,
            "assign_id": 5,
            "participants": [
                {
                    "id": 777,
                    "student_id": "1140001",
                    "display_name": "Alice",
                    "submitted": True,
                    "is_graded": True,
                    "grade": 95,
                    "outside_table": False,
                }
            ],
        },
        course_name="Algorithms",
        assign_name="Lab 1",
    )
    out = capsys.readouterr().out
    assert "graded=yes" in out
