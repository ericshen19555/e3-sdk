# Copyright (c) 2026 e3-sdk Contributors
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
# Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
# Licensed under the Apache License, Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0)
# Upstream commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
# Upstream source(s):
#   - src/features/teaching/api.ts
#   - src/features/teaching/bundle.ts
# Modifications:
#   - Ported strictly read-only teacher/TA roster, submission, grade, and mapping APIs
#     (excluding save_grade, save_user_extensions, and draft uploads).
#   - Added get_enrolled_roster merging core_enrol_get_enrolled_users and
#     core_grades_get_gradable_users, plus get_assignment_teaching_bundle combining
#     submissions, grades, user mappings, list_participants, and gradable users.
#   - Ported pure UTF-8 BOM / Big5 CSV encoding/decoding, zip naming, and worksheet parsing.

"""Read-only teaching/TA roster, grading bundle, and offline worksheet helpers."""

from __future__ import annotations

import math
import re
from typing import Any, Iterable, Sequence

from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import MoodleError
from e3_sdk.core.files import sanitize_filename

TEACHER_ROLE_SHORTNAMES: frozenset[str] = frozenset(
    {"editingteacher", "teacher", "manager", "coursecreator"}
)

_MLANG_RE = re.compile(r"\{mlang[^}]*\}")
_DEPT_PREFIX_RE = re.compile(r"^.+?\s/\s\S+\s+")
_USERID_SUFFIX_RE = re.compile(r"_(\d+)(?:\.[^.]+)?$")
_NOISE_PATH_RE = re.compile(r"(^|/)(__MACOSX|\.DS_Store)")

# Default column headers (English canonical + recognized multi-language aliases).
DEFAULT_CSV_HEADERS: tuple[str, ...] = (
    "Student ID",
    "Name",
    "Email",
    "User ID",
    "Status",
    "Time",
    "Grade",
    "Comment",
)

_SID_HEADERS: frozenset[str] = frozenset(
    {"student id", "sid", "學號", "学号", "學籍番号", "帳號", "username"}
)
_USERID_HEADERS: frozenset[str] = frozenset(
    {"user id", "userid", "id", "使用者 id", "用户 id", "ユーザー id", "e3 id"}
)
_EMAIL_HEADERS: frozenset[str] = frozenset(
    {"email", "e-mail", "email address", "電子郵件", "電子郵件地址", "電子信箱", "邮箱", "メール"}
)
_GRADE_HEADERS: frozenset[str] = frozenset(
    {"grade", "score", "分數", "成绩", "成績", "得分", "得点"}
)
_COMMENT_HEADERS: frozenset[str] = frozenset(
    {"comment", "comments", "feedback", "評語", "评语", "回饋", "反馈", "コメント", "フィードバック"}
)
_ONLINE_TEXT_FILENAMES: frozenset[str] = frozenset(
    {"online_text.html", "onlinetext.html", "線上文字.html", "在线文本.html", "オンラインテキスト.html"}
)


def is_teacher_role(roles: Iterable[str | dict[str, Any]]) -> bool:
    """Return True if any role shortname indicates teaching/grading staff."""
    for role in roles:
        shortname = (
            role.get("shortname", "") if isinstance(role, dict) else str(role)
        )
        if shortname.strip().lower() in TEACHER_ROLE_SHORTNAMES:
            return True
    return False


def is_auditor(participant: dict[str, Any]) -> bool:
    """Return True if every role on the participant is ``guest``."""
    roles = participant.get("roles") or []
    return bool(roles) and all(
        str(r.get("shortname") or "").lower() == "guest" for r in roles
    )


def display_name(name: str) -> str:
    """Strip E3's ``dept / abbrev `` prefix and ``{mlang}`` markers from a name."""
    cleaned = _MLANG_RE.sub("", name or "")
    cleaned = _DEPT_PREFIX_RE.sub("", cleaned)
    return cleaned.strip()


