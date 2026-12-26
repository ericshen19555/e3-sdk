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
    assert cli.main(["news", "--limit", "5", "--posts", "--include-expired", "--json"]) == 0
    assert seen["perpage"] == 5
    assert seen["include_posts"] is True
    assert seen["filter_expired"] is False
    assert json.loads(capsys.readouterr().out)[0]["subject"] == "System Maintenance"

    assert cli.main(["news", "--posts"]) == 0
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

    assert cli.main(["materials", "42", "--pages", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["course_id"] == 42
    assert payload["page_contents"][0]["name"] == "Syllabus"

    assert cli.main(["materials", "42", "--pages"]) == 0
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

    assert cli.main(["announcements", "42", "--qa"]) == 0
    assert "Homework 1 question" in capsys.readouterr().out

    assert cli.main(["announcements", "--discussion-id", "7"]) == 0
    out = capsys.readouterr().out
    assert "TA" in out
    assert "See slide 5." in out

    assert cli.main(["announcements"]) == 1
    assert "Course ID" in capsys.readouterr().err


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
    assert cli.main(["assignments", "42"]) == 0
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
    assert cli.main(["quizzes", "42", "--attempts"]) == 0
    out = capsys.readouterr().out
    assert "Midterm Quiz" in out
    assert "id=500" in out

    monkeypatch.setattr(
        cli,
        "get_attempt_review",
        lambda client, aid: {
            "attempt": {"state": "finished"},
            "grade": 90.0,
            "questions": [{"slot": 1, "type": "multichoice", "status": "Correct", "mark": "1.00"}],
        },
    )
    assert cli.main(["quizzes", "--review", "500"]) == 0
    out = capsys.readouterr().out
    assert "Quiz attempt 500" in out
    assert "Correct" in out


def test_grades_overview_and_course(monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "get_overview_grades",
        lambda client: [{"courseid": 42, "grade_decoded": "95.00", "is_graded": True, "rank": 1}],
    )
    assert cli.main(["grades"]) == 0
    assert "95.00" in capsys.readouterr().out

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
    assert cli.main(["grades", "42", "--no-hidden"]) == 0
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
    assert cli.main(["teaching", "courses"]) == 0
    assert "42" in capsys.readouterr().out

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
    assert cli.main(["teaching", "roster", "42"]) == 0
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
    assert cli.main(["teaching", "submissions", "42", "5", "--with-statuses"]) == 0
    out = capsys.readouterr().out
    assert "1140001" in out
    assert "95" in out
