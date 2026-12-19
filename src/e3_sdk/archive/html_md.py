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

"""Clean Moodle HTML, linkify bare URLs, rewrite asset paths, and convert to Markdown."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from bs4 import BeautifulSoup, NavigableString, Tag

from e3_sdk.core.files import rewrite_pluginfile_url

_URL_RE = re.compile(r"https?://[^\s<>\"'）)】\]]+")
_TRAILING_PUNCT_RE = re.compile(r"[.,;:!?)]+$")
_SKIP_LINKIFY_PARENTS = frozenset({"a", "code", "pre", "script", "style"})
_DROP_TAGS = frozenset({"script", "style", "noscript"})
_PLUGINFILE_MARKER_RE = re.compile(r"/(?:webservice/)?pluginfile\.php/", re.IGNORECASE)

AssetRewriter = Callable[[str], str | None]


def is_pluginfile_url(url: str) -> bool:
    """Return True if *url* points at a Moodle pluginfile endpoint."""
    return bool(_PLUGINFILE_MARKER_RE.search(url))


def _linkify_text_nodes(soup: BeautifulSoup) -> None:
    """Wrap bare HTTP(S) URLs in ``<a>`` tags without touching code or existing links."""
    for node in list(soup.find_all(string=True)):
        if not isinstance(node, NavigableString):
            continue
        parent = node.parent
        if isinstance(parent, Tag) and any(
            p.name in _SKIP_LINKIFY_PARENTS for p in (parent, *parent.parents) if isinstance(p, Tag)
        ):
            continue
        text = str(node)
        if "http://" not in text and "https://" not in text:
            continue
        matches = list(_URL_RE.finditer(text))
        if not matches:
            continue
        parts: list[Any] = []
        cursor = 0
        for match in matches:
            start, end = match.span()
            raw_url = match.group(0)
            trimmed = _TRAILING_PUNCT_RE.sub("", raw_url)
            suffix = raw_url[len(trimmed) :]
            if start > cursor:
                parts.append(text[cursor:start])
            anchor = soup.new_tag("a", href=trimmed)
            anchor.string = trimmed
            parts.append(anchor)
            if suffix:
                parts.append(suffix)
            cursor = end
        if cursor < len(text):
            parts.append(text[cursor:])
        for part in parts:
            node.insert_before(part)
        node.extract()


def clean_html(
    html_text: str,
    *,
    base_url: str | None = None,
    asset_rewriter: AssetRewriter | None = None,
    linkify: bool = True,
) -> BeautifulSoup:
    """Parse and sanitize Moodle HTML into a clean BeautifulSoup tree.

    - Removes ``<script>``, ``<style>``, and ``<noscript>`` tags.
    - Strips presentational attributes (``style``, ``class``, ``id``, ``data-*``).
    - Rewrites pluginfile URLs via *asset_rewriter* (or normalizes them to
      ``/webservice/pluginfile.php`` when *base_url* is provided).
    - Optionally wraps bare HTTP(S) URLs in ``<a>`` tags.
    """
    soup = BeautifulSoup(html_text or "", "html.parser")

    for tag in soup.find_all(_DROP_TAGS):
        tag.decompose()

    for tag in soup.find_all(True):
        for attr in ("style", "class", "id", "bgcolor", "color", "face", "size", "align"):
            tag.attrs.pop(attr, None)
        for attr in list(tag.attrs):
            if attr.startswith("data-"):
                tag.attrs.pop(attr, None)

        if tag.name == "a" and tag.get("href"):
            href = str(tag["href"]).strip()
            rewritten = _rewrite_url(href, base_url=base_url, asset_rewriter=asset_rewriter)
            if rewritten:
                tag["href"] = rewritten
        elif tag.name == "img" and tag.get("src"):
            src = str(tag["src"]).strip()
            rewritten = _rewrite_url(src, base_url=base_url, asset_rewriter=asset_rewriter)
            if rewritten:
                tag["src"] = rewritten

    if linkify:
        _linkify_text_nodes(soup)

    return soup


def _rewrite_url(
    url: str,
    *,
    base_url: str | None = None,
    asset_rewriter: AssetRewriter | None = None,
) -> str:
    if is_pluginfile_url(url):
        if asset_rewriter is not None:
            mapped = asset_rewriter(url)
            if mapped is not None:
                return mapped
        return rewrite_pluginfile_url(url, base_url=base_url)
    return url


def _render_table(table: Tag) -> str:
    rows: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            continue
        row = [
            re.sub(r"\s+", " ", _render_inline(cell)).strip().replace("|", "\\|")
            for cell in cells
        ]
        rows.append(row)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    padded = [r + [""] * (width - len(r)) for r in rows]
    header = "| " + " | ".join(padded[0]) + " |"
    separator = "| " + " | ".join("---" for _ in range(width)) + " |"
    body = ["| " + " | ".join(r) + " |" for r in padded[1:]]
    return "\n".join([header, separator, *body])


def _render_list(list_tag: Tag, indent: int = 0) -> str:
    ordered = list_tag.name == "ol"
    lines: list[str] = []
    prefix_space = "  " * indent
    index = 1
    for child in list_tag.children:
        if not isinstance(child, Tag) or child.name != "li":
            continue
        bullet = f"{index}." if ordered else "-"
        index += 1
        inline_parts: list[str] = []
        nested_parts: list[str] = []
        for li_child in child.children:
            if isinstance(li_child, Tag) and li_child.name in ("ul", "ol"):
                nested_parts.append(_render_list(li_child, indent + 1))
            else:
                inline_parts.append(_render_node(li_child, inside_list=True))
        text = re.sub(r"[ \t]+", " ", "".join(inline_parts)).strip()
        lines.append(f"{prefix_space}{bullet} {text}" if text else f"{prefix_space}{bullet}")
        lines.extend(nested_parts)
    return "\n".join(lines)


def _render_inline(tag: Tag) -> str:
    return "".join(_render_node(child) for child in tag.children)


def _render_node(node: Any, *, inside_list: bool = False) -> str:
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag):
        return ""

    name = node.name.lower()
    if name in _DROP_TAGS:
        return ""
    if name == "br":
        return "\n"
    if name == "hr":
        return "\n\n---\n\n"
    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        level = int(name[1])
        text = _render_inline(node).strip()
        return f"\n\n{'#' * level} {text}\n\n" if text else ""
    if name == "p":
        text = _render_inline(node).strip()
        if not text:
            return ""
        return text if inside_list else f"\n\n{text}\n\n"
    if name == "blockquote":
        text = _render_inline(node).strip()
        if not text:
            return ""
        quoted = "\n".join(f"> {line}" if line else ">" for line in text.splitlines())
        return f"\n\n{quoted}\n\n"
    if name == "pre":
        code = node.find("code")
        content = code.get_text() if isinstance(code, Tag) else node.get_text()
        content = content.rstrip("\n")
        return f"\n\n```\n{content}\n```\n\n"
    if name == "code":
        content = node.get_text()
        if "\n" in content:
            return f"\n\n```\n{content.rstrip()}\n```\n\n"
        return f"`{content}`"
    if name in ("strong", "b"):
        text = _render_inline(node).strip()
        return f"**{text}**" if text else ""
    if name in ("em", "i"):
        text = _render_inline(node).strip()
        return f"*{text}*" if text else ""
    if name in ("del", "s", "strike"):
        text = _render_inline(node).strip()
        return f"~~{text}~~" if text else ""
    if name == "a":
        href = str(node.get("href") or "").strip()
        label = _render_inline(node).strip() or href
        if not href:
            return label
        if label == href:
            return f"<{href}>"
        return f"[{label}]({href})"
    if name == "img":
        src = str(node.get("src") or "").strip()
        alt = str(node.get("alt") or "image").strip()
        return f"![{alt}]({src})" if src else ""
    if name in ("ul", "ol"):
        rendered = _render_list(node)
        return f"\n\n{rendered}\n\n" if rendered else ""
    if name == "table":
        rendered = _render_table(node)
        return f"\n\n{rendered}\n\n" if rendered else ""
    if name == "div":
        inner = _render_inline(node).strip()
        if not inner:
            return ""
        return inner if inside_list else f"\n{inner}\n"
    return _render_inline(node)


def extract_pluginfile_urls(html_text: str) -> list[str]:
    """Return unique pluginfile URLs referenced by ``<a>`` or ``<img>`` tags."""
    if not html_text:
        return []
    soup = BeautifulSoup(html_text, "html.parser")
    found: list[str] = []
    seen: set[str] = set()
    for tag in soup.find_all(["a", "img"]):
        raw = tag.get("href") if tag.name == "a" else tag.get("src")
        if not raw:
            continue
        url = str(raw).strip()
        if is_pluginfile_url(url) and url not in seen:
            seen.add(url)
            found.append(url)
    return found


def html_to_markdown(
    html_text: str,
    *,
    base_url: str | None = None,
    asset_rewriter: AssetRewriter | None = None,
    linkify: bool = True,
) -> str:
    """Convert Moodle HTML into clean, readable Markdown."""
    if not html_text or not html_text.strip():
        return ""
    soup = clean_html(
        html_text,
        base_url=base_url,
        asset_rewriter=asset_rewriter,
        linkify=linkify,
    )
    raw = "".join(_render_node(child) for child in soup.children)
    # Normalize trailing spaces and collapse excessive blank lines.
    lines = [line.rstrip() for line in raw.replace("\r\n", "\n").replace("\r", "\n").splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