def _parse_grade_row(row: dict[str, Any]) -> dict[str, Any]:
    """Normalize a ``mod_assign_get_grades`` row.

    Moodle encodes ungraded entries as grade ``"-1.00000"`` (numeric ``-1``)
    and/or ``grader == -1``.
    """
    raw_grade = row.get("grade")
    grader = int(row["grader"]) if row.get("grader") is not None else -1
    numeric: float | None = None
    if raw_grade not in (None, ""):
        try:
            parsed = float(raw_grade)
            if math.isfinite(parsed) and parsed != -1.0:
                numeric = parsed
        except (TypeError, ValueError):
            numeric = None
    is_graded = numeric is not None and grader != -1
    if not is_graded:
        numeric = None
    return {
        "userid": int(row["userid"]),
        "raw_grade": raw_grade,
        "numeric_grade": numeric,
        "is_graded": is_graded,
        "grader": grader,
        "timemodified": int(row.get("timemodified") or 0),
        "attemptnumber": int(row.get("attemptnumber") or 0),
    }


def get_teaching_courses(
    client: MoodleClient, course_ids: Sequence[int]
) -> dict[int, dict[str, bool]]:
    """Return courses where the user can edit or grade.

    Calls ``core_course_get_user_administration_options`` once for all courses.
    """
    ids = sorted({int(cid) for cid in course_ids})
    if not ids:
        return {}
    res = client.call(
        "core_course_get_user_administration_options", {"courseids": ids}
    )
    teaching: dict[int, dict[str, bool]] = {}
    for course in res.get("courses") or []:
        available = {
            str(opt.get("name") or "")
            for opt in (course.get("options") or [])
            if opt.get("available")
        }
        if available & {"update", "gradebook", "reports"}:
            teaching[int(course["id"])] = {
                "edit": "update" in available,
                "grade": "gradebook" in available or "update" in available,
            }
    return teaching


def _safe_gradable_users(
    client: MoodleClient, course_id: int
) -> list[dict[str, Any]]:
    try:
        res = client.call(
            "core_grades_get_gradable_users",
            {"courseid": int(course_id), "groupid": 0, "onlyactive": False},
        )
        return list(res.get("users") or [])
    except MoodleError:
        return []


def get_enrolled_roster(
    client: MoodleClient, course_id: int
) -> list[dict[str, Any]]:
    """Fetch course roster merging ``core_enrol_get_enrolled_users`` and gradable users.

    Student IDs (學號) are often exposed to teachers only through
    ``core_grades_get_gradable_users`` as ``username`` (or ``idnumber``).
    Merging both calls ensures real student IDs are populated and no user
    missing from one endpoint is dropped.
    """
    cid = int(course_id)
    if hasattr(client, "call_many_safe"):
        results = client.call_many_safe(
            [
                ("core_enrol_get_enrolled_users", {"courseid": cid}),
                (
                    "core_grades_get_gradable_users",
                    {"courseid": cid, "groupid": 0, "onlyactive": False},
                ),
            ]
        )
        enrolled_entry, gradable_entry = results
        if not enrolled_entry.get("ok"):
            raise enrolled_entry["error"]
        enrolled = list(enrolled_entry.get("data") or [])
        gradable = (
            list((gradable_entry.get("data") or {}).get("users") or [])
            if gradable_entry.get("ok") and isinstance(gradable_entry.get("data"), dict)
            else []
        )
    else:
        enrolled = list(
            client.call("core_enrol_get_enrolled_users", {"courseid": cid}) or []
        )
        gradable = _safe_gradable_users(client, cid)
    gradable_by_id = {int(u["id"]): u for u in gradable if u.get("id") is not None}

    roster: list[dict[str, Any]] = []
    seen: set[int] = set()

    for user in enrolled:
        uid = int(user["id"])
        seen.add(uid)
        g = gradable_by_id.get(uid) or {}
        username = str(user.get("username") or g.get("username") or "")
        idnumber = str(user.get("idnumber") or g.get("idnumber") or "")
        student_id = username or idnumber
        roles = list(user.get("roles") or [])
        fullname = str(user.get("fullname") or g.get("fullname") or "")
        roster.append(
            {
                "id": uid,
                "fullname": fullname,
                "display_name": display_name(fullname),
                "username": username,
                "idnumber": idnumber,
                "student_id": student_id,
                "email": user.get("email") or g.get("email"),
                "suspended": bool(user.get("suspended") or g.get("suspended")),
                "profileimageurl": user.get("profileimageurl"),
                "groups": list(user.get("groups") or []),
                "roles": roles,
                "is_teacher": is_teacher_role(roles),
                "outside_enrolled": False,
            }
        )

    for uid, g in gradable_by_id.items():
        if uid in seen:
            continue
        username = str(g.get("username") or "")
        idnumber = str(g.get("idnumber") or "")
        fullname = str(g.get("fullname") or "")
        roster.append(
            {
                "id": uid,
                "fullname": fullname,
                "display_name": display_name(fullname),
                "username": username,
                "idnumber": idnumber,
                "student_id": username or idnumber,
                "email": g.get("email"),
                "suspended": bool(g.get("suspended")),
                "profileimageurl": None,
                "groups": [],
                "roles": [],
                "is_teacher": False,
                "outside_enrolled": True,
            }
        )

    return roster


