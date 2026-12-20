# Archive configuration

`load_archive_config(path) -> dict` reads a TOML `[archive]` table and validates its keys and values. Relative `output_dir` paths are resolved relative to the configuration file.

Supported keys include `output_dir`, `max_workers`, `include_course_ids`, `exclude_course_ids`, `commit_locale`, `incremental`, `include_test_zone`, `include_site_news`, `include_quizzes`, `include_grades`, `include_mail`, `include_teaching`, `git_commit`, and `skip_existing_files`.

The CLI translates `include_course_ids` to `ArchiveOptions.course_ids`. Explicit CLI include IDs replace the configured allowlist, while CLI exclusions are added to configured exclusions. Explicit CLI options override corresponding configuration values. Configuration is loaded only when `--config` is supplied.

## Repository-local exclusions

Git archives automatically read `.git/e3-archive-policy.toml` when present. This file must contain only an `[archive]` table with `exclude_course_ids`. Its exclusions apply even when CLI or SDK options explicitly include those IDs. Invalid policies stop the run before course listing. Local policy exclusions also remove their synchronization watermarks from local state.
