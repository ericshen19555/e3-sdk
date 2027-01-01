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

"""Unit tests for e3_sdk.domains modules."""

from __future__ import annotations

from typing import Any

from e3_sdk.domains.announcements import clean_author, extract_internal_links, flatten_thread, reconstruct_threads
from e3_sdk.domains.assignments import (
    compute_task_state,
    expand_filetypes,
    extract_assign_rules,
    is_due_midnight,
    normalize_assignment,
)
from e3_sdk.domains.courses import get_current_term, is_test_zone_course, parse_course, strip_course_images
from e3_sdk.domains.grades import get_course_grade_items, get_overview_grades, normalize_grade_item
from e3_sdk.domains.mail import detect_mail_plugin, list_mail
from e3_sdk.domains.materials import SUPERVIDEO_SKIPPED_REASON, build_course_materials, get_courses_materials_batch
from e3_sdk.domains.notifications import extract_cmid_from_event, normalize_event_name
from e3_sdk.domains.quizzes import parse_review_html
from e3_sdk.domains.teaching import (
    _parse_grade_row,
    decode_csv_bytes,
    extract_feedback_files,
    format_grades_csv,
    grades_from_csv,
    is_teacher_role,
)
from e3_sdk.domains.timetable import parse_ccu_schedule, parse_nycu_schedule


