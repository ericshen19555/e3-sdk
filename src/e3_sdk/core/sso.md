# `sso.py`

## Purpose
Stateless Moodle mobile SSO helpers (passport generation, launch URL building, callback decoding and MD5 signature verification), optional browser cookie extraction, and a temporary loopback callback listener.

## Public API
- `generate_passport() -> str`: Generates a random 32-hex-char passport using `secrets.token_hex(16)`.
- `build_sso_launch_url(base_url, passport, service="moodle_mobile_app", urlscheme="moodlemobile", *, oauthsso=None, confirmed=True) -> str`: Builds `admin/tool/mobile/launch.php?...`.
- `parse_sso_callback(callback_url, base_url, passport) -> dict[str, str]`: Decodes base64/base64url token payloads, verifies `md5(normalized_base_url + passport)` using `hmac.compare_digest`, and returns `{"token", "passport_hash"}` (plus `"privatetoken"` when present).
- `load_session_cookies(base_url, browser=None) -> dict[str, str]`: Lazily imports `browser_cookie3` and returns domain-scoped cookies; raises `ImportError` pointing to `uv sync --extra cookies` if missing.
- `SsoCallbackServer`: Context manager hosting a temporary loopback HTTP server that captures one callback request (ignoring `/favicon.ico`).
- `listen_for_sso_callback(host="127.0.0.1", port=0, timeout=180.0) -> tuple[str, int]`: Convenience wrapper returning `(callback_url, bound_port)`.

## Upstream EM3 Origin
Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/sso.ts`

## Key Differences
- Uses Python stdlib `hashlib.md5` and `hmac.compare_digest` instead of EM3's inline JS MD5 implementation.
- Drops browser `localStorage` and `navigator.registerProtocolHandler`.
- Supports both standard base64 and base64url, missing padding, and `+` decoded as spaces.
- Preserves optional `privatetoken` (3rd `:::` segment) when Moodle includes it.

## Moodle 4.5 Edge Cases
- Moodle signs SSO launch tokens with `md5(wwwroot + passport)` where `wwwroot` has no trailing slash (matching `normalize_base_url()`).
- URL-encoded or query-parsed callbacks often turn `+` characters inside base64 payloads into spaces; `parse_sso_callback()` restores them before decoding.
- Some schools (e.g., CCU) only support SSO via `oauthsso=1` and disallow password logins.
