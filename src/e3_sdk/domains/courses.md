# `e3_sdk.domains.courses`

Course listing, semester/title parsing, test-zone filtering, and archive-path construction.

## Upstream EM3 Origin

- **EM3 file**: `src/features/courses/parse.ts`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Design Decisions & Trade-offs

- **Headless & language-neutral**: Uses pure Python dataclasses instead of TypeScript interfaces and React Query hooks, and omits localized semester/kind label getters.
- **Extended parsing & safety**: Adds NYCU shortname parsing, explicit test-zone (`ICT.0112-NN` / category `測試區`) and ICT flags, category-based term fallback, `strip_course_images`, and `build_course_archive_path`.
- **Flexible enrollment endpoint**: Uses `core_course_get_enrolled_courses_by_timeline_classification` when `classification` is specified, else `core_enrol_get_users_courses`.

## Moodle 4.5 / NYCU E3 Quirks

- `courseimage` in timeline results is a 4–15 KB base64 SVG per course (~500 KB of a ~526 KB response); `core_course_get_courses_by_field` returns HTTP URLs instead, which `strip_course_images` preserves.
- `classification=inprogress` includes perpetual courses (`GEEOC2022` ending 2040, `CTLD_TA` with `enddate=0`) and overlapping terms; `get_current_term` picks the highest term code among started non-test-zone courses with a valid term.
- `ICT.0112-NN` sub-courses live in category `測試區` and contain real student names and IDs; `get_enrolled_courses` excludes them by default.
- `categoryname` and `coursecategory` frequently carry trailing whitespace and are always trimmed.
- `roles[].name` contains raw `{mlang zh_tw}…{mlang}{mlang en}…{mlang}` markup; always read `roles[].shortname`.
- `summary`, `customfields`, and `overviewfiles` are empty on NYCU E3 `core_course_get_courses_by_field`.
