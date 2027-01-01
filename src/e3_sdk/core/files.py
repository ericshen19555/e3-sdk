# Copyright (c) EM3 Contributors (elvisdragonmao/EM3)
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
#
# Adapted from EM3 commit bca683c05101d1ab11494aab4adf8e5e6ba99d2d:
#   - src/lib/moodle/files.ts
# Modifications:
#   - Removed DOMPurify and browser globals; kept pure stdlib URL/filename/HTML helpers.
#   - Split rewrite_pluginfile_url() and attach_token() for stateless client usage.
#   - Added sanitize_filename(), deduplicate_filename(), media type predicates, and strip_html_tags().
#   - Upgraded linkify_bare_urls() to skip existing HTML tags and anchor elements.

from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from .site import is_same_site, normalize_base_url

_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WINDOWS_NAMES: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)

_VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {"mp4", "m4v", "webm", "mov", "mkv", "avi", "wmv", "flv", "mpeg", "mpg", "ogv", "3gp"}
)
_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {"png", "jpg", "jpeg", "gif", "webp", "svg", "bmp", "ico", "tif", "tiff", "avif", "heic"}
)
_DOCUMENT_EXTENSIONS: frozenset[str] = frozenset(
    {
        "pdf",
        "doc",
        "docx",
        "ppt",
        "pptx",
        "xls",
        "xlsx",
        "odt",
        "ods",
        "odp",
        "rtf",
        "txt",
        "md",
        "csv",
        "epub",
        "tex",
    }
)
_ARCHIVE_EXTENSIONS: frozenset[str] = frozenset(
    {"zip", "tar", "gz", "tgz", "bz2", "xz", "7z", "rar", "zst"}
)

_PLUGINFILE_SEGMENT = "/pluginfile.php/"
_WEBSERVICE_PLUGINFILE_SEGMENT = "/webservice/pluginfile.php/"

_HTML_ANCHOR_OR_TAG_RE = re.compile(r"(<a\b[^>]*>.*?</a>|<[^>]+>)", re.IGNORECASE | re.DOTALL)
_BARE_URL_RE = re.compile(r"(^|[\s（(「])(https?://[^\s<>\"）)」]+)")


def rewrite_pluginfile_url(url: str, base_url: str | None = None) -> str:
    """Rewrite a browser-session ``/pluginfile.php/`` URL to ``/webservice/pluginfile.php/``.

    Preserves subdirectory prefixes (e.g. ``/moodle/pluginfile.php/``) and query strings.
    When ``base_url`` is given, relative URLs are resolved against it and cross-origin
    URLs are returned unchanged.
    """
    if not url:
        return url

    candidate = url
    if base_url is not None:
        normalized = normalize_base_url(base_url)
        candidate = urljoin(f"{normalized}/", url)
        if not is_same_site(candidate, normalized):
            return url

    parsed = urlsplit(candidate)
    path = parsed.path
    if _WEBSERVICE_PLUGINFILE_SEGMENT in path:
        return urlunsplit(parsed)
    idx = path.find(_PLUGINFILE_SEGMENT)
    if idx == -1:
        return urlunsplit(parsed) if base_url is not None and candidate != url else url

    prefix = path[:idx]
    rest = path[idx:]
    rewritten_path = f"{prefix}/webservice{rest}"
    return urlunsplit((parsed.scheme, parsed.netloc, rewritten_path, parsed.query, parsed.fragment))


def to_browser_pluginfile_url(url: str, base_url: str | None = None) -> str:
    """Rewrite a ``/webservice/pluginfile.php/`` URL to cookie-auth ``/pluginfile.php/``.

    Preserves subdirectory prefixes and non-token query parameters, strips
    ``token``/``wstoken`` query parameters so browser URLs never carry API
    credentials, and leaves cross-origin URLs untouched when ``base_url`` is given.
    """
    if not url:
        return url

    if base_url is not None:
        normalized = normalize_base_url(base_url)
        if not is_same_site(url, normalized):
            return url

    parsed = urlsplit(url)
    path = parsed.path
    if _WEBSERVICE_PLUGINFILE_SEGMENT not in path:
        return url

    rewritten_path = path.replace(_WEBSERVICE_PLUGINFILE_SEGMENT, _PLUGINFILE_SEGMENT, 1)
    params = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in ("token", "wstoken")
    ]
    return urlunsplit((parsed.scheme, parsed.netloc, rewritten_path, urlencode(params), parsed.fragment))


def attach_token(url: str, token: str, base_url: str | None = None) -> str:
    """Rewrite ``/pluginfile.php/`` URLs and attach a single ``token=`` query parameter.

    Preserves existing query parameters (such as ``forcedownload=1``) and avoids
    duplicating ``token=`` if one is already present.
    """
    rewritten = rewrite_pluginfile_url(url, base_url=base_url)
    if not rewritten or not token:
        return rewritten

    if base_url is not None and not is_same_site(rewritten, base_url):
        return rewritten

    parsed = urlsplit(rewritten)
    if _WEBSERVICE_PLUGINFILE_SEGMENT not in parsed.path:
        return rewritten

    params = parse_qsl(parsed.query, keep_blank_values=True)
    updated: list[tuple[str, str]] = []
    replaced = False
    for key, value in params:
        if key == "token":
            if not replaced:
                updated.append(("token", token))
                replaced = True
        else:
            updated.append((key, value))
    if not replaced:
        updated.append(("token", token))

    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urlencode(updated), parsed.fragment)
    )


