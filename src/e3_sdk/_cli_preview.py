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

"""Syntax lexer detection, temp-cached remote file preview, and tiered PDF rendering."""

from __future__ import annotations

import atexit
import base64
import hashlib
import io
import os
import posixpath
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from e3_sdk._cli_ui import HAS_RICH
from e3_sdk.core.errors import E3Error
from e3_sdk.core.site import is_same_site

if HAS_RICH:
    from rich.syntax import Syntax

TEXT_PREVIEW_MAX_BYTES = 512 * 1024
TEXT_PREVIEW_MAX_CHARS = 120_000
TEXT_PREVIEW_MAX_LINES = 2000
PDF_PREVIEW_MAX_BYTES = 10 * 1024 * 1024
PDF_PREVIEW_MAX_TEXT_PAGES = 20
PDF_SUBPROCESS_TIMEOUT = 5.0
IMAGE_PREVIEW_MAX_BYTES = 5 * 1024 * 1024
OFFICE_PREVIEW_MAX_BYTES = 15 * 1024 * 1024
ARCHIVE_PREVIEW_MAX_BYTES = 15 * 1024 * 1024
IMAGE_SUBPROCESS_TIMEOUT = 5.0
OFFICE_SUBPROCESS_TIMEOUT = 12.0
MD_INLINE_MAX_IMAGES = 6
ARCHIVE_PREVIEW_MAX_ENTRIES = 200
XLSX_PREVIEW_MAX_ROWS = 50
XLSX_PREVIEW_MAX_COLS = 20
TEMP_CACHE_MAX_BYTES = 64 * 1024 * 1024

_OFFICE_XML_MEMBER_MAX_BYTES = 4 * 1024 * 1024
_PNG_MAX_PIXELS = 16_777_216
_ALPHA_BG_RGB = (24, 24, 28)

KITTY_DELETE_ALL = "\x1b_Ga=d,d=A,q=2\x1b\\"

_MARKDOWN_EXTS: frozenset[str] = frozenset({".md", ".markdown", ".mdown", ".mkd"})
_IMAGE_EXTS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".bmp",
        ".tif",
        ".tiff",
        ".svg",
        ".ico",
        ".avif",
        ".heic",
        ".heif",
    }
)
_OFFICE_EXTS: frozenset[str] = frozenset(
    {".pptx", ".ppt", ".docx", ".doc", ".xlsx", ".xls", ".odp", ".odt", ".ods"}
)
_OFFICE_MIMETYPES: frozenset[str] = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.ms-powerpoint",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "application/vnd.oasis.opendocument.presentation",
        "application/vnd.oasis.opendocument.text",
        "application/vnd.oasis.opendocument.spreadsheet",
    }
)
_ARCHIVE_SUFFIXES: tuple[str, ...] = (
    ".tar.gz",
    ".tar.bz2",
    ".tar.xz",
    ".tgz",
    ".tbz2",
    ".txz",
    ".tar",
    ".zip",
)
_ARCHIVE_MIMETYPES: frozenset[str] = frozenset(
    {
        "application/zip",
        "application/x-zip-compressed",
        "application/x-tar",
        "application/gzip",
        "application/x-gzip",
        "application/x-bzip2",
        "application/x-xz",
    }
)
_MIME_TO_IMG_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/svg+xml": ".svg",
    "image/x-icon": ".ico",
    "image/tiff": ".tiff",
    "image/avif": ".avif",
}

_TEXT_EXTS: frozenset[str] = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".mdown",
        ".mkd",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".xml",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".less",
        ".csv",
        ".tsv",
        ".py",
        ".pyi",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".cxx",
        ".hpp",
        ".hh",
        ".java",
        ".js",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ps1",
        ".bat",
        ".sql",
        ".r",
        ".m",
        ".v",
        ".sv",
        ".vhd",
        ".vhdl",
        ".tex",
        ".bib",
        ".cls",
        ".sty",
        ".lua",
        ".pl",
        ".kt",
        ".kts",
        ".swift",
        ".scala",
        ".hs",
        ".ml",
        ".ex",
        ".exs",
        ".clj",
        ".dart",
        ".vue",
        ".svelte",
        ".diff",
        ".patch",
        ".log",
        ".env",
        ".gitignore",
        ".editorconfig",
        ".dockerignore",
        ".ipynb",
    }
)

_TEXT_BASENAMES: frozenset[str] = frozenset(
    {
        "makefile",
        "gnumakefile",
        "dockerfile",
        "cmakelists.txt",
        "readme",
        "license",
        "copying",
        "authors",
        "changelog",
        "procfile",
        "vagrantfile",
        "gemfile",
        "rakefile",
        "justfile",
    }
)

_TEXT_MIMETYPES: frozenset[str] = frozenset(
    {
        "application/json",
        "application/xml",
        "application/javascript",
        "application/x-javascript",
        "application/x-sh",
        "application/x-python-code",
        "application/toml",
        "application/yaml",
        "application/x-yaml",
    }
)

_EXT_LEXER_MAP: dict[str, str] = {
    ".json": "json",
    ".jsonl": "json",
    ".ipynb": "json",
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
    ".sh": "bash",
    ".bash": "bash",
    ".zsh": "bash",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".xml": "xml",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".sql": "sql",
    ".tex": "tex",
    ".bib": "tex",
    ".v": "verilog",
    ".sv": "systemverilog",
    ".diff": "diff",
    ".patch": "diff",
    ".ini": "ini",
    ".cfg": "ini",
    ".conf": "ini",
    ".rb": "ruby",
    ".php": "php",
    ".lua": "lua",
    ".r": "r",
    ".swift": "swift",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".scala": "scala",
}

_BASENAME_LEXER_MAP: dict[str, str] = {
    "makefile": "makefile",
    "gnumakefile": "makefile",
    "dockerfile": "dockerfile",
    "cmakelists.txt": "cmake",
}

_PLAIN_EXTS: frozenset[str] = frozenset({".txt", ".log", ".csv", ".tsv"})
_PLAIN_BASENAMES: frozenset[str] = frozenset({"readme", "license", "changelog", "authors"})

_SAFE_SUFFIX_RE = re.compile(r"^\.[A-Za-z0-9]{1,12}$")
_PDF_VERSION_RE = re.compile(rb"%PDF-(\d+\.\d+)")
_PDF_PAGE_RE = re.compile(rb"/Type\s*/Page(?![a-zA-Z])")
_PDF_INFO_LITERAL_RE = {
    key: re.compile(rb"/" + key.encode("ascii") + rb"\s*\(([^)\\]*(?:\\.[^)\\]*)*)\)")
    for key in ("Title", "Author", "Subject", "Creator")
}
_PDF_INFO_HEX_RE = {
    key: re.compile(rb"/" + key.encode("ascii") + rb"\s*<([0-9A-Fa-f\s]+)>")
    for key in ("Title", "Author", "Subject", "Creator")
}


PreviewMode = Literal["markdown", "syntax", "plain", "pdf", "image"]


@dataclass(frozen=True)
class HydratedImage:
    """Resolved local image path paired with its inspected metadata."""

    path: Path
    meta: Mapping[str, str] = field(default_factory=dict)


@dataclass
class PreviewPayload:
    """Resolved preview content and rendering metadata for a VFS node."""

    text: str
    mode: PreviewMode
    lexer: str | None = None
    badge: str = ""
    pdf_path: Path | None = None
    pdf_pages: int = 1
    pdf_meta: dict[str, str] = field(default_factory=dict)
    pdf_text: str = ""
    image_path: Path | None = None
    image_meta: dict[str, str] = field(default_factory=dict)
    inline_images: dict[str, HydratedImage] = field(default_factory=dict)


@dataclass(frozen=True)
class MarkdownImageRef:
    """Single Markdown image reference parsed from preview text."""

    alt: str
    url: str
    line_index: int


@dataclass(frozen=True)
class TerminalCapabilities:
    """Detected terminal graphics capabilities and host preview utility availability."""

    color_system: str | None
    no_color: bool
    kitty_graphics: bool
    has_pdftoppm: bool
    has_pdftotext: bool
    has_pdfinfo: bool
    has_mutool: bool
    has_chafa: bool
    has_magick: bool = False
    has_ffmpeg: bool = False
    has_sips: bool = False
    has_soffice: bool = False
    has_rsvg_convert: bool = False


def _basename_and_ext(name: str) -> tuple[str, str]:
    base = posixpath.basename((name or "").replace("\\", "/")).strip().lower()
    _, ext = posixpath.splitext(base)
    return base, ext


def is_markdown_filename(name: str) -> bool:
    """Return True if *name* has a Markdown file extension."""
    _, ext = _basename_and_ext(name)
    return ext in _MARKDOWN_EXTS


def is_pdf_filename(name: str, mimetype: str = "") -> bool:
    """Return True if *name* or *mimetype* identifies a PDF document."""
    _, ext = _basename_and_ext(name)
    return ext == ".pdf" or "application/pdf" in (mimetype or "").lower()


def is_image_filename(name: str, mimetype: str = "") -> bool:
    """Return True if *name* or *mimetype* identifies a raster or vector image."""
    _, ext = _basename_and_ext(name)
    if ext in _IMAGE_EXTS:
        return True
    mt = (mimetype or "").split(";", 1)[0].strip().lower()
    return mt.startswith("image/")


def is_office_filename(name: str, mimetype: str = "") -> bool:
    """Return True if *name* or *mimetype* identifies an Office or ODF document."""
    _, ext = _basename_and_ext(name)
    if ext in _OFFICE_EXTS:
        return True
    mt = (mimetype or "").split(";", 1)[0].strip().lower()
    return mt in _OFFICE_MIMETYPES


def is_archive_filename(name: str, mimetype: str = "") -> bool:
    """Return True if *name* or *mimetype* identifies a zip/tar archive."""
    base, _ = _basename_and_ext(name)
    if any(base.endswith(sfx) for sfx in _ARCHIVE_SUFFIXES):
        return True
    mt = (mimetype or "").split(";", 1)[0].strip().lower()
    return mt in _ARCHIVE_MIMETYPES


def is_text_previewable(name: str, mimetype: str = "") -> bool:
    """Return True if *name* or *mimetype* indicates a previewable text/code file."""
    base, ext = _basename_and_ext(name)
    if ext in _TEXT_EXTS or base in _TEXT_BASENAMES:
        return True
    mt = (mimetype or "").split(";", 1)[0].strip().lower()
    if mt.startswith("text/") or mt in _TEXT_MIMETYPES:
        return True
    return False


