# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0 (see LICENSE).
#
# Adapted from EM3 (https://github.com/elvisdragonmao/EM3)
#   Source: src/features/announcements/api.ts
#   Commit: bca683c05101d1ab11494aab4adf8e5e6ba99d2d
#   Copyright (c) EM3 Contributors (Elvis Dragon Mao and contributors)
#
# Modifications: Ported forum/announcement APIs and NYCU author cleanup to
# Python, added E3 internal link extraction, thread reconstruction from
# parentid (newest-first API order), expired timeend filtering, site news,
# and batched Q&A/news forum fetching via call_many_safe.

"""Read-only forums, course announcements, site news, and thread helpers."""

from __future__ import annotations

from collections.abc import Sequence
import re
import time
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

from e3_sdk.core.client import MoodleClient

_BATCH_CHUNK_SIZE = 30

_AUTHOR_PREFIX_RE = re.compile(r"^.+?\s/\s\S+\s+(.+)$")

_INTERNAL_LINK_SPECS: tuple[tuple[str, str, str], ...] = (
    ("/mod/forum/view.php", "f", "forum"),
    ("/mod/forum/discuss.php", "d", "discussion"),
    ("/mod/folder/view.php", "id", "folder"),
    ("/blocks/dcpc_news/news/news_view.php", "d", "site_news"),
)


def clean_author(fullname: str) -> str:
    """Strip NYCU department prefix (``系所 / 英文縮寫 姓名`` -> ``姓名``)."""
    trimmed = (fullname or "").strip()
    match = _AUTHOR_PREFIX_RE.match(trimmed)
    return match.group(1).strip() if match else trimmed


def post_time(discussion: dict[str, Any]) -> int:
    """Return when a discussion became visible to students."""
    return max(int(discussion.get("timestart") or 0), int(discussion.get("created") or 0))


def extract_internal_links(
    html_text: str,
    base_url: str | None = None,
) -> list[dict[str, Any]]:
    """Extract E3-internal forum, discussion, folder, and site-news links from HTML."""
    if not html_text:
        return []
    soup = BeautifulSoup(html_text, "html.parser")
    found: list[dict[str, Any]] = []
    for anchor in soup.find_all("a", href=True):
        raw_href = str(anchor["href"]).strip()
        resolved = urljoin(base_url, raw_href) if base_url else raw_href
        parsed = urlparse(resolved)
        params = parse_qs(parsed.query)
        for path_suffix, param_key, kind in _INTERNAL_LINK_SPECS:
            if parsed.path.endswith(path_suffix) and param_key in params:
                raw_val = params[param_key][0]
                try:
                    target_id: int | str = int(raw_val)
                except ValueError:
                    target_id = raw_val
                found.append(
                    {
                        "kind": kind,
                        "id": target_id,
                        "param": param_key,
                        "url": resolved,
                        "text": anchor.get_text(strip=True),
                    }
                )
                break
    return found


