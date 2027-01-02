# `e3_sdk.core.client`

Stateless, read-only-by-default Moodle REST API client with token login, batch calls, and atomic streaming downloads.

## Upstream EM3 Origin

Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/client.ts`
- `worker/moodle.ts`

## Design Decisions & Trade-offs

- **Zero module-level globals**: Removes EM3's `currentBaseUrl`, `currentToken`, and `onAuthLost` singletons so multiple sites/tokens can coexist safely.
- **Strictly read-only by default**: Omits `uploadToDraft()`, enforces `guard.assert_read_only()` inside `call()`, and validates every inner function in `call_many()` / `call_many_safe()` (blocking nested batch calls).
- **Structured batch failures**: `call_many_safe()` returns `{"ok": True, "data": ...}` or `{"ok": False, "error": MoodleError}` instead of collapsing failures to `null`, so a single failing course never aborts a batch sync. Both `call_many()` and `call_many_safe()` share `_decode_batch_item()`, which requires `dict` items, normalizes empty `data: ""` to `None`, and wraps malformed JSON as `MoodleError(errorcode="notmoodle")`. `call_many()` enforces exact response length; `call_many_safe()` pads missing trailing slots with `MoodleError(errorcode="notmoodle")` entries so fixed-length caller unpacking never crashes on truncated responses, and raises `MoodleError(errorcode="notmoodle")` if Moodle returns more responses than requested.
- **Atomic streaming downloads**: `download_stream()` writes to `<dest_path>.part` and atomically replaces `dest_path`, advertising progress-callback support via `MoodleClient.SUPPORTS_PROGRESS` and cooperative cancellation (`threading.Event`, unlinking `.part`) via `MoodleClient.SUPPORTS_CANCEL`.
- **Credential redaction in errors**: Network and HTTP error messages raised by `download_stream()`, `fetch_bytes()`, and `_call_unchecked()` redact `token`/`wstoken`/`privatetoken` query parameters and raw token/private-token strings to prevent credential leaks in logs and tracebacks.
- **Explicit browser auto-login helper**: `login()` retains optional `privatetoken` on `MoodleClient.private_token`, and `get_autologin_url()` calls `tool_mobile_get_autologin_key` explicitly through `_call_unchecked(..., timeout=...)` (without mutating `self.timeout` or weakening `call()`'s read-only guard). External URLs pass through untouched, and server-returned `autologinurl` values are accepted only when same-site.
- **Session ownership & thread safety**: When `MoodleClient` owns its session (`session=None`), the init thread keeps the primary `self._session` and each worker thread lazily gets a thread-local `requests.Session` (copying headers and cookies under a lock) so concurrent calls avoid shared `CookieJar` races. All owned sessions are tracked and closed by `MoodleClient.close()` (which resets the thread-local container). Caller-supplied `requests.Session` instances are reused directly across threads without cloning and are never closed by `MoodleClient.close()`.

## Moodle 4.5 Quirks

- Without a token (or with an expired token), `/webservice/pluginfile.php` returns HTTP `200` with a JSON body (`missingparam` / `invalidtoken`) instead of `401`/`403`; `download_stream()` and `fetch_bytes()` sniff `Content-Type` and leading `{` bytes before saving.
- `tool_mobile_call_external_functions` expects each request's `arguments` field as a JSON-encoded string, with `settingfilter=1` and `settingfileurl=1`.
- Error objects inside `tool_mobile_call_external_functions` responses arrive with `error: true` and `exception` as a JSON string (or dict/plain text).
- `tool_mobile_get_autologin_key` checks `core_useragent::is_moodle_app()` and rejects requests lacking `MoodleMobile` in `User-Agent` with `errorcode=apprequired`; `get_autologin_url()` supplies `Mozilla/5.0 MoodleMobile` when `self.user_agent` does not already include `MoodleMobile`.
