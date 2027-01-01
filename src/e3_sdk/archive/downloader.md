# `e3_sdk.archive.downloader`

Bounded-concurrency streaming downloader for large Moodle assets (videos, slides, attachments, and embedded images).

## Design Decisions & Trade-offs

- **Conservative concurrency (`max_workers=4`)**: Defaults to 4 workers to avoid overloading university Moodle servers.
- **Timestamp-aware refresh with size fallback**: When a task specifies a remote `modified_time` (Unix seconds), existing files with a different timestamp are refreshed and successful downloads preserve the remote mtime. Without a timestamp, `expected_size` skips already-complete files during incremental runs.
- **Cross-platform collision safety**: Sanitizes basenames for Windows/macOS and appends ` (1)`, ` (2)` on case-insensitive collisions within the same directory.
- **Delegated transport guarantees**: Relies on `MoodleClient.download_stream()` for `/pluginfile.php` -> `/webservice/pluginfile.php` rewriting, token injection, atomic `.part` writes, HTTP 200 JSON error detection, and thread-local `requests.Session` isolation across worker threads (when `MoodleClient` owns its session).
- **Progress callback threading**: Optional progress callbacks may execute concurrently on worker threads. Legacy clients without `SUPPORTS_PROGRESS` still receive lifecycle events.
- **Cooperative cancellation & preview helper**: Accepts an optional `cancel_event` (forwarded to `download_stream` only when `SUPPORTS_CANCEL` is true) to abort queued tasks, active streams, and retry backoffs cleanly with `status="cancelled"`. Exports `would_skip_existing()` so confirmation views share the exact mtime/size skip check.
