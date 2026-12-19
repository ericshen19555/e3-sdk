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

"""Stateless, read-only Moodle Core SDK."""

from .client import MoodleClient
from .errors import (
    AUTH_ERROR_CODES,
    AuthError,
    E3Error,
    InvalidSiteError,
    MoodleError,
    ReadOnlyViolationError,
    is_moodle_error_payload,
)
from .files import (
    attach_token,
    deduplicate_filename,
    guess_extension,
    is_archive_filename,
    is_document_filename,
    is_image_filename,
    is_video_filename,
    linkify_bare_urls,
    rewrite_pluginfile_url,
    sanitize_filename,
    strip_html_tags,
)
from .guard import (
    BLOCKED_PREFIXES,
    EXTRA_READ_ALLOWLIST,
    READ_VERBS,
    WRITES_DISGUISED_AS_READS,
    assert_read_only,
    is_read_only,
)
from .params import encode_moodle_params, urlencode_moodle_params
from .site import extract_origin, is_same_site, join_site_url, normalize_base_url
from .sites import (
    BUILTIN_SITES,
    DEFAULT_MOODLE_URL,
    MailPlugin,
    SitePreset,
    find_site_by_url,
    get_site_preset,
)
from .sso import (
    SsoCallbackServer,
    build_sso_launch_url,
    generate_passport,
    listen_for_sso_callback,
    load_session_cookies,
    parse_sso_callback,
)
from .types import (
    AssignConfig,
    Assignment,
    AssignmentData,
    AssignmentsCourse,
    AssignmentsResponse,
    CalendarEvent,
    CalendarEventAction,
    CalendarEventCourse,
    CalendarEventIcon,
    ContentFile,
    ContentsInfo,
    CourseModule,
    CourseSection,
    EnrolledCourse,
    FeedbackGrade,
    ForumDiscussion,
    ForumInfo,
    InlineFile,
    LastAttempt,
    ModuleDate,
    Notification,
    SiteInfo,
    Submission,
    SubmissionEditorField,
    SubmissionFeedback,
    SubmissionFileArea,
    SubmissionPlugin,
    SubmissionStatus,
)

__all__ = [
    "AUTH_ERROR_CODES",
    "AssignConfig",
    "Assignment",
    "AssignmentData",
    "AssignmentsCourse",
    "AssignmentsResponse",
    "AuthError",
    "BLOCKED_PREFIXES",
    "BUILTIN_SITES",
    "CalendarEvent",
    "CalendarEventAction",
    "CalendarEventCourse",
    "CalendarEventIcon",
    "ContentFile",
    "ContentsInfo",
    "CourseModule",
    "CourseSection",
    "DEFAULT_MOODLE_URL",
    "E3Error",
    "EXTRA_READ_ALLOWLIST",
    "EnrolledCourse",
    "FeedbackGrade",
    "ForumDiscussion",
    "ForumInfo",
    "InlineFile",
    "InvalidSiteError",
    "LastAttempt",
    "MailPlugin",
    "ModuleDate",
    "MoodleClient",
    "MoodleError",
    "Notification",
    "READ_VERBS",
    "ReadOnlyViolationError",
    "SiteInfo",
    "SitePreset",
    "SsoCallbackServer",
    "Submission",
    "SubmissionEditorField",
    "SubmissionFeedback",
    "SubmissionFileArea",
    "SubmissionPlugin",
    "SubmissionStatus",
    "WRITES_DISGUISED_AS_READS",
    "assert_read_only",
    "attach_token",
    "build_sso_launch_url",
    "deduplicate_filename",
    "encode_moodle_params",
    "extract_origin",
    "find_site_by_url",
    "generate_passport",
    "get_site_preset",
    "guess_extension",
    "is_archive_filename",
    "is_document_filename",
    "is_image_filename",
    "is_moodle_error_payload",
    "is_read_only",
    "is_same_site",
    "is_video_filename",
    "join_site_url",
    "linkify_bare_urls",
    "listen_for_sso_callback",
    "load_session_cookies",
    "normalize_base_url",
    "parse_sso_callback",
    "rewrite_pluginfile_url",
    "sanitize_filename",
    "strip_html_tags",
    "urlencode_moodle_params",
]
