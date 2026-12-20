# `e3_sdk`

Top-level package for the headless, read-only NYCU E3 & Moodle SDK.

## Layers

- `e3_sdk.core`: stateless Moodle HTTP/REST client, PHP form encoding, site normalization, SSO/cookies, file URL rewriting, and read-only guard.
- `e3_sdk.domains`: pure API wrappers and parsers for courses, materials, assignments, announcements, grades, quizzes, mail, teaching, timetable, and notifications.
- `e3_sdk.archive`: HTML-to-Markdown conversion, concurrent streaming downloads, incremental course exporter, and Git sync.
- `e3_sdk.cli`: `e3` CLI entrypoint.

Legacy top-level archive exports are loaded on demand. Importing Core or Domains does not load the archive package.
