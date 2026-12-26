# `_cli_vfs.py`

Read-only virtual filesystem (`VfsNode`) and selective batch exporter for the Superfile-style interactive CLI browser.

## Purpose

Exposes everything `archive` (`CourseArchiver`) crawls — plus actionable/upcoming calendar events — as a lazy, hierarchical tree of `VfsNode` entries with live Markdown preview loaders and collision-safe export collectors.

## Covered Tree

- `courses/<archive_path>/`
  - `materials/<section>/<cmid>_<title>/` (folders, resources, URLs, pages with `content_assets/` + `content_files/`, labels, and non-downloadable `supervideo` skip notices)
  - `announcements/<forum>/<disc_id>_<subject>.md` (flattened threads, embedded assets, attachments)
  - `assignments/<aid>_<name>/` (`assignment.md`, teacher attachments, submitted files, feedback files, plus teacher/TA `teaching/` bundle & submissions)
  - `quizzes/<qid>_<name>/` (`quiz.md`, `attempt_N.json`, read-only `attempt_N_review.json`)
  - `grades/` (`grades.md`, `grades.json`)
  - `roster/` (`roster.json`, teacher/TA only)
  - `course.json`
- `announcements/` (all courses, newest first)
- `grades/` (overview across courses)
- `site_news/` (forumid=1 with embedded assets & attachments)
- `mail/` (read-safe index; never opens message bodies)
- `calendar/` (actionable or upcoming events)

## Read-Only Guarantees

- Never invokes `mod_quiz_get_attempt_data` (uses read-only `mod_quiz_get_attempt_review`).
- Never opens mail messages to preserve read state.
- Always marks `mod_supervideo` as `downloadable=False` with its skip reason.
- Reuses `ConcurrentDownloader`, `html_to_markdown`, `extract_pluginfile_urls`, `sanitize_filename`, and `deduplicate_filename`.

## Public API

- `VfsNode`: lazy tree node with `load_children()`, `load_preview()`, `clear_cache()`.
- `ExportPlan` / `GeneratedFile` / `ExportResult`: planned remote downloads + generated `.md`/`.json` files and execution summary.
- `collect_export_plan(nodes, output_dir)` / `execute_export_plan(client, plan, output_dir, ...)`.
- Root builders: `build_workspace_root`, `build_courses_root`, `build_domain_courses_root`, `build_course_root`, `build_materials_root`, `build_announcements_root`, `build_site_news_root`, `build_assignments_root`, `build_quizzes_root`, `build_course_grades_root`, `build_grades_overview_root`, `build_mail_root`, `build_calendar_root`, `build_roster_root`, `build_teaching_courses_root`, `build_teaching_assignments_root`, `build_teaching_submissions_root`.
