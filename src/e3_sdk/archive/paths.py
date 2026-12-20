# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Directory layout for archived courses."""

from typing import Protocol

from e3_sdk.core.files import sanitize_filename


class CourseMetadata(Protocol):
    """Course fields used by the archive layout."""

    id: int
    term: str | None
    code: str | None
    title_zh: str
    display_title: str
    fullname: str
    shortname: str
    is_ict: bool


def build_archive_path(course: CourseMetadata) -> str:
    """Build the default course directory without requiring a particular course model."""
    if course.term:
        bucket = sanitize_filename(course.term)
    elif course.is_ict:
        bucket = "ICT"
    else:
        bucket = "other"

    title = sanitize_filename(
        course.title_zh or course.display_title or course.fullname or str(course.id)
    )
    if course.code:
        leaf = sanitize_filename(f"{course.code}_{title}")
    elif course.shortname:
        short = sanitize_filename(course.shortname)
        leaf = sanitize_filename(f"{short}_{title}") if short and short != title else title
    else:
        leaf = title
    return f"{bucket}/{leaf}"
