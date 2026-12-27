# `e3_sdk.cli`

Headless `argparse`-based CLI entrypoint installed as `e3` with optional Rich terminal output.

## Read-Only Boundary

- Every command constructs `MoodleClient(..., read_only=True)`.
- `e3 ws` validates `assert_read_only(wsfunction)` before creating a client or making network requests.

## Design Decisions & Trade-offs

- **Minimal dependencies**: Built on stdlib `argparse`; Rich (from the optional `[cli]` extra) is used only on TTY streams for tables, live progress, and colored status messages, with plain-text fallback elsewhere.
- **Credential lifecycle**: `login` and `sso` persist `E3_TOKEN` and site selection by default. `--print-token` disables all persistence and writes only the token to `stdout`; `--no-save` authenticates without persisting. `sso` routes prose instructions and its callback prompt to `stderr` whenever `--print-token` or `--json` is set, and CLI prompts flush to `stderr` before calling `input("")` so `input(prompt)` never leaks to `stdout`. Automatic relogin on missing/expired tokens delegates to `_cli_env.py` (opt-in plaintext password persistence when interactive; never when an explicit token is passed or on `sso_only` sites).
- **Non-interactive & TUI dispatch**: Bare `e3` (when both `stdin` and `stdout` are TTYs and `E3_NO_INPUT` is unset/falsy) and `e3 open [COURSE]` are the sole interactive TUI entry points. `_cli_browser` is lazily imported when launching the TUI so non-TUI commands work on Windows without `termios`. On non-TTY streams or when `E3_NO_INPUT` is set, bare `e3` prints help and exits `0`. All domain query commands live under `e3 get ...` (including `e3 get teaching ...`) and are strictly headless (static output or `--json`, no `--no-tui`). `--no-input`, truthy `E3_NO_INPUT`, `--json`, or non-TTY `stdin`/`stdout` disables all interactive prompts and selectors. Interactive menus and live archive progress write to `stderr`; `--json` remains a single machine-readable payload on `stdout`.
- **Human-readable ID hiding**: Non-JSON views hide internal numeric IDs and resolve course/assignment names when available (numeric fallback); `--json` retains all IDs unchanged.
- **Test-zone exclusion**: `ICT.0112-NN` courses are excluded by default unless `--include-test-zone` is passed.
- **Archive setup wizard**: `e3 archive init` walks interactive users through site login (with opt-in password saving for unattended background refresh), output directory, and numbered course exclusions, writing `~/.config/e3-sdk/archive.toml` (or `--config`). `e3 config show` and `e3 config edit` inspect or open that file in `$VISUAL`/`$EDITOR` and validate it on exit. See `_cli_archive_init.md`.
- **Archive confirmation**: In interactive TTY sessions, `e3 archive` displays a preflight summary on `stderr` and asks `Proceed with archive? [y/N]` before creating the output directory, acquiring the lock, or contacting the server; `-y`/`--yes`, `--json`, `--no-input`, `E3_NO_INPUT`, and non-TTY streams bypass the prompt.
- **Config precedence**: With `e3 archive --config <toml>`, repeated `--course-id`/`--course` replaces the configured allowlist, `--exclude-course-id`/`--exclude-course` adds exclusions (which always take precedence), and other explicit CLI flags override matching TOML settings. When `--config`, `--output`, and `--no-env-file` are all omitted, `e3 archive` loads `~/.config/e3-sdk/archive.toml` if present and guards the resolved `output_dir` with a non-blocking `.e3-archive.lock` (exiting `0` if already held). See `archive/config.md` and `archive/lock.md`.
- **Local request cache**: Read-only WS calls pass through `_cli_cache.CachingMoodleClient` by default (`--no-cache` disables it; `e3 cache status` / `e3 cache clear` inspect and clear `~/.cache/e3-sdk/cache.db`).
- **Background scheduling**: `e3 schedule install|status|uninstall` registers native user-level schedules (`systemd --user`, `launchd`, or `schtasks`) calling `e3 archive --yes --quiet` via the absolute `e3` executable path. See `_cli_schedule.md`.
- **Self-update & update check**: `e3 update` checks or upgrades `uv tool` Git installs (`--check`, `--ref`, `--reinstall`, `--json`). Interactive (TTY, non-`--json`/`--quiet`/`--no-input`) invocations run a non-blocking, 24h-cached Git Smart HTTP ref check and emit a notice on `stderr` or in the TUI header; set `E3_NO_UPDATE_CHECK=1` to disable. See `_cli_update.md`.
