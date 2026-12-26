# `e3_sdk.archive.git_sync`

Local Git version-control wrapper producing batched `[course](type): msg` commits for course archives.

## Design Decisions & Trade-offs

- **Stdlib-only subprocess**: Uses Python's `subprocess` module with no extra Git libraries, and never pushes to remotes automatically.
- **Defensive repo initialization**: `init_if_needed` initializes `main` and writes a safe `.gitignore` excluding `*.part`, tokens, and `.env*`.
- **NUL-delimited status parsing**: Parses `git status --porcelain=v1 -z -uall` to preserve Unicode and special-character paths accurately and record destination paths for renames/copies.
- **Literal path staging**: Stages and commits only literal batch paths (avoiding pathspec glob expansion), skips empty diffs, and leaves unrelated staged index entries untouched.
- **Structured commit subjects**: Formats `[course](type): msg` by sanitizing brackets/newlines, capping length, and optionally localizing change types to Traditional Chinese (`"zh"`) or keeping English (`"en"`).
