# `e3_sdk`

Top-level package for the headless, read-only NYCU E3 & Moodle SDK.

## Design Decisions & Trade-offs

- **Lazy archive exports**: Legacy top-level archive exports are loaded on demand so importing `e3_sdk.core` or `e3_sdk.domains` never pulls in `e3_sdk.archive` (filesystem I/O, HTML-to-Markdown, downloader, or Git helpers).
