# Archive configuration

`load_archive_config(path) -> dict` reads a TOML `[archive]` table and validates its keys and values. Relative `output_dir` paths are resolved relative to the configuration file.

Supported keys include `output_dir`, `max_workers`, `include_course_ids`, `exclude_course_ids`, `commit_locale`, `incremental`, `include_test_zone`, `include_site_news`, `include_quizzes`, `include_grades`, `include_mail`, `include_teaching`, `git_commit`, and `skip_existing_files`.

The CLI translates `include_course_ids` to `ArchiveOptions.course_ids`. Explicit CLI include IDs replace the configured allowlist, while CLI exclusions are added to configured exclusions. Explicit CLI options override corresponding configuration values. Configuration is loaded only when `--config` is supplied.
