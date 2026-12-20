# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Course selection for archive runs."""

from collections.abc import Iterable, Sequence
from typing import Any


def select_courses(
    courses: Iterable[dict[str, Any]],
    include_ids: Sequence[int] | None = None,
    exclude_ids: Sequence[int] = (),
) -> list[dict[str, Any]]:
    """Select enrolled courses in input order, with exclusions taking precedence."""
    included = set(include_ids) if include_ids is not None else None
    excluded = set(exclude_ids)
    return [
        course for course in courses
        if (included is None or int(course["id"]) in included)
        and int(course["id"]) not in excluded
    ]
