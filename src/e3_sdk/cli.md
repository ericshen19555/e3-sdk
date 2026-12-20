# `e3_sdk.cli`

Headless `argparse`-based CLI entrypoint installed as the `e3` command with optional Rich terminal output.

## Subcommands

- `e3 completion <bash|zsh|fish>`: prints a shell completion registration script.
- `e3 sites`: lists built-in Taiwan university Moodle presets (`sso-only` and mail plugin flags).
- `e3 login`: exchanges username/password via `/login/token.php` and prints the token (or JSON with user info).
- `e3 sso`: prints the SSO launch URL, verifies the returned callback URL (paste or `--listen`), and prints the token.
- `e3 courses`: lists enrolled courses with parsed semester/code archive paths (`ICT.0112-NN` excluded unless `--include-test-zone`).
- `e3 archive`: runs `CourseArchiver` with bounded concurrency (`--workers 4`), incremental `updates_since` state (`--full` to bypass), and batched `[course](type): msg` Git commits (`--no-git` to disable).
- `e3 ws <wsfunction> [key=value ...]`: direct read-only Web Service caller (replaces `scripts/e3-ws.py` with `assert_read_only` protection).
- `e3 mail`: lists internal mail index without opening messages (preserves server-side unread state).
- `e3 calendar`: lists unsubmitted action events or upcoming calendar view (with base64 images stripped).

## Shell completion

With `e3` on your PATH, load the script in the current shell.

```sh
# Bash
eval "$(e3 completion bash)"

# Zsh, after compinit
eval "$(e3 completion zsh)"

# Fish
e3 completion fish | source
```

Add the matching command to your shell startup file to enable it in future sessions. Completion covers commands, options, site IDs, mail folders and plugins, option choices, and archive output directories. It runs locally without credentials or network access.

## Environment Variables

- `E3_SITE`: default site preset ID (fallback: `nycu`).
- `E3_TOKEN`: Moodle mobile token (preferred over passwords).
- `E3_USERNAME` / `E3_PASSWORD`: credentials for `login` or automatic token exchange.

## Safety

- Every command constructs `MoodleClient(..., read_only=True)`.
- `e3 ws` explicitly validates `assert_read_only(wsfunction)` before creating a client or making network requests.

## Terminal output

Install the optional `[cli]` extra for Rich tables and live archive progress. Redirected output and installations without Rich use plain text. Mail and calendar accept `--json` for machine-readable output, and archive JSON remains a single summary object. Archive progress is written to stderr.

## Archive configuration

Use `e3 archive --config archive.toml` to load the `[archive]` table. Repeat `--course-id` to replace the configured allowlist and `--exclude-course-id` to add exclusions. Exclusions take precedence. Other explicitly supplied CLI flags override matching settings. See `archive/config.md` for supported keys.