def extract_online_text(status: dict[str, Any] | None) -> str:
    """Extract online text HTML from a ``mod_assign_get_submission_status`` response."""
    if not status:
        return ""
    last = status.get("lastattempt") or {}
    sub = last.get("submission") or last.get("teamsubmission") or {}
    for plugin in sub.get("plugins") or []:
        if plugin.get("type") == "onlinetext":
            fields = plugin.get("editorfields") or []
            if fields:
                return str(fields[0].get("text") or "")
    return ""


def extract_submitted_files(status: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Extract submitted file descriptors from a submission status response."""
    if not status:
        return []
    last = status.get("lastattempt") or {}
    sub = last.get("submission") or last.get("teamsubmission") or {}
    files: list[dict[str, Any]] = []
    for plugin in sub.get("plugins") or []:
        if plugin.get("type") == "file":
            for area in plugin.get("fileareas") or []:
                files.extend(area.get("files") or [])
    return files


def extract_feedback_comment(status: dict[str, Any] | None) -> str:
    """Extract teacher feedback comment HTML from a submission status response."""
    if not status:
        return ""
    feedback = status.get("feedback") or {}
    for plugin in feedback.get("plugins") or []:
        if plugin.get("type") == "comments":
            fields = plugin.get("editorfields") or []
            if fields:
                return str(fields[0].get("text") or "")
    return ""


def extract_feedback_files(status: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Extract teacher feedback files from a submission status response."""
    if not status:
        return []
    feedback = status.get("feedback") or {}
    file_entries: list[dict[str, Any]] = []
    editpdf_entries: list[dict[str, Any]] = []
    for plugin in feedback.get("plugins") or []:
        ptype = plugin.get("type")
        if ptype == "file":
            for area in plugin.get("fileareas") or []:
                file_entries.extend(area.get("files") or [])
        elif ptype == "editpdf":
            for area in plugin.get("fileareas") or []:
                area_name = str(area.get("area") or "")
                if area_name in ("download", "partial") or not area_name:
                    editpdf_entries.extend(area.get("files") or [])
    files: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for entry in file_entries + editpdf_entries:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("fileurl") or entry.get("url") or "").strip()
        key: Any = url if url else (str(entry.get("filename") or ""), entry.get("filesize"))
        if key in seen:
            continue
        seen.add(key)
        files.append(entry)
    return files


