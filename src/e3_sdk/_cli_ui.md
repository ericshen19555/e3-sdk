# `e3_sdk._cli_ui`

Optional terminal presentation for CLI commands and external archive runners. Rich is loaded when installed and used on TTY streams. Plain text remains available without the `[cli]` extra.

## API

- `render_sites`, `render_courses`, `render_mail`, and `render_calendar` format command results.
- `render_discussions(..., show_forum=False, show_course=False, show_posts=False, short=False)`, `render_discussion_posts`, `render_materials`, `render_assignments`, `render_quizzes`, `render_quiz_review`, `render_grades_overview`, `render_grade_items`, `render_teaching_courses`, `render_roster`, and `render_teaching_submissions` format read-only query commands. `short=True` emits compact single-line `git log`-style discussion entries.
- `render_json_pretty` formats JSON for terminal display.
- `render_message(message, *, level, file=None)` prints success, note, warning, and error messages with Rich styling on TTY streams, and plain text elsewhere.
- `run_archive_with_ui(client, options, *, quiet=False, json_output=False)` displays live progress on stderr and returns an archive report. Existing event callbacks are preserved.
- `render_archive_summary(report)` prints the final summary and sends warnings to stderr.

The live display serializes events from download workers and resets byte progress on retries. Status messages use `render_message` so warnings and errors are colored only on a TTY; redirected and machine-readable output stays plain.

Human-readable views omit numeric database IDs across all tables (`courses`, `teaching courses`, `mail`, `calendar`, `news`, `announcements`, `materials`, `assignments`, `quizzes`, `roster`, `submissions`, and `grades` overview) and display resolved course/assignment names when available (falling back to numeric IDs). Only the human-readable site slug in `sites` (`--site <id>`) remains visible. `--json` output retains all IDs.

The archive runner is imported only when the archive UI is invoked.
