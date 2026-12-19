# `e3_sdk.cli`

Headless `argparse`-based CLI entrypoint installed as the `e3` command (no extra CLI framework dependencies).

## Subcommands

- `e3 sites`: lists built-in Taiwan university Moodle presets (`sso-only` and mail plugin flags).
- `e3 login`: exchanges username/password via `/login/token.php` and prints the token (or JSON with user info).
- `e3 sso`: prints the SSO launch URL, verifies the returned callback URL (paste or `--listen`), and prints the token.
- `e3 courses`: lists enrolled courses with parsed semester/code archive paths (`ICT.0112-NN` excluded unless `--include-test-zone`).
- `e3 archive`: runs `CourseArchiver` with bounded concurrency (`--workers 4`), incremental `updates_since` state (`--full` to bypass), and batched `[course](type): msg` Git commits (`--no-git` to disable).
- `e3 ws <wsfunction> [key=value ...]`: direct read-only Web Service caller (replaces `scripts/e3-ws.py` with `assert_read_only` protection).
- `e3 mail`: lists internal mail index without opening messages (preserves server-side unread state).
- `e3 calendar`: lists unsubmitted action events or upcoming calendar view (with base64 images stripped).

## Environment Variables

- `E3_SITE`: default site preset ID (fallback: `nycu`).
- `E3_TOKEN`: Moodle mobile token (preferred over passwords).
- `E3_USERNAME` / `E3_PASSWORD`: credentials for `login` or automatic token exchange.

## Safety

- Every command constructs `MoodleClient(..., read_only=True)`.
- `e3 ws` explicitly validates `assert_read_only(wsfunction)` before creating a client or making network requests.
