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
#   - src/lib/moodle/site.ts
# Modifications:
#   - Ported URL normalization and path joining to Python stdlib urllib.parse.
#   - Explicitly rejects query strings, fragments, and embedded credentials with InvalidSiteError.
#   - Added is_same_site() and extract_origin() helpers.

from __future__ import annotations

import posixpath
import re
from urllib.parse import urlsplit, urlunsplit

from .errors import InvalidSiteError

_SCHEME_RE = re.compile(r"^[a-z][a-z\d+.-]*://", re.IGNORECASE)
_MOODLE_SUFFIX_RE = re.compile(
    r"/(?:login/(?:index|token)\.php|my(?:/index\.php)?|index\.php)/?$",
    re.IGNORECASE,
)


def normalize_base_url(raw: str) -> str:
    """Normalize a Moodle root URL for API requests.

    Enforces HTTPS, rejects query strings, fragments, and embedded credentials,
    preserves subdirectory prefixes (e.g. ``/moodle``), strips known Moodle entry
    page suffixes (e.g. ``/login/index.php``), and removes trailing slashes.
    """
    value = raw.strip()
    if not value:
        raise InvalidSiteError("Moodle site URL is required.")

    candidate = value if _SCHEME_RE.match(value) else f"https://{value}"
    try:
        parsed = urlsplit(candidate)
        _ = parsed.port  # Validates port integer range if present.
    except ValueError as exc:
        raise InvalidSiteError(f"Invalid Moodle site URL: {raw!r}") from exc

    scheme = parsed.scheme.lower()
    if scheme != "https":
        raise InvalidSiteError(f"Moodle site URL must use HTTPS: {raw!r}")
    if not parsed.hostname:
        raise InvalidSiteError(f"Moodle site URL is missing a hostname: {raw!r}")
    if parsed.username or parsed.password:
        raise InvalidSiteError("Moodle site URL must not contain embedded credentials.")
    if parsed.query:
        raise InvalidSiteError("Moodle site URL must not contain a query string.")
    if parsed.fragment:
        raise InvalidSiteError("Moodle site URL must not contain a fragment.")

    path = _MOODLE_SUFFIX_RE.sub("", parsed.path).rstrip("/")
    netloc = parsed.netloc.lower()
    if ":" in parsed.hostname and not netloc.startswith("["):
        netloc = f"[{parsed.hostname.lower()}]"
        if parsed.port is not None:
            netloc = f"{netloc}:{parsed.port}"
    elif parsed.port == 443:
        host = f"[{parsed.hostname.lower()}]" if ":" in parsed.hostname else parsed.hostname.lower()
        netloc = host

    return urlunsplit((scheme, netloc, path, "", ""))


def join_site_url(base_url: str, path: str) -> str:
    """Join a relative endpoint path onto a normalized Moodle base URL."""
    normalized = normalize_base_url(base_url)
    cleaned_path = path.lstrip("/")
    if not cleaned_path:
        return normalized
    return f"{normalized}/{cleaned_path}"


def extract_origin(base_url: str) -> str:
    """Return ``scheme://host[:port]`` without any subdirectory path."""
    normalized = normalize_base_url(base_url)
    parsed = urlsplit(normalized)
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def is_same_site(url: str, base_url: str) -> bool:
    """Return True if ``url`` shares the same origin and base path prefix as ``base_url``."""
    normalized = normalize_base_url(base_url)
    base_parsed = urlsplit(normalized)
    try:
        target = urlsplit(url.strip())
        target_port = target.port
    except ValueError:
        return False

    base_path = base_parsed.path.rstrip("/")

    if not target.scheme and not target.netloc:
        if not base_path or not target.path.startswith("/"):
            # Relative URL resolves against base_url.
            return True
    else:
        if target.scheme.lower() != base_parsed.scheme:
            return False
        target_netloc = target.netloc.lower()
        if target_port == 443 and target.hostname:
            host = f"[{target.hostname.lower()}]" if ":" in target.hostname else target.hostname.lower()
            target_netloc = host
        if target_netloc != base_parsed.netloc:
            return False
        if not base_path:
            return True

    target_path = posixpath.normpath(target.path)
    return target_path == base_path or target_path.startswith(f"{base_path}/")