def detect_syntax_lexer(filename: str, *, kind: str = "", code: str = "") -> str | None:
    """Return a Pygments/Rich lexer name for *filename*, or ``None`` for plain/Markdown."""
    if kind == "meta":
        return "json"
    base, ext = _basename_and_ext(filename)
    if ext in _MARKDOWN_EXTS:
        return None
    if base in _BASENAME_LEXER_MAP:
        return _BASENAME_LEXER_MAP[base]
    if base in _PLAIN_BASENAMES or ext in _PLAIN_EXTS:
        return None
    if ext in _EXT_LEXER_MAP:
        return _EXT_LEXER_MAP[ext]
    if HAS_RICH and ext:
        try:
            guessed = Syntax.guess_lexer(base or filename, code=code[:2048])
        except Exception:
            return None
        if guessed and guessed not in ("text", "default"):
            return guessed
    return None


def decode_text_preview(raw: bytes) -> tuple[str | None, bool]:
    """Safely decode *raw* bytes as previewable text.

    Returns ``(None, False)`` if binary data is sniffed in the first 8 KB.
    Otherwise returns ``(decoded_text, truncated)``.
    """
    sample = raw[:8192]
    if b"\x00" in sample:
        return None, False
    if sample:
        ctrl = sum(1 for b in sample if b < 32 and b not in (9, 10, 12, 13, 27))
        if ctrl / len(sample) > 0.10:
            return None, False

    text: str | None = None
    for enc in ("utf-8-sig", "cp950", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:  # pragma: no cover - latin-1 always succeeds
        return None, False

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    truncated = False
    if len(text) > TEXT_PREVIEW_MAX_CHARS:
        text = text[:TEXT_PREVIEW_MAX_CHARS]
        truncated = True
    lines = text.split("\n")
    if len(lines) > TEXT_PREVIEW_MAX_LINES:
        text = "\n".join(lines[:TEXT_PREVIEW_MAX_LINES])
        truncated = True
    return text, truncated


class PreviewTempCache:
    """Thread-safe, size-bounded temporary file cache for remote preview payloads."""

    def __init__(self, *, max_bytes: int = TEMP_CACHE_MAX_BYTES) -> None:
        self._max_bytes = max(1, int(max_bytes))
        self._lock = threading.Lock()
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        self._entries: OrderedDict[str, tuple[Path, int]] = OrderedDict()
        self._total_bytes = 0
        self._closed = False
        self._atexit_registered = False

    def _ensure_dir_locked(self) -> Path:
        if self._tmpdir is None:
            tmpdir = tempfile.TemporaryDirectory(prefix="e3-preview-")
            if os.name == "posix":
                try:
                    os.chmod(tmpdir.name, 0o700)
                except OSError:
                    pass
            self._tmpdir = tmpdir
            if not self._atexit_registered:
                atexit.register(self.close)
                self._atexit_registered = True
        return Path(self._tmpdir.name)

    def _evict_locked(self, *, keep_key: str | None = None) -> None:
        while self._total_bytes > self._max_bytes and len(self._entries) > 1:
            oldest_key, (oldest_path, oldest_size) = next(iter(self._entries.items()))
            if oldest_key == keep_key:
                self._entries.move_to_end(oldest_key)
                continue
            self._entries.pop(oldest_key, None)
            self._total_bytes = max(0, self._total_bytes - oldest_size)
            try:
                oldest_path.unlink(missing_ok=True)
            except OSError:
                pass

    def get_or_fetch(
        self,
        client: Any,
        url: str,
        *,
        cache_key: str,
        max_bytes: int,
        suffix: str = "",
        refresh: bool = False,
    ) -> Path:
        """Return a cached local temp path for *url*, fetching via ``client.fetch_bytes`` if needed."""
        with self._lock:
            if self._closed:
                raise RuntimeError("PreviewTempCache is closed")
            if not refresh and cache_key in self._entries:
                path, _ = self._entries[cache_key]
                if path.exists():
                    self._entries.move_to_end(cache_key)
                    return path
                _, old_size = self._entries.pop(cache_key)
                self._total_bytes = max(0, self._total_bytes - old_size)

        data = client.fetch_bytes(url, max_bytes=max_bytes)
        safe_suffix = suffix if _SAFE_SUFFIX_RE.match(suffix or "") else ""
        digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:20]

        with self._lock:
            if self._closed:
                raise RuntimeError("PreviewTempCache is closed")
            base_dir = self._ensure_dir_locked()
            dest = base_dir / f"{digest}{safe_suffix}"
            tmp_path = base_dir / f".{digest}.{threading.get_ident()}.tmp"
            tmp_path.write_bytes(data)
            os.replace(tmp_path, dest)
            old = self._entries.pop(cache_key, None)
            if old is not None:
                self._total_bytes = max(0, self._total_bytes - old[1])
            size = len(data)
            self._entries[cache_key] = (dest, size)
            self._entries.move_to_end(cache_key)
            self._total_bytes += size
            self._evict_locked(keep_key=cache_key)
            return dest

    def put_bytes(
        self,
        data: bytes,
        *,
        cache_key: str,
        suffix: str = "",
        refresh: bool = False,
    ) -> Path:
        """Store raw *data* in the temp cache and return its local path."""
        safe_suffix = suffix if _SAFE_SUFFIX_RE.match(suffix or "") else ""
        digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:20]

        with self._lock:
            if self._closed:
                raise RuntimeError("PreviewTempCache is closed")
            if not refresh and cache_key in self._entries:
                path, _ = self._entries[cache_key]
                if path.exists():
                    self._entries.move_to_end(cache_key)
                    return path
                _, old_size = self._entries.pop(cache_key)
                self._total_bytes = max(0, self._total_bytes - old_size)

            base_dir = self._ensure_dir_locked()
            dest = base_dir / f"{digest}{safe_suffix}"
            tmp_path = base_dir / f".{digest}.{threading.get_ident()}.tmp"
            tmp_path.write_bytes(data)
            os.replace(tmp_path, dest)
            old = self._entries.pop(cache_key, None)
            if old is not None:
                self._total_bytes = max(0, self._total_bytes - old[1])
            size = len(data)
            self._entries[cache_key] = (dest, size)
            self._entries.move_to_end(cache_key)
            self._total_bytes += size
            self._evict_locked(keep_key=cache_key)
            return dest

    def get_existing(self, cache_key: str) -> Path | None:
        """Return a cached temp path for *cache_key* without fetching, or ``None``."""
        with self._lock:
            if self._closed or cache_key not in self._entries:
                return None
            path, _ = self._entries[cache_key]
            if path.exists():
                self._entries.move_to_end(cache_key)
                return path
            _, old_size = self._entries.pop(cache_key)
            self._total_bytes = max(0, self._total_bytes - old_size)
            return None

    def clear(self) -> None:
        """Delete all cached preview files while keeping the cache usable."""
        with self._lock:
            for path, _ in self._entries.values():
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            self._entries.clear()
            self._total_bytes = 0

    def close(self) -> None:
        """Idempotently remove the backing temporary directory and all cached files."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._entries.clear()
            self._total_bytes = 0
            tmpdir = self._tmpdir
            self._tmpdir = None
        if tmpdir is not None:
            try:
                tmpdir.cleanup()
            except OSError:
                pass


def detect_terminal_capabilities(
    console: Any,
    *,
    env: Mapping[str, str] | None = None,
) -> TerminalCapabilities:
    """Detect terminal graphics support and installed PDF utilities."""
    active_env = os.environ if env is None else env
    no_color = bool(getattr(console, "no_color", False)) or bool(active_env.get("NO_COLOR"))
    raw_cs = getattr(console, "color_system", None)
    color_system = None if no_color else (str(raw_cs) if raw_cs else None)
    in_mux = bool(active_env.get("TMUX") or active_env.get("STY"))
    term = (active_env.get("TERM") or "").lower()
    term_prog = (active_env.get("TERM_PROGRAM") or "").lower()
    kitty_graphics = (
        not no_color
        and color_system is not None
        and not in_mux
        and (
            bool(active_env.get("KITTY_WINDOW_ID"))
            or term == "xterm-kitty"
            or term_prog in ("ghostty", "wezterm")
        )
    )
    has_magick = shutil.which("magick") is not None or (
        os.name == "posix" and shutil.which("convert") is not None
    )
    return TerminalCapabilities(
        color_system=color_system,
        no_color=no_color,
        kitty_graphics=kitty_graphics,
        has_pdftoppm=shutil.which("pdftoppm") is not None,
        has_pdftotext=shutil.which("pdftotext") is not None,
        has_pdfinfo=shutil.which("pdfinfo") is not None,
        has_mutool=shutil.which("mutool") is not None,
        has_chafa=shutil.which("chafa") is not None,
        has_magick=has_magick,
        has_ffmpeg=shutil.which("ffmpeg") is not None,
        has_sips=(sys.platform == "darwin" and shutil.which("sips") is not None),
        has_soffice=(
            shutil.which("soffice") is not None or shutil.which("libreoffice") is not None
        ),
        has_rsvg_convert=shutil.which("rsvg-convert") is not None,
    )


def detect_image_preview_level(caps: TerminalCapabilities) -> str:
    """Return the highest supported image preview tier for *caps*."""
    if caps.kitty_graphics:
        return "kitty"
    if caps.color_system in ("truecolor", "256") and caps.has_chafa:
        return "chafa"
    if caps.color_system in ("truecolor", "256"):
        return "halfblock"
    return "basic"


def detect_pdf_preview_level(caps: TerminalCapabilities) -> str:
    """Return the highest supported PDF preview tier for *caps*."""
    has_raster = caps.has_pdftoppm or caps.has_mutool
    if caps.kitty_graphics and has_raster:
        return "kitty"
    if caps.color_system in ("truecolor", "256") and has_raster:
        return "halfblock"
    if caps.has_pdftotext or caps.has_mutool:
        return "text"
    return "basic"


def _unescape_pdf_literal(raw: bytes) -> str:
    out = bytearray()
    i = 0
    n = len(raw)
    escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
    while i < n:
        b = raw[i]
        if b == ord("\\") and i + 1 < n:
            nxt = raw[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
                continue
            if 0x30 <= nxt <= 0x37:
                oct_end = i + 2
                while oct_end < min(n, i + 4) and 0x30 <= raw[oct_end] <= 0x37:
                    oct_end += 1
                try:
                    out.append(int(raw[i + 1 : oct_end], 8) & 0xFF)
                except ValueError:
                    pass
                i = oct_end
                continue
            out.append(nxt)
            i += 2
            continue
        out.append(b)
        i += 1
    data = bytes(out)
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", errors="replace").strip()
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le", errors="replace").strip()
    return data.decode("utf-8", errors="replace").strip()


def _decode_pdf_hex(raw: bytes) -> str:
    cleaned = re.sub(rb"\s+", b"", raw)
    if len(cleaned) % 2 == 1:
        cleaned += b"0"
    try:
        data = bytes.fromhex(cleaned.decode("ascii"))
    except ValueError:
        return ""
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", errors="replace").strip()
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le", errors="replace").strip()
    return data.decode("utf-8", errors="replace").strip()


def inspect_pdf_basic(pdf_bytes: bytes) -> dict[str, str]:
    """Extract basic PDF metadata using only Python stdlib regexes."""
    info: dict[str, str] = {}
    ver_match = _PDF_VERSION_RE.search(pdf_bytes[:1024])
    if ver_match:
        info["version"] = ver_match.group(1).decode("ascii", errors="ignore")
    page_count = len(_PDF_PAGE_RE.findall(pdf_bytes))
    if page_count > 0:
        info["pages"] = str(page_count)
    elif ver_match:
        info["pages"] = "1"
    for key in ("Title", "Author", "Subject", "Creator"):
        lit = _PDF_INFO_LITERAL_RE[key].search(pdf_bytes)
        if lit:
            val = _unescape_pdf_literal(lit.group(1))
            if val:
                info[key.lower()] = val
                continue
        hx = _PDF_INFO_HEX_RE[key].search(pdf_bytes)
        if hx:
            val = _decode_pdf_hex(hx.group(1))
            if val:
                info[key.lower()] = val
    return info


def _run_pdf_cmd(args: list[str], *, timeout: float = PDF_SUBPROCESS_TIMEOUT) -> bytes | None:
    try:
        proc = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout


def _format_size_compact(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    val = float(num_bytes)
    for unit in ("KB", "MB", "GB"):
        val /= 1024.0
        if val < 1024.0 or unit == "GB":
            return f"{val:.0f} {unit}" if val >= 100 else f"{val:.1f} {unit}"
    return f"{num_bytes} B"


_SVG_TAG_RE = re.compile(rb"<svg\b[^>]*>", re.IGNORECASE | re.DOTALL)
_SVG_ATTR_NUM_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)")
_SVG_VIEWBOX_RE = re.compile(
    rb"""viewBox\s*=\s*["']\s*[-0-9.]+\s+[-0-9.]+\s+([0-9]+(?:\.[0-9]+)?)\s+([0-9]+(?:\.[0-9]+)?)\s*["']""",
    re.IGNORECASE,
)


