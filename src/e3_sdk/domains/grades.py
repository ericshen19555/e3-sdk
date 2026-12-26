# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
#   Source: src/features/course/GradesTab.tsx
#   Commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
#   Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
#
# Modifications: Extracted headless grade API helpers and GradeItem
# normalization from the React component, added overview grades support,
# automatic userid resolution to prevent student nopermissions errors, and
# teacher visibility metadata fields.

"""Read-only overview and per-course grade item helpers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import html
import math
from typing import Any

from e3_sdk.core.client import MoodleClient


@dataclass
class GradeItem:
    """Normalized Moodle grade item record."""

    id: int | None
    itemname: str | None
    itemtype: str
    itemmodule: str | None
    cmid: int | None
    graderaw: float | None
    gradeformatted: str
    grademin: float | None
    grademax: float | None
    rangeformatted: str
    percentageformatted: str
    feedback: str
    weightformatted: str
    gradeishidden: bool
    gradehiddenbydate: bool
    gradeislocked: bool
    gradedategraded: int | None
    is_released: bool
    raw: dict[str, Any] = field(default_factory=dict)


def _is_empty_grade(value: str | None) -> bool:
    return not value or value.strip() in ("", "-")


def _unescape(value: Any) -> str:
    return html.unescape(str(value)) if value is not None else ""


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def normalize_grade_item(raw_item: dict[str, Any]) -> GradeItem:
    """Normalize a raw ``gradereport_user_get_grade_items`` entry into :class:`GradeItem`."""
    gradeformatted = _unescape(raw_item.get("gradeformatted"))
    rangeformatted = _unescape(raw_item.get("rangeformatted"))
    percentageformatted = _unescape(raw_item.get("percentageformatted"))
    weightformatted = _unescape(raw_item.get("weightformatted"))
    graderaw = _to_float(raw_item.get("graderaw"))
    is_released = graderaw is not None or not _is_empty_grade(gradeformatted)

    raw_id = raw_item.get("id")
    raw_cmid = raw_item.get("cmid")
    raw_graded = raw_item.get("gradedategraded")

    return GradeItem(
        id=int(raw_id) if raw_id is not None else None,
        itemname=raw_item.get("itemname"),
        itemtype=str(raw_item.get("itemtype") or ""),
        itemmodule=raw_item.get("itemmodule"),
        cmid=int(raw_cmid) if raw_cmid is not None else None,
        graderaw=graderaw,
        gradeformatted=gradeformatted,
        grademin=_to_float(raw_item.get("grademin")),
        grademax=_to_float(raw_item.get("grademax")),
        rangeformatted=rangeformatted,
        percentageformatted=percentageformatted,
        feedback=str(raw_item.get("feedback") or ""),
        weightformatted=weightformatted,
        gradeishidden=bool(raw_item.get("gradeishidden")),
        gradehiddenbydate=bool(raw_item.get("gradehiddenbydate")),
        gradeislocked=bool(raw_item.get("gradeislocked")),
        gradedategraded=int(raw_graded) if raw_graded is not None else None,
        is_released=is_released,
        raw=raw_item,
    )


def get_overview_grades(
    client: MoodleClient,
    *,
    userid: int | None = None,
) -> list[dict[str, Any]]:
    """Fetch course-level grades via ``gradereport_overview_get_course_grades``.

    Ungraded courses are returned with ``grade == "-"`` and ``rawgrade is None``
    and flagged with ``is_graded=False``.
    """
    params: dict[str, Any] = {}
    if userid is not None:
        params["userid"] = int(userid)
    res = client.call("gradereport_overview_get_course_grades", params)
    grades = list(res.get("grades", [])) if isinstance(res, dict) else []

    out: list[dict[str, Any]] = []
    for entry in grades:
        if not isinstance(entry, dict):
            continue
        raw_grade_str = entry.get("grade")
        decoded_grade = _unescape(raw_grade_str)
        rawgrade = _to_float(entry.get("rawgrade"))
        is_graded = rawgrade is not None or not _is_empty_grade(decoded_grade)
        out.append(
            {
                "courseid": int(entry["courseid"]) if entry.get("courseid") is not None else None,
                "grade": raw_grade_str,
                "grade_decoded": decoded_grade,
                "rawgrade": rawgrade,
                "rank": entry.get("rank"),
                "is_graded": is_graded,
                "raw": entry,
            }
        )
    return out


def get_course_grade_items(
    client: MoodleClient,
    course_id: int,
    *,
    userid: int | None = None,
    include_hidden: bool = True,
    include_categories: bool = False,
) -> list[dict[str, Any]]:
    """Fetch normalized grade items for a course via ``gradereport_user_get_grade_items``.

    When ``userid`` is omitted, automatically resolves it via
    ``client.get_site_info()["userid"]`` because student roles fail with
    ``nopermissions`` unless ``userid`` is passed explicitly.
    """
    resolved_userid = (
        int(userid) if userid is not None else int(client.get_site_info()["userid"])
    )
    res = client.call(
        "gradereport_user_get_grade_items",
        {"courseid": int(course_id), "userid": resolved_userid},
    )
    usergrades = list(res.get("usergrades", [])) if isinstance(res, dict) else []
    raw_items: list[dict[str, Any]] = (
        list(usergrades[0].get("gradeitems") or []) if usergrades else []
    )

    items: list[dict[str, Any]] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue
        item = normalize_grade_item(raw_item)
        if not include_categories and item.itemtype == "category":
            continue
        if not include_hidden and item.gradeishidden:
            continue
        items.append(asdict(item))
    return items
