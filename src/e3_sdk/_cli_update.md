# `e3_sdk._cli_update`

Explicit `e3 update` command and non-blocking, cached update check for interactive CLI and TUI sessions.

## Design Decisions & Trade-offs

- **Standalone JSON cache (not `_cli_cache.py`)**: Stores a small JSON object at `~/.cache/e3-sdk/update-check.json` (honoring `XDG_CACHE_HOME`) with atomic temp-file + `os.replace` writes (`0o700` dir / `0o600` file). Keeping it separate from SQLite `cache.db` avoids coupling site/token-scoped Moodle WS caching, `e3 cache clear`, `e3 cache status`, and `--no-cache` to package update checks.
- **Git Smart HTTP ref discovery (not GitHub REST API)**: Sends a single `GET <repo>/info/refs?service=git-upload-pack` request and parses pkt-line frames directly in Python (no `git` binary required). Because `e3-sdk` is installed via Git URL and `pyproject.toml` version stays at `0.1.0`, comparing `HEAD` / requested ref SHA against PEP 610 `direct_url.json` (`vcs_info.commit_id`) is exact and avoids the 60 req/hr unauthenticated GitHub API rate limit on shared campus NATs.
- **Pinned and editable installs**: Editable checkouts (`dir_info.editable` or `file://`) skip remote checks and instruct users to run `git pull && uv sync`. Pinned commit-SHA revisions return no update target so users are not nagged.
- **TTL & error backoff**: Successful checks stay fresh for 24 hours (`CHECK_TTL_SECONDS`). Network/parse failures cache `ok=False` for 3 hours (`ERROR_BACKOFF_SECONDS`) so offline environments do not retry on every invocation. Any change to `local_commit` or `repo_url` automatically invalidates the cache.
- **Non-blocking & unattended suppression**: Disabled when `stderr` is not a TTY, `--json` / `--quiet` / `--print-token` / `--no-input` is passed, `E3_NO_INPUT` or `E3_NO_UPDATE_CHECK` is truthy, `[update] check = false` in `config.toml`, or the command is `completion`, `schedule`, or `update`. Interactive commands read cache synchronously and refresh on a daemon thread (`2.5s` timeout) only when stale; notices go exclusively to `stderr` or the TUI header badge.
- **Upgrade execution**: `e3 update` delegates upgrades to `uv tool upgrade e3-sdk` (or `uv tool install --upgrade e3-sdk[cli] @ git+<repo>@<ref>` when `--ref` is provided), passes through `--reinstall`, and clears `update-check.json` on success.

## Known Limitations

- **Minimal metadata**: Git Smart HTTP `info/refs` exposes only commit SHAs and ref names—no release notes, changelogs, or SemVer/breaking-change distinction.
- **Commit-level noise**: Any new commit on the tracked branch (including docs or chore commits) triggers an update notice.
- **Distribution assumptions**: Relies on a public HTTP(S) Git URL install with `direct_url.json` (`vcs_info.commit_id`); it does not cover private repos requiring auth or non-Git distributions (e.g., PyPI wheels, Homebrew). If distribution changes later, the check/upgrade functions here are the natural seam to revisit.
