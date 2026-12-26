# Copyright (c) 2026 e3-sdk Contributors
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
# Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
# Licensed under the Apache License, Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0)
# Upstream commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
# Upstream source(s):
#   - worker/notify/activities.ts
#   - worker/notify/reminders.ts
# Modifications:
#   - Ported calendar action events, upcoming events (with embedded course image
#     stripping), popup notifications (strictly read-only), cmid extraction,
#     event name normalization, and pure reminder/activity planning helpers.

"""Read-only Moodle calendar action events, upcoming view, and popup notifications."""

from __future__ import annotations

import re
from typing import Any, Iterable

from bs4 import BeautifulSoup

from e3_sdk.core.client import MoodleClient

_CMID_RE = re.compile(r"[?&]id=(\d+)")
_EVENT_SUFFIX_RE = re.compile(
    r"""(?:\s*[:：\-]?\s*)(?:
        測驗關閉|測驗開始|作業截止|作業到期|應該評分|應評分|
        關閉|截止|到期|開啟|開始|結束|
        closes|opens|is\s+due|due\s+date|should\s+be\s+graded|ends
    )\s*$""",
    re.IGNORECASE | re.VERBOSE,
)
_IMAGE_FIELD_KEYS: frozenset[str] = frozenset(
    {"courseimage", "viewimage", "image", "overviewfiles"}
)
_STRIP_HTML_TAGS: tuple[str, ...] = ("img", "object", "embed", "svg")


def extract_cmid_from_event(event: dict[str, Any]) -> int | None:
    """Extract the course module id (``cmid``) from a calendar event URL.

    On Moodle calendar events, ``event["instance"]`` is often the cmid or an
    unrelated instance id depending on the plugin rather than the ``assign`` or
    ``quiz`` id. Parsing ``?id=<cmid>`` from ``url`` / ``action.url`` is the
    reliable method verified by EM3.
    """
    raw_action = event.get("action")
    action: dict[str, Any] = raw_action if isinstance(raw_action, dict) else {}
    for candidate in (event.get("url"), action.get("url")):
        if not candidate:
            continue
        match = _CMID_RE.search(str(candidate))
        if match:
            return int(match.group(1))
    return None


def normalize_event_name(event: dict[str, Any]) -> str:
    """Return a clean activity name, preferring ``activityname`` and stripping suffixes."""
    activity_name = str(event.get("activityname") or "").strip()
    if activity_name:
        return activity_name
    raw_name = str(event.get("name") or "").strip()
    if not raw_name:
        return ""
    stripped = _EVENT_SUFFIX_RE.sub("", raw_name).strip()
    return stripped or raw_name


def classify_event(event: dict[str, Any]) -> str | None:
    """Classify an action event as ``'grading'``, ``'deadline'``, or ``None``."""
    action = event.get("action")
    if not isinstance(action, dict) or not action.get("actionable"):
        return None
    if event.get("eventtype") == "gradingdue":
        return "grading" if int(action.get("itemcount") or 0) > 0 else None
    return "deadline"


def _strip_embedded_html_media(html_text: str) -> str:
    if not html_text or "<" not in html_text:
        return html_text
    soup = BeautifulSoup(html_text, "html.parser")
    changed = False
    for tag in soup.find_all(_STRIP_HTML_TAGS):
        tag.decompose()
        changed = True
    return str(soup).strip() if changed else html_text


