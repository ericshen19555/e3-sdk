# `e3_sdk._cli_vfs`

Read-only virtual filesystem (`VfsNode`) and selective batch exporter for the interactive CLI browser.

## Read-Only Boundary

- Never invokes `mod_quiz_get_attempt_data` (uses read-only `mod_quiz_get_attempt_review`).
- Never opens mail message bodies so server-side unread state is preserved (mail leaf exports include only header metadata and the read-state note).
- Always marks `mod_supervideo` as `downloadable=False` with its skip reason.

## Design Decisions & Trade-offs

- **Lazy tree matching archive coverage**: Exposes `CourseArchiver` domains plus actionable/upcoming calendar events as lazy `VfsNode` entries with on-demand Markdown previews to avoid eager network fetches.
- **Invalidatable closure caches**: Builder-level caches use `_ClosureCache` (lock + generation counter so locks are never held across I/O and invalidated in-flight loads cannot repopulate stale values) wired to `VfsNode.on_clear`. `VfsNode.clear_cache()` invokes `on_clear` and clears previously cached children recursively.
- **Inline 0-reply discussions & deferred roles**: Discussion nodes render directly from list payloads when `"message"` is present and `numreplies == 0` (avoiding redundant `mod_forum_get_discussion_posts` calls), `site_news` loads with `include_posts=False`, and course previews omit `get_user_course_roles` until roles have been loaded inside the course.
- **Preload hints**: Nodes whose preview or lightweight directory listing benefits from prewarming expose `preload_request` (or `preload_requests` for multi-call batches), iterated via `iter_preload_requests()` so the TUI browser can batch-preload a pause-debounced cursor-outward window without coupling VFS nodes to caching or threading. Heavy multi-step teacher submission bundles (`fetch_statuses=True`) set `auto_preview_children=False` to avoid firing per-student status batches on hover.
- **Inner directory previews & nested folder trees**: Directories without a custom `preview_loader` (and with `auto_preview_children=True`) render their inner contents instead of falling back to `Type: dir`. Nodes may also set `preview_delegate` so hovering previews another directory's contents directly (e.g., `course` previews its `overview/` timeline while sharing the same cached children). `section` nodes drop their custom Markdown preview and `folder` / multi-file `resource` nodes attach optional compact `dir_preview_header` metadata. Only in-memory grouping shells (`section`, `folder`, `subdir`, `forum`) set `expand_in_tree=True` so the browser expands them into a shallow 2-level tree with zero extra API calls. Nested `MaterialFile.filepath` entries inside folders are materialized into real `subdir` nodes via `_build_folder_tree_nodes` with `use_filepath_sub=False` to prevent double-nesting on export.
- **Remote file preview metadata**: File nodes and single-file `resource` items attach `meta["remote_file"]` (`url`, `filename`, `size`, `mimetype`, optional `has_description`) so the TUI browser can optionally fetch small text/PDF files into its session temp cache without coupling VFS nodes to terminal I/O or temp directories.
- **Autolinked metadata URLs**: Metadata lines exposing HTTP(S) URLs (`supervideo` `Browser URL`, material `URL`, `dir_preview_header` `URL`, and calendar `event` `URL`) wrap them in Markdown `<url>` autolinks via `_md_autolink` so Rich emits OSC-8 hyperlinks and `Segment.style.link` metadata for keyboard link navigation.
- **Selective structured-list exports (`batch_export`)**: Leaf entries in `grades`, `mail`, `calendar`, and `roster` are individually selectable/downloadable and attach `meta["batch_export"]` (`kind`, `group_id`, `title`, `stem`, `record`, `to_md`, `to_json`). Selecting a subset emits only those records grouped into `<stem>.json` + `<stem>.md` (preserving grade feedback and calendar details), and writes per-group subfolders when distinct groups share the same `stem` (e.g., grade items across multiple courses).
- **Two-layer deduplication in `collect_export_plan`**: Prunes duplicate node IDs and any selected descendant already covered by a selected downloadable ancestor directory, then deduplicates emitted `generated` and `downloads` entries by `dest_path`.
- **Metadata-friendly node classification & prefixes**: `build_grades_overview_root` sets `kind="grade_course"` on per-course grade nodes so narrow list rows preserve score badges, and `_discussion_node(..., show_course=True)` / `build_calendar_root` store course names in `meta["prefix"]` instead of baking `[course] ` into `label` so the browser can truncate the prefix and title independently.
- **Shared archive primitives**: Reuses `ConcurrentDownloader`, `html_to_markdown`, `extract_pluginfile_urls`, `sanitize_filename`, and `deduplicate_filename` so selective exports stay collision-safe and consistent with full archives. `ExportResult` records produced `written_paths` and `downloaded_paths` so the browser can run post-download clipboard and open actions only when files were actually written.

## Directory Preview Taxonomy

Classify every directory node using the 4-question decision tree so visual behavior stays consistent regardless of cache state:

1. **Deferred** (`auto_preview_children=False`): Loading children triggers O(N) heavy network calls (`build_teaching_submissions_root(fetch_statuses=True)`, `build_global_overview_root`). Only load on `Enter` or explicit `r` refresh (and display cached children automatically once loaded).
2. **Rich Detail** (custom `preview_loader`): The node's own metadata/details outweigh its child list (`assignment`, `quiz`, `root`).
3. **Shallow Tree** (`expand_in_tree=True` on children): Pure in-memory grouping shells whose names alone carry little information (`materials/` → `section` → `folder` → `subdir`, and multi-forum `announcements/` → `forum`). Expand 1 level deep with dynamic viewport quota allocation.
4. **Flat Index** (`expand_in_tree=False`, default): Index, picker, overview, and leaf-only lists (`courses/`, `teaching/`, `domain_courses`, `grades:overview`, `teaching` assignments, `overview/` and `course` via `preview_delegate`, `assignments/`, `quizzes/`, `announcements:all`, `site_news/`, single-course `grades/`, `mail/`, `calendar/`, `roster/`, `submissions(fetch_statuses=False)`). Maximize items per screen and never expand grandchildren even after visiting a child.
