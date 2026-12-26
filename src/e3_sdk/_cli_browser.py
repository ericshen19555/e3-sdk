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

"""Superfile-inspired dual-pane interactive CLI browser for E3 virtual filesystems."""

from __future__ import annotations

import os
import queue
import select
import shutil
import signal
import sys
import termios
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from e3_sdk._cli_prompt import is_subsequence
from e3_sdk._cli_ui import HAS_RICH, render_message
from e3_sdk._cli_vfs import (
    ExportResult,
    VfsNode,
    collect_export_plan,
    execute_export_plan,
)
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error

if HAS_RICH:
    from rich.cells import cell_len, set_cell_size
    from rich.console import Console, Group
    from rich.layout import Layout
    from rich.live import Live
    from rich.markdown import Heading, Markdown
    from rich.panel import Panel
    from rich.progress import (
        BarColumn,
        DownloadColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
        TransferSpeedColumn,
    )
    from rich.segment import Segment
    from rich.table import Table
    from rich.text import Text

    class _CompactHeading(Heading):
        """Left-aligned compact Markdown heading that avoids oversized H1 boxes."""

        LEVEL_ALIGN = {f"h{i}": "left" for i in range(1, 7)}
        _STYLES: dict[str, str] = {
            "h1": "bold cyan underline",
            "h2": "bold cyan",
            "h3": "bold",
            "h4": "bold dim",
            "h5": "dim",
            "h6": "dim italic",
        }

        def __rich_console__(self, console: Console, options: Any) -> Any:
            text = self.text.copy()
            text.justify = "left"
            text.stylize(self._STYLES.get(self.tag, "bold"))
            yield text

    class _PreviewMarkdown(Markdown):
        """Markdown renderable using compact headings for narrow preview panes."""

        elements = {**Markdown.elements, "heading_open": _CompactHeading}

    class _SegmentLines:
        """Rich renderable yielding pre-rendered, width-clamped segment lines."""

        def __init__(self, lines: Sequence[list[Segment]]) -> None:
            self._lines = lines

        def __rich_console__(self, console: Console, options: Any) -> Any:
            nl = Segment.line()
            for idx, line in enumerate(self._lines):
                if idx:
                    yield nl
                yield from line

_TAIPEI_TZ = timezone(timedelta(hours=8))
_DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads"
_SPINNER_FRAMES: tuple[str, ...] = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_PREVIEW_CACHE_MAX = 32


