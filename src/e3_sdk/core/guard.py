# Copyright (c) EM3 Contributors (elvisdragonmao/EM3)
# Copyright (c) 2026 e3-sdk Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Adapted from EM3 commit bca683c05101d1ab11494aab4adf8e5e6ba99d2d:
#   - scripts/e3-ws.py
# Modifications:
#   - Extracted read-only verb guard into a reusable zero-dependency module.
#   - Added explicit EXTRA_READ_ALLOWLIST and blocked mod_supervideo_* prefix unconditionally.

from __future__ import annotations

import re

from .errors import ReadOnlyViolationError

_WSFUNCTION_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# Third underscore segment verbs considered read-only in Moodle WS naming.
READ_VERBS: frozenset[str] = frozenset(
    {
        "get",
        "search",
        "list",
        "check",
        "can",
        "data",
    }
)

# Functions named like reads that mutate server state on Moodle/E3.
# - mod_quiz_get_attempt_data moves an in-progress attempt's current page.
# - core_files_get_unused_draft_itemid allocates a draft file area ID on the server.
# - tool_mobile_get_autologin_key writes a DB autologin key and triggers rate limits.
# - tool_mobile_get_tokens_for_qr_login issues/invalidates QR login tokens.
WRITES_DISGUISED_AS_READS: frozenset[str] = frozenset(
    {
        "mod_quiz_get_attempt_data",
        "core_files_get_unused_draft_itemid",
        "tool_mobile_get_autologin_key",
        "tool_mobile_get_tokens_for_qr_login",
    }
)

# Component prefixes whose web service functions are exclusively write/side-effectful.
# - mod_supervideo exposes no source URL; only view_supervideo and progress_save_mobile exist.
BLOCKED_PREFIXES: tuple[str, ...] = ("mod_supervideo_",)

# Explicitly verified read-only Moodle WS functions.
# Note: tool_mobile_call_external_functions is intentionally NOT here; it is allowed only
# inside MoodleClient.call_many / call_many_safe after validating every inner function.
EXTRA_READ_ALLOWLIST: frozenset[str] = frozenset(
    {
        "core_webservice_get_site_info",
        "core_enrol_get_users_courses",
        "core_enrol_get_enrolled_users",
        "core_course_get_enrolled_courses_by_timeline_classification",
        "core_course_get_courses_by_field",
        "core_course_get_contents",
        "core_course_get_updates_since",
        "core_user_get_course_user_profiles",
        "core_user_get_users_by_field",
        "core_grades_get_gradable_users",
        "core_calendar_get_action_events_by_timesort",
        "core_calendar_get_calendar_upcoming_view",
        "gradereport_overview_get_course_grades",
        "gradereport_user_get_grade_items",
        "message_popup_get_popup_notifications",
        "mod_folder_get_folders_by_courses",
        "mod_assign_get_assignments",
        "mod_assign_get_submission_status",
        "mod_assign_get_submissions",
        "mod_assign_get_grades",
        "mod_assign_get_user_mappings",
        "mod_assign_list_participants",
        "mod_forum_get_forums_by_courses",
        "mod_forum_get_forum_discussions",
        "mod_forum_get_discussion_posts",
        "mod_quiz_get_quizzes_by_courses",
        "mod_quiz_get_user_attempts",
        "mod_quiz_get_attempt_review",
        "mod_quiz_get_user_best_grade",
        "local_dcpcmail_get_index",
        "local_dcpcmail_get_message",
        "local_mail_get_messages",
        "local_mail_get_message",
    }
)


def is_read_only(wsfunction: str) -> bool:
    """Return True if ``wsfunction`` is permitted by the read-only guard."""
    if not isinstance(wsfunction, str):
        return False
    fn = wsfunction.strip()
    if not fn or not _WSFUNCTION_RE.match(fn):
        return False
    if fn in WRITES_DISGUISED_AS_READS:
        return False
    if fn.startswith(BLOCKED_PREFIXES):
        return False
    if fn in EXTRA_READ_ALLOWLIST:
        return True
    parts = fn.split("_")
    return len(parts) >= 3 and parts[2] in READ_VERBS


def assert_read_only(wsfunction: str) -> None:
    """Raise ReadOnlyViolationError if ``wsfunction`` is not strictly read-only."""
    if not is_read_only(wsfunction):
        raise ReadOnlyViolationError(
            f"Refusing non-read-only Moodle web service function: {wsfunction!r}"
        )
