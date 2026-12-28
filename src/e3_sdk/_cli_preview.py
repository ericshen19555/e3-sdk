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
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from e3_sdk._cli_ui import HAS_RICH
from e3_sdk.core.errors import E3Error

if HAS_RICH:
    from rich.syntax import Syntax

TEXT_PREVIEW_MAX_BYTES = 512 * 1024
TEXT_PREVIEW_MAX_CHARS = 120_000
TEXT_PREVIEW_MAX_LINES = 2000
PDF_PREVIEW_MAX_BYTES = 10 * 1024 * 1024
PDF_PREVIEW_MAX_TEXT_PAGES = 20
PDF_SUBPROCESS_TIMEOUT = 5.0
TEMP_CACHE_MAX_BYTES = 64 * 1024 * 1024

KITTY_DELETE_ALL = "\x1b_Ga=d,d=A,q=2\x1b\\"

_MARKDOWN_EXTS: frozenset[str] = frozenset({".md", ".markdown", ".mdown", ".mkd"})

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


@dataclass
class PreviewPayload:
    """Resolved preview content and rendering metadata for a VFS node."""

    text: str
    mode: str  # "markdown" | "syntax" | "plain" | "pdf"
    lexer: str | None = None
    badge: str = ""
    pdf_path: Path | None = None
    pdf_pages: int = 1
    pdf_meta: dict[str, str] = field(default_factory=dict)
    pdf_text: str = ""


@dataclass(frozen=True)
class TerminalCapabilities:
    """Detected terminal graphics capabilities and host PDF utility availability."""

    color_system: str | None
    no_color: bool
    kitty_graphics: bool
    has_pdftoppm: bool
    has_pdftotext: bool
    has_pdfinfo: bool
    has_mutool: bool
    has_chafa: bool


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
    return TerminalCapabilities(
        color_system=color_system,
        no_color=no_color,
        kitty_graphics=kitty_graphics,
        has_pdftoppm=shutil.which("pdftoppm") is not None,
        has_pdftotext=shutil.which("pdftotext") is not None,
        has_pdfinfo=shutil.which("pdfinfo") is not None,
        has_mutool=shutil.which("mutool") is not None,
        has_chafa=shutil.which("chafa") is not None,
    )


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


def _run_pdf_cmd(args: list[str]) -> bytes | None:
    try:
        proc = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=PDF_SUBPROCESS_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout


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