class _AsyncVfsLoader:
    """Non-blocking background loader for VFS directory listings, previews, and preloads.

    Directory listings run FIFO on one daemon thread. Previews use a
    latest-wins debounced slot on a second daemon thread so rapidly scrolling
    past items skips intermediate network requests. Windowed batch preloads use
    a third single-slot latest-wins worker with a longer pause debounce so
    continuous scrolling never builds a request queue.
    """

    def __init__(
        self,
        *,
        client: Any = None,
        preview_debounce: float = 0.08,
        preload_debounce: float = 0.25,
    ) -> None:
        self._client = client
        self._preview_debounce = max(0.0, float(preview_debounce))
        self._preload_debounce = max(0.0, float(preload_debounce))
        self._lock = threading.Lock()
        self._dirty = threading.Event()
        self._stopped = False

        self._dir_queue: queue.Queue[tuple[VfsNode, int, bool] | None] = queue.Queue()
        self._dir_versions: dict[str, int] = {}
        self._dir_results: dict[str, list[VfsNode]] = {}
        self._dir_errors: dict[str, str] = {}
        self._dir_inflight: set[str] = set()

        self._prev_cond = threading.Condition(self._lock)
        self._prev_versions: dict[str, int] = {}
        self._prev_results: dict[str, str] = {}
        self._prev_errors: dict[str, str] = {}
        self._prev_inflight: set[str] = set()
        self._desired_preview: tuple[VfsNode, int, bool, float] | None = None

        self._preload_cond = threading.Condition(self._lock)
        self._desired_preload: tuple[list[tuple[str, dict[str, Any]]], float] | None = None

        self._dir_thread = threading.Thread(
            target=self._dir_worker, name="e3-vfs-dir", daemon=True
        )
        self._prev_thread = threading.Thread(
            target=self._preview_worker, name="e3-vfs-preview", daemon=True
        )
        self._preload_thread = threading.Thread(
            target=self._preload_worker, name="e3-vfs-preload", daemon=True
        )
        self._dir_thread.start()
        self._prev_thread.start()
        self._preload_thread.start()

    def _run_with_refresh(self, refresh: bool, fn: Callable[[], Any]) -> Any:
        if refresh and self._client is not None and hasattr(self._client, "bypass_cache"):
            with self._client.bypass_cache():
                return fn()
        return fn()

    def _dir_worker(self) -> None:
        while True:
            item = self._dir_queue.get()
            if item is None:
                return
            node, version, refresh = item
            try:
                entries = self._run_with_refresh(
                    refresh, lambda: node.load_children(refresh=refresh)
                )
                err: str | None = None
            except E3Error as exc:
                entries = []
                err = str(exc)
            except Exception as exc:  # pragma: no cover - defensive guard
                entries = []
                err = str(exc)
            with self._lock:
                if self._dir_versions.get(node.id, 0) == version:
                    self._dir_inflight.discard(node.id)
                    if err is not None:
                        self._dir_errors[node.id] = err
                        self._dir_results.pop(node.id, None)
                    else:
                        self._dir_results[node.id] = entries
                        self._dir_errors.pop(node.id, None)
                    self._dirty.set()
                self._preload_cond.notify()

    def _preview_worker(self) -> None:
        while True:
            with self._prev_cond:
                while not self._stopped and self._desired_preview is None:
                    self._prev_cond.wait()
                if self._stopped:
                    return
                node, version, refresh, requested_at = self._desired_preview  # type: ignore[misc]
                wait = self._preview_debounce - (time.monotonic() - requested_at)
                if wait > 0:
                    self._prev_cond.wait(timeout=wait)
                    continue
                self._desired_preview = None
                if self._prev_versions.get(node.id, 0) != version:
                    continue
                self._prev_inflight.add(node.id)
            try:
                text = self._run_with_refresh(
                    refresh, lambda: node.load_preview(refresh=refresh)
                )
                err: str | None = None
            except E3Error as exc:
                text = ""
                err = f"Preview unavailable: {exc}"
            except Exception as exc:  # pragma: no cover - defensive guard
                text = ""
                err = f"Preview unavailable: {exc}"
            with self._lock:
                if self._prev_versions.get(node.id, 0) == version:
                    self._prev_inflight.discard(node.id)
                    if err is not None:
                        self._prev_errors[node.id] = err
                        self._prev_results.pop(node.id, None)
                    else:
                        self._prev_results[node.id] = text
                        self._prev_errors.pop(node.id, None)
                    self._dirty.set()
                self._preload_cond.notify()

    def _preload_worker(self) -> None:
        while True:
            with self._preload_cond:
                while not self._stopped and self._desired_preload is None:
                    self._preload_cond.wait()
                if self._stopped:
                    return
                if self._dir_inflight or self._prev_inflight or self._desired_preview is not None:
                    self._preload_cond.wait(timeout=0.05)
                    continue
                reqs, requested_at = self._desired_preload  # type: ignore[misc]
                wait = self._preload_debounce - (time.monotonic() - requested_at)
                if wait > 0:
                    self._preload_cond.wait(timeout=wait)
                    continue
                self._desired_preload = None
            if not reqs or self._client is None or not hasattr(self._client, "call_many_safe"):
                continue
            try:
                self._client.call_many_safe(reqs)
            except Exception:
                pass

    def schedule_preload(self, requests: Sequence[tuple[str, dict[str, Any]]]) -> None:
        if not requests or self._client is None or not hasattr(self._client, "call_many_safe"):
            return
        deduped: list[tuple[str, dict[str, Any]]] = []
        seen: set[tuple[str, str]] = set()
        for fn, params in requests:
            key = (fn, repr(sorted((params or {}).items())))
            if key in seen:
                continue
            seen.add(key)
            deduped.append((fn, dict(params) if params else {}))
            if len(deduped) >= 12:
                break
        if not deduped:
            return
        with self._preload_cond:
            self._desired_preload = (deduped, time.monotonic())
            self._preload_cond.notify()

    def notify_revalidated(self) -> None:
        self._dirty.set()

    def get_children_state(self, node: VfsNode) -> tuple[str, list[VfsNode], str | None]:
        if not node.is_dir or node.children_loader is None:
            return ("ready", [], None)
        with self._lock:
            if node.id in self._dir_results:
                return ("ready", list(self._dir_results[node.id]), None)
            if node.id in self._dir_errors:
                return ("error", [], self._dir_errors[node.id])
            if node._children_cache is not None and node.id not in self._dir_inflight:
                return ("ready", list(node._children_cache), None)
            if node.id not in self._dir_inflight:
                version = self._dir_versions.get(node.id, 0)
                self._dir_inflight.add(node.id)
                self._dir_queue.put((node, version, False))
            return ("loading", [], None)

    def request_children(self, node: VfsNode, *, refresh: bool = True) -> None:
        if not node.is_dir or node.children_loader is None:
            return
        with self._lock:
            version = self._dir_versions.get(node.id, 0) + 1
            self._dir_versions[node.id] = version
            self._dir_results.pop(node.id, None)
            self._dir_errors.pop(node.id, None)
            self._dir_inflight.add(node.id)
            self._dir_queue.put((node, version, refresh))
            self._dirty.set()

    def get_preview_state(self, node: VfsNode) -> tuple[str, str]:
        if node.preview_loader is None:
            return ("ready", node.default_preview())
        with self._prev_cond:
            if node.id in self._prev_results:
                return ("ready", self._prev_results[node.id])
            if node.id in self._prev_errors:
                return ("error", self._prev_errors[node.id])
            if node._preview_cache is not None and node.id not in self._prev_inflight:
                return ("ready", node._preview_cache)
            if node.id not in self._prev_inflight:
                if self._desired_preview is None or self._desired_preview[0].id != node.id:
                    version = self._prev_versions.get(node.id, 0)
                    self._desired_preview = (node, version, False, time.monotonic())
                    self._prev_cond.notify()
            return ("loading", "")

    def request_preview(self, node: VfsNode, *, refresh: bool = True) -> None:
        if node.preview_loader is None:
            return
        with self._prev_cond:
            version = self._prev_versions.get(node.id, 0) + 1
            self._prev_versions[node.id] = version
            self._prev_results.pop(node.id, None)
            self._prev_errors.pop(node.id, None)
            self._prev_inflight.discard(node.id)
            self._desired_preview = (node, version, refresh, time.monotonic())
            self._prev_cond.notify()
            self._dirty.set()

    def has_active_loads(self) -> bool:
        with self._lock:
            return bool(
                self._dir_inflight or self._prev_inflight or self._desired_preview is not None
            )

    def consume_dirty(self) -> bool:
        if self._dirty.is_set():
            self._dirty.clear()
            return True
        return False

    def close(self) -> None:
        with self._prev_cond:
            self._stopped = True
            self._desired_preview = None
            self._desired_preload = None
            self._prev_cond.notify_all()
            self._preload_cond.notify_all()
        self._dir_queue.put(None)


def _fmt_short_date(ts: int | None) -> str:
    if not ts or ts <= 0:
        return ""
    return datetime.fromtimestamp(int(ts), tz=_TAIPEI_TZ).strftime("%m-%d")


