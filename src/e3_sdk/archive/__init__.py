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

"""Package exports for the e3-sdk archive, conversion, and Git-sync layer."""

from e3_sdk.archive.downloader import (
    ConcurrentDownloader,
    DownloadResult,
    DownloadTask,
    resolve_collision_free_paths,
)
from e3_sdk.archive.exporter import ArchiveOptions, ArchiveReport, CourseArchiver
from e3_sdk.archive.git_sync import GitArchive, PendingCommit, format_commit_subject
from e3_sdk.archive.html_md import clean_html, extract_pluginfile_urls, html_to_markdown

__all__ = [
    "ArchiveOptions",
    "ArchiveReport",
    "ConcurrentDownloader",
    "CourseArchiver",
    "DownloadResult",
    "DownloadTask",
    "GitArchive",
    "PendingCommit",
    "clean_html",
    "extract_pluginfile_urls",
    "format_commit_subject",
    "html_to_markdown",
    "resolve_collision_free_paths",
]
