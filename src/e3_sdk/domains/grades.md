# `grades.py`

Read-only course overview grades and per-course grade item retrieval and normalization.

## Upstream Origin

- **EM3 file**: `src/features/course/GradesTab.tsx`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Public API

- `GradeItem` — dataclass preserving `id`, `itemname`, `itemtype`, `itemmodule`, `cmid`, `graderaw`, `gradeformatted`, `grademin`, `grademax`, `rangeformatted`, `percentageformatted`, `feedback`, `weightformatted`, `gradeishidden`, `gradehiddenbydate`, `gradeislocked`, `gradedategraded`, `is_released`, and `raw`.
- `normalize_grade_item(raw_item) -> GradeItem` — decodes HTML entities in formatted grade/range/percentage/weight strings and flags `is_released`.
- `get_overview_grades(client, *, userid=None) -> list[dict]` — calls `gradereport_overview_get_course_grades` and flags ungraded courses with `is_graded=False`.
- `get_course_grade_items(client, course_id, *, userid=None, include_hidden=True, include_categories=False) -> list[dict]` — calls `gradereport_user_get_grade_items`, automatically resolving `userid` via `client.get_site_info()["userid"]` when omitted.

## Key Differences from EM3

- Extracts pure headless API and normalization logic out of the React `GradesTab` component.
- Adds `get_overview_grades` for single-call multi-course overview fetching.
- Preserves teacher-side visibility metadata (`gradeishidden`, `gradehiddenbydate`, `gradeislocked`) and returns hidden items by default (`include_hidden=True`).
- Decodes HTML entities with stdlib `html.unescape` instead of `DOMParser`.

## Moodle 4.5 / NYCU E3 Edge Cases

- For student roles, `gradereport_user_get_grade_items` fails with `nopermissions` unless `userid` is passed explicitly; `get_course_grade_items` always resolves `userid` from `client.get_site_info()` when omitted.
- For teacher roles, items include `gradeishidden`, `gradehiddenbydate`, and `gradeislocked` flags.
- `gradereport_overview_get_course_grades` represents ungraded courses as `grade: "-"` and `rawgrade: null`; `is_graded` normalizes this check.
- Calculated grade items on E3 can report wide synthetic ranges such as `-10000–10000`.
- `gradereport_user_get_grades_table` returns HTML cells only and is intentionally avoided in favor of structured `grade_items`.
