# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).

"""Interactive selection menus, subsequence course matching, and non-interactive guards."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from e3_sdk._cli_ui import render_message
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error
from e3_sdk.domains.courses import ParsedCourse, get_enrolled_courses, parse_course

T = TypeVar("T")
CourseMatcher = Callable[[str, ParsedCourse], bool]


def is_no_input(args: Any) -> bool:
    """Return True when --no-input or E3_NO_INPUT explicitly disables prompts."""
    if getattr(args, "no_input", False):
        return True
    return os.environ.get("E3_NO_INPUT", "").strip().lower() in ("1", "true", "yes", "on")


def is_interactive(args: Any) -> bool:
    """Return True when interactive prompts are allowed for the current CLI invocation."""
    if is_no_input(args):
        return False
    if getattr(args, "json", False):
        return False
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


def is_subsequence(query: str, text: str) -> bool:
    """Case-insensitive subsequence match (all query characters appear in order)."""
    needle = query.casefold()
    if not needle:
        return True
    haystack = text.casefold()
    idx = 0
    for ch in haystack:
        if ch == needle[idx]:
            idx += 1
            if idx == len(needle):
                return True
    return False


def _course_search_text(course: ParsedCourse) -> str:
    parts = (
        str(course.id),
        course.code or "",
        course.shortname or "",
        course.title_zh or "",
        course.title_en or "",
        course.display_title or "",
        course.fullname or "",
        course.term or "",
    )
    return " ".join(p for p in parts if p)


def subsequence_course_matcher(query: str, course: ParsedCourse) -> bool:
    """Default matcher: case-insensitive subsequence across course metadata fields."""
    return is_subsequence(query, _course_search_text(course))


def match_courses(
    courses: Sequence[ParsedCourse],
    query: str,
    *,
    matcher: CourseMatcher | None = None,
) -> list[ParsedCourse]:
    """Match courses by numeric ID, exact code/shortname, or a pluggable matcher.

    Defaults to :func:`subsequence_course_matcher`; pass a custom ``matcher``
    callable to plug in fuzzy or alternative matching strategies later.
    """
    cleaned = query.strip()
    if not cleaned:
        return list(courses)
    if cleaned.isdigit():
        return [c for c in courses if str(c.id) == cleaned]

    lowered = cleaned.casefold()
    exact = [
        c for c in courses
        if (c.code and c.code.casefold() == lowered)
        or (c.shortname and c.shortname.casefold() == lowered)
    ]
    if exact:
        return exact

    fn = matcher or subsequence_course_matcher
    return [c for c in courses if fn(cleaned, c)]


def _format_course_label(course: ParsedCourse) -> str:
    parts = [f"{course.id}"]
    if course.term:
        parts.append(course.term)
    if course.code:
        parts.append(course.code)
    label = course.display_title or course.shortname or str(course.id)
    return f"{' | '.join(parts)} — {label}"


def select_option(
    items: Sequence[T],
    *,
    title: str,
    label_fn: Callable[[T], str],
    input_fn: Callable[[str], str] = input,
    output: Any = None,
) -> T:
    """Prompt the user on stderr to pick an item by 1-based index or subsequence filter."""
    if not items:
        raise E3Error(f"No items available to select for {title}.")
    stream = output if output is not None else sys.stderr
    current = list(items)
    while True:
        print(f"\n{title}:", file=stream)
        for idx, item in enumerate(current, start=1):
            print(f"  [{idx}] {label_fn(item)}", file=stream)
        try:
            print("Select number or type filter (q to cancel): ", end="", file=stream, flush=True)
            raw = input_fn("").strip()
        except (EOFError, KeyboardInterrupt) as exc:
            raise E3Error("Selection cancelled.") from exc

        if not raw:
            if len(current) == 1:
                return current[0]
            render_message("Enter a number, filter text, or 'q' to cancel.", level="note", file=stream)
            continue
        if raw.casefold() in ("q", "quit", "exit"):
            raise E3Error("Selection cancelled.")
        if raw.isdigit():
            choice = int(raw)
            if 1 <= choice <= len(current):
                return current[choice - 1]
            render_message(f"Invalid selection {choice}; enter 1–{len(current)}.", level="warning", file=stream)
            continue

        filtered = [item for item in current if is_subsequence(raw, label_fn(item))]
        if not filtered:
            render_message(f"No matches for {raw!r}. Showing previous list.", level="warning", file=stream)
            continue
        if len(filtered) == 1:
            return filtered[0]
        current = filtered


def resolve_course_id(
    client: MoodleClient,
    raw_course: str | None,
    *,
    interactive: bool,
    include_test_zone: bool = False,
    matcher: CourseMatcher | None = None,
    input_fn: Callable[[str], str] = input,
    output: Any = None,
) -> int:
    """Resolve a numeric course ID, subsequence query, or interactive menu selection."""
    if raw_course is not None:
        cleaned = raw_course.strip()
        if cleaned.isdigit():
            cid = int(cleaned)
            if cid <= 0:
                raise E3Error("Course ID must be a positive integer.")
            return cid
    else:
        cleaned = ""

    if not cleaned and not interactive:
        raise E3Error(
            "Course ID or query is required in non-interactive mode (--no-input). "
            "Run 'e3 courses' to list course IDs."
        )

    raw = get_enrolled_courses(client, include_test_zone=include_test_zone, strip_images=True)
    courses = [parse_course(c) for c in raw]
    if not courses:
        raise E3Error("No enrolled courses found.")

    if not cleaned:
        selected = select_option(
            courses,
            title="Select a course",
            label_fn=_format_course_label,
            input_fn=input_fn,
            output=output,
        )
        return selected.id

    matches = match_courses(courses, cleaned, matcher=matcher)
    if not matches:
        raise E3Error(f"No courses match {cleaned!r}.")
    if len(matches) == 1:
        return matches[0].id
    if not interactive:
        preview = ", ".join(f"{c.id} ({c.display_title})" for c in matches[:5])
        raise E3Error(
            f"Multiple courses match {cleaned!r}: {preview}. "
            "Pass an exact numeric course ID."
        )
    selected = select_option(
        matches,
        title=f"Multiple courses match {cleaned!r}",
        label_fn=_format_course_label,
        input_fn=input_fn,
        output=output,
    )
    return selected.id


def resolve_item(
    items: Sequence[T],
    query: str | None,
    *,
    interactive: bool,
    title: str,
    label_fn: Callable[[T], str],
    id_fn: Callable[[T], Any] | None = None,
    kind: str = "item",
    input_fn: Callable[[str], str] = input,
    output: Any = None,
) -> T:
    """Resolve an item by exact ID, subsequence query, or interactive selection."""
    if not items:
        raise E3Error(f"No {kind}s available.")
    cleaned = query.strip() if query is not None else ""
    if cleaned and cleaned.isdigit() and id_fn is not None:
        exact = [item for item in items if str(id_fn(item)) == cleaned]
        if len(exact) == 1:
            return exact[0]
    if not cleaned:
        if len(items) == 1:
            return items[0]
        if not interactive:
            raise E3Error(f"Multiple {kind}s available; pass a {kind} name or ID in non-interactive mode (--no-input).")
        return select_option(items, title=title, label_fn=label_fn, input_fn=input_fn, output=output)

    matches = [item for item in items if is_subsequence(cleaned, label_fn(item))]
    if not matches:
        raise E3Error(f"No {kind}s match {cleaned!r}.")
    if len(matches) == 1:
        return matches[0]
    if not interactive:
        preview = ", ".join(label_fn(item) for item in matches[:5])
        raise E3Error(f"Multiple {kind}s match {cleaned!r}: {preview}. Pass a more specific query or ID.")
    return select_option(
        matches,
        title=f"Multiple {kind}s match {cleaned!r}",
        label_fn=label_fn,
        input_fn=input_fn,
        output=output,
    )
