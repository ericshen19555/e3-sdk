# `e3_sdk.core.sso`

Stateless Moodle mobile SSO helpers, optional browser cookie extraction, and a temporary loopback callback listener.

## Upstream EM3 Origin

Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/sso.ts`

## Design Decisions & Trade-offs

- **Stdlib crypto**: Uses `hashlib.md5` and `hmac.compare_digest` instead of EM3's inline JS MD5 implementation, and drops browser `localStorage` / `navigator.registerProtocolHandler`.
- **Lenient callback decoding**: Accepts both standard base64 and base64url, restores missing padding, and preserves optional `privatetoken` (the 3rd `:::` segment) when present.
- **Optional cookie dependency**: Imports `browser_cookie3` lazily inside `load_session_cookies`, raising an `ImportError` pointing to `uv sync --extra cookies` when absent.
- **Anchored token parsing**: `_TOKEN_PARAM_RE` requires a delimiter boundary (`^`, `?`, `&`, `:`, or `/`) before `token=` so query parameters like `other_token=` are not mistaken for the Moodle token.
- **Loopback listener hygiene**: `SsoCallbackServer` captures only the first request carrying a `token=` parameter, returns `204` for `/favicon.ico`, non-token browser probes (e.g., `/apple-touch-icon.png`), and subsequent requests so the captured token cannot be overwritten, and tracks `_started`/`_closed` flags so `close()` before `start()` never hangs in `BaseServer.shutdown()`.

## Moodle 4.5 Quirks

- Moodle signs SSO launch tokens with `md5(wwwroot + passport)` where `wwwroot` has no trailing slash (matching `normalize_base_url()`).
- URL-encoded or query-parsed callbacks often turn `+` characters inside base64 payloads into spaces; `parse_sso_callback()` restores them before decoding.
- Some schools (e.g., CCU) only support SSO via `oauthsso=1` and disallow password logins.
