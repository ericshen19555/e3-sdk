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

import ipaddress
import json
import os
import queue
import re
import select
import shutil
import signal
import sys
import tempfile
import threading
try:
    import termios
except ImportError:  # pragma: no cover - Windows
    termios = None  # type: ignore[assignment]
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from e3_sdk._cli_cache import CachingMoodleClient
from e3_sdk._cli_clipboard import (
    BrowseCopyConfig,
    ClipboardResult,
    ClipboardStagingCache,
    copy_files,
    copy_text,
    default_open_cache_dir,
    is_ssh_session,
    open_path,
    open_url,
)
from e3_sdk._cli_download import (
    DownloadConfirmState,
    DownloadJob,
    DownloadManager,
    build_confirm_overlay_lines,
    build_downloads_overlay_lines,
    complete_local_dir,
    flatten_download_rows,
    format_download_footer_bar,
    format_download_header_badge,
    format_job_summary,
)
from e3_sdk._cli_preview import (
    KITTY_DELETE_ALL,
    HydratedImage,
    PreviewPayload,
    PreviewTempCache,
    TerminalCapabilities,
    detect_image_preview_level,
    detect_pdf_preview_level,
    detect_syntax_lexer,
    detect_terminal_capabilities,
    encode_kitty_graphics,
    extract_markdown_image_urls,
    fetch_markdown_inline_images,
    fit_image_cells,
    inspect_image_basic,
    is_pdf_filename,
    is_text_previewable,
    load_remote_file_preview,
    render_image_halfblock,
    render_image_png,
    render_pdf_page_halfblock,
    render_pdf_page_png,
    split_markdown_inline_images,
)
from e3_sdk._cli_prompt import is_subsequence
from e3_sdk._cli_theme import DEFAULT_THEME as _THEME
from e3_sdk._cli_ui import HAS_RICH, render_message
from e3_sdk._cli_vfs import (
    ExportResult,
    VfsNode,
    collect_export_plan,
    execute_export_plan,
    format_dir_preview,
)
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error, MoodleError
from e3_sdk.core.files import to_browser_pluginfile_url
from e3_sdk.core.site import extract_origin, is_same_site

if HAS_RICH:
    from rich.color import ColorSystem
    from rich.console import Console, Group
    from rich.live import Live
    from rich.markdown import Heading, Markdown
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
    from rich.style import Style
    from rich.syntax import Syntax
    from rich.text import Text

    class _CompactHeading(Heading):
        """Left-aligned compact Markdown heading that avoids oversized H1 boxes."""

        LEVEL_ALIGN = {f"h{i}": "left" for i in range(1, 7)}
        _STYLES: dict[str, str] = {
            "h1": _THEME.md_h1,
            "h2": _THEME.md_h2,
            "h3": _THEME.md_h3,
            "h4": _THEME.md_h4,
            "h5": _THEME.md_h5,
            "h6": _THEME.md_h6,
        }

        def __rich_console__(self, console: Console, options: Any) -> Any:
            text = self.text.copy()
            text.justify = "left"
            text.stylize(self._STYLES.get(self.tag, "bold"))
            yield text

    class _PreviewMarkdown(Markdown):
        """Markdown renderable using compact headings for narrow preview panes."""

        elements = {**Markdown.elements, "heading_open": _CompactHeading}

_TAIPEI_TZ = timezone(timedelta(hours=8))
_DEFAULT_DOWNLOAD_DIR = Path.home() / "Downloads"
_SPINNER_FRAMES: tuple[str, ...] = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_PREVIEW_CACHE_MAX = 32
_RIGHT_MARGIN = 2
# Dual-pane width thresholds (tune here):
# - Wide: left = int(term_w * _LEFT_RATIO), right = term_w - left
# - Medium (term_w < _LEFT_MIN_WIDTH / _LEFT_RATIO): left stops shrinking at _LEFT_MIN_WIDTH; only right shrinks
# - Narrow (term_w < _LEFT_MIN_WIDTH + _RIGHT_MIN_WIDTH): right pane disappears; single full-width list pane
_LEFT_RATIO = 0.45
_LEFT_MIN_WIDTH = 32
_RIGHT_MIN_WIDTH = 24
_DUAL_PANE_MIN_WIDTH = _LEFT_MIN_WIDTH + _RIGHT_MIN_WIDTH  # 56
_PREFIX_MAX_CELLS = 14
_PREFIX_MIN_BLOCK_W = 6
_PREFIX_MIN_TOTAL_W = 16
_STATUS_LIGHT_TTL = 3.0
_STATUS_STICKY_MAX_TTL = 12.0

_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_BIDI_CHARS: frozenset[str] = frozenset(
    "\u061c\u200e\u200f"
    "\u202a\u202b\u202c\u202d\u202e"
    "\u2066\u2067\u2068\u2069"
)


@dataclass(frozen=True)
class _PendingCopyConfirm:
    """State carried while asking the user to confirm evicting protected clipboard files."""

    node: VfsNode
    evict_names: tuple[str, ...]
    note_prefix: str = ""
    staged_bytes: bytes | None = None
    nodes: tuple[VfsNode, ...] = ()
    staged_bytes_map: tuple[tuple[str, bytes], ...] = ()


LinkMode = Literal["focus", "list"]
StatusKind = Literal["light", "sticky", "busy"]
StatusLevel = Literal["normal", "error"]
StatusTag = Literal["refresh"]
BodyKind = Literal["help", "download_confirm", "downloads", "browser"]
LoaderState = Literal["ready", "loading", "error"]


@dataclass(frozen=True)
class _PreviewContent:
    """Structured preview state separating content, loading chrome, and errors."""

    state: LoaderState
    text: str = ""
    loading_header_md: str = ""
    loading_status: str = ""
    error_message: str = ""


@dataclass(frozen=True)
class _MixedSegLine:
    """Rich segment line inside a mixed Markdown/media preview."""

    segments: Sequence[Any]


@dataclass(frozen=True)
class _MixedAnsiLine:
    """Pre-rendered ANSI line inside a mixed Markdown/media preview."""

    text: str


_MixedPreviewLine = _MixedSegLine | _MixedAnsiLine


@dataclass(frozen=True)
class _KittyPlacement:
    """Deferred Kitty Graphics Protocol placement tied to preview line coordinates."""

    png_bytes: bytes
    abs_start_line: int
    cols: int
    rows: int


@dataclass
class _RenderCache:
    """Session-scoped LRU caches owned by the render layer (decoupled from BrowserState)."""

    preview: OrderedDict[tuple[str, int, str | None, bool], list[list[Any]]] = field(
        default_factory=OrderedDict
    )
    syntax: OrderedDict[tuple[str, str, int, str | None, bool], list[list[Any]]] = field(
        default_factory=OrderedDict
    )
    pdf_halfblock: OrderedDict[tuple[str, int, str, int, int, str | None, bool], list[str]] = field(
        default_factory=OrderedDict
    )
    pdf_png: OrderedDict[tuple[str, int, int], bytes] = field(default_factory=OrderedDict)
    image_halfblock: OrderedDict[tuple[str, str, int, int, str | None, bool], list[str]] = field(
        default_factory=OrderedDict
    )
    image_png: OrderedDict[tuple[str, int], bytes] = field(default_factory=OrderedDict)


@dataclass(frozen=True)
class _FrameLayoutFeedback:
    """Layout/reconcile updates computed during read-only frame prep for caller to apply."""

    last_term_w: int
    last_inner_h: int
    last_preview_node_id: str
    clear_status: bool = False
    status_set_at: float | None = None
    update_status_set_at: bool = False
    exit_link_mode: bool = False
    link_cursor: int | None = None
    link_list_cursor: int | None = None
    link_list_scroll: int | None = None
    link_scroll_needed: bool | None = None
    preview_links: tuple[_PreviewLink, ...] | None = None
    unique_links: tuple[_UniqueLink, ...] | None = None
    visible_link_hints: tuple[tuple[str, int], ...] | None = None
    preview_links_synced_key: tuple[str, bool, int] | None = None
    update_preview_links_synced_key: bool = False
    last_preview_max_scroll: int | None = None
    update_last_preview_max_scroll: bool = False
    preview_scroll: int | None = None
    pdf_page: int | None = None
    last_help_max_scroll: int | None = None
    help_scroll: int | None = None
    downloads_cursor: int | None = None
    downloads_scroll: int | None = None
    frame_cursor: int | None = None
    frame_scroll: int | None = None
    frame_anchor_id: str | None = None
    update_frame_anchor_id: bool = False


@dataclass(frozen=True)
class _FrameResult:
    """Output of strictly read-only :func:`_build_frame_rows`."""

    rows: list[str]
    size: tuple[int, int]
    kitty_overlay: str
    feedback: _FrameLayoutFeedback


@dataclass(frozen=True)
class _PreviewLink:
    """Single link occurrence mapped to rendered preview coordinates."""

    url: str
    label: str
    line: int
    col_start: int
    col_end: int
    spans: tuple[tuple[int, int, int], ...] = ()
    local_path: Path | None = None

    def __post_init__(self) -> None:
        if not self.spans:
            object.__setattr__(self, "spans", ((self.line, self.col_start, self.col_end),))


@dataclass(frozen=True)
class _UniqueLink:
    """Deduplicated link entry shown in Unique Links View."""

    url: str
    label: str
    count: int
    first_index: int
    local_path: Path | None = None


_BARE_URL_RE = re.compile(r"https?://[^\s<>\"'）)】\]]+")
_WS_PLUGINFILE_URL_RE = re.compile(
    r"https?://[^\s<>\"'()）)】\]]*/webservice/pluginfile\.php/[^\s<>\"'()）)】\]]*",
    re.IGNORECASE,
)


def _rewrite_browser_pluginfile_urls_in_text(text: str, base_url: str) -> str:
    """Rewrite same-site ``/webservice/pluginfile.php/`` URLs to browser ``/pluginfile.php/`` URLs."""
    if not text or "/webservice/pluginfile.php/" not in text.lower():
        return text
    effective_base = base_url.strip() or None
    return _WS_PLUGINFILE_URL_RE.sub(
        lambda m: to_browser_pluginfile_url(m.group(0), effective_base),
        text,
    )
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_MD_AUTOLINK_RE = re.compile(r"<((?:https?://|mailto:)[^>\s]+)>")
_ALLOWED_LINK_SCHEMES: frozenset[str] = frozenset({"http", "https", "mailto"})


def _trim_bare_url(raw: str) -> str:
    """Trim trailing sentence punctuation from a bare URL while keeping balanced parens."""
    url = raw
    while url and url[-1] in ".,;:!?":
        url = url[:-1]
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1]
        while url and url[-1] in ".,;:!?":
            url = url[:-1]
    return url


def _classify_url(url: str, base_url: str = "") -> tuple[str, str, bool]:
    """Return ``(badge, rich_style, allowed)`` describing link origin and safety."""
    clean = (url or "").strip()
    parsed = urlsplit(clean)
    scheme = parsed.scheme.casefold()
    if scheme not in _ALLOWED_LINK_SCHEMES:
        return ("[BLOCKED]", _THEME.url_danger, False)
    if scheme == "mailto":
        return ("[MAIL]", _THEME.url_mail, True)
    host = parsed.hostname
    if not host:
        return ("[BLOCKED]", _THEME.url_danger, False)
    if scheme == "http":
        return ("[HTTP]", _THEME.url_danger, True)
    base_host = (urlsplit(base_url.strip()).hostname or "").casefold() if base_url else ""
    host_cf = host.casefold()
    if base_host and host_cf == base_host:
        return ("[E3]", _THEME.url_e3, True)
    try:
        ipaddress.ip_address(host)
        return ("[WARN]", _THEME.url_danger, True)
    except ValueError:
        pass
    return ("[EXT]", _THEME.url_ext, True)


def _extract_links_from_segment_lines(
    seg_lines: Sequence[Sequence[Any]],
    *,
    line_offset: int = 0,
) -> list[_PreviewLink]:
    """Extract OSC-8 link spans and bare HTTP(S) URLs from Rich segment lines."""
    links: list[_PreviewLink] = []
    prev_line_end_link: tuple[str, int] | None = None

    for rel_idx, line in enumerate(seg_lines):
        abs_idx = line_offset + rel_idx
        col = 0
        i = 0
        n = len(line)
        line_first_non_ws = True
        last_non_ws_link: tuple[str, int] | None = None

        while i < n:
            seg = line[i]
            if getattr(seg, "control", None) is not None:
                i += 1
                continue
            seg_text = _sanitize_terminal_text(getattr(seg, "text", ""), multiline=False)
            seg_style = getattr(seg, "style", None)
            seg_link = getattr(seg_style, "link", None) if seg_style is not None else None
            if not seg_text:
                i += 1
                continue

            if seg_link:
                url = str(seg_link).strip()
                run_start = col
                run_parts = [seg_text]
                col += _display_width(seg_text)
                j = i + 1
                while j < n:
                    nxt = line[j]
                    if getattr(nxt, "control", None) is not None:
                        j += 1
                        continue
                    nxt_style = getattr(nxt, "style", None)
                    nxt_link = getattr(nxt_style, "link", None) if nxt_style is not None else None
                    if not nxt_link or str(nxt_link).strip() != url:
                        break
                    nxt_text = _sanitize_terminal_text(getattr(nxt, "text", ""), multiline=False)
                    if nxt_text:
                        run_parts.append(nxt_text)
                        col += _display_width(nxt_text)
                    j += 1
                run_label = "".join(run_parts).strip() or url
                run_end = col
                if (
                    line_first_non_ws
                    and prev_line_end_link is not None
                    and prev_line_end_link[0] == url
                ):
                    idx_prev = prev_line_end_link[1]
                    old = links[idx_prev]
                    merged_label = old.label
                    if run_label and run_label != url and old.label != url:
                        merged_label = f"{old.label} {run_label}".strip()
                    links[idx_prev] = _PreviewLink(
                        url=old.url,
                        label=merged_label,
                        line=old.line,
                        col_start=old.col_start,
                        col_end=old.col_end,
                        spans=old.spans + ((abs_idx, run_start, run_end),),
                    )
                    last_non_ws_link = (url, idx_prev)
                else:
                    new_idx = len(links)
                    links.append(
                        _PreviewLink(
                            url=url,
                            label=run_label,
                            line=abs_idx,
                            col_start=run_start,
                            col_end=run_end,
                        )
                    )
                    last_non_ws_link = (url, new_idx)
                line_first_non_ws = False
                i = j
                continue

            seg_w = _display_width(seg_text)
            if "http://" in seg_text or "https://" in seg_text:
                for m in _BARE_URL_RE.finditer(seg_text):
                    raw_url = _trim_bare_url(m.group(0))
                    if not raw_url:
                        continue
                    s_col = col + _display_width(seg_text[: m.start()])
                    e_col = s_col + _display_width(raw_url)
                    links.append(
                        _PreviewLink(
                            url=raw_url,
                            label=raw_url,
                            line=abs_idx,
                            col_start=s_col,
                            col_end=e_col,
                        )
                    )
            if seg_text.strip():
                line_first_non_ws = False
                last_non_ws_link = None
            col += seg_w
            i += 1

        prev_line_end_link = last_non_ws_link

    return links


def _extract_links_from_text_lines(
    lines: Sequence[str],
    *,
    line_offset: int = 0,
) -> list[_PreviewLink]:
    """Extract bare HTTP(S) URLs from plain/wrapped text lines."""
    links: list[_PreviewLink] = []
    for rel_idx, raw_line in enumerate(lines):
        if "http://" not in raw_line and "https://" not in raw_line:
            continue
        abs_idx = line_offset + rel_idx
        for m in _BARE_URL_RE.finditer(raw_line):
            url = _trim_bare_url(m.group(0))
            if not url:
                continue
            s_col = _display_width(raw_line[: m.start()])
            e_col = s_col + _display_width(url)
            links.append(
                _PreviewLink(url=url, label=url, line=abs_idx, col_start=s_col, col_end=e_col)
            )
    return links


def _extract_links_from_markdown_text(text: str) -> list[_PreviewLink]:
    """Fallback link extraction directly from raw Markdown text (used without a rendered frame)."""
    links: list[_PreviewLink] = []
    for line_idx, line in enumerate(text.splitlines()):
        spans: list[tuple[int, int, str, str]] = []
        occupied: list[tuple[int, int]] = []
        for m in _MD_LINK_RE.finditer(line):
            lbl = m.group(1).strip() or m.group(2).strip()
            url = m.group(2).strip()
            if url:
                spans.append((m.start(), m.end(), url, lbl))
                occupied.append((m.start(), m.end()))
        for m in _MD_AUTOLINK_RE.finditer(line):
            if any(not (m.end() <= s or m.start() >= e) for s, e in occupied):
                continue
            url = m.group(1).strip()
            if url:
                spans.append((m.start(), m.end(), url, url))
                occupied.append((m.start(), m.end()))
        for m in _BARE_URL_RE.finditer(line):
            if any(not (m.end() <= s or m.start() >= e) for s, e in occupied):
                continue
            url = _trim_bare_url(m.group(0))
            if url:
                end_pos = m.start() + len(url)
                spans.append((m.start(), end_pos, url, url))
                occupied.append((m.start(), end_pos))
        spans.sort(key=lambda item: item[0])
        for s_pos, e_pos, url, lbl in spans:
            s_col = _display_width(line[:s_pos])
            e_col = _display_width(line[:e_pos])
            links.append(
                _PreviewLink(url=url, label=lbl, line=line_idx, col_start=s_col, col_end=e_col)
            )
    return links


def _build_unique_links(links: Sequence[_PreviewLink]) -> list[_UniqueLink]:
    """Deduplicate *links* in first-seen order, preferring descriptive labels and counting hits."""
    order: list[str] = []
    info: dict[str, list[Any]] = {}
    for idx, lnk in enumerate(links):
        if lnk.url not in info:
            order.append(lnk.url)
            info[lnk.url] = [lnk.label, 1, idx, lnk.local_path]
        else:
            entry = info[lnk.url]
            entry[1] += 1
            if (not entry[0] or entry[0] == lnk.url) and lnk.label and lnk.label != lnk.url:
                entry[0] = lnk.label
            if entry[3] is None and lnk.local_path is not None:
                entry[3] = lnk.local_path
    return [
        _UniqueLink(
            url=url,
            label=str(info[url][0] or url),
            count=int(info[url][1]),
            first_index=int(info[url][2]),
            local_path=info[url][3],
        )
        for url in order
    ]


_RICH_ATTACHMENT_DIR_KINDS: frozenset[str] = frozenset(
    {"discussion", "assignment", "submission", "page", "url", "label"}
)


def _is_rich_attachment_dir(node: VfsNode | None) -> bool:
    """Return True if *node* is a Rich Detail folder whose unique attachment O may open."""
    return (
        node is not None
        and node.is_dir
        and node.preview_loader is not None
        and node.kind in _RICH_ATTACHMENT_DIR_KINDS
    )


def _is_local_openable_file(node: VfsNode | None) -> bool:
    """Return True if *node* is a downloadable remote file suitable for local open."""
    if node is None or node.is_dir or not node.downloadable:
        return False
    remote = node.meta.get("remote_file")
    return isinstance(remote, Mapping) and bool(remote.get("url"))


def _resolve_single_attachment(
    node: VfsNode,
    *,
    cached_children: Sequence[VfsNode] | None = None,
) -> tuple[VfsNode | None, str | None]:
    """Return ``(single_file_node, message)`` for a Rich Detail folder."""
    children = list(cached_children) if cached_children is not None else list(node.load_children())
    files = [child for child in children if _is_local_openable_file(child)]
    if not files:
        return (None, "No downloadable attachments; press o for browser.")
    if len(files) > 1:
        return (None, f"{len(files)} attachments; press Enter to choose.")
    return (files[0], None)


def _find_preview_temp_hit(temp_cache: PreviewTempCache, url: str) -> Path | None:
    """Return an existing temp-cached preview file for *url* across all preview key prefixes."""
    for key in (url, f"img:{url}", f"office:{url}", f"arc:{url}"):
        hit = temp_cache.get_existing(key)
        if hit is not None:
            return hit
    return None


