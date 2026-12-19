# `courses.py`

Course listing, semester/title parsing, test-zone filtering, and archive-path construction.

## Upstream Origin

- **EM3 file**: `src/features/courses/parse.ts`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Public API

- `Semester(code, year, term)` — frozen dataclass with `.rank` (`1151 > 114X > 1142 > 1141`).
- `ParsedCourse` — dataclass with `id`, `shortname`, `fullname`, `term`, `code`, `title_zh`, `title_en`, `display_title`, `category`, `is_test_zone`, `is_ict`, `archive_path`, `raw`, and `kind`.
- `parse_semester(code) -> Semester | None` — parses `(\d{3})([12X])`.
- `semester_rank(semester) -> float` — numeric sort key for term comparison.
- `split_bilingual(title) -> tuple[str, str | None]` — splits Chinese/English titles such as `微積分甲(一) Calculus A (I)`.
- `is_test_zone_course(raw_course) -> bool` — detects personal test-zone courses (`ICT.0112-NN` or category `測試區`).
- `is_ict_course(raw_course) -> bool` — detects `ICT.*` shortnames and `ICT微學分課程_` fullnames.
- `strip_course_images(courses) -> list[dict]` — drops base64/data-URI `courseimage` values while keeping HTTP URLs, and trims `categoryname`/`coursecategory`.
- `build_course_archive_path(parsed_course) -> str` — produces sanitized paths like `1151/515505_演算法概論`.
- `parse_course(raw_course) -> ParsedCourse` — handles NYCU fullname/shortname, CCU shortname, ICT micro-credit, online/training, and category fallback terms.
- `list_semesters(courses) -> list[Semester]` — unique terms sorted newest first.
- `get_current_term(courses, *, now=None) -> str | None` — picks the highest term code among active/started non-test-zone semester courses.
- `get_enrolled_courses(client, *, userid=None, include_test_zone=False, strip_images=True, classification=None) -> list[dict]` — uses `core_course_get_enrolled_courses_by_timeline_classification` when `classification` is given, else `core_enrol_get_users_courses`.
- `get_courses_by_ids(client, course_ids) -> list[dict]` — calls `core_course_get_courses_by_field` with `field="ids"` and CSV `value`.
- `get_user_course_roles(client, course_id, userid=None) -> list[str]` — calls `core_user_get_course_user_profiles` and extracts `roles[].shortname`.

## Key Differences from EM3

- Pure Python dataclasses replace TypeScript interfaces and React Query hooks.
- Localized semester/kind label getters are omitted to stay headless and language-neutral.
- Adds NYCU shortname parsing, explicit test-zone and ICT flags, category-based term fallback, `strip_course_images`, `build_course_archive_path`, and read-only MoodleClient wrappers.

## Moodle 4.5 / NYCU E3 Edge Cases

- `courseimage` in timeline results is a 4–15 KB base64 SVG per course (~500 KB of a ~526 KB response); `core_course_get_courses_by_field` returns HTTP URLs instead, which `strip_course_images` preserves.
- `classification=inprogress` includes perpetual courses (`GEEOC2022` ending 2040, `CTLD_TA` with `enddate=0`) and overlapping terms; `get_current_term` picks the highest term code among started courses with a valid term.
- `ICT.0112-NN` sub-courses live in category `測試區` and contain real student names and IDs; `get_enrolled_courses` excludes them by default.
- `categoryname` and `coursecategory` frequently carry trailing whitespace and are always trimmed.
- `roles[].name` contains raw `{mlang zh_tw}…{mlang}{mlang en}…{mlang}` markup; always read `roles[].shortname`.
- `summary`, `customfields`, and `overviewfiles` are empty on NYCU E3 `core_course_get_courses_by_field`.
