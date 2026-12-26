# `e3_sdk.archive.config`

TOML archive configuration loader and repository-local exclusion policy reader.

## Design Decisions & Trade-offs

- **Opt-in config loading**: Loads `[archive]` configuration only when `--config` is supplied. Relative `output_dir` values resolve relative to the TOML file's directory, not the caller's working directory.
- **CLI precedence**: Explicit CLI include IDs (`--course-id`/`--course`) replace `include_course_ids`, CLI exclusions are added to `exclude_course_ids`, and explicit CLI options override matching TOML values.
- **Repository-local policy override**: Git archives automatically read `.git/e3-archive-policy.toml` when present. It may contain only an `[archive]` table with `exclude_course_ids`, overrides even explicit CLI or SDK includes, fails fast before course listing if invalid, and prunes excluded courses' sync watermarks from local state.
