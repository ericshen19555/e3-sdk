# `e3_sdk.domains.notifications`

## Purpose

Read-only access to Moodle calendar action events, upcoming calendar view, popup notifications, event normalization helpers, and pure reminder/activity planners.

## Upstream Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:

- `worker/notify/activities.ts`
- `worker/notify/reminders.ts`

## Read-Only Boundary

Web service functions called:

- `core_calendar_get_action_events_by_timesort`
- `core_calendar_get_calendar_upcoming_view`
- `message_popup_get_popup_notifications`

Write endpoints **excluded**:

- `message_popup_mark_all_notifications_as_read`
- `core_message_mark_notification_read`

## Public API

### Read-Only WS Functions

- `get_action_events(client, *, timesort_from=None, timesort_to=None, limit=50) -> list[dict]`
- `get_upcoming_events(client, *, strip_course_images=True) -> list[dict]`
- `get_popup_notifications(client, *, userid=None, limit=50, offset=0) -> list[dict]`

### Normalization & Pure Helpers

- `extract_cmid_from_event(event) -> int | None`
- `normalize_event_name(event) -> str`
- `classify_event(event) -> str | None` (`"grading"`, `"deadline"`, or `None`)
- `reminder_leads(hours, *, hourly_last_day=False) -> list[int]`
- `sent_key(event_id, due, lead) -> str`
- `candidate_keys(events, lead_hours) -> list[str]`
- `plan_reminders(...) -> {"send": list[dict], "silent": list[str]}`
- `plan_activities(activities, previous_cmids, at) -> {"seen": set[int], "send": list[dict]}`

## Key Differences from EM3

- Replaces Cloudflare Worker D1 persistence and push-notification formatting with stateless Python fetchers and pure planners.
- Adds `get_upcoming_events` with embedded course image/media stripping.
- Adds `get_popup_notifications` strictly read-only.
- Adds `normalize_event_name` to strip quiz/assignment event suffixes when `activityname` is absent.

## Moodle 4.5 & E3 Edge Cases

- **`event.instance` vs `cmid`**: Calendar events often set `instance` to the course module id (or another plugin-specific id) rather than the `assign`/`quiz` table id. `extract_cmid_from_event` parses `[?&]id=(\d+)` from `url` and `action.url` instead.
- **Quiz event suffixes**: When `activityname` is missing, Moodle formats quiz/assignment names as e.g. `"Quiz 1 關閉"` or `"HW1 is due"`. `normalize_event_name` prefers `activityname` and strips trailing Chinese/English event suffixes.
- **Bloated course images**: `core_calendar_get_calendar_upcoming_view` can embed large course images, data-URI icons, and HTML `<img>`/`<object>`/`<svg>` tags; `strip_course_images=True` removes them while preserving event text and metadata.
- **Extended deadlines**: `sent_key` includes `due` (`timesort`), so extending an assignment/quiz deadline resets deduplication and allows reminders to fire again.
