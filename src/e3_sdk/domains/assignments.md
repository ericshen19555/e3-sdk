# `e3_sdk.domains.assignments`

Read-only assignment listing, submission status fetching, filetype expansion, and normalization.

## Upstream EM3 Origin

- **EM3 file**: `src/features/assignments/api.ts`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Read-Only Boundary

Removes `useSubmitAssignment`, draft uploads, `mod_assign_save_submission`, and `mod_assign_submit_for_grading`.

## Design Decisions & Trade-offs

- **Headless normalization**: Drops React Query hooks and localized UI labels; batches per-assignment submission status lookups via `call_many_safe`.
- **Derived state flags**: Computes `is_grade_only`, `due_is_midnight`, `is_late`, `online_text`, `feedback`, `grade_for_display`, and `editpdf_files` locally instead of relying on missing or misleading Moodle fields. When `status is None` (e.g., `include_status=False`), `compute_task_state` returns neutral time-based states (`upcoming`/`open`/`past_due`/`closed`) instead of assuming unsubmitted work is `todo`/`late`, and `is_late` is `None` (except `False` when `is_grade_only` or no due date is set).

## Moodle 4.5 / NYCU E3 Quirks

- NYCU E3 sets `submissiondrafts=0` on assignments, so `cansubmit` is always `false`; always check `can_edit` (`lastattempt.canedit`).
- Moodle returns no late flag; when submission status is fetched, `is_late` compares `effective_duedate` (including `extensionduedate`) against `submission.timemodified` for submitted work, or against `now` for unsubmitted work. Without submission status (`status is None`), `is_late` stays `None` (unless `is_grade_only` or no due date, where it is `False`).
- Most assignments have `cutoffdate=0`, leaving late submissions open indefinitely.
- Some assignments exist solely as grade items (`nosubmissions=1` or comments plugin only) and are flagged `is_grade_only=True`.
- `filetypeslist` mixes Moodle group names (`document`, `archive`, `presentation`) with raw extensions; `expand_filetypes` normalizes both.
- Deadlines at `00:00` UTC+8 are common and flagged via `due_is_midnight`.
- `feedback` may be an empty shell (e.g. `{"plugins": []}`) before grading; `"graded"` state and `graded` require `lastattempt.graded` or non-empty feedback content (grade, `grade_for_display`, comments, `files`, or `editpdf_files`). `gradefordisplay` contains HTML (e.g. `&nbsp;/&nbsp;`).
- `maxfilesubmissions` and `maxsubmissionsizebytes` configs may be empty or non-numeric strings rather than `null`, so `extract_assign_rules` checks `.isdigit()` and falls back to `20` and `0`.
- `editpdf` annotated files reside in the `download`, `partial` (`combined.pdf`), and `pages` file areas.
