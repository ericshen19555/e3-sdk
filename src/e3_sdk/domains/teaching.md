# `e3_sdk.domains.teaching`

Read-only teacher/TA roster inspection, assignment grading bundle assembly, and pure offline worksheet helpers.

## Upstream EM3 Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/features/teaching/api.ts`
- `src/features/teaching/bundle.ts`

## Read-Only Boundary

Calls only read-only roster/submission/grade WS functions (`core_course_get_user_administration_options`, `core_enrol_get_enrolled_users`, `core_grades_get_gradable_users`, `mod_assign_list_participants`, `mod_assign_get_submissions`, `mod_assign_get_grades`, `mod_assign_get_user_mappings`, and optionally `mod_assign_get_submission_status`). Explicitly excludes `mod_assign_save_grade`, `mod_assign_save_user_extensions`, and `core_files_get_unused_draft_itemid`/draft uploads.

## Design Decisions & Trade-offs

- **Pure Python worksheet helpers**: Replaces React Query hooks and browser `Blob`/`File`/`fflate` zip assembly with pure Python bytes/string/path helpers.
- **Merged roster & blind-marking IDs**: `get_enrolled_roster` merges `core_enrol_get_enrolled_users` with `core_grades_get_gradable_users`; `get_assignment_teaching_bundle` includes `mod_assign_get_user_mappings` to expose blind-marking participant numbers. Both batch their independent base calls into a single `call_many_safe` round-trip while preserving graceful degradation if `core_grades_get_gradable_users` fails.
- **UTF-8 BOM default with Big5 fallback**: Exports CSVs with UTF-8 BOM for Excel compatibility; `decode_csv_bytes` tries strict UTF-8 (+ BOM strip) and falls back to Big5.
- **Finite grade validation**: Both `_parse_grade_row` and `grades_from_csv` reject non-finite floats (`NaN`, `inf`, `-inf`) via `math.isfinite`. `_parse_grade_row` normalizes non-finite grades to `numeric_grade=None` and `is_graded=False` (since `parsed != -1.0` evaluates to `True` for `NaN`/`inf`), while `grades_from_csv` clears the parsed value to `None` and records an invalid grade error before range checks (since IEEE 754 comparisons with `NaN` evaluate to `False`).

## Moodle 4.5 / E3 Quirks

- **Missing student IDs**: Teachers often cannot read student IDs (學號) from `mod_assign_list_participants`; `core_grades_get_gradable_users` exposes them as `username` (or `idnumber`).
- **Disagreement between grading table and submissions**: `mod_assign_list_participants` can drop inactive or withdrawn students who actually submitted. `get_assignment_teaching_bundle` merges `list_participants`, `gradable_users`, and `submissions`, marking extra rows with `outside_table=True`.
- **Ungraded sentinel values**: `mod_assign_get_grades` represents ungraded entries with grade `"-1.00000"` (or `-1`) and `grader == -1`; `_parse_grade_row` normalizes those to `is_graded=False` and `numeric_grade=None`.
- **Multiple attempts**: Both `submissions` and `grades` retain the entry with the highest `attemptnumber` per user.
- **Big5 Excel CSVs**: Traditional Chinese Windows Excel commonly saves CSV files in Big5.
