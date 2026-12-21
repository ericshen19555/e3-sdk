# `e3_sdk.archive.exporter`

High-level, strictly read-only course archiver that orchestrates `e3_sdk.core`, `e3_sdk.domains`, HTML-to-Markdown conversion, concurrent streaming downloads, incremental `updates_since` state, and batched Git commits.

## Public API

- `STATE_FILENAME = ".e3-archive-state.json"`: state filename for archives without Git. Git archives store state in the repository's Git directory as `e3-archive-state.json`. Legacy state is migrated on load.
- `ArchiveOptions`: configures `output_dir`, `max_workers` (default `4`), `incremental`, `include_test_zone`, `include_site_news`, `include_quizzes`, `include_grades`, `include_mail`, `include_teaching`, `git_commit`, `skip_existing_files`, `course_ids`, `exclude_course_ids`, `commit_locale` (`"zh"` or `"en"`), `progress_callback`, and `event_callback`.
- `ArchiveReport`: counts processed/unchanged courses, downloaded/skipped/failed files, skipped `mod_supervideo` entries, created Git commit SHAs, and non-fatal warnings.
- `CourseArchiver(client, options).run() -> ArchiveReport`: executes the archive sync and returns the report.

## Directory Layout

```text
<output_dir>/
  .git/e3-archive-state.json               # local synchronization state
  site_news/<discussion_id>_<subject>.md
  mail/inbox.json                          # index only; never opens messages
  <term>/<code_title>/
    course.json
    roster.json                            # teacher/TA role only
    materials/<section>/<cmid_title>/...
    materials/supervideos_skipped.md       # explicit skip record
    announcements/<forum>/<id_subject>.md
    assignments/<id_name>/assignment.md
    quizzes/<id_name>/quiz.md
    grades/grades.md & grades.json
```

## Safety & Read-Only Notes

- Incomplete course runs retain their previous sync timestamp and are retried on the next run, even when the updates endpoint reports no changes.
- Material descriptions and intro files are saved alongside folders, resources, pages, and labels when provided by Moodle.
- Material downloads use Moodle modification timestamps when available to refresh changed files, including files whose sizes remain unchanged.
- Course and site announcements are paginated and include expired discussions for historical archives.
- Course discussion headings show cleaned author names and use `Unknown` when no name is available.
- Site announcement attachments and embedded files are downloaded and linked locally.
- Moodle page bodies are saved as `content.md` with local embedded assets and content files.
- Teacher archives include submission files, online text, and feedback under each assignment's `teaching/submissions` directory when available.

- Excludes `ICT.0112-NN` / `測試區` personal test-zone courses unless `include_test_zone=True`.
- Explicitly skips `mod_supervideo` and records skipped items in `materials/supervideos_skipped.md`.
- Archives only the mail inbox **index** when `include_mail=True`, never calling `get_mail_message` automatically so unread state is preserved.
- Groups Git commits by course and change type using `[course](type): msg`.
- Synchronization watermarks and run timestamps remain local to Git archives and do not produce commits.

## Progress events

The optional `event_callback` receives dictionaries with a `type` of `courses_listed`, `course_start`, `course_skip`, `course_stage`, `course_done`, `git_start`, or `download`. Download events also contain the downloader phase and may be delivered from worker threads. The existing string progress callback remains available.

Course selection occurs before per-course synchronization. `course_ids=None` selects all enrolled courses, and an empty list selects none. Exclusions always take precedence. Existing archives are preserved when a course is excluded.

The runner commits only files it generated or updated. Unrelated working-tree files and staged changes are left alone.
