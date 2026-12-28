# `e3_sdk.archive.config`

TOML archive configuration loader and repository-local exclusion policy reader.

## Design Decisions & Trade-offs

- **Opt-in & default config loading**: `load_archive_config` reads `[archive]` from a TOML file, resolving relative `output_dir` values relative to the TOML file's directory rather than the caller's working directory. `default_archive_config_path()` points to legacy `~/.config/e3-sdk/archive.toml` and is retained for SDK compatibility and legacy migration warnings; the CLI now loads `~/.config/e3-sdk/config.toml` via `_cli_config.py` when neither `--config`, `--output`, nor `--no-env-file` is passed.
- **Stdlib atomic writer**: `write_archive_config` validates keys/types with the same schema as the loader and writes `[archive]` atomically via `tempfile.mkstemp` + `os.replace` with no external TOML writer dependency.
- **CLI precedence**: Explicit CLI include IDs (`--course-id`/`--course`) replace `include_course_ids`, CLI exclusions are added to `exclude_course_ids`, and explicit CLI options override matching TOML values.
- **Repository-local policy override**: Git archives automatically read `.git/e3-archive-policy.toml` when present. It may contain only an `[archive]` table with `exclude_course_ids`, overrides even explicit CLI or SDK includes, fails fast before course listing if invalid, and prunes excluded courses' sync watermarks from local state.
