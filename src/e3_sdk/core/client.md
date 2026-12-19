# `client.py`

## Purpose
Stateless, read-only-by-default Moodle REST API client with token login, batch calls via `tool_mobile_call_external_functions`, and atomic streaming downloads.

## Public API
- `MoodleClient(base_url, token=None, *, timeout=60.0, session=None, read_only=True, user_agent=None)`
- `MoodleClient.login(base_url, username, password, *, service="moodle_mobile_app", timeout=60.0, session=None, read_only=True, user_agent=None) -> MoodleClient`: POSTs to `/login/token.php`, checks HTTP 200 error payloads and missing tokens.
- `call(wsfunction, params=None) -> Any`: Enforces `assert_read_only()` when `read_only=True`, form-encodes params via `urlencode_moodle_params()`, POSTs to `/webservice/rest/server.php`, raises `AuthError` (`invalidtoken`/`requireloginerror`) or `MoodleError`.
- `call_many(requests_list) -> list[Any]`: Validates every inner function for read-only (blocking nested batch calls), returns `[]` for empty input, raises on the first item error.
- `call_many_safe(requests_list) -> list[dict[str, Any]]`: Same batch transport, returning `{"ok": True, "data": ...}` or `{"ok": False, "error": MoodleError}` per item so a single failing course does not abort a batch sync.
- `download_stream(fileurl, dest_path, *, chunk_size=1024*1024, progress_callback=None) -> int`: Rewrites and attaches token for same-site pluginfile URLs, sniffs HTTP 200 JSON error responses, streams to `<dest_path>.part`, and atomically replaces `dest_path`.
- `progress_callback(delta_bytes, total_bytes)` receives each written chunk size and the optional HTTP content length. `MoodleClient.SUPPORTS_PROGRESS` advertises support.
- `fetch_bytes(fileurl, *, max_bytes=None) -> bytes`: Fetches bytes with JSON error sniffing and optional size limit.
- `get_site_info() -> dict[str, Any]`: Convenience call for `core_webservice_get_site_info`.
- `with_token(token) -> MoodleClient`: Creates a new client instance sharing the same config and session.
- `close()`, `__enter__()`, `__exit__()`: Closes the underlying `requests.Session` only if owned by the client.

## Upstream EM3 Origin
Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/client.ts`
- `worker/moodle.ts`

## Key Differences
- Zero module-level globals (`currentBaseUrl`, `currentToken`, `onAuthLost` removed).
- Omits `uploadToDraft()` to maintain e3-sdk's strictly read-only contract.
- Enforces `guard.assert_read_only()` directly in `call()` and validates every inner call in `call_many()` / `call_many_safe()`.
- `call_many_safe()` returns structured error objects instead of collapsing failures to `null`.

## Moodle 4.5 Edge Cases
- Without a token (or with an expired token), `/webservice/pluginfile.php` responds with HTTP `200` and a JSON body (`missingparam` / `invalidtoken`) instead of `401`/`403`; `download_stream()` and `fetch_bytes()` inspect `Content-Type` and leading `{` bytes before saving.
- `tool_mobile_call_external_functions` expects each request's `arguments` field as a JSON-encoded string, with `settingfilter=1` and `settingfileurl=1`.
- Error objects inside `tool_mobile_call_external_functions` responses arrive with `error: true` and `exception` as a JSON string (or dict/plain text).
- Caller-supplied `requests.Session` instances are never closed by `MoodleClient.close()`.
