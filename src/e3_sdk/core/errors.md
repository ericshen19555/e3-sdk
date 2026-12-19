# `errors.py`

## Purpose
Defines the exception hierarchy for `e3_sdk.core` and detects Moodle JSON error payloads returned inside HTTP 200 responses.

## Public API
- `AUTH_ERROR_CODES`: `frozenset[str]` (`"invalidtoken"`, `"requireloginerror"`).
- `E3Error(Exception)`: Base exception for the SDK.
- `MoodleError(E3Error)`: Carries `message`, `errorcode`, `exception`, and `raw`, plus `is_auth_error` and `from_payload(payload)`.
- `AuthError(MoodleError)`: Subclass raised for authentication failures (e.g., `invalidtoken`, `requireloginerror`, login failures).
- `ReadOnlyViolationError(E3Error)`: Raised by `guard.assert_read_only()` when a write or unverified function is attempted.
- `InvalidSiteError(E3Error)`: Raised by `site.normalize_base_url()` for invalid or insecure URLs.
- `is_moodle_error_payload(payload) -> bool`: Checks whether decoded JSON contains `errorcode` along with `exception` or `error`.

## Upstream EM3 Origin
Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/client.ts` (`MoodleError`, `isErrorPayload`)
- `src/lib/moodle/site.ts` (`MoodleUrlError`)

## Key Differences
- Uses Python exception subclasses (`AuthError`, `ReadOnlyViolationError`, `InvalidSiteError`) instead of a single error class plus boolean getter.
- Preserves the full `raw` dict and `exception` class name for diagnostics.
- Treats `requireloginerror` as an auth error in addition to `invalidtoken`.

## Moodle 4.5 Edge Cases
- Moodle REST endpoints return errors with HTTP status `200` and JSON bodies like `{"exception": "...", "errorcode": "invalidtoken", "message": "..."}`.
- Login endpoints (`/login/token.php`) return `{"error": "...", "errorcode": "..."}` without an `exception` key.
- Error `message` strings are localized to the account language (e.g., Traditional Chinese on NYCU E3); branch on `errorcode`, never `message`.
