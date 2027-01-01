# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
#   Source: src/features/assignments/api.ts
#   Commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
#   Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
#
# Modifications: Removed all write/submission mutations (strictly read-only),
# ported assignment rules, filetype group expansion, and task state logic to
# Python, and added late/midnight/grade-only/editpdf/feedback normalization.

"""Read-only assignment listing, submission status, and normalization."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
import time
from typing import Any

from e3_sdk.core.client import MoodleClient

# Moodle filetypes groups observed on E3 (`filetypeslist` mixes groups and extensions).
TYPE_GROUPS: dict[str, list[str]] = {
    "document": [".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt"],
    "presentation": [".ppt", ".pptx", ".odp", ".key"],
    "spreadsheet": [".xls", ".xlsx", ".ods", ".csv"],
    "archive": [".zip", ".rar", ".7z", ".tar", ".gz"],
    "image": [".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic"],
    "web_image": [".jpg", ".jpeg", ".png", ".gif", ".webp"],
    "audio": [".mp3", ".m4a", ".wav"],
    "video": [".mp4", ".mov", ".webm"],
    "html_track": [".vtt"],
}


def expand_filetypes(filetypes_raw: str | None) -> list[str]:
    """Expand Moodle filetype groups and raw tokens into normalized extensions."""
    if not filetypes_raw:
        return []
    tokens = [
        tok.strip().lower()
        for tok in filetypes_raw.replace(",", " ").replace(";", " ").split()
        if tok.strip()
    ]
    out: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if token in TYPE_GROUPS:
            expanded = TYPE_GROUPS[token]
        elif token == "*":
            expanded = []
        elif token.startswith("."):
            expanded = [token]
        else:
            expanded = [f".{token}"]
        for ext in expanded:
            ext = ext.lstrip(".")
            if ext not in seen:
                seen.add(ext)
                out.append(ext)
    return out


def _get_config(
    raw_assign: dict[str, Any],
    subtype: str,
    plugin: str,
    name: str,
) -> str | None:
    for cfg in raw_assign.get("configs") or []:
        if (
            isinstance(cfg, dict)
            and cfg.get("subtype") == subtype
            and cfg.get("plugin") == plugin
            and cfg.get("name") == name
        ):
            value = cfg.get("value")
            return None if value is None else str(value)
    return None


def extract_assign_rules(raw_assign: dict[str, Any]) -> dict[str, Any]:
    """Extract submission plugin enablement and limits from ``configs``."""
    raw_filetypes = _get_config(raw_assign, "assignsubmission", "file", "filetypeslist")
    word_limit_raw = _get_config(raw_assign, "assignsubmission", "onlinetext", "wordlimit")
    word_limit = int(word_limit_raw) if word_limit_raw and word_limit_raw.isdigit() and int(word_limit_raw) > 0 else None
    max_files_raw = _get_config(raw_assign, "assignsubmission", "file", "maxfilesubmissions")
    max_bytes_raw = _get_config(raw_assign, "assignsubmission", "file", "maxsubmissionsizebytes")
    max_files = int(max_files_raw) if max_files_raw and max_files_raw.isdigit() else 20
    max_bytes = int(max_bytes_raw) if max_bytes_raw and max_bytes_raw.isdigit() else 0

    return {
        "file_enabled": _get_config(raw_assign, "assignsubmission", "file", "enabled") == "1",
        "text_enabled": _get_config(raw_assign, "assignsubmission", "onlinetext", "enabled") == "1",
        "comments_enabled": _get_config(raw_assign, "assignsubmission", "comments", "enabled") == "1",
        "max_files": max_files,
        "max_bytes": max_bytes,
        "allowed_filetypes": expand_filetypes(raw_filetypes),
        "word_limit": word_limit,
    }


def is_due_midnight(duedate: int | None, *, tz_offset_hours: int = 8) -> bool:
    """Return True if ``duedate`` falls at ``00:00`` in local time (default UTC+8)."""
    if not duedate or duedate <= 0:
        return False
    tz = timezone(timedelta(hours=tz_offset_hours))
    dt = datetime.fromtimestamp(int(duedate), tz=tz)
    return dt.hour == 0 and dt.minute == 0


def _active_submission(status: dict[str, Any] | None) -> dict[str, Any] | None:
    if not status:
        return None
    lastattempt = status.get("lastattempt") or {}
    return lastattempt.get("submission") or lastattempt.get("teamsubmission") or None


def _extract_submitted_files(sub: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not sub:
        return []
    files: list[dict[str, Any]] = []
    for plugin in sub.get("plugins") or []:
        if plugin.get("type") != "file":
            continue
        for area in plugin.get("fileareas") or []:
            files.extend(area.get("files") or [])
    return files


def _extract_online_text(sub: dict[str, Any] | None) -> str:
    if not sub:
        return ""
    for plugin in sub.get("plugins") or []:
        if plugin.get("type") != "onlinetext":
            continue
        for editor in plugin.get("editorfields") or []:
            text = editor.get("text")
            if isinstance(text, str):
                return text
    return ""


def _extract_feedback(
    status: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, str | None, list[dict[str, Any]]]:
    """Extract normalized feedback dict, HTML grade string, and editpdf files."""
    if not status:
        return None, None, []
    fb = status.get("feedback")
    if not isinstance(fb, dict):
        return None, None, []

    grade_for_display = fb.get("gradefordisplay")
    comments_text = ""
    feedback_files: list[dict[str, Any]] = []
    editpdf_files: list[dict[str, Any]] = []

    for plugin in fb.get("plugins") or []:
        ptype = plugin.get("type")
        if ptype == "comments":
            for editor in plugin.get("editorfields") or []:
                text = editor.get("text")
                if isinstance(text, str) and text:
                    comments_text = text
                    break
        elif ptype == "file":
            for area in plugin.get("fileareas") or []:
                feedback_files.extend(area.get("files") or [])
        elif ptype == "editpdf":
            for area in plugin.get("fileareas") or []:
                area_name = str(area.get("area") or "")
                if area_name in ("download", "partial") or not area_name:
                    for entry in area.get("files") or []:
                        item = dict(entry)
                        item.setdefault("area", area_name)
                        editpdf_files.append(item)

    normalized = {
        "grade": fb.get("grade"),
        "grade_for_display": grade_for_display,
        "graded_date": fb.get("gradeddate"),
        "comments": comments_text,
        "files": feedback_files,
        "editpdf_files": editpdf_files,
    }
    return normalized, grade_for_display, editpdf_files


def _merge_feedback_files(
    feedback: dict[str, Any] | None,
    editpdf_files: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Combine ``assignfeedback_file`` entries (first) with filtered ``editpdf`` files."""
    merged: list[dict[str, Any]] = []
    seen: set[Any] = set()
    sources = list((feedback or {}).get("files") or []) + list(editpdf_files or [])
    for entry in sources:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("fileurl") or entry.get("url") or "").strip()
        key: Any = url if url else (str(entry.get("filename") or ""), entry.get("filesize"))
        if key in seen:
            continue
        seen.add(key)
        merged.append(entry)
    return merged