def decide_copy_mode(
    node: VfsNode,
    config: BrowseCopyConfig,
    *,
    reverse: bool = False,
) -> tuple[str, str | None]:
    """Return ``(mode, error)`` where *mode* is ``"content"``, ``"file"``, or ``"error"``."""
    if node.is_dir:
        return ("error", "Cannot copy a folder; open it or press d to download.")
    remote = node.meta.get("remote_file")
    if not isinstance(remote, Mapping) or not remote.get("url"):
        return ("content", None)
    if not node.downloadable:
        reason = node.meta.get("skipped_reason") or "not downloadable"
        return ("error", f"Cannot copy: {reason}")

    filename = str(remote.get("filename") or node.label)
    mimetype = str(remote.get("mimetype") or "")
    ext = Path(filename).suffix.lower()
    is_text = is_text_previewable(filename, mimetype)
    is_pdf = is_pdf_filename(filename, mimetype)
    ext_rule = config.ext_rules.get(ext)

    if ext_rule is not None:
        default_mode = ext_rule
        supports_content = is_text or is_pdf or (ext_rule == "content")
    elif is_text:
        default_mode = config.text_default
        supports_content = True
    elif is_pdf:
        default_mode = "file"
        supports_content = True
    else:
        default_mode = "file"
        supports_content = False

    if not supports_content:
        return ("file", None)
    if reverse:
        return ("file" if default_mode == "content" else "content", None)
    return (default_mode, None)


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
        caps: TerminalCapabilities | None = None,
        copy_config: BrowseCopyConfig | None = None,
        staging_cache: ClipboardStagingCache | None = None,
        open_cache: ClipboardStagingCache | None = None,
        preview_debounce: float = 0.08,
        preload_debounce: float = 0.25,
        on_dirty: Callable[[], None] | None = None,
    ) -> None:
        self._client = client
        self._on_dirty = on_dirty
        self._caps: TerminalCapabilities = (
            caps
            if caps is not None
            else TerminalCapabilities(
                color_system=None,
                no_color=True,
                kitty_graphics=False,
                has_pdftoppm=False,
                has_pdftotext=False,
                has_pdfinfo=False,
                has_mutool=False,
                has_chafa=False,
            )
        )
        self._temp_cache = PreviewTempCache()
        self._copy_config = copy_config if copy_config is not None else BrowseCopyConfig()
        self._staging_cache = (
            staging_cache
            if staging_cache is not None
            else ClipboardStagingCache(max_bytes=self._copy_config.cache_bytes)
        )
        self._open_cache = (
            open_cache
            if open_cache is not None
            else ClipboardStagingCache(
                cache_dir=default_open_cache_dir(),
                max_bytes=self._copy_config.cache_bytes,
                read_only=True,
            )
        )
        self._preview_debounce = max(0.0, float(preview_debounce))
        self._preload_debounce = max(0.0, float(preload_debounce))
        self._lock = threading.Lock()
        self._dirty = threading.Event()
        self._stopped = False

        self._dir_queue: queue.Queue[tuple[VfsNode, int, bool] | None] = queue.Queue()
        self._dir_versions: dict[str, int] = {}
        self._dir_results: dict[str, list[VfsNode]] = {}
        self._dir_errors: dict[str, str] = {}
        self._dir_progress: dict[str, str] = {}
        self._dir_inflight: set[str] = set()

        self._prev_cond = threading.Condition(self._lock)
        self._prev_versions: dict[str, int] = {}
        self._prev_results: dict[str, str] = {}
        self._prev_payloads: dict[str, PreviewPayload] = {}
        self._prev_errors: dict[str, str] = {}
        self._prev_inflight: set[str] = set()
        self._desired_preview: tuple[VfsNode, int, bool, float, bool] | None = None

        self._preload_cond = threading.Condition(self._lock)
        self._desired_preload: tuple[list[tuple[str, dict[str, Any]]], float] | None = None

        self._copy_cond = threading.Condition()
        self._copy_gen = 0
        self._copy_inflight = False
        self._desired_copy: (
            tuple[tuple[VfsNode, ...], int, int, str, bool, dict[str, bytes]] | None
        ) = None
        self._copy_events: list[tuple[str | None, StatusKind, _PendingCopyConfirm | None]] = []

        self._open_cond = threading.Condition()
        self._open_inflight = False
        self._desired_open: tuple[Any, ...] | None = None
        self._open_events: list[tuple[str, StatusKind, StatusLevel]] = []

        self._dir_thread = threading.Thread(
            target=self._dir_worker, name="e3-vfs-dir", daemon=True
        )
        self._prev_thread = threading.Thread(
            target=self._preview_worker, name="e3-vfs-preview", daemon=True
        )
        self._preload_thread = threading.Thread(
            target=self._preload_worker, name="e3-vfs-preload", daemon=True
        )
        self._copy_thread = threading.Thread(
            target=self._copy_worker, name="e3-vfs-copy", daemon=True
        )
        self._open_thread = threading.Thread(
            target=self._open_worker, name="e3-vfs-open", daemon=True
        )
        self._dir_thread.start()
        self._prev_thread.start()
        self._preload_thread.start()
        self._copy_thread.start()
        self._open_thread.start()

    def _mark_dirty(self) -> None:
        self._dirty.set()
        if self._on_dirty is not None:
            try:
                self._on_dirty()
            except Exception:
                pass

    def _run_with_refresh(self, refresh: bool, fn: Callable[[], Any]) -> Any:
        if refresh and self._client is not None and hasattr(self._client, "bypass_cache"):
            with self._client.bypass_cache():
                return fn()
        return fn()

    def _collect_replaced_cached_children(
        self,
        prev_entries: Sequence[VfsNode] | None,
        new_entries: Sequence[VfsNode],
    ) -> list[VfsNode]:
        """Collect replaced child nodes that currently have a cached preview (caller holds _lock)."""
        if not prev_entries:
            return []
        prev_by_id = {n.id: n for n in prev_entries}
        return [
            n
            for n in new_entries
            if (old := prev_by_id.get(n.id)) is not None
            and old is not n
            and n.id in self._prev_results
        ]

    @staticmethod
    def _refresh_local_child_previews(
        candidates: Sequence[VfsNode],
    ) -> dict[str, str | None]:
        """Refresh purely local leaf previews outside _lock; mark remote/dir previews None."""
        refreshed: dict[str, str | None] = {}
        for n in candidates:
            if n.preview_loader is not None and not n.meta.get("remote_file"):
                try:
                    refreshed[n.id] = n.load_preview(refresh=True)
                except Exception:
                    refreshed[n.id] = None
            else:
                refreshed[n.id] = None
        return refreshed

    def _apply_replaced_child_previews(
        self,
        prev_entries: Sequence[VfsNode] | None,
        new_entries: Sequence[VfsNode],
        refreshed: Mapping[str, str | None],
    ) -> None:
        """Swap refreshed previews or invalidate stale ones for replaced children (caller holds _lock)."""
        if not prev_entries:
            return
        prev_by_id = {n.id: n for n in prev_entries}
        for n in new_entries:
            old = prev_by_id.get(n.id)
            if old is not None and old is not n:
                refreshed_text = refreshed.get(n.id)
                if refreshed_text is not None:
                    self._prev_results[n.id] = refreshed_text
                    self._prev_payloads.pop(n.id, None)
                    self._prev_errors.pop(n.id, None)
                else:
                    self._prev_results.pop(n.id, None)
                    self._prev_payloads.pop(n.id, None)
                    self._prev_errors.pop(n.id, None)

    def _dir_worker(self) -> None:
        while True:
            item = self._dir_queue.get()
            if item is None:
                return
            with self._lock:
                if self._stopped:
                    return
            node, version, refresh = item

            def _on_progress(
                partial_entries: list[VfsNode] | None,
                progress_msg: str | None,
                _node: VfsNode = node,
                _version: int = version,
            ) -> None:
                refreshed_children: dict[str, str | None] = {}
                if partial_entries is not None:
                    with self._lock:
                        if self._stopped or self._dir_versions.get(_node.id, 0) != _version:
                            return
                        candidates = self._collect_replaced_cached_children(
                            self._dir_results.get(_node.id), partial_entries
                        )
                    if candidates:
                        refreshed_children = self._refresh_local_child_previews(candidates)
                with self._lock:
                    if self._stopped or self._dir_versions.get(_node.id, 0) != _version:
                        return
                    if partial_entries is not None:
                        self._apply_replaced_child_previews(
                            self._dir_results.get(_node.id), partial_entries, refreshed_children
                        )
                        self._dir_results[_node.id] = list(partial_entries)
                        self._dir_errors.pop(_node.id, None)
                        if _node.wants_dir_preview():
                            self._prev_results.pop(_node.id, None)
                            self._prev_errors.pop(_node.id, None)
                    if progress_msg:
                        self._dir_progress[_node.id] = progress_msg
                    else:
                        self._dir_progress.pop(_node.id, None)
                    self._mark_dirty()

            try:
                entries = self._run_with_refresh(
                    refresh,
                    lambda: node.load_children(refresh=refresh, on_progress=_on_progress),
                )
                err: str | None = None
            except E3Error as exc:
                entries = []
                err = str(exc)
            except Exception as exc:  # pragma: no cover - defensive guard
                entries = []
                err = str(exc)
            refreshed_children: dict[str, str | None] = {}
            if err is None:
                with self._lock:
                    if self._dir_versions.get(node.id, 0) == version:
                        candidates = self._collect_replaced_cached_children(
                            self._dir_results.get(node.id), entries
                        )
                    else:
                        candidates = []
                if candidates:
                    refreshed_children = self._refresh_local_child_previews(candidates)
            with self._lock:
                if self._dir_versions.get(node.id, 0) == version:
                    self._dir_inflight.discard(node.id)
                    self._dir_progress.pop(node.id, None)
                    if err is not None:
                        self._dir_errors[node.id] = err
                        self._dir_results.pop(node.id, None)
                    else:
                        self._apply_replaced_child_previews(
                            self._dir_results.get(node.id), entries, refreshed_children
                        )
                        self._dir_results[node.id] = entries
                        self._dir_errors.pop(node.id, None)
                    if node.wants_dir_preview():
                        self._prev_results.pop(node.id, None)
                        self._prev_errors.pop(node.id, None)
                    self._mark_dirty()
                self._preload_cond.notify()

    def _preview_worker(self) -> None:
        while True:
            with self._prev_cond:
                while not self._stopped and self._desired_preview is None:
                    self._prev_cond.wait()
                if self._stopped:
                    return
                node, version, refresh, requested_at, force_dir = self._desired_preview  # type: ignore[misc]
                wait = self._preview_debounce - (time.monotonic() - requested_at)
                if wait > 0:
                    self._prev_cond.wait(timeout=wait)
                    continue
                self._desired_preview = None
                if self._prev_versions.get(node.id, 0) != version:
                    continue
                dir_version = self._dir_versions.get(node.preview_dir_target().id, 0)
                self._prev_inflight.add(node.id)
            can_dir = self._can_dir_preview(node)
            is_dir_preview = node.wants_dir_preview() or (force_dir and can_dir)
            dir_target = node.preview_dir_target() if is_dir_preview else node
            loaded_entries: list[VfsNode] | None = None
            payload: PreviewPayload | None = None
            try:
                if is_dir_preview:
                    cached_entries: list[VfsNode] | None = None
                    if not refresh:
                        with self._lock:
                            if (
                                dir_target.id in self._dir_results
                                and dir_target.id not in self._dir_inflight
                            ):
                                cached_entries = list(self._dir_results[dir_target.id])
                    if cached_entries is not None:
                        loaded_entries = cached_entries
                    else:

                        def _on_preview_progress(
                            partial_entries: list[VfsNode] | None,
                            progress_msg: str | None,
                            _node: VfsNode = node,
                            _dir_target: VfsNode = dir_target,
                            _version: int = version,
                            _dir_version: int = dir_version,
                        ) -> None:
                            text_snap = (
                                format_dir_preview(_node, partial_entries)
                                if partial_entries is not None
                                else None
                            )
                            refreshed_children: dict[str, str | None] = {}
                            if partial_entries is not None:
                                with self._lock:
                                    if self._stopped or self._prev_versions.get(_node.id, 0) != _version:
                                        return
                                    if (
                                        self._dir_versions.get(_dir_target.id, 0) == _dir_version
                                        and _dir_target.id not in self._dir_inflight
                                    ):
                                        candidates = self._collect_replaced_cached_children(
                                            self._dir_results.get(_dir_target.id), partial_entries
                                        )
                                    else:
                                        candidates = []
                                if candidates:
                                    refreshed_children = self._refresh_local_child_previews(candidates)
                            with self._lock:
                                if self._stopped or self._prev_versions.get(_node.id, 0) != _version:
                                    return
                                if text_snap is not None:
                                    self._prev_results[_node.id] = text_snap
                                    self._prev_errors.pop(_node.id, None)
                                if (
                                    self._dir_versions.get(_dir_target.id, 0) == _dir_version
                                    and _dir_target.id not in self._dir_inflight
                                ):
                                    if partial_entries is not None:
                                        self._apply_replaced_child_previews(
                                            self._dir_results.get(_dir_target.id),
                                            partial_entries,
                                            refreshed_children,
                                        )
                                        self._dir_results[_dir_target.id] = list(partial_entries)
                                        self._dir_errors.pop(_dir_target.id, None)
                                    if progress_msg:
                                        self._dir_progress[_dir_target.id] = progress_msg
                                    else:
                                        self._dir_progress.pop(_dir_target.id, None)
                                self._mark_dirty()

                        loaded_entries = list(
                            self._run_with_refresh(
                                refresh,
                                lambda: dir_target.load_children(
                                    refresh=refresh, on_progress=_on_preview_progress
                                ),
                            )
                        )
                    text = format_dir_preview(node, loaded_entries)
                else:
                    text = self._run_with_refresh(
                        refresh, lambda: node.load_preview(refresh=refresh)
                    )
                    remote_meta = node.meta.get("remote_file")
                    if remote_meta and self._client is not None:
                        payload = load_remote_file_preview(
                            self._client,
                            remote_meta,
                            fallback_md=text,
                            temp_cache=self._temp_cache,
                            caps=self._caps,
                            refresh=refresh,
                        )
                        text = payload.text
                err: str | None = None
            except E3Error as exc:
                text = ""
                err = f"Preview unavailable: {exc}"
            except Exception as exc:  # pragma: no cover - defensive guard
                text = ""
                err = f"Preview unavailable: {exc}"
            refreshed_children: dict[str, str | None] = {}
            if err is None and is_dir_preview and loaded_entries is not None:
                with self._lock:
                    if (
                        self._prev_versions.get(node.id, 0) == version
                        and self._dir_versions.get(dir_target.id, 0) == dir_version
                        and dir_target.id not in self._dir_inflight
                    ):
                        candidates = self._collect_replaced_cached_children(
                            self._dir_results.get(dir_target.id), loaded_entries
                        )
                    else:
                        candidates = []
                if candidates:
                    refreshed_children = self._refresh_local_child_previews(candidates)
            with self._lock:
                if self._prev_versions.get(node.id, 0) == version:
                    self._prev_inflight.discard(node.id)
                    if err is not None:
                        self._prev_errors[node.id] = err
                        self._prev_results.pop(node.id, None)
                        self._prev_payloads.pop(node.id, None)
                        if (
                            is_dir_preview
                            and self._dir_versions.get(dir_target.id, 0) == dir_version
                            and dir_target.id not in self._dir_inflight
                        ):
                            self._dir_progress.pop(dir_target.id, None)
                    else:
                        self._prev_results[node.id] = text
                        if payload is not None:
                            self._prev_payloads[node.id] = payload
                        else:
                            self._prev_payloads.pop(node.id, None)
                        self._prev_errors.pop(node.id, None)
                        if (
                            is_dir_preview
                            and self._dir_versions.get(dir_target.id, 0) == dir_version
                            and dir_target.id not in self._dir_inflight
                        ):
                            self._dir_progress.pop(dir_target.id, None)
                            if loaded_entries is not None:
                                self._apply_replaced_child_previews(
                                    self._dir_results.get(dir_target.id),
                                    loaded_entries,
                                    refreshed_children,
                                )
                                self._dir_results[dir_target.id] = loaded_entries
                                self._dir_errors.pop(dir_target.id, None)
                    self._mark_dirty()
                self._preload_cond.notify()

            # Stage 2: progressively hydrate inline images referenced in Markdown previews.
            if (
                err is None
                and not is_dir_preview
                and self._client is not None
                and (payload is None or payload.mode == "markdown")
                and detect_image_preview_level(self._caps) != "basic"
                and text
            ):
                img_urls = extract_markdown_image_urls(text)
                if img_urls:
                    cached_imgs: dict[str, HydratedImage] = {}
                    for img_url in img_urls:
                        existing = self._temp_cache.get_existing(f"img:{img_url}")
                        if existing is not None:
                            try:
                                meta = inspect_image_basic(
                                    existing.read_bytes(), filename=existing.name
                                )
                            except OSError:
                                meta = {}
                            cached_imgs[img_url] = HydratedImage(path=existing, meta=meta)
                    if cached_imgs:
                        base_badge = payload.badge if payload is not None else ""
                        with self._lock:
                            if not self._stopped and self._prev_versions.get(node.id, 0) == version:
                                self._prev_payloads[node.id] = PreviewPayload(
                                    text=text,
                                    mode="markdown",
                                    badge=base_badge,
                                    inline_images=dict(cached_imgs),
                                )
                                self._mark_dirty()
                    needs_fetch = refresh or len(cached_imgs) < len(img_urls)
                    if needs_fetch:
                        base_url = str(getattr(self._client, "base_url", "") or "")
                        def _should_continue(_nid: str = node.id, _ver: int = version) -> bool:
                            return not self._stopped and self._prev_versions.get(_nid, 0) == _ver

                        inline_imgs = fetch_markdown_inline_images(
                            self._client,
                            text,
                            temp_cache=self._temp_cache,
                            base_url=base_url,
                            refresh=refresh,
                            should_continue=_should_continue,
                        )
                        if inline_imgs:
                            base_badge = payload.badge if payload is not None else ""
                            with self._lock:
                                if not self._stopped and self._prev_versions.get(node.id, 0) == version:
                                    self._prev_payloads[node.id] = PreviewPayload(
                                        text=text,
                                        mode="markdown",
                                        badge=base_badge,
                                        inline_images=inline_imgs,
                                    )
                                    self._mark_dirty()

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

    def _emit_copy_event(
        self,
        gen: int,
        status: str | None,
        confirm: _PendingCopyConfirm | None = None,
        *,
        kind: StatusKind = "sticky",
    ) -> None:
        with self._copy_cond:
            if not self._stopped and self._copy_gen == gen:
                self._copy_events.append((status, kind, confirm))
                self._mark_dirty()

    def _copy_worker(self) -> None:
        self._staging_cache.prune_stale()
        while True:
            with self._copy_cond:
                while not self._stopped and self._desired_copy is None:
                    self._copy_cond.wait()
                if self._stopped:
                    return
                nodes, gen, max_file_bytes, note_prefix, allow_evict, prefetched_map = self._desired_copy  # type: ignore[misc]
                self._desired_copy = None
                if self._copy_gen != gen:
                    continue
                self._copy_inflight = True
            try:
                self._execute_files_copy(
                    nodes,
                    gen=gen,
                    max_file_bytes=max_file_bytes,
                    note_prefix=note_prefix,
                    allow_evict_protected=allow_evict,
                    prefetched_map=prefetched_map,
                )
            finally:
                with self._copy_cond:
                    if self._copy_gen == gen:
                        self._copy_inflight = False
                        self._mark_dirty()

    def _execute_files_copy(
        self,
        nodes: Sequence[VfsNode],
        *,
        gen: int,
        max_file_bytes: int,
        note_prefix: str,
        allow_evict_protected: bool,
        prefetched_map: Mapping[str, bytes],
    ) -> None:
        staged_paths: list[Path] = []
        collected_bytes: dict[str, bytes] = dict(prefetched_map)
        try:
            for node in nodes:
                with self._copy_cond:
                    if self._stopped or self._copy_gen != gen:
                        return
                remote = node.meta.get("remote_file")
                if not isinstance(remote, Mapping) or not remote.get("url"):
                    self._emit_copy_event(
                        gen,
                        f"{note_prefix}No remote file to copy for {node.label}.",
                        kind="light",
                    )
                    return
                url = str(remote["url"])
                filename = str(remote.get("filename") or node.label)

                existing = self._staging_cache.get_existing(url, filename)
                staged_path: Path | None = existing
                data_for_confirm: bytes | None = collected_bytes.get(url)

                if staged_path is None:
                    preview_hit = (
                        _find_preview_temp_hit(self._temp_cache, url)
                        if data_for_confirm is None
                        else None
                    )
                    if preview_hit is not None:
                        preview_size = preview_hit.stat().st_size
                        if preview_size > max_file_bytes:
                            self._emit_copy_event(
                                gen,
                                (
                                    f"File exceeds {max_file_bytes // (1024 * 1024)} MB clipboard limit;"
                                    " press d to download."
                                ),
                            )
                            return
                        if preview_size > self._staging_cache.max_bytes:
                            self._emit_copy_event(
                                gen,
                                (
                                    f"File exceeds {self._staging_cache.max_bytes // (1024 * 1024)} MB"
                                    " clipboard cache limit; tune E3_COPY_CACHE_MB or press d."
                                ),
                            )
                            return
                        staged_path, protected = self._staging_cache.stage_from_file(
                            preview_hit,
                            cache_key=url,
                            filename=filename,
                            allow_evict_protected=allow_evict_protected,
                        )
                        if protected:
                            names = tuple(e.file_path.name for e in protected)
                            self._emit_copy_event(
                                gen,
                                None,
                                _PendingCopyConfirm(
                                    node=nodes[0],
                                    evict_names=names,
                                    note_prefix=note_prefix,
                                    staged_bytes=None,
                                    nodes=tuple(nodes),
                                    staged_bytes_map=tuple(collected_bytes.items()),
                                ),
                            )
                            return
                    else:
                        if data_for_confirm is None:
                            if self._client is None:
                                self._emit_copy_event(
                                    gen,
                                    f"{note_prefix}No client available to fetch file.",
                                    kind="light",
                                )
                                return
                            data_for_confirm = self._client.fetch_bytes(url, max_bytes=max_file_bytes)
                            collected_bytes[url] = data_for_confirm
                        if len(data_for_confirm) > self._staging_cache.max_bytes:
                            self._emit_copy_event(
                                gen,
                                (
                                    f"File exceeds {self._staging_cache.max_bytes // (1024 * 1024)} MB"
                                    " clipboard cache limit; tune E3_COPY_CACHE_MB or press d."
                                ),
                            )
                            return
                        staged_path, protected = self._staging_cache.stage_bytes(
                            data_for_confirm,
                            cache_key=url,
                            filename=filename,
                            allow_evict_protected=allow_evict_protected,
                        )
                        if protected:
                            names = tuple(e.file_path.name for e in protected)
                            self._emit_copy_event(
                                gen,
                                None,
                                _PendingCopyConfirm(
                                    node=nodes[0],
                                    evict_names=names,
                                    note_prefix=note_prefix,
                                    staged_bytes=data_for_confirm if len(nodes) == 1 else None,
                                    nodes=tuple(nodes),
                                    staged_bytes_map=tuple(collected_bytes.items()),
                                ),
                            )
                            return
                if staged_path is not None:
                    staged_paths.append(staged_path)
        except E3Error as exc:
            if getattr(exc, "errorcode", None) == "toolarge":
                self._emit_copy_event(
                    gen,
                    (
                        f"File exceeds {max_file_bytes // (1024 * 1024)} MB clipboard limit;"
                        " press d to download."
                    ),
                )
            else:
                self._emit_copy_event(gen, f"{note_prefix}Copy failed: {exc}")
            return
        except OSError as exc:
            self._emit_copy_event(gen, f"{note_prefix}Copy failed: {exc}")
            return

        with self._copy_cond:
            if self._stopped or self._copy_gen != gen:
                return
        if not staged_paths:
            return
        clip_res = copy_files(staged_paths)
        self._emit_copy_event(gen, f"{note_prefix}{clip_res.message}")

    def submit_files_copy(
        self,
        nodes: Sequence[VfsNode],
        *,
        max_file_bytes: int,
        note_prefix: str = "",
        allow_evict_protected: bool = False,
        prefetched_map: Mapping[str, bytes] | None = None,
    ) -> None:
        if not nodes:
            return
        with self._copy_cond:
            if self._stopped:
                return
            self._copy_gen += 1
            self._desired_copy = (
                tuple(nodes),
                self._copy_gen,
                max_file_bytes,
                note_prefix,
                allow_evict_protected,
                dict(prefetched_map) if prefetched_map else {},
            )
            self._copy_cond.notify()
            self._mark_dirty()

    def submit_file_copy(
        self,
        node: VfsNode,
        *,
        max_file_bytes: int,
        note_prefix: str = "",
        allow_evict_protected: bool = False,
        prefetched_bytes: bytes | None = None,
    ) -> None:
        prefetched_map: dict[str, bytes] = {}
        if prefetched_bytes is not None:
            remote = node.meta.get("remote_file")
            if isinstance(remote, Mapping) and remote.get("url"):
                prefetched_map[str(remote["url"])] = prefetched_bytes
        self.submit_files_copy(
            [node],
            max_file_bytes=max_file_bytes,
            note_prefix=note_prefix,
            allow_evict_protected=allow_evict_protected,
            prefetched_map=prefetched_map,
        )

    def consume_copy_events(self) -> list[tuple[str | None, StatusKind, _PendingCopyConfirm | None]]:
        with self._copy_cond:
            if not self._copy_events:
                return []
            events = list(self._copy_events)
            self._copy_events.clear()
            return events

    def submit_browser_open(
        self,
        url: str,
        *,
        base_url: str,
        client: Any,
        opener: Callable[[str], tuple[bool, str]],
        cooldown_sec: float,
        state_path: Path | None = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        with self._open_cond:
            if self._stopped:
                return
            self._desired_open = (
                "browser",
                url,
                base_url,
                client,
                opener,
                cooldown_sec,
                state_path,
                now_fn,
            )
            self._open_cond.notify()

    def submit_local_file_open(
        self,
        node: VfsNode,
        *,
        max_file_bytes: int,
        opener: Callable[[Path], tuple[bool, str]] | None = None,
    ) -> None:
        with self._open_cond:
            if self._stopped:
                return
            self._desired_open = ("local_file", node, max_file_bytes, opener)
            self._open_cond.notify()

    def consume_open_events(self) -> list[tuple[str, StatusKind, StatusLevel]]:
        with self._open_cond:
            if not self._open_events:
                return []
            events = list(self._open_events)
            self._open_events.clear()
            return events

    def _execute_local_file_open(
        self,
        node: VfsNode,
        *,
        max_file_bytes: int,
        opener: Callable[[Path], tuple[bool, str]] | None = None,
    ) -> tuple[str, StatusKind, StatusLevel]:
        if _is_rich_attachment_dir(node):
            with self._lock:
                cached = self._dir_results.get(node.id)
                cached_children = list(cached) if cached is not None else None
            try:
                resolved_file, resolve_msg = _resolve_single_attachment(
                    node, cached_children=cached_children
                )
            except E3Error as exc:
                return (f"Open failed: {exc}", "sticky", "error")
            if resolved_file is None:
                return (
                    resolve_msg or "No downloadable attachments; press o for browser.",
                    "light",
                    "normal",
                )
            node = resolved_file
        remote = node.meta.get("remote_file")
        if not isinstance(remote, Mapping) or not remote.get("url"):
            return ("No remote file to open locally; press o for browser.", "light", "normal")
        size_raw = remote.get("size")
        size = int(size_raw) if isinstance(size_raw, int) and size_raw > 0 else None
        if size is not None and size > max_file_bytes:
            return (
                f"File too large (> {max_file_bytes // (1024 * 1024)} MB); press d to download.",
                "sticky",
                "normal",
            )
        url = str(remote["url"])
        filename = str(remote.get("filename") or node.label)
        effective_opener = open_path if opener is None else opener

        try:
            staged_path = self._open_cache.get_existing(url, filename)
            if staged_path is None:
                clip_hit = self._staging_cache.get_existing(url, filename)
                source_hit = (
                    clip_hit
                    if clip_hit is not None
                    else _find_preview_temp_hit(self._temp_cache, url)
                )
                if source_hit is not None:
                    src_size = source_hit.stat().st_size
                    if src_size > max_file_bytes:
                        return (
                            f"File too large (> {max_file_bytes // (1024 * 1024)} MB); press d to download.",
                            "sticky",
                            "normal",
                        )
                    if src_size > self._open_cache.max_bytes:
                        return (
                            f"File exceeds {self._open_cache.max_bytes // (1024 * 1024)} MB cache limit;"
                            " tune E3_COPY_CACHE_MB or press d.",
                            "sticky",
                            "normal",
                        )
                    staged_path, _ = self._open_cache.stage_from_file(
                        source_hit,
                        cache_key=url,
                        filename=filename,
                        allow_evict_protected=True,
                    )
                else:
                    if self._client is None:
                        return ("No client available to fetch file.", "light", "error")
                    data = self._client.fetch_bytes(url, max_bytes=max_file_bytes)
                    if len(data) > self._open_cache.max_bytes:
                        return (
                            f"File exceeds {self._open_cache.max_bytes // (1024 * 1024)} MB cache limit;"
                            " tune E3_COPY_CACHE_MB or press d.",
                            "sticky",
                            "normal",
                        )
                    staged_path, _ = self._open_cache.stage_bytes(
                        data,
                        cache_key=url,
                        filename=filename,
                        allow_evict_protected=True,
                    )
        except E3Error as exc:
            if getattr(exc, "errorcode", None) == "toolarge":
                return (
                    f"File too large (> {max_file_bytes // (1024 * 1024)} MB); press d to download.",
                    "sticky",
                    "normal",
                )
            return (f"Open failed: {exc}", "sticky", "error")
        except OSError as exc:
            return (f"Open failed: {exc}", "sticky", "error")

        if staged_path is None:
            return ("Open failed: could not stage file.", "sticky", "error")
        ok, msg = effective_opener(staged_path)
        if ok:
            return (f"Opened {staged_path.name} (read-only; press d to save)", "sticky", "normal")
        return (msg, "light", "error")

    def _open_worker(self) -> None:
        self._open_cache.prune_stale()
        while True:
            with self._open_cond:
                while self._desired_open is None and not self._stopped:
                    self._open_cond.wait()
                if self._stopped:
                    return
                req = self._desired_open
                self._desired_open = None
                self._open_inflight = True
            assert req is not None
            kind_tag = req[0]
            status_kind: StatusKind
            level: StatusLevel
            if kind_tag == "local_file":
                _, node, max_file_bytes, local_opener = req
                msg, status_kind, level = self._execute_local_file_open(
                    node, max_file_bytes=max_file_bytes, opener=local_opener
                )
            else:
                _, url, base_url, client, opener, cooldown_sec, state_path, now_fn = req
                status_kind = "light"
                level = "normal"
                try:
                    _ok, msg, level = _open_url_with_autologin(
                        url,
                        base_url=base_url,
                        client=client,
                        opener=opener,
                        cooldown_sec=cooldown_sec,
                        state_path=state_path,
                        now_fn=now_fn,
                    )
                except Exception:
                    ok, fallback_msg = opener(url)
                    msg = fallback_msg
                    level = "normal" if ok else "error"
            with self._open_cond:
                self._open_inflight = False
                self._open_events.append((msg, status_kind, level))
            self._mark_dirty()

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
            if self._stopped:
                return
            self._desired_preload = (deduped, time.monotonic())
            self._preload_cond.notify()

    def notify_revalidated(self) -> None:
        self._mark_dirty()

    def get_children_state(self, node: VfsNode) -> tuple[LoaderState, list[VfsNode], str | None]:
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
                if self._stopped:
                    return ("loading", [], None)
                version = self._dir_versions.get(node.id, 0)
                self._dir_inflight.add(node.id)
                self._dir_queue.put((node, version, False))
            return ("loading", [], None)

    def request_children(self, node: VfsNode, *, refresh: bool = True) -> None:
        if not node.is_dir or node.children_loader is None:
            return
        with self._lock:
            if self._stopped:
                return
            version = self._dir_versions.get(node.id, 0) + 1
            self._dir_versions[node.id] = version
            self._dir_results.pop(node.id, None)
            self._dir_errors.pop(node.id, None)
            self._dir_progress.pop(node.id, None)
            if node.wants_dir_preview():
                self._prev_results.pop(node.id, None)
                self._prev_errors.pop(node.id, None)
            self._dir_inflight.add(node.id)
            self._dir_queue.put((node, version, refresh))
            self._mark_dirty()

    @staticmethod
    def _can_dir_preview(node: VfsNode) -> bool:
        if node.preview_loader is not None:
            return False
        dir_target = node.preview_dir_target()
        return bool(dir_target.is_dir and dir_target.children_loader is not None)

    def get_preview_state(self, node: VfsNode) -> tuple[LoaderState, str]:
        wants_dir = node.wants_dir_preview()
        can_dir = self._can_dir_preview(node)
        if node.preview_loader is None and not wants_dir and not can_dir:
            return ("ready", node.default_preview())
        with self._prev_cond:
            if node.id in self._prev_results:
                return ("ready", self._prev_results[node.id])
            if node.id in self._prev_errors:
                return ("error", self._prev_errors[node.id])
            if wants_dir or can_dir:
                dir_target = node.preview_dir_target()
                if dir_target.id in self._dir_results:
                    text = format_dir_preview(node, self._dir_results[dir_target.id])
                    if dir_target.id not in self._dir_inflight and node.id not in self._prev_inflight:
                        self._prev_results[node.id] = text
                    return ("ready", text)
                if (
                    dir_target._children_cache is not None
                    and dir_target.id not in self._dir_inflight
                    and node.id not in self._prev_inflight
                ):
                    text = format_dir_preview(node, dir_target._children_cache)
                    self._prev_results[node.id] = text
                    return ("ready", text)
                if dir_target.id in self._dir_errors and dir_target.id not in self._dir_inflight:
                    return ("error", f"Preview unavailable: {self._dir_errors[dir_target.id]}")
                if dir_target.id in self._dir_inflight:
                    return ("loading", "")
                if not wants_dir:
                    if node.id in self._prev_inflight:
                        return ("loading", "")
                    return ("ready", node.default_preview())
            elif node._preview_cache is not None and node.id not in self._prev_inflight:
                return ("ready", node._preview_cache)
            if node.id not in self._prev_inflight:
                if self._stopped:
                    return ("loading", "")
                if self._desired_preview is None or self._desired_preview[0].id != node.id:
                    version = self._prev_versions.get(node.id, 0)
                    self._desired_preview = (node, version, False, time.monotonic(), False)
                    self._prev_cond.notify()
            return ("loading", "")

    def get_preview_payload(self, node: VfsNode) -> PreviewPayload | None:
        with self._prev_cond:
            return self._prev_payloads.get(node.id)

    def get_dir_progress(self, node: VfsNode) -> str | None:
        with self._lock:
            return self._dir_progress.get(node.id) or self._dir_progress.get(
                node.preview_dir_target().id
            )

    def get_preview_dir_children(self, node: VfsNode) -> list[VfsNode] | None:
        if not self._can_dir_preview(node):
            return None
        dir_target = node.preview_dir_target()
        with self._prev_cond:
            if dir_target.id in self._dir_results:
                return list(self._dir_results[dir_target.id])
            if (
                dir_target._children_cache is not None
                and dir_target.id not in self._dir_inflight
                and node.id not in self._prev_inflight
            ):
                return list(dir_target._children_cache)
            return None

    def request_preview(
        self, node: VfsNode, *, refresh: bool = True, force_dir: bool = False
    ) -> None:
        wants_dir = node.wants_dir_preview()
        can_dir = self._can_dir_preview(node)
        is_dir_req = wants_dir or (force_dir and can_dir)
        if node.preview_loader is None and not is_dir_req:
            return
        with self._prev_cond:
            if self._stopped:
                return
            version = self._prev_versions.get(node.id, 0) + 1
            self._prev_versions[node.id] = version
            self._prev_results.pop(node.id, None)
            self._prev_payloads.pop(node.id, None)
            self._prev_errors.pop(node.id, None)
            self._prev_inflight.discard(node.id)
            if is_dir_req and refresh:
                dir_target = node.preview_dir_target()
                self._dir_versions[dir_target.id] = self._dir_versions.get(dir_target.id, 0) + 1
                self._dir_results.pop(dir_target.id, None)
                self._dir_errors.pop(dir_target.id, None)
                self._dir_progress.pop(dir_target.id, None)
                self._dir_inflight.discard(dir_target.id)
            self._desired_preview = (node, version, refresh, time.monotonic(), force_dir)
            self._prev_cond.notify()
            self._mark_dirty()

    def has_active_loads(self) -> bool:
        with self._lock:
            if self._dir_inflight or self._prev_inflight or self._desired_preview is not None:
                return True
        with self._copy_cond:
            if self._copy_inflight or self._desired_copy is not None:
                return True
        with self._open_cond:
            return bool(self._open_inflight or self._desired_open is not None)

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
        with self._copy_cond:
            self._desired_copy = None
            self._copy_gen += 1
            self._copy_cond.notify_all()
        with self._open_cond:
            self._desired_open = None
            self._open_cond.notify_all()
        while True:
            try:
                self._dir_queue.get_nowait()
            except queue.Empty:
                break
        self._dir_queue.put(None)
        current = threading.current_thread()
        deadline = time.monotonic() + 2.0
        for thread in (
            self._dir_thread,
            self._prev_thread,
            self._preload_thread,
            self._copy_thread,
            self._open_thread,
        ):
            if thread is not current and thread.is_alive():
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    thread.join(timeout=remaining)
        self._temp_cache.close()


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


@dataclass
class _CursorMemory:
    node_id: str | None = None
    cursor: int = 0
    scroll: int = 0


@dataclass
class _Frame:
    node: VfsNode
    cursor: int = 0
    scroll: int = 0
    filter_query: str = ""
    anchor_id: str | None = None
    pre_filter_anchor_id: str | None = None
    pre_filter_cursor: int = 0
    pre_filter_scroll: int = 0
    highlight_ids: frozenset[str] = field(default_factory=frozenset)


@dataclass
class BrowserState:
    """Pure, testable navigation and selection state for the interactive browser."""

    root: VfsNode
    output_dir: Path = field(default_factory=lambda: _DEFAULT_DOWNLOAD_DIR)
    stack: list[_Frame] = field(default_factory=list)
    selected: dict[str, VfsNode] = field(default_factory=dict)
    filtering: bool = False
    preview_scroll: int = 0
    pdf_page: int = 1
    wide_preview: bool = False
    raw_preview: bool = False
    show_help: bool = False
    help_scroll: int = 0
    status: str = ""
    status_kind: StatusKind = "light"
    status_level: StatusLevel = "normal"
    status_tag: StatusTag | None = None
    status_set_at: float | None = None
    update_notice: str | None = None
    pending_action: str | None = None
    copy_config: BrowseCopyConfig = field(default_factory=BrowseCopyConfig)
    pending_copy_confirm: _PendingCopyConfirm | None = None
    pending_quit_confirm: bool = False
    download_confirm: DownloadConfirmState | None = None
    show_downloads: bool = False
    downloads_cursor: int = 0
    downloads_scroll: int = 0
    download_manager: DownloadManager | None = field(default=None, repr=False)
    _downloads_badge_seen: bool = False
    base_url: str = ""
    link_mode: LinkMode | None = None
    link_cursor: int = 0
    link_list_cursor: int = 0
    link_list_scroll: int = 0
    _link_auto_expanded: bool = False
    _link_scroll_needed: bool = False
    _preview_links: list[_PreviewLink] = field(default_factory=list, repr=False)
    _unique_links: list[_UniqueLink] = field(default_factory=list, repr=False)
    _visible_link_hints: dict[str, int] = field(default_factory=dict, repr=False)
    _last_term_w: int = 120
    _last_inner_h: int = 16
    _last_preview_max_scroll: int | None = None
    _last_help_max_scroll: int = 0
    _last_preview_node_id: str | None = None
    _preview_links_synced_key: tuple[str, bool, int] | None = None
    loader: _AsyncVfsLoader | None = field(default=None, repr=False)
    spinner_tick: int = 0
    _clock: Callable[[], float] = field(default=time.monotonic, repr=False)
    _entries_cache: dict[str, list[VfsNode]] = field(default_factory=dict, repr=False)
    _errors: dict[str, str] = field(default_factory=dict, repr=False)
    _cursor_history: dict[str, _CursorMemory] = field(default_factory=dict, repr=False)
    _refresh_anchor_id: str | None = field(default=None, repr=False)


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

    def set_status(
        self,
        message: str,
        *,
        kind: StatusKind = "light",
        level: StatusLevel = "normal",
        tag: StatusTag | None = None,
    ) -> None:
        """Set status text with lifecycle *kind*, *level*, and optional semantic *tag*."""
        if not message:
            self.clear_status()
            return
        self.status = message
        self.status_kind = kind
        self.status_level = level
        self.status_tag = tag
        self.status_set_at = self._clock()

    def clear_status(self) -> None:
        """Clear the active status message and its lifecycle metadata."""
        self.status = ""
        self.status_kind = "light"
        self.status_level = "normal"
        self.status_tag = None
        self.status_set_at = None

    def expire_status(self, *, on_keypress: bool = False) -> bool:
        """Clear the status message if its lifecycle window has elapsed."""
        if not self.status or self.status_kind == "busy":
            return False
        if self.status_set_at is None:
            self.status_set_at = self._clock()
            return False
        age = self._clock() - self.status_set_at
        if self.status_kind == "light":
            if age >= _STATUS_LIGHT_TTL:
                self.clear_status()
                return True
        elif age >= _STATUS_STICKY_MAX_TTL or (on_keypress and age >= _STATUS_LIGHT_TTL):
            self.clear_status()
            return True
        return False

    def _clear_completed_refresh_status(self) -> None:
        if self.status_tag != "refresh" or self.loader is None:
            return
        if hasattr(self.loader, "has_active_loads"):
            if not self.loader.has_active_loads():
                self.clear_status()
            return
        status, _, _ = self.loader.get_children_state(self.current_node)
        if status != "loading":
            self.clear_status()

    def apply_frame_feedback(self, fb: _FrameLayoutFeedback) -> None:
        """Apply layout/reconcile feedback produced by read-only :func:`_build_frame_rows`."""
        self._last_term_w = fb.last_term_w
        self._last_inner_h = fb.last_inner_h
        self._last_preview_node_id = fb.last_preview_node_id
        if fb.clear_status:
            self.clear_status()
        elif fb.update_status_set_at:
            self.status_set_at = fb.status_set_at
        if fb.exit_link_mode:
            self.exit_link_mode()
        if fb.link_cursor is not None:
            self.link_cursor = fb.link_cursor
        if fb.link_list_cursor is not None:
            self.link_list_cursor = fb.link_list_cursor
        if fb.link_list_scroll is not None:
            self.link_list_scroll = fb.link_list_scroll
        if fb.link_scroll_needed is not None:
            self._link_scroll_needed = fb.link_scroll_needed
        if fb.preview_links is not None:
            self._preview_links = list(fb.preview_links)
        if fb.unique_links is not None:
            self._unique_links = list(fb.unique_links)
        if fb.visible_link_hints is not None:
            self._visible_link_hints = dict(fb.visible_link_hints)
        if fb.update_preview_links_synced_key:
            self._preview_links_synced_key = fb.preview_links_synced_key
        if fb.update_last_preview_max_scroll:
            self._last_preview_max_scroll = fb.last_preview_max_scroll
        if fb.preview_scroll is not None:
            self.preview_scroll = fb.preview_scroll
        if fb.pdf_page is not None:
            self.pdf_page = fb.pdf_page
        if fb.last_help_max_scroll is not None:
            self._last_help_max_scroll = fb.last_help_max_scroll
        if fb.help_scroll is not None:
            self.help_scroll = fb.help_scroll
        if fb.downloads_cursor is not None:
            self.downloads_cursor = fb.downloads_cursor
        if fb.downloads_scroll is not None:
            self.downloads_scroll = fb.downloads_scroll
        if fb.frame_cursor is not None:
            self.frame.cursor = fb.frame_cursor
        if fb.frame_scroll is not None:
            self.frame.scroll = fb.frame_scroll
        if fb.update_frame_anchor_id:
            self.frame.anchor_id = fb.frame_anchor_id

    def current_dir_progress(self, *, target: VfsNode | None = None) -> str | None:
        if self.loader is None or not hasattr(self.loader, "get_dir_progress"):
            return None
        prog = self.loader.get_dir_progress(self.current_node)
        if prog:
            return str(prog)
        node = target if target is not None else self.highlighted
        if node is not None:
            prog = self.loader.get_dir_progress(node)
            if prog:
                return str(prog)
        return None

    def is_loading_entries(self) -> bool:
        if self.loader is None:
            return False
        status, _, _ = self.loader.get_children_state(self.current_node)
        if status == "loading":
            return True
        self._clear_completed_refresh_status()
        return False

    def is_loading_preview(self, target: VfsNode | None = None) -> bool:
        if self.loader is None:
            return False
        node = target if target is not None else (self.highlighted or self.current_node)
        status, _ = self.loader.get_preview_state(node)
        if status == "loading":
            return True
        self._clear_completed_refresh_status()
        return False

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
                prev_ids = None if prev_cached is None else [n.id for n in prev_cached]
                new_ids = [n.id for n in entries]
                self._entries_cache[node.id] = entries
                if prev_ids is None or prev_ids != new_ids:
                    self._reconcile_entries_ready(entries)
                if prev_cached is None:
                    self._schedule_window_preload(entries)
                self._clear_completed_refresh_status()
                return entries
            if status == "error":
                self._errors[node.id] = err or "Failed to load"
                self._entries_cache[node.id] = []
                self._refresh_anchor_id = None
                self._clear_completed_refresh_status()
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

    def _filter_entries(self, items: list[VfsNode]) -> list[VfsNode]:
        q = self.frame.filter_query.strip()
        if not q:
            return items
        return [it for it in items if is_subsequence(q, f"{_node_full_label(it)} {it.badge}")]

    def current_entries(self) -> list[VfsNode]:
        return self._filter_entries(self.raw_entries())

    def _clamp_cursor_for(self, entries: list[VfsNode]) -> None:
        if not entries:
            self.frame.cursor = 0
            self.frame.scroll = 0
            return
        if self.frame.anchor_id is not None:
            if (
                0 <= self.frame.cursor < len(entries)
                and entries[self.frame.cursor].id == self.frame.anchor_id
            ):
                return
            for idx, node in enumerate(entries):
                if node.id == self.frame.anchor_id:
                    self.frame.cursor = idx
                    return
        self.frame.cursor = max(0, min(self.frame.cursor, len(entries) - 1))
        self.frame.anchor_id = entries[self.frame.cursor].id

    def _reconcile_entries_ready(self, raw_items: list[VfsNode]) -> None:
        entries = self._filter_entries(raw_items)
        self._clamp_cursor_for(entries)
        if self._refresh_anchor_id is not None:
            cur_id = entries[self.frame.cursor].id if entries else None
            if cur_id != self._refresh_anchor_id:
                self.preview_scroll = 0
                self._last_preview_max_scroll = None
                self.pdf_page = 1
            self._refresh_anchor_id = None

    def clamp_cursor(self) -> None:
        if self.is_loading_entries():
            return
        self._clamp_cursor_for(self.current_entries())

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
        radius = 2 if entries[cur].is_dir else 5
        indices: list[int] = [cur]
        for offset in range(1, radius + 1):
            if cur + offset < len(entries):
                indices.append(cur + offset)
            if cur - offset >= 0:
                indices.append(cur - offset)
        reqs: list[tuple[str, dict[str, Any]]] = []
        for idx in indices:
            reqs.extend(entries[idx].iter_preload_requests())
        if reqs:
            self.loader.schedule_preload(reqs)

    def _save_cursor_memory(self, frame: _Frame) -> None:
        anchor_id = frame.anchor_id
        if frame is self.frame and not self.is_loading_entries():
            entries = self.current_entries()
            if entries and 0 <= frame.cursor < len(entries):
                anchor_id = entries[frame.cursor].id
        self._cursor_history[frame.node.id] = _CursorMemory(
            node_id=anchor_id,
            cursor=frame.cursor,
            scroll=frame.scroll,
        )

    def move(self, delta: int) -> None:
        entries = self.current_entries()
        if not entries:
            return
        self.clamp_cursor()
        new_cursor = max(0, min(len(entries) - 1, self.frame.cursor + delta))
        if new_cursor != self.frame.cursor:
            self.exit_link_mode()
            self.frame.cursor = new_cursor
            self.frame.anchor_id = entries[new_cursor].id
            self._refresh_anchor_id = None
            self.preview_scroll = 0
            self._last_preview_max_scroll = None
            self.pdf_page = 1
            self._schedule_window_preload(entries)

    def jump_top(self) -> None:
        entries = self.current_entries()
        if not entries:
            return
        if self.frame.cursor != 0 or self.frame.scroll != 0:
            self.exit_link_mode()
            self.frame.cursor = 0
            self.frame.scroll = 0
            self.frame.anchor_id = entries[0].id
            self._refresh_anchor_id = None
            self.preview_scroll = 0
            self._last_preview_max_scroll = None
            self.pdf_page = 1
            self._schedule_window_preload(entries)

    def jump_bottom(self) -> None:
        entries = self.current_entries()
        if entries:
            last = len(entries) - 1
            if self.frame.cursor != last:
                self.exit_link_mode()
                self.frame.cursor = last
                self.frame.anchor_id = entries[last].id
                self._refresh_anchor_id = None
                self.preview_scroll = 0
                self._last_preview_max_scroll = None
                self.pdf_page = 1
                self._schedule_window_preload(entries)

    def locate_from_overview(self) -> bool:
        """Expand the current overview path or highlighted item to its canonical location."""
        ov_idx: int | None = None
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx].node.kind == "overview":
                ov_idx = idx
                break
        if ov_idx is None:
            return False

        target = self.highlighted
        direct_jump = (
            target.meta.get("overview_jump")
            if target is not None and isinstance(target.meta.get("overview_jump"), Mapping)
            else None
        )
        if ov_idx == len(self.stack) - 1 or direct_jump is not None:
            if not isinstance(direct_jump, Mapping):
                return False
            raw_path = direct_jump.get("path_ids")
            if not isinstance(raw_path, Sequence) or isinstance(raw_path, (str, bytes)) or not raw_path:
                return False
            path_ids = [str(x) for x in raw_path]
            anchor_hint = direct_jump.get("anchor")
            raw_focus_id = direct_jump.get("focus_id")
            raw_hl = direct_jump.get("highlight_ids")
            enter_dest = "focus_id" in direct_jump
        else:
            entry_node = self.stack[ov_idx + 1].node
            base_jump = entry_node.meta.get("overview_jump")
            if not isinstance(base_jump, Mapping):
                return False
            raw_base_path = base_jump.get("path_ids")
            if (
                not isinstance(raw_base_path, Sequence)
                or isinstance(raw_base_path, (str, bytes))
                or not raw_base_path
            ):
                return False
            path_ids = [str(x) for x in raw_base_path] + [
                frame.node.id for frame in self.stack[ov_idx + 2 :]
            ]
            anchor_hint = base_jump.get("anchor")
            raw_focus_id = target.id if target is not None else None
            raw_hl = None
            enter_dest = True

        anchor_idx: int | None = None
        if (
            (anchor_hint == "root" or path_ids[0] in ("courses", "mail:inbox", "calendar"))
            and self.stack
            and self.stack[0].node.id == "root"
        ):
            anchor_idx = 0
        else:
            for idx in range(len(self.stack) - 1, -1, -1):
                if self.stack[idx].node.kind == "course":
                    anchor_idx = idx
                    break
        if anchor_idx is None:
            return False

        try:
            anchor_node = self.stack[anchor_idx].node
            cur_children = anchor_node.load_children()
            chain: list[VfsNode] = []
            step_positions: list[int] = []
            for seg_idx, seg_id in enumerate(path_ids):
                matched_pair = next(
                    ((pos, n) for pos, n in enumerate(cur_children) if n.id == seg_id),
                    None,
                )
                if matched_pair is None:
                    return False
                matched_pos, matched = matched_pair
                chain.append(matched)
                step_positions.append(matched_pos)
                if seg_idx < len(path_ids) - 1:
                    if not matched.is_dir or matched.children_loader is None:
                        return False
                    cur_children = matched.load_children()
        except Exception:
            return False

        self.exit_link_mode()
        if target is not None:
            self.frame.anchor_id = target.id
        self.filtering = False
        self.frame.filter_query = ""
        self.clamp_cursor()
        self._save_cursor_memory(self.frame)

        dest = chain[-1]
        land_inside_dest = enter_dest and dest.is_dir and dest.children_loader is not None
        new_stack = list(self.stack[: anchor_idx + 1])
        push_nodes = chain if land_inside_dest else chain[:-1]
        if push_nodes:
            anchor_frame = _Frame(
                node=anchor_node,
                cursor=step_positions[0],
                scroll=0,
                anchor_id=push_nodes[0].id,
            )
            new_stack[anchor_idx] = anchor_frame
            self._save_cursor_memory(anchor_frame)
        else:
            new_stack[anchor_idx] = _Frame(
                node=anchor_node,
                cursor=step_positions[0],
                scroll=0,
                anchor_id=dest.id,
            )
        for idx, node in enumerate(push_nodes):
            if idx < len(push_nodes) - 1:
                parent_frame = _Frame(
                    node=node,
                    cursor=step_positions[idx + 1],
                    scroll=0,
                    anchor_id=push_nodes[idx + 1].id,
                )
                new_stack.append(parent_frame)
                self._save_cursor_memory(parent_frame)
            else:
                mem = self._cursor_history.get(node.id)
                if mem is not None:
                    new_stack.append(
                        _Frame(
                            node=node,
                            cursor=mem.cursor,
                            scroll=mem.scroll,
                            anchor_id=mem.node_id,
                        )
                    )
                else:
                    new_stack.append(_Frame(node=node))

        if isinstance(raw_hl, Sequence) and not isinstance(raw_hl, (str, bytes)) and raw_hl:
            hl_ids = frozenset(str(x) for x in raw_hl)
        elif not land_inside_dest:
            hl_ids = frozenset({dest.id})
        else:
            hl_ids = frozenset()

        self.stack = new_stack
        self.frame.highlight_ids = hl_ids
        self.preview_scroll = 0
        self._last_preview_max_scroll = None
        self.pdf_page = 1
        self._refresh_anchor_id = None
        self.wide_preview = False

        focus_id = (
            str(raw_focus_id)
            if raw_focus_id
            else (dest.id if not land_inside_dest else None)
        )
        if focus_id is not None:
            self.frame.anchor_id = focus_id
            entries = self.current_entries()
            pos = next((i for i, n in enumerate(entries) if n.id == focus_id), None)
            if pos is not None:
                self.frame.cursor = pos

        self.clamp_cursor()
        if len(hl_ids) > 1:
            self.set_status(f"Located {len(hl_ids)} items in {self.current_node.label}", kind="light")
        else:
            self.expire_status(on_keypress=True)
        self._schedule_window_preload()
        return True

    def enter(self) -> None:
        target = self.highlighted
        if target is None:
            return
        if target.is_dir and target.children_loader is not None:
            self.exit_link_mode()
            self.frame.anchor_id = target.id
            self.filtering = False
            self.frame.filter_query = ""
            self.clamp_cursor()
            self._save_cursor_memory(self.frame)
            mem = self._cursor_history.get(target.id)
            if mem is not None:
                self.stack.append(
                    _Frame(
                        node=target,
                        cursor=mem.cursor,
                        scroll=mem.scroll,
                        anchor_id=mem.node_id,
                    )
                )
            else:
                self.stack.append(_Frame(node=target))
            self.preview_scroll = 0
            self._last_preview_max_scroll = None
            self.pdf_page = 1
            self._refresh_anchor_id = None
            self.clamp_cursor()
            self.expire_status(on_keypress=True)
            self._schedule_window_preload()
        else:
            # Toggle wide preview for leaf items on Enter/right
            self.wide_preview = not self.wide_preview

    def back(self) -> None:
        if self.wide_preview:
            self.wide_preview = False
            return
        if len(self.stack) > 1:
            self.exit_link_mode()
            self._save_cursor_memory(self.frame)
            self.stack.pop()
            self.filtering = False
            self.frame.filter_query = ""
            self.clamp_cursor()
            self.preview_scroll = 0
            self._last_preview_max_scroll = None
            self.pdf_page = 1
            self._refresh_anchor_id = None
            self.expire_status(on_keypress=True)
            self._schedule_window_preload()

    def refresh(self) -> None:
        target = self.highlighted
        anchor_id = target.id if target is not None else self.frame.anchor_id
        self.frame.anchor_id = anchor_id
        self._refresh_anchor_id = anchor_id
        self.current_node.clear_cache()
        if self.loader is not None:
            self._entries_cache.pop(self.current_node.id, None)
            self._errors.pop(self.current_node.id, None)
            self.loader.request_children(self.current_node, refresh=True)
            if target is not None and (
                target.preview_loader is not None
                or target.wants_dir_preview()
                or (target.is_dir and target.preview_dir_target().children_loader is not None)
            ):
                target.clear_cache()
                self.loader.request_preview(target, refresh=True, force_dir=True)
            self.set_status("Refreshing...", kind="busy", tag="refresh")
            return
        raw_items = self.raw_entries(refresh=True)
        self._reconcile_entries_ready(raw_items)
        if (
            target is not None
            and target.preview_loader is None
            and not target.auto_preview_children
            and target.preview_dir_target().is_dir
            and target.preview_dir_target().children_loader is not None
        ):
            try:
                target.preview_dir_target().load_children(refresh=True)
            except E3Error:
                pass
        self.set_status("Refreshed.", kind="light")

    def toggle_select(self) -> None:
        target = self.highlighted
        if target is None:
            return
        if not target.downloadable:
            reason = target.meta.get("skipped_reason") or "not downloadable"
            self.set_status(f"Cannot select: {reason}", kind="light")
            return
        if target.id in self.selected:
            del self.selected[target.id]
            self.set_status(f"Unselected ({len(self.selected)} selected).", kind="light")
        else:
            self.selected[target.id] = target
            self.set_status(f"Selected ({len(self.selected)} selected).", kind="light")
        self.move(1)

    def select_all_toggle(self) -> None:
        downloadable = [n for n in self.current_entries() if n.downloadable]
        if not downloadable:
            self.set_status("No downloadable items in this folder.", kind="light")
            return
        all_selected = all(n.id in self.selected for n in downloadable)
        if all_selected:
            for n in downloadable:
                self.selected.pop(n.id, None)
            self.set_status(
                f"Cleared folder selection ({len(self.selected)} selected).", kind="light"
            )
        else:
            for n in downloadable:
                self.selected[n.id] = n
            self.set_status(
                f"Selected {len(downloadable)} items ({len(self.selected)} total).", kind="light"
            )

    def clear_selection(self) -> None:
        self.selected.clear()
        self.set_status("Cleared all selections.", kind="light")

    def half_page_step(self) -> int:
        return max(1, self._last_inner_h // 2)

    def preview_scroll_step(self) -> int:
        return min(8, self.half_page_step())

    def scroll_preview(self, delta: int) -> None:
        self.preview_scroll = max(0, self.preview_scroll + delta)

    def scroll_preview_bottom(self) -> None:
        self.preview_scroll = (
            self._last_preview_max_scroll
            if self._last_preview_max_scroll is not None
            else 10**9
        )

    def focused_link(self) -> _PreviewLink | None:
        """Return the currently focused preview or unique link while in link mode."""
        if self.link_mode == "focus":
            if not self._preview_links:
                return None
            idx = max(0, min(self.link_cursor, len(self._preview_links) - 1))
            self.link_cursor = idx
            return self._preview_links[idx]
        if self.link_mode == "list":
            if not self._unique_links:
                return None
            idx = max(0, min(self.link_list_cursor, len(self._unique_links) - 1))
            self.link_list_cursor = idx
            u = self._unique_links[idx]
            return _PreviewLink(
                url=u.url,
                label=u.label,
                line=0,
                col_start=0,
                col_end=0,
                local_path=u.local_path,
            )
        return None

    def _ensure_preview_links_fallback(self) -> None:
        """Populate links from preview text when no rendered frame has extracted them yet."""
        target = self.highlighted or self.current_node
        sync_key = (target.id, self.raw_preview, self.pdf_page)
        if self._preview_links or self._preview_links_synced_key == sync_key:
            return
        chunks: list[str] = []
        header_md = str(target.meta.get("dir_preview_header") or "").strip()
        if header_md:
            chunks.append(header_md)
        if self.current_preview_dir_children() is None:
            payload = self.current_preview_payload()
            if payload is not None and payload.mode == "pdf":
                chunks.append(payload.text)
            else:
                chunks.append(self.current_preview_text())
        combined = "\n".join(c for c in chunks if c)
        if combined:
            self._preview_links = _extract_links_from_markdown_text(combined)
            self._unique_links = _build_unique_links(self._preview_links)

    def enter_link_mode(self, mode: LinkMode = "focus") -> bool:
        """Enter link navigation mode (``'focus'`` or ``'list'``); return False if no links."""
        target = self.highlighted or self.current_node
        if target.id != self._last_preview_node_id:
            self._preview_links = []
            self._unique_links = []
            self._preview_links_synced_key = None
            self._last_preview_node_id = target.id
        self._ensure_preview_links_fallback()
        if not self._preview_links:
            self.set_status("No links in preview.", kind="light")
            return False
        self._unique_links = _build_unique_links(self._preview_links)
        _, right_w = _compute_pane_widths(
            self._last_term_w, wide_preview=self.wide_preview, show_help=self.show_help
        )
        should_expand = (right_w == 0) or bool(self.copy_config.link_auto_expand)
        if should_expand and not self.wide_preview:
            self.wide_preview = True
            self._link_auto_expanded = True
        self.link_mode = "list" if mode == "list" else "focus"
        if self.link_mode == "focus":
            first_vis = next(
                (idx for idx, lnk in enumerate(self._preview_links) if lnk.line >= self.preview_scroll),
                0,
            )
            self.link_cursor = first_vis
            self._link_scroll_needed = True
        else:
            self.link_list_cursor = 0
            self.link_list_scroll = 0
        self.clear_status()
        return True

    def exit_link_mode(self) -> None:
        """Leave link navigation mode and restore ``wide_preview`` if auto-expanded."""
        if self.link_mode is None and not self._link_auto_expanded:
            return
        self.link_mode = None
        self._link_scroll_needed = False
        self._visible_link_hints = {}
        if self._link_auto_expanded:
            self.wide_preview = False
            self._link_auto_expanded = False

    def toggle_link_view(self) -> None:
        """Switch between inline focus mode and Unique Links View, preserving the active URL."""
        if self.link_mode == "focus":
            cur_url = (
                self._preview_links[self.link_cursor].url
                if 0 <= self.link_cursor < len(self._preview_links)
                else ""
            )
            self._unique_links = _build_unique_links(self._preview_links)
            self.link_mode = "list"
            matched = next(
                (idx for idx, u in enumerate(self._unique_links) if u.url == cur_url),
                0,
            )
            self.link_list_cursor = matched
            self.link_list_scroll = 0
        elif self.link_mode == "list":
            cur_url = (
                self._unique_links[self.link_list_cursor].url
                if 0 <= self.link_list_cursor < len(self._unique_links)
                else ""
            )
            self.link_mode = "focus"
            matched = next(
                (idx for idx, lnk in enumerate(self._preview_links) if lnk.url == cur_url),
                0,
            )
            self.link_cursor = matched
            self._link_scroll_needed = True

    def resolve_browser_url(self) -> tuple[str | None, str | None]:
        """Resolve the Moodle browser URL for the highlighted node or nearest ancestor."""
        candidates: list[VfsNode] = []
        if self.highlighted is not None:
            candidates.append(self.highlighted)
        for frame in reversed(self.stack):
            candidates.append(frame.node)
        for node in candidates:
            raw = node.meta.get("web_url")
            if isinstance(raw, str):
                cleaned = raw.strip()
                if cleaned:
                    return (cleaned, None)
        return (None, "No browser URL for this item.")

    def current_preview_payload(self, *, target: VfsNode | None = None) -> PreviewPayload | None:
        if self.loader is None or not hasattr(self.loader, "get_preview_payload"):
            return None
        node = target if target is not None else (self.highlighted or self.current_node)
        return self.loader.get_preview_payload(node)

    def current_preview_dir_children(self, *, target: VfsNode | None = None) -> list[VfsNode] | None:
        node = target if target is not None else (self.highlighted or self.current_node)
        dir_target = node.preview_dir_target()
        if node.preview_loader is not None or not dir_target.is_dir or dir_target.children_loader is None:
            return None
        if self.loader is not None:
            if hasattr(self.loader, "get_preview_dir_children"):
                return self.loader.get_preview_dir_children(node)
            return None
        return list(dir_target._children_cache) if dir_target._children_cache is not None else None

    def current_preview_text(
        self,
        *,
        target: VfsNode | None = None,
        allow_side_effects: bool = True,
    ) -> str:
        node = target if target is not None else (self.highlighted or self.current_node)
        if self.loader is not None:
            status, payload = self.loader.get_preview_state(node)
            if status == "loading":
                prog = self.current_dir_progress(target=node)
                msg = prog if prog else "Loading preview..."
                return f"{node.default_preview()}\n\n{self.spinner_char()} {msg}"
            if allow_side_effects:
                self._clear_completed_refresh_status()
            return payload
        dir_target = node.preview_dir_target()
        if (
            node.preview_loader is None
            and not node.wants_dir_preview()
            and dir_target.is_dir
            and dir_target._children_cache is not None
        ):
            return format_dir_preview(node, dir_target._children_cache)
        try:
            return node.load_preview()
        except E3Error as exc:
            return f"Preview unavailable: {exc}"

    def resolve_copy_text(self) -> tuple[str | None, str | None]:
        """Return ``(text, error)`` for copying the active preview without queueing."""
        target = self.highlighted or self.current_node
        if self.loader is not None:
            status, text = self.loader.get_preview_state(target)
            if status == "loading":
                return (None, "Preview is still loading; try again once loaded.")
            if status == "error":
                return (None, "Preview unavailable; nothing to copy.")
            payload = self.current_preview_payload()
            if payload is not None and payload.mode == "pdf":
                chosen = payload.pdf_text if payload.pdf_text.strip() else payload.text
            elif payload is not None:
                chosen = payload.text
            else:
                chosen = text
        else:
            try:
                chosen = target.load_preview()
            except E3Error as exc:
                return (None, f"Preview unavailable: {exc}")
        if not chosen or not chosen.strip():
            return (None, "Nothing to copy.")
        return (chosen, None)

    def _apply_filter_change(self, new_query: str) -> None:
        prev = self.highlighted
        prev_id = prev.id if prev is not None else self.frame.anchor_id
        self.frame.filter_query = new_query
        entries = self.current_entries()
        if entries:
            matched_idx: int | None = None
            if prev_id is not None:
                for idx, node in enumerate(entries):
                    if node.id == prev_id:
                        matched_idx = idx
                        break
            if matched_idx is not None:
                self.frame.cursor = matched_idx
                self.frame.anchor_id = prev_id
            else:
                restored_idx: int | None = None
                if new_query == "" and self.frame.pre_filter_anchor_id is not None:
                    for idx, node in enumerate(entries):
                        if node.id == self.frame.pre_filter_anchor_id:
                            restored_idx = idx
                            break
                if restored_idx is not None:
                    self.frame.cursor = restored_idx
                    self.frame.scroll = self.frame.pre_filter_scroll
                    self.frame.anchor_id = self.frame.pre_filter_anchor_id
                else:
                    self.frame.cursor = 0
                    self.frame.scroll = 0
                    self.frame.anchor_id = entries[0].id
                if entries[self.frame.cursor].id != prev_id:
                    self.preview_scroll = 0
                    self._last_preview_max_scroll = None
                    self.pdf_page = 1
                    self._refresh_anchor_id = None
                    self._schedule_window_preload(entries)
        else:
            self.frame.anchor_id = prev_id
            self.frame.cursor = 0
            self.frame.scroll = 0
            if prev is not None:
                self.preview_scroll = 0
                self._last_preview_max_scroll = None
                self.pdf_page = 1
                self._refresh_anchor_id = None

    def _clear_filter(self) -> None:
        prev = self.highlighted
        target_id = prev.id if prev is not None else self.frame.pre_filter_anchor_id
        self.filtering = False
        self.frame.filter_query = ""
        if target_id is not None:
            self.frame.anchor_id = target_id
            if prev is None:
                self.frame.cursor = self.frame.pre_filter_cursor
                self.frame.scroll = self.frame.pre_filter_scroll
        self.clamp_cursor()
        new_cur = self.highlighted
        if (new_cur.id if new_cur is not None else None) != (prev.id if prev is not None else None):
            self.preview_scroll = 0
            self._last_preview_max_scroll = None
            self.pdf_page = 1
            self._refresh_anchor_id = None
        self._schedule_window_preload()

    def handle_key(self, key: str) -> str | None:
        """Process one decoded key token; return an action name when external I/O is needed."""
        if self.show_help:
            if key in ("UP", "k"):
                self.help_scroll = max(0, self.help_scroll - 1)
                return None
            if key in ("DOWN", "j"):
                self.help_scroll += 1
                return None
            if key in ("PGDN", "CTRL_D"):
                self.help_scroll += self.half_page_step()
                return None
            if key in ("PGUP", "CTRL_U"):
                self.help_scroll = max(0, self.help_scroll - self.half_page_step())
                return None
            if key == "J":
                self.help_scroll += self.preview_scroll_step()
                return None
            if key == "K":
                self.help_scroll = max(0, self.help_scroll - self.preview_scroll_step())
                return None
            if key in ("g", "HOME"):
                self.help_scroll = 0
                return None
            if key in ("G", "END"):
                self.help_scroll = self._last_help_max_scroll
                return None
            self.show_help = False
            self.help_scroll = 0
            self.expire_status(on_keypress=True)
            return None

        if self.pending_quit_confirm:
            if key in ("y", "Y", "ENTER"):
                self.pending_quit_confirm = False
                return "quit_confirmed"
            self.pending_quit_confirm = False
            self.set_status("Quit cancelled.", kind="light")
            return None

        if self.pending_copy_confirm is not None:
            if key in ("y", "Y", "ENTER"):
                return "copy_confirm_yes"
            self.pending_copy_confirm = None
            self.set_status("Copy cancelled.", kind="light")
            return None

        if self.download_confirm is not None:
            confirm = self.download_confirm
            if confirm.editing_path:
                if key in ("ENTER", "\r", "\n"):
                    confirm.commit_path(confirm.path_buffer)
                    return None
                if key == "ESC":
                    confirm.editing_path = False
                    confirm.path_buffer = ""
                    confirm.path_hint = ""
                    return None
                if key == "TAB":
                    completed, hint = complete_local_dir(confirm.path_buffer)
                    confirm.path_buffer = completed
                    confirm.path_hint = hint
                    return None
                if key == "BACKSPACE":
                    confirm.path_buffer = confirm.path_buffer[:-1]
                    confirm.path_hint = ""
                    return None
                if len(key) == 1 and key.isprintable():
                    confirm.path_buffer += key
                    confirm.path_hint = ""
                    return None
                return None

            if key in ("ESC", "CTRL_C"):
                return "download_cancel_confirm"
            if confirm.planning:
                return None
            if confirm.plan_error:
                if key in ("ENTER", "q"):
                    return "download_cancel_confirm"
                return None
            if key in ("ENTER", "\r", "\n"):
                return "download_start" if confirm.has_work else "download_cancel_confirm"
            if key == "p":
                confirm.editing_path = True
                confirm.path_buffer = str(confirm.output_dir)
                confirm.path_hint = ""
                return None
            if key == "o":
                confirm.skip_existing = not confirm.skip_existing
                return None
            if key == "c":
                confirm.copy_on_download = not confirm.copy_on_download
                return None
            if key == "x":
                confirm.open_on_download = not confirm.open_on_download
                return None
            if key in ("DOWN", "j"):
                confirm.scroll += 1
                return None
            if key in ("UP", "k"):
                confirm.scroll = max(0, confirm.scroll - 1)
                return None
            if key in ("PGDN", "CTRL_D"):
                confirm.scroll += self.half_page_step()
                return None
            if key in ("PGUP", "CTRL_U"):
                confirm.scroll = max(0, confirm.scroll - self.half_page_step())
                return None
            if key == "J":
                confirm.scroll += self.preview_scroll_step()
                return None
            if key == "K":
                confirm.scroll = max(0, confirm.scroll - self.preview_scroll_step())
                return None
            return None

        if self.show_downloads:
            if key in ("ESC", "t"):
                self.show_downloads = False
                return None
            if key in ("q", "CTRL_C"):
                if self.download_manager is not None and self.download_manager.has_active():
                    self.pending_quit_confirm = True
                    return None
                return "quit"
            if key in ("DOWN", "j"):
                self.downloads_cursor += 1
                return None
            if key in ("UP", "k"):
                self.downloads_cursor = max(0, self.downloads_cursor - 1)
                return None
            if key in ("PGDN", "CTRL_D"):
                self.downloads_cursor += self.half_page_step()
                return None
            if key in ("PGUP", "CTRL_U"):
                self.downloads_cursor = max(0, self.downloads_cursor - self.half_page_step())
                return None
            if key in ("g", "HOME"):
                self.downloads_cursor = 0
                return None
            if key in ("G", "END"):
                if self.download_manager is not None:
                    rows = flatten_download_rows(self.download_manager.snapshot())
                    self.downloads_cursor = max(0, len(rows) - 1)
                return None
            if key in ("RIGHT", "l"):
                return "downloads_right"
            if key in ("LEFT", "h", "BACKSPACE"):
                return "downloads_left"
            if key in ("ENTER", "\r", "\n"):
                return "downloads_toggle_expand"
            if key == "x":
                return "downloads_cancel_selected"
            if key == "X":
                return "downloads_cancel_all"
            if key == "r":
                return "downloads_retry_selected"
            if key == "o":
                return "downloads_open_selected"
            if key == "c":
                return "downloads_clear_finished"
            return None

        self.expire_status(on_keypress=True)

        if self.filtering:
            if key in ("ENTER", "\r", "\n"):
                self.filtering = False
                self.clamp_cursor()
                return None
            if key == "ESC":
                self._clear_filter()
                return None
            if key == "BACKSPACE":
                self._apply_filter_change(self.frame.filter_query[:-1])
                return None
            if len(key) == 1 and key.isprintable():
                self._apply_filter_change(self.frame.filter_query + key)
                return None
            return None

        if self.link_mode is not None:
            if key == "CTRL_C":
                return "quit"
            if key == "?":
                self.show_help = True
                self.help_scroll = 0
                return None
            if key in ("ESC", "f", "q"):
                self.exit_link_mode()
                return None
            if key == "TAB":
                self.wide_preview = not self.wide_preview
                self._link_auto_expanded = False
                return None
            if key == "u":
                self.toggle_link_view()
                return None
            if key in ("ENTER", "o"):
                return "open_focused_link"
            if key == "O":
                return "open_focused_link_local"
            if key == "y":
                return "copy_focused_link"
            if self.link_mode == "focus":
                total = len(self._preview_links)
                if key in ("DOWN", "j", "n") and total:
                    self.link_cursor = (self.link_cursor + 1) % total
                    self._link_scroll_needed = True
                    return None
                if key in ("UP", "k", "N") and total:
                    self.link_cursor = (self.link_cursor - 1) % total
                    self._link_scroll_needed = True
                    return None
                if key in ("g", "HOME") and total:
                    self.link_cursor = 0
                    self._link_scroll_needed = True
                    return None
                if key in ("G", "END") and total:
                    self.link_cursor = total - 1
                    self._link_scroll_needed = True
                    return None
                if key in ("PGDN", "CTRL_D"):
                    self.scroll_preview(self.half_page_step())
                    return None
                if key in ("PGUP", "CTRL_U"):
                    self.scroll_preview(-self.half_page_step())
                    return None
                if key == "J":
                    self.scroll_preview(self.preview_scroll_step())
                    return None
                if key == "K":
                    self.scroll_preview(-self.preview_scroll_step())
                    return None
                if len(key) == 1 and "1" <= key <= "9" and total:
                    if key in self._visible_link_hints:
                        self.link_cursor = self._visible_link_hints[key]
                        self._link_scroll_needed = True
                    else:
                        idx = int(key) - 1
                        if idx < total:
                            self.link_cursor = idx
                            self._link_scroll_needed = True
                    return None
                return None
            else:
                total_u = len(self._unique_links)
                if key in ("DOWN", "j", "n") and total_u:
                    self.link_list_cursor = (self.link_list_cursor + 1) % total_u
                    return None
                if key in ("UP", "k", "N") and total_u:
                    self.link_list_cursor = (self.link_list_cursor - 1) % total_u
                    return None
                if key in ("g", "HOME") and total_u:
                    self.link_list_cursor = 0
                    return None
                if key in ("G", "END") and total_u:
                    self.link_list_cursor = total_u - 1
                    return None
                if len(key) == 1 and "1" <= key <= "9" and total_u:
                    idx = int(key) - 1
                    if idx < total_u:
                        self.link_list_cursor = idx
                    return None
                return None

        if key in ("q", "CTRL_C"):
            if self.download_manager is not None and self.download_manager.has_active():
                self.pending_quit_confirm = True
                return None
            return "quit"
        if key == "t":
            self.show_downloads = True
            self._downloads_badge_seen = True
            return None
        if key == "?":
            self.show_help = True
            self.help_scroll = 0
            return None
        if key == "f":
            self.enter_link_mode("focus")
            return None
        if key == "u":
            self.enter_link_mode("list")
            return None
        if key == "/":
            if self.wide_preview:
                return None
            if not self.frame.filter_query:
                cur = self.highlighted
                self.frame.pre_filter_anchor_id = cur.id if cur is not None else self.frame.anchor_id
                self.frame.pre_filter_cursor = self.frame.cursor
                self.frame.pre_filter_scroll = self.frame.scroll
            self.filtering = True
            return None
        if key == "ESC":
            if self.frame.filter_query:
                self._clear_filter()
            elif self.wide_preview:
                self.wide_preview = False
            elif self.status and self.status_kind != "busy":
                self.clear_status()
            return None
        if key in ("UP", "k"):
            if self.wide_preview:
                self.scroll_preview(-1)
            else:
                self.move(-1)
            return None
        if key in ("DOWN", "j"):
            if self.wide_preview:
                self.scroll_preview(1)
            else:
                self.move(1)
            return None
        if key in ("PGDN", "CTRL_D"):
            if self.wide_preview:
                self.scroll_preview(self.half_page_step())
            else:
                self.move(self.half_page_step())
            return None
        if key in ("PGUP", "CTRL_U"):
            if self.wide_preview:
                self.scroll_preview(-self.half_page_step())
            else:
                self.move(-self.half_page_step())
            return None
        if key in ("g", "HOME"):
            if self.wide_preview:
                self.preview_scroll = 0
            else:
                self.jump_top()
            return None
        if key in ("G", "END"):
            if self.wide_preview:
                self.scroll_preview_bottom()
            else:
                self.jump_bottom()
            return None
        if key in ("RIGHT", "l", "ENTER"):
            self.enter()
            return None
        if key == "L":
            self.locate_from_overview()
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
            self._last_preview_max_scroll = None
            self._preview_links = []
            self._unique_links = []
            self._preview_links_synced_key = None
            self.set_status(
                "Preview: raw text" if self.raw_preview else "Preview: formatted",
                kind="light",
            )
            return None
        if key == "[":
            payload = self.current_preview_payload()
            if payload is not None and payload.mode == "pdf" and self.pdf_page > 1:
                self.pdf_page -= 1
                self.preview_scroll = 0
                self._last_preview_max_scroll = None
                self._preview_links = []
                self._unique_links = []
                self._preview_links_synced_key = None
                self.set_status(f"PDF page {self.pdf_page}/{payload.pdf_pages}", kind="light")
            return None
        if key == "]":
            payload = self.current_preview_payload()
            if payload is not None and payload.mode == "pdf" and self.pdf_page < payload.pdf_pages:
                self.pdf_page += 1
                self.preview_scroll = 0
                self._last_preview_max_scroll = None
                self._preview_links = []
                self._unique_links = []
                self._preview_links_synced_key = None
                self.set_status(f"PDF page {self.pdf_page}/{payload.pdf_pages}", kind="light")
            return None
        if key == "J":
            self.scroll_preview(self.preview_scroll_step())
            return None
        if key == "K":
            self.scroll_preview(-self.preview_scroll_step())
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
        if key == "y":
            return "copy_default"
        if key == "Y":
            return "copy_reverse"
        if key in ("o", "O"):
            target = self.highlighted or self.current_node
            prefer_local = (
                self.copy_config.open_file_default == "local"
                and _is_local_openable_file(target)
            )
            if prefer_local:
                return "open_local_file" if key == "o" else "open_in_browser"
            return "open_in_browser" if key == "o" else "open_local_file"
        if key == "d":
            return "download_current"
        if key == "D":
            return "download_batch"
        return None


def _read_key(fd: int, *, timeout: float | None = 0.1, wake_fd: int | None = None) -> str | None:
    """Read a single key or ANSI escape sequence from a raw POSIX tty fd.

    Returns ``None`` when *timeout* expires, *wake_fd* becomes readable, or a
    signal (such as ``SIGWINCH``) interrupts the wait so the caller can redraw
    immediately on background updates or terminal resizes.
    """
    watch = [fd] if wake_fd is None else [fd, wake_fd]
    try:
        ready, _, _ = select.select(watch, [], [], timeout)
    except InterruptedError:
        return None
    if wake_fd is not None and wake_fd in ready:
        while True:
            try:
                if not os.read(wake_fd, 64):
                    break
            except (BlockingIOError, OSError):
                break
    if fd not in ready:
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
    if ch == "\x04":
        return "CTRL_D"
    if ch == "\x15":
        return "CTRL_U"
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
            "[1~": "HOME",
            "[4~": "END",
            "[7~": "HOME",
            "[8~": "END",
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
        "  ↑/↓ or j/k        Move cursor (scroll 1 line in wide preview)\n"
        "  PgDn/PgUp         Jump half-page (Ctrl-d/u alias; list or wide preview)\n"
        "  →/l or Enter      Open folder / toggle wide preview\n"
        "  L                 Expand overview path to canonical location\n"
        "  ←/h or Backspace  Go to parent folder\n"
        "  g / G             Jump to top / bottom (Home/End; list or wide preview)\n"
        "  J / K             Scroll preview pane (up to 8 lines)\n"
        "  Tab               Toggle wide preview\n"
        "  m                 Toggle raw / formatted preview\n"
        "  f                 Focus preview links (1-9 jump, Enter/o open, O local img, y copy)\n"
        "  u                 Unique links list view\n"
        "  o                 Open current item in browser (or local if configured)\n"
        "  O                 Open remote file read-only locally (or browser if inverted)\n"
        "  [ / ]             Previous / next PDF page\n"
        "\n"
        "Search & Selection\n"
        "  /                 Filter current folder (subsequence)\n"
        "  Esc               Clear filter / close wide preview / clear status\n"
        "  Space             Toggle selection on highlighted item\n"
        "  a                 Toggle select all downloadable in folder\n"
        "  c                 Clear all selections\n"
        "\n"
        "Actions\n"
        "  y                 Copy selected item(s) or highlighted (default mode)\n"
        "  Y                 Copy selected item(s) or highlighted (reverse mode)\n"
        "  d                 Download selected item(s) or highlighted\n"
        "  D                 Download selected item(s) or current folder\n"
        "  t                 Open downloads / background tasks manager\n"
        "  r                 Refresh current folder\n"
        "  ?                 Toggle this help\n"
        "  q / Ctrl-C        Quit\n"
    )


