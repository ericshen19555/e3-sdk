# `e3_sdk._cli_env`

CLI-only env file loading, atomic `E3_TOKEN` persistence, and automatic relogin on authentication errors. This module keeps all filesystem and credential state out of `e3_sdk.core` and `e3_sdk.domains`.

## API

- `default_env_path()`: returns `~/.config/e3-sdk/env`.
- `parse_env_text(text)`: parses `KEY=VALUE` lines without shell expansion. `E3_PASSWORD` is preserved verbatim (no quote or special-character stripping); other keys strip surrounding whitespace and one matching pair of quotes.
- `load_env_file(path)`: reads and parses an env file, emitting a warning to `stderr` if `E3_PASSWORD` is present and the file mode allows group/other access (`mode & 0o077 != 0`); warnings use the shared Rich-aware CLI message renderer.
- `resolve_env_path(args, *, require_explicit_exists=True)`: honors `--no-env-file`, `--env-file`, `E3_ENV_FILE`, and default path fallback. Missing default paths are silently ignored; missing explicit paths raise `E3Error`.
- `resolve_config(args, *, require_explicit_exists=True)`: resolves site, credentials, and env metadata with precedence `CLI flags > os.environ > env file > default (nycu)`, plus booleans for credentials saved specifically in the env file.
- `update_env_file(path, updates)`: atomically replaces `path` via same-directory `tempfile.mkstemp`, `chmod 0600`, and `os.replace`. New parent directories are created with mode `0700`. Comments, blank lines, and untouched keys keep their order.
- `save_login_token(args, config, token)`: saves `E3_TOKEN` and `E3_SITE` (or `E3_URL`) when persistence is enabled.
- `save_password(path, password, username=None)`: stores a password and associated username explicitly approved by an interactive user as plaintext using the private atomic env-file writer.
- `offer_password_save(config, username, password, *, interactive)`: prints the plaintext-storage warning through the Rich-aware message renderer and asks for opt-in only when interactive local storage is enabled; does not copy process environment passwords by itself.
- `clear_saved_credentials(path)`: removes `E3_TOKEN`, `E3_USERNAME`, and `E3_PASSWORD` while preserving site settings and unrelated entries.
- `run_with_client(args, fn)`: runs `fn(client)` with a read-only `MoodleClient`. Stored credentials refresh automatically; an interactive user with a username and no password is prompted on missing/expired tokens and can opt in to saving the typed password.

## Safety

- Explicit `--token` or `os.environ["E3_TOKEN"]` disables automatic relogin and never modifies the env file.
- Non-authentication errors propagate without touching `E3_TOKEN`.
- `sso_only=True` sites never attempt password login and direct users to `e3 sso`.
- Non-interactive sessions (`not sys.stdin.isatty()`) fail immediately instead of prompting via `getpass`.
- Interactive password persistence is opt-in and plaintext. The env file uses mode `0600`; new parent directories use `0700`. `auth logout` removes saved token, username, and password.
