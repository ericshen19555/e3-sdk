# `e3_sdk.core.files`

Pure-stdlib helpers for Moodle pluginfile URL rewriting, token attachment, cross-platform filename safety, and lightweight HTML text handling.

## Upstream EM3 Origin

Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/files.ts`

## Design Decisions & Trade-offs

- **Stdlib only**: Drops DOMPurify and browser `DOMParser` in favor of Python stdlib (`html.parser`, `urllib.parse`).
- **Decoupled from client state**: Separates URL rewriting and token attachment from global client state; cross-origin URLs are left untouched when `base_url` is supplied.
- **Cross-platform filename safety**: `sanitize_filename` strips Windows/macOS invalid chars, trailing dots/spaces, and prefixes reserved Windows device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`9`, `LPT1`–`9`). `deduplicate_filename` resolves case-insensitive collisions with ` (1)`, ` (2)`.
- **Idempotent linkification**: `linkify_bare_urls()` skips URLs already inside HTML attributes or `<a>` tags to prevent double-wrapping.

## Moodle 4.5 Quirks

- Browser-session `/pluginfile.php/...?token=` returns a `303` redirect to the login page; always rewrite to `/webservice/pluginfile.php/`.
- Some WS `fileurl` values already carry `?forcedownload=1`, so `token=` must be appended via proper query parsing without duplicating existing tokens.
- Rich text (forum posts, folder/assignment intros) embeds `/webservice/pluginfile.php/...` links without tokens and never uses `@@PLUGINFILE@@`.
- Moodle `mimetype` values are unreliable (`.f3d` -> `application/zip`, `.dxf` -> `text/plain`, `.py`/`.exe` -> `document/unknown`); always classify by filename extension (ignoring dotfiles and dots in parent directories).