def _render_help_lines(width: int, console: Console) -> list[str]:
    """Render help overlay lines with styled section headers and keybinding labels."""
    out: list[str] = []
    for raw in _help_text().splitlines():
        if not raw.strip():
            out.append("")
            continue
        if not raw[0].isspace():
            out.append(_style_str(_truncate_cells(raw, width), _THEME.status_info_strong, console))
            continue
        match = re.match(r"^(\s+\S.*?)(\s{2,})(.+)$", raw)
        if match is None:
            out.extend(_wrap_visual_lines(raw, width))
            continue
        key_part, sep_part, desc_part = match.groups()
        lead_w = _display_width(key_part) + _display_width(sep_part)
        if lead_w >= width - 4:
            out.extend(_wrap_visual_lines(raw, width))
            continue
        wrapped_desc = _wrap_visual_lines(desc_part, max(4, width - lead_w))
        styled_key = _style_str(key_part, _THEME.status_info_strong, console)
        out.append(styled_key + sep_part + wrapped_desc[0])
        indent = " " * lead_w
        for cont in wrapped_desc[1:]:
            out.append(indent + cont)
    return out


def _should_render_markdown(node: VfsNode, text: str) -> bool:
    """Return True when *text* for *node* should be rendered as Markdown."""
    stripped = text.lstrip()
    if not stripped or text.startswith("Preview unavailable:"):
        return False
    if (
        node.kind == "meta"
        or node.label.casefold().endswith(".json")
        or node.rel_path.casefold().endswith(".json")
    ) and stripped.startswith(("{", "[")):
        return False
    return True


