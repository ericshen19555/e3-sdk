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

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
    _mail_to_md,
    _make_batch_export_meta,
    _material_item_node,
    _quiz_node,
    _safe_rel_subpath,
    _safe_segment,
)
from e3_sdk.archive.html_md import html_to_markdown
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error
from e3_sdk.domains.announcements import get_course_announcements
from e3_sdk.domains.assignments import get_course_assignments
from e3_sdk.domains.courses import ParsedCourse
from e3_sdk.domains.grades import get_course_grade_items
from e3_sdk.domains.mail import list_mail
from e3_sdk.domains.materials import CourseMaterials, MaterialItem, get_course_materials
from e3_sdk.domains.notifications import get_action_events
from e3_sdk.domains.quizzes import get_course_quizzes

DEFAULT_COMPACT_WINDOW_SECONDS = 24 * 3600
DEFAULT_MAX_DEPTH_DIFF = 2
DEFAULT_DEPTH_PENALTY = 0.2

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
    if not hasattr(client, "call_many_safe"):
        return
    requests_list: list[tuple[str, dict[str, Any]]] = []
    if "materials" in enabled:
        requests_list.append(("core_course_get_contents", {"courseid": int(course_id)}))
        requests_list.append(("mod_folder_get_folders_by_courses", {"courseids": [int(course_id)]}))
    if "announcements" in enabled or "qa" in enabled:
        requests_list.append(("mod_forum_get_forums_by_courses", {"courseids": [int(course_id)]}))
    if "assignments" in enabled:
        requests_list.append(("mod_assign_get_assignments", {"courseids": [int(course_id)]}))
    if "quizzes" in enabled:
        requests_list.append(("mod_quiz_get_quizzes_by_courses", {"courseids": [int(course_id)]}))
    if "grades" in enabled:
        try:
            uid = int(client.get_site_info()["userid"])
        except Exception:
            uid = 0
        if uid > 0:
            requests_list.append(
                ("gradereport_user_get_grade_items", {"courseid": int(course_id), "userid": uid})
            )
    if "mail" in enabled:
        requests_list.append(
            ("local_dcpcmail_get_index", {"folder": "inbox", "limit": 50})
        )
    if "calendar" in enabled:
        requests_list.append(
            ("core_calendar_get_action_events_by_timesort", {"limitnum": 50})
        )
    if requests_list:
        try:
            client.call_many_safe(requests_list)
        except E3Error:
            pass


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
    title = course.display_title
    cache = _ClosureCache()
    page_cache = _ClosureCache()

    def _clear() -> None:
        cache.clear()
        page_cache.clear()

    def _load_entries() -> list[VfsNode]:
        if not enabled:
            return []

        current_ts = time.time() if now is None else now
        _prewarm_course_overview(client, course_id, enabled)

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
            # Match canonical announcements/ single-vs-multi forum ID layout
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
                due_ts = int(assign.get("duedate") or 0)
                allow_ts = int(assign.get("allowsubmissionsfromdate") or 0)
                mod_ts = int(assign.get("timemodified") or 0)
                ts = due_ts or allow_ts or mod_ts
                if ts <= 0:
                    continue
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

        # Materialize VfsNodes and partition into Upcoming (asc) vs Recent (desc)
        upcoming: list[VfsNode] = []
        recent: list[VfsNode] = []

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
                if folder_ev.subdir_parts:
                    tree_nodes = _build_folder_tree_nodes(
                        item.files, prefix=f"c:{course_id}:m:{folder_ev.cmid}"
                    )
                    sub_node = _find_subdir_node(tree_nodes, folder_ev.subdir_parts)
                    target = sub_node if sub_node is not None else base_node
                    ov_node = _clone_node_for_overview(
                        target,
                        overview_id=f"ov:{course_id}:mat:{folder_ev.cmid}:{sub_str}:{ts}",
                        prefix="FILE",
                        label=f"{folder_ev.folder_title}/{sub_str}",
                        timestamp=ts,
                        badge=badge,
                        jump_meta=jump_meta,
                    )
                else:
                    ov_node = _clone_node_for_overview(
                        base_node,
                        overview_id=f"ov:{course_id}:mat:{folder_ev.cmid}::{ts}",
                        prefix="FILE",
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
                prefix = "PAGE" if item.modname in ("page", "book") else ("URL" if item.modname == "url" else "FILE")
                jump_meta = {
                    "domain": "materials",
                    "target_id": base_node.id,
                    "path_ids": [
                        f"c:{course_id}:materials",
                        f"c:{course_id}:sec:{sec_rel}",
                        base_node.id,
                    ],
                }
                ov_node = _clone_node_for_overview(
                    base_node,
                    overview_id=f"ov:{course_id}:mat:{item.cmid}:{ts}",
                    prefix=prefix,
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
                        f"c:{course_id}:announcements",
                        f"c:{course_id}:forum:{frel}",
                        f"{canon_prefix}:disc:{disc_id}",
                    ]
                else:
                    canon_prefix = f"c:{course_id}:ann"
                    jump_path = [
                        f"c:{course_id}:announcements",
                        f"{canon_prefix}:disc:{disc_id}",
                    ]
                base_node = _discussion_node(client, disc, prefix=canon_prefix)
                replies = int(disc.get("numreplies") or 0)
                pinned = bool(disc.get("pinned"))
                badge_parts: list[str] = []
                if pinned:
                    badge_parts.append("PIN")
                if replies > 0:
                    badge_parts.append(f"{replies}r")
                badge_str = " ".join(badge_parts) if badge_parts else base_node.badge
                ov_node = _clone_node_for_overview(
                    base_node,
                    overview_id=f"ov:{course_id}:disc:{disc_id}",
                    prefix="ANNO" if is_news else "Q&A",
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
                base_node = _assignment_node(client, course_id, assign, is_staff=False)
                aid = int(assign.get("id") or 0)
                ov_node = _clone_node_for_overview(
                    base_node,
                    overview_id=f"ov:{course_id}:assign:{aid}",
                    prefix="ASSIGN",
                    timestamp=ts,
                    jump_meta={
                        "domain": "assignments",
                        "target_id": base_node.id,
                        "path_ids": [f"c:{course_id}:assignments", base_node.id],
                    },
                )
                _append_node(ov_node, ts)

            elif kind == "quiz":
                quiz = payload
                base_node = _quiz_node(client, course_id, quiz)
                qid = int(quiz.get("id") or 0)
                ov_node = _clone_node_for_overview(
                    base_node,
                    overview_id=f"ov:{course_id}:quiz:{qid}",
                    prefix="QUIZ",
                    timestamp=ts,
                    jump_meta={
                        "domain": "quizzes",
                        "target_id": base_node.id,
                        "path_ids": [f"c:{course_id}:quizzes", base_node.id],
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
                    id=f"ov:{course_id}:grade:{g_idx}",
                    label=name,
                    kind="grade",
                    is_dir=False,
                    badge=f"{clean_grade}{hidden}",
                    timestamp=ts,
                    preview_loader=_grade_preview,
                    export_collector=_grade_export,
                    meta={
                        "prefix": "GRADE",
                        "overview_jump": {
                            "domain": "grades",
                            "target_id": canon_id,
                            "path_ids": [f"c:{course_id}:grades", canon_id],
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

                ov_node = VfsNode(
                    id=f"ov:{course_id}:mail:{msg_dict.get('id') or m_idx}",
                    label=subject,
                    kind="mail",
                    is_dir=False,
                    badge="UNREAD" if unread else "READ",
                    timestamp=ts,
                    preview_loader=_mail_preview,
                    export_collector=_mail_export,
                    meta={
                        "prefix": "MAIL",
                        "batch_export": _make_batch_export_meta(
                            kind="mail",
                            group_id="mail:inbox",
                            title="inbox",
                            stem="inbox",
                            record=msg_dict,
                            to_md=lambda recs: _mail_to_md("inbox", recs),
                        ),
                    },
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
                    id=f"ov:{course_id}:cal:{ev.get('id') or ev_idx}",
                    label=ev_title,
                    kind="event",
                    is_dir=False,
                    badge=ev_kind,
                    timestamp=ts,
                    preview_loader=_cal_preview,
                    export_collector=_cal_export,
                    meta={
                        "prefix": "EVENT",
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

        upcoming.sort(key=lambda n: (n.timestamp or 0, n.label.lower()))
        recent.sort(key=lambda n: (-(n.timestamp or 0), n.label.lower()))
        return upcoming + recent

    return VfsNode(
        id=f"c:{course_id}:overview",
        label=label,
        kind="overview",
        is_dir=True,
        badge="OVERVIEW",
        rel_path="overview",
        downloadable=False,
        children_loader=_load_entries,
        on_clear=_clear,
        meta={"overview_sections": True},
    )