def _has_meaningful_feedback(feedback: dict[str, Any] | None) -> bool:
    """Return True if normalized feedback contains a grade, comment, or file."""
    if not feedback:
        return False
    grade = feedback.get("grade")
    if isinstance(grade, dict):
        inner = grade.get("grade")
        if inner is None:
            has_grade = False
        elif isinstance(inner, str):
            stripped = inner.strip()
            has_grade = bool(stripped) and stripped not in ("-1", "-1.00000")
        elif isinstance(inner, (int, float)) and not isinstance(inner, bool):
            has_grade = inner != -1
        else:
            has_grade = True
    else:
        has_grade = grade is not None and (not isinstance(grade, str) or bool(grade.strip()))
    grade_for_display = feedback.get("grade_for_display")
    comments = feedback.get("comments")
    return bool(
        has_grade
        or (isinstance(grade_for_display, str) and grade_for_display.strip())
        or (isinstance(comments, str) and comments.strip())
        or feedback.get("files")
        or feedback.get("editpdf_files")
    )


def _is_effectively_graded(
    raw_assign: dict[str, Any],
    status: dict[str, Any] | None,
    feedback: dict[str, Any] | None,
) -> bool:
    """Return True when feedback is meaningful or grading is finalized/released."""
    if _has_meaningful_feedback(feedback):
        return True
    lastattempt = (status or {}).get("lastattempt") or {}
    if not lastattempt.get("graded"):
        return False
    gradingstatus = str(lastattempt.get("gradingstatus") or "").strip().lower()
    if gradingstatus in ("graded", "released"):
        return True
    if bool(raw_assign.get("markingworkflow")) or gradingstatus in (
        "notgraded",
        "inmarking",
        "readyforreview",
        "inreview",
        "readyforrelease",
    ):
        return False
    return True


