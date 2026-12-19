# `e3_sdk.domains.teaching`

## Purpose

Read-only teacher/TA roster inspection, assignment grading bundle assembly, and pure offline worksheet (UTF-8 BOM / Big5 CSV and zip-path) helpers.

## Upstream Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:

- `src/features/teaching/api.ts`
- `src/features/teaching/bundle.ts`

## Read-Only Boundary

Web service functions called:

- `core_course_get_user_administration_options`
- `core_enrol_get_enrolled_users`
- `core_grades_get_gradable_users`
- `mod_assign_list_participants`
- `mod_assign_get_submissions`
- `mod_assign_get_grades`
- `mod_assign_get_user_mappings`
- `mod_assign_get_submission_status` (optional when `fetch_statuses=True`)

Write endpoints **excluded**:

- `mod_assign_save_grade`
- `mod_assign_save_user_extensions`
- `core_files_get_unused_draft_itemid` / draft uploads

## Public API

### Role & Name Helpers

- `TEACHER_ROLE_SHORTNAMES = {"editingteacher", "teacher", "manager", "coursecreator"}`
- `is_teacher_role(roles) -> bool`
- `is_auditor(participant) -> bool`
- `display_name(name) -> str`

### Roster & Bundle APIs

- `get_teaching_courses(client, course_ids) -> dict[int, dict[str, bool]]`
- `get_enrolled_roster(client, course_id) -> list[dict]`
- `get_assignment_teaching_bundle(client, course_id, assign_id, *, fetch_statuses=False) -> dict`
- `extract_online_text(status) -> str`
- `extract_submitted_files(status) -> list[dict]`
- `extract_feedback_comment(status) -> str`
- `extract_feedback_files(status) -> list[dict]`

### Pure Worksheet / Bundle Helpers

- `folder_name(participant, student_id=None) -> str` (`{sid}_{safe_display_name}_{userid}`)
- `zip_entry_name(participant, filename, student_id=None) -> str`
- `csv_cell(value) -> str`
- `format_grades_csv(rows, *, headers=DEFAULT_CSV_HEADERS, include_bom=True) -> bytes`
- `decode_csv_bytes(data) -> str` (UTF-8 strict + BOM strip, falling back to Big5)
- `parse_csv(text) -> list[list[str]]`
- `grades_from_csv(text, max_grade) -> list[dict]`
- `match_feedback_paths(paths, user_ids) -> dict`

## Key Differences from EM3

- Replaces React Query hooks and browser `Blob`/`File`/`fflate` zip assembly with pure Python bytes/string/path helpers.
- Omits grade-saving and extension-granting mutations.
- Adds `get_enrolled_roster` merging `core_enrol_get_enrolled_users` with `core_grades_get_gradable_users`.
- Adds `mod_assign_get_user_mappings` inside `get_assignment_teaching_bundle` to expose blind-marking participant numbers.

## Moodle 4.5 & E3 Edge Cases

- **Missing student IDs**: Teachers often cannot read student IDs (學號) from `mod_assign_list_participants`; `core_grades_get_gradable_users` exposes them as `username` (or `idnumber`).
- **Disagreement between grading table and submissions**: `mod_assign_list_participants` can drop inactive or withdrawn students who actually submitted. `get_assignment_teaching_bundle` merges `list_participants`, `gradable_users`, and `submissions`, marking extra rows with `outside_table=True`.
- **Ungraded sentinel values**: `mod_assign_get_grades` represents ungraded entries with grade `"-1.00000"` (or `-1`) and `grader == -1`. `_parse_grade_row` normalizes those to `is_graded=False` and `numeric_grade=None`.
- **Multiple attempts**: Both `submissions` and `grades` retain the entry with the highest `attemptnumber` per user.
- **Big5 Excel CSVs**: Traditional Chinese Windows Excel commonly saves CSV files in Big5; `decode_csv_bytes` falls back to `big5` on strict UTF-8 decode failure.
