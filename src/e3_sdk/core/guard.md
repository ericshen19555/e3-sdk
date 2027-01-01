# `e3_sdk.core.guard`

Zero-dependency read-only guard enforcing `e3-sdk`'s safety boundary before any Moodle web service function is called.

## Upstream EM3 Origin

Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `scripts/e3-ws.py`

## Read-Only Boundary

- Unconditionally blocks `mod_supervideo_*` (`BLOCKED_PREFIXES`) and mutating read-named functions in `WRITES_DISGUISED_AS_READS` (`mod_quiz_get_attempt_data`, `core_files_get_unused_draft_itemid`, `tool_mobile_get_autologin_key`, `tool_mobile_get_tokens_for_qr_login`).
- `tool_mobile_get_autologin_key` stays blocked for generic `client.call()` calls and is invoked exclusively by the dedicated `MoodleClient.get_autologin_url()` helper for explicit browser auto-login.
- Intentionally excludes `tool_mobile_call_external_functions` from `EXTRA_READ_ALLOWLIST`; direct calls are rejected, and `MoodleClient.call_many()` / `call_many_safe()` validate every inner call before invoking the batch wrapper.

## Design Decisions & Trade-offs

- **Library-level enforcement**: Implemented as an importable guard enforced by `MoodleClient` rather than a CLI-only script check.
- **Strict name validation**: Validates WS function syntax (`^[a-z][a-z0-9_]*$`) before checking denylist, prefix blocks, allowlist, and the 3rd underscore verb segment.

## Moodle 4.5 Quirks

- `mod_quiz_get_attempt_data` looks like a read but advances an active quiz attempt's current page on Moodle.
- `core_files_get_unused_draft_itemid` allocates a draft file area item ID on the server, `tool_mobile_get_autologin_key` persists an autologin key row and triggers rate limits, and `tool_mobile_get_tokens_for_qr_login` issues/invalidates QR login tokens.
- `mod_supervideo` exposes no video source URL; its only WS functions (`view_supervideo`, `progress_save_mobile`) mutate server state.
- `*_view_*` functions (e.g., `mod_assign_view_submission_status`, `core_course_view_course`) write event logs and completion records, so `"view"` is excluded from `READ_VERBS`.
