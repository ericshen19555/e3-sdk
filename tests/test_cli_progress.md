# CLI progress tests

Covers streaming byte callbacks, legacy downloader clients, retry and course events, JSON flags, plain summaries, and optional Rich rendering using local stubs.

The archive runner is patched at its implementation module to preserve lazy UI imports.

- CLI status rendering: colored Rich warnings on TTY streams and plain-text warning fallback when the stream is redirected.
