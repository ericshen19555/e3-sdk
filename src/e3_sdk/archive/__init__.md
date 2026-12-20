# `e3_sdk.archive`

Upper-level archival package layered cleanly on top of `e3_sdk.core` and `e3_sdk.domains`.

- `html_md.py`: HTML cleanup, bare URL linkification, embedded pluginfile extraction, and Markdown rendering.
- `downloader.py`: bounded concurrent streaming file downloader (`max_workers=4` default) with atomic writes and filename collision handling.
- `git_sync.py`: Git repository wrapper producing batched `[course](type): msg` commits.
- `exporter.py`: incremental course archiver writing structured Markdown, JSON metadata, downloaded assets, and explicit `mod_supervideo` skip records.

- `policy.py`: course allowlist and exclusion rules.
- `config.py`: validated TOML settings for archive runs.
- `paths.py`: archive-owned course directory layout.
