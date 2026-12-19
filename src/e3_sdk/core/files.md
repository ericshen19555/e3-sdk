# `files.py`

## Purpose
Pure-stdlib helpers for Moodle pluginfile URL rewriting, token attachment, cross-platform filename sanitization/deduplication, extension-based media checks, and lightweight HTML link/text processing.

## Public API
- `rewrite_pluginfile_url(url, base_url=None) -> str`: Rewrites `/pluginfile.php/` to `/webservice/pluginfile.php/`, preserving subdirectory prefixes and query parameters; leaves cross-origin URLs untouched when `base_url` is supplied.
- `attach_token(url, token, base_url=None) -> str`: Rewrites first, then attaches or replaces a single `token=` query parameter without duplicating it and preserving params like `forcedownload=1`.
- `sanitize_filename(name, replacement="_") -> str`: Replaces Windows/macOS invalid chars (`<>:"/\|?*\x00-\x1f`), trims trailing dots/spaces, and prefixes reserved Windows device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`9`, `LPT1`–`9`).
- `deduplicate_filename(name, used) -> str`: Case-insensitive collision avoidance appending ` (1)`, ` (2)`, ... before the extension and updating `used`.
- `guess_extension(filename) -> str`: Lowercase extension without dot (ignoring dotfiles and dots in parent directories).
- `is_video_filename`, `is_image_filename`, `is_document_filename`, `is_archive_filename`: Extension-based predicates.
- `linkify_bare_urls(html_text) -> str`: Wraps bare HTTP(S) URLs in `<a>` tags while skipping existing `<a>...</a>` blocks and HTML tags/attributes.
- `strip_html_tags(text) -> str`: Extracts normalized plain text using stdlib `html.parser` (drops `<script>`/`<style>` contents).

## Upstream EM3 Origin
Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/files.ts`

## Key Differences
- No DOMPurify or browser `DOMParser`; uses Python stdlib only.
- Separates URL rewriting and token attachment from global client state.
- `linkify_bare_urls()` avoids double-wrapping URLs already inside HTML attributes or `<a>` tags.

## Moodle 4.5 Edge Cases
- Browser-session `/pluginfile.php/...?token=` returns a `303` redirect to the login page; always rewrite to `/webservice/pluginfile.php/`.
- Some WS `fileurl` values already carry `?forcedownload=1`, so `token=` must be appended with `&` via proper query parsing.
- Rich text (forum posts, folder/assign intros) embeds `/webservice/pluginfile.php/...` links without tokens and never uses `@@PLUGINFILE@@`.
- Moodle `mimetype` values are unreliable (`.f3d` -> `application/zip`, `.dxf` -> `text/plain`, `.py`/`.exe` -> `document/unknown`); always check extensions.
