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

"""Read-only virtual filesystem (VFS) nodes and selective exporter for the CLI browser."""

from __future__ import annotations

import json
import os
import posixpath
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from e3_sdk.archive.downloader import ConcurrentDownloader, DownloadResult, DownloadTask, ProgressCallback
from e3_sdk.archive.html_md import extract_pluginfile_urls, html_to_markdown
from e3_sdk.archive.paths import build_archive_path
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import DownloadCancelledError, E3Error
from e3_sdk.core.files import deduplicate_filename, sanitize_filename
from e3_sdk.core.site import join_site_url
from e3_sdk.domains.announcements import (
    clean_author,
    flatten_thread,
    get_all_announcements,
    get_course_announcements,
    get_discussion_posts,
    get_site_news,
)
from e3_sdk.domains.assignments import get_course_assignments
from e3_sdk.domains.courses import (
    ParsedCourse,
    get_enrolled_courses,
    get_user_course_roles,
    parse_course,
)
from e3_sdk.domains.grades import get_course_grade_items, get_overview_grades
from e3_sdk.domains.mail import list_mail, mail_url
from e3_sdk.domains.materials import (
    CourseMaterials,
    MaterialFile,
    MaterialItem,
    get_course_materials,
    get_pages_by_courses,
)
from e3_sdk.domains.notifications import get_action_events, get_upcoming_events
from e3_sdk.domains.quizzes import get_attempt_review, get_course_quizzes
from e3_sdk.domains.teaching import (
    folder_name,
    get_assignment_teaching_bundle,
    get_enrolled_roster,
    get_teaching_courses,
    is_teacher_role,
)

_TAIPEI_TZ = timezone(timedelta(hours=8))


def _fmt_ts(ts: int | None) -> str:
    if not ts or ts <= 0:
        return "-"
    return datetime.fromtimestamp(int(ts), tz=_TAIPEI_TZ).strftime("%Y-%m-%d %H:%M UTC+8")


def _fmt_size(size: int | None) -> str:
    if not size:
        return "-"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _safe_segment(text: str, fallback: str = "item") -> str:
    cleaned = sanitize_filename((text or "").strip())
    return cleaned or fallback


def _safe_rel_subpath(filepath: str) -> Path:
    parts = [sanitize_filename(p) for p in filepath.replace("\\", "/").split("/") if p and p != "."]
    parts = [p for p in parts if p != ".."]
    return Path(*parts) if parts else Path()


def _url_basename(url: str, fallback: str = "asset") -> str:
    path = unquote(urlsplit(url).path)
    base = posixpath.basename(path)
    return sanitize_filename(base) if base else fallback


def _md_autolink(url: str) -> str:
    """Wrap bare HTTP(S) URLs in angle brackets so Rich Markdown emits OSC-8 hyperlinks."""
    cleaned = (url or "").strip()
    if (
        cleaned.startswith(("http://", "https://"))
        and ">" not in cleaned
        and not any(ch.isspace() for ch in cleaned)
    ):
        return f"<{cleaned}>"
    return cleaned


def _site_url(client: MoodleClient, path: str) -> str:
    """Build an absolute E3 web URL relative to *client.base_url*."""
    return join_site_url(client.base_url, path)


def _http_url_or_none(raw: Any) -> str | None:
    """Return *raw* stripped when it is a non-empty ``http://`` or ``https://`` URL."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    return cleaned if cleaned.startswith(("http://", "https://")) else None


def _safe_mail_web_url(
    base_url: str,
    message_id: int | None = None,
    *,
    plugin: str | None = None,
) -> str | None:
    """Return the internal mail web URL, or ``None`` if the mail plugin is undetectable."""
    try:
        return mail_url(base_url, message_id, plugin=plugin)
    except ValueError:
        return None


def _author_name(item: dict[str, Any]) -> str:
    raw = item.get("author")
    if isinstance(raw, dict):
        raw = raw.get("fullname")
    name = item.get("author_clean") or raw or item.get("userfullname")
    if isinstance(name, str):
        cleaned = clean_author(name)
        if cleaned:
            return cleaned
    return "Unknown"


@dataclass
class GeneratedFile:
    """In-memory text file (Markdown or JSON) produced during selective export."""

    dest_path: Path
    content: str


@dataclass
class ExportPlan:
    """Collection of downloads and generated files to materialize locally."""

    downloads: list[DownloadTask] = field(default_factory=list)
    generated: list[GeneratedFile] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def merge(self, other: ExportPlan) -> None:
        self.downloads.extend(other.downloads)
        self.generated.extend(other.generated)
        self.skipped.extend(other.skipped)


@dataclass
class ExportResult:
    """Summary returned after executing an :class:`ExportPlan`."""

    output_dir: Path
    written_files: int = 0
    downloaded: int = 0
    skipped_existing: int = 0
    failed: int = 0
    cancelled: int = 0
    skipped_items: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    written_paths: list[Path] = field(default_factory=list)
    downloaded_paths: list[Path] = field(default_factory=list)


def _embedded_assets_md(
    html_text: str,
    *,
    base_url: str,
    assets_dir: Path,
    md_dir: Path,
    tasks: list[DownloadTask],
    used_names: set[str],
) -> str:
    url_map: dict[str, str] = {}
    for url in extract_pluginfile_urls(html_text):
        fname = deduplicate_filename(_url_basename(url), used_names)
        dest = assets_dir / fname
        tasks.append(DownloadTask(url=url, dest_path=dest))
        rel_link = os.path.relpath(dest, md_dir).replace(os.sep, "/")
        url_map[url] = rel_link
    return html_to_markdown(html_text, base_url=base_url, asset_rewriter=lambda u: url_map.get(u))


class _ClosureCache:
    """Thread-safe key-value cache that drops writes invalidated by clear()."""

    def __init__(self, initial: Mapping[str, Any] | None = None) -> None:
        self._lock = threading.Lock()
        self._gen = 0
        self._data: dict[str, Any] = dict(initial) if initial else {}

    def get_or_load(self, key: str, loader: Callable[[], Any]) -> Any:
        with self._lock:
            if key in self._data:
                return self._data[key]
            gen = self._gen
        value = loader()
        with self._lock:
            if self._gen == gen:
                self._data[key] = value
        return value

    def has(self, key: str) -> bool:
        with self._lock:
            return key in self._data

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def clear(self) -> None:
        with self._lock:
            self._gen += 1
            self._data.clear()


@dataclass
class VfsNode:
    """Lazy virtual filesystem node for interactive browsing and selective export."""

    id: str
    label: str
    kind: str
    is_dir: bool = False
    badge: str = ""
    size: int | None = None
    timestamp: int | None = None
    rel_path: str = ""
    downloadable: bool = True
    children_loader: Callable[[], list[VfsNode]] | None = None
    progressive_children_loader: (
        Callable[[Callable[[list[VfsNode] | None, str | None], None]], list[VfsNode]] | None
    ) = None
    preview_loader: Callable[[], str] | None = None
    export_collector: Callable[[Path], ExportPlan] | None = None
    preload_request: tuple[str, dict[str, Any]] | None = None
    preload_requests: tuple[tuple[str, dict[str, Any]], ...] = ()
    auto_preview_children: bool = True
    expand_in_tree: bool = False
    preview_delegate: VfsNode | None = None
    on_clear: Callable[[], None] | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    _children_cache: list[VfsNode] | None = field(default=None, init=False, repr=False)
    _preview_cache: str | None = field(default=None, init=False, repr=False)

    def iter_preload_requests(self) -> list[tuple[str, dict[str, Any]]]:
        reqs: list[tuple[str, dict[str, Any]]] = []
        if self.preload_request is not None:
            reqs.append(self.preload_request)
        if self.preload_requests:
            reqs.extend(self.preload_requests)
        return reqs

    def preview_dir_target(self) -> VfsNode:
        return self.preview_delegate if self.preview_delegate is not None else self

    def wants_dir_preview(self) -> bool:
        if self.preview_loader is not None or not self.auto_preview_children:
            return False
        target = self.preview_dir_target()
        return bool(target.is_dir and target.children_loader is not None)

    def load_children(
        self,
        *,
        refresh: bool = False,
        on_progress: Callable[[list[VfsNode] | None, str | None], None] | None = None,
    ) -> list[VfsNode]:
        if not self.is_dir or self.children_loader is None:
            return []
        if refresh or self._children_cache is None:
            if on_progress is not None and self.progressive_children_loader is not None:
                self._children_cache = list(self.progressive_children_loader(on_progress))
            else:
                self._children_cache = list(self.children_loader())
        return self._children_cache

    def load_preview(self, *, refresh: bool = False) -> str:
        if refresh or self._preview_cache is None:
            if self.preview_loader is not None:
                self._preview_cache = self.preview_loader()
            elif self.wants_dir_preview():
                children = self.preview_dir_target().load_children(refresh=refresh)
                self._preview_cache = format_dir_preview(self, children)
            else:
                self._preview_cache = self.default_preview()
        return self._preview_cache

    def clear_cache(self) -> None:
        children = self._children_cache
        self._children_cache = None
        self._preview_cache = None
        if self.on_clear is not None:
            self.on_clear()
        if self.preview_delegate is not None:
            self.preview_delegate.clear_cache()
        if children:
            for child in children:
                child.clear_cache()

    def default_preview(self) -> str:
        lines = [f"# {self.label}", ""]
        lines.append(f"- Type: `{self.kind}`")
        if self.badge:
            lines.append(f"- Status: {self.badge}")
        if self.size:
            lines.append(f"- Size: {_fmt_size(self.size)}")
        if self.timestamp:
            lines.append(f"- Updated: {_fmt_ts(self.timestamp)}")
        if self.is_dir and self._children_cache is not None:
            lines.append(f"- Items: {len(self._children_cache)}")
        if self.is_dir and not self.auto_preview_children:
            lines.extend(["", "_Press Enter to load contents._"])
        return "\n".join(lines)


def format_dir_preview(
    node: VfsNode,
    children: Sequence[VfsNode],
    *,
    max_items: int = 60,
) -> str:
    """Render a directory node's inner contents as Markdown for the preview pane."""
    lines = [f"# {node.label}", ""]
    header = str(node.meta.get("dir_preview_header") or "").strip()
    if header:
        lines.extend([header, ""])
    if not children:
        if node.badge and node.badge.upper() != node.label.upper():
            lines.append(f"_{node.badge} · empty_")
        else:
            lines.append("_(empty)_")
        return "\n".join(lines)

    count_label = "1 item" if len(children) == 1 else f"{len(children)} items"
    if node.badge and node.badge.upper() != node.label.upper():
        lines.append(f"_{node.badge} · {count_label}_")
    else:
        lines.append(f"_{count_label}_")
    lines.append("")

    def _fmt_item(child: VfsNode) -> str:
        prefix = str(child.meta.get("prefix") or "").strip()
        full_label = f"[{prefix}] {child.label}" if prefix else child.label
        name = f"**{full_label}/**" if child.is_dir else full_label
        parts: list[str] = []
        if child.badge:
            parts.append(f"`{child.badge}`")
        if not child.is_dir and child.size:
            parts.append(_fmt_size(child.size))
        if child.timestamp:
            ts_str = _fmt_ts(child.timestamp)
            if ts_str and ts_str != "-":
                parts.append(ts_str[:10])
        suffix = f" — {' · '.join(parts)}" if parts else ""
        return f"- {name}{suffix}"

    if node.meta.get("overview_sections"):
        upcoming = [c for c in children if c.meta.get("overview_bucket") == "upcoming"]
        recent = [c for c in children if c.meta.get("overview_bucket") != "upcoming"]
        remaining = max_items
        if upcoming:
            lines.extend(["## Upcoming", ""])
            shown = upcoming[:remaining]
            for child in shown:
                lines.append(_fmt_item(child))
            remaining -= len(shown)
            if len(upcoming) > len(shown):
                lines.append(f"_… +{len(upcoming) - len(shown)} more_")
            if recent and remaining > 0:
                lines.append("")
        if recent and remaining > 0:
            if upcoming:
                lines.extend(["## Recent", ""])
            shown = recent[:remaining]
            for child in shown:
                lines.append(_fmt_item(child))
            if len(recent) > len(shown):
                lines.append(f"_… +{len(recent) - len(shown)} more_")
        return "\n".join(lines)

    for child in children[:max_items]:
        lines.append(_fmt_item(child))

    if len(children) > max_items:
        lines.extend(
            [
                "",
                f"_… and {len(children) - max_items} more items (press Enter to browse)_",
            ]
        )
    return "\n".join(lines)


def _node_export_dir(node: VfsNode, parent_dir: Path) -> Path:
    segment = node.rel_path or _safe_segment(node.label)
    parts = [sanitize_filename(p) for p in segment.replace("\\", "/").split("/") if p and p not in (".", "..")]
    return parent_dir.joinpath(*parts) if parts else parent_dir


