# `e3_sdk._cli_schedule`

Cross-platform OS scheduler management for `e3 schedule install|status|uninstall`.

## Design Decisions & Trade-offs

- **Stdlib-only backends**: Generates and manages native user-level schedules without external dependencies: `systemd --user` on Linux (with a crontab fallback message when `systemctl` is unavailable), `launchd` LaunchAgent plists on macOS (`plistlib`), and Task Scheduler (`schtasks`) on Windows.
- **Absolute executable path**: Resolves `e3` via `shutil.which("e3")` at install time so scheduled jobs do not depend on interactive shell `PATH` configuration.
- **Non-interactive flags**: Always invokes `e3 archive --yes --quiet` (and forwards explicit `--config` / `--env-file` paths resolved to absolute paths), relying on `.e3-archive.lock` for overlap protection.
- **Polite interval bounds**: Enforces `5m <= interval <= 7d` to prevent accidental high-frequency polling against university Moodle servers.