def compute_task_state(
    raw_assign: dict[str, Any],
    status: dict[str, Any] | None = None,
    *,
    now: float | None = None,
) -> str:
    """Compute assignment lifecycle state.

    With submission status: ``upcoming``/``todo``/``late``/``closed``/``submitted``/``graded``.
    Without status (``status is None``): neutral time-based ``upcoming``/``open``/``past_due``/``closed``.
    """
    current_ts = time.time() if now is None else now
    lastattempt = (status or {}).get("lastattempt") or {}
    sub = _active_submission(status)

    if status is not None:
        feedback, _, _ = _extract_feedback(status)
        if _is_effectively_graded(raw_assign, status, feedback):
            return "graded"
        if sub and sub.get("status") == "submitted":
            return "submitted"

    allow_from = int(raw_assign.get("allowsubmissionsfromdate") or 0)
    if allow_from and allow_from > current_ts:
        return "upcoming"

    duedate = int(raw_assign.get("duedate") or 0)
    extension = int(lastattempt.get("extensionduedate") or 0)
    effective_due = max(duedate, extension)
    if not effective_due or effective_due > current_ts:
        return "open" if status is None else "todo"

    rules = extract_assign_rules(raw_assign)
    is_grade_only = bool(raw_assign.get("nosubmissions")) or (
        not rules["file_enabled"] and not rules["text_enabled"]
    )
    if is_grade_only:
        return "closed"

    cutoff = int(raw_assign.get("cutoffdate") or 0)
    if cutoff and cutoff < current_ts:
        return "closed"
    return "past_due" if status is None else "late"


