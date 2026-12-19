# `e3_sdk.archive.downloader`

Download tasks may specify a remote `modified_time` in Unix seconds. Existing files with a different timestamp are refreshed, and successful downloads retain the remote timestamp. Without a timestamp, the downloader uses the existing size-based behavior.

Bounded-concurrency streaming downloader for large Moodle assets (videos up to several hundred MB, slides, attachments, and embedded images).

## Public API

- `DownloadTask(url, dest_path, expected_size=None, label=None)`: immutable download descriptor.
- `DownloadResult(task, status, bytes_written=0, error=None)`: outcome (`"downloaded"`, `"skipped"`, or `"failed"`).
- `resolve_collision_free_paths(tasks) -> list[DownloadTask]`: sanitizes basenames for Windows/macOS and appends ` (1)`, ` (2)` on case-insensitive collisions inside the same directory.
- `ConcurrentDownloader(client, max_workers=4, skip_existing=True, max_retries=2, chunk_size=1 MiB)`: streams downloads via `client.download_stream()` using `ThreadPoolExecutor`.

## Notes

- Defaults to `max_workers=4` to avoid overloading university Moodle servers.
- Uses `expected_size` (when provided by Moodle) to skip already-complete files during incremental runs without re-downloading large videos.
- Relies on `MoodleClient.download_stream()` for `/pluginfile.php` -> `/webservice/pluginfile.php` rewriting, token injection, atomic `.part` writes, and HTTP 200 JSON error detection.
