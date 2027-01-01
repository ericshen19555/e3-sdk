# `e3_sdk._cli_ui`

Optional terminal presentation layer for CLI commands and external archive runners.

## Design Decisions & Trade-offs

- **Optional Rich dependency**: Rich is loaded only when installed and used only on TTY streams; redirected output, machine-readable streams, and installations without the `[cli]` extra fall back to plain text.
- **Shared semantic theme**: Consumes `DEFAULT_THEME` and `no_color_active()` from `_cli_theme` so color roles and `no-color.org` suppression semantics stay consistent across CLI and TUI output. Status columns in Rich TTY tables (`mail`, `assignments`, `quizzes`, `grades`, `submissions`) and live archive log lines (`skip` / `✓`) apply semantic status styling while keeping plain-text fallback output untouched.
- **Shared status renderer**: `render_message` centralizes success, note, warning, and error formatting so ANSI styling never leaks into non-TTY output while preserving stdout/stderr contracts. `render_onboarding` renders the first-run welcome panel (plain text on non-TTY or without Rich) directing users to both `e3 login`/`e3 sso` for the TUI and `e3 -h` for headless CLI commands.
- **Lazy archive import**: The archive runner is imported only when the archive UI is invoked.
- **Thread-safe live progress**: Live archive display writes to `stderr`, serializes events emitted concurrently by download workers, resets byte progress on retries, and preserves existing event callbacks.
- **ID hiding in human views**: Non-JSON tables omit internal numeric database IDs and display resolved course/assignment names when available (falling back to numeric IDs). Only human-readable site slugs (`--site <id>`) remain visible; `--json` retains all IDs.
