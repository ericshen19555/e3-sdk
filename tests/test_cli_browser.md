# `tests/test_cli_browser.py`

Unit tests for `_cli_vfs.py`, `_cli_browser.py`, and interactive TUI CLI dispatch in `cli.py`.

## Coverage

- Top-level workspace root covers all archive domains plus `calendar`.
- Materials VFS preserves `mod_supervideo` skip handling (`downloadable=False`, recorded in `ExportPlan.skipped`) and exports `.pdf`, `intro.md`, and `link.md`.
- Grades, announcements, assignments, quizzes (read-only review JSON), and read-safe mail index VFS builders and exporters.
- `BrowserState` navigation, cursor clamping, cross-directory multi-select, subsequence filtering, preview scrolling, wide preview, help overlay, and action dispatch.
- CLI dispatch routes `browse`, `grades`, `announcements`, and `materials` to `run_browser` on interactive TTYs while preserving `--no-tui` static fallback.
