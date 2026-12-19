# `assignments.py`

Read-only assignment listing, submission status fetching, filetype expansion, and normalization.

## Upstream Origin

- **EM3 file**: `src/features/assignments/api.ts`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Public API

- `TYPE_GROUPS` — Moodle filetype group expansion map (`document`, `presentation`, `spreadsheet`, `archive`, `image`, `web_image`, `audio`, `video`, `html_track`).
- `expand_filetypes(filetypes_raw) -> list[str]` — expands mixed Moodle group names and extensions into normalized lowercase extensions without leading dots.
- `extract_assign_rules(raw_assign) -> dict` — extracts `file_enabled`, `text_enabled`, `comments_enabled`, `max_files`, `max_bytes`, `allowed_filetypes`, and `word_limit`.
- `is_due_midnight(duedate, *, tz_offset_hours=8) -> bool` — flags `00:00` deadlines in local time (default UTC+8).
- `compute_task_state(raw_assign, status=None, *, now=None) -> str` — returns `upcoming`, `todo`, `late`, `closed`, `submitted`, or `graded`.
- `normalize_assignment(raw_assign, status=None, *, now=None, tz_offset_hours=8) -> dict` — computes `is_grade_only`, `due_is_midnight`, `is_late`, `can_edit`, `intro`, `intro_attachments`, `submitted_files`, `online_text`, `feedback`, `grade_for_display`, `editpdf_files`, `allowed_filetypes`, and `state`.
- `get_assignments_by_courses(client, course_ids) -> dict[int, list[dict]]` — calls `mod_assign_get_assignments`.
- `get_submission_status(client, assign_id, *, userid=None) -> dict` — calls `mod_assign_get_submission_status`.
- `get_course_assignments(client, course_id, *, include_status=True) -> list[dict]` — fetches course assignments and batches submission statuses with `call_many_safe`.

## Key Differences from EM3

- Strictly read-only: removes `useSubmitAssignment`, draft uploads, `mod_assign_save_submission`, and `mod_assign_submit_for_grading`.
- Drops React Query hooks and localized UI labels.
- Adds explicit `is_grade_only`, `due_is_midnight`, `is_late`, `online_text`, `feedback`, `grade_for_display`, and `editpdf_files` extraction.

## Moodle 4.5 / NYCU E3 Edge Cases

- NYCU E3 sets `submissiondrafts=0` on assignments, so `cansubmit` is always `false`; always check `can_edit` (`lastattempt.canedit`).
- Moodle returns no late flag; `is_late` compares `effective_duedate` (including `extensionduedate`) against `submission.timemodified` for submitted work, or against `now` for unsubmitted work.
- Most assignments have `cutoffdate=0`, leaving late submissions open indefinitely.
- Some assignments exist solely as grade items (`nosubmissions=1` or comments plugin only) and are flagged `is_grade_only=True`.
- `filetypeslist` mixes Moodle group names (`document`, `archive`, `presentation`) with raw extensions; `expand_filetypes` normalizes both.
- Deadlines at `00:00` UTC+8 are common and flagged via `due_is_midnight`.
- `feedback` appears only after grading; `gradefordisplay` contains HTML (e.g. `&nbsp;/&nbsp;`).
- `editpdf` annotated files reside in the `download`, `partial` (`combined.pdf`), and `pages` file areas.
