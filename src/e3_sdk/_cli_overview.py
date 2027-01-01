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

"""Course-level chronological overview timeline builder and folder compaction."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import html
import json
import re
import time
from pathlib import Path
from typing import Any

from e3_sdk._cli_config import OVERVIEW_INCLUDE_CHOICES
from e3_sdk._cli_vfs import (
    ExportPlan,
    GeneratedFile,
    VfsNode,
    _ClosureCache,
    _assignment_node,
    _build_folder_tree_nodes,
    _calendar_to_md,
    _discussion_node,
    _fmt_ts,
    _grades_to_md,
    _http_url_or_none,
    _mail_to_md,
    _make_batch_export_meta,
    _material_item_node,
    _quiz_node,
    _safe_mail_web_url,
    _site_url,
    _safe_rel_subpath,
    _safe_segment,
)
from e3_sdk.archive.html_md import html_to_markdown
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error
from e3_sdk.domains.announcements import get_course_announcements
from e3_sdk.domains.assignments import get_course_assignments, normalize_assignment
from e3_sdk.domains.courses import ParsedCourse, get_enrolled_courses, parse_course
from e3_sdk.domains.grades import get_course_grade_items
from e3_sdk.domains.mail import list_mail
from e3_sdk.domains.materials import CourseMaterials, MaterialItem, get_course_materials
from e3_sdk.domains.notifications import get_action_events
from e3_sdk.domains.quizzes import get_course_quizzes

DEFAULT_COMPACT_WINDOW_SECONDS = 24 * 3600
DEFAULT_GRADE_BATCH_WINDOW_SECONDS = 48 * 3600
DEFAULT_MAX_DEPTH_DIFF = 2
DEFAULT_DEPTH_PENALTY = 0.2
_PERENNIAL_SPAN_SECONDS = 400 * 86400
_UPCOMING_TERM_LEAD_SECONDS = 14 * 86400
_TAIPEI_TZ = timezone(timedelta(hours=8))
_GLOBAL_PREWARM_CHUNK_SIZE = 15
_OVERVIEW_MAX_WORKERS = 4
_STATUS_HYDRATE_CHUNK_SIZE = 20

_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class FolderEvent:
    """Normalized timestamped folder or nested-subdir modification event."""

    cmid: int
    folder_title: str
    section_rel: str
    subdir_parts: tuple[str, ...]
    timestamp: int
    file_count: int = 0
    is_merged: bool = False


def _strip_grade_html(raw: str | None) -> str:
    if not raw:
        return "-"
    cleaned = _HTML_TAG_RE.sub("", str(raw))
    cleaned = html.unescape(cleaned).strip()
    return cleaned or "-"


def _longest_common_prefix(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[str, ...]:
    limit = min(len(a), len(b))
    i = 0
    while i < limit and a[i] == b[i]:
        i += 1
    return a[:i]


def cluster_folder_item_events(
    item: MaterialItem,
    *,
    window_seconds: int = DEFAULT_COMPACT_WINDOW_SECONDS,
) -> list[FolderEvent]:
    """Stage 1: greedily cluster per-(cmid, subdir) file modifications within *window_seconds*.

    Multiple modifications separated by more than *window_seconds* remain
    separate events so multi-day upload history is preserved.
    """
    sec_name = item.section_name or f"section_{item.section_id}"
    sec_rel = _safe_segment(sec_name, "general")
    by_subdir: dict[tuple[str, ...], list[int]] = {}

    for mf in item.files:
        if mf.timemodified > 0:
            parts = _safe_rel_subpath(mf.filepath).parts
            by_subdir.setdefault(parts, []).append(int(mf.timemodified))
    for mf in item.intro_files:
        if mf.timemodified > 0:
            by_subdir.setdefault((), []).append(int(mf.timemodified))

    events: list[FolderEvent] = []
    for parts, timestamps in by_subdir.items():
        sorted_ts = sorted(timestamps, reverse=True)
        anchor = sorted_ts[0]
        count = 1
        for ts in sorted_ts[1:]:
            if anchor - ts <= window_seconds:
                count += 1
            else:
                events.append(
                    FolderEvent(
                        cmid=item.cmid,
                        folder_title=item.title,
                        section_rel=sec_rel,
                        subdir_parts=parts,
                        timestamp=anchor,
                        file_count=count,
                    )
                )
                anchor = ts
                count = 1
        events.append(
            FolderEvent(
                cmid=item.cmid,
                folder_title=item.title,
                section_rel=sec_rel,
                subdir_parts=parts,
                timestamp=anchor,
                file_count=count,
            )
        )

    if not events and item.timemodified > 0:
        events.append(
            FolderEvent(
                cmid=item.cmid,
                folder_title=item.title,
                section_rel=sec_rel,
                subdir_parts=(),
                timestamp=int(item.timemodified),
                file_count=len(item.files) + len(item.intro_files),
            )
        )

    return events


def _dp_compact_folder_run(
    run: Sequence[FolderEvent],
    *,
    window_seconds: int = DEFAULT_COMPACT_WINDOW_SECONDS,
    max_depth_diff: int = DEFAULT_MAX_DEPTH_DIFF,
    depth_penalty: float = DEFAULT_DEPTH_PENALTY,
) -> list[FolderEvent]:
    """Stage 2: O(N^2) order-preserving interval partition DP over one contiguous run.

    ``run`` must be sorted by ``timestamp`` descending. Only contiguous slices
    belonging to the same ``mod_folder`` (``cmid``) within ``window_seconds``
    and with ``max_depth - lca.depth <= max_depth_diff`` may be merged.
    """
    n = len(run)
    if n <= 1:
        return list(run)

    dp: list[float] = [0.0] * (n + 1)
    # choice[i] = (start_idx, merged_lca_parts_or_None)
    choice: list[tuple[int, tuple[str, ...] | None]] = [(0, None)] * (n + 1)

    for i in range(1, n + 1):
        # Option 1: keep run[i - 1] unmerged
        dp[i] = dp[i - 1] + 1.0
        choice[i] = (i - 1, None)

        end_ev = run[i - 1]
        lca_parts = end_ev.subdir_parts
        max_depth = 1 + len(end_ev.subdir_parts)

        # Option 2: merge contiguous slice run[j .. i-1] (count >= 2)
        for j in range(i - 2, -1, -1):
            ev = run[j]
            if ev.cmid != end_ev.cmid:
                break
            if ev.timestamp - end_ev.timestamp > window_seconds:
                break
            lca_parts = _longest_common_prefix(lca_parts, ev.subdir_parts)
            ev_depth = 1 + len(ev.subdir_parts)
            if ev_depth > max_depth:
                max_depth = ev_depth
            lca_depth = 1 + len(lca_parts)
            depth_diff = max_depth - lca_depth
            if depth_diff > max_depth_diff:
                continue
            merge_cost = 1.0 + depth_penalty * depth_diff
            cand = dp[j] + merge_cost
            if cand < dp[i]:
                dp[i] = cand
                choice[i] = (j, lca_parts)

    out_rev: list[FolderEvent] = []
    idx = n
    while idx > 0:
        start, merged_parts = choice[idx]
        if merged_parts is None:
            out_rev.append(run[idx - 1])
        else:
            slice_evs = run[start:idx]
            head = slice_evs[0]
            out_rev.append(
                FolderEvent(
                    cmid=head.cmid,
                    folder_title=head.folder_title,
                    section_rel=head.section_rel,
                    subdir_parts=merged_parts,
                    timestamp=head.timestamp,
                    file_count=sum(e.file_count for e in slice_evs),
                    is_merged=True,
                )
            )
        idx = start

    out_rev.reverse()
    return out_rev


def compact_timeline_folder_events(
    entries: Sequence[tuple[int, str, Any]],
    *,
    window_seconds: int = DEFAULT_COMPACT_WINDOW_SECONDS,
    max_depth_diff: int = DEFAULT_MAX_DEPTH_DIFF,
    depth_penalty: float = DEFAULT_DEPTH_PENALTY,
) -> list[tuple[int, str, Any]]:
    """Run Stage 2 DP on maximal contiguous runs of ``("folder_event")`` entries.

    Entries are ``(timestamp, kind, payload)`` sorted descending by timestamp.
    Non-folder entries act as hard boundaries so chronological order is never violated.
    """
    sorted_entries = sorted(entries, key=lambda e: (-e[0], e[1]))
    out: list[tuple[int, str, Any]] = []
    run: list[FolderEvent] = []

    def _flush_run() -> None:
        if not run:
            return
        for compacted in _dp_compact_folder_run(
            run,
            window_seconds=window_seconds,
            max_depth_diff=max_depth_diff,
            depth_penalty=depth_penalty,
        ):
            out.append((compacted.timestamp, "folder_event", compacted))
        run.clear()

    for ts, kind, payload in sorted_entries:
        if kind == "folder_event":
            run.append(payload)
        else:
            _flush_run()
            out.append((ts, kind, payload))
    _flush_run()
    return out


def _is_real_e3_quiz(quiz: Mapping[str, Any]) -> bool:
    """Return True for quizzes that actually have questions on E3 (not grade-only shells)."""
    if quiz.get("hasquestions") is True:
        return True
    try:
        return float(quiz.get("sumgrades") or 0) > 0.0
    except (TypeError, ValueError):
        return False


def _find_subdir_node(nodes: Sequence[VfsNode], target_parts: tuple[str, ...]) -> VfsNode | None:
    cur_list = nodes
    found: VfsNode | None = None
    for seg in target_parts:
        nxt = next((n for n in cur_list if n.kind == "subdir" and n.label == seg), None)
        if nxt is None:
            return None
        found = nxt
        cur_list = nxt.load_children()
    return found


def _clone_node_for_overview(
    node: VfsNode,
    *,
    overview_id: str,
    prefix: str,
    timestamp: int | None = None,
    label: str | None = None,
    badge: str | None = None,
    jump_meta: dict[str, Any] | None = None,
) -> VfsNode:
    new_meta = dict(node.meta)
    new_meta["prefix"] = prefix
    if jump_meta is not None:
        new_meta["overview_jump"] = jump_meta
    return VfsNode(
        id=overview_id,
        label=label if label is not None else node.label,
        kind=node.kind,
        is_dir=node.is_dir,
        badge=badge if badge is not None else node.badge,
        size=node.size,
        timestamp=timestamp if timestamp is not None else node.timestamp,
        rel_path=node.rel_path,
        downloadable=node.downloadable,
        children_loader=node.children_loader,
        preview_loader=node.preview_loader,
        export_collector=node.export_collector,
        preload_request=node.preload_request,
        preload_requests=node.preload_requests,
        auto_preview_children=node.auto_preview_children,
        expand_in_tree=node.expand_in_tree,
        on_clear=node.on_clear,
        meta=new_meta,
    )


def _prewarm_course_overview(
    client: MoodleClient,
    course_id: int,
    enabled: frozenset[str],
) -> None:
    """Batch-warm independent WS calls for the course overview via ``call_many_safe``."""
    _prewarm_global_overview(client, [course_id], enabled)


def _prewarm_global_overview(
    client: MoodleClient,
    course_ids: Sequence[int],
    enabled: frozenset[str],
) -> None:
    """Batch-warm independent WS calls across one or more courses in bounded chunks."""
    if not hasattr(client, "call_many_safe") or not course_ids:
        return
    requests_list: list[tuple[str, dict[str, Any]]] = []
    uid = 0
    if "grades" in enabled:
        try:
            uid = int(client.get_site_info()["userid"])
        except Exception:
            uid = 0
    for cid in course_ids:
        if "materials" in enabled:
            requests_list.append(("core_course_get_contents", {"courseid": int(cid)}))
            requests_list.append(("mod_folder_get_folders_by_courses", {"courseids": [int(cid)]}))
        if "announcements" in enabled or "qa" in enabled:
            requests_list.append(("mod_forum_get_forums_by_courses", {"courseids": [int(cid)]}))
        if "assignments" in enabled:
            requests_list.append(("mod_assign_get_assignments", {"courseids": [int(cid)]}))
        if "quizzes" in enabled:
            requests_list.append(("mod_quiz_get_quizzes_by_courses", {"courseids": [int(cid)]}))
        if "grades" in enabled and uid > 0:
            requests_list.append(
                ("gradereport_user_get_grade_items", {"courseid": int(cid), "userid": uid})
            )
    if "mail" in enabled:
        requests_list.append(
            ("local_dcpcmail_get_index", {"type": "inbox", "itemid": 0, "offset": 0, "limit": 50})
        )
    if "calendar" in enabled:
        requests_list.append(("core_calendar_get_action_events_by_timesort", {"limitnum": 50}))

    for i in range(0, len(requests_list), _GLOBAL_PREWARM_CHUNK_SIZE):
        try:
            client.call_many_safe(requests_list[i : i + _GLOBAL_PREWARM_CHUNK_SIZE])
        except E3Error:
            pass


def _course_term_key(parsed: ParsedCourse, startdate: int) -> tuple[Any, ...]:
    if parsed.term:
        return ("term", parsed.term)
    if startdate > 0:
        dt = datetime.fromtimestamp(startdate, tz=_TAIPEI_TZ)
        return ("span", dt.year, (dt.month - 1) // 4)
    return ("other", parsed.id)


def select_overview_courses(
    raw_courses: Sequence[Mapping[str, Any]],
    *,
    max_terms: int = 1,
    now: float | None = None,
) -> list[ParsedCourse]:
    """Select enrolled courses for the global overview using ``startdate``/``enddate`` terms.

    - ``max_terms <= 0`` returns all enrolled courses.
    - Multi-year perennial courses (no ``term`` and ``enddate - startdate > 400d``)
      do not consume term quota and are excluded when ``max_terms > 0``.
    - Active started terms (``startdate <= now <= enddate`` or ``enddate == 0``)
      are prioritized ahead of ended terms; future terms starting within 14 days
      are also included without displacing the current term.
    """
    parsed_all = [parse_course(dict(c)) for c in raw_courses]
    if max_terms <= 0 or not raw_courses:
        return parsed_all

    current_ts = time.time() if now is None else now
    started_terms: dict[tuple[Any, ...], list[tuple[int, int]]] = {}
    future_terms: dict[tuple[Any, ...], list[int]] = {}
    item_term_keys: list[tuple[Any, ...] | None] = []

    for raw, parsed in zip(raw_courses, parsed_all):
        startdate = int(raw.get("startdate") or 0)
        enddate = int(raw.get("enddate") or 0)
        is_perennial = (
            not parsed.term
            and startdate > 0
            and enddate > 0
            and (enddate - startdate) > _PERENNIAL_SPAN_SECONDS
        )
        if is_perennial:
            item_term_keys.append(None)
            continue
        tkey = _course_term_key(parsed, startdate)
        item_term_keys.append(tkey)
        if startdate > current_ts:
            future_terms.setdefault(tkey, []).append(startdate)
        else:
            started_terms.setdefault(tkey, []).append((startdate, enddate))

    chosen_keys: set[tuple[Any, ...]] = set()
    if started_terms:
        ranked_started = sorted(
            started_terms.items(),
            key=lambda kv: (
                any(end == 0 or end >= current_ts for _, end in kv[1]),
                max(start for start, _ in kv[1]),
            ),
            reverse=True,
        )
        for tkey, _ in ranked_started[:max_terms]:
            chosen_keys.add(tkey)
        for tkey, starts in future_terms.items():
            if min(starts) - current_ts <= _UPCOMING_TERM_LEAD_SECONDS:
                chosen_keys.add(tkey)
    else:
        ranked_future = sorted(future_terms.items(), key=lambda kv: min(kv[1]))
        for tkey, _ in ranked_future[:max_terms]:
            chosen_keys.add(tkey)

    return [
        parsed
        for parsed, tkey in zip(parsed_all, item_term_keys)
        if tkey is not None and tkey in chosen_keys
    ]


def _is_client_bypassing(client: MoodleClient) -> bool:
    checker = getattr(client, "_is_bypassing", None)
    return bool(callable(checker) and checker())


def _run_in_thread(client: MoodleClient, bypass: bool, fn: Callable[[], Any]) -> Any:
    if bypass and hasattr(client, "bypass_cache"):
        with client.bypass_cache():
            return fn()
    return fn()


def _build_overview_assignment_node(
    client: MoodleClient,
    course_id: int,
    title: str,
    assign: dict[str, Any],
    *,
    id_prefix: str,
    jump_root_prefix: Sequence[str],
    global_mode: bool,
) -> tuple[VfsNode, int]:
    due_ts = int(assign.get("effective_duedate") or assign.get("duedate") or 0)
    allow_ts = int(assign.get("allowsubmissionsfromdate") or 0)
    mod_ts = int(assign.get("timemodified") or 0)
    ts = due_ts or allow_ts or mod_ts
    base_node = _assignment_node(client, course_id, assign, is_staff=False)
    aid = int(assign.get("id") or 0)
    ov_node = _clone_node_for_overview(
        base_node,
        overview_id=f"{id_prefix}:{course_id}:assign:{aid}",
        prefix=title if global_mode else "ASSIGN",
        timestamp=ts,
        jump_meta={
            "domain": "assignments",
            "target_id": base_node.id,
            "path_ids": [*jump_root_prefix, f"c:{course_id}:assignments", base_node.id],
        },
    )
    return ov_node, ts


def _assemble_overview_nodes(
    upcoming: Sequence[VfsNode],
    recent: Sequence[VfsNode],
    *,
    client: MoodleClient,
    global_mode: bool,
) -> list[VfsNode]:
    up_sorted = sorted(upcoming, key=lambda n: (n.timestamp or 0, n.label.lower()))
    rec_sorted = sorted(recent, key=lambda n: (-(n.timestamp or 0), n.label.lower()))
    return compact_overview_grade_batches(
        up_sorted, client=client, global_mode=global_mode
    ) + compact_overview_grade_batches(
        rec_sorted, client=client, global_mode=global_mode
    )


def _hydrate_course_assignments(
    client: MoodleClient,
    course_id: int,
    title: str,
    raw_assignments: Sequence[dict[str, Any]],
    *,
    current_ts: float,
    global_mode: bool,
) -> dict[str, tuple[VfsNode, int]]:
    """Stage 2: batch-fetch submission statuses and return hydrated overview nodes keyed by ID."""
    if not raw_assignments or not hasattr(client, "call_many_safe"):
        return {}
    id_prefix = "gov" if global_mode else "ov"
    jump_root_prefix: list[str] = ["courses", f"course:{course_id}"] if global_mode else []
    updates: dict[str, tuple[VfsNode, int]] = {}
    for i in range(0, len(raw_assignments), _STATUS_HYDRATE_CHUNK_SIZE):
        chunk = raw_assignments[i : i + _STATUS_HYDRATE_CHUNK_SIZE]
        reqs = [
            ("mod_assign_get_submission_status", {"assignid": int(a["id"])})
            for a in chunk
            if a.get("id") is not None
        ]
        if not reqs:
            continue
        try:
            results = client.call_many_safe(reqs)
        except E3Error:
            continue
        chunk_with_id = [a for a in chunk if a.get("id") is not None]
        for raw_assign, entry in zip(chunk_with_id, results):
            if not isinstance(entry, dict) or not entry.get("ok"):
                continue
            data = entry.get("data")
            # Teachers/TAs receive gradingsummary without lastattempt/feedback;
            # keep Stage 1 neutral time state instead of mislabeling as LATE.
            if not isinstance(data, dict) or ("lastattempt" not in data and "feedback" not in data):
                continue
            hydrated = normalize_assignment(raw_assign, data, now=current_ts)
            ov_node, ts = _build_overview_assignment_node(
                client,
                course_id,
                title,
                hydrated,
                id_prefix=id_prefix,
                jump_root_prefix=jump_root_prefix,
                global_mode=global_mode,
            )
            updates[ov_node.id] = (ov_node, ts)
    return updates


def _apply_hydrated_assignments(
    upcoming: list[VfsNode],
    recent: list[VfsNode],
    updates: Mapping[str, tuple[VfsNode, int]],
    *,
    current_ts: float,
) -> bool:
    if not updates:
        return False
    upcoming[:] = [n for n in upcoming if n.id not in updates]
    recent[:] = [n for n in recent if n.id not in updates]
    for node, ts in updates.values():
        if ts > current_ts:
            node.meta["overview_bucket"] = "upcoming"
            upcoming.append(node)
        else:
            node.meta["overview_bucket"] = "recent"
            recent.append(node)
    return True


def _collect_course_overview_nodes(
    client: MoodleClient,
    course: ParsedCourse,
    *,
    enabled: frozenset[str],
    current_ts: float,
    page_cache: _ClosureCache,
    window_seconds: int = DEFAULT_COMPACT_WINDOW_SECONDS,
    global_mode: bool = False,
    prefetched_mail: Sequence[Any] | None = None,
    prefetched_calendar: Sequence[dict[str, Any]] | None = None,
    collected_assignments: list[dict[str, Any]] | None = None,
) -> tuple[list[VfsNode], list[VfsNode]]:
    """Collect ``(upcoming, recent)`` overview nodes for a single course."""
    if not enabled:
        return [], []

    course_id = course.id
    title = course.display_title
    jump_root_prefix: list[str] = ["courses", f"course:{course_id}"] if global_mode else []

    raw_timeline: list[tuple[int, str, Any]] = []
    folder_items_by_cmid: dict[int, MaterialItem] = {}

    # 1. Materials
    if "materials" in enabled:
        try:
            mat: CourseMaterials = get_course_materials(client, course_id)
        except E3Error:
            mat = CourseMaterials(
                course_id=course_id,
                sections=[],
                items=[],
                folders=[],
                resources=[],
                urls=[],
                pages=[],
                labels=[],
                supervideo_items=[],
            )
        for item in mat.items:
            if item.modname == "supervideo" or item.modname == "label":
                continue
            if item.modname == "folder":
                folder_items_by_cmid[item.cmid] = item
                for fev in cluster_folder_item_events(item, window_seconds=window_seconds):
                    raw_timeline.append((fev.timestamp, "folder_event", fev))
            elif item.timemodified > 0:
                raw_timeline.append((int(item.timemodified), "material_item", item))

    # 2. Announcements & Q&A
    if "announcements" in enabled or "qa" in enabled:
        try:
            ann_data = get_course_announcements(
                client,
                course_id,
                include_posts=False,
                include_qa=True,
                filter_expired=False,
                all_pages=True,
            )
            discussions = list(ann_data.get("discussions") or [])
        except E3Error:
            discussions = []
        forum_names = {str(d.get("forum_name") or "announcements") for d in discussions}
        multi_forum = len(forum_names) > 1
        for disc in discussions:
            ftype = str(disc.get("forum_type") or "").strip().lower()
            is_news = ftype == "news"
            if is_news and "announcements" not in enabled:
                continue
            if not is_news and "qa" not in enabled:
                continue
            ts = int(disc.get("post_time") or disc.get("timestart") or disc.get("created") or 0)
            if ts <= 0:
                continue
            raw_timeline.append((ts, "discussion", (disc, is_news, multi_forum)))

    # 3. Assignments (no per-assignment status calls)
    if "assignments" in enabled:
        try:
            assignments = get_course_assignments(client, course_id, include_status=False)
        except E3Error:
            assignments = []
        for assign in assignments:
            due_ts = int(assign.get("effective_duedate") or assign.get("duedate") or 0)
            allow_ts = int(assign.get("allowsubmissionsfromdate") or 0)
            mod_ts = int(assign.get("timemodified") or 0)
            ts = due_ts or allow_ts or mod_ts
            if ts <= 0:
                continue
            if collected_assignments is not None:
                collected_assignments.append(assign.get("raw") or assign)
            raw_timeline.append((ts, "assignment", assign))

    # 4. Quizzes (strict: real E3 quizzes with questions AND timeclose > 0)
    if "quizzes" in enabled:
        try:
            quizzes = get_course_quizzes(client, course_id, include_reviews=False)
        except E3Error:
            quizzes = []
        for quiz in quizzes:
            if not _is_real_e3_quiz(quiz):
                continue
            tclose = int(quiz.get("timeclose") or 0)
            if tclose <= 0:
                continue
            raw_timeline.append((tclose, "quiz", quiz))

    # 5. Grades (released items with gradedategraded > 0)
    if "grades" in enabled:
        try:
            grade_items = get_course_grade_items(
                client,
                course_id,
                include_hidden=True,
                include_categories=False,
            )
        except E3Error:
            grade_items = []
        for idx, gitem in enumerate(grade_items):
            if gitem.get("itemtype") in ("course", "category"):
                continue
            if not gitem.get("is_released"):
                continue
            graded_ts = int(gitem.get("gradedategraded") or 0)
            if graded_ts <= 0:
                continue
            raw_timeline.append((graded_ts, "grade", (idx, gitem)))

    # 6. Mail (filtered to course_id)
    if "mail" in enabled:
        messages: Sequence[Any]
        if prefetched_mail is not None:
            messages = prefetched_mail
        else:
            try:
                mail_data = list_mail(client, folder="inbox", limit=50)
                messages = list(mail_data.get("messages") or [])
            except (E3Error, ValueError):
                messages = []
        for idx, msg in enumerate(messages):
            msg_dict: dict[str, Any] = msg.to_dict() if hasattr(msg, "to_dict") else dict(msg)
            c_obj = msg_dict.get("course")
            msg_cid = int(c_obj.get("id") or 0) if isinstance(c_obj, Mapping) else 0
            if msg_cid != course_id:
                continue
            ts = int(msg_dict.get("time") or 0)
            if ts <= 0:
                continue
            raw_timeline.append((ts, "mail", (idx, msg_dict)))

    # 7. Calendar (deduplicated: exclude assign/quiz events)
    if "calendar" in enabled:
        events: Sequence[dict[str, Any]]
        if prefetched_calendar is not None:
            events = prefetched_calendar
        else:
            try:
                events = get_action_events(client, limit=50)
            except E3Error:
                events = []
        for idx, ev in enumerate(events):
            c_obj = ev.get("course") or {}
            ev_cid = int(c_obj.get("id") or 0) if isinstance(c_obj, Mapping) else 0
            if ev_cid != course_id:
                continue
            modname = str(ev.get("modulename") or "").strip().lower()
            if modname in ("assign", "quiz"):
                continue
            ts = int(ev.get("timesort") or ev.get("timestart") or 0)
            if ts <= 0:
                continue
            raw_timeline.append((ts, "calendar", (idx, ev)))

    # Run Stage 2 DP compaction across contiguous folder_event runs
    compacted = compact_timeline_folder_events(raw_timeline, window_seconds=window_seconds)

    upcoming: list[VfsNode] = []
    recent: list[VfsNode] = []
    id_prefix = "gov" if global_mode else "ov"

    def _append_node(node: VfsNode, ts: int) -> None:
        if ts > current_ts:
            node.meta["overview_bucket"] = "upcoming"
            upcoming.append(node)
        else:
            node.meta["overview_bucket"] = "recent"
            recent.append(node)

    for ts, kind, payload in compacted:
        if kind == "folder_event":
            folder_ev: FolderEvent = payload
            item = folder_items_by_cmid[folder_ev.cmid]
            base_node = _material_item_node(client, course_id, item, page_cache=page_cache)
            sub_str = "/".join(folder_ev.subdir_parts)
            jump_path = [
                *jump_root_prefix,
                f"c:{course_id}:materials",
                f"c:{course_id}:sec:{folder_ev.section_rel}",
                f"c:{course_id}:m:{folder_ev.cmid}",
            ]
            for k in range(1, len(folder_ev.subdir_parts) + 1):
                jump_path.append(
                    f"c:{course_id}:m:{folder_ev.cmid}:subdir:{'/'.join(folder_ev.subdir_parts[:k])}"
                )
            jump_meta = {
                "domain": "materials",
                "target_id": jump_path[-1],
                "path_ids": jump_path,
            }
            badge = f"{folder_ev.file_count}f" if folder_ev.file_count > 0 else "DIR"
            prefix = title if global_mode else "FILE"
            if folder_ev.subdir_parts:
                tree_nodes = _build_folder_tree_nodes(
                    item.files, prefix=f"c:{course_id}:m:{folder_ev.cmid}"
                )
                sub_node = _find_subdir_node(tree_nodes, folder_ev.subdir_parts)
                target = sub_node if sub_node is not None else base_node
                ov_node = _clone_node_for_overview(
                    target,
                    overview_id=f"{id_prefix}:{course_id}:mat:{folder_ev.cmid}:{sub_str}:{ts}",
                    prefix=prefix,
                    label=f"{folder_ev.folder_title}/{sub_str}",
                    timestamp=ts,
                    badge=badge,
                    jump_meta=jump_meta,
                )
            else:
                ov_node = _clone_node_for_overview(
                    base_node,
                    overview_id=f"{id_prefix}:{course_id}:mat:{folder_ev.cmid}::{ts}",
                    prefix=prefix,
                    timestamp=ts,
                    badge=badge,
                    jump_meta=jump_meta,
                )
            _append_node(ov_node, ts)

        elif kind == "material_item":
            item = payload
            base_node = _material_item_node(client, course_id, item, page_cache=page_cache)
            sec_name = item.section_name or f"section_{item.section_id}"
            sec_rel = _safe_segment(sec_name, "general")
            cat_prefix = "PAGE" if item.modname in ("page", "book") else ("URL" if item.modname == "url" else "FILE")
            jump_meta = {
                "domain": "materials",
                "target_id": base_node.id,
                "path_ids": [
                    *jump_root_prefix,
                    f"c:{course_id}:materials",
                    f"c:{course_id}:sec:{sec_rel}",
                    base_node.id,
                ],
            }
            ov_node = _clone_node_for_overview(
                base_node,
                overview_id=f"{id_prefix}:{course_id}:mat:{item.cmid}:{ts}",
                prefix=title if global_mode else cat_prefix,
                timestamp=ts,
                jump_meta=jump_meta,
            )
            _append_node(ov_node, ts)

        elif kind == "discussion":
            disc, is_news, multi_forum = payload
            disc_id = int(disc.get("discussion") or disc.get("id") or 0)
            fname = str(disc.get("forum_name") or "announcements")
            frel = _safe_segment(fname, "forum")
            if multi_forum:
                canon_prefix = f"c:{course_id}:f:{frel}"
                jump_path = [
                    *jump_root_prefix,
                    f"c:{course_id}:announcements",
                    f"c:{course_id}:forum:{frel}",
                    f"{canon_prefix}:disc:{disc_id}",
                ]
            else:
                canon_prefix = f"c:{course_id}:ann"
                jump_path = [
                    *jump_root_prefix,
                    f"c:{course_id}:announcements",
                    f"{canon_prefix}:disc:{disc_id}",
                ]
            base_node = _discussion_node(client, disc, prefix=canon_prefix)
            replies = int(disc.get("numreplies") or 0)
            pinned = bool(disc.get("pinned"))
            cat_label = "ANNO" if is_news else "Q&A"
            badge_parts: list[str] = []
            if global_mode:
                badge_parts.append(cat_label)
            if pinned:
                badge_parts.append("PIN")
            if replies > 0:
                badge_parts.append(f"{replies}r")
            badge_str = " ".join(badge_parts) if badge_parts else base_node.badge
            ov_node = _clone_node_for_overview(
                base_node,
                overview_id=f"{id_prefix}:{course_id}:disc:{disc_id}",
                prefix=title if global_mode else cat_label,
                timestamp=ts,
                badge=badge_str,
                jump_meta={
                    "domain": "announcements",
                    "target_id": base_node.id,
                    "path_ids": jump_path,
                },
            )
            _append_node(ov_node, ts)

        elif kind == "assignment":
            assign = payload
            ov_node, _ = _build_overview_assignment_node(
                client,
                course_id,
                title,
                assign,
                id_prefix=id_prefix,
                jump_root_prefix=jump_root_prefix,
                global_mode=global_mode,
            )
            _append_node(ov_node, ts)

        elif kind == "quiz":
            quiz = payload
            base_node = _quiz_node(client, course_id, quiz)
            qid = int(quiz.get("id") or 0)
            ov_node = _clone_node_for_overview(
                base_node,
                overview_id=f"{id_prefix}:{course_id}:quiz:{qid}",
                prefix=title if global_mode else "QUIZ",
                timestamp=ts,
                jump_meta={
                    "domain": "quizzes",
                    "target_id": base_node.id,
                    "path_ids": [*jump_root_prefix, f"c:{course_id}:quizzes", base_node.id],
                },
            )
            _append_node(ov_node, ts)

        elif kind == "grade":
            g_idx, gitem = payload
            name = str(gitem.get("itemname") or gitem.get("itemtype") or f"item_{g_idx}")
            clean_grade = _strip_grade_html(gitem.get("gradeformatted"))
            hidden = " (hidden)" if gitem.get("gradeishidden") else ""

            def _grade_preview(it: dict[str, Any] = gitem, _n: str = name, _cg: str = clean_grade) -> str:
                lines = [
                    f"# {_n}",
                    "",
                    f"- Grade: {_cg}",
                    f"- Range: {it.get('rangeformatted') or '-'}",
                    f"- Percentage: {it.get('percentageformatted') or '-'}",
                    f"- Weight: {it.get('weightformatted') or '-'}",
                    f"- Graded: {_fmt_ts(int(it.get('gradedategraded') or 0) or None)}",
                    f"- Hidden: {'yes' if it.get('gradeishidden') else 'no'}",
                ]
                if it.get("feedback"):
                    lines.extend(
                        ["", "## Feedback", "", html_to_markdown(str(it["feedback"]), base_url=client.base_url)]
                    )
                return "\n".join(lines)

            def _grade_export(dest_root: Path, _item: dict[str, Any] = gitem) -> ExportPlan:
                single = [_item]
                return ExportPlan(
                    generated=[
                        GeneratedFile(
                            dest_root / "grades.json",
                            json.dumps(single, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        ),
                        GeneratedFile(
                            dest_root / "grades.md",
                            _grades_to_md(title, single, base_url=client.base_url),
                        ),
                    ]
                )

            canon_id = f"c:{course_id}:grade:{g_idx}"
            ov_node = VfsNode(
                id=f"{id_prefix}:{course_id}:grade:{g_idx}",
                label=name,
                kind="grade",
                is_dir=False,
                badge=f"{clean_grade}{hidden}",
                timestamp=ts,
                preview_loader=_grade_preview,
                export_collector=_grade_export,
                meta={
                    "prefix": title if global_mode else "GRADE",
                    "web_url": _site_url(client, f"grade/report/user/index.php?id={course_id}"),
                    "overview_course_id": course_id,
                    "overview_course_title": title,
                    "overview_grade_record": gitem,
                    "overview_jump": {
                        "domain": "grades",
                        "target_id": canon_id,
                        "path_ids": [*jump_root_prefix, f"c:{course_id}:grades", canon_id],
                    },
                    "batch_export": _make_batch_export_meta(
                        kind="grades",
                        group_id=f"c:{course_id}:grades",
                        title=title,
                        stem="grades",
                        record=gitem,
                        to_md=lambda recs: _grades_to_md(title, recs, base_url=client.base_url),
                    ),
                },
            )
            _append_node(ov_node, ts)

        elif kind == "mail":
            m_idx, msg_dict = payload
            subject = str(msg_dict.get("subject") or "-")
            sender_obj = msg_dict.get("sender")
            sender = str(
                sender_obj.get("fullname") if isinstance(sender_obj, Mapping) else (sender_obj or "-")
            ) or "-"
            unread = bool(msg_dict.get("unread"))
            att_count = int(msg_dict.get("attachments") or 0)

            def _mail_preview(
                _sub: str = subject,
                _snd: str = sender,
                _u: bool = unread,
                _t: int = ts,
                _a: int = att_count,
            ) -> str:
                return "\n".join(
                    [
                        f"# {_sub}",
                        "",
                        f"- From: {_snd}",
                        f"- Course: {title}",
                        f"- Time: {_fmt_ts(_t)}",
                        f"- Status: {'unread' if _u else 'read'}",
                        f"- Attachments: {_a}",
                        "",
                        "_Note: Message bodies are not opened to preserve read state._",
                    ]
                )

            def _mail_export(dest_root: Path, _rec: dict[str, Any] = msg_dict) -> ExportPlan:
                single = [_rec]
                return ExportPlan(
                    generated=[
                        GeneratedFile(
                            dest_root / "inbox.json",
                            json.dumps(single, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        ),
                        GeneratedFile(dest_root / "inbox.md", _mail_to_md("inbox", single)),
                    ]
                )

            mail_badge = "UNREAD" if unread else ("MAIL" if global_mode else "READ")
            mail_id_raw = msg_dict.get("id")
            mail_id: int | None = None
            if mail_id_raw is not None:
                try:
                    mail_id = int(mail_id_raw)
                except (TypeError, ValueError):
                    mail_id = None
            mail_ov_meta: dict[str, Any] = {
                "prefix": title if global_mode else "MAIL",
                "overview_jump": {
                    "domain": "mail",
                    "target_id": f"mail:inbox:{m_idx}",
                    "path_ids": ["mail:inbox", f"mail:inbox:{m_idx}"],
                    "anchor": "root",
                },
                "batch_export": _make_batch_export_meta(
                    kind="mail",
                    group_id="mail:inbox",
                    title="inbox",
                    stem="inbox",
                    record=msg_dict,
                    to_md=lambda recs: _mail_to_md("inbox", recs),
                ),
            }
            mail_ov_url = _safe_mail_web_url(client.base_url, mail_id)
            if mail_ov_url:
                mail_ov_meta["web_url"] = mail_ov_url
            ov_node = VfsNode(
                id=f"{id_prefix}:{course_id}:mail:{msg_dict.get('id') or m_idx}",
                label=subject,
                kind="mail",
                is_dir=False,
                badge=mail_badge,
                timestamp=ts,
                preview_loader=_mail_preview,
                export_collector=_mail_export,
                meta=mail_ov_meta,
            )
            _append_node(ov_node, ts)

        elif kind == "calendar":
            ev_idx, ev = payload
            ev_title = str(ev.get("normalized_name") or ev.get("name") or f"event_{ev_idx}")
            ev_kind = str(ev.get("reminder_kind") or ev.get("eventtype") or "-").upper()

            def _cal_preview(_ev: dict[str, Any] = ev, _t: str = ev_title, _ts: int = ts, _k: str = ev_kind) -> str:
                lines = [
                    f"# {_t}",
                    "",
                    f"- Kind: `{_k}`",
                    f"- Course: {title}",
                    f"- Due / Start: {_fmt_ts(_ts)}",
                ]
                if _ev.get("description"):
                    lines.extend(["", html_to_markdown(str(_ev["description"]), base_url=client.base_url)])
                return "\n".join(lines)

            def _cal_export(dest_root: Path, _ev: dict[str, Any] = ev) -> ExportPlan:
                single = [_ev]
                return ExportPlan(
                    generated=[
                        GeneratedFile(
                            dest_root / "calendar.json",
                            json.dumps(single, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        ),
                        GeneratedFile(dest_root / "calendar.md", _calendar_to_md("calendar", single)),
                    ]
                )

            ov_node = VfsNode(
                id=f"{id_prefix}:{course_id}:cal:{ev.get('id') or ev_idx}",
                label=ev_title,
                kind="event",
                is_dir=False,
                badge=ev_kind,
                timestamp=ts,
                preview_loader=_cal_preview,
                export_collector=_cal_export,
                meta={
                    "prefix": title if global_mode else "EVENT",
                    "web_url": (
                        _http_url_or_none(ev.get("url"))
                        or _site_url(client, "calendar/view.php?view=upcoming")
                    ),
                    "overview_jump": {
                        "domain": "calendar",
                        "target_id": f"cal:{ev_idx}",
                        "path_ids": ["calendar", f"cal:{ev_idx}"],
                        "anchor": "root",
                    },
                    "batch_export": _make_batch_export_meta(
                        kind="calendar",
                        group_id="calendar:action",
                        title="calendar",
                        stem="calendar",
                        record=ev,
                        to_md=lambda recs: _calendar_to_md("calendar", recs),
                    ),
                },
            )
            _append_node(ov_node, ts)

    return upcoming, recent


def _clone_grade_child(node: VfsNode) -> VfsNode:
    """Clone a grade node for inside a batch directory without a redundant prefix."""
    child_meta = dict(node.meta)
    child_meta.pop("prefix", None)
    return VfsNode(
        id=node.id,
        label=node.label,
        kind=node.kind,
        is_dir=node.is_dir,
        badge=node.badge,
        size=node.size,
        timestamp=node.timestamp,
        rel_path=node.rel_path,
        downloadable=node.downloadable,
        children_loader=node.children_loader,
        preview_loader=node.preview_loader,
        export_collector=node.export_collector,
        preload_request=node.preload_request,
        preload_requests=node.preload_requests,
        auto_preview_children=node.auto_preview_children,
        expand_in_tree=node.expand_in_tree,
        on_clear=node.on_clear,
        meta=child_meta,
    )


def compact_overview_grade_batches(
    nodes: Sequence[VfsNode],
    *,
    client: MoodleClient,
    global_mode: bool = False,
    window_seconds: int = DEFAULT_GRADE_BATCH_WINDOW_SECONDS,
) -> list[VfsNode]:
    """Merge contiguous same-course ``grade`` nodes within *window_seconds* (``count >= 2``).

    Preserves strict chronological order: any non-grade node or grade belonging
    to another course terminates the current run.
    """
    out: list[VfsNode] = []
    run: list[VfsNode] = []
    run_cid: int | None = None
    batch_seq = 0
    id_prefix = "gov" if global_mode else "ov"

    def _emit_batch(batch: list[VfsNode]) -> None:
        nonlocal batch_seq
        if len(batch) < 2:
            out.extend(batch)
            return
        head = batch[0]
        cid = int(head.meta["overview_course_id"])
        course_title = str(head.meta.get("overview_course_title") or cid)
        head_ts = head.timestamp
        if global_mode:
            batch_label = "Grades"
            prefix = course_title
            jump_path = ["courses", f"course:{cid}", f"c:{cid}:grades"]
        else:
            names = [n.label for n in batch]
            if len(names) == 2:
                batch_label = f"Grades ({names[0]}, {names[1]})"
            else:
                batch_label = f"Grades ({names[0]}, {names[1]} +{len(names) - 2})"
            prefix = "GRADE"
            jump_path = [f"c:{cid}:grades"]

        child_nodes = [_clone_grade_child(n) for n in batch]
        canon_ids = [
            str(n.meta["overview_jump"]["target_id"])
            for n in batch
            if isinstance(n.meta.get("overview_jump"), Mapping)
            and n.meta["overview_jump"].get("target_id")
        ]
        records = [
            n.meta["overview_grade_record"]
            for n in batch
            if "overview_grade_record" in n.meta
        ]

        def _batch_children(_children: list[VfsNode] = child_nodes) -> list[VfsNode]:
            return list(_children)

        def _batch_export(
            dest_root: Path,
            _recs: list[Any] = records,
            _title: str = course_title,
        ) -> ExportPlan:
            return ExportPlan(
                generated=[
                    GeneratedFile(
                        dest_root / "grades.json",
                        json.dumps(_recs, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    ),
                    GeneratedFile(
                        dest_root / "grades.md",
                        _grades_to_md(_title, _recs, base_url=client.base_url),
                    ),
                ]
            )

        batch_id = f"{id_prefix}:{cid}:grade_batch:{head_ts or 0}:{len(batch)}:{batch_seq}"
        batch_seq += 1
        out.append(
            VfsNode(
                id=batch_id,
                label=batch_label,
                kind="grade_batch",
                is_dir=True,
                badge=f"{len(batch)}g",
                timestamp=head_ts,
                rel_path="grades",
                downloadable=True,
                auto_preview_children=True,
                children_loader=_batch_children,
                export_collector=_batch_export,
                meta={
                    "prefix": prefix,
                    "web_url": _site_url(client, f"grade/report/user/index.php?id={cid}"),
                    "overview_bucket": str(head.meta.get("overview_bucket") or "recent"),
                    "overview_jump": {
                        "domain": "grades",
                        "target_id": canon_ids[0] if canon_ids else f"c:{cid}:grades",
                        "path_ids": jump_path,
                        "focus_id": canon_ids[0] if canon_ids else None,
                        "highlight_ids": canon_ids,
                    },
                },
            )
        )

    def _flush_run() -> None:
        nonlocal run_cid
        if not run:
            return
        batch: list[VfsNode] = [run[0]]
        anchor_ts = run[0].timestamp or 0
        for node in run[1:]:
            node_ts = node.timestamp or 0
            if abs(anchor_ts - node_ts) <= window_seconds:
                batch.append(node)
            else:
                _emit_batch(batch)
                batch = [node]
                anchor_ts = node_ts
        _emit_batch(batch)
        run.clear()
        run_cid = None

    for node in nodes:
        cid_raw = node.meta.get("overview_course_id") if node.kind == "grade" else None
        if cid_raw is not None:
            cid = int(cid_raw)
            if run_cid is None or run_cid == cid:
                run_cid = cid
                run.append(node)
                continue
        _flush_run()
        if cid_raw is not None:
            run_cid = int(cid_raw)
            run.append(node)
        else:
            out.append(node)
    _flush_run()
    return out


def build_course_overview_root(
    client: MoodleClient,
    course: ParsedCourse,
    *,
    include_types: Sequence[str] | None = None,
    now: float | None = None,
    label: str = "overview",
    window_seconds: int = DEFAULT_COMPACT_WINDOW_SECONDS,
) -> VfsNode:
    """Build a course's chronological ``overview/`` VFS directory.

    Items with ``timestamp > now`` are placed in ``upcoming`` (ascending,
    soonest first); items with ``timestamp <= now`` go into ``recent``
    (descending, newest first).
    """
    enabled = frozenset(
        OVERVIEW_INCLUDE_CHOICES if include_types is None else (t.lower() for t in include_types)
    )
    course_id = course.id
    cache = _ClosureCache()
    page_cache = _ClosureCache()

    def _clear() -> None:
        cache.clear()
        page_cache.clear()

    def _load_entries_progressive(
        on_progress: Callable[[list[VfsNode] | None, str | None], None] | None,
    ) -> list[VfsNode]:
        if not enabled:
            return []
        current_ts = time.time() if now is None else now
        _prewarm_course_overview(client, course_id, enabled)
        assign_raws: list[dict[str, Any]] = []
        upcoming, recent = _collect_course_overview_nodes(
            client,
            course,
            enabled=enabled,
            current_ts=current_ts,
            page_cache=page_cache,
            window_seconds=window_seconds,
            global_mode=False,
            collected_assignments=assign_raws,
        )
        stage1_nodes = _assemble_overview_nodes(
            upcoming, recent, client=client, global_mode=False
        )
        if not assign_raws:
            return stage1_nodes
        if on_progress is not None:
            on_progress(stage1_nodes, "Syncing assignment statuses...")
        updates = _hydrate_course_assignments(
            client,
            course_id,
            course.display_title,
            assign_raws,
            current_ts=current_ts,
            global_mode=False,
        )
        if _apply_hydrated_assignments(upcoming, recent, updates, current_ts=current_ts):
            return _assemble_overview_nodes(upcoming, recent, client=client, global_mode=False)
        return stage1_nodes

    return VfsNode(
        id=f"c:{course_id}:overview",
        label=label,
        kind="overview",
        is_dir=True,
        badge="OVERVIEW",
        rel_path="overview",
        downloadable=False,
        children_loader=lambda: _load_entries_progressive(None),
        progressive_children_loader=_load_entries_progressive,
        on_clear=_clear,
        meta={"overview_sections": True},
    )


def build_global_overview_root(
    client: MoodleClient,
    *,
    include_test_zone: bool = False,
    include_types: Sequence[str] | None = None,
    max_terms: int = 1,
    now: float | None = None,
    label: str = "overview",
    window_seconds: int = DEFAULT_COMPACT_WINDOW_SECONDS,
) -> VfsNode:
    """Build the workspace-level chronological ``overview/`` directory across recent active terms.

    Sets ``auto_preview_children=False`` so startup and cursor hover emit zero
    extra network calls; pressing ``Enter`` or ``r`` loads and caches the timeline.
    """
    enabled = frozenset(
        OVERVIEW_INCLUDE_CHOICES if include_types is None else (t.lower() for t in include_types)
    )
    page_cache = _ClosureCache()

    def _load_entries_progressive(
        on_progress: Callable[[list[VfsNode] | None, str | None], None] | None,
    ) -> list[VfsNode]:
        if not enabled:
            return []
        current_ts = time.time() if now is None else now
        try:
            raw_courses = get_enrolled_courses(
                client, include_test_zone=include_test_zone, strip_images=True
            )
        except E3Error:
            return []
        selected = select_overview_courses(raw_courses, max_terms=max_terms, now=current_ts)
        if not selected:
            return []

        is_bypass = _is_client_bypassing(client)
        if "grades" in enabled:
            try:
                client.get_site_info()
            except Exception:
                pass

        # Pre-warm shared mail/calendar calls in a single batch when both are enabled.
        shared_reqs: list[tuple[str, dict[str, Any]]] = []
        if "mail" in enabled:
            shared_reqs.append(
                ("local_dcpcmail_get_index", {"type": "inbox", "itemid": 0, "offset": 0, "limit": 50})
            )
        if "calendar" in enabled:
            shared_reqs.append(("core_calendar_get_action_events_by_timesort", {"limitnum": 50}))
        if len(shared_reqs) > 1 and hasattr(client, "call_many_safe"):
            try:
                client.call_many_safe(shared_reqs)
            except E3Error:
                pass

        prefetched_mail: list[Any] | None = None
        if "mail" in enabled:
            try:
                mail_data = list_mail(client, folder="inbox", limit=50)
                prefetched_mail = list(mail_data.get("messages") or [])
            except (E3Error, ValueError):
                prefetched_mail = []

        prefetched_calendar: list[dict[str, Any]] | None = None
        if "calendar" in enabled:
            try:
                prefetched_calendar = list(get_action_events(client, limit=50))
            except E3Error:
                prefetched_calendar = []

        course_enabled = enabled - {"mail", "calendar"}

        def _load_one_course(
            course: ParsedCourse,
        ) -> tuple[ParsedCourse, list[VfsNode], list[VfsNode], list[dict[str, Any]]]:
            def _work() -> tuple[ParsedCourse, list[VfsNode], list[VfsNode], list[dict[str, Any]]]:
                _prewarm_course_overview(client, course.id, course_enabled)
                raw_assigns: list[dict[str, Any]] = []
                c_up, c_rec = _collect_course_overview_nodes(
                    client,
                    course,
                    enabled=enabled,
                    current_ts=current_ts,
                    page_cache=page_cache,
                    window_seconds=window_seconds,
                    global_mode=True,
                    prefetched_mail=prefetched_mail,
                    prefetched_calendar=prefetched_calendar,
                    collected_assignments=raw_assigns,
                )
                return course, c_up, c_rec, raw_assigns

            return _run_in_thread(client, is_bypass, _work)

        all_upcoming: list[VfsNode] = []
        all_recent: list[VfsNode] = []
        courses_with_assigns: list[tuple[ParsedCourse, list[dict[str, Any]]]] = []
        total_courses = len(selected)
        done_courses = 0

        with ThreadPoolExecutor(
            max_workers=min(_OVERVIEW_MAX_WORKERS, total_courses)
        ) as pool:
            if on_progress is not None:
                on_progress(None, f"Loading overview (0/{total_courses} courses)...")
            futures = [pool.submit(_load_one_course, course) for course in selected]
            for fut in as_completed(futures):
                course, c_up, c_rec, raw_assigns = fut.result()
                all_upcoming.extend(c_up)
                all_recent.extend(c_rec)
                if raw_assigns:
                    courses_with_assigns.append((course, raw_assigns))
                done_courses += 1
                if on_progress is not None:
                    if done_courses < total_courses:
                        on_progress(
                            None, f"Loading overview ({done_courses}/{total_courses} courses)..."
                        )
                    elif courses_with_assigns:
                        on_progress(
                            _assemble_overview_nodes(
                                all_upcoming, all_recent, client=client, global_mode=True
                            ),
                            "Syncing assignment statuses...",
                        )

        if courses_with_assigns:
            total_hydrate = len(courses_with_assigns)
            hydrated_done = 0

            def _hydrate_one(
                course: ParsedCourse, raw_assigns: list[dict[str, Any]]
            ) -> dict[str, tuple[VfsNode, int]]:
                return _run_in_thread(
                    client,
                    is_bypass,
                    lambda: _hydrate_course_assignments(
                        client,
                        course.id,
                        course.display_title,
                        raw_assigns,
                        current_ts=current_ts,
                        global_mode=True,
                    ),
                )

            with ThreadPoolExecutor(
                max_workers=min(_OVERVIEW_MAX_WORKERS, total_hydrate)
            ) as pool:
                hydrate_futs = [
                    pool.submit(_hydrate_one, course, raw_assigns)
                    for course, raw_assigns in courses_with_assigns
                ]
                for hfut in as_completed(hydrate_futs):
                    updates = hfut.result()
                    _apply_hydrated_assignments(
                        all_upcoming, all_recent, updates, current_ts=current_ts
                    )
                    hydrated_done += 1
                    if on_progress is not None and hydrated_done < total_hydrate:
                        on_progress(
                            _assemble_overview_nodes(
                                all_upcoming, all_recent, client=client, global_mode=True
                            ),
                            f"Syncing assignment statuses ({hydrated_done}/{total_hydrate} courses)...",
                        )

        return _assemble_overview_nodes(
            all_upcoming, all_recent, client=client, global_mode=True
        )

    return VfsNode(
        id="overview:global",
        label=label,
        kind="overview",
        is_dir=True,
        badge="OVERVIEW",
        rel_path="overview",
        downloadable=False,
        auto_preview_children=False,
        children_loader=lambda: _load_entries_progressive(None),
        progressive_children_loader=_load_entries_progressive,
        on_clear=page_cache.clear,
        meta={"overview_sections": True},
    )