class _FakeClient:
    def __init__(self, base_url: str = "https://e3p.nycu.edu.tw") -> None:
        self.base_url = base_url
        self.token = "TOK"
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get_site_info(self) -> dict[str, Any]:
        return {"userid": 99}

    def call(self, wsfunction: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((wsfunction, dict(params or {})))
        if wsfunction == "gradereport_user_get_grade_items":
            return {"usergrades": [{"gradeitems": [{"itemname": "HW1", "itemtype": "mod", "graderaw": 95, "gradeformatted": "95&nbsp;/&nbsp;100"}]}]}
        if wsfunction == "gradereport_overview_get_course_grades":
            return {"grades": [{"courseid": 1, "grade": "-", "rawgrade": None}, {"courseid": 2, "grade": "90", "rawgrade": 90}]}
        if wsfunction == "mod_folder_get_folders_by_courses":
            return {"folders": [{"coursemodule": 50, "intro": "<p>Drive link</p>", "introfiles": []}]}
        if wsfunction == "local_dcpcmail_get_index":
            return {"totalcount": 1, "messages": [{"id": 7, "subject": "Hello", "unread": True}]}
        return {}

    def call_many_safe(self, requests_list):
        out = []
        for fn, params in requests_list:
            if fn == "core_course_get_contents":
                out.append(
                    {
                        "ok": True,
                        "data": [
                            {
                                "id": 1,
                                "name": "Week 1",
                                "modules": [
                                    {"id": 50, "instance": 5, "modname": "folder", "name": "Empty Folder", "contents": []},
                                    {"id": 51, "instance": 6, "modname": "supervideo", "name": "Clip 1"},
                                ],
                            }
                        ],
                    }
                )
            elif fn == "mod_folder_get_folders_by_courses":
                out.append({"ok": True, "data": self.call(fn, params)})
            else:
                out.append({"ok": False, "error": RuntimeError("unexpected")})
        return out


def test_courses_parsing_and_filtering() -> None:
    raw = {
        "id": 101,
        "shortname": "1151.515505",
        "fullname": "1151.515505.演算法概論 Introduction to Algorithms",
        "categoryname": "115上學期 ",
        "courseimage": "data:image/svg+xml;base64,AAAA",
    }
    stripped = strip_course_images([raw])[0]
    assert "courseimage" not in stripped or not str(stripped.get("courseimage", "")).startswith("data:")
    parsed = parse_course(stripped)
    assert parsed.term == "1151"
    assert parsed.code == "515505"
    assert parsed.title_zh == "演算法概論"
    assert parsed.is_test_zone is False
    assert "1151" in parsed.archive_path

    test_course = {"id": 999, "shortname": "ICT.0112-01", "fullname": "王小明 112000001", "categoryname": "測試區"}
    assert is_test_zone_course(test_course) is True
    assert get_current_term([raw, {"id": 102, "shortname": "1142.100001", "fullname": "1142.100001.X", "startdate": 1}]) == "1151"


def test_materials_folder_backfill_and_supervideo() -> None:
    client = _FakeClient()
    batch = get_courses_materials_batch(client, [101])
    mats = batch[101]
    assert len(mats.folders) == 1
    assert "Drive link" in mats.folders[0].description
    assert len(mats.supervideo_items) == 1
    assert mats.supervideo_items[0].skipped_reason == SUPERVIDEO_SKIPPED_REASON

    direct = build_course_materials(
        101,
        [{"id": 1, "name": "S", "modules": [{"id": 1, "modname": "resource", "name": "R", "contents": [{"filename": "part.f3d", "filepath": "/sub/", "fileurl": "https://e3p.nycu.edu.tw/webservice/pluginfile.php/1/part.f3d", "filesize": 10, "mimetype": "application/zip"}]}]}],
    )
    assert direct.resources[0].files[0].ext == "f3d"
    assert direct.resources[0].files[0].filepath == "/sub/"


def test_assignments_and_announcements() -> None:
    assert "pdf" in expand_filetypes("document")
    # 2026-10-01 00:00 UTC+8 == 2026-09-30 16:00 UTC
    assert is_due_midnight(1790784000, tz_offset_hours=8) is True
    norm = normalize_assignment(
        {"id": 10, "name": "HW1", "duedate": 1790784000, "nosubmissions": 1},
        {"lastattempt": {"canedit": False}},
    )
    assert norm["is_grade_only"] is True
    assert norm["due_is_midnight"] is True

    assert clean_author("資工系 / CS 王小明") == "王小明"
    posts = [
        {"id": 2, "parentid": 1, "timecreated": 20, "message": "reply"},
        {"id": 1, "parentid": 0, "timecreated": 10, "message": "root"},
    ]
    roots = reconstruct_threads(posts)
    flat = flatten_thread(roots)
    assert [p["id"] for p in flat] == [1, 2]
    assert flat[0]["depth"] == 0 and flat[1]["depth"] == 1
    links = extract_internal_links('<a href="https://e3p.nycu.edu.tw/mod/folder/view.php?id=55">f</a>')
    assert links and links[0]["kind"] == "folder"


def test_reconstruct_threads_missing_duplicate_and_cyclic_ids() -> None:
    missing_posts = [
        {"message": "missing", "timecreated": 30},
        {"id": None, "message": "none", "timecreated": 10},
        {"id": 0, "message": "zero", "timecreated": 20},
    ]
    missing_roots = reconstruct_threads(missing_posts)
    missing_flat = flatten_thread(missing_roots)
    assert [p["message"] for p in missing_flat] == ["none", "zero", "missing"]
    assert all(p["depth"] == 0 and p["replies"] == [] for p in missing_flat)

    # Missing-ID reply attached to a valid root is preserved once.
    anon_reply_roots = reconstruct_threads(
        [
            {"parentid": 1, "message": "anon reply", "timecreated": 20},
            {"id": 1, "parentid": 0, "message": "root", "timecreated": 10},
        ]
    )
    anon_reply_flat = flatten_thread(anon_reply_roots)
    assert [p["message"] for p in anon_reply_flat] == ["root", "anon reply"]
    assert [p["depth"] for p in anon_reply_flat] == [0, 1]

    # Duplicate explicit IDs do not produce duplicate roots or replies.
    dup_roots = reconstruct_threads(
        [
            {"id": 1, "parentid": 0, "timecreated": 10, "message": "first-root"},
            {"id": 1, "parentid": 0, "timecreated": 15, "message": "second-root"},
            {"id": 2, "parentid": 1, "timecreated": 20, "message": "first-reply"},
            {"id": 2, "parentid": 1, "timecreated": 25, "message": "second-reply"},
        ]
    )
    dup_flat = flatten_thread(dup_roots)
    assert [p["id"] for p in dup_flat] == [1, 2]
    assert [p["message"] for p in dup_flat] == ["second-root", "second-reply"]
    assert [p["depth"] for p in dup_flat] == [0, 1]

    # 2-node parentid cycle (1 -> 2 -> 1) breaks cleanly at oldest post.
    cycle2_roots = reconstruct_threads(
        [
            {"id": 2, "parentid": 1, "timecreated": 20, "message": "two"},
            {"id": 1, "parentid": 2, "timecreated": 10, "message": "one"},
        ]
    )
    cycle2_flat = flatten_thread(cycle2_roots)
    assert [p["id"] for p in cycle2_flat] == [1, 2]
    assert [p["depth"] for p in cycle2_flat] == [0, 1]

    # 3-node cycle (1 -> 2 -> 3 -> 1) with a tail (4 -> 1) preserves every post.
    cycle3_roots = reconstruct_threads(
        [
            {"id": 4, "parentid": 1, "timecreated": 40, "message": "tail"},
            {"id": 3, "parentid": 1, "timecreated": 30, "message": "three"},
            {"id": 2, "parentid": 3, "timecreated": 20, "message": "two"},
            {"id": 1, "parentid": 2, "timecreated": 10, "message": "one"},
        ]
    )
    cycle3_flat = flatten_thread(cycle3_roots)
    assert [p["id"] for p in cycle3_flat] == [1, 3, 2, 4]
    assert [p["depth"] for p in cycle3_flat] == [0, 1, 2, 1]

    # Normal multi-level thread behaves identically.
    normal_roots = reconstruct_threads(
        [
            {"id": 4, "parentid": 2, "timecreated": 40, "message": "grandchild"},
            {"id": 3, "parentid": 1, "timecreated": 30, "message": "reply-2"},
            {"id": 2, "parentid": 1, "timecreated": 20, "message": "reply-1"},
            {"id": 1, "parentid": 0, "timecreated": 10, "message": "root"},
        ]
    )
    normal_flat = flatten_thread(normal_roots)
    assert [p["id"] for p in normal_flat] == [1, 2, 4, 3]
    assert [p["depth"] for p in normal_flat] == [0, 1, 2, 1]


def test_assignment_rules_empty_numeric_strings() -> None:
    rules = extract_assign_rules(
        {
            "configs": [
                {"subtype": "assignsubmission", "plugin": "file", "name": "maxfilesubmissions", "value": ""},
                {"subtype": "assignsubmission", "plugin": "file", "name": "maxsubmissionsizebytes", "value": ""},
            ]
        }
    )
    assert rules["max_files"] == 20
    assert rules["max_bytes"] == 0

    non_numeric = extract_assign_rules(
        {
            "configs": [
                {"subtype": "assignsubmission", "plugin": "file", "name": "maxfilesubmissions", "value": "abc"},
                {"subtype": "assignsubmission", "plugin": "file", "name": "maxsubmissionsizebytes", "value": "-1"},
            ]
        }
    )
    assert non_numeric["max_files"] == 20
    assert non_numeric["max_bytes"] == 0

    explicit_zero = extract_assign_rules(
        {
            "configs": [
                {"subtype": "assignsubmission", "plugin": "file", "name": "maxfilesubmissions", "value": "0"},
                {"subtype": "assignsubmission", "plugin": "file", "name": "maxsubmissionsizebytes", "value": "1024"},
            ]
        }
    )
    assert explicit_zero["max_files"] == 0
    assert explicit_zero["max_bytes"] == 1024


def test_assignment_task_state_empty_and_real_feedback() -> None:
    raw = {"id": 10, "name": "HW1", "duedate": 0}
    empty_status = {"feedback": {"plugins": []}}
    assert compute_task_state(raw, empty_status, now=100) == "todo"
    norm_empty = normalize_assignment(raw, empty_status, now=100)
    assert norm_empty["state"] == "todo"
    assert norm_empty["graded"] is False

    submitted_empty_fb = {
        "lastattempt": {"submission": {"status": "submitted"}},
        "feedback": {"plugins": []},
    }
    assert compute_task_state(raw, submitted_empty_fb, now=100) == "submitted"

    blank_strings_status = {"feedback": {"grade": "", "gradefordisplay": "   ", "plugins": []}}
    assert compute_task_state(raw, blank_strings_status, now=100) == "todo"

    assert compute_task_state(raw, {"feedback": {"grade": 0, "plugins": []}}, now=100) == "graded"
    assert compute_task_state(raw, {"feedback": {"grade": "0.00", "plugins": []}}, now=100) == "graded"
    assert (
        compute_task_state(raw, {"feedback": {"gradefordisplay": "0&nbsp;/&nbsp;100", "plugins": []}}, now=100)
        == "graded"
    )
    assert (
        compute_task_state(
            raw,
            {"feedback": {"plugins": [{"type": "comments", "editorfields": [{"text": "Nice work"}]}]}},
            now=100,
        )
        == "graded"
    )
    assert (
        compute_task_state(
            raw,
            {"feedback": {"plugins": [{"type": "file", "fileareas": [{"files": [{"filename": "f.pdf"}]}]}]}},
            now=100,
        )
        == "graded"
    )
    assert (
        compute_task_state(
            raw,
            {
                "feedback": {
                    "plugins": [
                        {
                            "type": "editpdf",
                            "fileareas": [{"area": "download", "files": [{"filename": "ann.pdf"}]}],
                        }
                    ]
                }
            },
            now=100,
        )
        == "graded"
    )
    assert compute_task_state(raw, {"lastattempt": {"graded": True}, "feedback": {"plugins": []}}, now=100) == "graded"
    norm_zero = normalize_assignment(raw, {"feedback": {"grade": 0, "plugins": []}}, now=100)
    assert norm_zero["state"] == "graded"
    assert norm_zero["graded"] is True


def test_grades_quizzes_mail_teaching_timetable_notifications() -> None:
    client = _FakeClient()
    items = get_course_grade_items(client, 101)
    assert items[0]["itemname"] == "HW1"
    assert client.calls[-1][1]["userid"] == 99
    overview = get_overview_grades(client)
    assert overview[0]["is_graded"] is False and overview[1]["is_graded"] is True

    review = parse_review_html('<div class="que multichoice"><div class="info"><span class="qno">1</span><div class="state">Correct</div><div class="grade">Mark 1.00 out of 1.00</div></div><div class="content"><div class="qtext">What is 1+1?</div></div></div>')
    assert review["question_count"] == 1

    assert detect_mail_plugin("https://e3p.nycu.edu.tw") == "dcpcmail"
    assert detect_mail_plugin("https://ecourse2.ccu.edu.tw") == "mail"
    mail_res = list_mail(client, folder="inbox")
    assert mail_res["totalcount"] == 1 and mail_res["messages"][0].subject == "Hello"

    assert is_teacher_role(["editingteacher"]) is True
    assert is_teacher_role(["student"]) is False
    csv_bytes = format_grades_csv([["1120001", "Alice", "95"]])
    assert decode_csv_bytes(csv_bytes).startswith("學號") or "1120001" in decode_csv_bytes(csv_bytes)
    assert "中文" in decode_csv_bytes("中文".encode("big5"))

    assert parse_nycu_schedule("M1M2") or parse_nycu_schedule("1AB")
    assert parse_ccu_schedule("一 1,2") is not None

    assert extract_cmid_from_event({"url": "https://e3p.nycu.edu.tw/mod/assign/view.php?id=777"}) == 777
    assert normalize_event_name({"activityname": "Quiz 1", "name": "Quiz 1 關閉"}) == "Quiz 1"


def test_grade_normalization_and_csv_reject_non_finite() -> None:
    for raw_val in ("nan", "inf", "-inf", "NaN", "Infinity"):
        item = normalize_grade_item(
            {
                "itemname": "HW",
                "itemtype": "mod",
                "graderaw": raw_val,
                "grademin": raw_val,
                "grademax": raw_val,
                "gradeformatted": "-",
            }
        )
        assert item.graderaw is None
        assert item.grademin is None
        assert item.grademax is None
        assert item.is_released is False

    for raw_val, expected in (("0", 0.0), ("95.5", 95.5)):
        item = normalize_grade_item(
            {"itemname": "HW", "itemtype": "mod", "graderaw": raw_val, "grademin": "0", "grademax": "100"}
        )
        assert item.graderaw == expected
        assert item.grademin == 0.0
        assert item.grademax == 100.0
        assert item.is_released is True

    csv_text = "\n".join(
        [
            "Student ID,Grade",
            "S1,nan",
            "S2,inf",
            "S3,-inf",
            "S4,0",
            "S5,95.5",
            "S6,120",
        ]
    )
    rows = grades_from_csv(csv_text, max_grade=100)
    assert [r["sid"] for r in rows] == ["S1", "S2", "S3", "S4", "S5", "S6"]

    for row, raw_val in zip(rows[:3], ("nan", "inf", "-inf")):
        assert row["grade"] is None
        assert row["error"] == f"Invalid grade value: {raw_val!r}"

    assert rows[3]["grade"] == 0.0 and "error" not in rows[3]
    assert rows[4]["grade"] == 95.5 and "error" not in rows[4]
    assert rows[5]["grade"] == 120.0 and "out of range" in rows[5]["error"]


def test_parse_grade_row_rejects_non_finite() -> None:
    for raw_val in ("nan", "inf", "-inf"):
        parsed = _parse_grade_row({"userid": 10, "grade": raw_val, "grader": 2})
        assert parsed["numeric_grade"] is None
        assert parsed["is_graded"] is False

    for raw_val, expected in (("0", 0.0), ("88.5", 88.5)):
        parsed = _parse_grade_row({"userid": 10, "grade": raw_val, "grader": 2})
        assert parsed["numeric_grade"] == expected
        assert parsed["is_graded"] is True

    for grader in (2, -1):
        parsed = _parse_grade_row({"userid": 10, "grade": "-1.00000", "grader": grader})
        assert parsed["numeric_grade"] is None
        assert parsed["is_graded"] is False


def test_assignment_feedback_files_merge_and_filter_editpdf() -> None:
    raw = {"id": 51352, "name": "Final - graded answer sheets", "nosubmissions": 1, "duedate": 9999}
    status = {
        "lastattempt": {"graded": False, "gradingstatus": "notgraded"},
        "feedback": {
            "grade": {"id": 1444295, "assignment": 51352, "grade": None},
            "gradefordisplay": None,
            "gradeddate": None,
            "plugins": [
                {
                    "type": "editpdf",
                    "fileareas": [
                        {"area": "download", "files": [{"filename": "annotated.pdf", "fileurl": "https://e3.example/ann.pdf", "filesize": 200}]},
                        {"area": "partial", "files": [{"filename": "partial.pdf", "fileurl": "https://e3.example/part.pdf", "filesize": 150}]},
                        {"area": "pages", "files": [{"filename": "image_page0.png", "fileurl": "https://e3.example/page0.png", "filesize": 50}]},
                        {"area": "stamps", "files": [{"filename": "cross.png", "fileurl": "https://e3.example/cross.png", "filesize": 10}]},
                        {"area": "combined", "files": [{"filename": "combined.pdf", "fileurl": "https://e3.example/combined.pdf", "filesize": 100}]},
                    ],
                },
                {
                    "type": "file",
                    "fileareas": [
                        {
                            "area": "feedback_files",
                            "files": [
                                {"filename": "05-4.pdf", "fileurl": "https://e3.example/05-4.pdf", "filesize": 1303360},
                                {"filename": "annotated.pdf", "fileurl": "https://e3.example/ann.pdf", "filesize": 200},
                            ],
                        }
                    ],
                },
            ],
        },
    }
    norm = normalize_assignment(raw, status, now=100)
    assert [f["filename"] for f in norm["editpdf_files"]] == ["annotated.pdf", "partial.pdf"]
    assert [f["filename"] for f in norm["feedback_files"]] == ["05-4.pdf", "annotated.pdf", "partial.pdf"]
    assert norm["graded"] is True
    assert norm["state"] == "graded"

    teacher_files = extract_feedback_files(status)
    assert [f["filename"] for f in teacher_files] == ["05-4.pdf", "annotated.pdf", "partial.pdf"]


def test_assignment_dict_grade_none_and_sentinel_not_meaningful() -> None:
    raw = {"id": 99, "name": "HW", "duedate": 9999}
    for inner in (None, "", "   ", -1, "-1", "-1.00000"):
        status = {"feedback": {"grade": {"id": 1, "grade": inner}, "plugins": []}}
        norm = normalize_assignment(raw, status, now=100)
        assert norm["graded"] is False
        assert norm["state"] == "todo"


def test_assignment_grade_only_past_due_and_marking_workflow() -> None:
    grade_only = {"id": 48946, "name": "Week13 Supplementary", "nosubmissions": 1, "duedate": 500}
    assert compute_task_state(grade_only, {"lastattempt": {"submission": {"status": "new"}}}, now=1000) == "closed"
    norm_go = normalize_assignment(grade_only, {"lastattempt": {"submission": {"status": "new"}}}, now=1000)
    assert norm_go["state"] == "closed"
    assert norm_go["is_late"] is False

    wf_raw = {"id": 48052, "name": "Exam1", "nosubmissions": 1, "markingworkflow": 1, "duedate": 0}
    wf_status = {"lastattempt": {"graded": True, "gradingstatus": "readyforreview"}, "feedback": None}
    norm_wf = normalize_assignment(wf_raw, wf_status, now=1000)
    assert norm_wf["graded"] is False
    assert norm_wf["state"] == "todo"
    assert norm_wf["grading_status"] == "readyforreview"
    assert norm_wf["marking_workflow"] is True

    wf_released = {"lastattempt": {"graded": True, "gradingstatus": "released"}, "feedback": None}
    norm_rel = normalize_assignment(wf_raw, wf_released, now=1000)
    assert norm_rel["graded"] is True
    assert norm_rel["state"] == "graded"


def test_assignment_neutral_states_without_status() -> None:
    file_cfg = [{"subtype": "assignsubmission", "plugin": "file", "name": "enabled", "value": "1"}]
    upcoming = {
        "id": 1,
        "name": "Future",
        "allowsubmissionsfromdate": 2000,
        "duedate": 3000,
        "configs": file_cfg,
    }
    assert compute_task_state(upcoming, None, now=1000) == "upcoming"
    norm_up = normalize_assignment(upcoming, None, now=1000)
    assert norm_up["state"] == "upcoming"
    assert norm_up["is_late"] is None

    open_future = {
        "id": 2,
        "name": "Open Due",
        "allowsubmissionsfromdate": 500,
        "duedate": 2000,
        "configs": file_cfg,
    }
    assert compute_task_state(open_future, None, now=1000) == "open"
    norm_open = normalize_assignment(open_future, None, now=1000)
    assert norm_open["state"] == "open"
    assert norm_open["is_late"] is None

    open_no_due = {
        "id": 3,
        "name": "Open No Due",
        "allowsubmissionsfromdate": 500,
        "duedate": 0,
        "configs": file_cfg,
    }
    assert compute_task_state(open_no_due, None, now=1000) == "open"
    norm_no_due = normalize_assignment(open_no_due, None, now=1000)
    assert norm_no_due["state"] == "open"
    assert norm_no_due["is_late"] is False

    past_due = {
        "id": 4,
        "name": "Past Due",
        "allowsubmissionsfromdate": 100,
        "duedate": 500,
        "cutoffdate": 0,
        "configs": file_cfg,
    }
    assert compute_task_state(past_due, None, now=1000) == "past_due"
    norm_past = normalize_assignment(past_due, None, now=1000)
    assert norm_past["state"] == "past_due"
    assert norm_past["is_late"] is None

    closed_cutoff = {
        "id": 5,
        "name": "Closed Cutoff",
        "allowsubmissionsfromdate": 100,
        "duedate": 500,
        "cutoffdate": 800,
        "configs": file_cfg,
    }
    assert compute_task_state(closed_cutoff, None, now=1000) == "closed"
    norm_closed = normalize_assignment(closed_cutoff, None, now=1000)
    assert norm_closed["state"] == "closed"
    assert norm_closed["is_late"] is None

    grade_only = {"id": 6, "name": "Grade Only", "nosubmissions": 1, "duedate": 500}
    assert compute_task_state(grade_only, None, now=1000) == "closed"
    norm_go = normalize_assignment(grade_only, None, now=1000)
    assert norm_go["state"] == "closed"
    assert norm_go["is_late"] is False