def _fmt_size(size: int | None) -> str:
    if not size:
        return ""
    value = float(size)
    for unit in ("B", "K", "M", "G"):
        if value < 1024 or unit == "G":
            return f"{int(value)}{unit}" if unit == "B" else f"{value:.1f}{unit}"
        value /= 1024
    return f"{size}B"


def _node_icon(node: VfsNode) -> str:
    if node.kind == "supervideo":
        return "⊘"
    if node.kind == "course":
        return "▣"
    if node.is_dir:
        return "▸"
    if node.kind == "url":
        return "↗"
    if node.kind == "page":
        return "▤"
    if node.kind == "discussion":
        return "✦"
    if node.kind == "assignment":
        return "✎"
    if node.kind in ("quiz", "attempt"):
        return "?"
    if node.kind == "grade":
        return "%"
    if node.kind == "mail":
        return "@"
    if node.kind == "event":
        return "◷"
    if node.kind == "roster":
        return "●"
    return "·"


@dataclass
class _Frame:
    node: VfsNode
    cursor: int = 0
    scroll: int = 0
    filter_query: str = ""


@dataclass
class BrowserState:
    """Pure, testable navigation and selection state for the interactive browser."""

    root: VfsNode
    output_dir: Path = field(default_factory=lambda: _DEFAULT_DOWNLOAD_DIR)
    stack: list[_Frame] = field(default_factory=list)
    selected: dict[str, VfsNode] = field(default_factory=dict)
    filtering: bool = False
    preview_scroll: int = 0
    wide_preview: bool = False
    raw_preview: bool = False
    show_help: bool = False
    status: str = ""
    pending_action: str | None = None
    loader: _AsyncVfsLoader | None = field(default=None, repr=False)
    spinner_tick: int = 0
    _entries_cache: dict[str, list[VfsNode]] = field(default_factory=dict, repr=False)
    _errors: dict[str, str] = field(default_factory=dict, repr=False)
    _preview_render_cache: OrderedDict[tuple[str, int, str | None, bool], list[list[Any]]] = field(
        default_factory=OrderedDict, repr=False
    )

    def __post_init__(self) -> None:
        if not self.stack:
            self.stack.append(_Frame(node=self.root))

    def spinner_char(self) -> str:
        return _SPINNER_FRAMES[self.spinner_tick % len(_SPINNER_FRAMES)]

    @property
    def frame(self) -> _Frame:
        return self.stack[-1]

    @property
    def current_node(self) -> VfsNode:
        return self.frame.node

    @property
    def breadcrumbs(self) -> str:
        return " / ".join(f.node.label for f in self.stack)

    def is_loading_entries(self) -> bool:
        if self.loader is None:
            return False
        status, _, _ = self.loader.get_children_state(self.current_node)
        return status == "loading"

    def is_loading_preview(self, target: VfsNode | None = None) -> bool:
        if self.loader is None:
            return False
        node = target if target is not None else (self.highlighted or self.current_node)
        status, _ = self.loader.get_preview_state(node)
        return status == "loading"

    def raw_entries(self, *, refresh: bool = False) -> list[VfsNode]:
        node = self.current_node
        if self.loader is not None:
            if refresh:
                self._entries_cache.pop(node.id, None)
                self._errors.pop(node.id, None)
                self.loader.request_children(node, refresh=True)
                return []
            status, entries, err = self.loader.get_children_state(node)
            if status == "ready":
                self._errors.pop(node.id, None)
                prev_cached = self._entries_cache.get(node.id)
                self._entries_cache[node.id] = entries
                if prev_cached is None:
                    self._schedule_window_preload(entries)
                return entries
            if status == "error":
                self._errors[node.id] = err or "Failed to load"
                self._entries_cache[node.id] = []
                return []
            self._errors.pop(node.id, None)
            return []
        if refresh or node.id not in self._entries_cache:
            self._errors.pop(node.id, None)
            try:
                entries = node.load_children(refresh=refresh)
            except E3Error as exc:
                self._errors[node.id] = str(exc)
                entries = []
            self._entries_cache[node.id] = entries
        return self._entries_cache[node.id]

    @property
    def current_error(self) -> str | None:
        return self._errors.get(self.current_node.id)

    def current_entries(self) -> list[VfsNode]:
        items = self.raw_entries()
        q = self.frame.filter_query.strip()
        if not q:
            return items
        return [it for it in items if is_subsequence(q, f"{it.label} {it.badge}")]

    def clamp_cursor(self) -> None:
        entries = self.current_entries()
        if not entries:
            self.frame.cursor = 0
            self.frame.scroll = 0
            return
        self.frame.cursor = max(0, min(self.frame.cursor, len(entries) - 1))

    @property
    def highlighted(self) -> VfsNode | None:
        entries = self.current_entries()
        if not entries:
            return None
        self.clamp_cursor()
        return entries[self.frame.cursor]

    def _schedule_window_preload(self, entries: list[VfsNode] | None = None) -> None:
        if self.loader is None:
            return
        if entries is None:
            entries = self._entries_cache.get(self.current_node.id)
        if not entries:
            return
        cur = max(0, min(self.frame.cursor, len(entries) - 1))
        start = max(0, cur - 5)
        end = min(len(entries), cur + 6)
        reqs = [
            n.preload_request
            for n in entries[start:end]
            if n.preload_request is not None
        ]
        if reqs:
            self.loader.schedule_preload(reqs)

    def move(self, delta: int) -> None:
        entries = self.current_entries()
        if not entries:
            return
        new_cursor = max(0, min(len(entries) - 1, self.frame.cursor + delta))
        if new_cursor != self.frame.cursor:
            self.frame.cursor = new_cursor
            self.preview_scroll = 0
            self._schedule_window_preload(entries)

    def jump_top(self) -> None:
        if self.frame.cursor != 0:
            self.frame.cursor = 0
            self.frame.scroll = 0
            self.preview_scroll = 0
            self._schedule_window_preload()

    def jump_bottom(self) -> None:
        entries = self.current_entries()
        if entries:
            self.frame.cursor = len(entries) - 1
            self.preview_scroll = 0
            self._schedule_window_preload(entries)

    def enter(self) -> None:
        target = self.highlighted
        if target is None:
            return
        if target.is_dir and target.children_loader is not None:
            self.stack.append(_Frame(node=target))
            self.preview_scroll = 0
            self.status = ""
        else:
            # Toggle wide preview for leaf items on Enter/right
            self.wide_preview = not self.wide_preview

    def back(self) -> None:
        if self.wide_preview:
            self.wide_preview = False
            return
        if len(self.stack) > 1:
            self.stack.pop()
            self.preview_scroll = 0
            self.status = ""

    def refresh(self) -> None:
        target = self.highlighted
        self.current_node.clear_cache()
        if self.loader is not None:
            self._entries_cache.pop(self.current_node.id, None)
            self._errors.pop(self.current_node.id, None)
            self.loader.request_children(self.current_node, refresh=True)
            if target is not None and not target.is_dir and target.preview_loader is not None:
                target.clear_cache()
                self.loader.request_preview(target, refresh=True)
            self.clamp_cursor()
            self.preview_scroll = 0
            self.status = "Refreshing..."
            return
        self.raw_entries(refresh=True)
        self.clamp_cursor()
        self.preview_scroll = 0
        self.status = "Refreshed."

    def toggle_select(self) -> None:
        target = self.highlighted
        if target is None:
            return
        if not target.downloadable:
            reason = target.meta.get("skipped_reason") or "not downloadable"
            self.status = f"Cannot select: {reason}"
            return
        if target.id in self.selected:
            del self.selected[target.id]
            self.status = f"Unselected ({len(self.selected)} selected)."
        else:
            self.selected[target.id] = target
            self.status = f"Selected ({len(self.selected)} selected)."
        self.move(1)

    def select_all_toggle(self) -> None:
        downloadable = [n for n in self.current_entries() if n.downloadable]
        if not downloadable:
            self.status = "No downloadable items in this folder."
            return
        all_selected = all(n.id in self.selected for n in downloadable)
        if all_selected:
            for n in downloadable:
                self.selected.pop(n.id, None)
            self.status = f"Cleared folder selection ({len(self.selected)} selected)."
        else:
            for n in downloadable:
                self.selected[n.id] = n
            self.status = f"Selected {len(downloadable)} items ({len(self.selected)} total)."

    def clear_selection(self) -> None:
        self.selected.clear()
        self.status = "Cleared all selections."

    def scroll_preview(self, delta: int) -> None:
        self.preview_scroll = max(0, self.preview_scroll + delta)

    def current_preview_text(self) -> str:
        target = self.highlighted or self.current_node
        if self.loader is not None:
            status, payload = self.loader.get_preview_state(target)
            if status == "loading":
                return f"{target.default_preview()}\n\n{self.spinner_char()} Loading preview..."
            return payload
        try:
            return target.load_preview()
        except E3Error as exc:
            return f"Preview unavailable: {exc}"

    def handle_key(self, key: str) -> str | None:
        """Process one decoded key token; return an action name when external I/O is needed."""
        if self.show_help:
            self.show_help = False
            return None

        if self.filtering:
            if key in ("ENTER", "\r", "\n"):
                self.filtering = False
                self.clamp_cursor()
                return None
            if key == "ESC":
                self.filtering = False
                self.frame.filter_query = ""
                self.clamp_cursor()
                return None
            if key == "BACKSPACE":
                self.frame.filter_query = self.frame.filter_query[:-1]
                self.frame.cursor = 0
                return None
            if len(key) == 1 and key.isprintable():
                self.frame.filter_query += key
                self.frame.cursor = 0
                return None
            return None

        if key in ("q", "CTRL_C"):
            return "quit"
        if key == "?":
            self.show_help = True
            return None
        if key == "/":
            self.filtering = True
            return None
        if key == "ESC":
            if self.frame.filter_query:
                self.frame.filter_query = ""
                self.clamp_cursor()
            elif self.wide_preview:
                self.wide_preview = False
            return None
        if key in ("UP", "k"):
            self.move(-1)
            return None
        if key in ("DOWN", "j"):
            self.move(1)
            return None
        if key == "g":
            self.jump_top()
            return None
        if key == "G":
            self.jump_bottom()
            return None
        if key in ("RIGHT", "l", "ENTER"):
            self.enter()
            return None
        if key in ("LEFT", "h", "BACKSPACE"):
            self.back()
            return None
        if key == "TAB":
            self.wide_preview = not self.wide_preview
            return None
        if key == "m":
            self.raw_preview = not self.raw_preview
            self.preview_scroll = 0
            self.status = "Preview: raw text" if self.raw_preview else "Preview: Markdown"
            return None
        if key in ("PGDN", "J"):
            self.scroll_preview(8)
            return None
        if key in ("PGUP", "K"):
            self.scroll_preview(-8)
            return None
        if key == " ":
            self.toggle_select()
            return None
        if key == "a":
            self.select_all_toggle()
            return None
        if key == "c":
            self.clear_selection()
            return None
        if key == "r":
            self.refresh()
            return None
        if key == "d":
            return "download_current"
        if key == "D":
            return "download_batch"
        return None