def reconstruct_threads(posts: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rebuild an ordered thread tree from ``mod_forum_get_discussion_posts``.

    Moodle/E3 returns posts newest-first with the root post last. Each returned
    node is a shallow copy annotated with ``author_clean``, ``replies`` (sorted
    oldest-first by ``(timecreated, id)``), and ``depth``. Missing or
    non-positive post IDs receive unique synthetic keys and duplicate explicit
    IDs are deduplicated. Orphaned replies whose ``parentid`` is absent and
    the oldest member of any ``parentid`` cycle are promoted to roots so no
    post is dropped.
    """
    nodes: dict[int, dict[str, Any]] = {}
    order: list[int] = []
    next_synthetic = -1
    for post in posts:
        if not isinstance(post, dict):
            continue
        node = dict(post)
        author = node.get("author")
        if isinstance(author, dict):
            raw_name = str(author.get("fullname") or "")
        else:
            raw_name = str(node.get("userfullname") or "")
        node["author_clean"] = clean_author(raw_name)
        node["replies"] = []
        raw_pid = int(node.get("id") or 0)
        if raw_pid > 0:
            pid = raw_pid
            if pid not in nodes:
                order.append(pid)
            nodes[pid] = node
        else:
            while next_synthetic in nodes:
                next_synthetic -= 1
            pid = next_synthetic
            next_synthetic -= 1
            nodes[pid] = node
            order.append(pid)

    parent_of: dict[int, int | None] = {}
    for pid in order:
        parent_raw = nodes[pid].get("parentid")
        parent_id = int(parent_raw) if parent_raw not in (None, 0, "0", "") else None
        if parent_id is not None and parent_id != pid and parent_id in nodes:
            parent_of[pid] = parent_id
        else:
            parent_of[pid] = None

    # Break any parentid cycles deterministically by promoting the oldest post
    # in each cycle to a root so no post is dropped or recursed infinitely.
    resolved: set[int] = set()
    for pid in order:
        if pid in resolved:
            continue
        path: list[int] = []
        path_index: dict[int, int] = {}
        curr: int | None = pid
        while curr is not None and curr not in resolved:
            if curr in path_index:
                cycle = path[path_index[curr] :]
                root_pid = min(
                    cycle,
                    key=lambda cid: (
                        int(nodes[cid].get("timecreated") or 0),
                        int(nodes[cid].get("id") or 0),
                        cid,
                    ),
                )
                parent_of[root_pid] = None
                break
            path_index[curr] = len(path)
            path.append(curr)
            curr = parent_of[curr]
        resolved.update(path)

    roots: list[dict[str, Any]] = []
    for pid in order:
        node = nodes[pid]
        parent_id = parent_of[pid]
        if parent_id is not None:
            nodes[parent_id]["replies"].append(node)
        else:
            roots.append(node)

    visited: set[int] = set()

    def _sort_and_depth(items: list[dict[str, Any]], depth: int) -> None:
        items.sort(key=lambda p: (int(p.get("timecreated") or 0), int(p.get("id") or 0)))
        for item in items:
            marker = id(item)
            if marker in visited:
                continue
            visited.add(marker)
            item["depth"] = depth
            _sort_and_depth(item["replies"], depth + 1)

    _sort_and_depth(roots, 0)
    return roots


def flatten_thread(roots: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten a reconstructed thread tree in depth-first chronological order."""
    out: list[dict[str, Any]] = []

    def _walk(nodes: Sequence[dict[str, Any]]) -> None:
        for node in nodes:
            out.append(node)
            replies = node.get("replies")
            if isinstance(replies, list) and replies:
                _walk(replies)

    _walk(roots)
    return out


def get_forums_by_courses(
    client: MoodleClient,
    course_ids: Sequence[int],
) -> list[dict[str, Any]]:
    """Fetch forum metadata for one or more courses via ``mod_forum_get_forums_by_courses``."""
    unique_ids = sorted({int(cid) for cid in course_ids})
    if not unique_ids:
        return []
    res = client.call("mod_forum_get_forums_by_courses", {"courseids": unique_ids})
    return list(res) if isinstance(res, list) else []


def _normalize_discussions(
    raw_discussions: Sequence[Any],
    *,
    filter_expired: bool = True,
    now: float | None = None,
) -> list[dict[str, Any]]:
    current_ts = time.time() if now is None else now
    discussions: list[dict[str, Any]] = []
    for d in raw_discussions:
        if not isinstance(d, dict):
            continue
        timeend = int(d.get("timeend") or 0)
        if filter_expired and timeend > 0 and timeend < current_ts:
            continue
        item = dict(d)
        item["author_clean"] = clean_author(str(d.get("userfullname") or ""))
        item["post_time"] = post_time(item)
        discussions.append(item)
    return discussions


def get_forum_discussions(
    client: MoodleClient,
    forum_id: int,
    *,
    perpage: int = 50,
    page: int = 0,
    filter_expired: bool = True,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Fetch discussions in a forum, optionally filtering out expired ``timeend`` posts."""
    res = client.call(
        "mod_forum_get_forum_discussions",
        {
            "forumid": int(forum_id),
            "sortorder": 3,
            "page": int(page),
            "perpage": int(perpage),
        },
    )
    raw_discussions = list(res.get("discussions", [])) if isinstance(res, dict) else []
    return _normalize_discussions(raw_discussions, filter_expired=filter_expired, now=now)


def _get_all_forum_discussions(
    client: MoodleClient,
    forum_id: int,
    *,
    perpage: int,
    filter_expired: bool,
) -> list[dict[str, Any]]:
    """Fetch every forum page, deduplicating discussions across pages."""
    if perpage < 1:
        raise ValueError("perpage must be >= 1")
    page = 0
    seen: set[int] = set()
    discussions: list[dict[str, Any]] = []
    now = time.time()
    while True:
        batch = get_forum_discussions(client, forum_id, perpage=perpage, page=page, filter_expired=False)
        new_count = 0
        for discussion in batch:
            discussion_id = int(discussion.get("discussion") or discussion.get("id") or 0)
            if discussion_id and discussion_id in seen:
                continue
            if discussion_id:
                seen.add(discussion_id)
            new_count += 1
            end = int(discussion.get("timeend") or 0)
            if not filter_expired or not end or end >= now:
                discussions.append(discussion)
        if len(batch) < perpage or new_count == 0:
            break
        page += 1
    return discussions


def _normalize_posts_response(
    res: Any,
    *,
    base_url: str | None = None,
) -> list[dict[str, Any]]:
    raw_posts = list(res.get("posts", [])) if isinstance(res, dict) else []
    roots = reconstruct_threads(raw_posts)
    for node in flatten_thread(roots):
        raw_atts = node.get("attachments")
        if isinstance(raw_atts, list):
            normalized_atts: list[Any] = []
            for att in raw_atts:
                if isinstance(att, dict) and not att.get("fileurl") and att.get("url"):
                    copied = dict(att)
                    copied["fileurl"] = str(att["url"])
                    normalized_atts.append(copied)
                else:
                    normalized_atts.append(att)
            node["attachments"] = normalized_atts
        node["internal_links"] = extract_internal_links(
            str(node.get("message") or ""),
            base_url=base_url,
        )
    return roots


def get_discussion_posts(
    client: MoodleClient,
    discussion_id: int,
) -> list[dict[str, Any]]:
    """Fetch posts for a discussion and return reconstructed threads."""
    res = client.call(
        "mod_forum_get_discussion_posts",
        {
            "discussionid": int(discussion_id),
            "sortby": "created",
            "sortdirection": "ASC",
        },
    )
    return _normalize_posts_response(res, base_url=client.base_url)


def _call_many_safe_chunked(
    client: MoodleClient,
    requests_list: Sequence[tuple[str, dict[str, Any]]],
    *,
    chunk_size: int = _BATCH_CHUNK_SIZE,
) -> list[dict[str, Any]]:
    """Execute ``call_many_safe`` in fixed-size chunks to avoid server timeouts."""
    if not requests_list:
        return []
    out: list[dict[str, Any]] = []
    for i in range(0, len(requests_list), chunk_size):
        out.extend(client.call_many_safe(requests_list[i : i + chunk_size]))
    return out


def _fetch_forums_discussions(
    client: MoodleClient,
    forums: Sequence[dict[str, Any]],
    *,
    perpage: int,
    filter_expired: bool,
    all_pages: bool,
) -> dict[int, list[dict[str, Any]]]:
    """Fetch discussions for one or more forums, batching pages via ``call_many_safe``."""
    if perpage < 1:
        raise ValueError("perpage must be >= 1")
    if not forums:
        return {}

    forum_ids = [int(f.get("id") or 0) for f in forums]
    if len(forum_ids) == 1 or not hasattr(client, "call_many_safe"):
        out: dict[int, list[dict[str, Any]]] = {}
        for fid in forum_ids:
            if all_pages:
                out[fid] = _get_all_forum_discussions(
                    client, fid, perpage=perpage, filter_expired=filter_expired
                )
            else:
                out[fid] = get_forum_discussions(
                    client, fid, perpage=perpage, filter_expired=filter_expired
                )
        return out

    seen_by_fid: dict[int, set[int]] = {fid: set() for fid in forum_ids}
    raw_by_fid: dict[int, list[dict[str, Any]]] = {fid: [] for fid in forum_ids}
    pending: list[int] = list(forum_ids)
    page = 0

    while pending:
        requests_list = [
            (
                "mod_forum_get_forum_discussions",
                {
                    "forumid": fid,
                    "sortorder": 3,
                    "page": page,
                    "perpage": int(perpage),
                },
            )
            for fid in pending
        ]
        results = _call_many_safe_chunked(client, requests_list)
        next_pending: list[int] = []
        for fid, entry in zip(pending, results):
            data = entry.get("data") if isinstance(entry, dict) and entry.get("ok") else None
            if not isinstance(data, dict):
                continue
            raw_discs = list(data.get("discussions", []))
            seen = seen_by_fid[fid]
            new_count = 0
            for d in raw_discs:
                if not isinstance(d, dict):
                    continue
                disc_id = int(d.get("discussion") or d.get("id") or 0)
                if disc_id and disc_id in seen:
                    continue
                if disc_id:
                    seen.add(disc_id)
                new_count += 1
                raw_by_fid[fid].append(d)
            if all_pages and len(raw_discs) >= perpage and new_count > 0:
                next_pending.append(fid)
        if not all_pages:
            break
        pending = next_pending
        page += 1

    now = time.time()
    return {
        fid: _normalize_discussions(raw_discs, filter_expired=filter_expired, now=now)
        for fid, raw_discs in raw_by_fid.items()
    }


def _attach_posts_batch(
    client: MoodleClient,
    discussions: list[dict[str, Any]],
) -> None:
    """Fetch and attach reconstructed posts to discussions in batched calls."""
    if not discussions:
        return
    requests_list: list[tuple[str, dict[str, Any]]] = []
    indices: list[int] = []
    for idx, d in enumerate(discussions):
        disc_id = d.get("discussion") or d.get("id")
        if disc_id is None:
            d["posts"] = []
            continue
        requests_list.append(
            (
                "mod_forum_get_discussion_posts",
                {
                    "discussionid": int(disc_id),
                    "sortby": "created",
                    "sortdirection": "ASC",
                },
            )
        )
        indices.append(idx)

    if not requests_list:
        return
    results = _call_many_safe_chunked(client, requests_list)
    for idx, entry in zip(indices, results):
        data = entry.get("data") if isinstance(entry, dict) and entry.get("ok") else None
        discussions[idx]["posts"] = (
            _normalize_posts_response(data, base_url=client.base_url)
            if isinstance(data, dict)
            else []
        )


def get_course_announcements(
    client: MoodleClient,
    course_id: int,
    *,
    include_posts: bool = True,
    include_qa: bool = True,
    perpage: int = 50,
    filter_expired: bool = True,
    all_pages: bool = False,
) -> dict[str, Any]:
    """Fetch course announcements from the news forum and optionally general/Q&A forums."""
    cid = int(course_id)
    forums = get_forums_by_courses(client, [cid])
    news_forums = [f for f in forums if f.get("type") == "news"]
    qa_forums = (
        [f for f in forums if f.get("type") in ("general", "qanda")]
        if include_qa
        else []
    )
    targets = [*news_forums, *qa_forums]

    all_discussions: list[dict[str, Any]] = []
    news_discussions: list[dict[str, Any]] = []
    qa_discussions: list[dict[str, Any]] = []

    discs_by_fid = _fetch_forums_discussions(
        client,
        targets,
        perpage=perpage,
        filter_expired=filter_expired,
        all_pages=all_pages,
    )
    for forum in targets:
        fid = int(forum.get("id") or 0)
        ftype = str(forum.get("type") or "")
        cmid = int(forum.get("cmid") or 0)
        discs = discs_by_fid.get(fid, [])
        for d in discs:
            d["course_id"] = cid
            d["forum_id"] = fid
            d["forum_type"] = ftype
            d["forum_name"] = str(forum.get("name") or "")
            d["cmid"] = cmid
        all_discussions.extend(discs)
        if ftype == "news":
            news_discussions.extend(discs)
        else:
            qa_discussions.extend(discs)

    all_discussions.sort(key=post_time, reverse=True)
    news_discussions.sort(key=post_time, reverse=True)
    qa_discussions.sort(key=post_time, reverse=True)

    if include_posts and all_discussions:
        _attach_posts_batch(client, all_discussions)

    return {
        "course_id": cid,
        "forums": forums,
        "news_forums": news_forums,
        "qa_forums": qa_forums,
        "discussions": all_discussions,
        "news_discussions": news_discussions,
        "qa_discussions": qa_discussions,
    }


def get_all_announcements(
    client: MoodleClient,
    course_ids: Sequence[int] | None = None,
    *,
    course_names: dict[int, str] | None = None,
    include_posts: bool = False,
    include_qa: bool = False,
    perpage: int = 50,
    filter_expired: bool = True,
    all_pages: bool = False,
    include_test_zone: bool = False,
) -> list[dict[str, Any]]:
    """Fetch announcements across multiple (or all enrolled) courses, newest first."""
    names: dict[int, str] = dict(course_names or {})
    if course_ids is None:
        from e3_sdk.domains.courses import get_enrolled_courses, parse_course

        raw_courses = get_enrolled_courses(
            client,
            include_test_zone=include_test_zone,
            strip_images=True,
        )
        unique_ids: list[int] = []
        seen_cids: set[int] = set()
        for raw in raw_courses:
            parsed = parse_course(raw)
            if parsed.id not in seen_cids:
                seen_cids.add(parsed.id)
                unique_ids.append(parsed.id)
            if parsed.display_title and parsed.id not in names:
                names[parsed.id] = parsed.display_title
    else:
        unique_ids = sorted({int(cid) for cid in course_ids})

    if not unique_ids:
        return []

    forums = get_forums_by_courses(client, unique_ids)
    allowed_types = ("news", "general", "qanda") if include_qa else ("news",)
    targets = [f for f in forums if isinstance(f, dict) and f.get("type") in allowed_types]
    if not targets:
        return []

    all_discussions: list[dict[str, Any]] = []
    discs_by_fid = _fetch_forums_discussions(
        client,
        targets,
        perpage=perpage,
        filter_expired=filter_expired,
        all_pages=all_pages,
    )
    for forum in targets:
        fid = int(forum.get("id") or 0)
        cid = int(forum.get("course") or 0)
        ftype = str(forum.get("type") or "")
        cmid = int(forum.get("cmid") or 0)
        fname = str(forum.get("name") or "")
        cname = names.get(cid)
        discs = discs_by_fid.get(fid, [])
        for d in discs:
            d["course_id"] = cid
            if cname:
                d["course_name"] = cname
            d["forum_id"] = fid
            d["forum_type"] = ftype
            d["forum_name"] = fname
            d["cmid"] = cmid
        all_discussions.extend(discs)

    all_discussions.sort(key=post_time, reverse=True)
    if include_posts and all_discussions:
        _attach_posts_batch(client, all_discussions)
    return all_discussions


def get_site_news(
    client: MoodleClient,
    *,
    forum_id: int = 1,
    perpage: int = 50,
    include_posts: bool = True,
    filter_expired: bool = True,
    all_pages: bool = False,
) -> list[dict[str, Any]]:
    """Fetch site-wide announcements (default ``forum_id=1`` on NYCU E3)."""
    if all_pages:
        discussions = _get_all_forum_discussions(client, forum_id, perpage=perpage, filter_expired=filter_expired)
    else:
        discussions = get_forum_discussions(client, forum_id, perpage=perpage, filter_expired=filter_expired)
    if include_posts and discussions:
        _attach_posts_batch(client, discussions)
    return discussions