def get_assignment_teaching_bundle(
    client: MoodleClient,
    course_id: int,
    assign_id: int,
    *,
    fetch_statuses: bool = False,
) -> dict[str, Any]:
    """Build a complete read-only teaching/grading view for one assignment.

    Combines:
    - ``mod_assign_get_submissions``
    - ``mod_assign_get_grades`` (treats ``"-1.00000"`` + ``grader == -1`` as ungraded)
    - ``mod_assign_get_user_mappings`` (blind-marking participant numbers)
    - ``mod_assign_list_participants``
    - ``core_grades_get_gradable_users`` (real student IDs and inactive/withdrawn
      students dropped by ``list_participants`` who still submitted)
    """
    cid = int(course_id)
    aid = int(assign_id)

    if hasattr(client, "call_many_safe"):
        results = client.call_many_safe(
            [
                ("mod_assign_get_submissions", {"assignmentids": [aid]}),
                ("mod_assign_get_grades", {"assignmentids": [aid]}),
                ("mod_assign_get_user_mappings", {"assignmentids": [aid]}),
                (
                    "mod_assign_list_participants",
                    {
                        "assignid": aid,
                        "groupid": 0,
                        "filter": "",
                        "includeenrolments": False,
                    },
                ),
                (
                    "core_grades_get_gradable_users",
                    {"courseid": cid, "groupid": 0, "onlyactive": False},
                ),
            ]
        )
        subs_entry, grades_entry, mappings_entry, participants_entry, gradable_entry = results
        for entry in (subs_entry, grades_entry, mappings_entry, participants_entry):
            if not entry.get("ok"):
                raise entry["error"]
        subs_res = subs_entry.get("data")
        grades_res = grades_entry.get("data")
        mappings_res = mappings_entry.get("data")
        participants_raw = list(participants_entry.get("data") or [])
        gradable_raw = (
            list((gradable_entry.get("data") or {}).get("users") or [])
            if gradable_entry.get("ok") and isinstance(gradable_entry.get("data"), dict)
            else []
        )
    else:
        subs_res = client.call("mod_assign_get_submissions", {"assignmentids": [aid]})
        grades_res = client.call("mod_assign_get_grades", {"assignmentids": [aid]})
        mappings_res = client.call("mod_assign_get_user_mappings", {"assignmentids": [aid]})
        participants_raw = list(
            client.call(
                "mod_assign_list_participants",
                {
                    "assignid": aid,
                    "groupid": 0,
                    "filter": "",
                    "includeenrolments": False,
                },
            )
            or []
        )
        gradable_raw = _safe_gradable_users(client, cid)

    submissions: dict[int, dict[str, Any]] = {}
    for assignment in (subs_res or {}).get("assignments") or []:
        for sub in assignment.get("submissions") or []:
            uid = int(sub["userid"])
            existing = submissions.get(uid)
            if existing is None or int(sub.get("attemptnumber") or 0) >= int(
                existing.get("attemptnumber") or 0
            ):
                submissions[uid] = dict(sub)

    grades: dict[int, dict[str, Any]] = {}
    for assignment in (grades_res or {}).get("assignments") or []:
        for row in assignment.get("grades") or []:
            parsed = _parse_grade_row(row)
            uid = parsed["userid"]
            existing = grades.get(uid)
            if existing is None or parsed["attemptnumber"] > existing["attemptnumber"]:
                grades[uid] = parsed

    user_mappings: dict[int, int] = {}
    for assignment in (mappings_res or {}).get("assignments") or []:
        for mapping in assignment.get("mappings") or []:
            if mapping.get("userid") is not None and mapping.get("id") is not None:
                user_mappings[int(mapping["userid"])] = int(mapping["id"])

    gradable_by_id = {
        int(u["id"]): u for u in gradable_raw if u.get("id") is not None
    }
    student_ids: dict[int, str] = {}
    for uid, g in gradable_by_id.items():
        sid = str(g.get("username") or g.get("idnumber") or "")
        if sid:
            student_ids[uid] = sid

    def _build_entry(
        uid: int,
        base: dict[str, Any],
        *,
        outside_table: bool,
    ) -> dict[str, Any]:
        g_user = gradable_by_id.get(uid) or {}
        sub = submissions.get(uid)
        grade = grades.get(uid)
        sub_status = str(
            (sub or {}).get("status") or base.get("submissionstatus") or ""
        )
        submitted = bool(base.get("submitted")) or sub_status == "submitted"
        username = str(base.get("username") or g_user.get("username") or "")
        idnumber = str(base.get("idnumber") or g_user.get("idnumber") or "")
        fullname = str(base.get("fullname") or g_user.get("fullname") or "")
        return {
            "id": uid,
            "fullname": fullname,
            "display_name": display_name(fullname),
            "username": username,
            "idnumber": idnumber,
            "student_id": username or idnumber or student_ids.get(uid, ""),
            "email": base.get("email") or g_user.get("email"),
            "participant_number": user_mappings.get(uid),
            "submitted": submitted,
            "submission_status": sub_status or None,
            "submission_timemodified": int(sub["timemodified"])
            if sub and sub.get("timemodified") is not None
            else None,
            "requiregrading": bool(base.get("requiregrading"))
            if not outside_table
            else submitted,
            "grantedextension": bool(base.get("grantedextension")),
            "suspended": bool(base.get("suspended") or g_user.get("suspended")),
            "outside_table": outside_table,
            "grade": grade["numeric_grade"] if grade else None,
            "raw_grade": grade["raw_grade"] if grade else None,
            "is_graded": grade["is_graded"] if grade else False,
            "grader": grade["grader"] if grade else -1,
            "grade_timemodified": grade["timemodified"] if grade else 0,
            "attemptnumber": grade["attemptnumber"] if grade else 0,
            "roles": list(base.get("roles") or []),
            "groups": list(base.get("groups") or []),
        }

    participants: list[dict[str, Any]] = []
    seen: set[int] = set()

    for p in participants_raw:
        uid = int(p["id"])
        seen.add(uid)
        participants.append(_build_entry(uid, p, outside_table=False))

    # Inactive/withdrawn students dropped by list_participants who still appear
    # in gradable users (or have submissions).
    for uid, g_user in gradable_by_id.items():
        if uid in seen:
            continue
        seen.add(uid)
        participants.append(_build_entry(uid, g_user, outside_table=True))

    for uid in submissions:
        if uid in seen:
            continue
        seen.add(uid)
        participants.append(_build_entry(uid, {"id": uid}, outside_table=True))

    if fetch_statuses and participants:
        statuses: dict[int, dict[str, Any]] = {}
        all_ids = [p["id"] for p in participants]
        for i in range(0, len(all_ids), 40):
            chunk = all_ids[i : i + 40]
            calls = [
                ("mod_assign_get_submission_status", {"assignid": aid, "userid": uid})
                for uid in chunk
            ]
            results = client.call_many_safe(calls)
            for uid, raw_res in zip(chunk, results):
                res = (
                    raw_res.get("data")
                    if isinstance(raw_res, dict) and "ok" in raw_res and raw_res.get("ok")
                    else (None if isinstance(raw_res, dict) and "ok" in raw_res else raw_res)
                )
                if isinstance(res, dict):
                    statuses[uid] = res
        for p in participants:
            st = statuses.get(p["id"])
            p["online_text"] = extract_online_text(st)
            p["submitted_files"] = extract_submitted_files(st)
            p["feedback_comment"] = extract_feedback_comment(st)
            p["feedback_files"] = extract_feedback_files(st)

    return {
        "course_id": cid,
        "assign_id": aid,
        "participants": participants,
        "submissions": submissions,
        "grades": grades,
        "user_mappings": user_mappings,
        "student_ids": student_ids,
    }