def _read_key(fd: int, *, timeout: float | None = 0.1) -> str | None:
    """Read a single key or ANSI escape sequence from a raw POSIX tty fd.

    Returns ``None`` when *timeout* expires or a signal (such as ``SIGWINCH``)
    interrupts the wait so the caller can redraw after terminal resizes.
    """
    try:
        ready, _, _ = select.select([fd], [], [], timeout)
    except InterruptedError:
        return None
    if not ready:
        return None
    try:
        raw = os.read(fd, 1)
    except InterruptedError:
        return None
    if not raw:
        return "EOF"
    ch = raw.decode("utf-8", errors="replace")
    if ch == "\x03":
        return "CTRL_C"
    if ch in ("\r", "\n"):
        return "ENTER"
    if ch in ("\x7f", "\x08"):
        return "BACKSPACE"
    if ch == "\t":
        return "TAB"
    if ch == "\x1b":
        seq = ""
        while select.select([fd], [], [], 0.03)[0]:
            nxt = os.read(fd, 1).decode("utf-8", errors="replace")
            seq += nxt
            if nxt.isalpha() or nxt == "~":
                break
        mapping = {
            "[A": "UP",
            "[B": "DOWN",
            "[C": "RIGHT",
            "[D": "LEFT",
            "[5~": "PGUP",
            "[6~": "PGDN",
            "[H": "HOME",
            "[F": "END",
            "OH": "HOME",
            "OF": "END",
        }
        return mapping.get(seq, "ESC")
    # Multi-byte UTF-8 character
    b0 = raw[0]
    if b0 >= 0xC0:
        needed = 3 if b0 >= 0xF0 else (2 if b0 >= 0xE0 else 1)
        buf = bytearray(raw)
        for _ in range(needed):
            if select.select([fd], [], [], 0.02)[0]:
                buf.extend(os.read(fd, 1))
        return buf.decode("utf-8", errors="replace")
    return ch


