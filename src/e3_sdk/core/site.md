# `e3_sdk.core.site`

URL normalization, joining, origin extraction, and same-site checks for Moodle deployments (including subdirectories).

## Upstream EM3 Origin

Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/site.ts`

## Design Decisions & Trade-offs

- **Strict validation**: Rejects query strings, fragments, and embedded credentials with `InvalidSiteError` instead of silently stripping them.
- **HTTPS-only**: Enforces HTTPS with no localhost HTTP exception.
- **Headless core**: Drops UI localization and `siteName()` logic.
- **Canonical comparisons**: Lowercases hostnames, normalizes default port `:443`, validates `target.port` (returning `False` on malformed ports), and requires matching origin + normalized subdirectory path prefix (via `posixpath.normpath`) in `is_same_site`. Root-relative URLs (leading `/`) must stay within the base path prefix, while non-root relative URLs resolve against `base_url` and stay allowed.

## Moodle 4.5 Quirks

- Users often paste login URLs (`.../login/index.php`, `.../login/token.php`), `/index.php`, or dashboard URLs (`.../my/`); those suffixes are stripped automatically.
- Subdirectory deployments like `https://moodle.nutn.edu.tw/moodle` retain their `/moodle` prefix.