def normalize_assignment(
    raw_assign: dict[str, Any],
    status: dict[str, Any] | None = None,
    *,
    now: float | None = None,
    tz_offset_hours: int = 8,
) -> dict[str, Any]:
    """Normalize a raw assignment dict and optional submission status."""
    current_ts = time.time() if now is None else now
    rules = extract_assign_rules(raw_assign)
    nosubmissions = bool(raw_assign.get("nosubmissions"))
    is_grade_only = nosubmissions or (not rules["file_enabled"] and not rules["text_enabled"])

    lastattempt = (status or {}).get("lastattempt") or {}
    sub = _active_submission(status)
    sub_status = str(sub.get("status")) if sub and sub.get("status") is not None else None
    sub_timemodified = int(sub.get("timemodified") or 0) if sub else None

    duedate = int(raw_assign.get("duedate") or 0)
    extension = int(lastattempt.get("extensionduedate") or 0)
    effective_duedate = max(duedate, extension)

    # Moodle provides no late flag: compare submission.timemodified against due date.
    is_late: bool | None
    if effective_duedate <= 0 or is_grade_only:
        is_late = False
    elif status is None:
        is_late = None
    elif sub_status == "submitted" and sub_timemodified:
        is_late = sub_timemodified > effective_duedate
    else:
        is_late = current_ts > effective_duedate

    feedback, grade_for_display, editpdf_files = _extract_feedback(status)
    feedback_files = _merge_feedback_files(feedback, editpdf_files)
    grading_status = str(lastattempt.get("gradingstatus") or "").strip() or None
    marking_workflow = bool(raw_assign.get("markingworkflow"))
    graded = _is_effectively_graded(raw_assign, status, feedback)

    return {
        "id": int(raw_assign.get("id") or 0),
        "cmid": int(raw_assign.get("cmid") or 0),
        "course": int(raw_assign.get("course") or 0),
        "name": str(raw_assign.get("name") or ""),
        "intro": str(raw_assign.get("intro") or ""),
        "intro_attachments": list(raw_assign.get("introattachments") or []),
        "allowsubmissionsfromdate": int(raw_assign.get("allowsubmissionsfromdate") or 0),
        "duedate": duedate,
        "cutoffdate": int(raw_assign.get("cutoffdate") or 0),
        "extensionduedate": extension,
        "effective_duedate": effective_duedate,
        "due_is_midnight": is_due_midnight(effective_duedate, tz_offset_hours=tz_offset_hours),
        "submissiondrafts": bool(raw_assign.get("submissiondrafts")),
        "nosubmissions": nosubmissions,
        "is_grade_only": is_grade_only,
        "is_late": is_late,
        # E3 sets submissiondrafts=0 so cansubmit is always false; use canedit.
        "can_edit": bool(lastattempt.get("canedit")),
        "can_submit": bool(lastattempt.get("cansubmit")),
        "submission_status": sub_status,
        "submission_timemodified": sub_timemodified,
        "submitted_files": _extract_submitted_files(sub),
        "online_text": _extract_online_text(sub),
        "feedback": feedback,
        "feedback_files": feedback_files,
        "grade_for_display": grade_for_display,
        "editpdf_files": editpdf_files,
        "grading_status": grading_status,
        "marking_workflow": marking_workflow,
        "allowed_filetypes": rules["allowed_filetypes"],
        "rules": rules,
        "state": compute_task_state(raw_assign, status, now=current_ts),
        "graded": graded,
        "raw": raw_assign,
        "raw_status": status,
    }


def get_assignments_by_courses(
    client: MoodleClient,
    course_ids: Sequence[int],
) -> dict[int, list[dict[str, Any]]]:
    """Fetch raw assignments keyed by course id via ``mod_assign_get_assignments``."""
    unique_ids = sorted({int(cid) for cid in course_ids})
    if not unique_ids:
        return {}
    res = client.call("mod_assign_get_assignments", {"courseids": unique_ids})
    out: dict[int, list[dict[str, Any]]] = {}
    if isinstance(res, dict):
        for course in res.get("courses") or []:
            if isinstance(course, dict) and course.get("id") is not None:
                out[int(course["id"])] = list(course.get("assignments") or [])
    return out


def get_submission_status(
    client: MoodleClient,
    assign_id: int,
    *,
    userid: int | None = None,
) -> dict[str, Any]:
    """Fetch submission status for a single assignment via ``mod_assign_get_submission_status``."""
    params: dict[str, Any] = {"assignid": int(assign_id)}
    if userid is not None:
        params["userid"] = int(userid)
    res = client.call("mod_assign_get_submission_status", params)
    return dict(res) if isinstance(res, dict) else {}


def get_course_assignments(
    client: MoodleClient,
    course_id: int,
    *,
    include_status: bool = True,
) -> list[dict[str, Any]]:
    """Fetch and normalize all assignments for a course, batching statuses via ``call_many_safe``."""
    cid = int(course_id)
    raw_assignments = get_assignments_by_courses(client, [cid]).get(cid, [])
    if not raw_assignments:
        return []

    statuses: list[dict[str, Any] | None]
    if include_status:
        requests_list = [
            ("mod_assign_get_submission_status", {"assignid": int(a["id"])})
            for a in raw_assignments
        ]
        results = client.call_many_safe(requests_list)
        statuses = [
            entry["data"]
            if isinstance(entry, dict) and entry.get("ok") and isinstance(entry.get("data"), dict)
            else None
            for entry in results
        ]
    else:
        statuses = [None] * len(raw_assignments)

    return [
        normalize_assignment(assign, status)
        for assign, status in zip(raw_assignments, statuses)
    ]