def _make_batch_export_meta(
    *,
    kind: str,
    group_id: str,
    title: str,
    stem: str,
    record: dict[str, Any],
    to_md: Callable[[Sequence[dict[str, Any]]], str],
    to_json: Callable[[Sequence[dict[str, Any]]], Any] | None = None,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "group_id": group_id,
        "title": title,
        "stem": stem,
        "record": record,
        "to_md": to_md,
        "to_json": to_json if to_json is not None else (lambda recs: list(recs)),
    }


def _collect_descendant_ids(
    dir_node: VfsNode,
    covered_ids: set[str],
    visited_dirs: set[str],
) -> None:
    if dir_node.id in visited_dirs:
        return
    visited_dirs.add(dir_node.id)
    try:
        children = dir_node.load_children()
    except E3Error:
        return
    for child in children:
        covered_ids.add(child.id)
        if child.is_dir and child.children_loader is not None:
            _collect_descendant_ids(child, covered_ids, visited_dirs)


def _prune_overlapping_nodes(nodes: Sequence[VfsNode]) -> list[VfsNode]:
    unique: list[VfsNode] = []
    seen_ids: set[str] = set()
    for node in nodes:
        if node.id in seen_ids:
            continue
        seen_ids.add(node.id)
        unique.append(node)
    if len(unique) <= 1:
        return unique
    covered_ids: set[str] = set()
    visited_dirs: set[str] = set()
    for node in unique:
        if node.is_dir and node.downloadable and node.children_loader is not None:
            _collect_descendant_ids(node, covered_ids, visited_dirs)
    return [n for n in unique if n.id not in covered_ids]


def _deduplicate_plan(plan: ExportPlan) -> ExportPlan:
    seen_gen: set[Path] = set()
    generated: list[GeneratedFile] = []
    for gen in plan.generated:
        if gen.dest_path in seen_gen:
            continue
        seen_gen.add(gen.dest_path)
        generated.append(gen)
    seen_dl: set[Path] = set()
    downloads: list[DownloadTask] = []
    for dl in plan.downloads:
        if dl.dest_path in seen_dl:
            continue
        seen_dl.add(dl.dest_path)
        downloads.append(dl)
    return ExportPlan(downloads=downloads, generated=generated, skipped=list(plan.skipped))


