# Repository Guidelines

`e3-sdk` is a headless, strictly read-only Python SDK and CLI for NYCU E3 and compatible Moodle systems, built with `uv` and minimal dependencies (`requests`, `beautifulsoup4`; optional `browser-cookie3`).

## Layout & Decentralized Docs

Knowledge lives next to the code. Every non-trivial source module under `src/` and `scripts/` (skipping `tests/` and pure re-export `__init__.py` files) has a sibling `.md` file that captures **design decisions, trade-offs, upstream EM3 origins, and Moodle quirks**—not boilerplate API docs or line-by-line code summaries. **Always read a file's sibling `.md` before modifying the code** to preserve hidden constraints, and update it in the same commit whenever decisions or quirks change.

- `src/e3_sdk/core/`: stateless Moodle Core SDK (no DOM/UI/FS/Git coupling)
- `src/e3_sdk/domains/`: pure domain APIs and parsers returning normalized dicts/dataclasses
- `src/e3_sdk/archive/`: HTML-to-Markdown conversion, concurrent streaming downloads, archiver, and Git sync
- `src/e3_sdk/cli.py`: `e3` command-line entrypoint
- `scripts/sync_upstream.py`: tracks upstream EM3 whitelist diffs against `scripts/upstream_manifest.json`
- `tests/`: unit tests using stubbed transports (never mutate real E3)

## Rules

- **Language**: Use English for all code, comments, docs, and commit messages inside the repo. Only `README.zh-TW.md` is Traditional Chinese.
- **Read-only boundary**: All E3/Moodle calls must stay read-only. Never invoke write functions, preference saves, mark-read endpoints, submissions, quiz attempts, or `mod_quiz_get_attempt_data` (moves attempt pages). `mod_supervideo` exposes no source URL and only write WS functions; always skip it during archive.
- **Apache 2.0 & EM3 attribution**: Keep copyright notices, modification headers, and the pinned EM3 commit hash in every file adapted from EM3. Update `scripts/upstream_manifest.json` when syncing upstream changes.
- **Dependencies**: Keep dependencies minimal (`requests`, `beautifulsoup4`, optional `browser-cookie3`). Prefer Python stdlib over extra packages.
- **CLI terminal output**: New CLI features and user-facing status messages must adapt to the optional Rich UI: use shared presentation helpers for success, notes, warnings, and errors; keep a plain-text fallback for non-TTY streams or installations without Rich, and preserve stdout/stderr and machine-readable output contracts.
- **Archive commits**: Course archive repositories use `[course](type): msg` commit subjects and split multi-update syncs into batched commits.
- **Development commits**: Commit each completed small feature or fix separately after running its relevant tests and `uv run mypy src`. Include the corresponding sibling documentation in the same commit.
- **Regression tests**: After fixing a bug, review the existing test structure and integrate regression coverage into a relevant test where appropriate. Add a standalone test when the case is independent.
- **Boundary-only mocking**: Mock only external boundaries (network transport, filesystem, `os.environ`, TTY/PTY) rather than internal helpers (such as `is_no_input` or `is_interactive`). If mocking an internal function is unavoidable, use `autospec=True` / `create_autospec` so signature mismatches fail fast.
- **Secrets**: Never commit `.env.local`, tokens, passwords, or real personal course data (`ICT.0112-NN` test-zone courses).

## Common Commands

```sh
uv sync --extra dev          # install runtime + test deps
uv run pytest                # run unit tests
uv run mypy src              # run static type checks
uv run python scripts/sync_upstream.py --check
uv run e3 --help
```
