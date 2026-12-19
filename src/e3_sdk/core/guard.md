# `guard.py`

## Purpose
Zero-dependency read-only guard that enforces e3-sdk's safety boundary before any Moodle web service function is invoked.

## Public API
- `READ_VERBS`: `frozenset[str]` (`"get"`, `"search"`, `"list"`, `"check"`, `"can"`, `"data"`).
- `WRITES_DISGUISED_AS_READS`: `frozenset[str]` containing `"mod_quiz_get_attempt_data"`.
- `BLOCKED_PREFIXES`: `("mod_supervideo_",)` — blocked unconditionally.
- `EXTRA_READ_ALLOWLIST`: Verified read-only Moodle WS functions (intentionally excludes `tool_mobile_call_external_functions`).
- `is_read_only(wsfunction) -> bool`: Validates format, denylist, prefix blocks, allowlist, and 3rd underscore verb segment.
- `assert_read_only(wsfunction) -> None`: Raises `ReadOnlyViolationError` when `is_read_only()` returns `False`.

## Upstream EM3 Origin
Adapted from EM3 commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `scripts/e3-ws.py`

## Key Differences
- Implemented as an importable guard used by `MoodleClient` rather than a CLI-only check.
- Explicitly blocks `mod_supervideo_*` functions and validates function name syntax (`^[a-z][a-z0-9_]*$`).
- Rejects `tool_mobile_call_external_functions` when called directly; `MoodleClient.call_many()` / `call_many_safe()` validate every inner call before invoking the batch wrapper.

## Moodle 4.5 Edge Cases
- `mod_quiz_get_attempt_data` sounds like a read, but advances an active quiz attempt's current page on Moodle.
- `mod_supervideo` exposes no video source URL; its only WS functions (`view_supervideo`, `progress_save_mobile`) mutate server state.
- `*_view_*` functions (e.g., `mod_assign_view_submission_status`, `core_course_view_course`) write event logs and completion records, so `"view"` is excluded from `READ_VERBS`.
