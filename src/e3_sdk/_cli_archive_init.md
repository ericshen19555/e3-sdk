# `e3_sdk._cli_archive_init`

Interactive setup wizard behind `e3 archive init`.

## Design Decisions & Trade-offs

- **CLI-only module**: Keeps prompts, credential setup, and TOML config generation out of `e3_sdk.archive` so the archiver remains headless and reusable from scripts and SDK callers.
- **Explicit interactive requirement**: Refuses non-TTY / `--no-input` / `--json` invocations immediately rather than hanging on `input()` or `getpass()`. Prompts write to `stderr` with `flush=True` before calling `input("")` so nothing leaks to `stdout`.
- **Opt-in background refresh**: Explains plaintext password storage risks before offering to save `E3_PASSWORD` (reusing `_cli_env.offer_password_save` and `save_password`), and directs `sso_only` sites to `e3 sso`.
- **First-time initialization only (Model 1)**: `e3 archive init` refuses to overwrite an existing `config.toml` (directing users to `e3 config edit` or `--config PATH` for another archive) and emits a soft migration warning without creating a dual config if legacy `archive.toml` exists. On first run it asks only for site/login, output directory (default `./e3-archive`, expanded to an absolute path before saving), and optional numbered course exclusions, then writes the commented default template with `output_dir` (and non-empty `exclude_course_ids`) uncommented.
- **Graceful course picker**: Fetches enrolled courses through `run_with_client` for numbered exclusion selection, but warns and still writes `config.toml` if the listing call fails.
