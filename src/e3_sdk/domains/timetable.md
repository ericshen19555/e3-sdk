# `e3_sdk.domains.timetable`

## Purpose

Period tables, schedule code parsers/formatters for NYCU and CCU, syllabus key utilities, and a read-only client for NYCU's public syllabus API.

## Upstream Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:

- `src/features/timetable/periods.ts`
- `src/features/timetable/syllabus.ts`
- `worker/nycu.ts`

## Public API

### Constants & Dataclasses

- `DAY_CODES`, `DAY_LABELS`
- `NYCU_PERIODS` (16 periods: `y`, `z`, `1`–`4`, `n`, `5`–`9`, `a`–`d`)
- `CCU_PERIODS` (25 periods: hourly `1`–`15` + 75-minute `A`–`J`)
- `NYCU_SCHOOL_PERIODS`, `CCU_SCHOOL_PERIODS`, `SCHOOL_PERIODS`
- `NYCU_KEY_RE`, `NYCU_MAX_KEYS`, `NYCU_OUTLINE_URL`
- `Period(code, start, end)`, `Slot(day, period)`, `SchoolPeriods(...)`

### Schedule Parsers & Helpers

- `get_school_periods(school_or_url) -> SchoolPeriods | None`
- `parse_nycu_schedule(text) -> {"slots": list[Slot], "room": str | None}`
- `format_nycu_slots(slots) -> str`
- `parse_ccu_schedule(text) -> {"slots": list[Slot], "room": None}`
- `format_ccu_slots(slots) -> str`
- `parse_schedule_code(text, school_or_url="nycu") -> dict`
- `format_slots(slots, school_or_url="nycu") -> str`
- `period_by_code`, `period_start_minutes`, `period_end_minutes`, `periods_overlap`
- `slot_blocks(slots, school_or_url="nycu") -> list[dict]` (merges consecutive periods with break ≤ 20 min)

### NYCU Syllabus Utilities & Client

- `nycu_term_code(term) -> str` (`1`, `2`, `3`/`X` → `"X"`)
- `build_nycu_key(year, term, course_code) -> str`
- `validate_nycu_key(key) -> bool`
- `parse_nycu_keys(param) -> list[str]`
- `read_cos_time(data) -> str`
- `entries_from_syllabus(keys_to_course_id, times, school_or_url="nycu") -> dict[int, dict]`
- `fetch_nycu_syllabus(course_code, term, *, timeout=15.0, session=None) -> dict`

## Key Differences from EM3

- Replaces Cloudflare Worker D1 cache and batch HTTP route with a direct, stateless `requests` call (no server cache, no secrets).
- Accepts an injectable `requests.Session` for unit testing with stubbed transports.
- Explicitly passes `school_or_url` instead of reading global browser session state.

## Quirks & Edge Cases

- **Duplicate CORS headers**: NYCU's syllabus API sends `Access-Control-Allow-Origin` twice, which blocks browser `fetch()` calls but does not affect Python `requests`.
- **Read-only POST**: `timetable.nycu.edu.tw/?r=main/getCrsOutlineBase` is a public read-only endpoint that requires form-encoded `POST` parameters (`acy`, `sem`, `cos_id`).
- **Unknown course payload**: When a course key is unknown, NYCU returns JSON `false` instead of an object; `read_cos_time` returns `""` in that case.
- **Campus suffixes**: NYCU syllabus strings often append campus tags such as `R34-EC114[GF]`; `parse_nycu_schedule` strips bracketed suffixes from `room`.
- **CCU overlapping axes**: CCU mixes hourly periods (`1`–`15`) and 75-minute lettered periods (`A`–`J`). Compact letters like `EF` split into `E` and `F`, while multi-digit tokens like `12` stay intact.