def _truncate_utf8(text: str, max_bytes: int) -> str:
    return text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def sanitize_filename(name: str, replacement: str = "_", *, max_bytes: int = 200) -> str:
    """Sanitize a filename so it is safe on Windows, macOS, and Linux filesystems."""
    cleaned = _INVALID_FILENAME_CHARS_RE.sub(replacement, name)
    cleaned = cleaned.strip().rstrip(". ")
    if not cleaned or cleaned in {".", ".."}:
        return replacement or "_"

    stem = cleaned.split(".", 1)[0].lower()
    if stem in _RESERVED_WINDOWS_NAMES:
        cleaned = f"{replacement}{cleaned}"

    if max_bytes > 0 and len(cleaned.encode("utf-8")) > max_bytes:
        dot = cleaned.rfind(".")
        ext = cleaned[dot:] if dot > 0 else ""
        if ext and (" " not in ext) and len(ext.encode("utf-8")) <= 20:
            name_stem = cleaned[:dot]
        else:
            name_stem, ext = cleaned, ""
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:8]
        suffix = f"_{digest}{ext}"
        if len(suffix.encode("utf-8")) >= max_bytes:
            cleaned = _truncate_utf8(cleaned, max_bytes).rstrip(". ") or (replacement or "_")
        else:
            budget = max_bytes - len(suffix.encode("utf-8"))
            short_stem = _truncate_utf8(name_stem, budget).rstrip(". ")
            cleaned = f"{short_stem}{suffix}" if short_stem else f"{digest}{ext}"
        stem_after = cleaned.split(".", 1)[0].lower()
        if stem_after in _RESERVED_WINDOWS_NAMES:
            cleaned = f"{replacement}{cleaned}"
    return cleaned


def deduplicate_filename(name: str, used: set[str]) -> str:
    """Return a filename that does not collide case-insensitively with ``used``.

    Appends `` (1)``, `` (2)``, ... before the extension on collision and records
    the chosen lowercased name in ``used``.
    """
    lowered_used = {entry.casefold() for entry in used}
    if name.casefold() not in lowered_used:
        used.add(name.casefold())
        return name

    dot = name.rfind(".")
    if dot > 0:
        stem, ext = name[:dot], name[dot:]
    else:
        stem, ext = name, ""

    counter = 1
    while True:
        candidate = f"{stem} ({counter}){ext}"
        key = candidate.casefold()
        if key not in lowered_used:
            used.add(key)
            return candidate
        counter += 1


def guess_extension(filename: str) -> str:
    """Return the lowercased file extension without a leading dot, or ``""``.

    Moodle's reported ``mimetype`` is unreliable (e.g. ``.f3d`` as ``application/zip``,
    ``.py`` as ``document/unknown``), so type detection relies on the extension.
    """
    base = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    dot = base.rfind(".")
    return base[dot + 1 :].lower() if dot > 0 else ""


def is_video_filename(filename: str) -> bool:
    """Return True if ``filename`` has a known video extension."""
    return guess_extension(filename) in _VIDEO_EXTENSIONS


def is_image_filename(filename: str) -> bool:
    """Return True if ``filename`` has a known image extension."""
    return guess_extension(filename) in _IMAGE_EXTENSIONS


def is_document_filename(filename: str) -> bool:
    """Return True if ``filename`` has a known document extension."""
    return guess_extension(filename) in _DOCUMENT_EXTENSIONS


def is_archive_filename(filename: str) -> bool:
    """Return True if ``filename`` has a known archive extension."""
    return guess_extension(filename) in _ARCHIVE_EXTENSIONS


def linkify_bare_urls(html_text: str) -> str:
    """Wrap bare HTTP(S) URLs in ``<a>`` tags without touching existing tags or links."""
    if not html_text:
        return html_text

    parts = _HTML_ANCHOR_OR_TAG_RE.split(html_text)
    out: list[str] = []
    for index, part in enumerate(parts):
        if index % 2 == 1:
            # Existing <a>...</a> element or HTML tag: leave untouched.
            out.append(part)
        else:
            out.append(_BARE_URL_RE.sub(r'\1<a href="\2">\2</a>', part))
    return "".join(out)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in {"script", "style"}:
            self._skip_depth += 1
        elif lower in {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower in {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._chunks.append(data)

    def get_text(self) -> str:
        return re.sub(r"\s+", " ", "".join(self._chunks)).strip()


def strip_html_tags(text: str) -> str:
    """Strip HTML tags and normalize whitespace into plain text."""
    if not text:
        return ""
    parser = _TextExtractor()
    parser.feed(text)
    parser.close()
    return parser.get_text()
