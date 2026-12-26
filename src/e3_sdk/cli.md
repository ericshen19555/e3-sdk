# `e3_sdk.cli`

Headless `argparse`-based CLI entrypoint installed as the `e3` command with optional Rich terminal output.

## Subcommands

- `e3 completion <bash|zsh|fish>`: prints a shell completion registration script.
- `e3 sites`: lists built-in Taiwan university Moodle presets (`sso-only` and mail plugin flags).
- `e3 login`: exchanges username/password via `/login/token.php` and saves the token and site by default. Use `--no-save` for a one-off login or `--print-token` to print only the token for a shell pipeline.
- `e3 sso`: completes the SSO callback flow and saves the token and site by default. Use `--no-save` or `--print-token` for one-off and shell use.
- `e3 auth status`: shows the selected site, env-file path, and whether a token/password is saved without revealing credential values.
- `e3 auth logout`: clears the saved token, username, and password while preserving site settings and unrelated env-file entries.
- `e3 browse [course]`: opens the Superfile-style interactive dual-pane browser over the full E3 virtual filesystem (`courses`, `announcements`, `grades`, `site_news`, `mail`, `calendar`), or directly inside a single course when provided. Supports `-o/--output` to set the default download directory.
- `e3 courses`: lists enrolled courses with parsed semester/code archive paths (`ICT.0112-NN` excluded unless `--include-test-zone`). On an interactive TTY, opens the filesystem browser unless `--no-tui` or `--json` is passed.
- `e3 archive`: runs `CourseArchiver` with bounded concurrency (`--workers 4`), incremental `updates_since` state (`--full` to bypass), and batched `[course](type): msg` Git commits (`--no-git` to disable).
- `e3 ws <wsfunction> [key=value ...]`: direct read-only Web Service caller (replaces `scripts/e3-ws.py` with `assert_read_only` protection).
- `e3 mail`: lists internal mail index without opening messages (preserves server-side unread state).
- `e3 calendar`: lists unsubmitted action events or upcoming calendar view (with base64 images stripped).
- `e3 news`: lists site-wide announcements (`forumid=1`) with optional `--posts`, `--limit`, `--include-expired`, `--all-pages`, and `--json`.
- `e3 materials [course]`: lists course materials, links, pages, and skipped `mod_supervideo` entries (`--pages` also fetches Moodle page bodies). Accepts a numeric course ID, a case-insensitive subsequence query, or opens an interactive course selector when omitted on a TTY.
- `e3 announcements [course]`: lists announcements across all enrolled courses newest-first when `course` is omitted, or for a single course when provided. Supports `--short` (compact one-line `git log --oneline`-style output), `--qa`, `--posts`, `--include-expired`, `--all-pages`, `--topic [QUERY]` (interactive when ambiguous), and `--discussion-id`.
- `e3 assignments [course]`: lists assignments and submission status (`--no-status` skips status lookups).
- `e3 quizzes [course]`: lists course quizzes and optional `--attempts`, or shows a read-only attempt review via `--review [ATTEMPT_ID|QUIZ]` (accepts numeric attempt IDs directly, quiz name queries, or interactive selection; never calls `mod_quiz_get_attempt_data`).
- `e3 grades [course]`: shows cross-course overview grades when `course` is omitted, or per-course grade items when provided (`--no-hidden`, `--include-categories`).
- `e3 teaching courses`: lists courses where the account has teaching permissions.
- `e3 teaching roster [course]`: lists enrolled course roster (teacher/TA role).
- `e3 teaching submissions [course] [assignment]`: lists assignment submission bundle (`--with-statuses` fetches per-student status details); accepts an assignment ID or name query and selects interactively when omitted on a TTY.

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

## Environment Variables & Config File

- `E3_ENV_FILE`: override the env config file path (default: `~/.config/e3-sdk/env`; overridden by `--env-file`).
- `E3_SITE`: default site preset ID (fallback: `nycu`).
- `E3_URL`: custom HTTPS Moodle base URL.
- `E3_TOKEN`: Moodle mobile token (preferred over passwords).
- `E3_USERNAME` / `E3_PASSWORD`: credentials for `login` or automatic token refresh.

All site/auth subcommands accept `--env-file <PATH>`, `--no-env-file`, and `--no-input` (or `E3_NO_INPUT=1`). Precedence is `CLI flags > os.environ > env file > default (nycu)`.

Passing `--no-input`, setting `E3_NO_INPUT=1`, passing `--json`, or running with a non-TTY `stdin`/`stdout` disables all interactive prompts, selection menus, and the interactive filesystem browser across `login`, `sso`, `browse`, and query commands. Pass `--no-tui` to force static output on a TTY, or `-o/--output <DIR>` to set the default download directory for the browser.

`e3 login` and `e3 sso` save `E3_TOKEN` and site selection by default. `--print-token` disables all persistence and writes only the token to stdout; `--no-save` authenticates without persisting. Use `e3 auth status` to inspect saved state and `e3 auth logout` to clear token, username, and password.

When no explicit `--token` / `os.environ["E3_TOKEN"]` is set, the env file is enabled, the site is not `sso_only`, and both username and password are available, `e3` automatically calls `MoodleClient.login()` on a missing token or `AuthError`, atomically writes the refreshed `E3_TOKEN` back with mode `0600`, and retries once. A password typed interactively may be saved only after the user opts in; it is stored as plaintext. See `_cli_env.md` for details.

Examples:

```sh
# Interactive login; save token for later commands
e3 login --site nycu --username YOUR_ID
e3 courses

# Script-friendly token output with no local persistence
token=$(e3 login --site nycu --username YOUR_ID --print-token)
E3_TOKEN="$token" e3 courses --no-env-file
```

## Safety

- Every command constructs `MoodleClient(..., read_only=True)`.
- `e3 ws` explicitly validates `assert_read_only(wsfunction)` before creating a client or making network requests.

## Terminal output

Install the optional `[cli]` extra for Rich tables, live archive progress, and colored status messages. Success, note, warning, and error messages use Rich styling only on TTY streams; redirected output and installations without Rich use plain text. New CLI features should use the shared message renderer and preserve stdout/stderr and JSON/pipeline output contracts. Mail and calendar accept `--json` for machine-readable output, and archive JSON remains a single summary object. Archive progress is written to stderr.

Non-JSON views hide internal-only numeric IDs and resolve course/assignment names for `grades` overview and course-scoped titles via `get_enrolled_courses` / `get_course_assignments` when available (with numeric fallback). `--json` output retains all IDs unchanged.

## Archive configuration

Use `e3 archive --config archive.toml` to load the `[archive]` table. Repeat `--course-id` or `--course` to replace the configured allowlist and `--exclude-course-id` or `--exclude-course` to add exclusions. Exclusions take precedence. Other explicitly supplied CLI flags override matching settings. See `archive/config.md` for supported keys.
