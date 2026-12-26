# `e3_sdk._cli_vfs`

Read-only virtual filesystem (`VfsNode`) and selective batch exporter for the interactive CLI browser.

## Read-Only Boundary

- Never invokes `mod_quiz_get_attempt_data` (uses read-only `mod_quiz_get_attempt_review`).
- Never opens mail message bodies so server-side unread state is preserved.
- Always marks `mod_supervideo` as `downloadable=False` with its skip reason.

## Design Decisions & Trade-offs

- **Lazy tree matching archive coverage**: Exposes `CourseArchiver` domains plus actionable/upcoming calendar events as lazy `VfsNode` entries with on-demand Markdown previews to avoid eager network fetches.
- **Shared archive primitives**: Reuses `ConcurrentDownloader`, `html_to_markdown`, `extract_pluginfile_urls`, `sanitize_filename`, and `deduplicate_filename` so selective exports stay collision-safe and consistent with full archives.
