# `e3_sdk._cli_download`

In-TUI download confirmation overlay, background transfer manager, and pure ANSI-friendly overlay renderers for `e3 open`.

## Design Decisions & Trade-offs

- **Dedicated module decoupled from `_cli_browser`**: Holds `DownloadConfirmState`, `DownloadJob`, `DownloadManager`, local directory Tab completion, and overlay row builders so `_cli_browser.py` stays focused on navigation and frame composition. Render helpers consume semantic style tokens from `_cli_theme` (including styled confirmation `Options:` toggles that degrade cleanly on narrow panes) and accept optional width/truncation/sanitization/style callbacks with stdlib defaults to avoid circular imports while matching the TUI's CJK/grapheme width rules.
- **Sequential job runner capped at 4 workers**: `DownloadManager` processes queued `DownloadJob`s sequentially on one dispatcher thread while each job runs `ConcurrentDownloader(max_workers=4)`, ensuring total concurrent requests to Moodle never exceed 4 even if multiple batches are queued.
- **Instant destination rebasing**: When the user edits `Destination:` inside the confirmation overlay, `rebase_export_plan()` updates relative paths immediately without re-querying Moodle APIs. If the user edits the path while planning is still in flight, the finished plan is rebased automatically on arrival.
- **Exact skip preview**: Uses `e3_sdk.archive.downloader.would_skip_existing()` so `EXISTS` / `OVERWRITE` labels match runtime skip behavior.
- **Cooperative cancellation & retry**: Every job and planning pass carries its own `threading.Event`. Retrying a failed job (`retry_failed`) enqueues only `failed` / `cancelled` entries as a new job without overwriting already completed files.
- **Bounded shutdown**: `DownloadManager.close()` signals all active planning passes and jobs to cancel and joins worker threads with a short timeout.
- **Selection race safety**: Each `DownloadJob` snapshots `used_selection` and `selected_ids` so the browser only clears `state.selected` if the job finished cleanly with the exact same selection still active.
