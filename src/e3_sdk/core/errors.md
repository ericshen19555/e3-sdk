# `e3_sdk.core.errors`

Exception hierarchy and HTTP-200 JSON error payload detection for `e3_sdk.core`.

## Upstream EM3 Origin

Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `src/lib/moodle/client.ts` (`MoodleError`, `isErrorPayload`)
- `src/lib/moodle/site.ts` (`MoodleUrlError`)

## Design Decisions & Trade-offs

- **Typed exception hierarchy**: Uses dedicated Python subclasses (`AuthError`, `ReadOnlyViolationError`, `InvalidSiteError`, `DownloadCancelledError`) instead of a single error class plus boolean getter.
- **Full diagnostic context**: Preserves the raw payload dict and `exception` class name on `MoodleError`.
- **Broader auth detection**: Treats `requireloginerror` as an auth error in addition to `invalidtoken`.

## Moodle 4.5 Quirks

- Moodle REST endpoints return errors with HTTP `200` and JSON bodies like `{"exception": "...", "errorcode": "invalidtoken", "message": "..."}`.
- Login endpoints (`/login/token.php`) return `{"error": "...", "errorcode": "..."}` without an `exception` key.
- Error `message` strings are localized to the account language (e.g., Traditional Chinese on NYCU E3); always branch on `errorcode`, never `message`.
