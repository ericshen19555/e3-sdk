# `e3_sdk._cli_archive_init`

Interactive setup wizard behind `e3 archive init`.

## Design Decisions & Trade-offs

- **CLI-only module**: Keeps prompts, credential setup, and TOML config generation out of `e3_sdk.archive` so the archiver remains headless and reusable from scripts and SDK callers.
- **Explicit interactive requirement**: Refuses non-TTY / `--no-input` / `--json` invocations immediately rather than hanging on `input()` or `getpass()`.
- **Opt-in background refresh**: Explains plaintext password storage risks before offering to save `E3_PASSWORD` (reusing `_cli_env.offer_password_save` and `save_password`), and directs `sso_only` sites to `e3 sso`.
- **Graceful course picker**: Fetches enrolled courses through `run_with_client` for numbered exclusion selection, but warns and still writes `archive.toml` if the listing call fails.
