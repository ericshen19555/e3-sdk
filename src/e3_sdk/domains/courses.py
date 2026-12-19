# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
#   Source: src/features/courses/parse.ts
#   Commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
#   Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
#
# Modifications: Ported TypeScript course/semester parser to Python dataclasses,
# added NYCU shortname, ICT, and test-zone detection, base64 courseimage
# stripping, category whitespace trimming, archive path construction, and
# read-only MoodleClient helpers.

"""Course listing, semester/title parsing, and archive-path helpers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import re
import time
from typing import Any

from e3_sdk.core.client import MoodleClient
from e3_sdk.core.files import sanitize_filename

_NYCU_SHORTNAME_RE = re.compile(r"^(\d{3})([12X])\.(\d{6})$", re.IGNORECASE)
_NYCU_FULLNAME_RE = re.compile(r"^(\d{3}[12X])\.([0-9A-Z]+)\.(.*)$", re.IGNORECASE)
_CCU_SHORTNAME_RE = re.compile(r"^(\d{3})_([12])_([0-9A-Z]+)_\d+$", re.IGNORECASE)
_SEMESTER_CODE_RE = re.compile(r"^(\d{3})([12X])$", re.IGNORECASE)
_ICT_SHORTNAME_RE = re.compile(r"^ICT\.", re.IGNORECASE)
_TEST_ZONE_SHORTNAME_RE = re.compile(r"^ICT\.0112(?:-\d+)?$", re.IGNORECASE)
_MICRO_PREFIX_RE = re.compile(r"^ICT微學分課程[_＿\s]*")
_ONLINE_RE = re.compile(r"線上|online|培訓|新生", re.IGNORECASE)
_BILINGUAL_RE = re.compile(
    r"^(.*[\u3400-\u9fff\uff00-\uffef][)）\]】」]*)\s+([A-Za-z].*)$",
    re.DOTALL,
)
_CATEGORY_TERM_RE = re.compile(r"(\d{3})\s*(上學期|下學期|暑期)")

_CATEGORY_TERM_MAP = {
    "上學期": "1",
    "下學期": "2",
    "暑期": "X",
}

TEST_ZONE_CATEGORY = "測試區"


@dataclass(frozen=True)
class Semester:
    """Academic semester parsed from a Moodle course code."""

    code: str
    year: int
    term: int  # 1 = fall/first, 2 = spring/second, 3 = summer (X)

    @property
    def rank(self) -> float:
        """Sortable rank so newer terms compare greater: 1151 > 114X > 1142 > 1141."""
        return self.year * 10 + (2.5 if self.term == 3 else self.term)


@dataclass
class ParsedCourse:
    """Normalized course metadata suitable for display and archiving."""

    id: int
    shortname: str
    fullname: str
    term: str | None
    code: str | None
    title_zh: str
    title_en: str | None
    display_title: str
    category: str
    is_test_zone: bool
    is_ict: bool
    archive_path: str
    raw: dict[str, Any] = field(default_factory=dict)
    kind: str = "other"  # "semester" | "micro" | "online" | "other"


def parse_semester(code: str) -> Semester | None:
    """Parse a term code like ``1151`` or ``114X`` into a :class:`Semester`."""
    match = _SEMESTER_CODE_RE.match(code.strip())
    if not match:
        return None
    year = int(match.group(1))
    suffix = match.group(2).upper()
    term = 3 if suffix == "X" else int(suffix)
    return Semester(code=f"{match.group(1)}{suffix}", year=year, term=term)


def semester_rank(semester: Semester | str) -> float:
    """Return numeric sort key for a :class:`Semester` or term code string."""
    if isinstance(semester, Semester):
        return semester.rank
    parsed = parse_semester(semester)
    return parsed.rank if parsed else -1.0


def split_bilingual(title: str) -> tuple[str, str | None]:
    """Split bilingual titles like ``微積分甲(一) Calculus A (I)`` into ``(zh, en)``."""
    cleaned = title.strip()
    match = _BILINGUAL_RE.match(cleaned)
    if not match:
        return cleaned, None
    return match.group(1).strip(), match.group(2).strip()


def _extract_category(raw_course: dict[str, Any]) -> str:
    """Return trimmed category string from ``categoryname`` or ``coursecategory``."""
    for key in ("categoryname", "coursecategory"):
        value = raw_course.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _term_from_category(category: str) -> str | None:
    """Fallback term extractor for NYCU root categories (e.g. ``115上學期``)."""
    match = _CATEGORY_TERM_RE.search(category)
    if not match:
        return None
    suffix = _CATEGORY_TERM_MAP.get(match.group(2))
    return f"{match.group(1)}{suffix}" if suffix else None


def is_test_zone_course(raw_course: dict[str, Any]) -> bool:
    """Return True if a course is a personal test-zone course (e.g. ``ICT.0112-NN``)."""
    shortname = str(raw_course.get("shortname") or "").strip()
    category = _extract_category(raw_course)
    if _TEST_ZONE_SHORTNAME_RE.match(shortname):
        return True
    if category == TEST_ZONE_CATEGORY:
        return True
    return False


def is_ict_course(raw_course: dict[str, Any]) -> bool:
    """Return True if a course belongs to NYCU ICT micro-credit or ICT namespace."""
    shortname = str(raw_course.get("shortname") or "").strip()
    fullname = str(raw_course.get("fullname") or "").strip()
    return bool(_ICT_SHORTNAME_RE.match(shortname) or "ICT微學分課程" in fullname)


def strip_course_images(courses: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip bloated base64/data-URI ``courseimage`` values and trim category spaces.

    HTTP(S) ``courseimage`` URLs (such as those returned by
    ``core_course_get_courses_by_field``) are preserved. Input dicts are not
    mutated.
    """
    cleaned: list[dict[str, Any]] = []
    for course in courses:
        copy = dict(course)
        image = copy.get("courseimage")
        if isinstance(image, str) and image.lstrip().lower().startswith("data:"):
            copy.pop("courseimage", None)
        for key in ("categoryname", "coursecategory"):
            if isinstance(copy.get(key), str):
                copy[key] = copy[key].strip()
        cleaned.append(copy)
    return cleaned


