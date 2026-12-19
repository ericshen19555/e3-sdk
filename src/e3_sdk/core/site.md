# `site.py`

## Purpose
URL normalization, joining, origin extraction, and same-site checking for Moodle installations (including subdirectory installs).

## Public API
- `normalize_base_url(raw) -> str`: Enforces HTTPS, strips trailing slashes and entry-page suffixes (`/login/index.php`, `/login/token.php`, `/my`, `/index.php`), preserves subdirectory paths (e.g., `/moodle`), and rejects query strings, fragments, and embedded credentials with `InvalidSiteError`.
- `join_site_url(base_url, path) -> str`: Appends an endpoint path to the normalized base URL.
- `extract_origin(base_url) -> str`: Returns `scheme://host[:port]` without path.
- `is_same_site(url, base_url) -> bool`: Returns `True` if `url` is relative or shares the same origin and subdirectory path prefix.

## Upstream EM3 Origin
Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/site.ts`

## Key Differences
- Strictly rejects query strings and fragments instead of silently stripping them.
- Strictly enforces HTTPS (no localhost HTTP exception).
- Drops UI localization / `siteName()` logic (core SDK is UI-free).
- Normalizes default port `:443` and lowercases hostnames for reliable comparisons.

## Moodle 4.5 Edge Cases
- Users often paste login URLs (`.../login/index.php`) or dashboard URLs (`.../my/`); those suffixes are stripped automatically.
- Subdirectory deployments like `https://moodle.nutn.edu.tw/moodle` retain their `/moodle` prefix.