def _sanitize_terminal_text(text: str, *, multiline: bool = True) -> str:
    """Strip terminal control/escape/bidi sequences without altering emojis or normal text."""
    if not text:
        return ""
    cleaned = _ANSI_OSC_RE.sub("", text)
    cleaned = _ANSI_CSI_RE.sub("", cleaned)
    cleaned = cleaned.replace("\x1b", "")
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "")
    if not multiline:
        cleaned = cleaned.replace("\n", " ").replace("\t", " ")
    out: list[str] = []
    for ch in cleaned:
        if ch in _BIDI_CHARS:
            continue
        cp = ord(ch)
        if cp < 0x20:
            if multiline and ch in ("\n", "\t"):
                out.append(ch)
            continue
        if 0x7F <= cp <= 0x9F:
            continue
        out.append(ch)
    return "".join(out)


def _is_regional_indicator(cp: int) -> bool:
    return 0x1F1E6 <= cp <= 0x1F1FF


def _is_skin_tone_modifier(cp: int) -> bool:
    return 0x1F3FB <= cp <= 0x1F3FF


def _is_variation_selector(cp: int) -> bool:
    return (0xFE00 <= cp <= 0xFE0F) or (0xE0100 <= cp <= 0xE01EF)


def _is_tag_char(cp: int) -> bool:
    return 0xE0020 <= cp <= 0xE007F


def _is_cluster_extender(ch: str) -> bool:
    cp = ord(ch)
    if _is_variation_selector(cp) or _is_skin_tone_modifier(cp) or cp == 0x20E3 or _is_tag_char(cp):
        return True
    return unicodedata.category(ch) in ("Mn", "Me", "Mc")


def _iter_graphemes(text: str) -> Iterator[str]:
    """Yield approximate extended grapheme clusters using only Python stdlib."""
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        cp = ord(ch)
        cluster = [ch]
        i += 1
        # Pair Regional Indicator symbols two-by-two (e.g., 🇹🇼).
        if _is_regional_indicator(cp) and i < n and _is_regional_indicator(ord(text[i])):
            cluster.append(text[i])
            i += 1
        while i < n:
            nxt = text[i]
            if nxt == "\u200d":
                # ZWJ sequence (e.g., 👨‍👩‍👧‍👦): bind ZWJ + following codepoint if present.
                cluster.append(nxt)
                i += 1
                if i < n:
                    cluster.append(text[i])
                    i += 1
                continue
            if _is_cluster_extender(nxt):
                cluster.append(nxt)
                i += 1
                continue
            break
        yield "".join(cluster)


def _grapheme_width(cluster: str) -> int:
    """Return a conservative terminal cell width for one grapheme *cluster*."""
    if not cluster:
        return 0
    if len(cluster) == 1:
        cp = ord(cluster)
        if cp < 0x20 or 0x7F <= cp <= 0x9F:
            return 0
        if unicodedata.category(cluster) in ("Mn", "Me", "Cf"):
            return 0
        return 2 if unicodedata.east_asian_width(cluster) in ("W", "F") else 1
    if (
        "\ufe0f" in cluster
        or "\u200d" in cluster
        or "\u20e3" in cluster
        or _is_regional_indicator(ord(cluster[0]))
        or any(_is_skin_tone_modifier(ord(ch)) for ch in cluster)
    ):
        return 2
    return _grapheme_width(cluster[0])


def _display_width(text: str) -> int:
    """Return total approximate terminal cell width of *text*."""
    return sum(_grapheme_width(g) for g in _iter_graphemes(text))


def _content_budget(pane_width: int, *, margin: int = _RIGHT_MARGIN) -> int:
    """Return usable content width inside a pane after borders, padding, and right margin."""
    inner = max(0, pane_width - 4)
    if inner - margin >= 8:
        return inner - margin
    return max(4, min(8, inner)) if inner >= 4 else max(1, inner)


def _render_markdown_lines(
    text: str,
    width: int,
    console: Console,
    cache: OrderedDict[tuple[str, int, str | None, bool], list[list[Segment]]] | None = None,
    *,
    base_url: str = "",
) -> list[list[Segment]]:
    """Off-screen render Markdown *text* into width-clamped Rich segment lines with LRU caching."""
    clean = _sanitize_terminal_text(text, multiline=True)
    if base_url:
        clean = _rewrite_browser_pluginfile_urls_in_text(clean, base_url)
    max_w = max(8, width)
    key = (clean, max_w, console.color_system, console.no_color)
    if cache is not None and key in cache:
        cache.move_to_end(key)
        return cache[key]
    md = _PreviewMarkdown(clean, hyperlinks=True)
    raw_lines = console.render_lines(md, options=console.options.update_width(max_w), pad=False)
    clamped = [Segment.adjust_line_length(line, max_w, pad=False) for line in raw_lines]
    if not clamped:
        clamped = [[]]
    if cache is not None:
        cache[key] = clamped
        while len(cache) > _PREVIEW_CACHE_MAX:
            cache.popitem(last=False)
    return clamped


def _render_syntax_lines(
    text: str,
    lexer: str,
    width: int,
    console: Console,
    cache: OrderedDict[tuple[str, str, int, str | None, bool], list[list[Segment]]] | None = None,
) -> list[list[Segment]]:
    """Off-screen render syntax-highlighted *text* into width-clamped Rich segment lines."""
    clean = _sanitize_terminal_text(text, multiline=True)
    max_w = max(8, width)
    key = (lexer, clean, max_w, console.color_system, console.no_color)
    if cache is not None and key in cache:
        cache.move_to_end(key)
        return cache[key]
    syntax = Syntax(
        clean,
        lexer,
        theme=_THEME.syntax_theme,
        word_wrap=True,
        line_numbers=False,
        background_color="default",
    )
    raw_lines = console.render_lines(syntax, options=console.options.update_width(max_w), pad=False)
    clamped = [Segment.adjust_line_length(line, max_w, pad=False) for line in raw_lines]
    if not clamped:
        clamped = [[]]
    if cache is not None:
        cache[key] = clamped
        while len(cache) > _PREVIEW_CACHE_MAX:
            cache.popitem(last=False)
    return clamped


def _wrap_visual_lines(text: str, width: int) -> list[str]:
    """Wrap *text* into lines fitting within *width* cells without splitting grapheme clusters."""
    clean = _sanitize_terminal_text(text, multiline=True)
    max_w = max(8, width)
    out: list[str] = []
    for raw_line in clean.splitlines() or [""]:
        if not raw_line:
            out.append("")
            continue
        expanded = raw_line.expandtabs(4)
        clusters = list(_iter_graphemes(expanded))
        cur: list[str] = []
        cur_w = 0
        last_space_idx = -1
        for g in clusters:
            g_w = _grapheme_width(g)
            if cur_w + g_w > max_w and cur:
                if last_space_idx >= 0 and not g.isspace():
                    prefix = "".join(cur[:last_space_idx]).rstrip()
                    remainder = cur[last_space_idx + 1 :]
                    rem_w = sum(_grapheme_width(item) for item in remainder)
                    if prefix and rem_w + g_w <= max_w:
                        out.append(prefix)
                        cur = remainder + [g]
                        cur_w = rem_w + g_w
                        last_space_idx = -1
                        for idx_c, item in enumerate(cur):
                            if item.isspace():
                                last_space_idx = idx_c
                        continue
                out.append("".join(cur))
                if g.isspace():
                    cur = []
                    cur_w = 0
                    last_space_idx = -1
                else:
                    cur = [g]
                    cur_w = g_w
                    last_space_idx = -1
            else:
                if g.isspace() and cur:
                    last_space_idx = len(cur)
                cur.append(g)
                cur_w += g_w
        out.append("".join(cur))
    return out


def _truncate_cells(text: str, width: int) -> str:
    """Truncate *text* to fit within *width* cells without splitting grapheme clusters."""
    clean = _sanitize_terminal_text(text, multiline=False)
    if width <= 0:
        return ""
    if _display_width(clean) <= width:
        return clean
    if width == 1:
        return "…"
    budget = width - 1
    parts: list[str] = []
    used = 0
    for g in _iter_graphemes(clean):
        g_w = _grapheme_width(g)
        if used + g_w > budget:
            break
        parts.append(g)
        used += g_w
    return "".join(parts) + "…"


@dataclass(frozen=True)
class _StatusBadgeRule:
    short: str
    priority: tuple[str, ...]


@dataclass(frozen=True)
class _MetaPolicy:
    priority: tuple[str, ...]
    min_name_w: int
    max_info_ratio: float
    drop_on_tight: bool = False
    preserve_badge: bool = False
    no_truncate_badge: bool = False
    enum_badges: bool = False


_STATUS_BADGE_RULES: dict[str, dict[str, _StatusBadgeRule]] = {
    "assignment": {
        "LATE": _StatusBadgeRule("LATE", ("badge", "date")),
        "GRADED": _StatusBadgeRule("GRD", ("badge", "date")),
        "SUBMITTED": _StatusBadgeRule("SUB", ("badge", "date")),
        "CLOSED": _StatusBadgeRule("CLSD", ("badge", "date")),
        "TODO": _StatusBadgeRule("TODO", ("date", "badge")),
        "UPCOMING": _StatusBadgeRule("UPCM", ("date", "badge")),
        "OPEN": _StatusBadgeRule("OPEN", ("date", "badge")),
        "PAST_DUE": _StatusBadgeRule("PAST", ("date", "badge")),
    },
    "quiz": {
        "GRADED": _StatusBadgeRule("GRD", ("badge", "date")),
        "SUBMITTED": _StatusBadgeRule("SUB", ("badge", "date")),
        "CLOSED": _StatusBadgeRule("CLSD", ("badge", "date")),
        "TODO": _StatusBadgeRule("TODO", ("date", "badge")),
        "UPCOMING": _StatusBadgeRule("UPCM", ("date", "badge")),
    },
    "attempt": {
        "OVERDUE": _StatusBadgeRule("OVRD", ("badge", "date")),
        "INPROGRESS": _StatusBadgeRule("WIP", ("badge", "date")),
        "FINISHED": _StatusBadgeRule("FIN", ("badge", "date")),
        "ABANDONED": _StatusBadgeRule("ABND", ("badge", "date")),
        "-": _StatusBadgeRule("", ("date",)),
    },
    "event": {
        "GRADING": _StatusBadgeRule("GRD", ("badge", "date")),
        "GRADINGDUE": _StatusBadgeRule("GRD", ("badge", "date")),
        "DEADLINE": _StatusBadgeRule("DUE", ("date", "badge")),
        "DUE": _StatusBadgeRule("DUE", ("date", "badge")),
        "CLOSE": _StatusBadgeRule("END", ("date", "badge")),
        "OPEN": _StatusBadgeRule("OPEN", ("date", "badge")),
        "EXPECTCOMPLETIONON": _StatusBadgeRule("COMP", ("date", "badge")),
        "USER": _StatusBadgeRule("", ("date", "badge")),
        "COURSE": _StatusBadgeRule("", ("date", "badge")),
        "SITE": _StatusBadgeRule("", ("date", "badge")),
        "CATEGORY": _StatusBadgeRule("", ("date", "badge")),
        "GROUP": _StatusBadgeRule("", ("date", "badge")),
        "-": _StatusBadgeRule("", ("date",)),
    },
    "mail": {
        "UNREAD": _StatusBadgeRule("NEW", ("badge", "date")),
        "READ": _StatusBadgeRule("", ("date", "badge")),
        "MAIL": _StatusBadgeRule("MAIL", ("date", "badge")),
    },
    "submission": {
        "MISSING": _StatusBadgeRule("MISS", ("badge",)),
        "SUBMITTED": _StatusBadgeRule("SUB", ("badge",)),
    },
}

_META_POLICIES: dict[str, _MetaPolicy] = {
    "grade": _MetaPolicy(("badge",), min_name_w=8, max_info_ratio=0.50, preserve_badge=True),
    "grade_batch": _MetaPolicy(("badge", "date"), min_name_w=10, max_info_ratio=0.45),
    "grade_course": _MetaPolicy(("badge",), min_name_w=8, max_info_ratio=0.50, preserve_badge=True),
    "assignment": _MetaPolicy(("badge", "date"), min_name_w=12, max_info_ratio=0.45, enum_badges=True),
    "quiz": _MetaPolicy(("badge", "date"), min_name_w=12, max_info_ratio=0.45, enum_badges=True),
    "attempt": _MetaPolicy(("badge", "date"), min_name_w=10, max_info_ratio=0.45, enum_badges=True),
    "event": _MetaPolicy(("date", "badge"), min_name_w=12, max_info_ratio=0.45, enum_badges=True),
    "mail": _MetaPolicy(("badge", "date"), min_name_w=12, max_info_ratio=0.45, enum_badges=True),
    "submission": _MetaPolicy(("badge",), min_name_w=12, max_info_ratio=0.45, enum_badges=True),
    "discussion": _MetaPolicy(("date", "badge"), min_name_w=14, max_info_ratio=0.40, no_truncate_badge=True),
    "file": _MetaPolicy(("size", "badge", "date"), min_name_w=12, max_info_ratio=0.48),
    "resource": _MetaPolicy(("size", "badge", "date"), min_name_w=12, max_info_ratio=0.48),
    "video": _MetaPolicy(("size", "badge", "date"), min_name_w=12, max_info_ratio=0.48),
    "folder": _MetaPolicy(("badge", "size", "date"), min_name_w=12, max_info_ratio=0.45),
    "supervideo": _MetaPolicy(("badge", "date"), min_name_w=14, max_info_ratio=0.38),
    "page": _MetaPolicy(("size", "date", "badge"), min_name_w=12, max_info_ratio=0.50),
    "url": _MetaPolicy(("date", "badge"), min_name_w=14, max_info_ratio=0.38),
    "other": _MetaPolicy(("date", "badge"), min_name_w=14, max_info_ratio=0.38),
    "course": _MetaPolicy(("badge",), min_name_w=14, max_info_ratio=0.35),
    "overview": _MetaPolicy(("badge",), min_name_w=16, max_info_ratio=0.35, drop_on_tight=True),
    "section": _MetaPolicy(("badge",), min_name_w=16, max_info_ratio=0.35, drop_on_tight=True),
    "subdir": _MetaPolicy(("badge",), min_name_w=16, max_info_ratio=0.35, drop_on_tight=True),
    "forum": _MetaPolicy(("badge",), min_name_w=16, max_info_ratio=0.35, drop_on_tight=True),
    "roster": _MetaPolicy(("badge",), min_name_w=16, max_info_ratio=0.35, drop_on_tight=True),
    "dir": _MetaPolicy(("badge",), min_name_w=16, max_info_ratio=0.35, drop_on_tight=True),
    "root": _MetaPolicy(("badge",), min_name_w=16, max_info_ratio=0.35, drop_on_tight=True),
    "meta": _MetaPolicy(("badge",), min_name_w=16, max_info_ratio=0.35, drop_on_tight=True),
}

_CANONICAL_META_ORDER: tuple[str, ...] = ("badge", "size", "date")


def _node_prefix(node: VfsNode) -> str:
    return _sanitize_terminal_text(str(node.meta.get("prefix") or ""), multiline=False).strip()


def _node_full_label(node: VfsNode) -> str:
    prefix = _node_prefix(node)
    return f"[{prefix}] {node.label}" if prefix else node.label