def _trim_categories(courses: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return shallow copies with ``categoryname``/``coursecategory`` trimmed."""
    out: list[dict[str, Any]] = []
    for course in courses:
        copy = dict(course)
        for key in ("categoryname", "coursecategory"):
            if isinstance(copy.get(key), str):
                copy[key] = copy[key].strip()
        out.append(copy)
    return out


def build_course_archive_path(parsed_course: ParsedCourse) -> str:
    """Build a sanitized hierarchical archive path such as ``1151/515505_演算法概論``."""
    if parsed_course.term:
        bucket = sanitize_filename(parsed_course.term)
    elif parsed_course.is_ict:
        bucket = "ICT"
    else:
        bucket = "other"

    title_base = (
        parsed_course.title_zh
        or parsed_course.display_title
        or parsed_course.fullname
        or str(parsed_course.id)
    )
    title_part = sanitize_filename(title_base)

    if parsed_course.code:
        leaf = sanitize_filename(f"{parsed_course.code}_{title_part}")
    elif parsed_course.shortname:
        short_part = sanitize_filename(parsed_course.shortname)
        if short_part and short_part != title_part:
            leaf = sanitize_filename(f"{short_part}_{title_part}")
        else:
            leaf = title_part
    else:
        leaf = title_part

    return f"{bucket}/{leaf}"


def parse_course(raw_course: dict[str, Any]) -> ParsedCourse:
    """Parse a raw Moodle course dict into a normalized :class:`ParsedCourse`."""
    course_id = int(raw_course.get("id", 0))
    shortname = str(raw_course.get("shortname") or "").strip()
    fullname = str(raw_course.get("fullname") or "").strip()
    category = _extract_category(raw_course)
    test_zone = is_test_zone_course(raw_course)
    ict = is_ict_course(raw_course)

    term: str | None = None
    code: str | None = None
    title_source = fullname
    kind = "other"

    nycu_full = _NYCU_FULLNAME_RE.match(fullname)
    nycu_short = _NYCU_SHORTNAME_RE.match(shortname)
    ccu_short = _CCU_SHORTNAME_RE.match(shortname)

    if nycu_full:
        sem = parse_semester(nycu_full.group(1))
        term = sem.code if sem else nycu_full.group(1).upper()
        code = nycu_full.group(2)
        title_source = nycu_full.group(3)
        kind = "semester"
    elif nycu_short:
        sem = parse_semester(f"{nycu_short.group(1)}{nycu_short.group(2)}")
        term = sem.code if sem else f"{nycu_short.group(1)}{nycu_short.group(2).upper()}"
        code = nycu_short.group(3)
        title_source = fullname
        kind = "semester"
    elif ccu_short:
        sem = parse_semester(f"{ccu_short.group(1)}{ccu_short.group(2)}")
        term = sem.code if sem else f"{ccu_short.group(1)}{ccu_short.group(2)}"
        code = ccu_short.group(3)
        title_source = fullname
        kind = "semester"
    else:
        if "微學分" in fullname:
            kind = "micro"
            title_source = _MICRO_PREFIX_RE.sub("", fullname)
        elif _ONLINE_RE.search(fullname):
            kind = "online"
        if not test_zone:
            fallback_term = _term_from_category(category)
            if fallback_term:
                term = fallback_term

    title_zh, title_en = split_bilingual(title_source)
    display_title = title_zh or title_en or fullname or shortname or str(course_id)

    parsed = ParsedCourse(
        id=course_id,
        shortname=shortname,
        fullname=fullname,
        term=term,
        code=code,
        title_zh=title_zh,
        title_en=title_en,
        display_title=display_title,
        category=category,
        is_test_zone=test_zone,
        is_ict=ict,
        archive_path="",
        raw=raw_course,
        kind=kind,
    )
    parsed.archive_path = build_course_archive_path(parsed)
    return parsed


def list_semesters(courses: Sequence[ParsedCourse | dict[str, Any]]) -> list[Semester]:
    """Return unique semesters present in ``courses``, newest first."""
    seen: dict[str, Semester] = {}
    for item in courses:
        parsed = item if isinstance(item, ParsedCourse) else parse_course(item)
        if not parsed.term:
            continue
        sem = parse_semester(parsed.term)
        if sem and sem.code not in seen:
            seen[sem.code] = sem
    return sorted(seen.values(), key=lambda s: s.rank, reverse=True)


def get_current_term(
    courses: Sequence[dict[str, Any] | ParsedCourse],
    *,
    now: float | None = None,
) -> str | None:
    """Determine the current term code from enrolled/in-progress courses.

    Handles overlapping terms and perpetual courses (e.g. ``GEEOC2022``,
    ``CTLD_TA`` with ``enddate=0`` or no term code) by selecting the highest
    term code among started, non-test-zone semester courses.
    """
    current_ts = time.time() if now is None else now
    parsed_list = [
        item if isinstance(item, ParsedCourse) else parse_course(item)
        for item in courses
    ]
    candidates = [c for c in parsed_list if not c.is_test_zone and c.term]

    def _highest_term(items: Sequence[ParsedCourse]) -> str | None:
        best: Semester | None = None
        for course in items:
            sem = parse_semester(course.term or "")
            if sem and (best is None or sem.rank > best.rank):
                best = sem
        return best.code if best else None

    started_active = [
        c
        for c in candidates
        if (not c.raw.get("startdate") or c.raw["startdate"] <= current_ts)
        and (not c.raw.get("enddate") or c.raw["enddate"] >= current_ts)
    ]
    if started_active:
        result = _highest_term(started_active)
        if result:
            return result

    started = [
        c
        for c in candidates
        if not c.raw.get("startdate") or c.raw["startdate"] <= current_ts
    ]
    return _highest_term(started) or _highest_term(candidates)


def get_enrolled_courses(
    client: MoodleClient,
    *,
    userid: int | None = None,
    include_test_zone: bool = False,
    strip_images: bool = True,
    classification: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch enrolled courses for the authenticated (or given) user.

    When ``classification`` is supplied (e.g. ``"inprogress"``, ``"past"``,
    ``"future"``, ``"all"``), calls
    ``core_course_get_enrolled_courses_by_timeline_classification``. Otherwise
    calls ``core_enrol_get_users_courses``.
    """
    if classification is not None:
        res = client.call(
            "core_course_get_enrolled_courses_by_timeline_classification",
            {"classification": classification},
        )
        courses: list[dict[str, Any]] = list(res.get("courses", [])) if isinstance(res, dict) else []
    else:
        resolved_userid = (
            userid if userid is not None else int(client.get_site_info()["userid"])
        )
        res = client.call("core_enrol_get_users_courses", {"userid": resolved_userid})
        courses = list(res) if isinstance(res, list) else []

    courses = strip_course_images(courses) if strip_images else _trim_categories(courses)
    if not include_test_zone:
        courses = [c for c in courses if not is_test_zone_course(c)]
    return courses


def get_courses_by_ids(
    client: MoodleClient,
    course_ids: Sequence[int],
) -> list[dict[str, Any]]:
    """Fetch course details for specific IDs via ``core_course_get_courses_by_field``."""
    unique_ids = sorted({int(cid) for cid in course_ids})
    if not unique_ids:
        return []
    res = client.call(
        "core_course_get_courses_by_field",
        {"field": "ids", "value": ",".join(str(cid) for cid in unique_ids)},
    )
    courses: list[dict[str, Any]] = list(res.get("courses", [])) if isinstance(res, dict) else []
    return _trim_categories(courses)


def get_user_course_roles(
    client: MoodleClient,
    course_id: int,
    userid: int | None = None,
) -> list[str]:
    """Return ``roles[].shortname`` for a user in a course.

    Uses ``core_user_get_course_user_profiles`` and reads ``shortname`` rather
    than ``name`` because E3 populates ``roles[].name`` with raw ``{mlang}``
    markup.
    """
    resolved_userid = (
        userid if userid is not None else int(client.get_site_info()["userid"])
    )
    res = client.call(
        "core_user_get_course_user_profiles",
        {"userlist": [{"userid": resolved_userid, "courseid": int(course_id)}]},
    )
    if not isinstance(res, list) or not res:
        return []
    roles = res[0].get("roles") or []
    return [str(r["shortname"]) for r in roles if r.get("shortname")]
