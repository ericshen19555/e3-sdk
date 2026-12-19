# Copyright (c) 2026 e3-sdk Contributors
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
# Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
# Licensed under the Apache License, Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0)
# Upstream commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
# Upstream source(s):
#   - src/features/timetable/periods.ts
#   - src/features/timetable/syllabus.ts
#   - worker/nycu.ts
# Modifications:
#   - Ported NYCU and CCU period tables, schedule code parsers/formatters, and
#     syllabus key utilities to pure Python dataclasses and functions.
#   - Added fetch_nycu_syllabus using requests against NYCU's public read-only
#     getCrsOutlineBase endpoint (no credentials or E3 cookies sent).

"""Timetable period tables, schedule code parsers, and NYCU public syllabus client."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import Any, Iterable

import requests

from e3_sdk.core.sites import find_site_by_url

DAY_CODES: tuple[str, ...] = ("M", "T", "W", "R", "F", "S", "U")
DAY_LABELS: tuple[str, ...] = ("一", "二", "三", "四", "五", "六", "日")

NYCU_KEY_RE: re.Pattern[str] = re.compile(r"^\d{3}-[12X]-\w+$")
NYCU_MAX_KEYS: int = 40
NYCU_OUTLINE_URL: str = "https://timetable.nycu.edu.tw/?r=main/getCrsOutlineBase"

_NYCU_CAMPUS_SUFFIX_RE = re.compile(r"\[[^\]]*\]")
_CHUNK_SPLIT_RE = re.compile(r"[,，\s]+")
_CCU_GROUP_RE = re.compile(r"(?:週|星期)?([一二三四五六日])\s*([0-9A-J,，、\s]*)")
_CCU_TOKEN_SPLIT_RE = re.compile(r"[,，、\s]+")
_CCU_LETTERS_RE = re.compile(r"^[A-J]+$")
_TERM_RE = re.compile(r"^(\d{3})-([123Xx])$")


@dataclass(frozen=True, slots=True)
class Period:
    """One class period definition with HH:MM start and end times."""

    code: str
    start: str
    end: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Slot:
    """A single scheduled slot: Monday-based day index (0-6) and period code."""

    day: int
    period: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class SchoolPeriods:
    """Period table and display configuration for one school."""

    key: str
    periods: tuple[Period, ...]
    rows: tuple[str, ...]
    core: tuple[str, ...]
    example: str
    from_moodle: bool = False
    from_syllabus: bool = False
    sections: tuple[tuple[str, tuple[str, ...]], ...] = ()


def _minutes(hm: str) -> int:
    hour, minute = hm.split(":")
    return int(hour) * 60 + int(minute)


def _hm(total: int) -> str:
    h, m = divmod(total, 60)
    return f"{h:02d}:{m:02d}"


# NYCU: M56R7-style codes (days M T W R F S U, periods y z 1-4 n 5-9 a-d).
NYCU_PERIODS: tuple[Period, ...] = (
    Period("y", "06:00", "06:50"),
    Period("z", "07:00", "07:50"),
    Period("1", "08:00", "08:50"),
    Period("2", "09:00", "09:50"),
    Period("3", "10:10", "11:00"),
    Period("4", "11:10", "12:00"),
    Period("n", "12:20", "13:10"),
    Period("5", "13:20", "14:10"),
    Period("6", "14:20", "15:10"),
    Period("7", "15:30", "16:20"),
    Period("8", "16:30", "17:20"),
    Period("9", "17:30", "18:20"),
    Period("a", "18:30", "19:20"),
    Period("b", "19:30", "20:20"),
    Period("c", "20:30", "21:20"),
    Period("d", "21:30", "22:20"),
)
_NYCU_PERIOD_MAP: dict[str, Period] = {p.code: p for p in NYCU_PERIODS}

# CCU runs two overlapping axes: hourly 1-15 (07:10-08:00 ...) and 75-minute A-J.
CCU_PERIODS: tuple[Period, ...] = (
    *(Period(str(i + 1), _hm(430 + 60 * i), _hm(480 + 60 * i)) for i in range(15)),
    *(
        Period(code, _hm(435 + 90 * i), _hm(510 + 90 * i))
        for i, code in enumerate("ABCDEFGHIJ")
    ),
)
_CCU_PERIOD_MAP: dict[str, Period] = {p.code: p for p in CCU_PERIODS}

NYCU_SCHOOL_PERIODS = SchoolPeriods(
    key="nycu",
    periods=NYCU_PERIODS,
    rows=tuple(p.code for p in NYCU_PERIODS),
    core=tuple(p.code for p in NYCU_PERIODS if p.code not in {"y", "z", "c", "d"}),
    example="T34",
    from_syllabus=True,
)

CCU_SCHOOL_PERIODS = SchoolPeriods(
    key="ccu",
    periods=CCU_PERIODS,
    rows=tuple(p.code for p in CCU_PERIODS if p.code.isdigit()),
    core=tuple(str(n) for n in range(2, 13)),
    example="週二 E,F",
    from_moodle=True,
    sections=tuple(
        (label, tuple(str(i * 3 + n) for n in (1, 2, 3)))
        for i, label in enumerate(("Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ"))
    ),
)

SCHOOL_PERIODS: dict[str, SchoolPeriods] = {
    "nycu": NYCU_SCHOOL_PERIODS,
    "ccu": CCU_SCHOOL_PERIODS,
}


def get_school_periods(school_or_url: str) -> SchoolPeriods | None:
    """Resolve a school key (``nycu``/``ccu``) or Moodle base URL to period config."""
    key = (school_or_url or "").strip().lower()
    if key in SCHOOL_PERIODS:
        return SCHOOL_PERIODS[key]
    if "e3p.nycu.edu.tw" in key or "e3.nycu.edu.tw" in key:
        return NYCU_SCHOOL_PERIODS
    if "ecourse2.ccu.edu.tw" in key:
        return CCU_SCHOOL_PERIODS
    preset = find_site_by_url(school_or_url)
    if preset is not None:
        preset_key = str(getattr(preset, "id", "") or getattr(preset, "key", "")).lower()
        if preset_key in SCHOOL_PERIODS:
            return SCHOOL_PERIODS[preset_key]
        mail_plugin = getattr(preset, "mail_plugin", None)
        if mail_plugin == "dcpcmail":
            return NYCU_SCHOOL_PERIODS
        if mail_plugin in ("mail", "local_mail"):
            return CCU_SCHOOL_PERIODS
    return None


def _group_by_day(
    slots: Iterable[Slot], period_map: dict[str, Period]
) -> list[tuple[int, list[str]]]:
    def _start(code: str) -> int:
        p = period_map.get(code)
        return _minutes(p.start) if p else 99 * 60

    by_day: dict[int, list[str]] = {}
    for slot in slots:
        by_day.setdefault(slot.day, []).append(slot.period)
    return [
        (day, sorted(codes, key=_start))
        for day, codes in sorted(by_day.items(), key=lambda item: item[0])
    ]


def parse_nycu_schedule(text: str) -> dict[str, Any]:
    """Parse NYCU schedule codes like ``M56R7``, ``T34-EC115,R2-EC115``, or ``R34-EC114[GF]``."""
    slots: list[Slot] = []
    room: str | None = None
    for chunk in _CHUNK_SPLIT_RE.split((text or "").upper()):
        if not chunk:
            continue
        if "-" in chunk:
            times, raw_place = chunk.split("-", 1)
            place = _NYCU_CAMPUS_SUFFIX_RE.sub("", raw_place)
            if place and room is None:
                room = place
        else:
            times = chunk
        day = -1
        for ch in times:
            if ch in DAY_CODES:
                day = DAY_CODES.index(ch)
                continue
            code = ch.lower()
            if day >= 0 and code in _NYCU_PERIOD_MAP:
                slots.append(Slot(day=day, period=code))
    return {"slots": slots, "room": room}


def format_nycu_slots(slots: Iterable[Slot]) -> str:
    """Format slots into NYCU compact notation (e.g. ``T34R2``)."""
    return "".join(
        f"{DAY_CODES[day]}{''.join(codes)}"
        for day, codes in _group_by_day(slots, _NYCU_PERIOD_MAP)
        if 0 <= day < len(DAY_CODES)
    )


def parse_ccu_schedule(text: str) -> dict[str, Any]:
    """Parse CCU schedule strings like ``週二 E,F``, ``二EF``, or ``星期一 8,9``."""
    slots: list[Slot] = []
    for match in _CCU_GROUP_RE.finditer((text or "").upper()):
        day_label, raw_codes = match.group(1), match.group(2)
        day = DAY_LABELS.index(day_label)
        for token in _CCU_TOKEN_SPLIT_RE.split(raw_codes):
            if not token:
                continue
            if token in _CCU_PERIOD_MAP:
                parts: Iterable[str] = (token,)
            elif _CCU_LETTERS_RE.fullmatch(token):
                parts = token
            else:
                parts = ()
            for period in parts:
                slots.append(Slot(day=day, period=period))
    return {"slots": slots, "room": None}


def format_ccu_slots(slots: Iterable[Slot]) -> str:
    """Format slots into CCU notation (e.g. ``週二 E,F``)."""
    return " ".join(
        f"週{DAY_LABELS[day]} {','.join(codes)}"
        for day, codes in _group_by_day(slots, _CCU_PERIOD_MAP)
        if 0 <= day < len(DAY_LABELS)
    )


def parse_schedule_code(text: str, school_or_url: str = "nycu") -> dict[str, Any]:
    """Parse a schedule string for the given school key or Moodle base URL."""
    cfg = get_school_periods(school_or_url)
    if cfg is None:
        return {"slots": [], "room": None}
    if cfg.key == "ccu":
        return parse_ccu_schedule(text)
    return parse_nycu_schedule(text)


def format_slots(slots: Iterable[Slot], school_or_url: str = "nycu") -> str:
    """Format slots for the given school key or Moodle base URL."""
    cfg = get_school_periods(school_or_url)
    if cfg is None:
        return ""
    if cfg.key == "ccu":
        return format_ccu_slots(slots)
    return format_nycu_slots(slots)


def period_by_code(code: str, school_or_url: str = "nycu") -> Period | None:
    """Look up a ``Period`` by code for the specified school."""
    cfg = get_school_periods(school_or_url)
    if cfg is None:
        return None
    lookup = _CCU_PERIOD_MAP if cfg.key == "ccu" else _NYCU_PERIOD_MAP
    return lookup.get(code)


def period_start_minutes(code: str, school_or_url: str = "nycu") -> int:
    """Return period start time in minutes since midnight."""
    period = period_by_code(code, school_or_url)
    if period is None:
        raise KeyError(f"Unknown period code {code!r} for {school_or_url!r}")
    return _minutes(period.start)


def period_end_minutes(code: str, school_or_url: str = "nycu") -> int:
    """Return period end time in minutes since midnight."""
    period = period_by_code(code, school_or_url)
    if period is None:
        raise KeyError(f"Unknown period code {code!r} for {school_or_url!r}")
    return _minutes(period.end)


def periods_overlap(
    period: str, row: str, school_or_url: str = "nycu"
) -> bool:
    """Return True if two period codes overlap in wall-clock time."""
    return (
        period_start_minutes(period, school_or_url)
        < period_end_minutes(row, school_or_url)
        and period_start_minutes(row, school_or_url)
        < period_end_minutes(period, school_or_url)
    )


def slot_blocks(
    slots: Iterable[Slot], school_or_url: str = "nycu"
) -> list[dict[str, Any]]:
    """Merge back-to-back periods (gap <= 20 min) into ``{day, from, to}`` blocks."""
    valid = [
        s for s in slots if period_by_code(s.period, school_or_url) is not None
    ]
    valid.sort(
        key=lambda s: (s.day, period_start_minutes(s.period, school_or_url))
    )
    blocks: list[dict[str, Any]] = []
    for slot in valid:
        if blocks:
            last = blocks[-1]
            gap = period_start_minutes(slot.period, school_or_url) - period_end_minutes(
                last["to"], school_or_url
            )
            if last["day"] == slot.day and gap <= 20:
                if period_end_minutes(slot.period, school_or_url) > period_end_minutes(
                    last["to"], school_or_url
                ):
                    last["to"] = slot.period
                continue
        blocks.append({"day": slot.day, "from": slot.period, "to": slot.period})
    return blocks


# ---------------------------------------------------------------------------
# NYCU syllabus key utilities & public API client (syllabus.ts / worker/nycu.ts)


def nycu_term_code(term: int | str) -> str:
    """Convert term ``1``, ``2``, ``3``, or ``'X'`` into NYCU syllabus code."""
    s = str(term).strip().upper()
    if s in ("3", "X"):
        return "X"
    if s in ("1", "2"):
        return s
    raise ValueError(f"Invalid NYCU term {term!r}; expected 1, 2, 3, or 'X'")


def build_nycu_key(year: int | str, term: int | str, course_code: str) -> str:
    """Build a syllabus key like ``'115-1-515516'``."""
    return f"{year}-{nycu_term_code(term)}-{str(course_code).strip()}"


def validate_nycu_key(key: str) -> bool:
    """Return True if ``key`` matches ``NNN-(1|2|X)-CODE``."""
    return bool(NYCU_KEY_RE.fullmatch(key or ""))


def parse_nycu_keys(param: str | None) -> list[str]:
    """Split, deduplicate, and validate a comma-separated NYCU course key list."""
    seen: dict[str, None] = {}
    for token in (param or "").split(","):
        cleaned = token.strip()
        if cleaned:
            seen[cleaned] = None
    keys = list(seen)
    if len(keys) > NYCU_MAX_KEYS:
        raise ValueError(f"At most {NYCU_MAX_KEYS} courses per request")
    for key in keys:
        if not validate_nycu_key(key):
            raise ValueError(f"Invalid NYCU course key: {key!r}")
    return keys


def read_cos_time(data: Any) -> str:
    """Extract trimmed ``cos_time`` from NYCU syllabus JSON (unknown courses return ``false``)."""
    if isinstance(data, dict) and isinstance(data.get("cos_time"), str):
        return data["cos_time"].strip()
    return ""


def entries_from_syllabus(
    keys_to_course_id: dict[str, int],
    times: dict[str, str | None],
    school_or_url: str = "nycu",
) -> dict[int, dict[str, Any]]:
    """Map ``{syllabus_key: cos_time}`` into timetable entries keyed by Moodle course id."""
    entries: dict[int, dict[str, Any]] = {}
    for key, course_id in keys_to_course_id.items():
        code = times.get(key)
        if not code:
            continue
        parsed = parse_schedule_code(code, school_or_url)
        if parsed["slots"]:
            entry: dict[str, Any] = {"slots": parsed["slots"]}
            if parsed.get("room"):
                entry["room"] = parsed["room"]
            entries[int(course_id)] = entry
    return entries


def _split_term_and_code(course_code: str, term: str | tuple[int | str, int | str]) -> tuple[str, str, str]:
    if isinstance(term, tuple) and len(term) == 2:
        acy = str(term[0]).strip()
        sem = nycu_term_code(term[1])
    else:
        term_str = str(term).strip()
        m = _TERM_RE.fullmatch(term_str)
        if not m:
            raise ValueError(
                f"Invalid NYCU term {term!r}; expected format like '115-1', '114-2', '114-X', or (year, term)."
            )
        acy = m.group(1)
        sem = nycu_term_code(m.group(2))
    cos_id = str(course_code).strip()
    key = f"{acy}-{sem}-{cos_id}"
    if not validate_nycu_key(key):
        raise ValueError(f"Invalid NYCU syllabus key: {key!r}")
    return acy, sem, cos_id


def fetch_nycu_syllabus(
    course_code: str,
    term: str | tuple[int | str, int | str],
    *,
    timeout: float = 15.0,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Fetch course schedule/outline metadata from NYCU's public syllabus endpoint.

    This is a read-only public endpoint (``timetable.nycu.edu.tw``) that expects
    form-encoded ``POST`` parameters ``acy``, ``sem``, and ``cos_id``. No Moodle
    tokens or cookies are sent.
    """
    acy, sem, cos_id = _split_term_and_code(course_code, term)
    key = f"{acy}-{sem}-{cos_id}"
    requester = session if session is not None else requests
    response = requester.post(
        NYCU_OUTLINE_URL,
        data={"acy": acy, "sem": sem, "cos_id": cos_id},
        timeout=timeout,
    )
    response.raise_for_status()
    raw = response.json()
    cos_time = read_cos_time(raw)
    parsed = parse_nycu_schedule(cos_time) if cos_time else {"slots": [], "room": None}
    return {
        "key": key,
        "acy": acy,
        "sem": sem,
        "cos_id": cos_id,
        "cos_time": cos_time,
        "slots": [s.to_dict() for s in parsed["slots"]],
        "room": parsed["room"],
        "raw": raw,
    }