def _format_name_with_prefix(
    label: str, prefix: str, budget: int, *, suffix: str = ""
) -> str:
    """Format ``label[suffix]`` or ``[prefix] label[suffix]`` with independent prefix capping."""
    clean_label = _sanitize_terminal_text(label, multiline=False)
    suffix_w = _display_width(suffix)
    if suffix_w and budget <= suffix_w:
        return _truncate_cells(f"{clean_label}{suffix}", budget)
    text_budget = budget - suffix_w
    if not prefix:
        return _truncate_cells(clean_label, text_budget) + suffix

    full = f"[{prefix}] {clean_label}"
    if _display_width(full) <= text_budget:
        return f"{full}{suffix}"

    max_prefix_block = min(_PREFIX_MAX_CELLS, max(_PREFIX_MIN_BLOCK_W, text_budget // 3))
    label_w = _display_width(clean_label)
    min_label_w = min(label_w, max(6, text_budget - max_prefix_block - 1))
    prefix_inner_budget = text_budget - min_label_w - 3  # "[", "]", " "
    if prefix_inner_budget < 2:
        return _truncate_cells(clean_label, text_budget) + suffix
    if text_budget < _PREFIX_MIN_TOTAL_W and label_w > min_label_w:
        return _truncate_cells(clean_label, text_budget) + suffix

    prefix_str = _truncate_cells(prefix, prefix_inner_budget)
    used_prefix = _display_width(prefix_str) + 3
    label_budget = max(1, text_budget - used_prefix)
    label_str = _truncate_cells(clean_label, label_budget)
    return f"[{prefix_str}] {label_str}{suffix}"


def _format_row_metadata(
    node: VfsNode,
    *,
    avail: int,
    name_need: int,
    margin_gap: int,
) -> str:
    """Select and abbreviate right-pane metadata according to semantic kind/status rules."""
    policy = _META_POLICIES.get(node.kind)
    if policy is None:
        raise KeyError(f"Unknown VfsNode kind for metadata layout: {node.kind!r}")

    badge = _sanitize_terminal_text(node.badge, multiline=False).strip() if node.badge else ""
    size = _sanitize_terminal_text(_fmt_size(node.size), multiline=False).strip()
    date = _sanitize_terminal_text(_fmt_short_date(node.timestamp), multiline=False).strip()
    fields = {"badge": badge, "size": size, "date": date}

    if policy.enum_badges and badge:
        rule = _STATUS_BADGE_RULES[node.kind].get(badge.upper())
        if rule is None:
            raise ValueError(
                f"Unknown {node.kind!r} badge for metadata layout: {badge!r}"
            )
        priority = rule.priority
        short_badge = rule.short
    else:
        priority = policy.priority
        if policy.preserve_badge and "(hidden)" in badge:
            short_badge = badge.replace("(hidden)", "(hid)")
        else:
            short_badge = badge

    full_info = " ".join(v for v in (badge, size, date) if v)
    if not full_info:
        return ""
    if name_need + 1 + margin_gap + _display_width(full_info) <= avail:
        return full_info

    if policy.drop_on_tight and name_need > avail - margin_gap:
        return ""

    max_info_w = min(
        int(avail * policy.max_info_ratio),
        max(0, avail - policy.min_name_w - 1 - margin_gap),
    )
    if policy.preserve_badge and badge:
        max_info_w = max(max_info_w, min(_display_width(short_badge or badge), avail // 2))

    if max_info_w < 3:
        if policy.preserve_badge and badge and max_info_w >= 1:
            return _truncate_cells(short_badge or badge, max_info_w)
        return ""

    chosen: dict[str, str] = {}
    chosen_w = 0
    for field_name in priority:
        val = fields[field_name]
        if not val:
            continue
        if field_name == "badge" and policy.enum_badges:
            if not short_badge:
                candidates: list[str] = []
            elif short_badge != val:
                candidates = [val, short_badge]
            else:
                candidates = [val]
        elif field_name == "badge" and policy.preserve_badge:
            candidates = [val, short_badge] if short_badge and short_badge != val else [val]
        else:
            candidates = [val]

        sep = 1 if chosen else 0
        for cand in candidates:
            cand_w = _display_width(cand)
            if chosen_w + sep + cand_w <= max_info_w:
                chosen[field_name] = cand
                chosen_w += sep + cand_w
                break

    if not chosen:
        if policy.preserve_badge and badge:
            return _truncate_cells(short_badge or badge, max_info_w)
        return ""

    return " ".join(chosen[f] for f in _CANONICAL_META_ORDER if f in chosen)


_STATUS_BADGE_STYLES: dict[str, str] = {
    "LATE": _THEME.status_error_strong,
    "OVERDUE": _THEME.status_error_strong,
    "MISSING": _THEME.status_error_strong,
    "TODO": _THEME.status_warning,
    "UPCOMING": _THEME.status_warning,
    "UNREAD": _THEME.status_warning,
    "DEADLINE": _THEME.status_warning,
    "DUE": _THEME.status_warning,
    "INPROGRESS": _THEME.status_warning,
    "GRADING": _THEME.status_warning,
    "GRADINGDUE": _THEME.status_warning,
    "GRADED": _THEME.status_success,
    "SUBMITTED": _THEME.status_success,
    "FINISHED": _THEME.status_success,
    "OPEN": _THEME.status_info,
    "CLOSED": _THEME.text_muted,
    "PAST_DUE": _THEME.text_muted,
    "ABANDONED": _THEME.text_muted,
    "READ": _THEME.text_muted,
    "SKIP": _THEME.text_muted,
}


def _status_badge_style(kind: str, raw_badge: str) -> str | None:
    """Return a semantic style token for known enum status badges (and supervideo SKIP)."""
    badge_key = raw_badge.strip().upper()
    if not badge_key:
        return None
    policy = _META_POLICIES.get(kind)
    if (policy is not None and policy.enum_badges) or (kind == "supervideo" and badge_key == "SKIP"):
        return _STATUS_BADGE_STYLES.get(badge_key)
    return None


def _style_row_metadata(
    node: VfsNode,
    info_str: str,
    base_style: str,
    console: Console,
) -> str:
    """Style row metadata, tinting only a verified leading status badge token."""
    if not info_str:
        return ""
    raw_badge = (node.badge or "").strip().upper()
    badge_st = _status_badge_style(node.kind, raw_badge)
    if badge_st is not None:
        first, sep, rest = info_str.partition(" ")
        expected: set[str] = {raw_badge}
        rule = _STATUS_BADGE_RULES.get(node.kind, {}).get(raw_badge)
        if rule is not None and rule.short:
            expected.add(rule.short.upper())
        if first.upper() in expected:
            effective_badge_st = (
                base_style
                if (
                    base_style == _THEME.item_upcoming_meta
                    and badge_st != _THEME.status_error_strong
                )
                else badge_st
            )
            styled_first = _style_str(first, effective_badge_st, console)
            if sep:
                return styled_first + _style_str(sep + rest, base_style, console)
            return styled_first
    return _style_str(info_str, base_style, console)


def _style_name_with_prefix(
    name_str: str,
    has_prefix: bool,
    name_style: str,
    prefix_style: str,
    console: Console,
) -> str:
    """Tint a leading ``[prefix]`` token separately from the item label when requested."""
    if has_prefix and name_str.startswith("["):
        end_idx = name_str.find("] ")
        if end_idx > 0:
            bracket_part = name_str[: end_idx + 1]
            rest = name_str[end_idx + 1 :]
            return _style_str(bracket_part, prefix_style, console) + _style_str(
                rest, name_style, console
            )
    return _style_str(name_str, name_style, console)


def _format_list_row(
    node: VfsNode,
    *,
    is_sel: bool,
    inner_width: int,
    show_checkbox: bool = True,
) -> tuple[str, str, str]:
    """Format one left-pane row with grapheme-safe truncation and semantic metadata priority."""
    effective_show = show_checkbox or is_sel
    if effective_show:
        chk = "[x]" if is_sel else (" · " if not node.downloadable else "[ ]")
        mark_w = 3
        avail = max(4, inner_width - mark_w - 1)
    else:
        chk = ""
        avail = max(4, inner_width)
    prefix = _node_prefix(node)
    clean_label = _sanitize_terminal_text(node.label, multiline=False)
    suffix = "/" if (node.is_dir and not clean_label.endswith("/")) else ""
    full_name = f"[{prefix}] {clean_label}{suffix}" if prefix else f"{clean_label}{suffix}"

    # Reserve: optional mark (3) + gap (1) + optional gap/margin before info + info
    margin_gap = _RIGHT_MARGIN if avail - _RIGHT_MARGIN >= 8 else 0
    name_need = _display_width(full_name)
    info_str = _format_row_metadata(
        node, avail=avail, name_need=name_need, margin_gap=margin_gap
    )
    info_w = _display_width(info_str)
    if info_w:
        name_w = max(2, avail - info_w - 1 - margin_gap)
    else:
        name_w = max(2, avail - margin_gap)
    name_str = _format_name_with_prefix(node.label, prefix, name_w, suffix=suffix)
    return chk, name_str, info_str


def _format_preview_list_row(
    child: VfsNode,
    *,
    prefix: str,
    width: int,
    console: Console,
    info_style: str = _THEME.text_muted,
) -> str:
    """Format one single-line right-pane directory entry matching left-pane layout."""
    prefix_w = _display_width(prefix)
    course_prefix = _node_prefix(child)
    clean_label = _sanitize_terminal_text(child.label, multiline=False)
    suffix = "/" if (child.is_dir and not clean_label.endswith("/")) else ""
    avail = max(4, width - prefix_w)
    full_text = (
        f"[{course_prefix}] {clean_label}{suffix}" if course_prefix else f"{clean_label}{suffix}"
    )
    name_need = _display_width(full_text)
    info_str = _format_row_metadata(
        child, avail=avail, name_need=name_need, margin_gap=1
    )
    info_w = _display_width(info_str)
    gap_min = 2 if info_w else 0
    name_budget = max(2, width - prefix_w - info_w - gap_min)
    name_str = _format_name_with_prefix(child.label, course_prefix, name_budget, suffix=suffix)

    left_style = (
        _THEME.item_dir_cursor
        if child.is_dir
        else (_THEME.text_disabled if not child.downloadable else _THEME.text_default)
    )
    use_prefix_style = bool(course_prefix) and child.downloadable
    prefix_style = _THEME.item_prefix_cursor if child.is_dir else _THEME.item_prefix
    parts: list[str] = []
    if prefix:
        parts.append(_style_str(prefix, _THEME.text_muted, console))
    parts.append(_style_name_with_prefix(name_str, use_prefix_style, left_style, prefix_style, console))
    if info_str:
        left_w = prefix_w + _display_width(name_str)
        pad = max(1, width - left_w - info_w)
        parts.append(" " * pad)
        parts.append(_style_row_metadata(child, info_str, info_style, console))
    return "".join(parts)


def _tree_rows_used(shown: int, total: int) -> int:
    """Return rendered row count for *shown* of *total* children (including +more row)."""
    return total if shown >= total - 1 else shown + 1


def _allocate_tree_quotas(
    counts: Sequence[int],
    budget: int,
    *,
    min_per_dir: int = 3,
) -> list[int]:
    """Allocate visible child counts across expandable directories to fill *budget* rows.

    - A single expandable directory expands fully (scrollable in the preview pane).
    - Multiple directories receive a floor of *min_per_dir* items, then remaining
      rows are distributed proportionally to unshown item counts without ever
      leaving a wasteful ``+1 more`` row.
    """
    if not counts:
        return []
    if len(counts) == 1:
        return [counts[0]]

    alloc = [min(n, min_per_dir) for n in counts]
    for i, n in enumerate(counts):
        if alloc[i] == n - 1:
            alloc[i] = n

    used = sum(_tree_rows_used(a, n) for a, n in zip(alloc, counts))
    while used < budget:
        unsat = [i for i, (a, n) in enumerate(zip(alloc, counts)) if a < n]
        if not unsat:
            break
        rem = budget - used
        weights = {i: counts[i] - alloc[i] for i in unsat}
        total_w = sum(weights.values())
        exact = {i: rem * weights[i] / total_w for i in unsat}
        progressed = False
        for i in unsat:
            grant = min(counts[i] - alloc[i], int(exact[i]))
            if grant > 0:
                alloc[i] += grant
                if alloc[i] == counts[i] - 1:
                    alloc[i] = counts[i]
                progressed = True
        used = sum(_tree_rows_used(a, n) for a, n in zip(alloc, counts))
        if used >= budget:
            break
        if not progressed:
            ranked = sorted(
                unsat,
                key=lambda i: (exact[i] - int(exact[i]), counts[i] - alloc[i], -i),
                reverse=True,
            )
            stepped = False
            for i in ranked:
                if alloc[i] >= counts[i]:
                    continue
                cur_rows = _tree_rows_used(alloc[i], counts[i])
                candidate = counts[i] if alloc[i] >= counts[i] - 2 else alloc[i] + 1
                new_rows = _tree_rows_used(candidate, counts[i])
                if used + (new_rows - cur_rows) <= budget:
                    alloc[i] = candidate
                    used += new_rows - cur_rows
                    stepped = True
                    if used >= budget:
                        break
            if not stepped:
                break

    for i, n in enumerate(counts):
        if alloc[i] == n - 1:
            alloc[i] = n
    return alloc


def _build_dir_preview_content(
    node: VfsNode,
    children: Sequence[VfsNode],
    width: int,
    console: Console,
    md_cache: OrderedDict[Any, Any],
    *,
    max_rows: int | None = None,
    min_tree_children: int = 3,
    max_header_lines: int = 4,
    base_url: str = "",
) -> tuple[list[list[Segment]] | None, list[str]]:
    """Return ``(header_seg_lines, body_lines)`` for directory preview rendering."""
    header_segs: list[list[Segment]] | None = None
    header_rows = 0
    lines: list[str] = []
    header_md = str(node.meta.get("dir_preview_header") or "").strip()
    if header_md:
        try:
            segs = _render_markdown_lines(
                header_md, width, console, md_cache, base_url=base_url
            )
            trimmed_segs = list(segs)
            while trimmed_segs and not "".join(
                getattr(s, "text", "") for s in trimmed_segs[-1] if getattr(s, "control", None) is None
            ).strip():
                trimmed_segs.pop()
            if trimmed_segs:
                if len(trimmed_segs) > max_header_lines:
                    trimmed_segs = trimmed_segs[: max(1, max_header_lines - 1)] + [
                        [Segment("…", Style.parse(_THEME.text_muted))]
                    ]
                header_segs = trimmed_segs
                header_rows = len(header_segs) + 1
                lines.append(_style_str("─" * max(4, width), _THEME.text_muted, console))
        except Exception:
            hdr_lines = _wrap_visual_lines(header_md, width)
            while hdr_lines and not hdr_lines[-1].strip():
                hdr_lines.pop()
            if hdr_lines:
                if len(hdr_lines) > max_header_lines:
                    hdr_lines = hdr_lines[: max(1, max_header_lines - 1)] + [
                        _style_str("…", _THEME.text_muted, console)
                    ]
                lines.extend(hdr_lines)
                lines.append(_style_str("─" * max(4, width), _THEME.text_muted, console))
                header_rows = len(lines)

    if not children:
        lines.append(_style_str("(empty)", _THEME.text_muted, console))
        return header_segs, lines

    grandkids_map: dict[int, list[VfsNode]] = {}
    exp_indices: list[int] = []
    for idx, child in enumerate(children):
        if child.is_dir and child.expand_in_tree:
            gk = (
                child._children_cache
                if child._children_cache is not None
                else child.load_children()
            )
            if gk:
                grandkids_map[idx] = list(gk)
                exp_indices.append(idx)

    pane_rows = max_rows if max_rows is not None else max(12, console.size.height - 8)
    if node.meta.get("overview_sections"):
        upcoming = [c for c in children if c.meta.get("overview_bucket") == "upcoming"]
        recent = [c for c in children if c.meta.get("overview_bucket") != "upcoming"]
        avail_rows = max(1, pane_rows - header_rows)

        def _append_all(items: Sequence[VfsNode], *, info_style: str = _THEME.text_muted) -> None:
            for item in items:
                lines.append(
                    _format_preview_list_row(
                        item, prefix="", width=width, console=console, info_style=info_style
                    )
                )

        def _append_capped(items: Sequence[VfsNode], budget: int, *, info_style: str = _THEME.text_muted) -> None:
            if budget <= 0 or not items:
                return
            if len(items) <= budget:
                for item in items:
                    lines.append(
                        _format_preview_list_row(
                            item, prefix="", width=width, console=console, info_style=info_style
                        )
                    )
                return
            shown_count = max(0, budget - 1)
            for item in items[:shown_count]:
                lines.append(
                    _format_preview_list_row(
                        item, prefix="", width=width, console=console, info_style=info_style
                    )
                )
            rem = len(items) - shown_count
            more_txt = _truncate_cells(f"… +{rem} more", width)
            lines.append(_style_str(more_txt, _THEME.text_muted, console))

        def _section_rule(title: str, title_style: str) -> str:
            lead = "── "
            lead_w = _display_width(lead)
            max_title_w = max(1, width - lead_w - 1)
            clean_title = _truncate_cells(title, max_title_w)
            title_w = _display_width(clean_title)
            rem_w = width - lead_w - title_w
            if rem_w >= 2:
                tail = " " + ("─" * (rem_w - 1))
            elif rem_w == 1:
                tail = " "
            else:
                tail = ""
            return (
                _style_str(lead, _THEME.text_muted, console)
                + _style_str(clean_title, title_style, console)
                + (_style_str(tail, _THEME.text_muted, console) if tail else "")
            )

        up_title = f"Upcoming ({len(upcoming)})"
        if not upcoming:
            _append_all(recent, info_style=_THEME.text_muted)
        elif not recent:
            if avail_rows <= 4:
                _append_capped(upcoming, avail_rows, info_style=_THEME.item_upcoming_meta)
            else:
                lines.append(_section_rule(up_title, _THEME.status_warning_strong))
                _append_capped(upcoming, avail_rows - 1, info_style=_THEME.item_upcoming_meta)
        elif avail_rows <= 4:
            up_budget = min(len(upcoming), 1)
            _append_capped(upcoming, up_budget, info_style=_THEME.item_upcoming_meta)
            _append_all(recent, info_style=_THEME.text_muted)
        elif avail_rows <= 8:
            body = avail_rows - 1
            up_cap = min(2, max(1, body // 3))
            up_budget = min(len(upcoming), up_cap)
            _append_capped(upcoming, up_budget, info_style=_THEME.item_upcoming_meta)
            lines.append(_section_rule("Recent", _THEME.text_strong))
            _append_all(recent, info_style=_THEME.text_muted)
        else:
            body = avail_rows - 2
            up_cap = max(2, int(body * 0.35))
            up_budget = min(len(upcoming), up_cap)
            rec_budget = max(0, body - up_budget)
            if rec_budget < 1 and up_budget > 1:
                up_budget -= 1
            lines.append(_section_rule(up_title, _THEME.status_warning_strong))
            _append_capped(upcoming, up_budget, info_style=_THEME.item_upcoming_meta)
            lines.append(_section_rule("Recent", _THEME.text_strong))
            _append_all(recent, info_style=_THEME.text_muted)
        return header_segs, lines

    tree_budget = max(0, pane_rows - header_rows - len(children))
    quotas = _allocate_tree_quotas(
        [len(grandkids_map[idx]) for idx in exp_indices],
        tree_budget,
        min_per_dir=min_tree_children,
    )
    quota_by_idx = dict(zip(exp_indices, quotas))

    for idx, child in enumerate(children):
        lines.append(
            _format_preview_list_row(child, prefix="", width=width, console=console)
        )
        grandkids = grandkids_map.get(idx)
        if not grandkids:
            continue
        quota = quota_by_idx[idx]
        shown = grandkids[:quota]
        has_more = len(grandkids) > quota
        for g_idx, grandkid in enumerate(shown):
            branch = "├─ " if (g_idx < len(shown) - 1 or has_more) else "└─ "
            lines.append(
                _format_preview_list_row(
                    grandkid, prefix=branch, width=width, console=console
                )
            )
        if has_more:
            more_txt = _truncate_cells(
                f"└─ … +{len(grandkids) - quota} more", width
            )
            lines.append(_style_str(more_txt, _THEME.text_muted, console))
    return header_segs, lines


def _render_dir_preview_lines(
    node: VfsNode,
    children: Sequence[VfsNode],
    width: int,
    console: Console,
    md_cache: OrderedDict[Any, Any],
    *,
    max_rows: int | None = None,
    min_tree_children: int = 3,
    max_header_lines: int = 4,
) -> list[str]:
    """Render directory preview as compact optional header + list / shallow 2-level tree."""
    header_segs, body_lines = _build_dir_preview_content(
        node,
        children,
        width,
        console,
        md_cache,
        max_rows=max_rows,
        min_tree_children=min_tree_children,
        max_header_lines=max_header_lines,
    )
    if header_segs:
        return [_render_segment_line(seg_line, console) for seg_line in header_segs] + body_lines
    return body_lines


_COLOR_SYSTEM_MAP: dict[str, ColorSystem] | None = None
if HAS_RICH:
    _COLOR_SYSTEM_MAP = {
        "standard": ColorSystem.STANDARD,
        "256": ColorSystem.EIGHT_BIT,
        "truecolor": ColorSystem.TRUECOLOR,
        "windows": ColorSystem.WINDOWS,
    }


def _console_color_system(console: Console) -> ColorSystem | None:
    if console.no_color or not console.color_system or _COLOR_SYSTEM_MAP is None:
        return None
    return _COLOR_SYSTEM_MAP.get(console.color_system)


def _style_str(text: str, style_spec: str, console: Console) -> str:
    if not text or not style_spec:
        return text
    color_sys = _console_color_system(console)
    if color_sys is None:
        return text
    return Style.parse(style_spec).render(text, color_system=color_sys)


def _render_segment_line(segments: Sequence[Segment], console: Console) -> str:
    """Convert one Rich Segment line to ANSI, stripping control chars and keeping links/SGR."""
    color_sys = _console_color_system(console)
    out: list[str] = []
    emitted_style = False
    for seg in segments:
        if seg.control is not None:
            continue
        clean = _sanitize_terminal_text(seg.text, multiline=False)
        if not clean:
            continue
        if seg.style is not None and color_sys is not None:
            out.append(seg.style.render(clean, color_system=color_sys))
            emitted_style = True
        else:
            out.append(clean)
    if emitted_style:
        out.append("\x1b[0m")
    return "".join(out)


def _render_segment_line_with_links(
    segments: Sequence[Any],
    console: Console,
    *,
    line_idx: int,
    focused_link: _PreviewLink | None = None,
    hint_overlays: Mapping[int, tuple[str, bool]] | None = None,
) -> str:
    """Render a Rich segment line with optional link focus highlight and width-safe hint digits."""
    focus_ranges: list[tuple[int, int]] = []
    if focused_link is not None:
        focus_ranges = [(s, e) for ln, s, e in focused_link.spans if ln == line_idx and e > s]
    if not focus_ranges and not hint_overlays:
        return _render_segment_line(segments, console)

    color_sys = _console_color_system(console)
    focus_style = Style.parse(_THEME.link_focus) if color_sys is not None else None
    hint_focus_style = Style.parse(_THEME.link_hint_focus) if color_sys is not None else None
    hint_style = Style.parse(_THEME.link_hint) if color_sys is not None else None

    out: list[str] = []
    col = 0
    emitted_style = False
    for seg in segments:
        if getattr(seg, "control", None) is not None:
            continue
        clean = _sanitize_terminal_text(getattr(seg, "text", ""), multiline=False)
        if not clean:
            continue
        seg_style = getattr(seg, "style", None)
        for g in _iter_graphemes(clean):
            gw = _grapheme_width(g)
            hint = hint_overlays.get(col) if hint_overlays else None
            if hint is not None:
                digit, is_foc = hint
                # Preserve exact column width when replacing a 2-cell CJK grapheme.
                overlay_txt = digit + (" " * max(0, gw - _display_width(digit)))
                use_st = hint_focus_style if is_foc else hint_style
                if use_st is not None and color_sys is not None:
                    out.append(use_st.render(overlay_txt, color_system=color_sys))
                    emitted_style = True
                else:
                    out.append(overlay_txt)
                col += gw
                continue

            in_focus = any(s <= col < e for s, e in focus_ranges)
            if in_focus and focus_style is not None and color_sys is not None:
                out.append(focus_style.render(g, color_system=color_sys))
                emitted_style = True
            elif seg_style is not None and color_sys is not None:
                out.append(seg_style.render(g, color_system=color_sys))
                emitted_style = True
            else:
                out.append(g)
            col += gw
    if emitted_style:
        out.append("\x1b[0m")
    return "".join(out)


def _format_url_for_footer(url: str, max_w: int, console: Console) -> str:
    """Format a URL for the footer bar, bolding host and truncating middle/path if needed."""
    clean = _sanitize_terminal_text(url, multiline=False).strip()
    if max_w <= 0 or not clean:
        return ""
    parsed = urlsplit(clean)
    scheme = parsed.scheme
    netloc = parsed.netloc
    if scheme.casefold() in ("http", "https") and netloc:
        prefix = f"{scheme}://"
        rest = clean[len(prefix) + len(netloc) :]
        base_w = _display_width(prefix) + _display_width(netloc)
        if base_w + _display_width(rest) <= max_w:
            return (
                _style_str(prefix, _THEME.text_muted, console)
                + _style_str(netloc, _THEME.text_strong, console)
                + rest
            )
        if base_w >= max_w:
            clipped = _truncate_cells(prefix + netloc, max_w)
            return _style_str(clipped, _THEME.text_strong, console)
        rem_w = max_w - base_w
        if rem_w <= 1:
            return (
                _style_str(prefix, _THEME.text_muted, console)
                + _style_str(netloc, _THEME.text_strong, console)
                + ("…" if rem_w == 1 else "")
            )
        tail_budget = rem_w - 1
        # Keep trailing characters of path/query so distinct links remain distinguishable.
        rev_parts: list[str] = []
        used = 0
        for g in reversed(list(_iter_graphemes(rest))):
            gw = _grapheme_width(g)
            if used + gw > tail_budget:
                break
            rev_parts.append(g)
            used += gw
        tail = "".join(reversed(rev_parts))
        return (
            _style_str(prefix, _THEME.text_muted, console)
            + _style_str(netloc, _THEME.text_strong, console)
            + _style_str("…", _THEME.text_muted, console)
            + tail
        )
    return _truncate_cells(clean, max_w)


def _format_link_footer_bar_from_parts(
    link_mode: LinkMode | None,
    lnk: _PreviewLink | None,
    idx: int,
    total: int,
    base_url: str,
    max_w: int,
    console: Console,
) -> str:
    """Render the inline Link URL Bar purely from finalized link mode values."""
    if lnk is None or total <= 0:
        return _style_str(_truncate_cells("No links in preview.", max_w), _THEME.text_muted, console)
    has_local = lnk.local_path is not None
    if link_mode == "list":
        if has_local:
            full_controls = "  ·  Enter open · O local · y copy · u focus · Esc"
            short_controls = "  ·  Enter/O/y/u/Esc"
        else:
            full_controls = "  ·  Enter open · y copy · u focus · Esc"
            short_controls = "  ·  Enter/y/u/Esc"
    else:
        if has_local:
            full_controls = "  ·  Enter open · O local · y copy · u list · Esc"
            short_controls = "  ·  Enter/O/y/u/Esc"
        else:
            full_controls = "  ·  Enter open · y copy · u list · Esc"
            short_controls = "  ·  Enter/y/u/Esc"

    counter = f"[{idx}/{total}] "
    badge, badge_style, _allowed = _classify_url(lnk.url, base_url)
    lead = (
        _style_str(counter, _THEME.status_info_strong, console)
        + _style_str(badge, badge_style, console)
        + " "
    )
    lead_w = _display_width(counter) + _display_width(badge) + 1
    url_w = _display_width(lnk.url)

    controls = ""
    if lead_w + url_w + _display_width(full_controls) <= max_w:
        controls = full_controls
    elif lead_w + min(url_w, 28) + _display_width(short_controls) <= max_w:
        controls = short_controls
    url_budget = max(0, max_w - lead_w - _display_width(controls))
    url_part = _format_url_for_footer(lnk.url, url_budget, console)
    if controls:
        return lead + url_part + _style_str(controls, _THEME.text_muted, console)
    return lead + url_part


def _format_link_footer_bar(state: BrowserState, max_w: int, console: Console) -> str:
    """Render the inline Link URL Bar inside the footer without modal confirmation dialogs."""
    lnk = state.focused_link()
    if state.link_mode == "list":
        idx = state.link_list_cursor + 1
        total = len(state._unique_links)
    else:
        idx = state.link_cursor + 1
        total = len(state._preview_links)
    return _format_link_footer_bar_from_parts(
        state.link_mode, lnk, idx, total, state.base_url, max_w, console
    )


def _render_unique_links_lines(
    items: Sequence[_UniqueLink],
    cursor: int,
    scroll: int,
    base_url: str,
    width: int,
    inner_h: int,
    console: Console,
) -> tuple[list[str], int, int, int, int]:
    """Render Unique Links View rows purely and return ``(lines, total, max_scroll, cursor, scroll)``."""
    total = len(items)
    if total == 0:
        return ([_style_str("(no links)", _THEME.text_muted, console)], 0, 0, 0, 0)
    new_cursor = max(0, min(cursor, total - 1))
    max_scroll = max(0, total - inner_h)
    new_scroll = scroll
    if new_cursor < new_scroll:
        new_scroll = new_cursor
    elif new_cursor >= new_scroll + inner_h:
        new_scroll = new_cursor - inner_h + 1
    new_scroll = max(0, min(new_scroll, max_scroll))

    visible: list[str] = []
    window = items[new_scroll : new_scroll + inner_h]
    for offset, u in enumerate(window):
        idx = new_scroll + offset
        is_cur = idx == new_cursor
        marker = _style_str("▎ ", _THEME.cursor_link, console) if is_cur else "  "
        num = f"{idx + 1}. "
        badge, badge_style, _allowed = _classify_url(u.url, base_url)
        count_txt = f" ×{u.count}" if u.count > 1 else ""
        prefix_w = 2 + _display_width(num)
        badge_w = _display_width(badge) + 1
        count_w = _display_width(count_txt)
        avail = max(4, width - prefix_w - badge_w - count_w)

        has_label = bool(u.label and u.label.strip() and u.label.strip() != u.url.strip())
        if has_label and avail >= 28:
            lbl_budget = min(max(8, avail // 3), max(8, _display_width(u.label)))
            sep = "  "
            url_budget = max(8, avail - lbl_budget - len(sep))
            lbl_str = _truncate_cells(u.label, lbl_budget)
            url_str = _format_url_for_footer(u.url, url_budget, console) if is_cur else _truncate_cells(u.url, url_budget)
            body = (
                _style_str(lbl_str, _THEME.text_strong if is_cur else _THEME.text_default, console)
                + sep
                + _style_str(badge, badge_style, console)
                + " "
                + url_str
            )
        else:
            url_str = _format_url_for_footer(u.url, avail, console) if is_cur else _truncate_cells(u.url, avail)
            body = _style_str(badge, badge_style, console) + " " + url_str
        num_str = _style_str(num, _THEME.cursor_link if is_cur else _THEME.text_muted, console)
        tail = _style_str(count_txt, _THEME.text_muted, console) if count_txt else ""
        visible.append(marker + num_str + body + tail)
    return visible, total, max_scroll, new_cursor, new_scroll


def _box_top_row(
    row: int,
    x: int,
    w: int,
    border_style: str,
    title: str | None,
    console: Console,
) -> str:
    parts = [
        f"\x1b[{row};{x}H"
        + _style_str("╭" + ("─" * max(0, w - 2)) + "╮", border_style, console)
    ]
    if title and w >= 8:
        inner = w - 6
        title_w = inner - _RIGHT_MARGIN if inner - _RIGHT_MARGIN >= 4 else max(1, inner)
        clean_title = _truncate_cells(title, title_w)
        if clean_title:
            parts.append(f"\x1b[{row};{x + 2}H {clean_title} ")
            parts.append(
                f"\x1b[{row};{x + w - 2}H\x1b[0m\x1b[K"
                + _style_str("─╮", border_style, console)
            )
    return "".join(parts) + "\x1b[0m"


def _box_bottom_row(
    row: int,
    x: int,
    w: int,
    border_style: str,
    console: Console,
) -> str:
    return (
        f"\x1b[{row};{x}H"
        + _style_str("╰" + ("─" * max(0, w - 2)) + "╯", border_style, console)
        + "\x1b[0m"
    )


def _compute_pane_widths(
    term_w: int,
    *,
    wide_preview: bool,
    show_help: bool,
) -> tuple[int, int]:
    """Return ``(left_w, right_w)`` using two-stage shrinking before hiding preview."""
    if wide_preview or show_help:
        return 0, term_w
    if term_w < _DUAL_PANE_MIN_WIDTH:
        return term_w, 0
    left_w = max(_LEFT_MIN_WIDTH, int(term_w * _LEFT_RATIO))
    right_w = term_w - left_w
    return left_w, right_w


def _format_preview_media_header(
    tag: str,
    meta: str,
    width: int,
    console: Console,
) -> str:
    """Render a ruled media chrome header: ``── [tag] meta ───``."""
    lead = "── "
    tag_txt = f"[{tag}]"
    lead_w = _display_width(lead)
    tag_w = _display_width(tag_txt)
    if width <= lead_w + tag_w:
        return _style_str(_truncate_cells(tag_txt, max(1, width)), _THEME.preview_media_tag, console)

    meta_clean = meta.strip()
    rem_after_tag = width - lead_w - tag_w
    meta_part = ""
    meta_w = 0
    if meta_clean and rem_after_tag >= 2:
        meta_truncated = _truncate_cells(meta_clean, rem_after_tag - 1)
        meta_part = f" {meta_truncated}"
        meta_w = _display_width(meta_part)

    rem_w = width - lead_w - tag_w - meta_w
    tail = (" " + ("─" * (rem_w - 1))) if rem_w >= 2 else ""
    return (
        _style_str(lead, _THEME.preview_media_meta, console)
        + _style_str(tag_txt, _THEME.preview_media_tag, console)
        + (_style_str(meta_part, _THEME.preview_media_meta, console) if meta_part else "")
        + (_style_str(tail, _THEME.preview_media_meta, console) if tail else "")
    )


def _format_preview_media_header_segments(
    tag: str,
    meta: str,
    width: int,
    console: Console,
    *,
    link_url: str | None = None,
) -> tuple[list[Segment], int, int]:
    """Render a ruled media chrome header as Rich segments with an optional link span."""
    lead = "── "
    tag_txt = f"[{tag}]"
    lead_w = _display_width(lead)
    tag_w = _display_width(tag_txt)
    color_sys = _console_color_system(console)

    def _seg(text: str, style_str: str, *, link: str | None = None) -> Segment:
        if color_sys is None:
            st: Style | None = Style(link=link) if link else None
        else:
            parsed = Style.parse(style_str) if style_str else Style()
            st = parsed + Style(link=link) if link else parsed
        return Segment(text, st)

    if width <= lead_w + tag_w:
        clipped = _truncate_cells(tag_txt, max(1, width))
        return ([_seg(clipped, _THEME.preview_media_tag, link=link_url)], 0, _display_width(clipped))

    meta_clean = meta.strip()
    rem_after_tag = width - lead_w - tag_w
    meta_part = ""
    meta_w = 0
    if meta_clean and rem_after_tag >= 2:
        meta_truncated = _truncate_cells(meta_clean, rem_after_tag - 1)
        meta_part = f" {meta_truncated}"
        meta_w = _display_width(meta_part)

    rem_w = width - lead_w - tag_w - meta_w
    tail = (" " + ("─" * (rem_w - 1))) if rem_w >= 2 else ""
    segs: list[Segment] = [
        _seg(lead, _THEME.preview_media_meta),
        _seg(tag_txt, _THEME.preview_media_tag, link=link_url),
    ]
    if meta_part:
        segs.append(_seg(meta_part, _THEME.preview_media_meta, link=link_url))
    if tail:
        segs.append(_seg(tail, _THEME.preview_media_meta))
    return (segs, lead_w, lead_w + tag_w + meta_w)


def _build_image_visual_block(
    image_path: Path,
    meta: Mapping[str, str],
    *,
    label: str,
    max_cols: int,
    max_rows: int,
    caps: TerminalCapabilities,
    render_cache: _RenderCache,
    console: Console,
) -> tuple[list[str], _KittyPlacement | None]:
    """Build caption + ANSI image rows and an optional Kitty placement."""
    level = detect_image_preview_level(caps)
    dims = meta.get("dimensions", "")
    caption_parts: list[str] = []
    if label:
        caption_parts.append(label)
    if dims:
        caption_parts.append(dims)
    caption_parts.append(level)
    caption = _format_preview_media_header("IMG", " · ".join(caption_parts), max_cols, console)
    if level == "basic":
        return ([caption], None)

    w_raw = meta.get("width", "")
    h_raw = meta.get("height", "")
    img_w = int(w_raw) if w_raw.isdigit() else 0
    img_h = int(h_raw) if h_raw.isdigit() else 0

    def _get_halfblock() -> list[str] | None:
        hb_level = "chafa" if caps.has_chafa else "halfblock"
        hb_key = (
            str(image_path),
            hb_level,
            max_cols,
            max_rows,
            console.color_system,
            console.no_color,
        )
        if hb_key in render_cache.image_halfblock:
            render_cache.image_halfblock.move_to_end(hb_key)
            return render_cache.image_halfblock[hb_key]
        rendered = render_image_halfblock(
            image_path, max_cols=max_cols, max_rows=max_rows, caps=caps
        )
        if rendered:
            render_cache.image_halfblock[hb_key] = rendered
            while len(render_cache.image_halfblock) > _PREVIEW_CACHE_MAX:
                render_cache.image_halfblock.popitem(last=False)
        return rendered

    if level == "kitty":
        max_px = max(240, max_cols * 12)
        png_key = (str(image_path), max_px)
        if png_key in render_cache.image_png:
            render_cache.image_png.move_to_end(png_key)
            png_bytes: bytes | None = render_cache.image_png[png_key]
        else:
            png_bytes = render_image_png(image_path, max_px=max_px, caps=caps)
            if png_bytes:
                render_cache.image_png[png_key] = png_bytes
                while len(render_cache.image_png) > 16:
                    render_cache.image_png.popitem(last=False)
        if png_bytes:
            if img_w > 0 and img_h > 0:
                p_cols, p_rows = fit_image_cells(img_w, img_h, max_cols=max_cols, max_rows=max_rows)
            else:
                p_cols, p_rows = max_cols, min(max_rows, max(4, max_cols // 4))
            fallback_rows = _get_halfblock()
            if fallback_rows:
                # Pad/trim fallback lines to exact placement height so borders stay stable.
                body_rows = list(fallback_rows[:p_rows])
                while len(body_rows) < p_rows:
                    body_rows.append("")
            else:
                body_rows = [""] * p_rows
            placement = _KittyPlacement(
                png_bytes=png_bytes,
                abs_start_line=1,  # relative to start of this block (after caption line)
                cols=p_cols,
                rows=p_rows,
            )
            return ([caption, *body_rows], placement)

    hb_rows = _get_halfblock()
    if hb_rows:
        return ([caption, *hb_rows], None)
    return ([caption], None)


@dataclass(frozen=True)
class _PreparedFrame:
    """Immutable, reconciled frame snapshot passed into pure :func:`_paint_frame`."""

    term_w: int
    term_h: int
    header_h: int
    body_h: int
    inner_h: int
    body_top_row: int
    body_bot_row: int
    left_w: int
    right_w: int
    # Header
    breadcrumbs: str
    link_mode: LinkMode | None
    filter_query: str
    filtering: bool
    sel_count: int
    dl_jobs: tuple[DownloadJob, ...]
    downloads_badge_seen: bool
    update_notice: str | None
    # Body mode & overlays
    body_kind: BodyKind
    overlay_title: str = ""
    overlay_border: str = ""
    overlay_lines: tuple[str, ...] = ()
    overlay_hints: str = ""
    # Browser panes
    preview_border: str = ""
    raw_preview_title: str = ""
    rendered_preview: tuple[str, ...] = ()
    list_title_raw: str = ""
    list_window: tuple[VfsNode, ...] = ()
    list_scroll: int = 0
    list_cursor: int = 0
    list_selected: frozenset[str] = field(default_factory=frozenset)
    list_highlight_ids: frozenset[str] = field(default_factory=frozenset)
    left_special: tuple[str, str] | None = None
    # Footer
    pending_quit_confirm: bool = False
    pending_copy_evict_names: tuple[str, ...] = ()
    status: str = ""
    status_level: StatusLevel = "normal"
    link_footer_text: str = ""
    dir_progress: str = ""
    spinner_char: str = ""
    wide_preview: bool = False
    # Graphics output
    kitty_overlay: str = ""


def _compute_clamped_cursor(
    frame: _Frame,
    entries: Sequence[VfsNode],
    *,
    is_loading: bool,
) -> tuple[int, int, str | None]:
    """Pure equivalent of :meth:`BrowserState._clamp_cursor_for`."""
    if is_loading:
        return (frame.cursor, frame.scroll, frame.anchor_id)
    if not entries:
        return (0, 0, frame.anchor_id)
    if frame.anchor_id is not None:
        if 0 <= frame.cursor < len(entries) and entries[frame.cursor].id == frame.anchor_id:
            return (frame.cursor, frame.scroll, frame.anchor_id)
        for idx, node in enumerate(entries):
            if node.id == frame.anchor_id:
                return (idx, frame.scroll, frame.anchor_id)
    cur = max(0, min(frame.cursor, len(entries) - 1))
    return (cur, frame.scroll, entries[cur].id)


def _evaluate_status_for_frame(state: BrowserState) -> tuple[str, StatusLevel, bool, float | None, bool]:
    """Pure equivalent of refresh-clear + ``expire_status(on_keypress=False)``.

    Returns ``(status, status_level, clear_status, status_set_at, update_status_set_at)``.
    """
    if not state.status:
        return ("", state.status_level, False, state.status_set_at, False)
    if state.status_tag == "refresh" and state.loader is not None:
        if hasattr(state.loader, "has_active_loads"):
            if not state.loader.has_active_loads():
                return ("", "normal", True, None, False)
        else:
            st, _, _ = state.loader.get_children_state(state.current_node)
            if st != "loading":
                return ("", "normal", True, None, False)
    if state.status_kind == "busy":
        return (state.status, state.status_level, False, state.status_set_at, False)
    if state.status_set_at is None:
        return (state.status, state.status_level, False, state._clock(), True)
    age = state._clock() - state.status_set_at
    if state.status_kind == "light":
        if age >= _STATUS_LIGHT_TTL:
            return ("", "normal", True, None, False)
    elif age >= _STATUS_STICKY_MAX_TTL:
        return ("", "normal", True, None, False)
    return (state.status, state.status_level, False, state.status_set_at, False)


def _read_preview_content(
    state: BrowserState,
    target: VfsNode,
    *,
    spinner: str,
) -> _PreviewContent:
    """Read preview content for *target* without mutating ``state`` or splitting chrome strings."""
    if state.loader is not None:
        st, payload_text = state.loader.get_preview_state(target)
        if st == "loading":
            prog = state.current_dir_progress(target=target)
            msg = prog if prog else "Loading preview..."
            header_md = target.default_preview()
            status_line = f"{spinner} {msg}"
            return _PreviewContent(
                state="loading",
                text=f"{header_md}\n\n{status_line}",
                loading_header_md=header_md,
                loading_status=status_line,
            )
        if st == "error" or payload_text.startswith("Preview unavailable:"):
            return _PreviewContent(state="error", text=payload_text, error_message=payload_text)
        return _PreviewContent(state="ready", text=payload_text)

    dir_target = target.preview_dir_target()
    if (
        target.preview_loader is None
        and not target.wants_dir_preview()
        and dir_target.is_dir
        and dir_target._children_cache is not None
    ):
        return _PreviewContent(
            state="ready", text=format_dir_preview(target, dir_target._children_cache)
        )
    try:
        loaded = target.load_preview()
    except E3Error as exc:
        err_msg = f"Preview unavailable: {exc}"
        return _PreviewContent(state="error", text=err_msg, error_message=err_msg)
    if loaded.startswith("Preview unavailable:"):
        return _PreviewContent(state="error", text=loaded, error_message=loaded)
    return _PreviewContent(state="ready", text=loaded)


def _read_entries_for_frame(state: BrowserState) -> tuple[list[VfsNode], bool, str | None]:
    """Read current directory entries without mutating ``state`` caches or errors."""
    node = state.current_node
    if state.loader is not None:
        st, raw, err = state.loader.get_children_state(node)
        if st == "ready":
            return (state._filter_entries(list(raw)), False, None)
        if st == "error":
            return ([], False, err or "Failed to load")
        return ([], True, None)
    if node.id in state._entries_cache:
        return (
            state._filter_entries(list(state._entries_cache[node.id])),
            False,
            state._errors.get(node.id),
        )
    try:
        loaded = node.load_children()
    except E3Error as exc:
        return ([], False, str(exc))
    return (state._filter_entries(list(loaded)), False, None)


def _prepare_frame(
    state: BrowserState,
    console: Console,
    *,
    size: tuple[int, int] | None = None,
    render_cache: _RenderCache | None = None,
) -> tuple[_PreparedFrame, _FrameLayoutFeedback]:
    """Read-only frame preparation: compute immutable snapshot + layout feedback."""
    cache = render_cache if render_cache is not None else _RenderCache()
    if size is None:
        term_sz = shutil.get_terminal_size((console.size.width, console.size.height))
        cols, lines = term_sz.columns, term_sz.lines
    else:
        cols, lines = size
    term_w = max(24, cols)
    term_h = max(12, lines)
    header_h = 3
    footer_h = 3
    body_h = max(6, term_h - header_h - footer_h)
    inner_h = max(4, body_h - 2)  # top + bottom panel border
    body_top_row = header_h + 1
    body_bot_row = body_top_row + body_h - 1

    # Read status and directory entries without mutating state.
    eff_status, eff_status_level, eff_clear_status, eff_status_set_at, eff_update_status_set_at = (
        _evaluate_status_for_frame(state)
    )
    entries, loading_entries, current_err = _read_entries_for_frame(state)
    eff_frame_cursor, eff_frame_scroll, eff_frame_anchor_id = _compute_clamped_cursor(
        state.frame, entries, is_loading=loading_entries
    )
    target = entries[eff_frame_cursor] if (entries and not loading_entries) else state.current_node

    # Working copies of reconciled link/layout fields (never mutating state directly).
    eff_link_mode = state.link_mode
    eff_wide_preview = state.wide_preview
    eff_link_auto_expanded = state._link_auto_expanded
    eff_link_cursor = state.link_cursor
    eff_link_list_cursor = state.link_list_cursor
    eff_link_list_scroll = state.link_list_scroll
    eff_link_scroll_needed = state._link_scroll_needed
    eff_preview_links: list[_PreviewLink] = list(state._preview_links)
    eff_unique_links: list[_UniqueLink] = list(state._unique_links)
    eff_visible_link_hints: dict[str, int] = dict(state._visible_link_hints)
    eff_preview_links_synced_key = state._preview_links_synced_key
    eff_update_preview_links_synced_key = False
    eff_exit_link_mode = False
    eff_preview_scroll = state.preview_scroll
    eff_pdf_page = state.pdf_page
    eff_last_preview_max_scroll = state._last_preview_max_scroll
    eff_update_last_preview_max_scroll = False
    eff_last_help_max_scroll: int | None = None
    eff_help_scroll: int | None = None
    eff_downloads_cursor: int | None = None
    eff_downloads_scroll: int | None = None

    current_target_id = target.id
    if state._last_preview_node_id is not None and current_target_id != state._last_preview_node_id:
        eff_link_mode = None
        eff_link_scroll_needed = False
        eff_visible_link_hints = {}
        eff_exit_link_mode = True
        if eff_link_auto_expanded:
            eff_wide_preview = False
            eff_link_auto_expanded = False
        eff_link_cursor = 0
        eff_link_list_cursor = 0
        eff_link_list_scroll = 0
        eff_preview_links = []
        eff_unique_links = []
        eff_preview_links_synced_key = None
        eff_update_preview_links_synced_key = True

    left_w, right_w = _compute_pane_widths(
        term_w, wide_preview=eff_wide_preview, show_help=state.show_help
    )
    dl_jobs: tuple[DownloadJob, ...] = tuple(
        state.download_manager.snapshot() if state.download_manager is not None else ()
    )
    spinner = state.spinner_char()

    body_kind: BodyKind = "browser"
    overlay_title = ""
    overlay_border = ""
    overlay_lines: tuple[str, ...] = ()
    overlay_hints = ""

    preview_border = ""
    raw_preview_title = ""
    rendered_preview: tuple[str, ...] = ()
    list_title_raw = ""
    list_window: tuple[VfsNode, ...] = ()
    list_scroll = eff_frame_scroll
    list_cursor = eff_frame_cursor
    list_highlight_ids: frozenset[str] = frozenset()
    left_special: tuple[str, str] | None = None
    kitty_overlay = ""

    if state.show_help:
        body_kind = "help"
        all_help_lines = _render_help_lines(_content_budget(term_w), console)
        help_max_scroll = max(0, len(all_help_lines) - inner_h)
        eff_last_help_max_scroll = help_max_scroll
        eff_help_scroll = max(0, min(state.help_scroll, help_max_scroll))
        overlay_lines = tuple(all_help_lines[eff_help_scroll : eff_help_scroll + inner_h])
        overlay_title = "Keybindings (↑/↓ scroll, Esc/? close)"
        if help_max_scroll > 0:
            overlay_title += f" ({eff_help_scroll + 1}/{len(all_help_lines)})"
        overlay_border = _THEME.border_help
    elif state.download_confirm is not None:
        body_kind = "download_confirm"
        ov_title, ov_lines, ov_hints = build_confirm_overlay_lines(
            state.download_confirm,
            _content_budget(term_w),
            inner_h,
            spinner,
            display_width=_display_width,
            truncate_cells=_truncate_cells,
            sanitize=lambda s: _sanitize_terminal_text(s, multiline=False),
            style=lambda t, st: _style_str(t, st, console) if st else t,
        )
        overlay_title = ov_title
        overlay_lines = tuple(ov_lines)
        overlay_hints = ov_hints
        overlay_border = _THEME.border_active_mode if state.download_confirm.editing_path else _THEME.border_primary
    elif state.show_downloads:
        body_kind = "downloads"
        ov_title, ov_lines, ov_hints, new_cur, new_scroll = build_downloads_overlay_lines(
            list(dl_jobs),
            state.downloads_cursor,
            state.downloads_scroll,
            _content_budget(term_w),
            inner_h,
            spinner,
            display_width=_display_width,
            truncate_cells=_truncate_cells,
            sanitize=lambda s: _sanitize_terminal_text(s, multiline=False),
            style=lambda t, st: _style_str(t, st, console) if st else t,
        )
        eff_downloads_cursor = new_cur
        eff_downloads_scroll = new_scroll
        overlay_title = ov_title
        overlay_lines = tuple(ov_lines)
        overlay_hints = ov_hints
        overlay_border = _THEME.border_primary
    else:
        def _layout_preview(cur_left_w: int, cur_right_w: int) -> tuple[list[str], str, str, bool]:
            nonlocal eff_link_mode, eff_link_cursor, eff_link_list_cursor, eff_link_list_scroll
            nonlocal eff_link_scroll_needed, eff_preview_links, eff_unique_links, eff_visible_link_hints
            nonlocal eff_preview_links_synced_key, eff_update_preview_links_synced_key
            nonlocal eff_last_preview_max_scroll, eff_update_last_preview_max_scroll
            nonlocal eff_preview_scroll, eff_pdf_page, eff_exit_link_mode
            nonlocal eff_wide_preview, eff_link_auto_expanded
            local_kitty_overlay = ""
            preview_content_w = _content_budget(cur_right_w)
            right_x = cur_left_w + 1
            preview_content = _read_preview_content(state, target, spinner=spinner)
            loading_preview = preview_content.state == "loading"
            error_preview = preview_content.state == "error"
            payload = state.current_preview_payload(target=target)
            preview_text = preview_content.text
            rendered_preview = None
            total_lines = 0
            max_scroll = 0
            title_badge = ""
            extracted_links: list[_PreviewLink] = []
            seg_lines_for_render: list[list[Any]] | None = None
            text_lines_for_render: list[str] | None = None
            prefix_lines_for_render: list[str] | None = None
            suffix_lines_for_render: list[str] | None = None
            mixed_lines_for_render: list[_MixedPreviewLine] | None = None
            kitty_placements: list[_KittyPlacement] = []
            last_vis_start = 0
            last_vis_end = 0

            def _apply_focus_and_hints(
                all_lines_count: int,
                *,
                seg_lines: list[list[Any]] | None = None,
                text_lines: list[str] | None = None,
                prefix_lines: list[str] | None = None,
                suffix_lines: list[str] | None = None,
                mixed_lines: list[_MixedPreviewLine] | None = None,
            ) -> list[str]:
                nonlocal total_lines, max_scroll, last_vis_start, last_vis_end
                nonlocal eff_last_preview_max_scroll, eff_update_last_preview_max_scroll
                nonlocal eff_link_cursor, eff_preview_scroll, eff_link_scroll_needed, eff_visible_link_hints
                total_lines = all_lines_count
                max_scroll = max(0, total_lines - inner_h)
                eff_last_preview_max_scroll = max_scroll
                eff_update_last_preview_max_scroll = True
                if eff_link_mode == "focus" and eff_preview_links:
                    eff_link_cursor = max(0, min(eff_link_cursor, len(eff_preview_links) - 1))
                    if eff_link_scroll_needed:
                        t_line = eff_preview_links[eff_link_cursor].line
                        if t_line < eff_preview_scroll:
                            eff_preview_scroll = t_line
                        elif t_line >= eff_preview_scroll + inner_h:
                            eff_preview_scroll = t_line - inner_h + 1
                        eff_link_scroll_needed = False
                if loading_preview or loading_entries:
                    vis_start = 0
                else:
                    if eff_preview_scroll > max_scroll:
                        eff_preview_scroll = max_scroll
                    vis_start = eff_preview_scroll
                vis_end = vis_start + inner_h
                last_vis_start = vis_start
                last_vis_end = vis_end

                hint_map: dict[int, dict[int, tuple[str, bool]]] = {}
                focused: _PreviewLink | None = None
                if eff_link_mode == "focus" and eff_preview_links:
                    focused = eff_preview_links[eff_link_cursor]
                    new_hints: dict[str, int] = {}
                    hint_num = 1
                    for l_idx, lnk in enumerate(eff_preview_links):
                        if vis_start <= lnk.line < vis_end and hint_num <= 9:
                            key_ch = str(hint_num)
                            new_hints[key_ch] = l_idx
                            hint_map.setdefault(lnk.line, {})[lnk.col_start] = (
                                key_ch,
                                l_idx == eff_link_cursor,
                            )
                            hint_num += 1
                    eff_visible_link_hints = new_hints
                else:
                    eff_visible_link_hints = {}

                p_len = len(prefix_lines) if prefix_lines else 0
                out_vis: list[str] = []
                for abs_i in range(vis_start, min(vis_end, total_lines)):
                    if mixed_lines is not None and abs_i < len(mixed_lines):
                        m_line = mixed_lines[abs_i]
                        if isinstance(m_line, _MixedSegLine):
                            out_vis.append(
                                _render_segment_line_with_links(
                                    m_line.segments,
                                    console,
                                    line_idx=abs_i,
                                    focused_link=focused,
                                    hint_overlays=hint_map.get(abs_i),
                                )
                            )
                        else:
                            out_vis.append(m_line.text)
                    elif prefix_lines is not None and abs_i < p_len:
                        out_vis.append(prefix_lines[abs_i])
                    elif seg_lines is not None and (abs_i - p_len) < len(seg_lines):
                        out_vis.append(
                            _render_segment_line_with_links(
                                seg_lines[abs_i - p_len],
                                console,
                                line_idx=abs_i,
                                focused_link=focused,
                                hint_overlays=hint_map.get(abs_i),
                            )
                        )
                    elif text_lines is not None and (abs_i - p_len) < len(text_lines):
                        if focused is not None or hint_map.get(abs_i):
                            out_vis.append(
                                _render_segment_line_with_links(
                                    [Segment(text_lines[abs_i - p_len])],
                                    console,
                                    line_idx=abs_i,
                                    focused_link=focused,
                                    hint_overlays=hint_map.get(abs_i),
                                )
                            )
                        else:
                            out_vis.append(text_lines[abs_i - p_len])
                    elif suffix_lines is not None:
                        s_base = p_len + (
                            len(seg_lines)
                            if seg_lines is not None
                            else (len(text_lines) if text_lines is not None else 0)
                        )
                        s_idx = abs_i - s_base
                        if 0 <= s_idx < len(suffix_lines):
                            out_vis.append(suffix_lines[s_idx])
                return out_vis

            def _slice_lines(all_lines: list[str]) -> list[str]:
                return _apply_focus_and_hints(len(all_lines), text_lines=all_lines)

            if not state.raw_preview:
                dir_children = state.current_preview_dir_children(target=target)
                if loading_preview:
                    styled_loading = [
                        _style_str(line, _THEME.status_info, console)
                        for line in _wrap_visual_lines(preview_content.loading_status, preview_content_w)
                    ]
                    if preview_content.loading_header_md.strip():
                        try:
                            seg_lines_for_render = _render_markdown_lines(
                                preview_content.loading_header_md,
                                preview_content_w,
                                console,
                                cache.preview,
                                base_url=state.base_url,
                            )
                        except Exception:
                            text_lines_for_render = _wrap_visual_lines(
                                preview_content.loading_header_md, preview_content_w
                            )
                        suffix_lines_for_render = ["", *styled_loading]
                    else:
                        text_lines_for_render = styled_loading
                    extracted_links = []
                elif dir_children is not None and not error_preview:
                    n_items = len(dir_children)
                    title_badge = (
                        " [empty]"
                        if n_items == 0
                        else (" [1 item]" if n_items == 1 else f" [{n_items} items]")
                    )
                    header_segs, body_dir_lines = _build_dir_preview_content(
                        target,
                        dir_children,
                        preview_content_w,
                        console,
                        cache.preview,
                        max_rows=inner_h,
                        base_url=state.base_url,
                    )
                    if header_segs:
                        seg_lines_for_render = header_segs
                        suffix_lines_for_render = body_dir_lines
                        extracted_links = _extract_links_from_segment_lines(header_segs)
                    else:
                        text_lines_for_render = body_dir_lines
                elif payload is not None and payload.mode == "image" and payload.image_path is not None:
                    caps = (
                        state.loader._caps
                        if state.loader is not None and hasattr(state.loader, "_caps")
                        else detect_terminal_capabilities(console)
                    )
                    img_level = detect_image_preview_level(caps)
                    dims = payload.image_meta.get("dimensions", "")
                    title_badge = f" [IMG {dims} · {img_level}]" if dims else f" [IMG · {img_level}]"
                    img_rows_h = min(max(6, inner_h - 4), 24)
                    vis_lines, placement = _build_image_visual_block(
                        payload.image_path,
                        payload.image_meta,
                        label=target.label,
                        max_cols=preview_content_w,
                        max_rows=img_rows_h,
                        caps=caps,
                        render_cache=cache,
                        console=console,
                    )
                    prefix_lines_for_render = [*vis_lines, ""]
                    if placement is not None:
                        kitty_placements.append(placement)
                    try:
                        img_segs: list[list[Any]] | None = _render_markdown_lines(
                            payload.text,
                            preview_content_w,
                            console,
                            cache.preview,
                            base_url=state.base_url,
                        )
                        img_text_fallback: list[str] | None = None
                    except Exception:
                        img_segs = None
                        img_text_fallback = _wrap_visual_lines(payload.text, preview_content_w)
                    if img_segs is not None:
                        seg_lines_for_render = img_segs
                        extracted_links = _extract_links_from_segment_lines(
                            img_segs, line_offset=len(prefix_lines_for_render)
                        )
                    elif img_text_fallback is not None:
                        text_lines_for_render = img_text_fallback
                        extracted_links = _extract_links_from_text_lines(
                            img_text_fallback, line_offset=len(prefix_lines_for_render)
                        )
                elif payload is not None and payload.mode == "pdf" and payload.pdf_path is not None:
                    caps = (
                        state.loader._caps
                        if state.loader is not None and hasattr(state.loader, "_caps")
                        else detect_terminal_capabilities(console)
                    )
                    level = detect_pdf_preview_level(caps)
                    total_pages = max(1, payload.pdf_pages)
                    eff_pdf_page = max(1, min(eff_pdf_page, total_pages))
                    title_badge = f" [PDF p.{eff_pdf_page}/{total_pages} · {level}]"
                    try:
                        pdf_segs: list[list[Any]] | None = _render_markdown_lines(
                            payload.text,
                            preview_content_w,
                            console,
                            cache.preview,
                            base_url=state.base_url,
                        )
                        pdf_text_fallback: list[str] | None = None
                    except Exception:
                        pdf_segs = None
                        pdf_text_fallback = _wrap_visual_lines(payload.text, preview_content_w)
                    prefix_list: list[str] = []
                    if level == "halfblock":
                        img_rows_h = min(max(6, inner_h - 4), 24)
                        pdf_key = (
                            str(payload.pdf_path),
                            eff_pdf_page,
                            "halfblock",
                            preview_content_w,
                            img_rows_h,
                            console.color_system,
                            console.no_color,
                        )
                        if pdf_key in cache.pdf_halfblock:
                            cache.pdf_halfblock.move_to_end(pdf_key)
                            img_rows: list[str] | None = cache.pdf_halfblock[pdf_key]
                        else:
                            img_rows = render_pdf_page_halfblock(
                                payload.pdf_path,
                                eff_pdf_page,
                                max_cols=preview_content_w,
                                max_rows=img_rows_h,
                                caps=caps,
                            )
                            if img_rows:
                                cache.pdf_halfblock[pdf_key] = img_rows
                                while len(cache.pdf_halfblock) > _PREVIEW_CACHE_MAX:
                                    cache.pdf_halfblock.popitem(last=False)
                        if img_rows:
                            hdr = _format_preview_media_header(
                                f"PDF p.{eff_pdf_page}/{total_pages}",
                                "halfblock · [/] page, m raw",
                                preview_content_w,
                                console,
                            )
                            prefix_list = [hdr, *img_rows, ""]
                    elif level == "kitty" and eff_preview_scroll == 0 and eff_link_mode is None:
                        img_rows_h = min(max(6, inner_h - 4), 22)
                        max_px = max(240, preview_content_w * 12)
                        png_key = (str(payload.pdf_path), eff_pdf_page, max_px)
                        if png_key in cache.pdf_png:
                            cache.pdf_png.move_to_end(png_key)
                            png_bytes: bytes | None = cache.pdf_png[png_key]
                        else:
                            png_bytes = render_pdf_page_png(
                                payload.pdf_path,
                                eff_pdf_page,
                                max_px=max_px,
                                caps=caps,
                            )
                            if png_bytes:
                                cache.pdf_png[png_key] = png_bytes
                                while len(cache.pdf_png) > 16:
                                    cache.pdf_png.popitem(last=False)
                        if png_bytes:
                            hdr = _format_preview_media_header(
                                f"PDF p.{eff_pdf_page}/{total_pages}",
                                "kitty · [/] page, m raw, J text",
                                preview_content_w,
                                console,
                            )
                            prefix_list = [hdr, *([""] * img_rows_h), ""]
                            kitty_col = (right_x + 2) if cur_left_w else 3
                            local_kitty_overlay = encode_kitty_graphics(
                                png_bytes,
                                row=body_top_row + 2,
                                col=kitty_col,
                                cols=preview_content_w,
                                rows=img_rows_h,
                            )
                    prefix_lines_for_render = prefix_list or None
                    if pdf_segs is not None:
                        seg_lines_for_render = pdf_segs
                        extracted_links = _extract_links_from_segment_lines(
                            pdf_segs, line_offset=len(prefix_list)
                        )
                    elif pdf_text_fallback is not None:
                        text_lines_for_render = pdf_text_fallback
                        extracted_links = _extract_links_from_text_lines(
                            pdf_text_fallback, line_offset=len(prefix_list)
                        )
                else:
                    fmt_fn = target.meta.get("formatted_preview") if payload is None else None
                    formatted_card: str | None = None
                    if callable(fmt_fn) and not error_preview:
                        try:
                            candidate = fmt_fn()
                            if isinstance(candidate, str) and candidate.strip():
                                formatted_card = candidate
                        except Exception:
                            formatted_card = None

                    if formatted_card is not None:
                        title_badge = " [CARD]"
                        try:
                            seg_lines_for_render = _render_markdown_lines(
                                formatted_card,
                                preview_content_w,
                                console,
                                cache.preview,
                                base_url=state.base_url,
                            )
                            extracted_links = _extract_links_from_segment_lines(seg_lines_for_render)
                        except Exception:
                            text_lines_for_render = _wrap_visual_lines(formatted_card, preview_content_w)
                            extracted_links = _extract_links_from_text_lines(text_lines_for_render)
                    else:
                        syntax_lexer: str | None = None
                        if payload is not None and payload.mode == "syntax" and payload.lexer:
                            syntax_lexer = payload.lexer
                        elif (
                            payload is None
                            and preview_text.strip()
                            and not error_preview
                            and not _should_render_markdown(target, preview_text)
                        ):
                            syntax_lexer = detect_syntax_lexer(
                                target.label, kind=target.kind, code=preview_text
                            ) or detect_syntax_lexer(
                                target.rel_path, kind=target.kind, code=preview_text
                            )

                        if syntax_lexer:
                            title_badge = f" [{payload.badge}]" if (payload and payload.badge) else f" [{syntax_lexer}]"
                            try:
                                seg_lines_for_render = _render_syntax_lines(
                                    preview_text,
                                    syntax_lexer,
                                    preview_content_w,
                                    console,
                                    cache.syntax,
                                )
                                extracted_links = _extract_links_from_segment_lines(seg_lines_for_render)
                            except Exception:
                                seg_lines_for_render = None
                        elif (payload is not None and payload.mode == "markdown") or (
                            payload is None and _should_render_markdown(target, preview_text)
                        ):
                            if payload and payload.badge:
                                title_badge = f" [{payload.badge}]"
                            if (
                                payload is not None
                                and payload.mode == "markdown"
                                and payload.inline_images
                            ):
                                caps = (
                                    state.loader._caps
                                    if state.loader is not None and hasattr(state.loader, "_caps")
                                    else detect_terminal_capabilities(console)
                                )
                                inline_max_h = min(max(6, inner_h - 6), 14)
                                built_mixed: list[_MixedPreviewLine] = []
                                built_links: list[_PreviewLink] = []
                                rendered_img_count = 0
                                md_parts = split_markdown_inline_images(preview_text)
                                try:
                                    for p_kind, p_val in md_parts:
                                        if p_kind == "md":
                                            if not str(p_val):
                                                continue
                                            chunk_segs = _render_markdown_lines(
                                                str(p_val),
                                                preview_content_w,
                                                console,
                                                cache.preview,
                                                base_url=state.base_url,
                                            )
                                            built_links.extend(
                                                _extract_links_from_segment_lines(
                                                    chunk_segs, line_offset=len(built_mixed)
                                                )
                                            )
                                            for seg_line in chunk_segs:
                                                built_mixed.append(_MixedSegLine(seg_line))
                                        elif p_kind == "image":
                                            hydrated = payload.inline_images.get(p_val.url)
                                            if hydrated is None:
                                                alt_txt = p_val.alt or p_val.url
                                                fb_segs = _render_markdown_lines(
                                                    f"![{alt_txt}]({p_val.url})",
                                                    preview_content_w,
                                                    console,
                                                    cache.preview,
                                                    base_url=state.base_url,
                                                )
                                                built_links.extend(
                                                    _extract_links_from_segment_lines(
                                                        fb_segs, line_offset=len(built_mixed)
                                                    )
                                                )
                                                for seg_line in fb_segs:
                                                    built_mixed.append(_MixedSegLine(seg_line))
                                                continue
                                            img_path = hydrated.path
                                            i_meta = hydrated.meta
                                            block_start = len(built_mixed)
                                            browser_img_url = to_browser_pluginfile_url(
                                                p_val.url, state.base_url or None
                                            )
                                            img_label = (
                                                p_val.alt
                                                or unquote(Path(urlsplit(p_val.url).path).name)
                                                or "image"
                                            )
                                            block_lines, placement = _build_image_visual_block(
                                                img_path,
                                                i_meta,
                                                label=img_label,
                                                max_cols=preview_content_w,
                                                max_rows=inline_max_h,
                                                caps=caps,
                                                render_cache=cache,
                                                console=console,
                                            )
                                            img_level = detect_image_preview_level(caps)
                                            dims = i_meta.get("dimensions", "")
                                            caption_parts: list[str] = []
                                            if img_label:
                                                caption_parts.append(img_label)
                                            if dims:
                                                caption_parts.append(dims)
                                            caption_parts.append(img_level)
                                            hdr_segs, link_start, link_end = (
                                                _format_preview_media_header_segments(
                                                    "IMG",
                                                    " · ".join(caption_parts),
                                                    preview_content_w,
                                                    console,
                                                    link_url=browser_img_url,
                                                )
                                            )
                                            built_mixed.append(_MixedSegLine(hdr_segs))
                                            for b_line in block_lines[1:]:
                                                built_mixed.append(_MixedAnsiLine(b_line))
                                            built_mixed.append(_MixedAnsiLine(""))
                                            built_links.append(
                                                _PreviewLink(
                                                    url=browser_img_url,
                                                    label=img_label,
                                                    line=block_start,
                                                    col_start=link_start,
                                                    col_end=link_end,
                                                    local_path=img_path,
                                                )
                                            )
                                            if placement is not None:
                                                kitty_placements.append(
                                                    _KittyPlacement(
                                                        png_bytes=placement.png_bytes,
                                                        abs_start_line=block_start
                                                        + placement.abs_start_line,
                                                        cols=placement.cols,
                                                        rows=placement.rows,
                                                    )
                                                )
                                            rendered_img_count += 1
                                    if built_mixed:
                                        mixed_lines_for_render = built_mixed
                                        extracted_links = built_links
                                        if rendered_img_count > 0:
                                            if title_badge:
                                                title_badge = (
                                                    f" [{title_badge.strip(' []')} · "
                                                    f"{rendered_img_count} img]"
                                                )
                                            else:
                                                title_badge = f" [{rendered_img_count} img]"
                                except Exception:
                                    mixed_lines_for_render = None
                                    kitty_placements.clear()
                            if mixed_lines_for_render is None:
                                try:
                                    seg_lines_for_render = _render_markdown_lines(
                                        preview_text,
                                        preview_content_w,
                                        console,
                                        cache.preview,
                                        base_url=state.base_url,
                                    )
                                    extracted_links = _extract_links_from_segment_lines(
                                        seg_lines_for_render
                                    )
                                except Exception:
                                    seg_lines_for_render = None
                        elif payload is not None and payload.mode == "plain" and payload.badge:
                            title_badge = f" [{payload.badge}]"

            if (
                mixed_lines_for_render is None
                and seg_lines_for_render is None
                and text_lines_for_render is None
            ):
                wrapped_lines = _wrap_visual_lines(preview_text, preview_content_w)
                if not state.raw_preview and error_preview:
                    err_lines = _wrap_visual_lines(preview_content.error_message, preview_content_w)
                    text_lines_for_render = [
                        _style_str(line, _THEME.status_error_strong, console)
                        for line in err_lines
                    ]
                    extracted_links = []
                else:
                    text_lines_for_render = wrapped_lines
                    extracted_links = _extract_links_from_text_lines(text_lines_for_render)

            eff_preview_links = extracted_links
            eff_unique_links = _build_unique_links(extracted_links)
            if not loading_preview:
                eff_preview_links_synced_key = (target.id, state.raw_preview, eff_pdf_page)
                eff_update_preview_links_synced_key = True
            if eff_link_mode is not None and not extracted_links:
                eff_link_mode = None
                eff_link_scroll_needed = False
                eff_visible_link_hints = {}
                eff_exit_link_mode = True
                if eff_link_auto_expanded:
                    eff_wide_preview = False
                    eff_link_auto_expanded = False
                return ([], "", "", True)

            if eff_link_mode == "list":
                local_kitty_overlay = ""
                (
                    rendered_preview,
                    total_lines,
                    max_scroll,
                    eff_link_list_cursor,
                    eff_link_list_scroll,
                ) = _render_unique_links_lines(
                    eff_unique_links,
                    eff_link_list_cursor,
                    eff_link_list_scroll,
                    state.base_url,
                    preview_content_w,
                    inner_h,
                    console,
                )
                raw_preview_title = f"Links: {_node_full_label(target)} ({total_lines} unique)"
            else:
                if mixed_lines_for_render is not None:
                    total_count = len(mixed_lines_for_render)
                else:
                    total_count = (
                        (len(prefix_lines_for_render) if prefix_lines_for_render else 0)
                        + (
                            len(seg_lines_for_render)
                            if seg_lines_for_render is not None
                            else (len(text_lines_for_render) if text_lines_for_render is not None else 0)
                        )
                        + (len(suffix_lines_for_render) if suffix_lines_for_render else 0)
                    )
                rendered_preview = _apply_focus_and_hints(
                    total_count,
                    seg_lines=seg_lines_for_render,
                    text_lines=text_lines_for_render,
                    prefix_lines=prefix_lines_for_render,
                    suffix_lines=suffix_lines_for_render,
                    mixed_lines=mixed_lines_for_render,
                )
                if kitty_placements and eff_link_mode is None:
                    kitty_col = (right_x + 2) if cur_left_w else 3
                    overlay_parts: list[str] = []
                    for p in kitty_placements:
                        if p.abs_start_line >= last_vis_start and (p.abs_start_line + p.rows) <= last_vis_end:
                            screen_row = body_top_row + 1 + (p.abs_start_line - last_vis_start)
                            overlay_parts.append(
                                encode_kitty_graphics(
                                    p.png_bytes,
                                    row=screen_row,
                                    col=kitty_col,
                                    cols=p.cols,
                                    rows=p.rows,
                                )
                            )
                    if overlay_parts:
                        local_kitty_overlay = "".join(overlay_parts)
                raw_preview_title = f"Preview: {_node_full_label(target)}"
                if state.raw_preview:
                    raw_preview_title += " [RAW]"
                elif title_badge:
                    raw_preview_title += title_badge
                if loading_preview:
                    raw_preview_title += " (loading...)"
                elif max_scroll > 0:
                    raw_preview_title += f" ({eff_preview_scroll + 1}/{total_lines})"

            return (rendered_preview or [], raw_preview_title, local_kitty_overlay, False)


        if right_w > 0:
            prev_lines, raw_preview_title, kitty_overlay, exited_link_mode = _layout_preview(left_w, right_w)
            rendered_preview = tuple(prev_lines)
            if exited_link_mode:
                left_w, right_w = _compute_pane_widths(
                    term_w, wide_preview=eff_wide_preview, show_help=state.show_help
                )
                if right_w > 0:
                    prev_lines, raw_preview_title, kitty_overlay, _ = _layout_preview(left_w, right_w)
                    rendered_preview = tuple(prev_lines)
                else:
                    raw_preview_title = ""
                    kitty_overlay = ""
                    rendered_preview = ()

        preview_border = _THEME.border_active_mode if eff_link_mode is not None else _THEME.border_secondary

        if left_w > 0:
            if entries and not loading_entries:
                if eff_frame_cursor < eff_frame_scroll:
                    eff_frame_scroll = eff_frame_cursor
                elif eff_frame_cursor >= eff_frame_scroll + inner_h:
                    eff_frame_scroll = eff_frame_cursor - inner_h + 1
            list_scroll = eff_frame_scroll
            list_cursor = eff_frame_cursor
            list_window = tuple(entries[list_scroll : list_scroll + inner_h])
            list_highlight_ids = state.frame.highlight_ids
            list_title_raw = (
                f"{state.current_node.label} (loading...)"
                if loading_entries
                else f"{state.current_node.label} ({len(entries)})"
            )
            left_msg_w = max(8, _content_budget(left_w) - 1)
            if current_err:
                left_special = (
                    _truncate_cells(f"Error: {current_err}", left_msg_w),
                    _THEME.status_error_strong,
                )
            elif loading_entries:
                prog = state.current_dir_progress(target=target)
                msg = (
                    f"{spinner} {prog}"
                    if prog
                    else f"{spinner} Loading {state.current_node.label}..."
                )
                left_special = (
                    _truncate_cells(msg, left_msg_w),
                    _THEME.status_info_strong,
                )
            elif not entries:
                left_special = (
                    "(no matches)" if state.frame.filter_query else "(empty)",
                    _THEME.text_muted,
                )

    footer_inner_w = _content_budget(term_w)
    link_footer_text = ""
    if eff_link_mode is not None:
        if eff_link_mode == "list":
            if eff_unique_links:
                u_idx = max(0, min(eff_link_list_cursor, len(eff_unique_links) - 1))
                u = eff_unique_links[u_idx]
                foc_lnk: _PreviewLink | None = _PreviewLink(
                    url=u.url, label=u.label, line=0, col_start=0, col_end=0, local_path=u.local_path
                )
                link_footer_text = _format_link_footer_bar_from_parts(
                    eff_link_mode, foc_lnk, u_idx + 1, len(eff_unique_links), state.base_url, footer_inner_w, console
                )
            else:
                link_footer_text = _format_link_footer_bar_from_parts(
                    eff_link_mode, None, 0, 0, state.base_url, footer_inner_w, console
                )
        else:
            if eff_preview_links:
                p_idx = max(0, min(eff_link_cursor, len(eff_preview_links) - 1))
                foc_lnk = eff_preview_links[p_idx]
                link_footer_text = _format_link_footer_bar_from_parts(
                    eff_link_mode, foc_lnk, p_idx + 1, len(eff_preview_links), state.base_url, footer_inner_w, console
                )
            else:
                link_footer_text = _format_link_footer_bar_from_parts(
                    eff_link_mode, None, 0, 0, state.base_url, footer_inner_w, console
                )

    copy_evict_names = (
        state.pending_copy_confirm.evict_names
        if state.pending_copy_confirm is not None
        else ()
    )
    dir_prog_str = state.current_dir_progress(target=target) or ""

    prepared = _PreparedFrame(
        term_w=term_w,
        term_h=term_h,
        header_h=header_h,
        body_h=body_h,
        inner_h=inner_h,
        body_top_row=body_top_row,
        body_bot_row=body_bot_row,
        left_w=left_w,
        right_w=right_w,
        breadcrumbs=state.breadcrumbs,
        link_mode=eff_link_mode,
        filter_query=state.frame.filter_query,
        filtering=state.filtering,
        sel_count=len(state.selected),
        dl_jobs=dl_jobs,
        downloads_badge_seen=state._downloads_badge_seen,
        update_notice=state.update_notice,
        body_kind=body_kind,
        overlay_title=overlay_title,
        overlay_border=overlay_border,
        overlay_lines=overlay_lines,
        overlay_hints=overlay_hints,
        preview_border=preview_border,
        raw_preview_title=raw_preview_title,
        rendered_preview=rendered_preview,
        list_title_raw=list_title_raw,
        list_window=list_window,
        list_scroll=list_scroll,
        list_cursor=list_cursor,
        list_selected=frozenset(state.selected),
        list_highlight_ids=list_highlight_ids,
        left_special=left_special,
        pending_quit_confirm=state.pending_quit_confirm,
        pending_copy_evict_names=copy_evict_names,
        status=eff_status,
        status_level=eff_status_level,
        link_footer_text=link_footer_text,
        dir_progress=dir_prog_str,
        spinner_char=spinner,
        wide_preview=eff_wide_preview,
        kitty_overlay=kitty_overlay,
    )

    feedback = _FrameLayoutFeedback(
        last_term_w=term_w,
        last_inner_h=inner_h,
        last_preview_node_id=current_target_id,
        clear_status=eff_clear_status,
        status_set_at=eff_status_set_at,
        update_status_set_at=eff_update_status_set_at,
        exit_link_mode=eff_exit_link_mode,
        link_cursor=eff_link_cursor if (eff_link_cursor != state.link_cursor or eff_exit_link_mode) else None,
        link_list_cursor=(
            eff_link_list_cursor
            if (eff_link_list_cursor != state.link_list_cursor or eff_exit_link_mode)
            else None
        ),
        link_list_scroll=(
            eff_link_list_scroll
            if (eff_link_list_scroll != state.link_list_scroll or eff_exit_link_mode)
            else None
        ),
        link_scroll_needed=(
            eff_link_scroll_needed if eff_link_scroll_needed != state._link_scroll_needed else None
        ),
        preview_links=tuple(eff_preview_links) if body_kind == "browser" else None,
        unique_links=tuple(eff_unique_links) if body_kind == "browser" else None,
        visible_link_hints=tuple(eff_visible_link_hints.items()) if body_kind == "browser" else None,
        preview_links_synced_key=eff_preview_links_synced_key,
        update_preview_links_synced_key=eff_update_preview_links_synced_key,
        last_preview_max_scroll=eff_last_preview_max_scroll,
        update_last_preview_max_scroll=eff_update_last_preview_max_scroll,
        preview_scroll=eff_preview_scroll if eff_preview_scroll != state.preview_scroll else None,
        pdf_page=eff_pdf_page if eff_pdf_page != state.pdf_page else None,
        last_help_max_scroll=eff_last_help_max_scroll,
        help_scroll=eff_help_scroll,
        downloads_cursor=eff_downloads_cursor,
        downloads_scroll=eff_downloads_scroll,
        frame_cursor=eff_frame_cursor if eff_frame_cursor != state.frame.cursor else None,
        frame_scroll=eff_frame_scroll if eff_frame_scroll != state.frame.scroll else None,
        frame_anchor_id=eff_frame_anchor_id,
        update_frame_anchor_id=(eff_frame_anchor_id != state.frame.anchor_id),
    )
    return (prepared, feedback)

def _paint_frame(frame: _PreparedFrame, console: Console) -> list[str]:
    """Render absolute-positioned ANSI rows purely from an immutable :class:`_PreparedFrame`."""
    term_w = frame.term_w
    term_h = frame.term_h
    inner_h = frame.inner_h
    body_top_row = frame.body_top_row
    body_bot_row = frame.body_bot_row
    left_w = frame.left_w
    right_w = frame.right_w
    sel_count = frame.sel_count
    rows: list[str] = []

    # Header (rows 1..3)
    header_prefix = "e3:// "
    header_suffix_items: list[tuple[str, str]] = []
    if frame.link_mode == "list":
        header_suffix_items.append(("[LINKS:LIST]", _THEME.status_warning_strong))
    elif frame.link_mode == "focus":
        header_suffix_items.append(("[LINKS]", _THEME.status_warning_strong))
    if frame.filter_query or frame.filtering:
        clean_filter = _sanitize_terminal_text(frame.filter_query, multiline=False)
        header_suffix_items.append(
            (f"[/{clean_filter}{'_' if frame.filtering else ''}]", _THEME.status_warning_strong)
        )
    if sel_count:
        header_suffix_items.append((f"[{sel_count} selected]", _THEME.status_success_strong))
    dl_badge = format_download_header_badge(list(frame.dl_jobs), seen=frame.downloads_badge_seen)
    if dl_badge is not None:
        header_suffix_items.append(dl_badge)
    if frame.update_notice and term_w >= _DUAL_PANE_MIN_WIDTH:
        header_suffix_items.append(
            (_sanitize_terminal_text(frame.update_notice, multiline=False), _THEME.status_warning_strong)
        )
    header_suffix = "  ".join(text for text, _ in header_suffix_items)
    header_inner_w = _content_budget(term_w)
    suffix_reserve = (_display_width(header_suffix) + 2) if header_suffix else 0
    crumbs_budget = max(4, header_inner_w - _display_width(header_prefix) - suffix_reserve)
    crumbs_str = _truncate_cells(frame.breadcrumbs, crumbs_budget)

    rows.append("\x1b[1;1H\x1b[0m\x1b[2K" + _box_top_row(1, 1, term_w, _THEME.border_primary, None, console))
    header_row = [
        "\x1b[2;1H\x1b[0m\x1b[2K",
        f"\x1b[2;1H{_style_str('│', _THEME.border_primary, console)}",
        f"\x1b[2;3H{_style_str(header_prefix, _THEME.status_info_strong, console)}",
        _style_str(crumbs_str, _THEME.text_strong, console),
    ]
    if header_suffix_items:
        suffix_col = max(3, term_w - 1 - _display_width(header_suffix))
        styled_suffix = "  ".join(_style_str(text, st, console) for text, st in header_suffix_items)
        header_row.append(
            f"\x1b[2;{suffix_col}H\x1b[0m\x1b[K{styled_suffix}"
        )
    header_row.append(f"\x1b[2;{term_w}H\x1b[0m\x1b[K{_style_str('│', _THEME.border_primary, console)}\x1b[0m")
    rows.append("".join(header_row))
    rows.append("\x1b[3;1H\x1b[0m\x1b[2K" + _box_bottom_row(3, 1, term_w, _THEME.border_primary, console))

    # Body
    if frame.body_kind != "browser":
        border_col = frame.overlay_border
        rows.append(
            f"\x1b[{body_top_row};1H\x1b[0m\x1b[2K"
            + _box_top_row(body_top_row, 1, term_w, border_col, frame.overlay_title, console)
        )
        for offset in range(inner_h):
            r = body_top_row + 1 + offset
            text_line = frame.overlay_lines[offset] if offset < len(frame.overlay_lines) else ""
            rows.append(
                f"\x1b[{r};1H\x1b[0m\x1b[2K"
                f"\x1b[{r};1H{_style_str('│', border_col, console)}"
                f"\x1b[{r};3H{text_line}"
                f"\x1b[{r};{term_w}H\x1b[0m\x1b[K{_style_str('│', border_col, console)}\x1b[0m"
            )
        rows.append(
            f"\x1b[{body_bot_row};1H\x1b[0m\x1b[2K"
            + _box_bottom_row(body_bot_row, 1, term_w, border_col, console)
        )
    elif left_w == 0:
        rows.append(
            f"\x1b[{body_top_row};1H\x1b[0m\x1b[2K"
            + _box_top_row(body_top_row, 1, term_w, frame.preview_border, frame.raw_preview_title, console)
        )
        for offset in range(inner_h):
            r = body_top_row + 1 + offset
            p_line = frame.rendered_preview[offset] if offset < len(frame.rendered_preview) else ""
            rows.append(
                f"\x1b[{r};1H\x1b[0m\x1b[2K"
                f"\x1b[{r};1H{_style_str('│', frame.preview_border, console)}"
                f"\x1b[{r};3H{p_line}"
                f"\x1b[{r};{term_w}H\x1b[0m\x1b[K{_style_str('│', frame.preview_border, console)}\x1b[0m"
            )
        rows.append(
            f"\x1b[{body_bot_row};1H\x1b[0m\x1b[2K"
            + _box_bottom_row(body_bot_row, 1, term_w, frame.preview_border, console)
        )
    else:
        left_inner_w = max(11, left_w - 5)  # borders + left padding (2) + right padding (1)
        right_x = left_w + 1
        top_row = (
            f"\x1b[{body_top_row};1H\x1b[0m\x1b[2K"
            + _box_top_row(body_top_row, 1, left_w, _THEME.border_primary, frame.list_title_raw, console)
        )
        if right_w > 0:
            top_row += _box_top_row(
                body_top_row, right_x, right_w, frame.preview_border, frame.raw_preview_title, console
            )
        rows.append(top_row)

        for offset in range(inner_h):
            r = body_top_row + 1 + offset
            parts = [
                f"\x1b[{r};1H\x1b[0m\x1b[2K",
                f"\x1b[{r};1H{_style_str('│', _THEME.border_primary, console)}",
            ]
            if frame.left_special is not None:
                if offset == 0:
                    msg, msg_style = frame.left_special
                    parts.append(f"\x1b[{r};4H{_style_str(msg, msg_style, console)}")
            elif offset < len(frame.list_window):
                node = frame.list_window[offset]
                idx = frame.list_scroll + offset
                is_cur = idx == frame.list_cursor
                is_sel = node.id in frame.list_selected
                is_hl = node.id in frame.list_highlight_ids
                chk, name_str, info_str = _format_list_row(
                    node,
                    is_sel=is_sel,
                    inner_width=left_inner_w,
                    show_checkbox=bool(sel_count),
                )
                if is_cur:
                    cur_name_style = (
                        _THEME.item_selected_cursor
                        if is_sel
                        else (
                            _THEME.item_highlight_cursor
                            if is_hl
                            else (
                                _THEME.item_dir_cursor
                                if node.is_dir
                                else (
                                    _THEME.text_disabled_cursor
                                    if not node.downloadable
                                    else _THEME.text_strong
                                )
                            )
                        )
                    )
                    use_prefix_style = (
                        bool(_node_prefix(node))
                        and not is_sel
                        and not is_hl
                        and node.downloadable
                    )
                    styled_name = _style_name_with_prefix(
                        name_str,
                        use_prefix_style,
                        cur_name_style,
                        _THEME.item_prefix_cursor,
                        console,
                    )
                    parts.append(f"\x1b[{r};3H{_style_str('▎', _THEME.cursor_browse, console)}")
                    if chk:
                        cur_chk_style = (
                            _THEME.item_selected_cursor
                            if is_sel
                            else (_THEME.text_disabled_cursor if not node.downloadable else _THEME.cursor_browse)
                        )
                        parts.append(
                            f"\x1b[{r};4H{_style_str(chk, cur_chk_style, console)}"
                            " "
                            f"{styled_name}"
                        )
                    else:
                        parts.append(f"\x1b[{r};4H{styled_name}")
                    if info_str:
                        cur_info_style = (
                            _THEME.item_upcoming_meta
                            if (is_hl or node.meta.get("overview_bucket") == "upcoming")
                            else _THEME.text_default
                        )
                        info_col = max(4, left_w - 1 - _display_width(info_str))
                        styled_info = _style_row_metadata(node, info_str, cur_info_style, console)
                        if info_col > 4:
                            parts.append(
                                f"\x1b[{r};{info_col - 1}H\x1b[0m\x1b[K {styled_info}"
                            )
                        else:
                            parts.append(
                                f"\x1b[{r};{info_col}H\x1b[0m\x1b[K{styled_info}"
                            )
                else:
                    if is_hl:
                        parts.append(f"\x1b[{r};3H{_style_str('•', _THEME.highlight_marker, console)}")
                    chk_style = (
                        _THEME.item_selected_cursor
                        if is_sel
                        else (_THEME.text_disabled if not node.downloadable else _THEME.text_default)
                    )
                    name_style = (
                        _THEME.item_selected
                        if is_sel
                        else (
                            _THEME.item_highlight
                            if is_hl
                            else (
                                _THEME.item_dir
                                if node.is_dir
                                else (
                                    _THEME.text_disabled
                                    if not node.downloadable
                                    else _THEME.text_default
                                )
                            )
                        )
                    )
                    use_prefix_style = (
                        bool(_node_prefix(node))
                        and not is_sel
                        and not is_hl
                        and node.downloadable
                    )
                    styled_name = _style_name_with_prefix(
                        name_str,
                        use_prefix_style,
                        name_style,
                        _THEME.item_prefix,
                        console,
                    )
                    if chk:
                        parts.append(
                            f"\x1b[{r};4H{_style_str(chk, chk_style, console)}"
                            " "
                            f"{styled_name}"
                        )
                    else:
                        parts.append(f"\x1b[{r};4H{styled_name}")
                    if info_str:
                        row_info_style = (
                            _THEME.item_upcoming_meta
                            if (is_hl or node.meta.get("overview_bucket") == "upcoming")
                            else _THEME.text_muted
                        )
                        info_col = max(4, left_w - 1 - _display_width(info_str))
                        styled_info = _style_row_metadata(node, info_str, row_info_style, console)
                        if info_col > 4:
                            parts.append(
                                f"\x1b[{r};{info_col - 1}H\x1b[0m\x1b[K {styled_info}"
                            )
                        else:
                            parts.append(
                                f"\x1b[{r};{info_col}H\x1b[0m\x1b[K{styled_info}"
                            )

            # Isolation barrier: wipe left spillover before painting left right-border.
            parts.append(f"\x1b[{r};{left_w}H\x1b[0m\x1b[K{_style_str('│', _THEME.border_primary, console)}")
            if right_w > 0:
                parts.append(f"\x1b[{r};{right_x}H{_style_str('│', frame.preview_border, console)}")
                p_line = frame.rendered_preview[offset] if offset < len(frame.rendered_preview) else ""
                parts.append(f"\x1b[{r};{right_x + 2}H{p_line}")
                parts.append(
                    f"\x1b[{r};{term_w}H\x1b[0m\x1b[K{_style_str('│', frame.preview_border, console)}\x1b[0m"
                )
            else:
                parts.append("\x1b[0m")
            rows.append("".join(parts))

        bot_row = (
            f"\x1b[{body_bot_row};1H\x1b[0m\x1b[2K"
            + _box_bottom_row(body_bot_row, 1, left_w, _THEME.border_primary, console)
        )
        if right_w > 0:
            bot_row += _box_bottom_row(body_bot_row, right_x, right_w, frame.preview_border, console)
        rows.append(bot_row)

    # Footer (rows term_h - 2 .. term_h)
    footer_top = term_h - 2
    footer_mid = term_h - 1
    footer_bot = term_h
    footer_inner_w = _content_budget(term_w)
    if frame.pending_quit_confirm:
        prompt = "Active download(s) still running — quit and cancel? [y/N]"
        footer_text = _style_str(_truncate_cells(prompt, footer_inner_w), _THEME.status_warning_strong, console)
    elif frame.pending_copy_evict_names:
        names = ", ".join(frame.pending_copy_evict_names[:3])
        if len(frame.pending_copy_evict_names) > 3:
            names += f" +{len(frame.pending_copy_evict_names) - 3}"
        prompt = f"Evict recent clipboard file(s) ({names})? [y/N] (tune E3_COPY_CACHE_MB)"
        footer_text = _style_str(_truncate_cells(prompt, footer_inner_w), _THEME.status_warning_strong, console)
    elif frame.body_kind in ("download_confirm", "downloads"):
        footer_text = _style_str(_truncate_cells(frame.overlay_hints, footer_inner_w), _THEME.text_muted, console)
    elif frame.status:
        status_style = _THEME.status_error_strong if frame.status_level == "error" else _THEME.status_warning_strong
        footer_text = _style_str(
            _truncate_cells(frame.status, footer_inner_w), status_style, console
        )
    elif frame.link_mode is not None:
        footer_text = frame.link_footer_text
    elif frame.dir_progress:
        footer_text = _style_str(
            _truncate_cells(f"{frame.spinner_char} {frame.dir_progress}", footer_inner_w),
            _THEME.status_info,
            console,
        )
    else:
        dl_bar = format_download_footer_bar(
            list(frame.dl_jobs),
            footer_inner_w,
            display_width=_display_width,
            truncate_cells=_truncate_cells,
        )
        if dl_bar is not None:
            footer_text = _style_str(dl_bar, _THEME.status_info, console)
        else:
            if frame.wide_preview:
                hints = "↑/↓ scroll · PgUp/PgDn half-page · g/G top/end · m raw · f/u links · o web · y copy · d dl · Esc/Tab back"
            else:
                hints = "↑/↓ · →/← · J/K preview · o web · f/u links · Space sel · y/Y copy · d dl · t tasks · / filter · ? help · q quit"
            footer_text = _style_str(_truncate_cells(hints, footer_inner_w), _THEME.text_muted, console)
    rows.append(
        f"\x1b[{footer_top};1H\x1b[0m\x1b[2K"
        + _box_top_row(footer_top, 1, term_w, _THEME.border_muted, None, console)
    )
    rows.append(
        f"\x1b[{footer_mid};1H\x1b[0m\x1b[2K"
        f"\x1b[{footer_mid};1H{_style_str('│', _THEME.border_muted, console)}"
        f"\x1b[{footer_mid};3H{footer_text}"
        f"\x1b[{footer_mid};{term_w}H\x1b[0m\x1b[K{_style_str('│', _THEME.border_muted, console)}\x1b[0m"
    )
    rows.append(
        f"\x1b[{footer_bot};1H\x1b[0m\x1b[2K"
        + _box_bottom_row(footer_bot, 1, term_w, _THEME.border_muted, console)
    )
    return rows


def _build_frame_rows(
    state: BrowserState,
    console: Console,
    *,
    size: tuple[int, int] | None = None,
    render_cache: _RenderCache | None = None,
) -> _FrameResult:
    """Build self-contained ANSI rows strictly read-only on ``state``."""
    prepared, feedback = _prepare_frame(state, console, size=size, render_cache=render_cache)
    rows = _paint_frame(prepared, console)
    return _FrameResult(
        rows=rows,
        size=(prepared.term_w, prepared.term_h),
        kitty_overlay=prepared.kitty_overlay,
        feedback=feedback,
    )


def _render_frame(
    state: BrowserState,
    console: Console,
    *,
    size: tuple[int, int] | None = None,
    clear_screen: bool = False,
    render_cache: _RenderCache | None = None,
) -> str:
    """Render one complete synchronized ANSI frame and commit its layout feedback."""
    state.current_entries()
    res = _build_frame_rows(state, console, size=size, render_cache=render_cache)
    state.apply_frame_feedback(res.feedback)
    prefix = "\x1b[?2026h\x1b[?7l\x1b[?25l" + ("\x1b[2J" if clear_screen else "")
    suffix = "\x1b[0m\x1b[?7h\x1b[?2026l"
    return prefix + "".join(res.rows) + suffix


@dataclass
class _FrameDiffer:
    """Row-level ANSI frame differ relying on self-contained positioned rows."""

    prev_rows: list[str] = field(default_factory=list)
    prev_size: tuple[int, int] | None = None

    def reset(self) -> None:
        self.prev_rows.clear()
        self.prev_size = None

    def diff(
        self,
        rows: list[str],
        size: tuple[int, int],
        *,
        force_full: bool = False,
    ) -> str:
        full = force_full or self.prev_size != size or len(rows) != len(self.prev_rows)
        need_clear = (self.prev_size is not None and self.prev_size != size) or force_full
        if full:
            emitted = rows
        else:
            emitted = [new for old, new in zip(self.prev_rows, rows) if old != new]
        self.prev_rows = list(rows)
        self.prev_size = size
        if not emitted and not need_clear:
            return ""
        prefix = "\x1b[?2026h\x1b[?7l\x1b[?25l" + ("\x1b[2J" if need_clear else "")
        suffix = "\x1b[0m\x1b[?7h\x1b[?2026l"
        return prefix + "".join(emitted) + suffix


def _write_frame(payload: str) -> None:
    """Write a complete frame payload to stdout in a single call and flush."""
    if not payload:
        return
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(payload.encode("utf-8", errors="replace"))
        buf.flush()
    else:
        sys.stdout.write(payload)
        sys.stdout.flush()


def _prompt_output_dir(default_dir: Path, input_fn: Callable[[str], str] = input) -> Path | None:
    try:
        raw = input_fn(f"Download directory [{default_dir}] (empty=default, q=cancel): ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if raw.casefold() in ("q", "quit", "cancel"):
        return None
    return Path(raw).expanduser() if raw else default_dir


def _copy_text_status_kind(res: ClipboardResult) -> StatusKind:
    if res.ok or res.backend == "none" or "exceeds" in res.message:
        return "light"
    return "sticky"


def _run_copy_text_action(
    state: BrowserState,
    *,
    write_tty: Callable[[str], None] | None = None,
) -> None:
    text, err = state.resolve_copy_text()
    if err is not None or text is None:
        state.set_status(err or "Nothing to copy.", kind="light")
        return
    res = copy_text(text, write_tty=write_tty)
    state.set_status(res.message, kind=_copy_text_status_kind(res))


def _markdown_fence(text: str) -> str:
    longest = 0
    cur = 0
    for ch in text:
        if ch == "`":
            cur += 1
            if cur > longest:
                longest = cur
        else:
            cur = 0
    return "`" * max(3, longest + 1)


def _load_node_content_for_copy(
    state: BrowserState,
    node: VfsNode,
    *,
    client: MoodleClient | None = None,
) -> tuple[str | None, str | None]:
    """Return ``(markdown_section, error)`` for one non-batch node in a multi-copy."""
    remote = node.meta.get("remote_file")
    if isinstance(remote, Mapping) and remote.get("url"):
        url = str(remote["url"])
        filename = str(remote.get("filename") or node.label)
        text: str | None = None
        if state.loader is not None and hasattr(state.loader, "get_preview_payload"):
            status, _ = state.loader.get_preview_state(node)
            if status == "ready":
                payload = state.loader.get_preview_payload(node)
                if payload is not None and payload.mode == "pdf":
                    text = payload.pdf_text if payload.pdf_text.strip() else payload.text
                elif payload is not None:
                    text = payload.text
        if text is None and state.loader is not None and hasattr(state.loader, "_temp_cache"):
            cached = state.loader._temp_cache.get_existing(url)
            if cached is not None:
                try:
                    text = cached.read_bytes().decode("utf-8", errors="replace")
                except OSError:
                    text = None
        if text is None and client is not None:
            try:
                raw = client.fetch_bytes(url, max_bytes=state.copy_config.max_file_bytes)
                text = raw.decode("utf-8", errors="replace")
            except E3Error as exc:
                return (None, f"Copy failed for {filename}: {exc}")
        if text is None or not text.strip():
            return (None, f"Content unavailable for {filename}; open it or press d to download.")
        stripped = text.strip("\n").rstrip()
        lower = filename.casefold()
        if lower.endswith((".md", ".markdown")):
            if stripped.lstrip().startswith("#"):
                return (stripped, None)
            return (f"# {filename}\n\n{stripped}", None)
        lexer = detect_syntax_lexer(filename, kind=node.kind, code=stripped)
        if lexer:
            fence = _markdown_fence(stripped)
            return (f"# {filename}\n\n{fence}{lexer}\n{stripped}\n{fence}", None)
        return (f"# {filename}\n\n{stripped}", None)

    chosen: str | None = None
    if state.loader is not None:
        status, preview = state.loader.get_preview_state(node)
        if status == "ready" and preview:
            chosen = preview
    if chosen is None:
        try:
            chosen = node.load_preview()
        except E3Error as exc:
            return (None, f"Preview unavailable for {node.label}: {exc}")
    stripped = chosen.strip("\n").rstrip()
    if not stripped:
        return ("", None)
    if node.kind == "meta" or node.label.casefold().endswith(".json"):
        fence = _markdown_fence(stripped)
        return (f"# {node.label}\n\n{fence}json\n{stripped}\n{fence}", None)
    return (stripped, None)


def _format_multi_content_markdown(
    state: BrowserState,
    targets: Sequence[VfsNode],
    *,
    client: MoodleClient | None = None,
) -> tuple[str | None, str | None]:
    """Merge multiple selected content nodes into clean Markdown."""
    sections: list[str] = []
    batch_groups: dict[tuple[str, str], tuple[Mapping[str, Any], list[dict[str, Any]]]] = {}
    ordered_slots: list[tuple[str, Any]] = []

    for node in targets:
        batch_meta = node.meta.get("batch_export")
        if isinstance(batch_meta, Mapping):
            key = (str(batch_meta["kind"]), str(batch_meta["group_id"]))
            if key not in batch_groups:
                batch_groups[key] = (batch_meta, [])
                ordered_slots.append(("batch", key))
            batch_groups[key][1].append(batch_meta["record"])
        else:
            ordered_slots.append(("node", node))

    for kind, item in ordered_slots:
        if kind == "batch":
            meta, records = batch_groups[item]
            to_md: Callable[[Sequence[dict[str, Any]]], str] = meta["to_md"]
            rendered = to_md(records).rstrip()
            if rendered:
                sections.append(rendered)
        else:
            sec, err = _load_node_content_for_copy(state, item, client=client)
            if err is not None:
                return (None, err)
            if sec:
                sections.append(sec)

    if not sections:
        return (None, "Nothing to copy.")
    return ("\n\n---\n\n".join(sections) + "\n", None)


def _start_multi_file_copy(
    state: BrowserState,
    nodes: Sequence[VfsNode],
    *,
    note_prefix: str = "",
    allow_evict_protected: bool = False,
    prefetched_map: Mapping[str, bytes] | None = None,
    client: MoodleClient | None = None,
    staging_cache: ClipboardStagingCache | None = None,
) -> None:
    if not nodes:
        state.set_status(f"{note_prefix}No remote file to copy.", kind="light")
        return
    if is_ssh_session():
        state.set_status(
            f"{note_prefix}File copy to clipboard is not supported over SSH; press d to download.",
            kind="light",
        )
        return
    max_file_bytes = state.copy_config.max_file_bytes
    total_known_size = 0
    for node in nodes:
        remote = node.meta.get("remote_file")
        if not isinstance(remote, Mapping) or not remote.get("url"):
            state.set_status(f"{note_prefix}No remote file to copy for {node.label}.", kind="light")
            return
        size_raw = remote.get("size")
        size = int(size_raw) if isinstance(size_raw, int) and size_raw > 0 else None
        if size is not None:
            if size > max_file_bytes:
                state.set_status(
                    f"File too large (> {state.copy_config.max_file_mb} MB); press d to download.",
                    kind="light",
                )
                return
            total_known_size += size
    if len(nodes) > 1 and total_known_size > state.copy_config.cache_bytes:
        state.set_status(
            f"Selected files exceed {state.copy_config.cache_bytes // (1024 * 1024)} MB"
            " clipboard cache limit; tune E3_COPY_CACHE_MB or press d.",
            kind="light",
        )
        return

    label = (
        str(nodes[0].meta["remote_file"].get("filename") or nodes[0].label)
        if len(nodes) == 1
        else f"{len(nodes)} files"
    )
    if state.loader is not None and hasattr(state.loader, "submit_files_copy"):
        state.set_status(f"Copying {label}...", kind="busy")
        state.loader.submit_files_copy(
            nodes,
            max_file_bytes=max_file_bytes,
            note_prefix=note_prefix,
            allow_evict_protected=allow_evict_protected,
            prefetched_map=prefetched_map,
        )
        return

    # Synchronous fallback when no async loader is attached.
    cache = (
        staging_cache
        if staging_cache is not None
        else ClipboardStagingCache(max_bytes=state.copy_config.cache_bytes)
    )
    collected_bytes: dict[str, bytes] = dict(prefetched_map) if prefetched_map else {}
    staged_paths: list[Path] = []
    for node in nodes:
        remote = node.meta["remote_file"]
        url = str(remote["url"])
        filename = str(remote.get("filename") or node.label)
        existing = cache.get_existing(url, filename)
        staged_path = existing
        data = collected_bytes.get(url)
        if staged_path is None:
            if data is None:
                if client is None:
                    state.set_status(f"{note_prefix}No client available to fetch file.", kind="light")
                    return
                try:
                    data = client.fetch_bytes(url, max_bytes=max_file_bytes)
                    collected_bytes[url] = data
                except E3Error as exc:
                    if getattr(exc, "errorcode", None) == "toolarge":
                        state.set_status(
                            f"File too large (> {state.copy_config.max_file_mb} MB);"
                            " press d to download.",
                            kind="sticky",
                        )
                    else:
                        state.set_status(f"{note_prefix}Copy failed: {exc}", kind="sticky")
                    return
            if len(data) > cache.max_bytes:
                state.set_status(
                    f"File exceeds {cache.max_bytes // (1024 * 1024)} MB clipboard cache limit;"
                    " tune E3_COPY_CACHE_MB or press d.",
                    kind="sticky",
                )
                return
            staged_path, protected = cache.stage_bytes(
                data,
                cache_key=url,
                filename=filename,
                allow_evict_protected=allow_evict_protected,
            )
            if protected:
                state.pending_copy_confirm = _PendingCopyConfirm(
                    node=nodes[0],
                    evict_names=tuple(e.file_path.name for e in protected),
                    note_prefix=note_prefix,
                    staged_bytes=data if len(nodes) == 1 else None,
                    nodes=tuple(nodes),
                    staged_bytes_map=tuple(collected_bytes.items()),
                )
                return
        if staged_path is not None:
            staged_paths.append(staged_path)
    if staged_paths:
        res = copy_files(staged_paths)
        state.set_status(f"{note_prefix}{res.message}", kind="sticky")


def _start_file_copy(
    state: BrowserState,
    node: VfsNode,
    *,
    note_prefix: str = "",
    allow_evict_protected: bool = False,
    prefetched_bytes: bytes | None = None,
    client: MoodleClient | None = None,
    staging_cache: ClipboardStagingCache | None = None,
) -> None:
    prefetched_map: dict[str, bytes] = {}
    if prefetched_bytes is not None:
        remote = node.meta.get("remote_file")
        if isinstance(remote, Mapping) and remote.get("url"):
            prefetched_map[str(remote["url"])] = prefetched_bytes
    _start_multi_file_copy(
        state,
        [node],
        note_prefix=note_prefix,
        allow_evict_protected=allow_evict_protected,
        prefetched_map=prefetched_map,
        client=client,
        staging_cache=staging_cache,
    )


def _run_copy_action(
    state: BrowserState,
    *,
    reverse: bool = False,
    write_tty: Callable[[str], None] | None = None,
    client: MoodleClient | None = None,
    staging_cache: ClipboardStagingCache | None = None,
) -> None:
    targets = list(state.selected.values()) if state.selected else [state.highlighted or state.current_node]
    if len(targets) > 1:
        modes: list[tuple[str, str | None]] = []
        for node in targets:
            if node.is_dir:
                state.set_status(
                    "Cannot copy folders in selection; deselect folders or press d to download.",
                    kind="light",
                )
                return
            mode, err = decide_copy_mode(node, state.copy_config, reverse=reverse)
            if mode == "error":
                state.set_status(err or "Cannot copy selected items.", kind="light")
                return
            modes.append((mode, err))
        distinct_modes = {m for m, _ in modes}
        if len(distinct_modes) > 1:
            state.set_status(
                "Cannot mix text and file items in one copy; select one type or press d to download.",
                kind="light",
            )
            return
        chosen_mode = next(iter(distinct_modes))
        if chosen_mode == "file":
            _start_multi_file_copy(state, targets, client=client, staging_cache=staging_cache)
            return
        combined, err = _format_multi_content_markdown(state, targets, client=client)
        if err is not None or combined is None:
            msg = err or "Nothing to copy."
            state.set_status(msg, kind="light" if msg == "Nothing to copy." else "sticky")
            return
        res = copy_text(combined, write_tty=write_tty)
        state.set_status(res.message, kind=_copy_text_status_kind(res))
        return

    target = targets[0]
    mode, err = decide_copy_mode(target, state.copy_config, reverse=reverse)
    if mode == "error":
        state.set_status(err or "Cannot copy this item.", kind="light")
        return
    if mode == "file":
        _start_file_copy(state, target, client=client, staging_cache=staging_cache)
        return

    # Content mode
    if state.loader is not None:
        status, _ = state.loader.get_preview_state(target)
        if status == "loading":
            state.set_status("Preview is still loading; try again once loaded.", kind="light")
            return
        payload = state.current_preview_payload()
        if payload is not None and payload.mode == "pdf" and not payload.pdf_text.strip():
            _start_file_copy(
                state,
                target,
                note_prefix="No extractable PDF text; ",
                client=client,
                staging_cache=staging_cache,
            )
            return
    _run_copy_text_action(state, write_tty=write_tty)


_AUTOLOGIN_LOCKOUT_SECONDS = 360.0
_AUTOLOGIN_TIMEOUT_SECONDS = 3.0


def _autologin_state_path() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
    return base / "e3-sdk" / "autologin_state.json"


def _load_autologin_state(path: Path | None = None) -> dict[str, dict[str, float]]:
    target = path if path is not None else _autologin_state_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, float]] = {}
    for origin, entry in raw.items():
        if not isinstance(origin, str) or not isinstance(entry, dict):
            continue
        rec: dict[str, float] = {}
        for k in ("last_at", "lockout_until"):
            val = entry.get(k)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                rec[k] = float(val)
        if rec:
            out[origin] = rec
    return out


def _save_autologin_state(
    data: Mapping[str, Mapping[str, float]],
    path: Path | None = None,
) -> None:
    target = path if path is not None else _autologin_state_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".autologin.", suffix=".tmp")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                if hasattr(os, "fchmod"):
                    try:
                        os.fchmod(fh.fileno(), 0o600)
                    except OSError:
                        pass
                json.dump(data, fh, indent=2, sort_keys=True)
                fh.flush()
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, target)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        pass


def _should_attempt_autologin(
    base_url: str,
    *,
    now: float | None = None,
    cooldown_sec: float = 1800.0,
    state_path: Path | None = None,
) -> bool:
    if not base_url:
        return False
    origin = extract_origin(base_url)
    entry = _load_autologin_state(state_path).get(origin)
    if not entry:
        return True
    cur = time.time() if now is None else now
    lockout_until = entry.get("lockout_until", 0.0)
    if cur < lockout_until:
        return False
    last_at = entry.get("last_at", 0.0)
    effective_cooldown = max(_AUTOLOGIN_LOCKOUT_SECONDS, float(cooldown_sec))
    return (cur - last_at) >= effective_cooldown


def _record_autologin_result(
    base_url: str,
    *,
    last_at: float | None = None,
    lockout_until: float | None = None,
    state_path: Path | None = None,
) -> None:
    if not base_url:
        return
    origin = extract_origin(base_url)
    data = _load_autologin_state(state_path)
    entry = dict(data.get(origin) or {})
    if last_at is not None:
        entry["last_at"] = float(last_at)
    if lockout_until is not None:
        entry["lockout_until"] = float(lockout_until)
    data[origin] = entry
    _save_autologin_state(data, state_path)


def _open_url_with_autologin(
    url: str,
    *,
    base_url: str,
    client: Any,
    opener: Callable[[str], tuple[bool, str]],
    cooldown_sec: float,
    state_path: Path | None = None,
    now_fn: Callable[[], float] = time.time,
) -> tuple[bool, str, StatusLevel]:
    del cooldown_sec
    try:
        autologin_url = client.get_autologin_url(url, timeout=_AUTOLOGIN_TIMEOUT_SECONDS)
    except MoodleError as exc:
        if exc.errorcode == "autologinkeygenerationlockout":
            _record_autologin_result(
                base_url,
                lockout_until=now_fn() + _AUTOLOGIN_LOCKOUT_SECONDS,
                state_path=state_path,
            )
        ok, msg = opener(url)
        return (ok, msg, "normal" if ok else "error")
    except Exception:
        ok, msg = opener(url)
        return (ok, msg, "normal" if ok else "error")

    _record_autologin_result(base_url, last_at=now_fn(), state_path=state_path)
    ok, msg = opener(autologin_url)
    if ok:
        return (True, "Opened in browser (auto-login).", "normal")
    return (False, msg, "error")


def _open_browser_target(
    state: BrowserState,
    url: str,
    *,
    client: Any = None,
    opener: Callable[[str], tuple[bool, str]] | None = None,
    loader: _AsyncVfsLoader | None = None,
    state_path: Path | None = None,
    now_fn: Callable[[], float] | None = None,
) -> bool:
    """Normalize, validate, and open *url* (using auto-login when eligible).

    Returns ``True`` when the URL was opened or queued for asynchronous opening.
    """
    effective_base = state.base_url or str(getattr(client, "base_url", "") or "")
    target_url = to_browser_pluginfile_url(url, effective_base or None)
    badge, _style, allowed = _classify_url(target_url, effective_base)
    if not allowed:
        state.set_status(f"Blocked {badge} URL: {target_url}", kind="sticky", level="error")
        return False
    effective_opener = open_url if opener is None else opener
    effective_now = time.time if now_fn is None else now_fn
    cooldown = max(_AUTOLOGIN_LOCKOUT_SECONDS, float(state.copy_config.browser_autologin_cooldown))
    should_auto = (
        bool(state.copy_config.browser_autologin)
        and client is not None
        and hasattr(client, "get_autologin_url")
        and bool(effective_base)
        and is_same_site(target_url, effective_base)
        and bool(getattr(client, "private_token", None))
        and _should_attempt_autologin(
            effective_base,
            now=effective_now(),
            cooldown_sec=cooldown,
            state_path=state_path,
        )
    )
    if not should_auto:
        ok, msg = effective_opener(target_url)
        state.set_status(msg, kind="light", level="normal" if ok else "error")
        return ok
    if loader is not None and hasattr(loader, "submit_browser_open"):
        state.set_status("Opening in browser...", kind="busy")
        loader.submit_browser_open(
            target_url,
            base_url=effective_base,
            client=client,
            opener=effective_opener,
            cooldown_sec=cooldown,
            state_path=state_path,
            now_fn=effective_now,
        )
        return True
    ok, msg, level = _open_url_with_autologin(
        target_url,
        base_url=effective_base,
        client=client,
        opener=effective_opener,
        cooldown_sec=cooldown,
        state_path=state_path,
        now_fn=effective_now,
    )
    state.set_status(msg, kind="light", level=level)
    return ok


def _run_open_browser_action(
    state: BrowserState,
    *,
    client: Any = None,
    opener: Callable[[str], tuple[bool, str]] | None = None,
    loader: _AsyncVfsLoader | None = None,
    state_path: Path | None = None,
    now_fn: Callable[[], float] | None = None,
) -> None:
    """Resolve, validate, and open the current node's browser URL via *opener*."""
    url, err = state.resolve_browser_url()
    if url is None:
        state.set_status(err or "No browser URL for this item.", kind="light")
        return
    _open_browser_target(
        state,
        url,
        client=client,
        opener=opener,
        loader=loader,
        state_path=state_path,
        now_fn=now_fn,
    )


def _run_open_local_file_action(
    state: BrowserState,
    *,
    client: Any = None,
    opener: Callable[[Path], tuple[bool, str]] | None = None,
    loader: _AsyncVfsLoader | None = None,
    open_cache: ClipboardStagingCache | None = None,
    staging_cache: ClipboardStagingCache | None = None,
    temp_cache: PreviewTempCache | None = None,
) -> None:
    """Stage and open a remote file read-only via the local system viewer."""
    target = state.highlighted or state.current_node
    if target.is_dir:
        if not _is_rich_attachment_dir(target):
            state.set_status(
                "Cannot open a folder locally; press o for browser or d to download.",
                kind="light",
            )
            return
        if opener is None and is_ssh_session():
            state.set_status("Skipped local open (SSH session); press d to download.", kind="light")
            return
        if loader is not None and hasattr(loader, "submit_local_file_open"):
            state.set_status(f"Opening attachment for {target.label}...", kind="busy")
            loader.submit_local_file_open(
                target,
                max_file_bytes=state.copy_config.max_file_bytes,
                opener=opener,
            )
            return
        try:
            resolved_file, resolve_msg = _resolve_single_attachment(target)
        except E3Error as exc:
            state.set_status(f"Open failed: {exc}", kind="sticky", level="error")
            return
        if resolved_file is None:
            state.set_status(
                resolve_msg or "No downloadable attachments; press o for browser.",
                kind="light",
            )
            return
        target = resolved_file
    remote = target.meta.get("remote_file")
    if not isinstance(remote, Mapping) or not remote.get("url"):
        state.set_status("No remote file to open locally; press o for browser.", kind="light")
        return
    if not target.downloadable:
        reason = target.meta.get("skipped_reason") or "not downloadable"
        state.set_status(f"Cannot open locally: {reason}", kind="light")
        return
    if opener is None and is_ssh_session():
        state.set_status("Skipped local open (SSH session); press d to download.", kind="light")
        return

    max_file_bytes = state.copy_config.max_file_bytes
    size_raw = remote.get("size")
    size = int(size_raw) if isinstance(size_raw, int) and size_raw > 0 else None
    if size is not None and size > max_file_bytes:
        state.set_status(
            f"File too large (> {state.copy_config.max_file_mb} MB); press d to download.",
            kind="light",
        )
        return

    url = str(remote["url"])
    filename = str(remote.get("filename") or target.label)
    if loader is not None and hasattr(loader, "submit_local_file_open"):
        state.set_status(f"Opening {filename}...", kind="busy")
        loader.submit_local_file_open(target, max_file_bytes=max_file_bytes, opener=opener)
        return

    # Synchronous fallback (direct callers / tests without async loader).
    eff_open_cache = (
        open_cache
        if open_cache is not None
        else ClipboardStagingCache(
            cache_dir=default_open_cache_dir(),
            max_bytes=state.copy_config.cache_bytes,
            read_only=True,
        )
    )
    eff_opener = open_path if opener is None else opener
    try:
        staged_path = eff_open_cache.get_existing(url, filename)
        if staged_path is None:
            source_hit: Path | None = None
            if staging_cache is not None:
                source_hit = staging_cache.get_existing(url, filename)
            if source_hit is None and temp_cache is not None:
                source_hit = _find_preview_temp_hit(temp_cache, url)
            if source_hit is not None:
                src_size = source_hit.stat().st_size
                if src_size > max_file_bytes:
                    state.set_status(
                        f"File too large (> {state.copy_config.max_file_mb} MB); press d to download.",
                        kind="sticky",
                    )
                    return
                if src_size > eff_open_cache.max_bytes:
                    state.set_status(
                        f"File exceeds {eff_open_cache.max_bytes // (1024 * 1024)} MB cache limit;"
                        " tune E3_COPY_CACHE_MB or press d.",
                        kind="sticky",
                    )
                    return
                staged_path, _ = eff_open_cache.stage_from_file(
                    source_hit,
                    cache_key=url,
                    filename=filename,
                    allow_evict_protected=True,
                )
            else:
                if client is None:
                    state.set_status("No client available to fetch file.", kind="light", level="error")
                    return
                data = client.fetch_bytes(url, max_bytes=max_file_bytes)
                if len(data) > eff_open_cache.max_bytes:
                    state.set_status(
                        f"File exceeds {eff_open_cache.max_bytes // (1024 * 1024)} MB cache limit;"
                        " tune E3_COPY_CACHE_MB or press d.",
                        kind="sticky",
                    )
                    return
                staged_path, _ = eff_open_cache.stage_bytes(
                    data,
                    cache_key=url,
                    filename=filename,
                    allow_evict_protected=True,
                )
    except E3Error as exc:
        if getattr(exc, "errorcode", None) == "toolarge":
            state.set_status(
                f"File too large (> {state.copy_config.max_file_mb} MB); press d to download.",
                kind="sticky",
            )
        else:
            state.set_status(f"Open failed: {exc}", kind="sticky", level="error")
        return
    except OSError as exc:
        state.set_status(f"Open failed: {exc}", kind="sticky", level="error")
        return

    if staged_path is None:
        state.set_status("Open failed: could not stage file.", kind="sticky", level="error")
        return
    ok, msg = eff_opener(staged_path)
    if ok:
        state.set_status(
            f"Opened {staged_path.name} (read-only; press d to save)",
            kind="sticky",
        )
    else:
        state.set_status(msg, kind="light", level="error")


def _apply_open_events(state: BrowserState, loader: _AsyncVfsLoader | None) -> None:
    if loader is None or not hasattr(loader, "consume_open_events"):
        return
    for status, kind, level in loader.consume_open_events():
        state.set_status(status, kind=kind, level=level)


def _run_open_link_action(
    state: BrowserState,
    *,
    client: Any = None,
    opener: Callable[[str], tuple[bool, str]] | None = None,
    loader: _AsyncVfsLoader | None = None,
    state_path: Path | None = None,
    now_fn: Callable[[], float] | None = None,
) -> None:
    """Validate and open the currently focused preview link via *opener*."""
    lnk = state.focused_link()
    if lnk is None:
        state.set_status("No link focused.", kind="light")
        return
    launched = _open_browser_target(
        state,
        lnk.url,
        client=client,
        opener=opener,
        loader=loader,
        state_path=state_path,
        now_fn=now_fn,
    )
    if launched and state.copy_config.link_exit_on_open:
        state.exit_link_mode()


def _run_open_link_local_action(
    state: BrowserState,
    *,
    opener: Callable[[Path], tuple[bool, str]] | None = None,
    loader: _AsyncVfsLoader | None = None,
    open_cache: ClipboardStagingCache | None = None,
) -> None:
    """Stage a cached inline image from Link Mode read-only and open it locally."""
    lnk = state.focused_link()
    if lnk is None:
        state.set_status("No link focused.", kind="light")
        return
    if lnk.local_path is None or not lnk.local_path.is_file():
        state.set_status(
            "Not a cached local image; press o to open in browser.",
            kind="light",
        )
        return
    if opener is None and is_ssh_session():
        state.set_status("Skipped local open (SSH session); press d to download.", kind="light")
        return

    filename = unquote(Path(urlsplit(lnk.url).path).name) or lnk.local_path.name
    max_file_bytes = state.copy_config.max_file_bytes
    eff_open_cache = (
        open_cache
        if open_cache is not None
        else (
            loader._open_cache
            if loader is not None and hasattr(loader, "_open_cache")
            else ClipboardStagingCache(
                cache_dir=default_open_cache_dir(),
                max_bytes=state.copy_config.cache_bytes,
                read_only=True,
            )
        )
    )
    eff_opener = open_path if opener is None else opener
    try:
        src_size = lnk.local_path.stat().st_size
        if src_size > max_file_bytes:
            state.set_status(
                f"File too large (> {state.copy_config.max_file_mb} MB); press d to download.",
                kind="sticky",
            )
            return
        if src_size > eff_open_cache.max_bytes:
            state.set_status(
                f"File exceeds {eff_open_cache.max_bytes // (1024 * 1024)} MB cache limit;"
                " tune E3_COPY_CACHE_MB or press d.",
                kind="sticky",
            )
            return
        staged_path, _ = eff_open_cache.stage_from_file(
            lnk.local_path,
            cache_key=lnk.url,
            filename=filename,
            allow_evict_protected=True,
        )
    except OSError as exc:
        state.set_status(f"Open failed: {exc}", kind="sticky", level="error")
        return

    if staged_path is None:
        state.set_status("Open failed: could not stage file.", kind="sticky", level="error")
        return

    ok, msg = eff_opener(staged_path)
    if ok:
        state.set_status(
            f"Opened {staged_path.name} (read-only; press d to save)",
            kind="sticky",
        )
        if state.copy_config.link_exit_on_open:
            state.exit_link_mode()
    else:
        state.set_status(msg, kind="light", level="error")


def _run_copy_link_action(
    state: BrowserState,
    *,
    write_tty: Callable[[str], None] | None = None,
) -> None:
    """Copy the focused link's raw URL to the clipboard."""
    lnk = state.focused_link()
    if lnk is None:
        state.set_status("No link focused.", kind="light")
        return
    res = copy_text(lnk.url, write_tty=write_tty)
    state.set_status(res.message, kind=_copy_text_status_kind(res), level="normal" if res.ok else "error")


def _apply_copy_events(state: BrowserState, loader: _AsyncVfsLoader | None) -> None:
    if loader is None or not hasattr(loader, "consume_copy_events"):
        return
    for status, kind, confirm in loader.consume_copy_events():
        if confirm is not None:
            state.pending_copy_confirm = confirm
            if state.status_kind == "busy":
                state.clear_status()
        elif status is not None:
            state.set_status(status, kind=kind)


def _post_download_actions(
    res: ExportResult,
    *,
    targets: Sequence[VfsNode],
    config: BrowseCopyConfig,
) -> list[str]:
    produced = res.downloaded_paths + res.written_paths
    if not produced:
        return []
    messages: list[str] = []
    if len(produced) == 1:
        copy_targets = [produced[0]]
        open_target = produced[0]
    else:
        open_target = res.output_dir
        if any(t.is_dir for t in targets) or len(produced) > 10:
            copy_targets = [res.output_dir]
        else:
            copy_targets = produced
    if config.copy_on_download:
        clip_res = copy_files(copy_targets)
        messages.append(clip_res.message)
    if config.open_on_download:
        _ok, open_msg = open_path(open_target)
        messages.append(open_msg)
    return messages


def _run_download_action(
    client: MoodleClient,
    state: BrowserState,
    *,
    batch: bool,
    console: Console,
) -> None:
    used_selection = bool(state.selected)
    if used_selection:
        targets = list(state.selected.values())
        label = f"{len(targets)} selected item(s)"
    elif batch:
        targets = [state.current_node]
        label = state.current_node.label
    else:
        target = state.highlighted or state.current_node
        targets = [target]
        label = target.label

    out_dir = _prompt_output_dir(state.output_dir)
    if out_dir is None:
        state.set_status("Download cancelled.", kind="light")
        return
    state.output_dir = out_dir

    console.print(Text(f"Planning download for {label}...", style=_THEME.status_info))
    plan = collect_export_plan(targets, out_dir)
    if not plan.downloads and not plan.generated:
        msg = "Nothing downloadable selected."
        if plan.skipped:
            msg += f" Skipped: {len(plan.skipped)}"
        render_message(msg, level="warning")
        state.set_status(msg, kind="sticky")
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
    render_message(summary, level="error" if res.failed else "success", file=sys.stdout)
    for err in res.errors[:5]:
        render_message(err, level="warning")
    post_msgs = _post_download_actions(res, targets=targets, config=state.copy_config)
    for msg in post_msgs:
        render_message(msg, level="note", file=sys.stdout)
    final_status = f"{summary} · {' · '.join(post_msgs)}" if post_msgs else summary
    if used_selection and res.failed == 0 and state.selected:
        state.selected.clear()
    try:
        input("\nPress Enter to return to browser...")
    except (EOFError, KeyboardInterrupt):
        pass
    state.set_status(final_status, kind="sticky")


def _make_plain_progress_callback() -> Callable[[dict[str, Any]], None]:
    lock = threading.Lock()
    done_count = [0]

    def _on_progress(ev: dict[str, Any]) -> None:
        if ev.get("phase") != "done":
            return
        res = ev.get("result")
        total = int(ev.get("total") or 0)
        with lock:
            done_count[0] += 1
            cur = done_count[0]
        if res is not None:
            print(f"  [{cur}/{total}] {res.status} {res.task.dest_path.name}", flush=True)

    return _on_progress


def _run_plain_browser(client: MoodleClient, state: BrowserState) -> int:
    """Simple line-based interactive fallback when Rich is unavailable."""
    while True:
        entries = state.current_entries()
        print(f"\n=== e3:// {state.breadcrumbs} ({len(state.selected)} selected) ===")
        for idx, node in enumerate(entries, start=1):
            mark = "*" if node.id in state.selected else " "
            tag = f"[{node.badge}]" if node.badge else ""
            print(f"  {mark} [{idx}] {_node_full_label(node)} {tag}")
        if state.status:
            print(f"  ({state.status})")
            state.clear_status()
        try:
            cmd = input("cmd (# open, s# sel, a all, c clear, p# preview, o/o# browser, y/y# copy, d/d# dl, D batch, b back, q quit): ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not cmd or cmd in ("q", "quit", "exit"):
            return 0
        if cmd in ("b", "back", ".."):
            state.back()
        elif cmd == "a":
            state.select_all_toggle()
        elif cmd == "c":
            state.clear_selection()
        elif cmd == "o":
            _run_open_browser_action(state, client=client)
            if state.status:
                print(state.status)
                state.clear_status()
        elif cmd == "y":
            if not state.selected:
                print("Nothing selected; use y# to copy a single item.")
                continue
            _run_copy_action(state, reverse=False, client=client)
            if state.status:
                print(state.status)
                state.clear_status()
        elif cmd == "d":
            if not state.selected:
                print("Nothing selected; use d# or D.")
                continue
            targets = list(state.selected.values())
            out_dir = _prompt_output_dir(state.output_dir)
            if out_dir is None:
                continue
            plan = collect_export_plan(targets, out_dir)
            res = execute_export_plan(client, plan, out_dir, progress_callback=_make_plain_progress_callback())
            print(f"Done: {res.downloaded} downloaded, {res.written_files} written, {res.failed} failed")
            for msg in _post_download_actions(res, targets=targets, config=state.copy_config):
                print(msg)
            if res.failed == 0:
                state.selected.clear()
        elif cmd == "D":
            used_selection = bool(state.selected)
            targets = list(state.selected.values()) if used_selection else [state.current_node]
            out_dir = _prompt_output_dir(state.output_dir)
            if out_dir is None:
                continue
            plan = collect_export_plan(targets, out_dir)
            res = execute_export_plan(client, plan, out_dir, progress_callback=_make_plain_progress_callback())
            print(f"Done: {res.downloaded} downloaded, {res.written_files} written, {res.failed} failed")
            for msg in _post_download_actions(res, targets=targets, config=state.copy_config):
                print(msg)
            if used_selection and res.failed == 0:
                state.selected.clear()
        elif cmd.isdigit():
            idx = int(cmd) - 1
            if 0 <= idx < len(entries):
                node = entries[idx]
                if node.is_dir and node.children_loader is not None:
                    state.stack.append(_Frame(node=node))
                else:
                    print("\n" + node.load_preview())
        elif len(cmd) > 1 and cmd[0] in ("s", "p", "o", "y", "d") and cmd[1:].isdigit():
            idx = int(cmd[1:]) - 1
            if not (0 <= idx < len(entries)):
                continue
            node = entries[idx]
            if cmd[0] == "p":
                print("\n" + node.load_preview())
            elif cmd[0] == "o":
                state.frame.cursor = idx
                state.frame.anchor_id = node.id
                _run_open_browser_action(state, client=client)
                if state.status:
                    print(state.status)
                    state.clear_status()
            elif cmd[0] == "y":
                try:
                    text = node.load_preview()
                except E3Error as exc:
                    print(f"Preview unavailable: {exc}")
                else:
                    clip_res = copy_text(text)
                    print(clip_res.message)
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
                res = execute_export_plan(client, plan, out_dir, progress_callback=_make_plain_progress_callback())
                print(f"Done: {res.downloaded} downloaded, {res.written_files} written, {res.failed} failed")
                for msg in _post_download_actions(res, targets=[node], config=state.copy_config):
                    print(msg)


def _set_input_raw_keep_opost(fd: int) -> None:
    """Switch *fd* to raw-like input while keeping ``OPOST``/``ONLCR`` output enabled.

    ``tty.setraw`` clears ``OPOST``/``ONLCR``, which stops ``\\n`` from being
    translated to ``\\r\\n`` and causes Rich's ``Live`` screen output to
    staircase to the right and scroll the top half off-screen.
    """
    assert termios is not None
    attrs = termios.tcgetattr(fd)
    attrs[0] &= ~(termios.ICRNL | termios.IXON)
    attrs[1] |= termios.OPOST | termios.ONLCR
    attrs[3] &= ~(termios.ICANON | termios.ECHO | termios.IEXTEN | termios.ISIG)
    attrs[6][termios.VMIN] = 1
    attrs[6][termios.VTIME] = 0
    termios.tcsetattr(fd, termios.TCSADRAIN, attrs)


def _build_download_confirm(state: BrowserState, *, batch: bool) -> DownloadConfirmState:
    used_selection = bool(state.selected)
    if used_selection:
        targets = tuple(state.selected.values())
        label = f"{len(targets)} selected item(s)"
        selected_ids = frozenset(state.selected.keys())
    elif batch:
        targets = (state.current_node,)
        label = state.current_node.label
        selected_ids = frozenset()
    else:
        target = state.highlighted or state.current_node
        targets = (target,)
        label = target.label
        selected_ids = frozenset()
    return DownloadConfirmState(
        label=label,
        targets=targets,
        used_selection=used_selection,
        selected_ids=selected_ids,
        output_dir=state.output_dir,
        skip_existing=True,
        copy_on_download=state.copy_config.copy_on_download,
        open_on_download=state.copy_config.open_on_download,
    )


def _handle_completed_downloads(state: BrowserState, download_mgr: DownloadManager) -> bool:
    completed = download_mgr.consume_completed()
    if not completed:
        return False
    for job in completed:
        per_job_cfg = BrowseCopyConfig(
            text_default=state.copy_config.text_default,
            ext_rules=state.copy_config.ext_rules,
            max_file_mb=state.copy_config.max_file_mb,
            cache_mb=state.copy_config.cache_mb,
            copy_on_download=job.copy_on_download,
            open_on_download=job.open_on_download,
        )
        post_msgs = _post_download_actions(
            job.to_export_result(),
            targets=job.targets,
            config=per_job_cfg,
        )
        if post_msgs:
            download_mgr.set_post_messages(job.job_id, post_msgs)
        summary = format_job_summary(job)
        if post_msgs:
            summary = f"{summary} · {' · '.join(post_msgs)}"
        if (
            job.used_selection
            and job.failed_files == 0
            and job.cancelled_files == 0
            and set(state.selected.keys()) == job.selected_ids
        ):
            state.selected.clear()
        level: StatusLevel = "error" if job.failed_files > 0 else "normal"
        state.set_status(f"{summary} · t tasks", kind="sticky", level=level)
        if not state.show_downloads:
            state._downloads_badge_seen = False
    return True


def _selected_download_row(state: BrowserState, download_mgr: DownloadManager) -> tuple[DownloadJob | None, int | None]:
    jobs = download_mgr.snapshot()
    rows = flatten_download_rows(jobs)
    if not rows:
        return None, None
    idx = max(0, min(state.downloads_cursor, len(rows) - 1))
    target = rows[idx]
    job = next((j for j in jobs if j.job_id == target.job_id), None)
    return job, target.file_index


def _handle_downloads_action(
    state: BrowserState,
    download_mgr: DownloadManager,
    action: str,
) -> bool:
    """Handle actions inside the ``t`` Downloads/Tasks overlay."""
    if action == "downloads_right":
        job, file_idx = _selected_download_row(state, download_mgr)
        if job is None:
            return True
        if file_idx is None:
            if not job.expanded:
                download_mgr.set_job_expanded(job.job_id, True)
            else:
                _ok, open_msg = open_path(job.output_dir)
                state.set_status(open_msg, kind="light")
        elif 0 <= file_idx < len(job.files):
            entry = job.files[file_idx]
            if entry.dest_path.exists():
                _ok, open_msg = open_path(entry.dest_path)
                state.set_status(open_msg, kind="light")
            else:
                state.set_status(f"File not on disk yet: {entry.name}", kind="light")
        return True
    if action == "downloads_left":
        jobs = download_mgr.snapshot()
        rows = flatten_download_rows(jobs)
        if not rows:
            return True
        idx = max(0, min(state.downloads_cursor, len(rows) - 1))
        target = rows[idx]
        job = next((j for j in jobs if j.job_id == target.job_id), None)
        if job is None:
            return True
        if target.file_index is not None:
            parent_idx = next(
                (i for i, r in enumerate(rows) if r.job_id == job.job_id and r.file_index is None),
                idx,
            )
            state.downloads_cursor = parent_idx
        elif job.expanded:
            download_mgr.set_job_expanded(job.job_id, False)
        return True
    if action == "downloads_toggle_expand":
        job, file_idx = _selected_download_row(state, download_mgr)
        if job is None:
            return True
        if file_idx is None:
            download_mgr.toggle_job_expanded(job.job_id)
        elif 0 <= file_idx < len(job.files):
            entry = job.files[file_idx]
            if entry.dest_path.exists():
                _ok, open_msg = open_path(entry.dest_path)
                state.set_status(open_msg, kind="light")
            else:
                state.set_status(f"File not on disk yet: {entry.name}", kind="light")
        return True
    if action == "downloads_cancel_selected":
        job, _file_idx = _selected_download_row(state, download_mgr)
        if job is not None and download_mgr.cancel_job(job.job_id):
            state.set_status(f"Cancelling {job.label}...", kind="light")
        return True
    if action == "downloads_cancel_all":
        cnt = download_mgr.cancel_all()
        state.set_status(
            f"Cancelling {cnt} download(s)..." if cnt else "No active downloads.",
            kind="light",
        )
        return True
    if action == "downloads_retry_selected":
        job, _file_idx = _selected_download_row(state, download_mgr)
        if job is not None:
            retried = download_mgr.retry_failed(job.job_id)
            if retried is not None:
                state._downloads_badge_seen = False
                state.set_status(f"Retrying failed items in {job.label}...", kind="light")
        return True
    if action == "downloads_open_selected":
        job, file_idx = _selected_download_row(state, download_mgr)
        if job is not None:
            target_path = job.output_dir
            if file_idx is not None and 0 <= file_idx < len(job.files):
                entry = job.files[file_idx]
                if entry.dest_path.exists():
                    target_path = entry.dest_path
            _ok, open_msg = open_path(target_path)
            state.set_status(open_msg, kind="light")
        return True
    if action == "downloads_clear_finished":
        removed = download_mgr.clear_finished()
        state.set_status(
            f"Cleared {removed} finished job(s)." if removed else "No finished jobs to clear.",
            kind="light",
        )
        return True
    return False


def run_browser(
    client: MoodleClient,
    root: VfsNode,
    *,
    output_dir: Path | None = None,
    update_check: Any | None = None,
    copy_config: BrowseCopyConfig | None = None,
    startup_error: str | None = None,
) -> int:
    """Launch the interactive filesystem browser rooted at *root*."""
    effective_copy_config = copy_config if copy_config is not None else BrowseCopyConfig()
    use_rich = HAS_RICH and termios is not None
    if not use_rich:
        state = BrowserState(
            root=root,
            output_dir=output_dir or _DEFAULT_DOWNLOAD_DIR,
            copy_config=effective_copy_config,
            base_url=str(getattr(client, "base_url", "") or ""),
            loader=None,
        )
        if startup_error:
            render_message(startup_error, level="error")
            state.set_status(startup_error, kind="sticky", level="error")
        return _run_plain_browser(client, state)

    assert termios is not None
    loader: _AsyncVfsLoader | None = None
    download_mgr: DownloadManager | None = None
    prev_allow_stale: bool | None = None
    prev_on_revalidate: Any = None
    has_sigwinch = hasattr(signal, "SIGWINCH")
    old_sigwinch: Any = None
    sigwinch_installed = False
    fd: int | None = None
    old_settings: Any = None
    wake_r: int | None = None
    wake_w: int | None = None
    try:
        console = Console(markup=False, highlight=False)
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        wake_r, wake_w = os.pipe()
        os.set_blocking(wake_r, False)
        os.set_blocking(wake_w, False)

        def _wake() -> None:
            if wake_w is None:
                return
            try:
                os.write(wake_w, b"\x01")
            except OSError:
                pass

        resized = threading.Event()
        if has_sigwinch:
            old_sigwinch = signal.getsignal(signal.SIGWINCH)

            def _on_sigwinch(_signum: int, _frame: Any) -> None:
                resized.set()
                _wake()

            signal.signal(signal.SIGWINCH, _on_sigwinch)
            sigwinch_installed = True
        caps = detect_terminal_capabilities(console)
        active_loader = _AsyncVfsLoader(
            client=client,
            caps=caps,
            copy_config=effective_copy_config,
            on_dirty=_wake,
        )
        loader = active_loader
        download_mgr = DownloadManager(client, on_dirty=_wake)
        if isinstance(client, CachingMoodleClient):
            prev_allow_stale = bool(client.allow_stale)
            prev_on_revalidate = client.on_revalidate
            client.allow_stale = True
            client.on_revalidate = lambda _key: active_loader.notify_revalidated()
        state = BrowserState(
            root=root,
            output_dir=output_dir or _DEFAULT_DOWNLOAD_DIR,
            copy_config=effective_copy_config,
            base_url=str(getattr(client, "base_url", "") or ""),
            loader=active_loader,
            download_manager=download_mgr,
        )
        if startup_error:
            state.set_status(startup_error, kind="sticky", level="error")
        if update_check is not None:
            from e3_sdk._cli_update import format_tui_update_badge

            def _on_update(update_status: Any) -> None:
                state.update_notice = format_tui_update_badge(update_status)
                active_loader.notify_revalidated()

            update_check.set_listener(_on_update)
        differ = _FrameDiffer()
        render_cache = _RenderCache()
        kitty_active = False
        last_kitty_overlay = ""

        def _flush(payload: str, cur_overlay: str = "") -> None:
            nonlocal kitty_active, last_kitty_overlay
            if payload:
                if kitty_active:
                    _write_frame(KITTY_DELETE_ALL)
                    kitty_active = False
                _write_frame(payload)
                if cur_overlay:
                    _write_frame(cur_overlay)
                    kitty_active = True
                last_kitty_overlay = cur_overlay
            elif cur_overlay != last_kitty_overlay:
                if kitty_active:
                    _write_frame(KITTY_DELETE_ALL)
                    kitty_active = False
                if cur_overlay:
                    _write_frame(cur_overlay)
                    kitty_active = True
                last_kitty_overlay = cur_overlay

        def _render_and_flush(sz: os.terminal_size, *, force_full: bool = False) -> None:
            state.current_entries()
            res = _build_frame_rows(
                state,
                console,
                size=(sz.columns, sz.lines),
                render_cache=render_cache,
            )
            state.apply_frame_feedback(res.feedback)
            _flush(differ.diff(res.rows, res.size, force_full=force_full), res.kitty_overlay)

        while True:
            action: str | None = None
            last_size = shutil.get_terminal_size((console.size.width, console.size.height))
            _set_input_raw_keep_opost(fd)
            _write_frame("\x1b[?1049h\x1b[?25l\x1b[2J")
            differ.reset()
            kitty_active = False
            last_kitty_overlay = ""
            last_spin = time.monotonic()
            try:
                _render_and_flush(last_size, force_full=False)
                while True:
                    key = _read_key(fd, timeout=0.08, wake_fd=wake_r)
                    cur_size = shutil.get_terminal_size((console.size.width, console.size.height))
                    if resized.is_set() or cur_size != last_size:
                        resized.clear()
                        last_size = cur_size
                        _render_and_flush(cur_size, force_full=True)
                    if key is None:
                        _apply_copy_events(state, loader)
                        _apply_open_events(state, loader)
                        dl_done = _handle_completed_downloads(state, download_mgr)
                        expired = state.expire_status(on_keypress=False)
                        dl_dirty = download_mgr.consume_dirty()
                        dirty = (loader is not None and loader.consume_dirty()) or expired or dl_dirty or dl_done
                        active = (
                            (loader is not None and loader.has_active_loads())
                            or download_mgr.has_active()
                            or download_mgr.has_active_planning()
                        )
                        now_m = time.monotonic()
                        spin_ticked = False
                        if active and now_m - last_spin >= 0.08:
                            state.spinner_tick += 1
                            last_spin = now_m
                            spin_ticked = True
                        if dirty or spin_ticked:
                            _render_and_flush(cur_size, force_full=False)
                        continue
                    if key == "EOF":
                        return 0
                    action = state.handle_key(key)
                    if action == "copy_default":
                        _run_copy_action(state, reverse=False, write_tty=_write_frame, client=client)
                        action = None
                    elif action == "copy_reverse":
                        _run_copy_action(state, reverse=True, write_tty=_write_frame, client=client)
                        action = None
                    elif action == "open_focused_link":
                        _run_open_link_action(state, client=client, loader=loader)
                        action = None
                    elif action == "open_focused_link_local":
                        _run_open_link_local_action(state, loader=loader)
                        action = None
                    elif action == "open_in_browser":
                        _run_open_browser_action(state, client=client, loader=loader)
                        action = None
                    elif action == "open_local_file":
                        _run_open_local_file_action(state, client=client, loader=loader)
                        action = None
                    elif action == "copy_focused_link":
                        _run_copy_link_action(state, write_tty=_write_frame)
                        action = None
                    elif action == "copy_confirm_yes":
                        confirm = state.pending_copy_confirm
                        state.pending_copy_confirm = None
                        if confirm is not None:
                            confirm_nodes = confirm.nodes or (confirm.node,)
                            prefetched_map = dict(confirm.staged_bytes_map)
                            if not prefetched_map and confirm.staged_bytes is not None:
                                remote = confirm.node.meta.get("remote_file")
                                if isinstance(remote, Mapping) and remote.get("url"):
                                    prefetched_map[str(remote["url"])] = confirm.staged_bytes
                            _start_multi_file_copy(
                                state,
                                confirm_nodes,
                                note_prefix=confirm.note_prefix,
                                allow_evict_protected=True,
                                prefetched_map=prefetched_map,
                                client=client,
                            )
                        action = None
                    elif action in ("download_current", "download_batch"):
                        dl_confirm = _build_download_confirm(state, batch=(action == "download_batch"))
                        state.download_confirm = dl_confirm
                        download_mgr.start_planning(dl_confirm)
                        action = None
                    elif action == "download_cancel_confirm":
                        if state.download_confirm is not None:
                            download_mgr.cancel_planning(state.download_confirm)
                            state.download_confirm = None
                            state.set_status("Download cancelled.", kind="light")
                        action = None
                    elif action == "download_start":
                        pending_confirm = state.download_confirm
                        state.download_confirm = None
                        if pending_confirm is not None and pending_confirm.has_work:
                            state.output_dir = pending_confirm.output_dir
                            download_mgr.enqueue_from_confirm(pending_confirm)
                            state._downloads_badge_seen = False
                            state.clear_status()
                        action = None
                    elif action is not None and _handle_downloads_action(state, download_mgr, action):
                        action = None
                    elif action == "quit_confirmed":
                        download_mgr.cancel_all()
                        break
                    elif action is not None:
                        break
                    _apply_copy_events(state, loader)
                    _apply_open_events(state, loader)
                    _handle_completed_downloads(state, download_mgr)
                    download_mgr.consume_dirty()
                    if loader is not None and loader.consume_dirty():
                        pass
                    _render_and_flush(cur_size, force_full=False)
            finally:
                if kitty_active:
                    _write_frame(KITTY_DELETE_ALL)
                    kitty_active = False
                _write_frame("\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l")
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
            if action in ("quit", "quit_confirmed"):
                return 0
    finally:
        if update_check is not None:
            update_check.set_listener(None)
        if download_mgr is not None:
            download_mgr.close()
        if loader is not None:
            loader.close()
        for pipe_fd in (wake_r, wake_w):
            if pipe_fd is not None:
                try:
                    os.close(pipe_fd)
                except OSError:
                    pass
        if prev_allow_stale is not None and isinstance(client, CachingMoodleClient):
            client.allow_stale = prev_allow_stale
            client.on_revalidate = prev_on_revalidate
        if sigwinch_installed and has_sigwinch and old_sigwinch is not None:
            signal.signal(signal.SIGWINCH, old_sigwinch)
        if fd is not None and old_settings is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
