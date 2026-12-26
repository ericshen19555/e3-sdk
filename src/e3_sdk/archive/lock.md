# `e3_sdk.archive.lock`

Cross-platform non-blocking exclusive lock scoped to an archive output directory.

## Design Decisions & Trade-offs

- **Output-dir scoping**: Places `.e3-archive.lock` inside `output_dir` rather than a global `/tmp` path so independent archive directories (including future multi-profile setups) can run concurrently without blocking each other.
- **Stdlib-only locking**: Uses `fcntl.flock(..., LOCK_EX | LOCK_NB)` on POSIX and `msvcrt.locking(..., LK_NBLCK, 1)` on Windows with no extra dependencies.
- **No unlink on release**: Intentionally keeps the lock file in place on release to avoid the classic POSIX `flock` unlink race where a third process creates a new inode while another still holds the old one.
