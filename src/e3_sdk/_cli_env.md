# `e3_sdk._cli_env`

CLI-only env file loading, atomic `E3_TOKEN` persistence, and automatic relogin on authentication errors. This module keeps all filesystem and credential state out of `e3_sdk.core` and `e3_sdk.domains`.

## API

- `default_env_path()`: returns `~/.config/e3-sdk/env`.
- `parse_env_text(text)`: parses `KEY=VALUE` lines without shell expansion. `E3_PASSWORD` is preserved verbatim (no quote or special-character stripping); other keys strip surrounding whitespace and one matching pair of quotes.
- `load_env_file(path)`: reads and parses an env file, emitting a warning to `stderr` if `E3_PASSWORD` is present and the file mode allows group/other access (`mode & 0o077 != 0`).
- `resolve_env_path(args, *, require_explicit_exists=True)`: honors `--no-env-file`, `--env-file`, `E3_ENV_FILE`, and default path fallback. Missing default paths are silently ignored; missing explicit paths raise `E3Error`.
- `resolve_config(args, *, require_explicit_exists=True)`: resolves site, credentials, and env metadata with precedence `CLI flags > os.environ > env file > default (nycu)`.
- `update_env_file(path, updates)`: atomically replaces `path` via same-directory `tempfile.mkstemp`, `chmod 0600`, and `os.replace`. New parent directories are created with mode `0700`. Comments, blank lines, and untouched keys keep their order.
- `save_login_token(args, config, token)`: saves only `E3_TOKEN` and `E3_SITE` (or `E3_URL`). Never writes `E3_PASSWORD`, and rejects `--save` with `--no-env-file`.
- `run_with_client(args, fn)`: runs `fn(client)` with a read-only `MoodleClient`. When no explicit token was provided, the env file is enabled, the site is not `sso_only`, and both username and password are available, it refreshes and persists `E3_TOKEN` on missing tokens or `AuthError` (`invalidtoken`, `requireloginerror`, `notloggedin`) and retries once.

## Safety

- Explicit `--token` or `os.environ["E3_TOKEN"]` disables automatic relogin and never modifies the env file.
- Non-authentication errors propagate without touching `E3_TOKEN`.
- `sso_only=True` sites never attempt password login and direct users to `e3 sso --save`.
- Non-interactive sessions (`not sys.stdin.isatty()`) fail immediately instead of prompting via `getpass`.