def _help_text() -> str:
    return (
        "Navigation\n"
        "  ↑/↓ or j/k        Move cursor\n"
        "  →/l or Enter      Open folder / toggle wide preview\n"
        "  ←/h or Backspace  Go to parent folder\n"
        "  g / G             Jump to top / bottom\n"
        "  J/K or PgDn/PgUp  Scroll preview pane\n"
        "  Tab               Toggle wide preview\n"
        "  m                 Toggle raw / Markdown preview\n"
        "\n"
        "Search & Selection\n"
        "  /                 Filter current folder (subsequence)\n"
        "  Esc               Clear filter / close wide preview\n"
        "  Space             Toggle selection on highlighted item\n"
        "  a                 Toggle select all downloadable in folder\n"
        "  c                 Clear all selections\n"
        "\n"
        "Actions\n"
        "  d                 Download highlighted item\n"
        "  D                 Batch download selected items (or current folder)\n"
        "  r                 Refresh current folder\n"
        "  ?                 Toggle this help\n"
        "  q / Ctrl-C        Quit\n"
    )


def _should_render_markdown(node: VfsNode, text: str) -> bool:
    """Return True when *text* for *node* should be rendered as Markdown."""
    if not text.strip() or text.startswith("Preview unavailable:"):
        return False
    if (
        node.kind == "meta"
        or node.label.casefold().endswith(".json")
        or node.rel_path.casefold().endswith(".json")
    ):
        return False
    return True


def _render_markdown_lines(
    text: str,
    width: int,
    console: Console,
    cache: OrderedDict[tuple[str, int, str | None, bool], list[list[Segment]]] | None = None,
) -> list[list[Segment]]:
    """Off-screen render Markdown *text* into width-clamped Rich segment lines with LRU caching."""
    max_w = max(8, width)
    key = (text, max_w, console.color_system, console.no_color)
    if cache is not None and key in cache:
        cache.move_to_end(key)
        return cache[key]
    md = _PreviewMarkdown(text, hyperlinks=True)
    raw_lines = console.render_lines(md, options=console.options.update_width(max_w), pad=False)
    clamped = [Segment.adjust_line_length(line, max_w, pad=False) for line in raw_lines]
    if not clamped:
        clamped = [[]]
    if cache is not None:
        cache[key] = clamped
        while len(cache) > _PREVIEW_CACHE_MAX:
            cache.popitem(last=False)
    return clamped


def _wrap_visual_lines(text: str, width: int) -> list[str]:
    """Wrap *text* into lines guaranteed to fit within *width* terminal cells."""
    max_w = max(8, width)
    out: list[str] = []
    for raw_line in text.splitlines() or [""]:
        if not raw_line:
            out.append("")
            continue
        expanded = raw_line.expandtabs(4)
        cur = ""
        cur_w = 0
        for ch in expanded:
            ch_w = cell_len(ch)
            if ch_w <= 0:
                cur += ch
                continue
            if cur_w + ch_w > max_w:
                out.append(cur)
                cur = ch
                cur_w = ch_w
            else:
                cur += ch
                cur_w += ch_w
        out.append(cur)
    return out


def _truncate_cells(text: str, width: int) -> str:
    """Truncate *text* to fit strictly within *width* terminal cells."""
    if width <= 0:
        return ""
    if cell_len(text) <= width:
        return text
    if width == 1:
        return "…"
    return set_cell_size(text, width - 1) + "…"