def _strip_course_images(event: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(event)
    course = cleaned.get("course")
    if isinstance(course, dict):
        new_course = {k: v for k, v in course.items() if k not in _IMAGE_FIELD_KEYS}
        cleaned["course"] = new_course
    icon = cleaned.get("icon")
    if isinstance(icon, dict):
        # Drop huge inline data-URI icons while retaining small symbolic keys.
        new_icon = {
            k: v
            for k, v in icon.items()
            if not (isinstance(v, str) and v.startswith("data:"))
        }
        cleaned["icon"] = new_icon
    for field in ("description", "formattedtime"):
        val = cleaned.get(field)
        if isinstance(val, str) and "<" in val:
            cleaned[field] = _strip_embedded_html_media(val)
    return cleaned


def _enrich_event(event: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(event)
    enriched["cmid"] = extract_cmid_from_event(event)
    enriched["normalized_name"] = normalize_event_name(event)
    enriched["reminder_kind"] = classify_event(event)
    return enriched


def get_action_events(
    client: MoodleClient,
    *,
    timesort_from: int | None = None,
    timesort_to: int | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Fetch actionable calendar events via ``core_calendar_get_action_events_by_timesort``."""
    params: dict[str, Any] = {"limitnum": int(limit)}
    if timesort_from is not None:
        params["timesortfrom"] = int(timesort_from)
    if timesort_to is not None:
        params["timesortto"] = int(timesort_to)
    res = client.call("core_calendar_get_action_events_by_timesort", params)
    return [_enrich_event(ev) for ev in (res.get("events") or [])]


def get_upcoming_events(
    client: MoodleClient,
    *,
    strip_course_images: bool = True,
) -> list[dict[str, Any]]:
    """Fetch upcoming calendar events via ``core_calendar_get_calendar_upcoming_view``.

    When ``strip_course_images`` is True, removes bloated embedded course image
    payloads, data-URI icons, and inline ``<img>``/``<object>``/``<embed>``/``<svg>``
    tags from event descriptions.
    """
    res = client.call("core_calendar_get_calendar_upcoming_view")
    events: list[dict[str, Any]] = []
    for raw in res.get("events") or []:
        ev = _strip_course_images(raw) if strip_course_images else dict(raw)
        events.append(_enrich_event(ev))
    return events


def get_popup_notifications(
    client: MoodleClient,
    *,
    userid: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Fetch popup notifications via ``message_popup_get_popup_notifications``.

    Strictly read-only: never marks notifications as read.
    """
    target_userid = (
        int(userid) if userid is not None else int(client.get_site_info()["userid"])
    )
    res = client.call(
        "message_popup_get_popup_notifications",
        {
            "useridto": target_userid,
            "newestfirst": 1,
            "limit": int(limit),
            "offset": int(offset),
        },
    )
    return list(res.get("notifications") or [])


# ---------------------------------------------------------------------------
# Pure reminder & activity planning helpers (activities.ts / reminders.ts)


def reminder_leads(
    hours: Iterable[int], *, hourly_last_day: bool = False
) -> list[int]:
    """Return sorted unique reminder lead times in hours."""
    combined = set(int(h) for h in hours)
    if hourly_last_day:
        combined.update(range(1, 25))
    return sorted(combined)


def sent_key(event_id: int, due: int, lead: int) -> str:
    """Build deduplication key including due time so extensions re-notify."""
    return f"{int(event_id)}:{int(due)}:{int(lead)}"


def candidate_keys(
    events: Iterable[dict[str, Any]], lead_hours: Iterable[int]
) -> list[str]:
    """Return every deduplication key ``plan_reminders`` may check for these events."""
    leads = list(lead_hours)
    return [
        sent_key(int(ev["id"]), int(ev["timesort"]), int(lead))
        for lead in leads
        for ev in events
    ]


def plan_reminders(
    events: Iterable[dict[str, Any]],
    *,
    lead_hours: Iterable[int],
    hourly_last_day: bool = False,
    deadlines: bool = True,
    grading: bool = True,
    now_sec: float,
    sent: set[str] | None = None,
    skip_submit: set[int] | None = None,
    skip_grading: set[int] | None = None,
) -> dict[str, list[Any]]:
    """Decide which reminders to send now and which keys to mark sent silently."""
    sent_set = sent or set()
    submit_skips = skip_submit or set()
    grading_skips = skip_grading or set()
    leads = reminder_leads(lead_hours, hourly_last_day=hourly_last_day)

    send: list[dict[str, Any]] = []
    silent: list[str] = []

    for event in events:
        kind = classify_event(event)
        if not kind:
            continue
        if kind == "deadline" and not deadlines:
            continue
        if kind == "grading" and not grading:
            continue
        cmid = extract_cmid_from_event(event)
        if cmid is not None and cmid in (
            submit_skips if kind == "deadline" else grading_skips
        ):
            continue
        due = int(event["timesort"])
        left = due - now_sec
        if left <= 0:
            continue
        applies = [h for h in leads if left <= h * 3600]
        if not applies:
            continue
        ev_id = int(event["id"])
        unsent = [h for h in applies if sent_key(ev_id, due, h) not in sent_set]
        if not unsent:
            continue
        keys = [sent_key(ev_id, due, h) for h in unsent]
        if unsent[0] != applies[0]:
            silent.extend(keys)
        else:
            send.append(
                {
                    "kind": kind,
                    "event": event,
                    "lead": applies[0],
                    "keys": keys,
                }
            )

    send.sort(key=lambda r: int(r["event"]["timesort"]))
    return {"send": send, "silent": silent}


def plan_activities(
    activities: Iterable[dict[str, Any]],
    previous_cmids: Iterable[int] | None,
    at: float,
) -> dict[str, Any]:
    """Identify newly opened, non-expired activities compared to a seen cmid set."""
    seen: set[int] = set(previous_cmids) if previous_cmids is not None else set()
    is_initial = previous_cmids is None
    send: list[dict[str, Any]] = []

    for act in activities:
        cmid = int(act["cmid"])
        opens = float(act.get("opens") or 0)
        due = float(act.get("due") or 0)
        if opens > at or cmid in seen:
            continue
        if is_initial or (due > 0 and due <= at):
            seen.add(cmid)
        else:
            send.append(dict(act))

    send.sort(key=lambda a: float(a.get("due") or float("inf")))
    return {"seen": seen, "send": send}
