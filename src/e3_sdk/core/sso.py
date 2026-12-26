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
#   - src/lib/moodle/sso.ts
# Modifications:
#   - Replaced browser localStorage/protocol-handler flow with stateless Python helpers.
#   - Used stdlib hashlib.md5 and hmac.compare_digest instead of custom JS MD5.
#   - Added optional lazy browser_cookie3 loader and local HTTP callback server helper.

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import unquote, urlencode, urlsplit

from .errors import AuthError
from .site import join_site_url, normalize_base_url

_TOKEN_PARAM_RE = re.compile(r"(?:^|[?&:/])token=([^&#\s]+)")
_ALLOWED_BROWSERS: frozenset[str] = frozenset(
    {"chrome", "chromium", "firefox", "edge", "brave", "safari", "opera", "vivaldi"}
)


def generate_passport() -> str:
    """Generate a random 32-character hex passport for Moodle mobile SSO."""
    return secrets.token_hex(16)


def build_sso_launch_url(
    base_url: str,
    passport: str,
    service: str = "moodle_mobile_app",
    urlscheme: str = "moodlemobile",
    *,
    oauthsso: int | None = None,
    confirmed: bool = True,
) -> str:
    """Build the Moodle ``admin/tool/mobile/launch.php`` URL for browser SSO."""
    params: dict[str, str] = {
        "service": service,
        "passport": passport,
        "urlscheme": urlscheme,
    }
    if oauthsso is not None:
        params["oauthsso"] = str(oauthsso)
    if confirmed:
        params["confirmed"] = "1"
    return f"{join_site_url(base_url, 'admin/tool/mobile/launch.php')}?{urlencode(params)}"


def _decode_b64_payload(encoded: str) -> str:
    cleaned = encoded.replace(" ", "+").replace("-", "+").replace("_", "/")
    padding = (-len(cleaned)) % 4
    if padding:
        cleaned += "=" * padding
    try:
        raw = base64.b64decode(cleaned.encode("ascii"), validate=True)
        return raw.decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise AuthError("Invalid SSO callback token encoding.", errorcode="ssobadlink") from exc


def parse_sso_callback(callback_url: str, base_url: str, passport: str) -> dict[str, str]:
    """Parse and verify a Moodle SSO callback URL against ``base_url`` and ``passport``.

    Accepts either a full ``<scheme>://token=<base64>`` URL, an HTTP callback URL with
    ``?token=...``, or the raw base64 payload. Verifies that the first ``:::`` segment
    matches ``md5(normalized_base_url + passport)`` and raises ``AuthError`` on failure.
    """
    normalized = normalize_base_url(base_url)
    text = callback_url.strip()
    if not text:
        raise AuthError("Empty SSO callback URL.", errorcode="ssobadlink")

    decoded_text = unquote(text)
    match = _TOKEN_PARAM_RE.search(decoded_text)
    encoded = match.group(1) if match else decoded_text

    payload = _decode_b64_payload(encoded)
    parts = payload.split(":::")
    if len(parts) < 2 or not parts[1]:
        raise AuthError("Malformed SSO callback payload.", errorcode="ssobadlink")

    expected_sig = hashlib.md5(f"{normalized}{passport}".encode("utf-8")).hexdigest()
    actual_sig = parts[0].strip().lower()
    if not hmac.compare_digest(actual_sig, expected_sig):
        raise AuthError("SSO callback passport signature mismatch.", errorcode="ssowronglaunch")

    result: dict[str, str] = {
        "token": parts[1],
        "passport_hash": actual_sig,
    }
    if len(parts) >= 3 and parts[2]:
        result["privatetoken"] = parts[2]
    return result


def load_session_cookies(base_url: str, browser: str | None = None) -> dict[str, str]:
    """Load Moodle session cookies from a local browser via optional ``browser-cookie3``.

    Raises ``ImportError`` with installation instructions if ``browser-cookie3`` is not installed.
    """
    try:
        import browser_cookie3  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "browser-cookie3 is required to load session cookies. "
            "Install it with: uv sync --extra cookies"
        ) from exc

    normalized = normalize_base_url(base_url)
    hostname = urlsplit(normalized).hostname or ""

    if browser is None:
        loader = browser_cookie3.load
    else:
        browser_key = browser.strip().lower()
        if browser_key not in _ALLOWED_BROWSERS:
            raise ValueError(
                f"Unsupported browser {browser!r}. Choose one of: {', '.join(sorted(_ALLOWED_BROWSERS))}"
            )
        loader = getattr(browser_cookie3, browser_key)

    jar = loader(domain_name=hostname)
    return {cookie.name: cookie.value for cookie in jar if cookie.value is not None}


class SsoCallbackServer:
    """Temporary loopback HTTP server that captures a single Moodle SSO callback request."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._started = False
        self._closed = False
        self._captured_path: str | None = None
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/favicon.ico") or not _TOKEN_PARAM_RE.search(unquote(self.path)):
                    self.send_response(204)
                    self.end_headers()
                    return
                with parent._lock:
                    if parent._event.is_set():
                        already_captured = True
                    else:
                        parent._captured_path = self.path
                        parent._event.set()
                        already_captured = False
                if already_captured:
                    self.send_response(204)
                    self.end_headers()
                    return
                body = b"<!doctype html><meta charset='utf-8'><title>e3-sdk SSO</title><p>SSO callback received. You may close this tab.</p>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        self._server = HTTPServer((host, port), _Handler)
        self.host: str = str(self._server.server_address[0])
        self.port: int = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        """Loopback base URL where the server is listening."""
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        """Start serving in a background daemon thread."""
        with self._lock:
            if self._closed or self._started:
                return
            self._thread.start()
            self._started = True

    def wait(self, timeout: float = 180.0) -> str:
        """Block until a callback request arrives and return its full local URL."""
        self.start()
        if not self._event.wait(timeout=timeout):
            raise TimeoutError(f"Timed out waiting for SSO callback after {timeout}s.")
        return f"{self.url}{self._captured_path or '/'}"

    def close(self) -> None:
        """Shut down and close the underlying socket."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            was_started = self._started
        if was_started:
            self._server.shutdown()
        self._server.server_close()
        if was_started and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def __enter__(self) -> SsoCallbackServer:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def listen_for_sso_callback(
    host: str = "127.0.0.1",
    port: int = 0,
    timeout: float = 180.0,
) -> tuple[str, int]:
    """Listen on a temporary loopback HTTP socket until one SSO callback arrives.

    Returns ``(callback_url, bound_port)``. For interactive flows that need the bound
    port before opening the browser, prefer :class:`SsoCallbackServer`.
    """
    with SsoCallbackServer(host=host, port=port) as server:
        callback_url = server.wait(timeout=timeout)
        return callback_url, server.port
