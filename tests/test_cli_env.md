# `tests/test_cli_env.py`

Unit tests for `e3_sdk._cli_env` and CLI env-file integration in `e3_sdk.cli`:

- `KEY=VALUE` parsing: comments, blank lines, quote stripping on non-password fields, and verbatim `E3_PASSWORD` preservation.
- Precedence: CLI flags > `os.environ` > env file > default (`nycu`).
- Path handling: silent skip for missing default path, error on missing explicit `--env-file` / `E3_ENV_FILE`, and `--no-env-file` opt-out.
- Security: warning on `stderr` when `E3_PASSWORD` is readable by group/others, atomic writes preserving comments/order with mode `0600`, and `0700` on newly created parent directories.
- Credential lifecycle helpers: consented plaintext password persistence and clearing token, username, and password while preserving site and unrelated entries.
- Interactive refresh: typed passwords can be saved after explicit consent; non-interactive refresh never prompts.
- `run_with_client`: cached token reuse, login on missing token, single retry + token persistence on `invalidtoken` / `requireloginerror` / `notloggedin`, no retry loop, non-auth error preservation, explicit token opt-out, and `sso_only` protection.
- Non-interactive safety: fails immediately instead of calling `getpass.getpass` when `stdin` is not a TTY.
- `e3 login --save` and `e3 sso --save`: persist only `E3_SITE`/`E3_URL` and `E3_TOKEN`, never `E3_PASSWORD`, and reject `--no-env-file`.