# ---------------------------------------------------------------------------
# Pure offline grading bundle helpers (adapted from teaching/bundle.ts)


def _safe_segment(value: str) -> str:
    return sanitize_filename(value) or "student"


def folder_name(participant: dict[str, Any], student_id: str | None = None) -> str:
    """Build ``{sid}_{safe_display_name}_{userid}`` matching EM3 download-all layout."""
    sid = student_id if student_id is not None else participant.get("student_id")
    parts = [
        str(sid).strip() if sid else "",
        _safe_segment(display_name(str(participant.get("fullname") or ""))),
        str(participant["id"]),
    ]
    return "_".join(p for p in parts if p)


def zip_entry_name(
    participant: dict[str, Any], filename: str, student_id: str | None = None
) -> str:
    """Build ``{folder}/{safe_filename}`` inside a download-all submission zip."""
    return f"{folder_name(participant, student_id=student_id)}/{_safe_segment(filename)}"


def csv_cell(value: Any) -> str:
    """RFC 4180-style CSV quoting for a single cell value."""
    text = "" if value is None else str(value)
    if any(ch in text for ch in (",", '"', "\n", "\r")):
        return '"' + text.replace('"', '""') + '"'
    return text


def format_grades_csv(
    rows: Sequence[Sequence[Any]],
    *,
    headers: Sequence[str] = DEFAULT_CSV_HEADERS,
    include_bom: bool = True,
) -> bytes:
    """Encode worksheet rows as CRLF CSV bytes with optional UTF-8 BOM for Excel."""
    lines = [",".join(csv_cell(h) for h in headers)]
    for row in rows:
        lines.append(",".join(csv_cell(cell) for cell in row))
    body = "\r\n".join(lines)
    prefix = "\ufeff" if include_bom else ""
    return (prefix + body).encode("utf-8")


def decode_csv_bytes(data: bytes) -> str:
    """Decode CSV bytes as strict UTF-8 (stripping BOM), falling back to Big5."""
    try:
        return data.decode("utf-8").lstrip("\ufeff")
    except UnicodeDecodeError:
        return data.decode("big5", errors="replace")


