# `e3_sdk.archive.exporter`

High-level, strictly read-only course archiver orchestrating downloads, Markdown rendering, incremental state, and batched Git commits.

## Read-Only & Privacy Boundaries

- Excludes `ICT.0112-NN` / `測試區` personal test-zone courses unless `include_test_zone=True`.
- Explicitly skips `mod_supervideo` and records skipped entries in `materials/supervideos_skipped.md`.
- Archives only the mail inbox **index** when `include_mail=True`; never calls `get_mail_message` automatically so server-side unread state is preserved.

## Design Decisions & Trade-offs

- **Local-only sync state & per-course checkpointing**: Git archives store synchronization state in `.git/e3-archive-state.json` (migrating legacy `.e3-archive-state.json` on load) so watermarks and run timestamps never create Git commits. Sync state writes use same-directory `tempfile.mkstemp` + `os.replace` so mid-write crashes cannot truncate watermarks (while keeping unchanged writes as no-ops and leaving regular archive file modes untouched). When migrating a legacy `.e3-archive-state.json` that is tracked in Git and `git_commit` is enabled, the deletion is committed via `GitArchive.commit_batch` without touching unrelated working-tree or staged changes. Initial setup/site-news/mail batches commit before the course loop, and each course commits its own batch and saves sync state immediately upon completion so interrupting a run preserves finished courses.
- **Retry on incomplete runs**: Courses that hit a failed download or domain read retain their previous sync timestamp and are retried on the next run even when `updates_since` reports no changes.
- **Course selection semantics**: Selection runs before per-course sync. `course_ids=None` selects all enrolled courses; `course_ids=[]` selects none. Exclusions always take precedence, and existing archived files are preserved when a course is excluded.
- **Selective commits**: Commits only files generated or updated by the run, leaving unrelated working-tree files and staged changes untouched. Batches are grouped as `[course](type): msg`.
- **Progress callback threading**: Optional `event_callback` download events may arrive from worker threads; the legacy string progress callback remains supported.
- **Server-ID path sanitization**: Discussion asset directories (`d_<id>`) and quiz attempt filenames (`attempt_<num>.json`, `attempt_<num>_review.json`) pass raw server IDs through `_safe_segment()` (with `"d_0"` / `"unknown"` fallbacks) so malformed or overlong values cannot traverse outside the archive root or exceed filesystem byte limits.

## Archival Completeness Decisions

- Material descriptions, intro files, and Moodle page bodies (`content.md` with local embedded assets/content files) are saved alongside resources, folders, and labels when provided.
- Material downloads pass Moodle modification timestamps when available to refresh changed files even when file sizes match.
- Course and site announcements paginate across all pages and include expired discussions for historical archives.
- Course discussion headings display cleaned author names, falling back to `Unknown` when unavailable.
- Site announcement attachments and embedded files are downloaded and linked locally. Forum/site-news attachment export falls back from `fileurl` to `url` so unnormalized `mod_forum_get_discussion_posts` payloads are still archived.
- Teacher archives include submission files, online text, and feedback under each assignment's `teaching/submissions` directory when available. Embedded assets from a participant's `online_text` and `feedback_comment` share a single deduplication set under `assets/` so identical basenames do not race or overwrite each other during concurrent downloads (since `_run_downloads()` disables downloader-level deduplication).