def collect_export_plan(
    nodes: Sequence[VfsNode],
    output_dir: Path,
    *,
    on_progress: Callable[[int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> ExportPlan:
    """Recursively collect download tasks and generated files for *nodes*."""
    counter = [0]

    def _collect(sub_nodes: Sequence[VfsNode], target_root: Path) -> ExportPlan:
        plan = ExportPlan()
        pruned = _prune_overlapping_nodes(sub_nodes)

        grouped_batches: dict[tuple[str, str], tuple[Mapping[str, Any], list[dict[str, Any]]]] = {}
        regular_nodes: list[VfsNode] = []
        for node in pruned:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Planning cancelled.")
            if not node.downloadable:
                reason = node.meta.get("skipped_reason") or "not downloadable"
                plan.skipped.append(f"{node.label} ({reason})")
                continue
            batch_meta = node.meta.get("batch_export")
            if not node.is_dir and isinstance(batch_meta, Mapping):
                key = (str(batch_meta["kind"]), str(batch_meta["group_id"]))
                if key not in grouped_batches:
                    grouped_batches[key] = (batch_meta, [])
                grouped_batches[key][1].append(batch_meta["record"])
                counter[0] += 1
                if on_progress is not None:
                    on_progress(counter[0], node.label)
                continue
            regular_nodes.append(node)

        if grouped_batches:
            stem_counts: dict[str, int] = {}
            for meta, _records in grouped_batches.values():
                stem = str(meta["stem"])
                stem_counts[stem] = stem_counts.get(stem, 0) + 1
            for (_kind, group_id), (meta, records) in grouped_batches.items():
                stem = str(meta["stem"])
                title = str(meta["title"])
                dest_dir = target_root / _safe_segment(title, group_id) if stem_counts[stem] > 1 else target_root
                to_json: Callable[[Sequence[dict[str, Any]]], Any] = meta["to_json"]
                to_md: Callable[[Sequence[dict[str, Any]]], str] = meta["to_md"]
                plan.generated.append(
                    GeneratedFile(
                        dest_dir / f"{stem}.json",
                        json.dumps(to_json(records), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    )
                )
                plan.generated.append(
                    GeneratedFile(
                        dest_dir / f"{stem}.md",
                        to_md(records),
                    )
                )

        for node in regular_nodes:
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelledError("Planning cancelled.")
            if node.export_collector is not None:
                collected = node.export_collector(target_root)
                plan.merge(collected)
                counter[0] += len(collected.downloads) + len(collected.generated)
                if on_progress is not None:
                    on_progress(counter[0], node.label)
                continue
            if node.is_dir and node.children_loader is not None:
                child_root = _node_export_dir(node, target_root)
                if on_progress is not None:
                    on_progress(counter[0], node.label)
                try:
                    children = node.load_children()
                except E3Error as exc:
                    plan.skipped.append(f"{node.label} ({exc})")
                    continue
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("Planning cancelled.")
                plan.merge(_collect(children, child_root))
        return plan

    return _deduplicate_plan(_collect(nodes, Path(output_dir)))


def execute_export_plan(
    client: MoodleClient,
    plan: ExportPlan,
    output_dir: Path,
    *,
    max_workers: int = 4,
    skip_existing: bool = True,
    progress_callback: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> ExportResult:
    """Write generated files and download remote assets using :class:`ConcurrentDownloader`."""
    result = ExportResult(output_dir=Path(output_dir).resolve(), skipped_items=list(plan.skipped))
    for gen in plan.generated:
        if cancel_event is not None and cancel_event.is_set():
            result.cancelled += 1
            continue
        try:
            gen.dest_path.parent.mkdir(parents=True, exist_ok=True)
            gen.dest_path.write_text(gen.content, encoding="utf-8")
            result.written_files += 1
            result.written_paths.append(gen.dest_path.resolve())
        except OSError as exc:
            result.failed += 1
            result.errors.append(f"{gen.dest_path.name}: {exc}")

    if plan.downloads:
        downloader = ConcurrentDownloader(
            client,
            max_workers=max_workers,
            skip_existing=skip_existing,
            chunk_size=256 * 1024 if progress_callback else 1024 * 1024,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
        )
        dl_results: list[DownloadResult] = downloader.download_all(plan.downloads, deduplicate=False)
        for res in dl_results:
            if res.status == "downloaded":
                result.downloaded += 1
                result.downloaded_paths.append(res.task.dest_path.resolve())
            elif res.status == "skipped":
                result.skipped_existing += 1
            elif res.status == "cancelled":
                result.cancelled += 1
            else:
                result.failed += 1
                result.errors.append(f"{res.task.dest_path.name}: {res.error}")
    return result


# ---------------------------------------------------------------------------
# Node builders covering everything `archive` crawls + `calendar`
# ---------------------------------------------------------------------------

def _material_file_node(
    mf: MaterialFile,
    *,
    prefix: str,
    parent_sub: str = "",
    use_filepath_sub: bool = True,
) -> VfsNode:
    fname = sanitize_filename(mf.filename)
    if use_filepath_sub:
        sub = _safe_rel_subpath(mf.filepath)
        rel = str(Path(parent_sub) / sub / fname) if parent_sub else str(sub / fname)
    else:
        rel = str(Path(parent_sub) / fname) if parent_sub else fname
    badge = mf.kind.upper() if mf.kind else "FILE"
    if mf.is_intro_file:
        badge = f"INTRO/{badge}"

    def _export(dest_root: Path) -> ExportPlan:
        if use_filepath_sub:
            dest = dest_root / _safe_rel_subpath(mf.filepath) / fname
        else:
            dest = dest_root / fname
        return ExportPlan(
            downloads=[
                DownloadTask(
                    url=mf.url,
                    dest_path=dest,
                    expected_size=mf.size or None,
                    modified_time=mf.timemodified or None,
                )
            ]
        )

    def _preview() -> str:
        lines = [
            f"# {mf.filename}",
            "",
            f"- Kind: `{mf.kind}`",
            f"- Path: `{mf.filepath}`",
            f"- Size: {_fmt_size(mf.size)}",
            f"- Modified: {_fmt_ts(mf.timemodified)}",
        ]
        if mf.server_mimetype:
            lines.append(f"- MIME (server): `{mf.server_mimetype}`")
        if mf.is_video:
            lines.append("- Note: Detected as video file by filename extension.")
        lines.extend(["", "Press `d` to download this file, or `Space` to mark for batch download."])
        return "\n".join(lines)

    return VfsNode(
        id=f"{prefix}:file:{mf.key}",
        label=mf.filename,
        kind="file",
        is_dir=False,
        badge=badge,
        size=mf.size or None,
        timestamp=mf.timemodified or None,
        rel_path=rel,
        preview_loader=_preview,
        export_collector=_export,
        meta={
            "remote_file": {
                "url": mf.url,
                "filename": mf.filename,
                "size": mf.size or None,
                "mimetype": mf.server_mimetype,
            }
        },
    )


def _build_folder_tree_nodes(files: Sequence[MaterialFile], *, prefix: str) -> list[VfsNode]:
    """Build ordered nested subdir VfsNodes from ``MaterialFile.filepath`` segments."""
    root_bucket: dict[str, Any] = {"dirs": {}, "files": []}

    for mf in files:
        parts = _safe_rel_subpath(mf.filepath).parts
        bucket = root_bucket
        for seg in parts:
            dirs_map: dict[str, dict[str, Any]] = bucket["dirs"]
            nxt = dirs_map.get(seg)
            if nxt is None:
                nxt = {"dirs": {}, "files": []}
                dirs_map[seg] = nxt
            bucket = nxt
        bucket["files"].append(mf)

    def _materialize(bucket: dict[str, Any], path_parts: tuple[str, ...]) -> list[VfsNode]:
        out: list[VfsNode] = []
        for seg, child_bucket in bucket["dirs"].items():
            child_parts = (*path_parts, seg)
            sub_children = _materialize(child_bucket, child_parts)
            count = len(sub_children)

            def _subdir_children(_c: list[VfsNode] = sub_children) -> list[VfsNode]:
                return list(_c)

            out.append(
                VfsNode(
                    id=f"{prefix}:subdir:{'/'.join(child_parts)}",
                    label=seg,
                    kind="subdir",
                    is_dir=True,
                    badge="1 item" if count == 1 else f"{count} items",
                    rel_path=seg,
                    children_loader=_subdir_children,
                    expand_in_tree=True,
                )
            )
        for mf in bucket["files"]:
            out.append(_material_file_node(mf, prefix=prefix, use_filepath_sub=False))
        return out

    return _materialize(root_bucket, ())


def _material_item_node(
    client: MoodleClient,
    course_id: int,
    item: MaterialItem,
    *,
    page_cache: _ClosureCache,
) -> VfsNode:
    item_rel = _safe_segment(f"{item.cmid}_{item.title}", f"mod_{item.cmid}")

    if item.modname == "supervideo":
        def _sv_preview() -> str:
            lines = [
                f"# {item.title}",
                "",
                "- Type: `supervideo` (SKIPPED)",
                f"- Reason: {item.skipped_reason}",
                "",
                "E3 exposes no read-only source URL for `mod_supervideo`,",
                "and its Web Service functions mutate watch progress.",
            ]
            if item.href:
                lines.extend(["", f"- Browser URL: {_md_autolink(item.href)}"])
            return "\n".join(lines)

        return VfsNode(
            id=f"c:{course_id}:sv:{item.cmid}",
            label=item.title,
            kind="supervideo",
            is_dir=False,
            badge="SKIP",
            timestamp=item.timemodified or None,
            rel_path=item_rel,
            downloadable=False,
            preview_loader=_sv_preview,
            meta={
                "skipped_reason": item.skipped_reason,
                "web_url": item.href or _site_url(client, f"mod/supervideo/view.php?id={item.cmid}"),
            },
        )

    def _get_page_body() -> dict[str, Any] | None:
        if item.modname != "page":
            return None

        def _fetch_pages() -> dict[int, dict[str, Any]]:
            try:
                pages = get_pages_by_courses(client, [course_id])
            except E3Error:
                pages = []
            return {int(p.get("coursemodule") or 0): p for p in pages}

        pages_by_cmid: dict[int, dict[str, Any]] = page_cache.get_or_load("pages", _fetch_pages)
        return pages_by_cmid.get(item.cmid)

    def _export_item(dest_root: Path) -> ExportPlan:
        plan = ExportPlan()
        item_dir = dest_root / item_rel
        used_by_dir: dict[Path, set[str]] = {}

        if item.kind == "url" and (item.url or item.href):
            target_url = item.url or item.href or ""
            md = f"# {item.title}\n\n- URL: {target_url}\n"
            if item.description:
                md += "\n" + html_to_markdown(item.description, base_url=client.base_url) + "\n"
            plan.generated.append(GeneratedFile(item_dir / "link.md", md))
            return plan

        if item.modname == "page":
            page = _get_page_body() or {}
            assets_dir = item_dir / "content_assets"
            used_assets = used_by_dir.setdefault(assets_dir, set())
            content = _embedded_assets_md(
                str(page.get("content") or ""),
                base_url=client.base_url,
                assets_dir=assets_dir,
                md_dir=item_dir,
                tasks=plan.downloads,
                used_names=used_assets,
            )
            lines = [f"# {item.title}", "", content, ""]
            used_cf = used_by_dir.setdefault(item_dir / "content_files", set())
            for entry in page.get("contentfiles") or []:
                url = str(entry.get("fileurl") or "")
                if not url:
                    continue
                name = str(entry.get("filename") or _url_basename(url))
                unique = deduplicate_filename(sanitize_filename(name), used_cf)
                dest = item_dir / "content_files" / unique
                plan.downloads.append(
                    DownloadTask(
                        url=url,
                        dest_path=dest,
                        expected_size=entry.get("filesize") or None,
                        modified_time=entry.get("timemodified") or None,
                    )
                )
                lines.append(f"- [{name}](content_files/{unique})")
            plan.generated.append(GeneratedFile(item_dir / "content.md", "\n".join(lines).rstrip() + "\n"))

        if item.description or item.intro_files:
            assets_dir = item_dir / "intro_assets"
            used_assets = used_by_dir.setdefault(assets_dir, set())
            intro_md = _embedded_assets_md(
                item.description or "",
                base_url=client.base_url,
                assets_dir=assets_dir,
                md_dir=item_dir,
                tasks=plan.downloads,
                used_names=used_assets,
            )
            lines = [f"# {item.title}", ""]
            if intro_md:
                lines.extend([intro_md, ""])
            if item.intro_files:
                lines.append("## Intro Files")
                used_if = used_by_dir.setdefault(item_dir / "intro_files", set())
                for mf in item.intro_files:
                    unique = deduplicate_filename(sanitize_filename(mf.filename), used_if)
                    dest = item_dir / "intro_files" / unique
                    plan.downloads.append(
                        DownloadTask(
                            url=mf.url,
                            dest_path=dest,
                            expected_size=mf.size or None,
                            modified_time=mf.timemodified or None,
                        )
                    )
                    lines.append(f"- [{mf.filename}](intro_files/{unique}) ({mf.kind}, {_fmt_size(mf.size)})")
                lines.append("")
            plan.generated.append(GeneratedFile(item_dir / "intro.md", "\n".join(lines).rstrip() + "\n"))

        for mf in item.files:
            sub = _safe_rel_subpath(mf.filepath)
            target_dir = item_dir / sub
            used = used_by_dir.setdefault(target_dir, set())
            unique = deduplicate_filename(sanitize_filename(mf.filename), used)
            plan.downloads.append(
                DownloadTask(
                    url=mf.url,
                    dest_path=target_dir / unique,
                    expected_size=mf.size or None,
                    modified_time=mf.timemodified or None,
                )
            )
        return plan

    def _preview_item() -> str:
        lines = [f"# {item.title}", "", f"- Kind: `{item.kind}` (`{item.modname}`)"]
        if item.timemodified:
            lines.append(f"- Modified: {_fmt_ts(item.timemodified)}")
        if item.url or item.href:
            lines.append(f"- URL: {_md_autolink(item.url or item.href or '')}")
        if item.files:
            total = sum(f.size or 0 for f in item.files)
            lines.append(f"- Files: {len(item.files)} ({_fmt_size(total)})")
        if item.intro_files:
            lines.append(f"- Intro files: {len(item.intro_files)}")
        if item.description:
            md = html_to_markdown(item.description, base_url=client.base_url)
            if md:
                lines.extend(["", "## Description", "", md])
        if item.modname == "page":
            page = _get_page_body()
            if page:
                body = html_to_markdown(str(page.get("content") or ""), base_url=client.base_url)
                if body:
                    lines.extend(["", "## Page Content", "", body])
                cfiles = page.get("contentfiles") or []
                if cfiles:
                    lines.extend(["", "## Content Files", ""])
                    for cf in cfiles:
                        lines.append(f"- {cf.get('filename') or '-'} ({_fmt_size(cf.get('filesize'))})")
        if item.files:
            lines.extend(["", "## Files", ""])
            for mf in item.files[:40]:
                lines.append(f"- {mf.filename} ({_fmt_size(mf.size)})")
            if len(item.files) > 40:
                lines.append(f"- ... and {len(item.files) - 40} more")
        return "\n".join(lines)

    has_children = bool(item.files or item.intro_files)
    total_size = sum(f.size or 0 for f in (*item.files, *item.intro_files)) or None
    if item.kind == "url":
        badge = "URL"
    elif item.modname == "page":
        badge = "PAGE"
    elif item.modname == "folder":
        badge = f"DIR ({len(item.files) + len(item.intro_files)})"
    elif item.modname == "label":
        badge = "NOTE"
    elif item.files:
        badge = item.files[0].kind.upper() if len(item.files) == 1 else f"{len(item.files)}F"
    else:
        badge = item.kind.upper()

    def _children() -> list[VfsNode]:
        out: list[VfsNode] = []
        prefix = f"c:{course_id}:m:{item.cmid}"
        if item.intro_files:
            for mf in item.intro_files:
                out.append(_material_file_node(mf, prefix=prefix, parent_sub="intro_files"))
        if any(bool(_safe_rel_subpath(mf.filepath).parts) for mf in item.files):
            out.extend(_build_folder_tree_nodes(item.files, prefix=prefix))
        else:
            for mf in item.files:
                out.append(_material_file_node(mf, prefix=prefix))
        return out

    is_dir = has_children and (
        item.modname == "folder"
        or len(item.files) + len(item.intro_files) > 1
        or bool(item.intro_files)
    )
    is_rich_dir = is_dir and item.modname in ("page", "url", "label")
    item_meta: dict[str, Any] = {}
    if item.modname == "url":
        item_web_url = _http_url_or_none(item.url) or _http_url_or_none(item.href)
    else:
        item_web_url = _http_url_or_none(item.href)
    if item_web_url:
        item_meta["web_url"] = item_web_url
    if is_dir and not is_rich_dir:
        header_parts: list[str] = []
        if item.description:
            desc_md = html_to_markdown(item.description, base_url=client.base_url).strip()
            if desc_md:
                header_parts.append(desc_md)
        item_url = item.url or item.href
        if item_url and all(item_url not in p for p in header_parts):
            header_parts.append(f"URL: {_md_autolink(item_url)}")
        if header_parts:
            item_meta["dir_preview_header"] = "\n".join(header_parts)
    elif item.modname == "resource" and len(item.files) == 1 and not item.intro_files:
        mf0 = item.files[0]
        item_meta["remote_file"] = {
            "url": mf0.url,
            "filename": mf0.filename,
            "size": mf0.size or None,
            "mimetype": mf0.server_mimetype,
            "has_description": bool(item.description),
        }

    return VfsNode(
        id=f"c:{course_id}:m:{item.cmid}",
        label=item.title,
        kind=item.kind,
        is_dir=is_dir,
        badge=badge,
        size=total_size,
        timestamp=item.timemodified or None,
        rel_path=item_rel,
        children_loader=_children if has_children else None,
        preview_loader=_preview_item if (not is_dir or is_rich_dir) else None,
        export_collector=_export_item,
        expand_in_tree=is_dir and not is_rich_dir,
        preload_request=(
            ("mod_page_get_pages_by_courses", {"courseids": [course_id]})
            if item.modname == "page"
            else None
        ),
        on_clear=page_cache.clear if item.modname == "page" else None,
        meta=item_meta,
    )


def build_materials_root(
    client: MoodleClient,
    course_id: int,
    *,
    label: str = "materials",
    materials: CourseMaterials | None = None,
) -> VfsNode:
    """Build a VFS root for a course's materials organized by section."""
    state_cache = _ClosureCache({"materials": materials} if materials is not None else None)
    page_cache = _ClosureCache()

    def _clear() -> None:
        state_cache.clear()
        page_cache.clear()

    def _load() -> list[VfsNode]:
        mat = state_cache.get_or_load("materials", lambda: get_course_materials(client, course_id))
        section_nums: dict[int, int] = {}
        for sec_raw in mat.sections:
            if not isinstance(sec_raw, Mapping):
                continue
            sid_raw = sec_raw.get("id")
            snum_raw = sec_raw.get("section")
            if sid_raw is not None and snum_raw is not None:
                try:
                    section_nums[int(sid_raw)] = int(snum_raw)
                except (TypeError, ValueError):
                    pass
        sections: dict[str, list[MaterialItem]] = {}
        order: list[str] = []
        for item in mat.items:
            sec_name = item.section_name or f"section_{item.section_id}"
            if sec_name not in sections:
                sections[sec_name] = []
                order.append(sec_name)
            sections[sec_name].append(item)

        nodes: list[VfsNode] = []
        for sec_name in order:
            sec_items = sections[sec_name]
            sec_rel = _safe_segment(sec_name, "general")
            item_nodes = [
                _material_item_node(client, course_id, item, page_cache=page_cache)
                for item in sec_items
            ]
            sec_num = next(
                (section_nums[it.section_id] for it in sec_items if it.section_id in section_nums),
                None,
            )
            sec_web_url = (
                _site_url(client, f"course/view.php?id={course_id}#section-{sec_num}")
                if sec_num is not None
                else _site_url(client, f"course/view.php?id={course_id}")
            )

            def _sec_children(_items: list[VfsNode] = item_nodes) -> list[VfsNode]:
                return list(_items)

            nodes.append(
                VfsNode(
                    id=f"c:{course_id}:sec:{sec_rel}",
                    label=sec_name,
                    kind="section",
                    is_dir=True,
                    badge=f"{len(item_nodes)} items",
                    rel_path=sec_rel,
                    children_loader=_sec_children,
                    expand_in_tree=True,
                    meta={"web_url": sec_web_url},
                )
            )
        return nodes

    return VfsNode(
        id=f"c:{course_id}:materials",
        label=label,
        kind="dir",
        is_dir=True,
        badge="MATERIALS",
        rel_path="materials",
        children_loader=_load,
        preload_requests=(
            ("core_course_get_contents", {"courseid": int(course_id)}),
            ("mod_folder_get_folders_by_courses", {"courseids": [int(course_id)]}),
        ),
        on_clear=_clear,
        meta={"web_url": _site_url(client, f"course/view.php?id={course_id}")},
    )


def _discussion_to_md(
    client: MoodleClient,
    disc: dict[str, Any],
    posts: Sequence[dict[str, Any]],
    *,
    md_dir: Path | None = None,
    assets_dir: Path | None = None,
    tasks: list[DownloadTask] | None = None,
) -> str:
    disc_id = disc.get("discussion") or disc.get("id") or 0
    subject = str(disc.get("subject") or disc.get("name") or f"discussion_{disc_id}").strip()
    lines = [
        f"# {subject}",
        "",
        f"- Forum: {disc.get('forum_name') or disc.get('forum_type') or '-'}",
    ]
    if disc.get("course_name"):
        lines.append(f"- Course: {disc['course_name']}")
    lines.extend([
        f"- Author: {_author_name(disc)}",
        f"- Created: {_fmt_ts(disc.get('post_time') or disc.get('created') or disc.get('timestart'))}",
        "",
    ])
    flat = flatten_thread(posts) if posts else []
    if not flat and (disc.get("message") or disc.get("attachments")):
        flat = [disc]
    used_assets: set[str] = set()
    for post in flat:
        depth = int(post.get("depth", 0) or 0)
        heading = "#" * min(6, 2 + depth)
        created = _fmt_ts(post.get("created") or post.get("timecreated"))
        lines.extend([f"{heading} {_author_name(post)} ({created})", ""])
        msg_html = str(post.get("message") or "")
        if msg_html:
            if tasks is not None and assets_dir is not None and md_dir is not None:
                body = _embedded_assets_md(
                    msg_html,
                    base_url=client.base_url,
                    assets_dir=assets_dir,
                    md_dir=md_dir,
                    tasks=tasks,
                    used_names=used_assets,
                )
            else:
                body = html_to_markdown(msg_html, base_url=client.base_url)
            if body:
                lines.extend([body, ""])
        attachments = post.get("attachments") or []
        if attachments:
            lines.append("**Attachments:**")
            for att in attachments:
                att_url = str(att.get("fileurl") or att.get("url") or "")
                att_name = str(att.get("filename") or _url_basename(att_url))
                if tasks is not None and assets_dir is not None and md_dir is not None and att_url:
                    unique = deduplicate_filename(sanitize_filename(att_name), used_assets)
                    dest = assets_dir / unique
                    tasks.append(DownloadTask(url=att_url, dest_path=dest, expected_size=att.get("filesize") or None))
                    rel = os.path.relpath(dest, md_dir).replace(os.sep, "/")
                    lines.append(f"- [{att_name}]({rel}) ({_fmt_size(att.get('filesize'))})")
                else:
                    lines.append(f"- {att_name} ({_fmt_size(att.get('filesize'))})")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _disc_has_known_attachments(disc: Mapping[str, Any]) -> bool:
    if disc.get("attachments"):
        return True
    att_flag = disc.get("attachment")
    if isinstance(att_flag, bool):
        if att_flag:
            return True
    elif att_flag is not None and str(att_flag).strip() not in ("", "0", "false", "False"):
        return True
    raw_posts = disc.get("posts")
    if raw_posts:
        for post in flatten_thread(raw_posts):
            if isinstance(post, Mapping) and post.get("attachments"):
                return True
    return False


def _discussion_attachment_entries(
    disc: Mapping[str, Any],
    posts: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    flat = flatten_thread(posts) if posts else []
    if not flat and disc.get("attachments"):
        flat = [dict(disc)]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for post in flat:
        for att in post.get("attachments") or []:
            if not isinstance(att, Mapping):
                continue
            url = str(att.get("fileurl") or att.get("url") or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            out.append(dict(att))
    return out


def _discussion_node(client: MoodleClient, disc: dict[str, Any], *, prefix: str, show_course: bool = False) -> VfsNode:
    disc_id = int(disc.get("discussion") or disc.get("id") or 0)
    subject = str(disc.get("subject") or disc.get("name") or f"discussion_{disc_id}").strip()
    course_prefix = str(disc.get("course_name") or "").strip() if show_course else ""
    label = subject
    ts = int(disc.get("post_time") or disc.get("timestart") or disc.get("created") or 0) or None
    posts_cache = _ClosureCache()

    has_inline_complete = "message" in disc and int(disc.get("numreplies") or 0) == 0

    def _get_posts() -> list[dict[str, Any]]:
        def _fetch_posts() -> list[dict[str, Any]]:
            raw = disc.get("posts")
            if raw:
                return list(raw)
            if has_inline_complete:
                return []
            if disc_id:
                return get_discussion_posts(client, disc_id)
            return []

        return posts_cache.get_or_load("posts", _fetch_posts)

    def _preview() -> str:
        posts = _get_posts()
        return _discussion_to_md(client, disc, posts)

    def _export(dest_root: Path) -> ExportPlan:
        posts = _get_posts()
        tasks: list[DownloadTask] = []
        assets_dir = dest_root / "assets" / f"d_{disc_id}"
        md_path = dest_root / (_safe_segment(f"{disc_id}_{subject}", f"disc_{disc_id}") + ".md")
        md = _discussion_to_md(client, disc, posts, md_dir=dest_root, assets_dir=assets_dir, tasks=tasks)
        return ExportPlan(downloads=tasks, generated=[GeneratedFile(md_path, md)])

    has_attachments = _disc_has_known_attachments(disc)

    def _children() -> list[VfsNode]:
        posts = _get_posts()
        entries = _discussion_attachment_entries(disc, posts)
        out: list[VfsNode] = []
        used_names: set[str] = set()
        for idx, att in enumerate(entries):
            furl = str(att.get("fileurl") or att.get("url") or "").strip()
            if not furl:
                continue
            fname = str(att.get("filename") or _url_basename(furl))
            unique = deduplicate_filename(sanitize_filename(fname), used_names)
            fsize = int(att.get("filesize") or 0) or None
            fts = int(att.get("timemodified") or 0) or None

            def _dl_one(
                dest_root: Path,
                _url: str = furl,
                _unique: str = unique,
                _size: int | None = fsize,
                _ts: int | None = fts,
            ) -> ExportPlan:
                return ExportPlan(
                    downloads=[
                        DownloadTask(
                            url=_url,
                            dest_path=dest_root / _unique,
                            expected_size=_size,
                            modified_time=_ts,
                        )
                    ]
                )

            def _file_preview(_n: str = fname, _s: int | None = fsize) -> str:
                return f"# {_n}\n\n- Category: `ATTACH`\n- Size: {_fmt_size(_s)}\n\nPress `d` to download."

            out.append(
                VfsNode(
                    id=f"{prefix}:disc:{disc_id}:att:{idx}:{unique}",
                    label=fname,
                    kind="file",
                    is_dir=False,
                    badge="ATTACH",
                    size=fsize,
                    timestamp=fts,
                    rel_path=unique,
                    preview_loader=_file_preview,
                    export_collector=_dl_one,
                    meta={
                        "remote_file": {
                            "url": furl,
                            "filename": fname,
                            "size": fsize,
                            "mimetype": str(att.get("mimetype") or ""),
                        }
                    },
                )
            )
        return out

    preload_req: tuple[str, dict[str, Any]] | None = (
        (
            "mod_forum_get_discussion_posts",
            {"discussionid": disc_id, "sortby": "created", "sortdirection": "ASC"},
        )
        if not disc.get("posts") and not has_inline_complete and disc_id
        else None
    )

    disc_meta: dict[str, Any] = {}
    if course_prefix:
        disc_meta["prefix"] = course_prefix
    disc_web_url = _http_url_or_none(disc.get("url"))
    if not disc_web_url and disc_id:
        disc_web_url = _site_url(client, f"mod/forum/discuss.php?d={disc_id}")
    if disc_web_url:
        disc_meta["web_url"] = disc_web_url

    return VfsNode(
        id=f"{prefix}:disc:{disc_id}",
        label=label,
        kind="discussion",
        is_dir=has_attachments,
        badge=_author_name(disc),
        timestamp=ts,
        rel_path=_safe_segment(f"{disc_id}_{subject}", f"disc_{disc_id}") + ".md",
        children_loader=_children if has_attachments else None,
        preview_loader=_preview,
        export_collector=_export,
        preload_request=preload_req,
        on_clear=posts_cache.clear,
        meta=disc_meta,
    )


def build_announcements_root(
    client: MoodleClient,
    *,
    course_id: int | None = None,
    include_qa: bool = True,
    filter_expired: bool = False,
    all_pages: bool = True,
    label: str = "announcements",
) -> VfsNode:
    """Build a VFS root for all-course or single-course announcements."""

    def _load() -> list[VfsNode]:
        if course_id is None:
            discussions = get_all_announcements(
                client,
                include_posts=False,
                include_qa=include_qa,
                filter_expired=filter_expired,
                all_pages=all_pages,
            )
            return [
                _discussion_node(client, d, prefix="ann:all", show_course=True)
                for d in discussions
            ]
        data = get_course_announcements(
            client,
            course_id,
            include_posts=False,
            include_qa=include_qa,
            filter_expired=filter_expired,
            all_pages=all_pages,
        )
        discussions = data.get("discussions") or []
        by_forum: dict[str, list[dict[str, Any]]] = {}
        for disc in discussions:
            fname = str(disc.get("forum_name") or "announcements")
            by_forum.setdefault(fname, []).append(disc)
        if len(by_forum) <= 1:
            return [
                _discussion_node(client, d, prefix=f"c:{course_id}:ann")
                for d in discussions
            ]
        nodes: list[VfsNode] = []
        for fname, items in by_forum.items():
            frel = _safe_segment(fname, "forum")
            dnodes = [_discussion_node(client, d, prefix=f"c:{course_id}:f:{frel}") for d in items]
            first_fid = 0
            if items:
                raw_fid = items[0].get("forum_id") or items[0].get("forum") or 0
                try:
                    first_fid = int(raw_fid)
                except (TypeError, ValueError):
                    first_fid = 0
            forum_web_url = (
                _site_url(client, f"mod/forum/view.php?f={first_fid}")
                if first_fid > 0
                else _site_url(client, f"course/view.php?id={course_id}")
            )

            def _forum_children(_ds: list[VfsNode] = dnodes) -> list[VfsNode]:
                return list(_ds)

            nodes.append(
                VfsNode(
                    id=f"c:{course_id}:forum:{frel}",
                    label=fname,
                    kind="forum",
                    is_dir=True,
                    badge=f"{len(dnodes)} posts",
                    rel_path=frel,
                    children_loader=_forum_children,
                    expand_in_tree=True,
                    meta={"web_url": forum_web_url},
                )
            )
        return nodes

    return VfsNode(
        id=f"c:{course_id}:announcements" if course_id is not None else "announcements:all",
        label=label,
        kind="dir",
        is_dir=True,
        badge="FORUM",
        rel_path="announcements",
        children_loader=_load,
        preload_request=(
            ("mod_forum_get_forums_by_courses", {"courseids": [int(course_id)]})
            if course_id is not None
            else None
        ),
        meta=(
            {"web_url": _site_url(client, f"course/view.php?id={course_id}")}
            if course_id is not None
            else {}
        ),
    )


def build_site_news_root(
    client: MoodleClient,
    *,
    perpage: int = 50,
    filter_expired: bool = False,
    all_pages: bool = True,
    label: str = "site_news",
) -> VfsNode:
    """Build a VFS root for site-wide announcements (forumid=1)."""

    def _load() -> list[VfsNode]:
        discussions = get_site_news(
            client,
            forum_id=1,
            perpage=perpage,
            include_posts=False,
            filter_expired=filter_expired,
            all_pages=all_pages,
        )
        return [_discussion_node(client, d, prefix="site_news") for d in discussions]

    return VfsNode(
        id="site_news",
        label=label,
        kind="dir",
        is_dir=True,
        badge="NEWS",
        rel_path="site_news",
        children_loader=_load,
    )


def _assignment_feedback_files(assign: dict[str, Any]) -> list[dict[str, Any]]:
    """Return merged feedback files (``assignfeedback_file`` + filtered ``editpdf``)."""
    if "feedback_files" in assign and assign.get("feedback_files") is not None:
        return [f for f in (assign.get("feedback_files") or []) if isinstance(f, dict)]
    fb = assign.get("feedback")
    sources: list[Any] = []
    if isinstance(fb, dict):
        sources.extend(fb.get("files") or [])
    sources.extend(assign.get("editpdf_files") or [])
    out: list[dict[str, Any]] = []
    seen: set[Any] = set()
    for f in sources:
        if not isinstance(f, dict):
            continue
        url = str(f.get("fileurl") or f.get("url") or "").strip()
        key: Any = url if url else (str(f.get("filename") or ""), f.get("filesize"))
        if key in seen:
            continue
        seen.add(key)
        out.append(f)
    return out


def _assignment_rules_summary(assign: dict[str, Any]) -> str | None:
    """Return a concise one-line summary of assignment submission rules."""
    if assign.get("is_grade_only"):
        return "none (grade/info only)"
    rules = assign.get("rules")
    if not isinstance(rules, dict):
        return None
    parts: list[str] = []
    modes: list[str] = []
    if rules.get("file_enabled"):
        modes.append("file")
    if rules.get("text_enabled"):
        modes.append("online text")
    if modes:
        parts.append(" + ".join(modes))
    filetypes = rules.get("allowed_filetypes") or assign.get("allowed_filetypes") or []
    if filetypes:
        parts.append("types: " + ", ".join(f".{ext}" for ext in filetypes))
    if rules.get("file_enabled"):
        max_files = rules.get("max_files")
        if max_files is not None and int(max_files) > 0:
            parts.append(f"max {int(max_files)} file{'s' if int(max_files) != 1 else ''}")
        max_bytes = rules.get("max_bytes")
        if max_bytes is not None and int(max_bytes) > 0:
            parts.append(f"limit {_fmt_size(int(max_bytes))}")
    word_limit = rules.get("word_limit")
    if word_limit:
        parts.append(f"word limit {word_limit}")
    if assign.get("submissiondrafts"):
        parts.append("drafts confirmation required")
    return " · ".join(parts) if parts else None


def _assignment_file_entries(assign: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    out: list[tuple[str, str, dict[str, Any]]] = []
    groups: list[tuple[str, str, list[Any]]] = [
        ("attachments", "ATTACH", list(assign.get("intro_attachments") or [])),
        ("submitted", "SUBMIT", list(assign.get("submitted_files") or [])),
        ("feedback_files", "FEEDBACK", _assignment_feedback_files(assign)),
    ]
    for folder, tag, entries in groups:
        for f in entries:
            if isinstance(f, dict) and (f.get("fileurl") or f.get("url")):
                out.append((folder, tag, f))
    return out


def _assignment_node(client: MoodleClient, course_id: int, assign: dict[str, Any], *, is_staff: bool = False) -> VfsNode:
    aid = int(assign.get("id") or 0)
    name = str(assign.get("name") or f"assignment_{aid}").strip()
    a_rel = _safe_segment(f"{aid}_{name}", f"assign_{aid}")
    due_ts = int(assign.get("duedate") or 0) or None
    state = str(assign.get("state") or "-")

    def _build_md(*, dest_dir: Path | None = None, tasks: list[DownloadTask] | None = None) -> str:
        is_late = assign.get("is_late")
        late_line = (
            "- Late: `unknown (submission status not fetched)`"
            if is_late is None
            else f"- Late: `{is_late}`"
        )
        lines = [
            f"# {name}",
            "",
            f"- State: `{state}`",
            f"- Open: {_fmt_ts(assign.get('allowsubmissionsfromdate'))}",
            f"- Due: {_fmt_ts(due_ts)}" + (" *(00:00 midnight convention)*" if assign.get("due_is_midnight") else ""),
            f"- Cutoff: {_fmt_ts(assign.get('cutoffdate'))}",
            late_line,
        ]
        grading_status = str(assign.get("grading_status") or "").strip()
        if grading_status and (
            assign.get("marking_workflow") or grading_status.lower() != "notgraded"
        ):
            lines.append(f"- Grading status: `{grading_status}`")
        rules_summary = _assignment_rules_summary(assign)
        if rules_summary:
            lines.append(f"- Submission: {rules_summary}")
        if assign.get("grade_for_display"):
            lines.append(f"- Grade: {assign['grade_for_display']}")
        lines.append("")
        intro_html = str(assign.get("intro") or "")
        if intro_html:
            if dest_dir is not None and tasks is not None:
                intro_md = _embedded_assets_md(
                    intro_html,
                    base_url=client.base_url,
                    assets_dir=dest_dir / "intro_assets",
                    md_dir=dest_dir,
                    tasks=tasks,
                    used_names=set(),
                )
            else:
                intro_md = html_to_markdown(intro_html, base_url=client.base_url)
            if intro_md:
                lines.extend(["## Description", "", intro_md, ""])
        for heading, folder, entries in (
            ("Teacher Attachments", "attachments", assign.get("intro_attachments") or []),
            ("Submitted Files", "submitted", assign.get("submitted_files") or []),
            ("Feedback Files", "feedback_files", _assignment_feedback_files(assign)),
        ):
            if not entries:
                continue
            used: set[str] = set()
            lines.extend([f"## {heading}", ""])
            for f in entries:
                fname = str(f.get("filename") or "file")
                furl = str(f.get("fileurl") or f.get("url") or "")
                if tasks is not None and dest_dir is not None and furl:
                    unique = deduplicate_filename(sanitize_filename(fname), used)
                    tasks.append(DownloadTask(url=furl, dest_path=dest_dir / folder / unique, expected_size=f.get("filesize") or None))
                    lines.append(f"- [{fname}]({folder}/{unique})")
                else:
                    lines.append(f"- {fname} ({_fmt_size(f.get('filesize'))})")
            lines.append("")
        if assign.get("online_text"):
            lines.extend(["## Online Text Submission", "", html_to_markdown(str(assign["online_text"])), ""])
        fb = assign.get("feedback")
        if isinstance(fb, dict):
            comments = str(fb.get("comments") or "").strip()
            graded_date = fb.get("graded_date")
            grade_disp = fb.get("grade_for_display")
            fb_lines: list[str] = []
            if graded_date:
                fb_lines.append(f"- Graded: {_fmt_ts(graded_date)}")
            if grade_disp and not assign.get("grade_for_display"):
                fb_lines.append(f"- Grade: {grade_disp}")
            if comments:
                if fb_lines:
                    fb_lines.append("")
                fb_lines.append(html_to_markdown(comments, base_url=client.base_url))
            if fb_lines:
                lines.extend(["## Feedback", "", *fb_lines, ""])
        elif isinstance(fb, str) and fb.strip():
            lines.extend(["## Feedback", "", html_to_markdown(fb, base_url=client.base_url), ""])
        return "\n".join(lines).rstrip() + "\n"

    def _export(dest_root: Path) -> ExportPlan:
        a_dir = dest_root / a_rel
        tasks: list[DownloadTask] = []
        md = _build_md(dest_dir=a_dir, tasks=tasks)
        return ExportPlan(downloads=tasks, generated=[GeneratedFile(a_dir / "assignment.md", md)])

    file_entries = _assignment_file_entries(assign)

    assign_cmid = int(assign.get("cmid") or 0) or None
    assign_web_url = (
        _site_url(client, f"mod/assign/view.php?id={assign_cmid}")
        if assign_cmid
        else _site_url(client, f"course/view.php?id={course_id}")
    )

    def _children() -> list[VfsNode]:
        out: list[VfsNode] = []
        for folder, tag, f in file_entries:
            fname = str(f.get("filename") or "file")
            furl = str(f.get("fileurl") or f.get("url") or "")
            fsize = int(f.get("filesize") or 0) or None

            def _dl_one(dest_root: Path, _url: str = furl, _name: str = fname, _folder: str = folder, _size: int | None = fsize) -> ExportPlan:
                return ExportPlan(
                    downloads=[DownloadTask(url=_url, dest_path=dest_root / _folder / sanitize_filename(_name), expected_size=_size)]
                )

            def _file_preview(_n: str = fname, _t: str = tag, _s: int | None = fsize, _fd: str = folder) -> str:
                return f"# {_n}\n\n- Category: `{_t}` (`{_fd}/`)\n- Size: {_fmt_size(_s)}\n\nPress `d` to download."

            out.append(
                VfsNode(
                    id=f"c:{course_id}:a:{aid}:{folder}:{fname}",
                    label=fname,
                    kind="file",
                    is_dir=False,
                    badge=tag,
                    size=fsize,
                    rel_path=f"{folder}/{sanitize_filename(fname)}",
                    preview_loader=_file_preview,
                    export_collector=_dl_one,
                    meta={
                        "remote_file": {
                            "url": furl,
                            "filename": fname,
                            "size": fsize,
                            "mimetype": str(f.get("mimetype") or ""),
                        }
                    },
                )
            )
        if is_staff and aid:
            out.append(
                build_teaching_submissions_root(
                    client,
                    course_id,
                    aid,
                    cmid=assign_cmid,
                    label="teaching_submissions",
                )
            )
        return out

    has_children = bool(file_entries) or (is_staff and bool(aid))
    return VfsNode(
        id=f"c:{course_id}:a:{aid}",
        label=name,
        kind="assignment",
        is_dir=has_children,
        badge=state.upper(),
        timestamp=due_ts,
        rel_path=a_rel,
        children_loader=_children if has_children else None,
        preview_loader=lambda: _build_md(),
        export_collector=_export,
        meta={"web_url": assign_web_url},
    )


def build_assignments_root(
    client: MoodleClient,
    course_id: int,
    *,
    include_status: bool = True,
    is_staff: bool = False,
    label: str = "assignments",
) -> VfsNode:
    """Build a VFS root for a course's assignments."""

    def _load() -> list[VfsNode]:
        assignments = get_course_assignments(client, course_id, include_status=include_status)
        return [_assignment_node(client, course_id, a, is_staff=is_staff) for a in assignments]

    return VfsNode(
        id=f"c:{course_id}:assignments",
        label=label,
        kind="dir",
        is_dir=True,
        badge="ASSIGN",
        rel_path="assignments",
        children_loader=_load,
        preload_request=("mod_assign_get_assignments", {"courseids": [int(course_id)]}),
        meta={"web_url": _site_url(client, f"course/view.php?id={course_id}")},
    )


def _quiz_node(client: MoodleClient, course_id: int, quiz: dict[str, Any]) -> VfsNode:
    qid = int(quiz.get("id") or 0)
    name = str(quiz.get("name") or f"quiz_{qid}").strip()
    q_rel = _safe_segment(f"{qid}_{name}", f"quiz_{qid}")
    attempts = list(quiz.get("attempts_list") or [])

    def _quiz_md() -> str:
        lines = [
            f"# {name}",
            "",
            f"- State: `{quiz.get('state', '-')}`",
            f"- Open: {_fmt_ts(quiz.get('timeopen'))}",
            f"- Close: {_fmt_ts(quiz.get('timeclose'))}",
            f"- Attempts allowed: `{quiz.get('attempts')}`",
            f"- Computed grade: `{quiz.get('computed_grade')}`",
            f"- Recorded attempts: {len(attempts)}",
            "",
        ]
        if quiz.get("intro"):
            lines.extend([html_to_markdown(str(quiz["intro"]), base_url=client.base_url), ""])
        return "\n".join(lines).rstrip() + "\n"

    def _attempt_node(att: dict[str, Any]) -> VfsNode:
        att_id = int(att.get("id") or 0)
        att_num = att.get("attempt") or att_id
        review_cache = _ClosureCache()

        def _get_review() -> dict[str, Any]:
            return review_cache.get_or_load("review", lambda: get_attempt_review(client, att_id))

        def _preview_att() -> str:
            lines = [
                f"# {name} — Attempt #{att_num}",
                "",
                f"- State: `{att.get('state') or '-'}`",
                f"- Sum grades: `{att.get('sumgrades')}`",
                f"- Finished: {_fmt_ts(att.get('timefinish'))}",
                "",
            ]
            if att_id:
                try:
                    rev = _get_review()
                    questions = rev.get("questions") or []
                    if rev.get("grade") is not None:
                        lines.append(f"- Review grade: `{rev.get('grade')}`")
                    if questions:
                        lines.extend(["", "## Questions (read-only review)", ""])
                        for q in questions:
                            lines.append(
                                f"- Slot {q.get('slot') or '-'}: `{q.get('type') or '-'}` — "
                                f"{q.get('status') or '-'} (mark: {q.get('mark') if q.get('mark') is not None else '-'})"
                            )
                except E3Error as exc:
                    lines.append(f"- Review unavailable: {exc}")
            return "\n".join(lines)

        def _export_att(dest_root: Path) -> ExportPlan:
            generated = [
                GeneratedFile(
                    dest_root / f"attempt_{att_num}.json",
                    json.dumps(att, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                )
            ]
            if att_id:
                try:
                    rev = _get_review()
                    generated.append(
                        GeneratedFile(
                            dest_root / f"attempt_{att_num}_review.json",
                            json.dumps(rev, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        )
                    )
                except E3Error:
                    pass
            return ExportPlan(generated=generated)

        return VfsNode(
            id=f"c:{course_id}:q:{qid}:att:{att_id}",
            label=f"Attempt #{att_num}",
            kind="attempt",
            is_dir=False,
            badge=str(att.get("state") or "-").upper(),
            timestamp=int(att.get("timefinish") or 0) or None,
            rel_path=f"attempt_{att_num}.json",
            preview_loader=_preview_att,
            export_collector=_export_att,
            preload_request=(
                ("mod_quiz_get_attempt_review", {"attemptid": att_id, "page": -1})
                if att_id
                else None
            ),
            on_clear=review_cache.clear,
            meta=(
                {"web_url": _site_url(client, f"mod/quiz/review.php?attempt={att_id}")}
                if att_id
                else {}
            ),
        )

    def _export_quiz(dest_root: Path) -> ExportPlan:
        q_dir = dest_root / q_rel
        plan = ExportPlan(generated=[GeneratedFile(q_dir / "quiz.md", _quiz_md())])
        for att in attempts:
            plan.merge(_attempt_node(att).export_collector(q_dir))  # type: ignore[misc]
        return plan

    quiz_cmid = int(quiz.get("coursemodule") or 0) or None
    quiz_web_url = (
        _site_url(client, f"mod/quiz/view.php?id={quiz_cmid}")
        if quiz_cmid
        else _site_url(client, f"course/view.php?id={course_id}")
    )

    return VfsNode(
        id=f"c:{course_id}:q:{qid}",
        label=name,
        kind="quiz",
        is_dir=bool(attempts),
        badge=str(quiz.get("state") or "-").upper(),
        timestamp=int(quiz.get("timeclose") or 0) or None,
        rel_path=q_rel,
        children_loader=(lambda: [_attempt_node(a) for a in attempts]) if attempts else None,
        preview_loader=_quiz_md,
        export_collector=_export_quiz,
        meta={"web_url": quiz_web_url},
    )


def build_quizzes_root(client: MoodleClient, course_id: int, *, label: str = "quizzes") -> VfsNode:
    """Build a VFS root for a course's quizzes and read-only attempt reviews."""

    def _load() -> list[VfsNode]:
        quizzes = get_course_quizzes(client, course_id, include_reviews=False)
        return [_quiz_node(client, course_id, q) for q in quizzes]

    return VfsNode(
        id=f"c:{course_id}:quizzes",
        label=label,
        kind="dir",
        is_dir=True,
        badge="QUIZ",
        rel_path="quizzes",
        children_loader=_load,
        preload_request=("mod_quiz_get_quizzes_by_courses", {"courseids": [int(course_id)]}),
        meta={"web_url": _site_url(client, f"course/view.php?id={course_id}")},
    )


def _md_cell(value: Any) -> str:
    return str(value if value is not None and value != "" else "-").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _grades_to_md(title: str, items: Sequence[dict[str, Any]], *, base_url: str = "") -> str:
    lines = [
        f"# Grades — {title}",
        "",
        "| Item | Grade | Range | Percentage | Weight | Hidden |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    feedback_sections: list[str] = []
    for item in items:
        raw_name = str(item.get("itemname") or item.get("itemtype") or "-")
        name = _md_cell(raw_name)
        grade = _md_cell(item.get("gradeformatted"))
        rng = _md_cell(item.get("rangeformatted"))
        pct = _md_cell(item.get("percentageformatted"))
        wt = _md_cell(item.get("weightformatted"))
        hidden = "yes" if item.get("gradeishidden") else "no"
        lines.append(f"| {name} | {grade} | {rng} | {pct} | {wt} | {hidden} |")
        if item.get("feedback"):
            fb_md = html_to_markdown(str(item["feedback"]), base_url=base_url)
            if fb_md:
                feedback_sections.extend([f"### {raw_name}", "", fb_md, ""])
    if feedback_sections:
        lines.extend(["", "## Feedback", "", *feedback_sections])
        return "\n".join(lines).rstrip() + "\n"
    return "\n".join(lines) + "\n"


def _mail_to_md(title: str, messages: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        f"# Mail — {title}",
        "",
        "| Subject | From | Course | Time | Status | Attachments |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for m in messages:
        subject = _md_cell(m.get("subject"))
        sender_obj = m.get("sender")
        sender = _md_cell(sender_obj.get("fullname") if isinstance(sender_obj, Mapping) else sender_obj)
        course_obj = m.get("course")
        course_name = _md_cell(course_obj.get("shortname") if isinstance(course_obj, Mapping) else course_obj)
        ts = int(m.get("time") or 0) or None
        status = "unread" if m.get("unread") else "read"
        att_count = _md_cell(m.get("attachments") if m.get("attachments") is not None else 0)
        lines.append(f"| {subject} | {sender} | {course_name} | {_md_cell(_fmt_ts(ts))} | {status} | {att_count} |")
    lines.extend(["", "_Note: Message bodies are not opened to preserve read state._"])
    return "\n".join(lines) + "\n"


def _calendar_to_md(title: str, events: Sequence[dict[str, Any]], *, base_url: str = "") -> str:
    lines = [
        f"# Calendar — {title}",
        "",
        "| Course | Event | Kind | Due / Start |",
        "| --- | --- | --- | --- |",
    ]
    details: list[str] = []
    for ev in events:
        ev_title = str(ev.get("normalized_name") or ev.get("name") or "-")
        course = ev.get("course") or {}
        cname = str(course.get("shortname") or course.get("fullname") or "-") if isinstance(course, Mapping) else "-"
        ts = int(ev.get("timesort") or ev.get("timestart") or 0) or None
        kind = str(ev.get("reminder_kind") or ev.get("eventtype") or "-")
        lines.append(f"| {_md_cell(cname)} | {_md_cell(ev_title)} | {_md_cell(kind)} | {_md_cell(_fmt_ts(ts))} |")
        url = ev.get("url")
        desc = ev.get("description")
        if url or desc:
            heading = f"[{cname}] {ev_title}" if cname != "-" else ev_title
            details.extend([f"### {heading}", ""])
            if url:
                details.append(f"- URL: {url}")
            if desc:
                desc_md = html_to_markdown(str(desc), base_url=base_url)
                if desc_md:
                    if url:
                        details.append("")
                    details.append(desc_md)
            details.append("")
    if details:
        lines.extend(["", "## Details", "", *details])
        return "\n".join(lines).rstrip() + "\n"
    return "\n".join(lines) + "\n"


def _roster_to_md(title: str, people: Sequence[dict[str, Any]]) -> str:
    lines = [
        f"# Roster — {title}",
        "",
        "| Student ID | Name | Roles | Email |",
        "| --- | --- | --- | --- |",
    ]
    for p in people:
        sid = _md_cell(p.get("student_id"))
        name = _md_cell(p.get("display_name") or p.get("fullname"))
        roles = _md_cell(", ".join(str(r) for r in (p.get("roles") or [])))
        email = _md_cell(p.get("email"))
        lines.append(f"| {sid} | {name} | {roles} | {email} |")
    return "\n".join(lines) + "\n"


def build_course_grades_root(
    client: MoodleClient,
    course_id: int,
    *,
    course_name: str | None = None,
    include_hidden: bool = True,
    include_categories: bool = False,
    label: str = "grades",
) -> VfsNode:
    """Build a VFS root for a single course's grade items."""
    title = course_name or str(course_id)
    cache = _ClosureCache()

    def _get_items() -> list[dict[str, Any]]:
        return cache.get_or_load(
            "items",
            lambda: get_course_grade_items(
                client,
                course_id,
                include_hidden=include_hidden,
                include_categories=include_categories,
            ),
        )

    def _load() -> list[VfsNode]:
        items = _get_items()
        nodes: list[VfsNode] = []
        for idx, item in enumerate(items):
            name = str(item.get("itemname") or item.get("itemtype") or f"item_{idx}")
            grade = str(item.get("gradeformatted") or "-")
            hidden = " (hidden)" if item.get("gradeishidden") else ""

            def _preview(it: dict[str, Any] = item, _n: str = name) -> str:
                lines = [
                    f"# {_n}",
                    "",
                    f"- Grade: {it.get('gradeformatted') or '-'}",
                    f"- Range: {it.get('rangeformatted') or '-'}",
                    f"- Percentage: {it.get('percentageformatted') or '-'}",
                    f"- Weight: {it.get('weightformatted') or '-'}",
                    f"- Hidden: {'yes' if it.get('gradeishidden') else 'no'}",
                ]
                if it.get("feedback"):
                    lines.extend(["", "## Feedback", "", html_to_markdown(str(it["feedback"]), base_url=client.base_url)])
                return "\n".join(lines)

            def _grade_export(dest_root: Path, _item: dict[str, Any] = item) -> ExportPlan:
                single = [_item]
                return ExportPlan(
                    generated=[
                        GeneratedFile(dest_root / "grades.json", json.dumps(single, ensure_ascii=False, indent=2, sort_keys=True) + "\n"),
                        GeneratedFile(dest_root / "grades.md", _grades_to_md(title, single, base_url=client.base_url)),
                    ]
                )

            nodes.append(
                VfsNode(
                    id=f"c:{course_id}:grade:{idx}",
                    label=name,
                    kind="grade",
                    is_dir=False,
                    badge=f"{grade}{hidden}",
                    preview_loader=_preview,
                    export_collector=_grade_export,
                    meta={
                        "web_url": _site_url(client, f"grade/report/user/index.php?id={course_id}"),
                        "batch_export": _make_batch_export_meta(
                            kind="grades",
                            group_id=f"c:{course_id}:grades",
                            title=title,
                            stem="grades",
                            record=item,
                            to_md=lambda recs: _grades_to_md(title, recs, base_url=client.base_url),
                        ),
                    },
                )
            )
        return nodes

    def _export(dest_root: Path) -> ExportPlan:
        items = _get_items()
        g_dir = dest_root / _safe_segment(label, "grades")
        return ExportPlan(
            generated=[
                GeneratedFile(g_dir / "grades.json", json.dumps(items, ensure_ascii=False, indent=2, sort_keys=True) + "\n"),
                GeneratedFile(g_dir / "grades.md", _grades_to_md(title, items, base_url=client.base_url)),
            ]
        )

    return VfsNode(
        id=f"c:{course_id}:grades",
        label=label,
        kind="dir",
        is_dir=True,
        badge="GRADES",
        rel_path="grades",
        children_loader=_load,
        export_collector=_export,
        on_clear=cache.clear,
        meta={"web_url": _site_url(client, f"grade/report/user/index.php?id={course_id}")},
    )


def build_grades_overview_root(
    client: MoodleClient,
    *,
    include_hidden: bool = True,
    include_categories: bool = False,
    label: str = "grades",
) -> VfsNode:
    """Build a VFS root showing grade overview across all courses."""

    def _load() -> list[VfsNode]:
        overview = get_overview_grades(client)
        try:
            raw_courses = get_enrolled_courses(client, include_test_zone=True, strip_images=True)
            names = {c.id: c.display_title for c in (parse_course(r) for r in raw_courses) if c.display_title}
        except E3Error:
            names = {}
        nodes: list[VfsNode] = []
        for entry in overview:
            cid = entry.get("courseid")
            if cid is None:
                continue
            cid_int = int(cid)
            cname = names.get(cid_int) or str(cid_int)
            grade = str(entry.get("grade_decoded") or entry.get("grade") or "-")
            node = build_course_grades_root(
                client,
                cid_int,
                course_name=cname,
                include_hidden=include_hidden,
                include_categories=include_categories,
                label=cname,
            )
            node.kind = "grade_course"
            node.badge = grade
            node.rel_path = _safe_segment(cname, f"course_{cid_int}")
            nodes.append(node)
        return nodes

    return VfsNode(
        id="grades:overview",
        label=label,
        kind="dir",
        is_dir=True,
        badge="GRADES",
        rel_path="grades",
        children_loader=_load,
        preload_request=("gradereport_overview_get_course_grades", {}),
        meta={"web_url": _site_url(client, "grade/report/overview/index.php")},
    )


def build_mail_root(
    client: MoodleClient,
    *,
    folder: str = "inbox",
    limit: int = 50,
    plugin: str | None = None,
    label: str = "mail",
) -> VfsNode:
    """Build a read-safe VFS root for the internal mail index (never opens messages)."""
    cache = _ClosureCache()

    def _fetch() -> dict[str, Any]:
        return cache.get_or_load("data", lambda: list_mail(client, folder=folder, limit=limit, plugin=plugin))

    def _serializable(data: dict[str, Any]) -> dict[str, Any]:
        return {
            **data,
            "messages": [m.to_dict() if hasattr(m, "to_dict") else m for m in data.get("messages", [])],
        }

    def _load() -> list[VfsNode]:
        data = _fetch()
        messages = data.get("messages") or []
        stem = _safe_segment(folder, "inbox")
        nodes: list[VfsNode] = []
        for idx, m in enumerate(messages):
            msg_dict: dict[str, Any] = m.to_dict() if hasattr(m, "to_dict") else dict(m)
            subject = str(msg_dict.get("subject") or "-")
            sender_obj = msg_dict.get("sender")
            sender = str(sender_obj.get("fullname") if isinstance(sender_obj, Mapping) else (sender_obj or "-")) or "-"
            course_obj = msg_dict.get("course")
            course_name = str(course_obj.get("shortname") if isinstance(course_obj, Mapping) else (course_obj or "-")) or "-"
            unread = bool(msg_dict.get("unread"))
            ts = int(msg_dict.get("time") or 0) or None
            att_count = int(msg_dict.get("attachments") or 0)

            def _preview(_sub: str = subject, _snd: str = sender, _cn: str = course_name, _u: bool = unread, _t: int | None = ts, _a: int = att_count) -> str:
                lines = [
                    f"# {_sub}",
                    "",
                    f"- From: {_snd}",
                    f"- Course: {_cn}",
                    f"- Time: {_fmt_ts(_t)}",
                    f"- Status: {'unread' if _u else 'read'}",
                    f"- Attachments: {_a}",
                    "",
                    "_Note: Message bodies are not opened to preserve read state._",
                ]
                return "\n".join(lines)

            def _mail_export(dest_root: Path, _rec: dict[str, Any] = msg_dict, _stem: str = stem) -> ExportPlan:
                single = [_rec]
                return ExportPlan(
                    generated=[
                        GeneratedFile(dest_root / f"{_stem}.json", json.dumps(single, ensure_ascii=False, indent=2, sort_keys=True) + "\n"),
                        GeneratedFile(dest_root / f"{_stem}.md", _mail_to_md(label, single)),
                    ]
                )

            msg_id_raw = msg_dict.get("id")
            msg_id: int | None = None
            if msg_id_raw is not None:
                try:
                    msg_id = int(msg_id_raw)
                except (TypeError, ValueError):
                    msg_id = None
            msg_meta: dict[str, Any] = {
                "batch_export": _make_batch_export_meta(
                    kind="mail",
                    group_id=f"mail:{folder}",
                    title=label,
                    stem=stem,
                    record=msg_dict,
                    to_md=lambda recs: _mail_to_md(label, recs),
                )
            }
            msg_web_url = _safe_mail_web_url(client.base_url, msg_id, plugin=plugin)
            if msg_web_url:
                msg_meta["web_url"] = msg_web_url
            nodes.append(
                VfsNode(
                    id=f"mail:{folder}:{idx}",
                    label=subject,
                    kind="mail",
                    is_dir=False,
                    badge="UNREAD" if unread else "READ",
                    timestamp=ts,
                    downloadable=True,
                    preview_loader=_preview,
                    export_collector=_mail_export,
                    meta=msg_meta,
                )
            )
        return nodes

    def _export(dest_root: Path) -> ExportPlan:
        data = _serializable(_fetch())
        stem = _safe_segment(folder, "inbox")
        messages = [m if isinstance(m, Mapping) else {} for m in data.get("messages", [])]
        return ExportPlan(
            generated=[
                GeneratedFile(
                    dest_root / f"{stem}.json",
                    json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                ),
                GeneratedFile(
                    dest_root / f"{stem}.md",
                    _mail_to_md(label, messages),
                ),
            ]
        )

    mail_root_url = _safe_mail_web_url(client.base_url, plugin=plugin)
    return VfsNode(
        id=f"mail:{folder}",
        label=label,
        kind="dir",
        is_dir=True,
        badge="MAIL",
        rel_path="mail",
        children_loader=_load,
        export_collector=_export,
        on_clear=cache.clear,
        meta={"web_url": mail_root_url} if mail_root_url else {},
    )


def build_calendar_root(
    client: MoodleClient,
    *,
    upcoming: bool = False,
    limit: int = 50,
    label: str = "calendar",
) -> VfsNode:
    """Build a VFS root for actionable or upcoming calendar events."""
    cache = _ClosureCache()

    def _fetch() -> list[dict[str, Any]]:
        return cache.get_or_load(
            "events",
            lambda: (
                get_upcoming_events(client, strip_course_images=True)
                if upcoming
                else get_action_events(client, limit=limit)
            ),
        )

    def _load() -> list[VfsNode]:
        events = _fetch()
        nodes: list[VfsNode] = []
        for idx, ev in enumerate(events):
            title = str(ev.get("normalized_name") or ev.get("name") or f"event_{idx}")
            course = ev.get("course") or {}
            cname = str(course.get("shortname") or course.get("fullname") or "-")
            ts = int(ev.get("timesort") or ev.get("timestart") or 0) or None
            kind = str(ev.get("reminder_kind") or ev.get("eventtype") or "-")

            def _preview(_ev: dict[str, Any] = ev, _t: str = title, _c: str = cname, _ts: int | None = ts, _k: str = kind) -> str:
                lines = [
                    f"# {_t}",
                    "",
                    f"- Kind: `{_k}`",
                    f"- Course: {_c}",
                    f"- Due / Start: {_fmt_ts(_ts)}",
                ]
                if _ev.get("url"):
                    lines.append(f"- URL: {_md_autolink(str(_ev['url']))}")
                if _ev.get("description"):
                    lines.extend(["", html_to_markdown(str(_ev["description"]), base_url=client.base_url)])
                return "\n".join(lines)

            def _cal_export(dest_root: Path, _ev: dict[str, Any] = ev) -> ExportPlan:
                single = [_ev]
                return ExportPlan(
                    generated=[
                        GeneratedFile(dest_root / "calendar.json", json.dumps(single, ensure_ascii=False, indent=2, sort_keys=True) + "\n"),
                        GeneratedFile(dest_root / "calendar.md", _calendar_to_md(label, single, base_url=client.base_url)),
                    ]
                )

            cal_meta: dict[str, Any] = {
                "web_url": (
                    _http_url_or_none(ev.get("url"))
                    or _site_url(client, "calendar/view.php?view=upcoming")
                ),
                "batch_export": _make_batch_export_meta(
                    kind="calendar",
                    group_id="calendar",
                    title=label,
                    stem="calendar",
                    record=ev,
                    to_md=lambda recs: _calendar_to_md(label, recs, base_url=client.base_url),
                ),
            }
            if cname != "-":
                cal_meta["prefix"] = cname
            nodes.append(
                VfsNode(
                    id=f"cal:{idx}",
                    label=title,
                    kind="event",
                    is_dir=False,
                    badge=kind.upper(),
                    timestamp=ts,
                    downloadable=True,
                    preview_loader=_preview,
                    export_collector=_cal_export,
                    meta=cal_meta,
                )
            )
        return nodes

    def _export(dest_root: Path) -> ExportPlan:
        events = _fetch()
        return ExportPlan(
            generated=[
                GeneratedFile(
                    dest_root / "calendar.json",
                    json.dumps(events, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                ),
                GeneratedFile(
                    dest_root / "calendar.md",
                    _calendar_to_md(label, events, base_url=client.base_url),
                ),
            ]
        )

    return VfsNode(
        id="calendar",
        label=label,
        kind="dir",
        is_dir=True,
        badge="CAL",
        rel_path="calendar",
        children_loader=_load,
        export_collector=_export,
        on_clear=cache.clear,
        meta={"web_url": _site_url(client, "calendar/view.php?view=upcoming")},
    )


def build_roster_root(client: MoodleClient, course_id: int, *, label: str = "roster") -> VfsNode:
    """Build a VFS root for a course's enrolled roster (teacher/TA)."""
    cache = _ClosureCache()

    def _fetch() -> list[dict[str, Any]]:
        return cache.get_or_load("roster", lambda: get_enrolled_roster(client, course_id))

    def _load() -> list[VfsNode]:
        roster = _fetch()
        nodes: list[VfsNode] = []
        for idx, person in enumerate(roster):
            name = str(person.get("display_name") or person.get("fullname") or f"user_{idx}")
            sid = str(person.get("student_id") or "")
            roles = ", ".join(str(r) for r in (person.get("roles") or [])) or "-"
            display = f"{sid} {name}".strip() if sid else name
            def _roster_preview(p: dict[str, Any] = person, r: str = roles) -> str:
                return (
                    f"# {p.get('display_name') or p.get('fullname') or '-'}\n\n"
                    f"- Student ID: {p.get('student_id') or '-'}\n"
                    f"- Roles: {r}\n"
                    f"- Email: {p.get('email') or '-'}\n"
                )

            def _roster_export(dest_root: Path, _p: dict[str, Any] = person) -> ExportPlan:
                single = [_p]
                return ExportPlan(
                    generated=[
                        GeneratedFile(dest_root / "roster.json", json.dumps(single, ensure_ascii=False, indent=2, sort_keys=True) + "\n"),
                        GeneratedFile(dest_root / "roster.md", _roster_to_md(label, single)),
                    ]
                )

            nodes.append(
                VfsNode(
                    id=f"c:{course_id}:roster:{idx}",
                    label=display,
                    kind="roster",
                    is_dir=False,
                    badge=roles,
                    downloadable=True,
                    preview_loader=_roster_preview,
                    export_collector=_roster_export,
                    meta={
                        "web_url": _site_url(client, f"user/index.php?id={course_id}"),
                        "batch_export": _make_batch_export_meta(
                            kind="roster",
                            group_id=f"c:{course_id}:roster",
                            title=label,
                            stem="roster",
                            record=person,
                            to_md=lambda recs: _roster_to_md(label, recs),
                        ),
                    },
                )
            )
        return nodes

    def _export(dest_root: Path) -> ExportPlan:
        roster = _fetch()
        return ExportPlan(
            generated=[
                GeneratedFile(
                    dest_root / "roster.json",
                    json.dumps(roster, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                ),
                GeneratedFile(
                    dest_root / "roster.md",
                    _roster_to_md(label, roster),
                ),
            ]
        )

    return VfsNode(
        id=f"c:{course_id}:roster",
        label=label,
        kind="dir",
        is_dir=True,
        badge="ROSTER",
        rel_path="roster",
        children_loader=_load,
        export_collector=_export,
        preload_requests=(
            ("core_enrol_get_enrolled_users", {"courseid": int(course_id)}),
            (
                "core_grades_get_gradable_users",
                {"courseid": int(course_id), "groupid": 0, "onlyactive": False},
            ),
        ),
        on_clear=cache.clear,
        meta={"web_url": _site_url(client, f"user/index.php?id={course_id}")},
    )


def build_teaching_submissions_root(
    client: MoodleClient,
    course_id: int,
    assign_id: int,
    *,
    cmid: int | None = None,
    fetch_statuses: bool = True,
    label: str = "submissions",
) -> VfsNode:
    """Build a VFS root for a teacher/TA assignment submission bundle."""
    cache = _ClosureCache()
    grading_web_url = (
        _site_url(client, f"mod/assign/view.php?id={int(cmid)}&action=grading")
        if cmid
        else None
    )

    def _fetch() -> dict[str, Any]:
        return cache.get_or_load(
            "bundle",
            lambda: get_assignment_teaching_bundle(
                client, course_id, assign_id, fetch_statuses=fetch_statuses
            ),
        )

    def _participant_export(participant: dict[str, Any], dest_root: Path) -> ExportPlan:
        student_dir = dest_root / _safe_segment(folder_name(participant))
        tasks: list[DownloadTask] = []
        lines = [f"# {participant.get('fullname') or participant.get('id')}", ""]
        for field_name, heading in (("online_text", "Online Text"), ("feedback_comment", "Feedback")):
            if participant.get(field_name):
                lines.extend([
                    f"## {heading}",
                    "",
                    _embedded_assets_md(
                        str(participant[field_name]),
                        base_url=client.base_url,
                        assets_dir=student_dir / "assets",
                        md_dir=student_dir,
                        tasks=tasks,
                        used_names=set(),
                    ),
                    "",
                ])
        for field_name, folder in (("submitted_files", "files"), ("feedback_files", "feedback")):
            used: set[str] = set()
            for entry in participant.get(field_name) or []:
                url = str(entry.get("fileurl") or entry.get("url") or "")
                if not url:
                    continue
                name = str(entry.get("filename") or _url_basename(url))
                unique = deduplicate_filename(sanitize_filename(name), used)
                tasks.append(
                    DownloadTask(
                        url=url,
                        dest_path=student_dir / folder / unique,
                        expected_size=entry.get("filesize") or None,
                        modified_time=entry.get("timemodified") or None,
                    )
                )
                lines.append(f"- [{name}]({folder}/{unique})")
        return ExportPlan(
            downloads=tasks,
            generated=[GeneratedFile(student_dir / "submission.md", "\n".join(lines).rstrip() + "\n")],
        )

    def _load() -> list[VfsNode]:
        bundle = _fetch()
        nodes: list[VfsNode] = []
        for idx, p in enumerate(bundle.get("participants") or []):
            sid = str(p.get("student_id") or "")
            name = str(p.get("display_name") or p.get("fullname") or f"student_{idx}")
            display = f"{sid} {name}".strip() if sid else name
            status = "SUBMITTED" if p.get("submitted") else "MISSING"

            def _preview(_p: dict[str, Any] = p, _d: str = display) -> str:
                grade_val = _p.get("grade")
                if isinstance(grade_val, dict):
                    gstr = str(grade_val.get("grade") or "-") if grade_val.get("is_graded") else "-"
                else:
                    gstr = str(grade_val) if grade_val is not None else "-"
                is_graded = bool(_p.get("is_graded") if "is_graded" in _p else _p.get("graded"))
                lines = [
                    f"# {_d}",
                    "",
                    f"- Submitted: {'yes' if _p.get('submitted') else 'no'}",
                    f"- Graded: {'yes' if is_graded else 'no'}",
                    f"- Grade: {gstr}",
                ]
                for field_name, heading in (("online_text", "Online Text"), ("feedback_comment", "Feedback")):
                    if _p.get(field_name):
                        lines.extend(["", f"## {heading}", "", html_to_markdown(str(_p[field_name]), base_url=client.base_url)])
                for field_name, heading in (("submitted_files", "Submitted Files"), ("feedback_files", "Feedback Files")):
                    files = _p.get(field_name) or []
                    if files:
                        lines.extend(["", f"## {heading}", ""])
                        for f in files:
                            lines.append(f"- {f.get('filename') or '-'} ({_fmt_size(f.get('filesize'))})")
                if not fetch_statuses:
                    lines.extend(["", "_Note: Submission files, online text, and feedback were not fetched._"])
                return "\n".join(lines)

            def _sub_export(dest_root: Path, _p: dict[str, Any] = p) -> ExportPlan:
                return _participant_export(_p, dest_root)

            file_entries: list[tuple[str, str, dict[str, Any]]] = []
            for field_name, folder, tag in (
                ("submitted_files", "files", "SUBMIT"),
                ("feedback_files", "feedback", "FEEDBACK"),
            ):
                for entry in p.get(field_name) or []:
                    if isinstance(entry, dict) and (entry.get("fileurl") or entry.get("url")):
                        file_entries.append((folder, tag, entry))

            def _sub_children(
                _entries: list[tuple[str, str, dict[str, Any]]] = file_entries,
                _idx: int = idx,
            ) -> list[VfsNode]:
                out: list[VfsNode] = []
                used_by_folder: dict[str, set[str]] = {}
                for fidx, (folder, tag, f) in enumerate(_entries):
                    furl = str(f.get("fileurl") or f.get("url") or "").strip()
                    fname = str(f.get("filename") or _url_basename(furl))
                    used = used_by_folder.setdefault(folder, set())
                    unique = deduplicate_filename(sanitize_filename(fname), used)
                    fsize = int(f.get("filesize") or 0) or None
                    fts = int(f.get("timemodified") or 0) or None

                    def _dl_one(
                        dest_root: Path,
                        _url: str = furl,
                        _folder: str = folder,
                        _unique: str = unique,
                        _size: int | None = fsize,
                        _ts: int | None = fts,
                    ) -> ExportPlan:
                        return ExportPlan(
                            downloads=[
                                DownloadTask(
                                    url=_url,
                                    dest_path=dest_root / _folder / _unique,
                                    expected_size=_size,
                                    modified_time=_ts,
                                )
                            ]
                        )

                    def _file_preview(
                        _n: str = fname,
                        _t: str = tag,
                        _s: int | None = fsize,
                        _fd: str = folder,
                    ) -> str:
                        return (
                            f"# {_n}\n\n- Category: `{_t}` (`{_fd}/`)\n"
                            f"- Size: {_fmt_size(_s)}\n\nPress `d` to download."
                        )

                    out.append(
                        VfsNode(
                            id=f"c:{course_id}:a:{assign_id}:sub:{_idx}:{folder}:{fidx}:{unique}",
                            label=fname,
                            kind="file",
                            is_dir=False,
                            badge=tag,
                            size=fsize,
                            timestamp=fts,
                            rel_path=f"{folder}/{unique}",
                            preview_loader=_file_preview,
                            export_collector=_dl_one,
                            meta={
                                "remote_file": {
                                    "url": furl,
                                    "filename": fname,
                                    "size": fsize,
                                    "mimetype": str(f.get("mimetype") or ""),
                                }
                            },
                        )
                    )
                return out

            nodes.append(
                VfsNode(
                    id=f"c:{course_id}:a:{assign_id}:sub:{idx}",
                    label=display,
                    kind="submission",
                    is_dir=bool(file_entries),
                    badge=status,
                    rel_path=_safe_segment(folder_name(p)),
                    children_loader=_sub_children if file_entries else None,
                    preview_loader=_preview,
                    export_collector=_sub_export,
                    meta={"web_url": grading_web_url} if grading_web_url else {},
                )
            )
        return nodes

    def _export(dest_root: Path) -> ExportPlan:
        bundle = _fetch()
        plan = ExportPlan(
            generated=[
                GeneratedFile(
                    dest_root / "teaching" / "bundle.json",
                    json.dumps(bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                )
            ]
        )
        sub_dir = dest_root / "teaching" / "submissions"
        for p in bundle.get("participants") or []:
            if (
                p.get("submitted")
                or p.get("submitted_files")
                or p.get("online_text")
                or p.get("feedback_files")
                or p.get("feedback_comment")
            ):
                plan.merge(_participant_export(p, sub_dir))
        return plan

    return VfsNode(
        id=f"c:{course_id}:a:{assign_id}:teaching",
        label=label,
        kind="dir",
        is_dir=True,
        badge="TEACHING",
        rel_path="teaching",
        auto_preview_children=not fetch_statuses,
        children_loader=_load,
        export_collector=_export,
        on_clear=cache.clear,
        meta={"web_url": grading_web_url} if grading_web_url else {},
    )


def build_course_root(
    client: MoodleClient,
    course: ParsedCourse,
    *,
    overview_include: Sequence[str] | None = None,
) -> VfsNode:
    """Build a VFS root for a single course with overview and all archiveable domains."""
    from e3_sdk._cli_overview import build_course_overview_root

    archive_rel = build_archive_path(course)
    state = _ClosureCache()
    overview_node = build_course_overview_root(
        client,
        course,
        include_types=overview_include,
    )

    def _roles() -> list[str]:
        def _fetch_roles() -> list[str]:
            try:
                return get_user_course_roles(client, course.id)
            except E3Error:
                return []

        return state.get_or_load("roles", _fetch_roles)

    def _course_meta() -> dict[str, Any]:
        return {
            "id": course.id,
            "shortname": course.shortname,
            "fullname": course.fullname,
            "term": course.term,
            "code": course.code,
            "title_zh": course.title_zh,
            "title_en": course.title_en,
            "category": course.category,
            "is_ict": course.is_ict,
            "roles": _roles(),
        }

    def _course_meta_md() -> str:
        meta = _course_meta()
        heading = str(meta.get("title_zh") or meta.get("title_en") or meta.get("fullname") or course.display_title)
        roles_list = meta.get("roles") or []
        lines = [f"# {heading}", ""]
        if meta.get("title_en") and meta.get("title_en") != heading:
            lines.extend([f"*{meta['title_en']}*", ""])
        lines.extend(
            [
                f"- **Course ID**: `{meta.get('id')}`",
                f"- **Term**: {meta.get('term') or '-'}",
                f"- **Code**: `{meta.get('code') or '-'}`",
                f"- **Shortname**: {meta.get('shortname') or '-'}",
                f"- **Fullname**: {meta.get('fullname') or '-'}",
                f"- **Category**: {meta.get('category') or '-'}",
                f"- **ICT**: {'yes' if meta.get('is_ict') else 'no'}",
                f"- **Roles**: {', '.join(f'`{r}`' for r in roles_list) if roles_list else '-'}",
                "",
                "_Press `m` for raw JSON, `d` to export `course.json`._",
            ]
        )
        return "\n".join(lines) + "\n"

    def _load() -> list[VfsNode]:
        is_staff = is_teacher_role(_roles())
        nodes = [
            overview_node,
            build_materials_root(client, course.id, label="materials"),
            build_announcements_root(client, course_id=course.id, include_qa=True, label="announcements"),
            build_assignments_root(client, course.id, include_status=True, is_staff=is_staff, label="assignments"),
            build_quizzes_root(client, course.id, label="quizzes"),
            build_course_grades_root(client, course.id, course_name=course.display_title, label="grades"),
        ]
        if is_staff:
            nodes.append(build_roster_root(client, course.id, label="roster"))
        nodes.append(
            VfsNode(
                id=f"c:{course.id}:meta",
                label="course.json",
                kind="meta",
                is_dir=False,
                badge="META",
                rel_path="course.json",
                preview_loader=lambda: json.dumps(_course_meta(), ensure_ascii=False, indent=2),
                export_collector=lambda dest_root: ExportPlan(
                    generated=[
                        GeneratedFile(
                            dest_root / "course.json",
                            json.dumps(_course_meta(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                        )
                    ]
                ),
                meta={"formatted_preview": _course_meta_md},
            )
        )
        return nodes

    header_parts = [f"**{course.display_title}**"]
    if course.term:
        header_parts.append(course.term)
    if course.code:
        header_parts.append(f"`{course.code}`")

    return VfsNode(
        id=f"course:{course.id}",
        label=course.display_title,
        kind="course",
        is_dir=True,
        badge=course.term or "COURSE",
        rel_path=archive_rel,
        children_loader=_load,
        preview_loader=None,
        preview_delegate=overview_node,
        on_clear=state.clear,
        meta={
            "dir_preview_header": " · ".join(header_parts),
            "overview_sections": True,
            "web_url": _site_url(client, f"course/view.php?id={course.id}"),
        },
    )


def build_teaching_assignments_root(
    client: MoodleClient,
    course_id: int,
    *,
    fetch_statuses: bool = True,
    label: str = "submissions",
) -> VfsNode:
    """Build a VFS root listing assignments to browse their teaching submission bundles."""

    def _load() -> list[VfsNode]:
        assignments = get_course_assignments(client, course_id, include_status=False)
        nodes: list[VfsNode] = []
        for assign in assignments:
            aid = int(assign.get("id") or 0)
            cmid_val = int(assign.get("cmid") or 0) or None
            name = str(assign.get("name") or f"assignment_{aid}").strip()
            node = build_teaching_submissions_root(
                client,
                course_id,
                aid,
                cmid=cmid_val,
                fetch_statuses=fetch_statuses,
                label=name,
            )
            node.badge = "ASSIGN"
            node.rel_path = _safe_segment(f"{aid}_{name}", f"assign_{aid}")
            nodes.append(node)
        return nodes

    return VfsNode(
        id=f"teaching:{course_id}:assignments",
        label=label,
        kind="dir",
        is_dir=True,
        badge="TEACHING",
        rel_path="submissions",
        children_loader=_load,
    )


def build_domain_courses_root(
    client: MoodleClient,
    *,
    domain: str,
    include_test_zone: bool = False,
    teaching_only: bool = False,
    include_status: bool = True,
    fetch_statuses: bool = False,
    overview_include: Sequence[str] | None = None,
    label: str | None = None,
) -> VfsNode:
    """Build a course picker VFS root whose entries open directly into *domain*."""
    root_label = label or domain

    def _build_child(course: ParsedCourse) -> VfsNode:
        if domain == "materials":
            node = build_materials_root(client, course.id, label=course.display_title)
        elif domain == "assignments":
            node = build_assignments_root(
                client, course.id, include_status=include_status, label=course.display_title
            )
        elif domain == "quizzes":
            node = build_quizzes_root(client, course.id, label=course.display_title)
        elif domain == "roster":
            node = build_roster_root(client, course.id, label=course.display_title)
        elif domain == "submissions":
            node = build_teaching_assignments_root(
                client, course.id, fetch_statuses=fetch_statuses, label=course.display_title
            )
        else:
            node = build_course_root(client, course, overview_include=overview_include)
        node.kind = "course"
        node.badge = course.term or domain.upper()
        node.rel_path = build_archive_path(course)
        return node

    def _load() -> list[VfsNode]:
        raw = get_enrolled_courses(client, include_test_zone=include_test_zone, strip_images=True)
        parsed = [parse_course(c) for c in raw]
        if teaching_only and parsed:
            access = get_teaching_courses(client, [c.id for c in parsed])
            parsed = [
                c
                for c in parsed
                if (flags := access.get(c.id) or {})
                and (flags.get("can_manage") or flags.get("is_teacher") or any(flags.values()))
            ]
        return [_build_child(c) for c in parsed]

    return VfsNode(
        id=f"domain_courses:{domain}",
        label=root_label,
        kind="dir",
        is_dir=True,
        badge=domain.upper(),
        rel_path=domain,
        children_loader=_load,
    )


def build_courses_root(
    client: MoodleClient,
    *,
    include_test_zone: bool = False,
    overview_include: Sequence[str] | None = None,
    label: str = "courses",
) -> VfsNode:
    """Build a VFS root listing enrolled courses."""

    def _load() -> list[VfsNode]:
        raw = get_enrolled_courses(client, include_test_zone=include_test_zone, strip_images=True)
        return [
            build_course_root(client, parse_course(c), overview_include=overview_include)
            for c in raw
        ]

    return VfsNode(
        id="courses",
        label=label,
        kind="dir",
        is_dir=True,
        badge="COURSES",
        rel_path="courses",
        children_loader=_load,
    )


def build_teaching_courses_root(
    client: MoodleClient,
    *,
    include_test_zone: bool = False,
    overview_include: Sequence[str] | None = None,
    label: str = "teaching",
) -> VfsNode:
    """Build a VFS root listing courses where the user has teaching permissions."""

    def _load() -> list[VfsNode]:
        raw = get_enrolled_courses(client, include_test_zone=include_test_zone, strip_images=True)
        parsed = [parse_course(c) for c in raw]
        access = get_teaching_courses(client, [c.id for c in parsed]) if parsed else {}
        out: list[VfsNode] = []
        for c in parsed:
            flags = access.get(c.id) or {}
            if flags.get("can_manage") or flags.get("is_teacher") or any(flags.values()):
                out.append(build_course_root(client, c, overview_include=overview_include))
        return out

    return VfsNode(
        id="teaching:courses",
        label=label,
        kind="dir",
        is_dir=True,
        badge="TEACHING",
        rel_path="teaching",
        children_loader=_load,
    )


def build_workspace_root(
    client: MoodleClient,
    *,
    include_test_zone: bool = False,
    overview_include: Sequence[str] | None = None,
    overview_terms: int = 1,
) -> VfsNode:
    """Build the top-level virtual filesystem root spanning everything `archive` crawls."""
    from e3_sdk._cli_overview import build_global_overview_root

    children = [
        build_global_overview_root(
            client,
            include_test_zone=include_test_zone,
            include_types=overview_include,
            max_terms=overview_terms,
            label="overview",
        ),
        build_courses_root(
            client,
            include_test_zone=include_test_zone,
            overview_include=overview_include,
            label="courses",
        ),
        build_announcements_root(client, course_id=None, label="announcements"),
        build_grades_overview_root(client, label="grades"),
        build_site_news_root(client, label="site_news"),
        build_mail_root(client, label="mail"),
        build_calendar_root(client, label="calendar"),
    ]
    return VfsNode(
        id="root",
        label="e3",
        kind="dir",
        is_dir=True,
        badge="ROOT",
        rel_path="",
        children_loader=lambda: list(children),
        meta={"web_url": _site_url(client, "my/")},
        preview_loader=lambda: (
            "# E3 Interactive Browser\n\n"
            "Navigate the full read-only E3 virtual filesystem:\n\n"
            "- `overview/`: chronological timeline across recent active terms (Enter or `r` to load)\n"
            "- `courses/`: materials, announcements, assignments, quizzes, grades, roster\n"
            "- `announcements/`: recent announcements across all courses\n"
            "- `grades/`: grade overview across all courses\n"
            "- `site_news/`: site-wide announcements\n"
            "- `mail/`: read-safe internal mail index\n"
            "- `calendar/`: actionable calendar events\n"
        ),
    )
