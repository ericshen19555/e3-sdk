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

"""e3-sdk: Headless, strictly read-only Python SDK and CLI for NYCU E3 & Moodle."""

from importlib import import_module

from e3_sdk.core import (
    BUILTIN_SITES,
    AuthError,
    E3Error,
    InvalidSiteError,
    MoodleClient,
    MoodleError,
    ReadOnlyViolationError,
    SitePreset,
    assert_read_only,
    find_site_by_url,
    get_site_preset,
    is_read_only,
)

__version__ = "0.1.0"

__all__ = [
    "BUILTIN_SITES",
    "ArchiveOptions",
    "ArchiveReport",
    "AuthError",
    "ConcurrentDownloader",
    "CourseArchiver",
    "E3Error",
    "GitArchive",
    "InvalidSiteError",
    "MoodleClient",
    "MoodleError",
    "PendingCommit",
    "ReadOnlyViolationError",
    "SitePreset",
    "__version__",
    "assert_read_only",
    "find_site_by_url",
    "get_site_preset",
    "html_to_markdown",
    "is_read_only",
]


_ARCHIVE_EXPORTS = frozenset({
    "ArchiveOptions", "ArchiveReport", "ConcurrentDownloader", "CourseArchiver",
    "GitArchive", "PendingCommit", "html_to_markdown",
})


def __getattr__(name: str):
    """Load legacy archive exports only when requested."""
    if name in _ARCHIVE_EXPORTS:
        return getattr(import_module("e3_sdk.archive"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