def _format_list_row(node: VfsNode, *, is_sel: bool, inner_width: int) -> tuple[str, str, str]:
    """Format one left-pane row so mark + name + info fit strictly in *inner_width*."""
    chk = "[x]" if is_sel else (" · " if not node.downloadable else "[ ]")
    icon = _node_icon(node)
    info_parts = []
    if node.badge:
        info_parts.append(node.badge)
    sz = _fmt_size(node.size)
    if sz:
        info_parts.append(sz)
    dt = _fmt_short_date(node.timestamp)
    if dt:
        info_parts.append(dt)
    info = " ".join(info_parts)

    # Reserve: mark (3) + gap (1) + optional gap before info (1) + info
    mark_w = 3
    avail = max(4, inner_width - mark_w - 1)
    max_info_w = max(0, min(cell_len(info), avail // 2))
    info_str = _truncate_cells(info, max_info_w) if max_info_w >= 3 else ""
    info_w = cell_len(info_str)
    name_w = max(2, avail - (info_w + 1 if info_w else 0))
    name_str = _truncate_cells(f"{icon} {node.label}", name_w)
    return chk, name_str, info_str


def _render_rich(state: BrowserState, console: Console) -> Layout:
    size = shutil.get_terminal_size((console.size.width, console.size.height))
    term_w = max(24, size.columns)
    term_h = max(12, size.lines)
    header_h = 3
    footer_h = 3
    body_h = max(6, term_h - header_h - footer_h)
    inner_h = max(4, body_h - 2)  # top + bottom panel border

    # Split body width explicitly so neither pane can overflow.
    if state.wide_preview or state.show_help or term_w < 56:
        left_w = 0
        right_w = term_w
    else:
        left_w = max(24, int(term_w * 0.45))
        right_w = term_w - left_w

    layout = Layout()
    layout.split_column(
        Layout(name="header", size=header_h),
        Layout(name="body", size=body_h),
        Layout(name="footer", size=footer_h),
    )

    sel_count = len(state.selected)
    header_prefix = "e3:// "
    header_suffix_parts = []
    if state.frame.filter_query or state.filtering:
        header_suffix_parts.append(f"[/{state.frame.filter_query}{'_' if state.filtering else ''}]")
    if sel_count:
        header_suffix_parts.append(f"[{sel_count} selected]")
    header_suffix = ("  " + "  ".join(header_suffix_parts)) if header_suffix_parts else ""
    header_inner_w = max(10, term_w - 4)  # borders + padding(0, 1)
    crumbs_budget = max(4, header_inner_w - cell_len(header_prefix) - cell_len(header_suffix))
    header_text = Text(no_wrap=True, overflow="ellipsis")
    header_text.append(header_prefix, style="bold cyan")
    header_text.append(_truncate_cells(state.breadcrumbs, crumbs_budget), style="bold white")
    if header_suffix:
        header_text.append(header_suffix, style="bold green" if sel_count else "bold yellow")
    layout["header"].update(Panel(header_text, border_style="cyan", padding=(0, 1), height=header_h))

    if state.show_help:
        help_lines = _wrap_visual_lines(_help_text(), max(10, term_w - 6))[:inner_h]
        layout["body"].update(
            Panel(
                Text("\n".join(help_lines), no_wrap=True),
                title=_truncate_cells("Keybindings (press any key to close)", max(10, term_w - 6)),
                border_style="magenta",
                padding=(0, 1),
                height=body_h,
            )
        )
    else:
        right_inner_w = max(8, right_w - 4)  # panel borders + padding(0, 1)
        target = state.highlighted or state.current_node
        preview_text = state.current_preview_text()
        use_markdown = (not state.raw_preview) and _should_render_markdown(target, preview_text)
        preview_body: Any | None = None
        total_lines = 0
        max_scroll = 0
        if use_markdown:
            try:
                md_lines = _render_markdown_lines(
                    preview_text, right_inner_w, console, state._preview_render_cache
                )
                total_lines = len(md_lines)
                max_scroll = max(0, total_lines - inner_h)
                if state.preview_scroll > max_scroll:
                    state.preview_scroll = max_scroll
                visible_md = md_lines[state.preview_scroll : state.preview_scroll + inner_h]
                preview_body = _SegmentLines(visible_md)
            except Exception:
                preview_body = None
        if preview_body is None:
            preview_lines = _wrap_visual_lines(preview_text, right_inner_w)
            total_lines = len(preview_lines)
            max_scroll = max(0, total_lines - inner_h)
            if state.preview_scroll > max_scroll:
                state.preview_scroll = max_scroll
            visible_preview = preview_lines[state.preview_scroll : state.preview_scroll + inner_h]
            preview_body = Text("\n".join(visible_preview), no_wrap=True)
        loading_preview = state.is_loading_preview(target)
        raw_preview_title = f"Preview: {target.label}"
        if state.raw_preview:
            raw_preview_title += " [RAW]"
        if loading_preview:
            raw_preview_title += " (loading...)"
        elif max_scroll > 0:
            raw_preview_title += f" ({state.preview_scroll + 1}/{total_lines})"
        preview_title = _truncate_cells(raw_preview_title, max(8, right_w - 6))
        preview_panel = Panel(
            preview_body,
            title=preview_title,
            border_style="blue",
            padding=(0, 1),
            height=body_h,
        )

        if left_w == 0:
            layout["body"].update(preview_panel)
        else:
            left_inner_w = max(12, left_w - 4)  # borders + left/right padding
            entries = state.current_entries()
            state.clamp_cursor()
            if state.frame.cursor < state.frame.scroll:
                state.frame.scroll = state.frame.cursor
            elif state.frame.cursor >= state.frame.scroll + inner_h:
                state.frame.scroll = state.frame.cursor - inner_h + 1
            window = entries[state.frame.scroll : state.frame.scroll + inner_h]

            list_lines: list[Text] = []
            loading_entries = state.is_loading_entries()
            if state.current_error:
                msg = _truncate_cells(f"Error: {state.current_error}", left_inner_w)
                list_lines.append(Text(msg, style="bold red", no_wrap=True))
            elif loading_entries:
                msg = _truncate_cells(
                    f"{state.spinner_char()} Loading {state.current_node.label}...",
                    left_inner_w,
                )
                list_lines.append(Text(msg, style="bold cyan", no_wrap=True))
            elif not entries:
                empty_msg = "(no matches)" if state.frame.filter_query else "(empty)"
                list_lines.append(Text(empty_msg, style="dim", no_wrap=True))
            else:
                for offset, node in enumerate(window):
                    idx = state.frame.scroll + offset
                    is_cur = idx == state.frame.cursor
                    is_sel = node.id in state.selected
                    chk, name_str, info_str = _format_list_row(
                        node, is_sel=is_sel, inner_width=left_inner_w
                    )
                    gap_count = max(
                        1, left_inner_w - cell_len(chk) - 1 - cell_len(name_str) - cell_len(info_str)
                    ) if info_str else 0
                    row_style = (
                        "reverse bold cyan"
                        if is_cur
                        else ("green" if is_sel else ("dim" if not node.downloadable else ""))
                    )
                    line = Text(no_wrap=True)
                    line.append(
                        chk,
                        style=(
                            "reverse bold cyan"
                            if is_cur
                            else ("bold green" if is_sel else ("dim" if not node.downloadable else ""))
                        ),
                    )
                    line.append(" ", style=row_style if is_cur else "")
                    line.append(name_str, style=row_style)
                    if info_str:
                        line.append(" " * gap_count, style=row_style if is_cur else "")
                        line.append(info_str, style=row_style if is_cur else "dim")
                    list_lines.append(line)

            list_body = Text("\n").join(list_lines) if list_lines else Text("")
            list_title_raw = (
                f"{state.current_node.label} (loading...)"
                if loading_entries
                else f"{state.current_node.label} ({len(entries)})"
            )
            list_title = _truncate_cells(list_title_raw, max(8, left_w - 6))
            layout["body"].split_row(
                Layout(
                    Panel(
                        list_body,
                        title=list_title,
                        border_style="cyan",
                        padding=(0, 1),
                        height=body_h,
                    ),
                    size=left_w,
                ),
                Layout(preview_panel, size=right_w),
            )

    footer_inner_w = max(10, term_w - 4)
    if state.status:
        footer_text = Text(_truncate_cells(state.status, footer_inner_w), style="bold yellow", no_wrap=True)
    else:
        hints = "↑/↓ move · →/Enter open · ←/h back · Space sel · a all · d dl · D batch · / filter · ? help · q quit"
        footer_text = Text(_truncate_cells(hints, footer_inner_w), style="dim", no_wrap=True)
    layout["footer"].update(Panel(footer_text, border_style="dim", padding=(0, 1), height=footer_h))
    return layout


def _prompt_output_dir(default_dir: Path, input_fn: Callable[[str], str] = input) -> Path | None:
    try:
        raw = input_fn(f"Download directory [{default_dir}] (empty=default, q=cancel): ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if raw.casefold() in ("q", "quit", "cancel"):
        return None
    return Path(raw).expanduser() if raw else default_dir


def _run_download_action(
    client: MoodleClient,
    state: BrowserState,
    *,
    batch: bool,
    console: Console,
) -> None:
    if batch:
        targets = list(state.selected.values()) if state.selected else [state.current_node]
        label = f"{len(targets)} selected item(s)" if state.selected else state.current_node.label
    else:
        target = state.highlighted or state.current_node
        targets = [target]
        label = target.label

    out_dir = _prompt_output_dir(state.output_dir)
    if out_dir is None:
        state.status = "Download cancelled."
        return
    state.output_dir = out_dir

    console.print(f"[cyan]Planning download for {label}...[/cyan]")
    plan = collect_export_plan(targets, out_dir)
    if not plan.downloads and not plan.generated:
        msg = "Nothing downloadable selected."
        if plan.skipped:
            msg += f" Skipped: {len(plan.skipped)}"
        render_message(msg, level="warning")
        state.status = msg
        return

    console.print(
        f"Prepared {len(plan.generated)} text file(s) and {len(plan.downloads)} remote download(s) → {out_dir}"
    )

    progress = Progress(
        SpinnerColumn(),
        TextColumn("{task.description}", markup=False),
        BarColumn(bar_width=24),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        console=console,
    )
    lock = threading.Lock()
    dl_tasks: dict[int, Any] = {}

    def on_progress(ev: dict[str, Any]) -> None:
        with lock:
            phase, idx = ev.get("phase"), ev["index"]
            if phase == "start":
                task = ev["task"]
                dl_tasks[idx] = progress.add_task(task.dest_path.name, total=task.expected_size or None)
            elif phase == "bytes" and idx in dl_tasks:
                tid = dl_tasks[idx]
                if ev.get("total_bytes") is not None:
                    progress.update(tid, total=ev["total_bytes"])
                progress.advance(tid, ev["delta"])
            elif phase == "retry" and idx in dl_tasks:
                progress.reset(dl_tasks[idx])
            elif phase == "done" and idx in dl_tasks:
                progress.remove_task(dl_tasks.pop(idx))

    with Live(Group(progress), console=console, refresh_per_second=10):
        res: ExportResult = execute_export_plan(client, plan, out_dir, progress_callback=on_progress)

    summary = (
        f"Done: {res.downloaded} downloaded, {res.written_files} text written, "
        f"{res.skipped_existing} skipped (existing), {res.failed} failed"
    )
    if res.skipped_items:
        summary += f", {len(res.skipped_items)} unsupported skipped"
    level = "error" if res.failed else "success"
    render_message(summary, level=level, file=sys.stdout)
    for err in res.errors[:5]:
        render_message(err, level="warning")
    state.status = summary
    if batch and res.failed == 0 and state.selected:
        state.selected.clear()
    try:
        input("\nPress Enter to return to browser...")
    except (EOFError, KeyboardInterrupt):
        pass


def _run_plain_browser(client: MoodleClient, state: BrowserState) -> int:
    """Simple line-based interactive fallback when Rich is unavailable."""
    while True:
        entries = state.current_entries()
        print(f"\n=== e3:// {state.breadcrumbs} ({len(state.selected)} selected) ===")
        for idx, node in enumerate(entries, start=1):
            mark = "*" if node.id in state.selected else " "
            tag = f"[{node.badge}]" if node.badge else ""
            print(f"  {mark} [{idx}] {node.label} {tag}")
        if state.status:
            print(f"  ({state.status})")
            state.status = ""
        try:
            cmd = input("cmd (# open, s# select, p# preview, d# dl, D batch, b back, q quit): ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not cmd or cmd in ("q", "quit", "exit"):
            return 0
        if cmd in ("b", "back", ".."):
            state.back()
        elif cmd == "D":
            targets = list(state.selected.values()) if state.selected else [state.current_node]
            out_dir = _prompt_output_dir(state.output_dir)
            if out_dir is None:
                continue
            plan = collect_export_plan(targets, out_dir)
            res = execute_export_plan(client, plan, out_dir)
            print(f"Done: {res.downloaded} downloaded, {res.written_files} written, {res.failed} failed")
        elif cmd.isdigit():
            idx = int(cmd) - 1
            if 0 <= idx < len(entries):
                node = entries[idx]
                if node.is_dir and node.children_loader is not None:
                    state.stack.append(_Frame(node=node))
                else:
                    print("\n" + node.load_preview())
        elif len(cmd) > 1 and cmd[0] in ("s", "p", "d") and cmd[1:].isdigit():
            idx = int(cmd[1:]) - 1
            if not (0 <= idx < len(entries)):
                continue
            node = entries[idx]
            if cmd[0] == "p":
                print("\n" + node.load_preview())
            elif cmd[0] == "s":
                if not node.downloadable:
                    print(f"Cannot select: {node.meta.get('skipped_reason') or 'not downloadable'}")
                elif node.id in state.selected:
                    del state.selected[node.id]
                else:
                    state.selected[node.id] = node
            elif cmd[0] == "d":
                out_dir = _prompt_output_dir(state.output_dir)
                if out_dir is None:
                    continue
                plan = collect_export_plan([node], out_dir)
                res = execute_export_plan(client, plan, out_dir)
                print(f"Done: {res.downloaded} downloaded, {res.written_files} written, {res.failed} failed")


def _set_input_raw_keep_opost(fd: int) -> None:
    """Switch *fd* to raw-like input while keeping ``OPOST``/``ONLCR`` output enabled.

    ``tty.setraw`` clears ``OPOST``/``ONLCR``, which stops ``\\n`` from being
    translated to ``\\r\\n`` and causes Rich's ``Live`` screen output to
    staircase to the right and scroll the top half off-screen.
    """
    attrs = termios.tcgetattr(fd)
    attrs[0] &= ~(termios.ICRNL | termios.IXON)
    attrs[1] |= termios.OPOST | termios.ONLCR
    attrs[3] &= ~(termios.ICANON | termios.ECHO | termios.IEXTEN | termios.ISIG)
    attrs[6][termios.VMIN] = 1
    attrs[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSADRAIN, attrs)


def run_browser(
    client: MoodleClient,
    root: VfsNode,
    *,
    output_dir: Path | None = None,
) -> int:
    """Launch the interactive filesystem browser rooted at *root*."""
    loader = _AsyncVfsLoader(client=client) if HAS_RICH else None
    prev_allow_stale: bool | None = None
    prev_on_revalidate: Any = None
    if loader is not None and hasattr(client, "allow_stale"):
        prev_allow_stale = bool(client.allow_stale)
        prev_on_revalidate = getattr(client, "on_revalidate", None)
        client.allow_stale = True
        client.on_revalidate = lambda _key: loader.notify_revalidated()
    state = BrowserState(root=root, output_dir=output_dir or _DEFAULT_DOWNLOAD_DIR, loader=loader)
    if not HAS_RICH:
        return _run_plain_browser(client, state)

    console = Console(markup=False, highlight=False)
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    resized = threading.Event()
    old_sigwinch = signal.getsignal(signal.SIGWINCH)

    def _on_sigwinch(_signum: int, _frame: Any) -> None:
        resized.set()

    signal.signal(signal.SIGWINCH, _on_sigwinch)
    try:
        while True:
            action: str | None = None
            last_size = shutil.get_terminal_size((console.size.width, console.size.height))
            _set_input_raw_keep_opost(fd)
            with Live(
                _render_rich(state, console),
                console=console,
                screen=True,
                auto_refresh=False,
                refresh_per_second=15,
            ) as live:
                while True:
                    key = _read_key(fd, timeout=0.08)
                    cur_size = shutil.get_terminal_size((console.size.width, console.size.height))
                    if resized.is_set() or cur_size != last_size:
                        resized.clear()
                        last_size = cur_size
                        console.clear()
                        live.update(_render_rich(state, console), refresh=True)
                    if key is None:
                        dirty = loader is not None and loader.consume_dirty()
                        active = loader is not None and loader.has_active_loads()
                        if active:
                            state.spinner_tick += 1
                        if dirty or active:
                            live.update(_render_rich(state, console), refresh=True)
                        continue
                    if key == "EOF":
                        return 0
                    action = state.handle_key(key)
                    if action is not None:
                        break
                    if loader is not None and loader.consume_dirty():
                        pass
                    live.update(_render_rich(state, console), refresh=True)
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
            if action == "quit":
                return 0
            if action == "download_current":
                _run_download_action(client, state, batch=False, console=console)
            elif action == "download_batch":
                _run_download_action(client, state, batch=True, console=console)
    finally:
        if loader is not None:
            loader.close()
        if prev_allow_stale is not None and hasattr(client, "allow_stale"):
            client.allow_stale = prev_allow_stale
            client.on_revalidate = prev_on_revalidate
        signal.signal(signal.SIGWINCH, old_sigwinch)
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