def _svg_attr_dim(tag_bytes: bytes, attr: bytes) -> int | None:
    match = re.search(rb"\b" + attr + rb"""\s*=\s*["']([^"']+)["']""", tag_bytes, re.IGNORECASE)
    if not match:
        return None
    raw = match.group(1).decode("ascii", errors="ignore").strip()
    if raw.endswith("%"):
        return None
    num = _SVG_ATTR_NUM_RE.match(raw)
    if not num:
        return None
    val = float(num.group(1))
    return int(round(val)) if val > 0 else None


def inspect_image_basic(data: bytes, filename: str = "") -> dict[str, str]:
    """Extract format and dimensions from common image headers using Python stdlib."""
    info: dict[str, str] = {"size": str(len(data))}
    _, ext = _basename_and_ext(filename)
    w: int | None = None
    h: int | None = None
    fmt = ""

    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and data[12:16] == b"IHDR":
        fmt = "PNG"
        w, h = struct.unpack(">II", data[16:24])
    elif data.startswith((b"GIF87a", b"GIF89a")) and len(data) >= 10:
        fmt = "GIF"
        w, h = struct.unpack("<HH", data[6:10])
    elif data.startswith(b"BM") and len(data) >= 26:
        fmt = "BMP"
        dib_size = struct.unpack("<I", data[14:18])[0]
        if dib_size == 12 and len(data) >= 22:
            w, h = struct.unpack("<HH", data[18:22])
        elif dib_size >= 40 and len(data) >= 26:
            sw, sh = struct.unpack("<ii", data[18:26])
            w, h = abs(sw), abs(sh)
    elif len(data) >= 25 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        fmt = "WebP"
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
        elif chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
            bits = struct.unpack("<I", data[21:25])[0]
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
        elif chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
            raw_w, raw_h = struct.unpack("<HH", data[26:30])
            w = raw_w & 0x3FFF
            h = raw_h & 0x3FFF
    elif data.startswith(b"\xff\xd8"):
        fmt = "JPEG"
        pos = 2
        n = len(data)
        sof_markers = {
            0xC0,
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCD,
            0xCE,
            0xCF,
        }
        while pos + 1 < n:
            if data[pos] != 0xFF:
                pos += 1
                continue
            while pos < n and data[pos] == 0xFF:
                pos += 1
            if pos >= n:
                break
            marker = data[pos]
            pos += 1
            if marker in (0x00, 0x01, 0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
                continue
            if marker == 0xDA:  # Start of Scan
                break
            if pos + 2 > n:
                break
            seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
            if seg_len < 2 or pos + seg_len > n:
                break
            if marker in sof_markers and seg_len >= 7:
                h, w = struct.unpack(">HH", data[pos + 3 : pos + 7])
                break
            pos += seg_len
    elif ext == ".svg" or b"<svg" in data[:2048].lower():
        svg_match = _SVG_TAG_RE.search(data[:8192])
        if svg_match:
            fmt = "SVG"
            tag_b = svg_match.group(0)
            w = _svg_attr_dim(tag_b, b"width")
            h = _svg_attr_dim(tag_b, b"height")
            if w is None or h is None:
                vb = _SVG_VIEWBOX_RE.search(tag_b)
                if vb:
                    vw = int(round(float(vb.group(1))))
                    vh = int(round(float(vb.group(2))))
                    if vw > 0 and vh > 0:
                        w = vw if w is None else w
                        h = vh if h is None else h

    if not fmt and ext:
        fmt = ext.lstrip(".").upper()
    if fmt:
        info["format"] = fmt
    if w is not None and h is not None and w > 0 and h > 0:
        info["width"] = str(w)
        info["height"] = str(h)
        info["dimensions"] = f"{w}x{h}"
    return info


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_to_rgb(data: bytes) -> tuple[int, int, bytes] | None:
    """Decode a non-interlaced 8-bit PNG into ``(width, height, rgb_bytes)`` using stdlib."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    pos = 8
    n = len(data)
    width = 0
    height = 0
    bit_depth = 0
    color_type = -1
    interlace = -1
    palette = b""
    trns = b""
    idat_parts: list[bytes] = []

    while pos + 8 <= n:
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        pos += 8
        if pos + length + 4 > n:
            return None
        chunk_data = data[pos : pos + length]
        pos += length + 4  # skip CRC
        if ctype == b"IHDR":
            if length != 13:
                return None
            width, height, bit_depth, color_type, comp, flt, interlace = struct.unpack(
                ">IIBBBBB", chunk_data
            )
            if (
                width <= 0
                or height <= 0
                or width * height > _PNG_MAX_PIXELS
                or bit_depth != 8
                or comp != 0
                or flt != 0
                or interlace != 0
                or color_type not in (0, 2, 3, 4, 6)
            ):
                return None
        elif ctype == b"PLTE":
            palette = chunk_data
        elif ctype == b"tRNS":
            trns = chunk_data
        elif ctype == b"IDAT":
            idat_parts.append(chunk_data)
        elif ctype == b"IEND":
            break

    if width <= 0 or height <= 0 or not idat_parts:
        return None

    bpp_map = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    bpp = bpp_map[color_type]
    stride = width * bpp
    expected_raw = height * (1 + stride)
    if expected_raw > _PNG_MAX_PIXELS * 4 + height:
        return None

    try:
        decomp = zlib.decompressobj()
        raw = decomp.decompress(b"".join(idat_parts), expected_raw + 1)
    except zlib.error:
        return None
    if len(raw) < expected_raw:
        return None

    # Reconstruct scanlines (apply PNG filters)
    prev_row = bytearray(stride)
    out_rgb = bytearray(width * height * 3)
    bg_r, bg_g, bg_b = _ALPHA_BG_RGB
    out_pos = 0
    in_pos = 0

    for _y in range(height):
        flt_type = raw[in_pos]
        in_pos += 1
        row = bytearray(raw[in_pos : in_pos + stride])
        in_pos += stride

        if flt_type == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif flt_type == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev_row[i]) & 0xFF
        elif flt_type == 3:  # Average
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif flt_type == 4:  # Paeth
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up = prev_row[i]
                up_left = prev_row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        elif flt_type != 0:
            return None

        if color_type == 2:  # RGB
            out_rgb[out_pos : out_pos + stride] = row
            out_pos += stride
        elif color_type == 6:  # RGBA
            for i in range(0, stride, 4):
                a = row[i + 3]
                if a == 255:
                    out_rgb[out_pos] = row[i]
                    out_rgb[out_pos + 1] = row[i + 1]
                    out_rgb[out_pos + 2] = row[i + 2]
                elif a == 0:
                    out_rgb[out_pos] = bg_r
                    out_rgb[out_pos + 1] = bg_g
                    out_rgb[out_pos + 2] = bg_b
                else:
                    inv = 255 - a
                    out_rgb[out_pos] = (row[i] * a + bg_r * inv) // 255
                    out_rgb[out_pos + 1] = (row[i + 1] * a + bg_g * inv) // 255
                    out_rgb[out_pos + 2] = (row[i + 2] * a + bg_b * inv) // 255
                out_pos += 3
        elif color_type == 0:  # Grayscale
            for g in row:
                out_rgb[out_pos] = g
                out_rgb[out_pos + 1] = g
                out_rgb[out_pos + 2] = g
                out_pos += 3
        elif color_type == 4:  # Grayscale + Alpha
            for i in range(0, stride, 2):
                g = row[i]
                a = row[i + 1]
                if a == 255:
                    out_rgb[out_pos] = g
                    out_rgb[out_pos + 1] = g
                    out_rgb[out_pos + 2] = g
                elif a == 0:
                    out_rgb[out_pos] = bg_r
                    out_rgb[out_pos + 1] = bg_g
                    out_rgb[out_pos + 2] = bg_b
                else:
                    inv = 255 - a
                    out_rgb[out_pos] = (g * a + bg_r * inv) // 255
                    out_rgb[out_pos + 1] = (g * a + bg_g * inv) // 255
                    out_rgb[out_pos + 2] = (g * a + bg_b * inv) // 255
                out_pos += 3
        elif color_type == 3:  # Indexed palette
            if not palette:
                return None
            max_idx = len(palette) // 3 - 1
            for idx in row:
                if idx > max_idx:
                    return None
                pi = idx * 3
                r, g, b = palette[pi], palette[pi + 1], palette[pi + 2]
                if idx < len(trns):
                    a = trns[idx]
                    inv = 255 - a
                    r = (r * a + bg_r * inv) // 255
                    g = (g * a + bg_g * inv) // 255
                    b = (b * a + bg_b * inv) // 255
                out_rgb[out_pos] = r
                out_rgb[out_pos + 1] = g
                out_rgb[out_pos + 2] = b
                out_pos += 3

        prev_row = row

    return width, height, bytes(out_rgb)


def _decode_bmp_to_rgb(data: bytes) -> tuple[int, int, bytes] | None:
    """Decode an uncompressed 24-bit or 32-bit BMP into ``(width, height, rgb_bytes)``."""
    if not data.startswith(b"BM") or len(data) < 54:
        return None
    pixel_offset = struct.unpack("<I", data[10:14])[0]
    dib_size = struct.unpack("<I", data[14:18])[0]
    if dib_size < 40:
        return None
    width, raw_height, _planes, bpp, compression = struct.unpack("<iiHHI", data[18:34])
    top_down = raw_height < 0
    height = abs(raw_height)
    if (
        width <= 0
        or height <= 0
        or width * height > _PNG_MAX_PIXELS
        or compression != 0
        or bpp not in (24, 32)
    ):
        return None
    bytes_per_px = bpp // 8
    row_stride = ((width * bpp + 31) // 32) * 4
    if pixel_offset + row_stride * height > len(data):
        return None

    out_rgb = bytearray(width * height * 3)
    out_pos = 0
    for y in range(height):
        src_y = y if top_down else (height - 1 - y)
        row_start = pixel_offset + src_y * row_stride
        for x in range(width):
            px = row_start + x * bytes_per_px
            out_rgb[out_pos] = data[px + 2]
            out_rgb[out_pos + 1] = data[px + 1]
            out_rgb[out_pos + 2] = data[px]
            out_pos += 3
    return width, height, bytes(out_rgb)


def fit_image_cells(
    width: int,
    height: int,
    *,
    max_cols: int,
    max_rows: int,
) -> tuple[int, int]:
    """Compute aspect-preserving ``(cols, rows)`` assuming ~1:2 terminal cell geometry."""
    if width <= 0 or height <= 0 or max_cols <= 0 or max_rows <= 0:
        return (max(1, max_cols), max(1, max_rows))
    target_h_px = max_rows * 2
    scale = min(max_cols / width, target_h_px / height)
    cols = max(1, min(max_cols, int(round(width * scale))))
    rows = max(1, min(max_rows, int(round((height * scale) / 2.0))))
    return (cols, rows)


def _which_magick() -> list[str] | None:
    if shutil.which("magick"):
        return ["magick"]
    if os.name == "posix" and shutil.which("convert"):
        return ["convert"]
    return None


def render_image_png(
    image_path: Path,
    *,
    max_px: int,
    caps: TerminalCapabilities,
) -> bytes | None:
    """Return PNG bytes for *image_path*, converting via host utilities when needed."""
    try:
        raw = image_path.read_bytes()
    except OSError:
        return None
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return raw

    ext = image_path.suffix.lower()
    size_px = max(120, int(max_px))
    if ext == ".svg" and caps.has_rsvg_convert:
        out = _run_pdf_cmd(
            ["rsvg-convert", "-w", str(size_px), "-f", "png", str(image_path)],
            timeout=IMAGE_SUBPROCESS_TIMEOUT,
        )
        if out and out.startswith(b"\x89PNG\r\n\x1a\n"):
            return out

    if caps.has_magick:
        cmd_prefix = _which_magick()
        if cmd_prefix is not None:
            out = _run_pdf_cmd(
                [*cmd_prefix, str(image_path), "-resize", f"{size_px}x{size_px}>", "png:-"],
                timeout=IMAGE_SUBPROCESS_TIMEOUT,
            )
            if out and out.startswith(b"\x89PNG\r\n\x1a\n"):
                return out

    if caps.has_ffmpeg:
        out = _run_pdf_cmd(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(image_path),
                "-frames:v",
                "1",
                "-vf",
                f"scale='min({size_px},iw)':'min({size_px},ih)':force_original_aspect_ratio=decrease",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ],
            timeout=IMAGE_SUBPROCESS_TIMEOUT,
        )
        if out and out.startswith(b"\x89PNG\r\n\x1a\n"):
            return out

    if caps.has_sips and sys.platform == "darwin":
        try:
            with tempfile.TemporaryDirectory(prefix="e3-sips-") as tmpdir:
                out_png = Path(tmpdir) / "out.png"
                proc = subprocess.run(
                    [
                        "sips",
                        "-s",
                        "format",
                        "png",
                        "-Z",
                        str(size_px),
                        str(image_path),
                        "--out",
                        str(out_png),
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=IMAGE_SUBPROCESS_TIMEOUT,
                    check=False,
                )
                if proc.returncode == 0 and out_png.exists():
                    out = out_png.read_bytes()
                    if out.startswith(b"\x89PNG\r\n\x1a\n"):
                        return out
        except (OSError, subprocess.SubprocessError):
            pass

    return None


def _decode_image_to_rgb(
    image_path: Path,
    *,
    max_px: int,
    caps: TerminalCapabilities,
) -> tuple[int, int, bytes] | None:
    try:
        raw = image_path.read_bytes()
    except OSError:
        return None
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        decoded = _decode_png_to_rgb(raw)
        if decoded is not None:
            return decoded
    elif raw.startswith(b"BM"):
        decoded = _decode_bmp_to_rgb(raw)
        if decoded is not None:
            return decoded
    elif raw.startswith(b"P6"):
        try:
            return parse_ppm_p6(raw)
        except ValueError:
            pass

    # Fallback: ask host converters for PPM P6 (fast to parse) or PNG.
    ext = image_path.suffix.lower()
    size_px = max(120, int(max_px))
    if ext == ".svg" and caps.has_rsvg_convert:
        png_out = _run_pdf_cmd(
            ["rsvg-convert", "-w", str(size_px), "-f", "png", str(image_path)],
            timeout=IMAGE_SUBPROCESS_TIMEOUT,
        )
        if png_out:
            decoded = _decode_png_to_rgb(png_out)
            if decoded is not None:
                return decoded

    if caps.has_magick:
        cmd_prefix = _which_magick()
        if cmd_prefix is not None:
            ppm_out = _run_pdf_cmd(
                [*cmd_prefix, str(image_path), "-resize", f"{size_px}x{size_px}>", "ppm:-"],
                timeout=IMAGE_SUBPROCESS_TIMEOUT,
            )
            if ppm_out:
                try:
                    return parse_ppm_p6(ppm_out)
                except ValueError:
                    pass

    if caps.has_ffmpeg:
        ppm_out = _run_pdf_cmd(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(image_path),
                "-frames:v",
                "1",
                "-vf",
                f"scale='min({size_px},iw)':'min({size_px},ih)':force_original_aspect_ratio=decrease",
                "-f",
                "image2pipe",
                "-vcodec",
                "ppm",
                "-",
            ],
            timeout=IMAGE_SUBPROCESS_TIMEOUT,
        )
        if ppm_out:
            try:
                return parse_ppm_p6(ppm_out)
            except ValueError:
                pass

    if caps.has_sips and sys.platform == "darwin":
        png_out = render_image_png(image_path, max_px=size_px, caps=caps)
        if png_out:
            decoded = _decode_png_to_rgb(png_out)
            if decoded is not None:
                return decoded

    return None


def render_image_halfblock(
    image_path: Path,
    *,
    max_cols: int,
    max_rows: int,
    caps: TerminalCapabilities,
) -> list[str] | None:
    """Render *image_path* into ANSI lines via ``chafa`` or pure-Python half-blocks."""
    if max_cols <= 0 or max_rows <= 0 or caps.no_color:
        return None
    if caps.color_system not in ("truecolor", "256"):
        return None

    if caps.has_chafa:
        colors_arg = "full" if caps.color_system == "truecolor" else "256"
        out = _run_pdf_cmd(
            [
                "chafa",
                "--format=symbols",
                f"--colors={colors_arg}",
                f"--size={max_cols}x{max_rows}",
                "--animate=off",
                str(image_path),
            ],
            timeout=IMAGE_SUBPROCESS_TIMEOUT,
        )
        if out:
            text = out.decode("utf-8", errors="replace").replace("\r\n", "\n").rstrip("\n")
            if text:
                return text.split("\n")

    max_px = max(max_cols, max_rows * 2, 160)
    decoded = _decode_image_to_rgb(image_path, max_px=max_px, caps=caps)
    if decoded is None:
        return None
    width, height, rgb = decoded
    return render_ppm_halfblock_lines(
        width,
        height,
        rgb,
        max_cols=max_cols,
        max_rows=max_rows,
        truecolor=(caps.color_system == "truecolor"),
    )


def extract_pdf_info_and_text(
    pdf_path: Path,
    caps: TerminalCapabilities,
) -> tuple[dict[str, str], int, str]:
    """Inspect metadata and extract text from *pdf_path* using available tools."""
    meta: dict[str, str] = {}
    if caps.has_pdfinfo:
        out = _run_pdf_cmd(["pdfinfo", str(pdf_path)])
        if out:
            text_info = out.decode("utf-8", errors="replace")
            for line in text_info.splitlines():
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                key = k.strip().lower()
                val = v.strip()
                if key in ("title", "author", "subject", "creator", "pages", "page size") and val:
                    meta[key] = val

    if not meta or "pages" not in meta:
        try:
            basic = inspect_pdf_basic(pdf_path.read_bytes())
        except OSError:
            basic = {}
        for k, v in basic.items():
            meta.setdefault(k, v)

    pages = 1
    raw_pages = meta.get("pages", "")
    if raw_pages.isdigit():
        pages = max(1, int(raw_pages))

    extracted = ""
    raw_text: bytes | None = None
    if caps.has_pdftotext:
        raw_text = _run_pdf_cmd(
            [
                "pdftotext",
                "-f",
                "1",
                "-l",
                str(PDF_PREVIEW_MAX_TEXT_PAGES),
                "-layout",
                str(pdf_path),
                "-",
            ]
        )
    elif caps.has_mutool:
        raw_text = _run_pdf_cmd(
            [
                "mutool",
                "draw",
                "-F",
                "txt",
                "-o",
                "-",
                str(pdf_path),
                f"1-{PDF_PREVIEW_MAX_TEXT_PAGES}",
            ]
        )

    if raw_text:
        extracted = raw_text.decode("utf-8", errors="replace")
        extracted = extracted.replace("\r\n", "\n").replace("\r", "\n")
        extracted = extracted.replace("\x0c", "\n\n---\n\n").strip()
        if len(extracted) > TEXT_PREVIEW_MAX_CHARS:
            extracted = extracted[:TEXT_PREVIEW_MAX_CHARS] + "\n\n… (truncated)"

    return meta, pages, extracted


def parse_ppm_p6(data: bytes) -> tuple[int, int, bytes]:
    """Parse a binary PPM (``P6``) image into ``(width, height, rgb_bytes)``."""
    n = len(data)
    pos = 0
    tokens: list[bytes] = []
    while len(tokens) < 4:
        while pos < n and data[pos] in b" \t\r\n":
            pos += 1
        if pos < n and data[pos : pos + 1] == b"#":
            while pos < n and data[pos : pos + 1] not in (b"\n", b"\r"):
                pos += 1
            continue
        start = pos
        while pos < n and data[pos] not in b" \t\r\n#":
            pos += 1
        if start == pos:
            raise ValueError("Unexpected EOF parsing PPM header")
        tokens.append(data[start:pos])

    if tokens[0] != b"P6":
        raise ValueError(f"Unsupported PPM magic: {tokens[0]!r}")
    width = int(tokens[1])
    height = int(tokens[2])
    maxval = int(tokens[3])
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid PPM dimensions: {width}x{height}")
    if maxval != 255:
        raise ValueError(f"Unsupported PPM maxval: {maxval}")
    if pos >= n or data[pos] not in b" \t\r\n":
        raise ValueError("Missing whitespace delimiter after PPM header")
    pos += 1
    expected = width * height * 3
    if n - pos < expected:
        raise ValueError(f"Truncated PPM pixel data: expected {expected} bytes, got {n - pos}")
    return width, height, data[pos : pos + expected]


def _rgb_to_256(r: int, g: int, b: int) -> int:
    if r == g == b:
        if r < 8:
            return 16
        if r > 248:
            return 231
        return 232 + round(((r - 8) / 247) * 24)
    ri = round(r / 255 * 5)
    gi = round(g / 255 * 5)
    bi = round(b / 255 * 5)
    return 16 + 36 * ri + 6 * gi + bi


def render_ppm_halfblock_lines(
    width: int,
    height: int,
    rgb: bytes,
    *,
    max_cols: int,
    max_rows: int,
    truecolor: bool,
) -> list[str]:
    """Scale an RGB buffer and render ANSI upper-half-block (``▀``) terminal rows."""
    if width <= 0 or height <= 0 or max_cols <= 0 or max_rows <= 0:
        return []
    target_h_px = max_rows * 2
    scale = min(max_cols / width, target_h_px / height)
    out_w = max(1, min(max_cols, int(round(width * scale))))
    out_h = max(2, min(target_h_px, int(round(height * scale))))
    if out_h % 2 == 1:
        out_h = out_h - 1 if out_h > 2 else 2

    x_map = [min(width - 1, int(x * width / out_w)) * 3 for x in range(out_w)]
    y_map = [min(height - 1, int(y * height / out_h)) * width * 3 for y in range(out_h)]

    lines: list[str] = []
    for y in range(0, out_h, 2):
        top_row = y_map[y]
        bot_row = y_map[y + 1]
        parts: list[str] = []
        last_key: tuple[int, ...] | None = None
        for x_off in x_map:
            ti = top_row + x_off
            bi = bot_row + x_off
            tr, tg, tb = rgb[ti], rgb[ti + 1], rgb[ti + 2]
            br, bg, bb = rgb[bi], rgb[bi + 1], rgb[bi + 2]
            if truecolor:
                key: tuple[int, ...] = (tr, tg, tb, br, bg, bb)
                if key != last_key:
                    parts.append(f"\x1b[38;2;{tr};{tg};{tb};48;2;{br};{bg};{bb}m")
                    last_key = key
            else:
                fg = _rgb_to_256(tr, tg, tb)
                bgc = _rgb_to_256(br, bg, bb)
                key = (fg, bgc)
                if key != last_key:
                    parts.append(f"\x1b[38;5;{fg};48;5;{bgc}m")
                    last_key = key
            parts.append("▀")
        parts.append("\x1b[0m")
        lines.append("".join(parts))
    return lines


def render_pdf_page_halfblock(
    pdf_path: Path,
    page: int,
    *,
    max_cols: int,
    max_rows: int,
    caps: TerminalCapabilities,
) -> list[str] | None:
    """Rasterize one PDF *page* and convert it into half-block ANSI lines."""
    scale_px = max(max_cols, max_rows * 2, 160)
    raw_ppm: bytes | None = None
    if caps.has_pdftoppm:
        raw_ppm = _run_pdf_cmd(
            [
                "pdftoppm",
                "-f",
                str(page),
                "-l",
                str(page),
                "-scale-to",
                str(scale_px),
                str(pdf_path),
            ]
        )
    elif caps.has_mutool:
        raw_ppm = _run_pdf_cmd(
            ["mutool", "draw", "-F", "ppm", "-r", "72", "-o", "-", str(pdf_path), str(page)]
        )
    if not raw_ppm:
        return None
    try:
        width, height, rgb = parse_ppm_p6(raw_ppm)
    except ValueError:
        return None
    return render_ppm_halfblock_lines(
        width,
        height,
        rgb,
        max_cols=max_cols,
        max_rows=max_rows,
        truecolor=(caps.color_system == "truecolor"),
    )


def render_pdf_page_png(
    pdf_path: Path,
    page: int,
    *,
    max_px: int,
    caps: TerminalCapabilities,
) -> bytes | None:
    """Rasterize one PDF *page* into PNG bytes for Kitty Graphics Protocol rendering."""
    if caps.has_pdftoppm:
        return _run_pdf_cmd(
            [
                "pdftoppm",
                "-png",
                "-f",
                str(page),
                "-l",
                str(page),
                "-scale-to",
                str(max(120, max_px)),
                str(pdf_path),
            ]
        )
    if caps.has_mutool:
        return _run_pdf_cmd(
            ["mutool", "draw", "-F", "png", "-r", "120", "-o", "-", str(pdf_path), str(page)]
        )
    return None


def encode_kitty_graphics(
    png_bytes: bytes,
    *,
    row: int,
    col: int,
    cols: int,
    rows: int,
) -> str:
    """Encode PNG bytes into chunked Kitty Graphics Protocol APC escape sequences."""
    b64 = base64.b64encode(png_bytes).decode("ascii")
    chunk_size = 4096
    chunks = [b64[i : i + chunk_size] for i in range(0, len(b64), chunk_size)] or [""]
    parts = [f"\x1b[{row};{col}H"]
    for idx, chunk in enumerate(chunks):
        more = 1 if idx < len(chunks) - 1 else 0
        if idx == 0:
            parts.append(f"\x1b_Ga=T,f=100,q=2,c={cols},r={rows},m={more};{chunk}\x1b\\")
        else:
            parts.append(f"\x1b_Gm={more};{chunk}\x1b\\")
    return "".join(parts)


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _read_zip_member_limited(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    max_bytes: int = _OFFICE_XML_MEMBER_MAX_BYTES,
) -> bytes | None:
    if info.file_size > max_bytes:
        return None
    try:
        with zf.open(info, "r") as fp:
            data = fp.read(max_bytes + 1)
    except (OSError, zipfile.BadZipFile, RuntimeError):
        return None
    if len(data) > max_bytes:
        return None
    return data


def _format_md_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    max_cols = max(len(r) for r in rows)
    if max_cols == 0:
        return ""
    norm = [
        [cell.replace("\n", " ").replace("|", "\\|").strip() for cell in r]
        + [""] * (max_cols - len(r))
        for r in rows
    ]
    header = "| " + " | ".join(norm[0]) + " |"
    sep = "| " + " | ".join(["---"] * max_cols) + " |"
    body = ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join([header, sep, *body])


def _extract_ooxml_table(tbl_el: ET.Element, text_tag: str = "t") -> list[list[str]]:
    rows: list[list[str]] = []
    for child in tbl_el:
        if _xml_local_name(child.tag) != "tr":
            continue
        cells: list[str] = []
        for cell in child:
            if _xml_local_name(cell.tag) != "tc":
                continue
            parts: list[str] = []
            for p in cell.iter():
                if _xml_local_name(p.tag) == "p":
                    p_txt = "".join(
                        t.text or "" for t in p.iter() if _xml_local_name(t.tag) == text_tag
                    ).strip()
                    if p_txt:
                        parts.append(p_txt)
            cells.append(" / ".join(parts))
        if any(cells):
            rows.append(cells)
    return rows


def extract_pptx_markdown(path: Path) -> tuple[str, int]:
    """Extract slide text, tables, and speaker notes from a ``.pptx`` file."""
    slide_re = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
    notes_re = re.compile(r"^ppt/notesSlides/notesSlide(\d+)\.xml$")
    slides_map: dict[int, zipfile.ZipInfo] = {}
    notes_map: dict[int, zipfile.ZipInfo] = {}

    try:
        with zipfile.ZipFile(path, "r") as zf:
            for info in zf.infolist():
                m = slide_re.match(info.filename)
                if m:
                    slides_map[int(m.group(1))] = info
                    continue
                nm = notes_re.match(info.filename)
                if nm:
                    notes_map[int(nm.group(1))] = info

            slide_nums = sorted(slides_map)
            sections: list[str] = []
            for snum in slide_nums:
                xml_bytes = _read_zip_member_limited(zf, slides_map[snum])
                if not xml_bytes:
                    continue
                try:
                    root = ET.fromstring(xml_bytes)
                except ET.ParseError:
                    continue
                blocks: list[str] = []
                title_text = ""
                for el in root.iter():
                    local = _xml_local_name(el.tag)
                    if local == "sp":
                        is_title = False
                        for ph in el.iter():
                            if _xml_local_name(ph.tag) == "ph" and ph.attrib.get("type", "") in (
                                "title",
                                "ctrTitle",
                            ):
                                is_title = True
                                break
                        paras: list[str] = []
                        for p in el.iter():
                            if _xml_local_name(p.tag) == "p":
                                p_txt = "".join(
                                    t.text or "" for t in p.iter() if _xml_local_name(t.tag) == "t"
                                ).strip()
                                if p_txt:
                                    paras.append(p_txt)
                        if not paras:
                            continue
                        if is_title and not title_text:
                            title_text = paras[0]
                            if len(paras) > 1:
                                blocks.extend(paras[1:])
                        else:
                            blocks.extend(paras)
                    elif local == "tbl":
                        tbl_rows = _extract_ooxml_table(el, text_tag="t")
                        md_tbl = _format_md_table(tbl_rows)
                        if md_tbl:
                            blocks.append(md_tbl)

                heading = f"## Slide {snum}: {title_text}" if title_text else f"## Slide {snum}"
                slide_lines = [heading]
                if blocks:
                    slide_lines.append("")
                    for blk in blocks:
                        if blk.startswith("| "):
                            slide_lines.append(blk)
                            slide_lines.append("")
                        else:
                            slide_lines.append(f"- {blk}")

                if snum in notes_map:
                    n_bytes = _read_zip_member_limited(zf, notes_map[snum])
                    if n_bytes:
                        try:
                            n_root = ET.fromstring(n_bytes)
                            note_paras: list[str] = []
                            for p in n_root.iter():
                                if _xml_local_name(p.tag) == "p":
                                    pt = "".join(
                                        t.text or ""
                                        for t in p.iter()
                                        if _xml_local_name(t.tag) == "t"
                                    ).strip()
                                    if pt and not pt.isdigit():
                                        note_paras.append(pt)
                            if note_paras:
                                slide_lines.extend(["", "> Notes: " + " ".join(note_paras)])
                        except ET.ParseError:
                            pass
                sections.append("\n".join(slide_lines).rstrip())
    except (OSError, zipfile.BadZipFile):
        return ("", 0)

    text = "\n\n---\n\n".join(sections).strip()
    if len(text) > TEXT_PREVIEW_MAX_CHARS:
        text = text[:TEXT_PREVIEW_MAX_CHARS] + "\n\n… (truncated)"
    return (text, len(slide_nums))


def extract_docx_markdown(path: Path) -> str:
    """Extract headings, paragraphs, and tables from a ``.docx`` file."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            try:
                info = zf.getinfo("word/document.xml")
            except KeyError:
                return ""
            xml_bytes = _read_zip_member_limited(zf, info)
            if not xml_bytes:
                return ""
            root = ET.fromstring(xml_bytes)
    except (OSError, zipfile.BadZipFile, ET.ParseError):
        return ""

    body = next((el for el in root.iter() if _xml_local_name(el.tag) == "body"), None)
    if body is None:
        return ""

    blocks: list[str] = []
    for child in body:
        local = _xml_local_name(child.tag)
        if local == "p":
            txt = "".join(t.text or "" for t in child.iter() if _xml_local_name(t.tag) == "t").strip()
            if not txt:
                continue
            pstyle = ""
            for ps in child.iter():
                if _xml_local_name(ps.tag) == "pStyle":
                    for k, v in ps.attrib.items():
                        if _xml_local_name(k) == "val":
                            pstyle = v.lower()
                            break
                    break
            m = re.match(r"^(?:heading|title)(\d?)$", pstyle)
            if pstyle == "title":
                blocks.append(f"# {txt}")
            elif m:
                lvl = int(m.group(1)) if m.group(1) else 2
                lvl = max(1, min(6, lvl))
                blocks.append(f"{'#' * lvl} {txt}")
            else:
                blocks.append(txt)
        elif local == "tbl":
            tbl_rows = _extract_ooxml_table(child, text_tag="t")
            md_tbl = _format_md_table(tbl_rows)
            if md_tbl:
                blocks.append(md_tbl)

    text = "\n\n".join(blocks).strip()
    if len(text) > TEXT_PREVIEW_MAX_CHARS:
        text = text[:TEXT_PREVIEW_MAX_CHARS] + "\n\n… (truncated)"
    return text


def _xlsx_col_index(cell_ref: str) -> int:
    col = 0
    for ch in cell_ref:
        if "A" <= ch <= "Z":
            col = col * 26 + (ord(ch) - ord("A") + 1)
        elif "a" <= ch <= "z":
            col = col * 26 + (ord(ch) - ord("a") + 1)
        else:
            break
    return max(0, col - 1)


def extract_xlsx_markdown(path: Path) -> str:
    """Extract sheets from an ``.xlsx`` file as Markdown tables (capped at 50x20)."""
    sheet_re = re.compile(r"^xl/worksheets/sheet(\d+)\.xml$")
    try:
        with zipfile.ZipFile(path, "r") as zf:
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                ss_bytes = _read_zip_member_limited(zf, zf.getinfo("xl/sharedStrings.xml"))
                if ss_bytes:
                    try:
                        ss_root = ET.fromstring(ss_bytes)
                        for si in ss_root.iter():
                            if _xml_local_name(si.tag) == "si":
                                shared_strings.append(
                                    "".join(
                                        t.text or ""
                                        for t in si.iter()
                                        if _xml_local_name(t.tag) == "t"
                                    )
                                )
                    except ET.ParseError:
                        pass

            sheet_names: dict[int, str] = {}
            if "xl/workbook.xml" in zf.namelist():
                wb_bytes = _read_zip_member_limited(zf, zf.getinfo("xl/workbook.xml"))
                if wb_bytes:
                    try:
                        wb_root = ET.fromstring(wb_bytes)
                        idx = 1
                        for sh in wb_root.iter():
                            if _xml_local_name(sh.tag) == "sheet":
                                name = sh.attrib.get("name", f"Sheet {idx}")
                                sheet_names[idx] = name
                                idx += 1
                    except ET.ParseError:
                        pass

            sheets: list[tuple[int, zipfile.ZipInfo]] = []
            for info in zf.infolist():
                m = sheet_re.match(info.filename)
                if m:
                    sheets.append((int(m.group(1)), info))
            sheets.sort(key=lambda item: item[0])

            sections: list[str] = []
            for snum, info in sheets:
                xml_bytes = _read_zip_member_limited(zf, info)
                if not xml_bytes:
                    continue
                try:
                    root = ET.fromstring(xml_bytes)
                except ET.ParseError:
                    continue
                rows_out: list[list[str]] = []
                truncated_rows = False
                for row_el in root.iter():
                    if _xml_local_name(row_el.tag) != "row":
                        continue
                    if len(rows_out) >= XLSX_PREVIEW_MAX_ROWS:
                        truncated_rows = True
                        break
                    row_vals: dict[int, str] = {}
                    for c_el in row_el:
                        if _xml_local_name(c_el.tag) != "c":
                            continue
                        ref = c_el.attrib.get("r", "")
                        col_idx = _xlsx_col_index(ref) if ref else len(row_vals)
                        if col_idx >= XLSX_PREVIEW_MAX_COLS:
                            continue
                        ctype = c_el.attrib.get("t", "")
                        val = ""
                        if ctype == "inlineStr":
                            val = "".join(
                                t.text or "" for t in c_el.iter() if _xml_local_name(t.tag) == "t"
                            )
                        else:
                            v_el = next(
                                (x for x in c_el if _xml_local_name(x.tag) == "v"), None
                            )
                            if v_el is not None and v_el.text is not None:
                                if ctype == "s" and v_el.text.isdigit():
                                    ss_idx = int(v_el.text)
                                    val = shared_strings[ss_idx] if 0 <= ss_idx < len(shared_strings) else ""
                                else:
                                    val = v_el.text
                        if val:
                            row_vals[col_idx] = val
                    if row_vals:
                        max_c = min(XLSX_PREVIEW_MAX_COLS - 1, max(row_vals))
                        rows_out.append([row_vals.get(i, "") for i in range(max_c + 1)])

                title = sheet_names.get(snum, f"Sheet {snum}")
                sec = [f"## {title}"]
                if rows_out:
                    sec.append("")
                    sec.append(_format_md_table(rows_out))
                    if truncated_rows:
                        sec.append(f"\n> Truncated to first {XLSX_PREVIEW_MAX_ROWS} rows.")
                else:
                    sec.append("\n*(empty sheet)*")
                sections.append("\n".join(sec))
    except (OSError, zipfile.BadZipFile):
        return ""

    text = "\n\n---\n\n".join(sections).strip()
    if len(text) > TEXT_PREVIEW_MAX_CHARS:
        text = text[:TEXT_PREVIEW_MAX_CHARS] + "\n\n… (truncated)"
    return text


def extract_odf_markdown(path: Path, ext: str) -> str:
    """Extract text/tables from ``.odp``, ``.odt``, or ``.ods`` via ``content.xml``."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            try:
                info = zf.getinfo("content.xml")
            except KeyError:
                return ""
            xml_bytes = _read_zip_member_limited(zf, info)
            if not xml_bytes:
                return ""
            root = ET.fromstring(xml_bytes)
    except (OSError, zipfile.BadZipFile, ET.ParseError):
        return ""

    def _el_text(el: ET.Element) -> str:
        return "".join(el.itertext()).strip()

    sections: list[str] = []
    if ext == ".odp":
        slide_idx = 0
        for el in root.iter():
            if _xml_local_name(el.tag) == "page":
                slide_idx += 1
                paras = [
                    _el_text(p)
                    for p in el.iter()
                    if _xml_local_name(p.tag) in ("p", "h") and _el_text(p)
                ]
                lines = [f"## Slide {slide_idx}"]
                if paras:
                    lines.append("")
                    lines.extend(f"- {p}" for p in paras)
                sections.append("\n".join(lines))
    elif ext == ".ods":
        for tbl in root.iter():
            if _xml_local_name(tbl.tag) != "table":
                continue
            tname = ""
            for k, v in tbl.attrib.items():
                if _xml_local_name(k) == "name":
                    tname = v
                    break
            rows_out: list[list[str]] = []
            for tr in tbl:
                if _xml_local_name(tr.tag) != "table-row":
                    continue
                if len(rows_out) >= XLSX_PREVIEW_MAX_ROWS:
                    break
                cells: list[str] = []
                for tc in tr:
                    if _xml_local_name(tc.tag) != "table-cell":
                        continue
                    if len(cells) >= XLSX_PREVIEW_MAX_COLS:
                        break
                    cells.append(_el_text(tc))
                if any(cells):
                    rows_out.append(cells)
            if rows_out:
                sec = [f"## {tname or 'Sheet'}", "", _format_md_table(rows_out)]
                sections.append("\n".join(sec))
    else:  # .odt
        for el in root.iter():
            local = _xml_local_name(el.tag)
            if local == "h":
                txt = _el_text(el)
                if txt:
                    lvl = 2
                    for k, v in el.attrib.items():
                        if _xml_local_name(k) == "outline-level" and v.isdigit():
                            lvl = max(1, min(6, int(v)))
                    sections.append(f"{'#' * lvl} {txt}")
            elif local == "p":
                txt = _el_text(el)
                if txt:
                    sections.append(txt)

    joiner = "\n\n---\n\n" if ext in (".odp", ".ods") else "\n\n"
    text = joiner.join(sections).strip()
    if len(text) > TEXT_PREVIEW_MAX_CHARS:
        text = text[:TEXT_PREVIEW_MAX_CHARS] + "\n\n… (truncated)"
    return text


def convert_office_to_pdf(
    office_path: Path,
    caps: TerminalCapabilities,
) -> Path | None:
    """Convert an Office/ODF document to a sibling PDF using headless LibreOffice."""
    if not caps.has_soffice or caps.no_color or not (caps.has_pdftoppm or caps.has_mutool):
        return None
    out_pdf = office_path.with_suffix(".pdf")
    if out_pdf.exists() and out_pdf.stat().st_size > 0:
        return out_pdf
    bin_path = shutil.which("soffice") or shutil.which("libreoffice")
    if not bin_path:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="e3-soffice-profile-") as profile_dir:
            profile_uri = Path(profile_dir).resolve().as_uri()
            subprocess.run(
                [
                    bin_path,
                    "--headless",
                    "--nologo",
                    "--nofirststartwizard",
                    f"-env:UserInstallation={profile_uri}",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(office_path.parent),
                    str(office_path),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=OFFICE_SUBPROCESS_TIMEOUT,
                check=False,
            )
    except (OSError, subprocess.SubprocessError):
        return None
    if out_pdf.exists() and out_pdf.stat().st_size > 0:
        return out_pdf
    return None


def extract_archive_markdown(path: Path, filename: str) -> tuple[str, int]:
    """List entries inside a zip or tar archive read-only as Markdown."""
    entries: list[tuple[str, int]] = []
    total_count = 0
    lower = (filename or path.name).lower()
    try:
        if lower.endswith(".zip") or zipfile.is_zipfile(path):
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
                total_count = len(infos)
                for info in infos[:ARCHIVE_PREVIEW_MAX_ENTRIES]:
                    entries.append((info.filename, info.file_size))
        else:
            with tarfile.open(path, "r:*") as tf:
                members = tf.getmembers()
                total_count = len(members)
                for m in members[:ARCHIVE_PREVIEW_MAX_ENTRIES]:
                    suffix = "/" if m.isdir() and not m.name.endswith("/") else ""
                    entries.append((m.name + suffix, m.size))
    except (OSError, zipfile.BadZipFile, tarfile.TarError):
        return ("", 0)

    lines = [f"# {filename or path.name}", "", f"- Entries: {total_count}"]
    if entries:
        lines.extend(["", "| Name | Size |", "| --- | --- |"])
        for name, size in entries:
            safe_name = name.replace("|", "\\|").replace("\n", " ")
            size_str = "-" if safe_name.endswith("/") else _format_size_compact(max(0, size))
            lines.append(f"| `{safe_name}` | {size_str} |")
    if total_count > ARCHIVE_PREVIEW_MAX_ENTRIES:
        lines.append("")
        lines.append(
            f"> Showing first {ARCHIVE_PREVIEW_MAX_ENTRIES} of {total_count} entries."
        )
    return ("\n".join(lines), total_count)


_MD_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_MD_IMAGE_RE = re.compile(
    r"""!\[([^\]]*)\]\(\s*(?:<([^>]+)>|([^)\s]+))(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)"""
)


def split_markdown_inline_images(md_text: str) -> list[tuple[str, Any]]:
    """Split *md_text* into alternating ``("md", chunk)`` and ``("image", MarkdownImageRef)`` items.

    Images inside fenced code blocks are ignored. Inline images inside a text
    line keep the Markdown line and emit the image immediately after it.
    """
    result: list[tuple[str, Any]] = []
    md_buf: list[str] = []
    in_fence = False
    fence_marker = ""

    def _flush_md() -> None:
        if md_buf:
            chunk = "\n".join(md_buf)
            if chunk.strip() or len(result) > 0:
                result.append(("md", chunk))
            md_buf.clear()

    for line_idx, line in enumerate(md_text.splitlines()):
        fence_match = _MD_FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
                fence_marker = ""
            md_buf.append(line)
            continue

        if in_fence:
            md_buf.append(line)
            continue

        matches = list(_MD_IMAGE_RE.finditer(line))
        if not matches:
            md_buf.append(line)
            continue

        # Check if the line consists purely of image reference(s) and whitespace.
        stripped_without_imgs = _MD_IMAGE_RE.sub("", line).strip()
        if not stripped_without_imgs:
            _flush_md()
            for m in matches:
                url = (m.group(2) or m.group(3) or "").strip()
                if url:
                    result.append(
                        ("image", MarkdownImageRef(alt=m.group(1).strip(), url=url, line_index=line_idx))
                    )
        else:
            md_buf.append(line)
            _flush_md()
            for m in matches:
                url = (m.group(2) or m.group(3) or "").strip()
                if url:
                    result.append(
                        ("image", MarkdownImageRef(alt=m.group(1).strip(), url=url, line_index=line_idx))
                    )

    _flush_md()
    return result


def extract_markdown_image_urls(
    md_text: str,
    *,
    limit: int = MD_INLINE_MAX_IMAGES,
) -> list[str]:
    """Return unique fetchable image URLs (``http(s)`` or ``data:image/...;base64,``) in order."""
    seen: set[str] = set()
    urls: list[str] = []
    for kind, item in split_markdown_inline_images(md_text):
        if kind != "image":
            continue
        url = item.url.strip()
        lower = url.lower()
        is_data = lower.startswith("data:image/") and ";base64," in lower
        is_http = lower.startswith(("http://", "https://"))
        if not (is_data or is_http):
            continue
        if url in seen:
            continue
        seen.add(url)
        urls.append(url)
        if len(urls) >= limit:
            break
    return urls


def _decode_data_image_uri(uri: str) -> tuple[bytes, str] | None:
    if not uri.lower().startswith("data:image/") or ";base64," not in uri.lower():
        return None
    header, _, b64_part = uri.partition(",")
    mime = header[5:].split(";", 1)[0].strip().lower()
    ext = _MIME_TO_IMG_EXT.get(mime, ".bin")
    try:
        data = base64.b64decode(b64_part, validate=False)
    except Exception:
        return None
    if not data or len(data) > IMAGE_PREVIEW_MAX_BYTES:
        return None
    return data, ext


def fetch_markdown_inline_images(
    client: Any,
    md_text: str,
    *,
    temp_cache: PreviewTempCache,
    base_url: str = "",
    refresh: bool = False,
    should_continue: Callable[[], bool] | None = None,
) -> dict[str, HydratedImage]:
    """Fetch eligible inline images referenced by *md_text* into *temp_cache*."""
    urls = extract_markdown_image_urls(md_text)
    hydrated: dict[str, HydratedImage] = {}
    if not urls:
        return hydrated

    for url in urls:
        if should_continue is not None and not should_continue():
            break
        lower = url.lower()
        cache_key = f"img:{url}"
        local_path: Path | None = None
        if lower.startswith("data:image/"):
            decoded = _decode_data_image_uri(url)
            if decoded is None:
                continue
            raw_data, ext = decoded
            try:
                local_path = temp_cache.put_bytes(
                    raw_data, cache_key=cache_key, suffix=ext, refresh=refresh
                )
            except (OSError, RuntimeError):
                continue
        elif lower.startswith(("http://", "https://")):
            parsed = urlsplit(url)
            if parsed.scheme.casefold() == "http":
                try:
                    same_site = bool(base_url) and is_same_site(url, base_url)
                except E3Error:
                    same_site = False
                if not same_site:
                    continue
            if not hasattr(client, "fetch_bytes"):
                continue
            _, ext = _basename_and_ext(parsed.path)
            if ext not in _IMAGE_EXTS:
                ext = ""
            try:
                local_path = temp_cache.get_or_fetch(
                    client,
                    url,
                    cache_key=cache_key,
                    max_bytes=IMAGE_PREVIEW_MAX_BYTES,
                    suffix=ext,
                    refresh=refresh,
                )
            except (E3Error, OSError, RuntimeError):
                continue
        else:
            continue

        if local_path is not None and local_path.exists():
            try:
                raw_bytes = local_path.read_bytes()
                meta = inspect_image_basic(raw_bytes, filename=local_path.name)
            except OSError:
                meta = {}
            hydrated[url] = HydratedImage(path=local_path, meta=meta)

    return hydrated


def _format_image_markdown(
    filename: str,
    meta: Mapping[str, str],
    *,
    level: str,
) -> str:
    lines = [f"# {filename}", ""]
    if meta.get("format"):
        lines.append(f"- Format: {meta['format']}")
    if meta.get("dimensions"):
        lines.append(f"- Dimensions: {meta['dimensions']}")
    raw_size = meta.get("size", "")
    if raw_size.isdigit():
        lines.append(f"- Size: {_format_size_compact(int(raw_size))}")
    lines.append(f"- Preview level: `{level}`")
    if level == "basic":
        lines.extend(["", "> Color terminal required for inline image preview. Press `d` to download."])
    return "\n".join(lines)


def _format_pdf_markdown(
    filename: str,
    meta: Mapping[str, str],
    pages: int,
    extracted_text: str,
    *,
    level: str,
) -> str:
    lines = [f"# {filename}", ""]
    lines.append(f"- Pages: {pages}")
    if meta.get("title"):
        lines.append(f"- Title: {meta['title']}")
    if meta.get("author"):
        lines.append(f"- Author: {meta['author']}")
    if meta.get("page size"):
        lines.append(f"- Page size: {meta['page size']}")
    elif meta.get("version"):
        lines.append(f"- PDF version: {meta['version']}")
    lines.append(f"- Preview level: `{level}`")
    if extracted_text:
        lines.extend(["", "## Extracted Text", "", extracted_text])
    else:
        lines.extend(
            [
                "",
                "> No text extractor (`pdftotext` / `mutool`) available or document contains no extractable text.",
                "> Press `d` to download this PDF.",
            ]
        )
    return "\n".join(lines)


def load_remote_file_preview(
    client: Any,
    remote_meta: Mapping[str, Any],
    *,
    fallback_md: str,
    temp_cache: PreviewTempCache,
    caps: TerminalCapabilities,
    refresh: bool = False,
) -> PreviewPayload:
    """Fetch (when size-eligible) and classify a remote file into a :class:`PreviewPayload`."""
    url = str(remote_meta.get("url") or "")
    filename = str(remote_meta.get("filename") or "")
    mimetype = str(remote_meta.get("mimetype") or "")
    raw_size = remote_meta.get("size")
    size = int(raw_size) if isinstance(raw_size, int) and raw_size > 0 else None

    if not url or not hasattr(client, "fetch_bytes"):
        return PreviewPayload(text=fallback_md, mode="markdown")

    if is_pdf_filename(filename, mimetype):
        if size is not None and size > PDF_PREVIEW_MAX_BYTES:
            limit_mb = PDF_PREVIEW_MAX_BYTES // (1024 * 1024)
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Auto-preview skipped: file size exceeds {limit_mb} MB limit. Press `d` to download.",
                mode="markdown",
            )
        try:
            pdf_path = temp_cache.get_or_fetch(
                client,
                url,
                cache_key=url,
                max_bytes=PDF_PREVIEW_MAX_BYTES,
                suffix=".pdf",
                refresh=refresh,
            )
        except E3Error as exc:
            return PreviewPayload(
                text=f"{fallback_md}\n\n> PDF preview unavailable: {exc}",
                mode="markdown",
            )
        meta, pages, extracted = extract_pdf_info_and_text(pdf_path, caps)
        level = detect_pdf_preview_level(caps)
        md_text = _format_pdf_markdown(filename or "document.pdf", meta, pages, extracted, level=level)
        return PreviewPayload(
            text=md_text,
            mode="pdf",
            badge=f"PDF {pages}p",
            pdf_path=pdf_path,
            pdf_pages=pages,
            pdf_meta=meta,
            pdf_text=extracted,
        )

    if is_image_filename(filename, mimetype):
        if size is not None and size > IMAGE_PREVIEW_MAX_BYTES:
            limit_mb = IMAGE_PREVIEW_MAX_BYTES // (1024 * 1024)
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Auto-preview skipped: image exceeds {limit_mb} MB limit. Press `d` to download.",
                mode="markdown",
            )
        _, ext = _basename_and_ext(filename)
        if ext not in _IMAGE_EXTS:
            mt = mimetype.split(";", 1)[0].strip().lower()
            ext = _MIME_TO_IMG_EXT.get(mt, "")
        try:
            img_path = temp_cache.get_or_fetch(
                client,
                url,
                cache_key=f"img:{url}",
                max_bytes=IMAGE_PREVIEW_MAX_BYTES,
                suffix=ext,
                refresh=refresh,
            )
        except E3Error as exc:
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Image preview unavailable: {exc}",
                mode="markdown",
            )
        try:
            img_meta = inspect_image_basic(img_path.read_bytes(), filename=filename)
        except OSError:
            img_meta = {}
        img_level = detect_image_preview_level(caps)
        dims = img_meta.get("dimensions", "")
        badge = f"IMG {dims}" if dims else "IMG"
        md_text = _format_image_markdown(filename or "image", img_meta, level=img_level)
        return PreviewPayload(
            text=md_text,
            mode="image",
            badge=badge,
            image_path=img_path,
            image_meta=img_meta,
        )

    if is_office_filename(filename, mimetype):
        if size is not None and size > OFFICE_PREVIEW_MAX_BYTES:
            limit_mb = OFFICE_PREVIEW_MAX_BYTES // (1024 * 1024)
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Auto-preview skipped: document exceeds {limit_mb} MB limit. Press `d` to download.",
                mode="markdown",
            )
        _, ext = _basename_and_ext(filename)
        if ext not in _OFFICE_EXTS:
            ext = ".bin"
        try:
            office_path = temp_cache.get_or_fetch(
                client,
                url,
                cache_key=f"office:{url}",
                max_bytes=OFFICE_PREVIEW_MAX_BYTES,
                suffix=ext,
                refresh=refresh,
            )
        except E3Error as exc:
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Document preview unavailable: {exc}",
                mode="markdown",
            )
        ext_label = ext.lstrip(".").upper() or "DOC"
        converted_pdf = convert_office_to_pdf(office_path, caps)
        if converted_pdf is not None:
            meta, pages, extracted = extract_pdf_info_and_text(converted_pdf, caps)
            level = detect_pdf_preview_level(caps)
            md_text = _format_pdf_markdown(
                filename or office_path.name, meta, pages, extracted, level=level
            )
            return PreviewPayload(
                text=md_text,
                mode="pdf",
                badge=f"{ext_label} {pages}p",
                pdf_path=converted_pdf,
                pdf_pages=pages,
                pdf_meta=meta,
                pdf_text=extracted,
            )
        extracted_md = ""
        badge = ext_label
        if ext == ".pptx":
            extracted_md, slide_count = extract_pptx_markdown(office_path)
            if slide_count > 0:
                badge = f"PPTX {slide_count}s"
        elif ext == ".docx":
            extracted_md = extract_docx_markdown(office_path)
        elif ext == ".xlsx":
            extracted_md = extract_xlsx_markdown(office_path)
        elif ext in (".odp", ".odt", ".ods"):
            extracted_md = extract_odf_markdown(office_path, ext)
        elif ext in (".ppt", ".doc", ".xls"):
            return PreviewPayload(
                text=(
                    f"{fallback_md}\n\n"
                    f"> Legacy `{ext}` format requires LibreOffice (`soffice`) for inline preview. "
                    "Press `d` to download."
                ),
                mode="markdown",
                badge=ext_label,
            )
        if extracted_md:
            return PreviewPayload(
                text=f"# {filename or office_path.name}\n\n{extracted_md}",
                mode="markdown",
                badge=badge,
            )
        return PreviewPayload(
            text=f"{fallback_md}\n\n> Could not extract text from `{filename}`. Press `d` to download.",
            mode="markdown",
            badge=badge,
        )

    if is_archive_filename(filename, mimetype):
        if size is not None and size > ARCHIVE_PREVIEW_MAX_BYTES:
            limit_mb = ARCHIVE_PREVIEW_MAX_BYTES // (1024 * 1024)
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Auto-preview skipped: archive exceeds {limit_mb} MB limit. Press `d` to download.",
                mode="markdown",
            )
        base_lower, _ = _basename_and_ext(filename)
        matched_sfx = next((s for s in _ARCHIVE_SUFFIXES if base_lower.endswith(s)), ".zip")
        try:
            arc_path = temp_cache.get_or_fetch(
                client,
                url,
                cache_key=f"arc:{url}",
                max_bytes=ARCHIVE_PREVIEW_MAX_BYTES,
                suffix=matched_sfx if matched_sfx.count(".") == 1 else ".tar",
                refresh=refresh,
            )
        except E3Error as exc:
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Archive preview unavailable: {exc}",
                mode="markdown",
            )
        arc_md, entry_count = extract_archive_markdown(arc_path, filename)
        if arc_md:
            sfx_label = matched_sfx.lstrip(".").upper()
            return PreviewPayload(
                text=arc_md,
                mode="markdown",
                badge=f"{sfx_label} {entry_count}",
            )
        return PreviewPayload(
            text=f"{fallback_md}\n\n> Unable to read archive contents. Press `d` to download.",
            mode="markdown",
        )

    if is_text_previewable(filename, mimetype):
        if size is not None and size > TEXT_PREVIEW_MAX_BYTES:
            limit_kb = TEXT_PREVIEW_MAX_BYTES // 1024
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Auto-preview skipped: file size exceeds {limit_kb} KB limit. Press `d` to download.",
                mode="markdown",
            )
        _, ext = _basename_and_ext(filename)
        try:
            local_path = temp_cache.get_or_fetch(
                client,
                url,
                cache_key=url,
                max_bytes=TEXT_PREVIEW_MAX_BYTES,
                suffix=ext,
                refresh=refresh,
            )
        except E3Error as exc:
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Text preview unavailable: {exc}",
                mode="markdown",
            )
        try:
            raw = local_path.read_bytes()
        except OSError as exc:
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Text preview unavailable: {exc}",
                mode="markdown",
            )
        decoded, truncated = decode_text_preview(raw)
        if decoded is None:
            return PreviewPayload(
                text=f"{fallback_md}\n\n> Binary file detected; preview unavailable.",
                mode="markdown",
            )
        suffix_badge = " · truncated" if truncated else ""
        if remote_meta.get("has_description") and not is_markdown_filename(filename):
            fenced_lexer = detect_syntax_lexer(filename, code=decoded) or ""
            fenced = f"{fallback_md}\n\n---\n\n```{fenced_lexer}\n{decoded}\n```"
            return PreviewPayload(
                text=fenced,
                mode="markdown",
                badge="truncated" if truncated else "",
            )
        if is_markdown_filename(filename):
            return PreviewPayload(text=decoded, mode="markdown", badge=f"md{suffix_badge}")
        lexer = detect_syntax_lexer(filename, code=decoded)
        if lexer:
            return PreviewPayload(
                text=decoded,
                mode="syntax",
                lexer=lexer,
                badge=f"{lexer}{suffix_badge}",
            )
        return PreviewPayload(text=decoded, mode="plain", badge=f"text{suffix_badge}")

    return PreviewPayload(text=fallback_md, mode="markdown")
