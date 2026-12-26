# `e3_sdk.domains.notifications`

Read-only calendar action events, upcoming view, popup notifications, and pure reminder/activity planners.

## Upstream EM3 Origin

Adapted from EM3 (`https://github.com/elvisdragonmao/EM3`) at commit `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`:
- `worker/notify/activities.ts`
- `worker/notify/reminders.ts`

## Read-Only Boundary

Calls only `core_calendar_get_action_events_by_timesort`, `core_calendar_get_calendar_upcoming_view`, and `message_popup_get_popup_notifications`. Explicitly excludes `message_popup_mark_all_notifications_as_read` and `core_message_mark_notification_read`.

## Design Decisions & Trade-offs

- **Stateless planners**: Replaces Cloudflare Worker D1 persistence and push-notification formatting with pure Python planners and read-only fetchers.
- **Image stripping by default**: `get_upcoming_events` defaults to `strip_course_images=True` to avoid bloated inline media while preserving event text and metadata.
- **Deadline-keyed deduplication**: `sent_key` includes `due` (`timesort`), so extending an assignment/quiz deadline resets deduplication and allows reminders to fire again.

## Moodle 4.5 / E3 Quirks

- **`event.instance` vs `cmid`**: Calendar events often set `instance` to the course module ID (or another plugin-specific ID) rather than the `assign`/`quiz` table ID. `extract_cmid_from_event` parses `[?&]id=(\d+)` from `url` and `action.url` instead.
- **Quiz event suffixes**: When `activityname` is missing, Moodle formats names as e.g. `"Quiz 1 關閉"` or `"HW1 is due"`. `normalize_event_name` prefers `activityname` and strips trailing Chinese/English event suffixes.
- **Bloated course images**: `core_calendar_get_calendar_upcoming_view` can embed large course images, data-URI icons, and HTML `<img>`/`<object>`/`<svg>` tags.
