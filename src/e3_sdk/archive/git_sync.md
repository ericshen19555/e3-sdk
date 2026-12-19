# `e3_sdk.archive.git_sync`

Manages local Git version control for course archives so changes can be inspected via `git log` and `git diff`.

## Public API

- `PendingCommit(course, change_type, message, paths)`: describes one logical commit batch.
- `format_commit_subject(course, change_type, message, max_len=120) -> str`: formats `[course](type): msg`, sanitizing brackets/newlines and bounding length.
- `localize_change_type(change_type, locale="zh") -> str`: maps internal categories (`materials`, `announcements`, `assignments`, `quizzes`, `grades`, `mail`, `site_news`) to Traditional Chinese labels (`教材`, `公告`, `作業`, etc.) or keeps English.
- `GitArchive(repo_dir)`:
  - `init_if_needed() -> bool`: initializes `git init -b main` and writes a safe `.gitignore` (excludes `*.part`, tokens, `.env*`).
  - `changed_paths() -> list[str]`: parses NUL-delimited `git status --porcelain=v1 -z -uall` output, preserving Unicode and special characters and returning destination paths for renames and copies.
  - `commit_batch(pending) -> str | None`: stages only the literal batch paths and skips empty diffs. Path pattern characters in filenames are preserved.
  - `commit_all_grouped(groups) -> list[str]`: emits one commit per update batch.
  - `commit_remaining(...) -> str | None`: commits leftover metadata files such as `.e3-archive-state.json`.

## Notes

- Uses only Python stdlib `subprocess` (no extra Git libraries).
- Never pushes to remotes automatically.
