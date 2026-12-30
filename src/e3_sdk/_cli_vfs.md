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
- **Inner directory previews & nested folder trees**: Directories without a custom `preview_loader` (and with `auto_preview_children=True`) render their inner contents instead of falling back to `Type: dir`. `section` nodes drop their custom Markdown preview and `folder` / multi-file `resource` nodes attach optional compact `dir_preview_header` metadata while marking `meta["in_memory_children"] = True` (also set on `section` and `forum` nodes) so the browser can draw a shallow 2-level tree with zero extra API calls. Nested `MaterialFile.filepath` entries inside folders are materialized into real `subdir` nodes via `_build_folder_tree_nodes` with `use_filepath_sub=False` to prevent double-nesting on export. `build_course_root` previews its fixed sections directly with zero extra API calls.
- **Remote file preview metadata**: File nodes and single-file `resource` items attach `meta["remote_file"]` (`url`, `filename`, `size`, `mimetype`, optional `has_description`) so the TUI browser can optionally fetch small text/PDF files into its session temp cache without coupling VFS nodes to terminal I/O or temp directories.
- **Selective structured-list exports (`batch_export`)**: Leaf entries in `grades`, `mail`, `calendar`, and `roster` are individually selectable/downloadable and attach `meta["batch_export"]` (`kind`, `group_id`, `title`, `stem`, `record`, `to_md`, `to_json`). Selecting a subset emits only those records grouped into `<stem>.json` + `<stem>.md` (preserving grade feedback and calendar details), and writes per-group subfolders when distinct groups share the same `stem` (e.g., grade items across multiple courses).
- **Two-layer deduplication in `collect_export_plan`**: Prunes duplicate node IDs and any selected descendant already covered by a selected downloadable ancestor directory, then deduplicates emitted `generated` and `downloads` entries by `dest_path`.
- **Shared archive primitives**: Reuses `ConcurrentDownloader`, `html_to_markdown`, `extract_pluginfile_urls`, `sanitize_filename`, and `deduplicate_filename` so selective exports stay collision-safe and consistent with full archives. `ExportResult` records produced `written_paths` and `downloaded_paths` so the browser can run post-download clipboard and open actions only when files were actually written.
