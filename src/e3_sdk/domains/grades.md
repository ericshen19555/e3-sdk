# `e3_sdk.domains.grades`

Read-only course overview grades and per-course grade item retrieval and normalization.

## Upstream EM3 Origin

- **EM3 file**: `src/features/course/GradesTab.tsx`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Design Decisions & Trade-offs

- **Headless extraction**: Separates pure API fetching and normalization out of EM3's React `GradesTab` component, decoding HTML entities with stdlib `html.unescape` instead of `DOMParser`.
- **Visibility metadata preserved**: Retains teacher-side `gradeishidden`, `gradehiddenbydate`, and `gradeislocked` flags and returns hidden items by default (`include_hidden=True`).
- **Structured data over HTML tables**: Avoids `gradereport_user_get_grades_table` (which returns HTML cells only) in favor of structured `grade_items`.
- **Finite numeric coercion**: `_to_float` rejects non-finite floats (`NaN`, `inf`, `-inf`) via `math.isfinite`, normalizing them to `None` so `is_released` and `is_graded` are not triggered by invalid numeric strings.

## Moodle 4.5 / NYCU E3 Quirks

- For student roles, `gradereport_user_get_grade_items` fails with `nopermissions` unless `userid` is passed explicitly; `get_course_grade_items` resolves `userid` from `client.get_site_info()` when omitted.
- `gradereport_overview_get_course_grades` represents ungraded courses as `grade: "-"` and `rawgrade: null`; `is_graded` normalizes this check.
- Calculated grade items on E3 can report wide synthetic ranges such as `-10000–10000`.