def parse_csv(text: str) -> list[list[str]]:
    """Parse CSV text preserving quoted newlines and doubled quotes, dropping blank rows."""
    rows: list[list[str]] = []
    row: list[str] = []
    cell: list[str] = []
    quoted = False
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if quoted:
            if ch == '"' and i + 1 < length and text[i + 1] == '"':
                cell.append('"')
                i += 1
            elif ch == '"':
                quoted = False
            else:
                cell.append(ch)
        elif ch == '"':
            quoted = True
        elif ch == ",":
            row.append("".join(cell))
            cell = []
        elif ch in ("\n", "\r"):
            if ch == "\r" and i + 1 < length and text[i + 1] == "\n":
                i += 1
            row.append("".join(cell))
            rows.append(row)
            row = []
            cell = []
        else:
            cell.append(ch)
        i += 1
    if cell or row:
        row.append("".join(cell))
        rows.append(row)
    return [r for r in rows if any(c.strip() for c in r)]


def _find_header_index(header: Sequence[str], candidates: frozenset[str]) -> int:
    for idx, name in enumerate(header):
        if name.strip().lower() in candidates:
            return idx
    return -1


def grades_from_csv(text: str, max_grade: float) -> list[dict[str, Any]]:
    """Parse exported grading worksheet rows with loose multi-language header matching."""
    parsed = parse_csv(text)
    if not parsed:
        return []
    header, *rows = parsed
    i_sid = _find_header_index(header, _SID_HEADERS)
    i_id = _find_header_index(header, _USERID_HEADERS)
    i_email = _find_header_index(header, _EMAIL_HEADERS)
    i_grade = _find_header_index(header, _GRADE_HEADERS)
    i_comment = _find_header_index(header, _COMMENT_HEADERS)

    if i_grade < 0:
        return [{"line": 1, "grade": None, "error": "Missing grade column"}]

    out: list[dict[str, Any]] = []
    for idx, r in enumerate(rows):
        raw_grade = r[i_grade].strip() if i_grade < len(r) else ""
        grade_val: float | None = None
        grade_error: str | None = None
        if raw_grade != "":
            try:
                grade_val = float(raw_grade)
            except ValueError:
                grade_error = f"Invalid grade value: {raw_grade!r}"
            else:
                if not math.isfinite(grade_val):
                    grade_error = f"Invalid grade value: {raw_grade!r}"
                    grade_val = None
                elif grade_val < 0 or grade_val > max_grade:
                    grade_error = f"Grade {raw_grade} out of range [0, {max_grade}]"

        sid = r[i_sid].strip() or None if 0 <= i_sid < len(r) else None
        userid: int | None = None
        if 0 <= i_id < len(r) and r[i_id].strip():
            try:
                userid = int(r[i_id].strip())
            except ValueError:
                userid = None
        email = r[i_email].strip().lower() or None if 0 <= i_email < len(r) else None
        comment = r[i_comment] if 0 <= i_comment < len(r) else None

        error = grade_error
        if not sid and userid is None and not email:
            error = "Missing student key (sid, userid, or email)"

        item: dict[str, Any] = {
            "line": idx + 2,
            "sid": sid,
            "userid": userid,
            "email": email,
            "grade": grade_val,
            "comment": comment,
        }
        if error:
            item["error"] = error
        out.append(item)
    return out


def match_feedback_paths(
    paths: Iterable[str], user_ids: set[int]
) -> dict[str, Any]:
    """Match archive/file paths containing ``_<userid>`` segments back to students."""
    matched: dict[int, list[str]] = {}
    unmatched: list[str] = []
    for path in paths:
        if (
            not path
            or path.endswith("/")
            or _NOISE_PATH_RE.search(path)
            or path.lower().endswith(".csv")
        ):
            continue
        leaf = path.rsplit("/", 1)[-1]
        if leaf.lower() in _ONLINE_TEXT_FILENAMES:
            continue
        segments = [seg for seg in path.split("/") if seg]
        hit: int | None = None
        for seg in segments:
            m = _USERID_SUFFIX_RE.search(seg)
            if m:
                uid = int(m.group(1))
                if uid in user_ids:
                    hit = uid
                    break
        if hit is not None:
            matched.setdefault(hit, []).append(path)
        else:
            unmatched.append(path)
    return {"matched": matched, "unmatched": unmatched}
