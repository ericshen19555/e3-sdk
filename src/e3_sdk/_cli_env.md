# `e3_sdk._cli_env`

CLI-only env file loading, atomic `E3_TOKEN` persistence, and automatic relogin on authentication errors.

## Design Decisions & Trade-offs

- **Layer isolation**: Keeps all filesystem, credential, and request-cache wiring inside the CLI layer so `e3_sdk.core` and `e3_sdk.domains` remain stateless. `run_with_client` wraps `MoodleClient` in `CachingMoodleClient` (with `DiskCacheStore` when local env storage is enabled) unless `--no-cache` is passed.
- **Precedence & missing-path semantics**: Resolution order is `CLI flags > os.environ > env file > default (nycu)`. A missing default path (`~/.config/e3-sdk/env`) is silently ignored, whereas a missing explicit `--env-file` / `E3_ENV_FILE` raises `E3Error`.
- **No shell expansion**: `parse_env_text` parses `KEY=VALUE` literally without shell expansion. `E3_PASSWORD` is preserved verbatim (no quote or special-character stripping); other keys strip surrounding whitespace and one matching quote pair.
- **Atomic private writes**: Updates reject `\n` and `\r` in keys and values with `E3Error` before touching disk, then write via same-directory `tempfile.mkstemp`, `chmod 0600`, and `os.replace` while preserving comments, blank lines, and untouched key order. On POSIX, `_ensure_private_parent` applies mode `0700` when creating a new parent directory or when writing to the managed config directory (`~/.config/e3-sdk`), without chmodding pre-existing custom parent directories.
- **Permission warning**: On POSIX, emits a Rich-aware `stderr` warning when `E3_PASSWORD`, `E3_TOKEN`, and/or `E3_PRIVATE_TOKEN` is present in a file with group/other access (`mode & 0o077 != 0`).
- **Missing-credential error**: Raises `NotLoggedInError` (subclass of `E3Error`) when no credentials are available so interactive TUI entry points (`e3` / `e3 open`) can offer first-run onboarding while headless commands report an actionable `e3 login` / `e3 sso` message.
- **`E3_PRIVATE_TOKEN` preservation**: Saves `E3_PRIVATE_TOKEN` when login/SSO/relogin responses include a non-empty `privatetoken`, without overwriting an existing saved value when Moodle omits `privatetoken` on token reuse.

## Safety Invariants

- Explicit `--token` or `os.environ["E3_TOKEN"]` disables automatic relogin and never modifies the env file.
- Non-authentication errors propagate without touching `E3_TOKEN`.
- `sso_only=True` sites never attempt password login and direct users to `e3 sso`.
- Non-interactive sessions (`not is_interactive(args)`, covering `--no-input`, `E3_NO_INPUT`, `--json`, and non-TTY `stdin`/`stdout`) fail immediately instead of prompting via `getpass`.
- Interactive password persistence is opt-in plaintext (never copies process environment passwords automatically). `auth logout` removes saved `E3_TOKEN`, `E3_PRIVATE_TOKEN`, `E3_USERNAME`, and `E3_PASSWORD` while preserving site settings and unrelated entries.
