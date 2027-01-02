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
#   - src/lib/moodle/client.ts
#   - worker/moodle.ts
# Modifications:
#   - Eliminated all global mutable baseUrl/token state in favor of stateless MoodleClient instances.
#   - Enforced read-only guards on call(), call_many(), and call_many_safe().
#   - Omitted uploadToDraft() (e3-sdk is strictly read-only).
#   - Added streaming downloads with atomic .part replacement and HTTP 200 JSON error sniffing.

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from .errors import AuthError, DownloadCancelledError, MoodleError, ReadOnlyViolationError, is_moodle_error_payload
from .files import attach_token, rewrite_pluginfile_url
from .guard import assert_read_only
from .params import urlencode_moodle_params
from .site import is_same_site, join_site_url, normalize_base_url

_BATCH_WSFUNCTION = "tool_mobile_call_external_functions"
_PLUGINFILE_MARKER = "/webservice/pluginfile.php/"
_JSON_SNIFF_LIMIT = 65536
_TOKEN_QUERY_RE = re.compile(r"([?&](?:ws|private)?token=)[^&\s'\"<>]+", re.IGNORECASE)
_AUTOLOGIN_WSFUNCTION = "tool_mobile_get_autologin_key"
_AUTOLOGIN_PATH = "admin/tool/mobile/autologin.php"
_MOODLE_APP_USER_AGENT = "Mozilla/5.0 MoodleMobile"


def _redact_token(
    text: str,
    token: str | None = None,
    private_token: str | None = None,
) -> str:
    redacted = _TOKEN_QUERY_RE.sub(r"\1***", text)
    if token:
        redacted = redacted.replace(token, "***")
    if private_token:
        redacted = redacted.replace(private_token, "***")
    return redacted


def _parse_batch_exception(raw_exc: Any) -> MoodleError:
    if isinstance(raw_exc, dict):
        if is_moodle_error_payload(raw_exc):
            return MoodleError.from_payload(raw_exc)
        return MoodleError(str(raw_exc.get("message") or raw_exc), errorcode="batch_error", raw=raw_exc)
    if isinstance(raw_exc, str):
        stripped = raw_exc.strip()
        if stripped.startswith("{"):
            try:
                decoded = json.loads(stripped)
            except json.JSONDecodeError:
                decoded = None
            if isinstance(decoded, dict):
                if is_moodle_error_payload(decoded):
                    return MoodleError.from_payload(decoded)
                return MoodleError(
                    str(decoded.get("message") or stripped),
                    errorcode=str(decoded.get("errorcode") or "batch_error"),
                    raw=decoded,
                )
        return MoodleError(stripped or "Batch web service error", errorcode="batch_error")
    return MoodleError("Batch web service error", errorcode="batch_error")


def _decode_batch_item(item: Any) -> Any:
    if not isinstance(item, dict):
        raise MoodleError("Malformed batch response item from Moodle.", errorcode="notmoodle")
    if item.get("error"):
        raise _parse_batch_exception(item.get("exception"))
    raw_data = item.get("data")
    if isinstance(raw_data, str):
        if not raw_data:
            return None
        try:
            decoded = json.loads(raw_data)
        except json.JSONDecodeError as exc:
            raise MoodleError(f"Invalid JSON in batch item: {exc}", errorcode="notmoodle") from exc
    else:
        decoded = raw_data
    if is_moodle_error_payload(decoded):
        raise MoodleError.from_payload(decoded)
    return decoded


def _maybe_raise_json_error(payload_bytes: bytes) -> None:
    stripped = payload_bytes.lstrip()
    if not stripped.startswith(b"{"):
        return
    try:
        decoded = json.loads(stripped.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return
    if is_moodle_error_payload(decoded):
        raise MoodleError.from_payload(decoded)


class MoodleClient:
    """Stateless, read-only-by-default client for Moodle's mobile REST API."""

    SUPPORTS_PROGRESS = True
    SUPPORTS_CANCEL = True

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        *,
        private_token: str | None = None,
        timeout: float = 60.0,
        session: requests.Session | None = None,
        read_only: bool = True,
        user_agent: str | None = None,
    ) -> None:
        self.base_url: str = normalize_base_url(base_url)
        self.token: str | None = token
        self.private_token: str | None = private_token
        self.timeout: float = timeout
        self.read_only: bool = read_only
        self.user_agent: str | None = user_agent
        self._owns_session: bool = session is None
        self._session: requests.Session = session if session is not None else requests.Session()
        self._session_lock = threading.Lock()
        self._thread_local = threading.local()
        self._init_thread_id: int = threading.get_ident()
        self._owned_sessions: list[requests.Session] = [self._session] if self._owns_session else []

    def _get_session(self) -> requests.Session:
        if not self._owns_session or threading.get_ident() == self._init_thread_id:
            return self._session
        local = self._thread_local
        session: requests.Session | None = getattr(local, "session", None)
        if session is not None:
            return session
        with self._session_lock:
            # Re-read self._thread_local in case close() replaced it while waiting.
            local = self._thread_local
            session = getattr(local, "session", None)
            if session is not None:
                return session
            session = requests.Session()
            session.headers.clear()
            session.headers.update(self._session.headers)
            session.cookies.update(self._session.cookies)
            local.session = session
            self._owned_sessions.append(session)
            return session

    def _headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.user_agent:
            headers["User-Agent"] = self.user_agent
        if extra:
            headers.update(extra)
        return headers

    @classmethod
    def login(
        cls,
        base_url: str,
        username: str,
        password: str,
        *,
        service: str = "moodle_mobile_app",
        timeout: float = 60.0,
        session: requests.Session | None = None,
        read_only: bool = True,
        user_agent: str | None = None,
    ) -> MoodleClient:
        """Authenticate against ``/login/token.php`` and return a token-bearing client."""
        normalized = normalize_base_url(base_url)
        owns_session = session is None
        sess = session if session is not None else requests.Session()
        headers: dict[str, str] = {"Content-Type": "application/x-www-form-urlencoded"}
        if user_agent:
            headers["User-Agent"] = user_agent

        endpoint = join_site_url(normalized, "login/token.php")
        try:
            response = sess.post(
                endpoint,
                data={"username": username, "password": password, "service": service},
                headers=headers,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            if owns_session:
                sess.close()
            raise MoodleError(f"Network error contacting Moodle login endpoint: {exc}", errorcode="network") from exc

        if not response.ok:
            if owns_session:
                sess.close()
            raise MoodleError(f"HTTP {response.status_code} during login", errorcode="http")

        try:
            data = response.json()
        except ValueError as exc:
            if owns_session:
                sess.close()
            raise MoodleError("Login endpoint did not return valid JSON.", errorcode="notmoodle") from exc

        if not isinstance(data, dict):
            if owns_session:
                sess.close()
            raise MoodleError("Unexpected login response format.", errorcode="notmoodle")

        if is_moodle_error_payload(data) or "error" in data:
            if owns_session:
                sess.close()
            err_code = str(data.get("errorcode") or "invalidlogin")
            err_msg = str(data.get("message") or data.get("error") or err_code)
            raise AuthError(err_msg, errorcode=err_code, raw=data)

        token = data.get("token")
        if not isinstance(token, str) or not token:
            if owns_session:
                sess.close()
            raise AuthError("Login response did not contain a token.", errorcode="missingtoken", raw=data)

        raw_pt = data.get("privatetoken")
        private_token = raw_pt if isinstance(raw_pt, str) and raw_pt else None

        client = cls(
            normalized,
            token=token,
            private_token=private_token,
            timeout=timeout,
            session=sess,
            read_only=read_only,
            user_agent=user_agent,
        )
        if owns_session:
            client._owns_session = True
            with client._session_lock:
                client._owned_sessions.append(sess)
        return client

    def with_token(
        self,
        token: str,
        *,
        private_token: str | None = None,
    ) -> MoodleClient:
        """Return a new client sharing this configuration and session with a different token."""
        return MoodleClient(
            self.base_url,
            token=token,
            private_token=private_token,
            timeout=self.timeout,
            session=self._session,
            read_only=self.read_only,
            user_agent=self.user_agent,
        )

    def _call_unchecked(
        self,
        wsfunction: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> Any:
        if not self.token:
            raise AuthError("Not authenticated: missing Moodle token.", errorcode="notloggedin")

        payload: dict[str, Any] = dict(params) if params else {}
        payload["wstoken"] = self.token
        payload["wsfunction"] = wsfunction
        payload["moodlewsrestformat"] = "json"
        body = urlencode_moodle_params(payload)
        req_timeout = self.timeout if timeout is None else timeout
        req_headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if extra_headers:
            req_headers.update(extra_headers)

        endpoint = f"{join_site_url(self.base_url, 'webservice/rest/server.php')}?wsfunction={wsfunction}"
        try:
            response = self._get_session().post(
                endpoint,
                data=body,
                headers=self._headers(req_headers),
                timeout=req_timeout,
            )
        except requests.RequestException as exc:
            raise MoodleError(
                f"Network error calling {wsfunction}: "
                f"{_redact_token(str(exc), self.token, self.private_token)}",
                errorcode="network",
            ) from exc

        if not response.ok:
            raise MoodleError(f"HTTP {response.status_code} calling {wsfunction}", errorcode="http")

        try:
            data = response.json()
        except ValueError as exc:
            raise MoodleError(f"Invalid JSON response calling {wsfunction}", errorcode="notmoodle") from exc

        if is_moodle_error_payload(data):
            raise MoodleError.from_payload(data)
        return data

    def call(self, wsfunction: str, params: Mapping[str, Any] | None = None) -> Any:
        """Invoke a Moodle REST web service function."""
        if self.read_only:
            assert_read_only(wsfunction)
        return self._call_unchecked(wsfunction, params)

    def _validate_batch_requests(
        self, requests_list: Sequence[tuple[str, Mapping[str, Any] | None]]
    ) -> list[dict[str, Any]]:
        packed: list[dict[str, Any]] = []
        for wsfunction, args in requests_list:
            if wsfunction.strip() == _BATCH_WSFUNCTION:
                raise ReadOnlyViolationError(
                    f"Nested {_BATCH_WSFUNCTION!r} calls are not allowed in batch requests."
                )
            if self.read_only:
                assert_read_only(wsfunction)
            packed.append(
                {
                    "function": wsfunction,
                    "arguments": json.dumps(dict(args) if args else {}, ensure_ascii=False),
                    "settingfilter": 1,
                    "settingfileurl": 1,
                }
            )
        return packed

    def _execute_batch(
        self, requests_list: Sequence[tuple[str, Mapping[str, Any] | None]]
    ) -> list[Any]:
        packed = self._validate_batch_requests(requests_list)
        result = self._call_unchecked(_BATCH_WSFUNCTION, {"requests": packed})
        if not isinstance(result, dict) or not isinstance(result.get("responses"), list):
            raise MoodleError("Malformed batch response from Moodle.", errorcode="notmoodle")
        return result["responses"]

    def call_many(
        self, requests_list: Sequence[tuple[str, Mapping[str, Any] | None]]
    ) -> list[Any]:
        """Run multiple WS calls in one HTTP request; raises on the first item error."""
        if not requests_list:
            return []
        responses = self._execute_batch(requests_list)
        if len(responses) != len(requests_list):
            raise MoodleError(
                f"Batch response length mismatch: expected {len(requests_list)}, got {len(responses)}.",
                errorcode="notmoodle",
            )
        return [_decode_batch_item(item) for item in responses]

    def call_many_safe(
        self, requests_list: Sequence[tuple[str, Mapping[str, Any] | None]]
    ) -> list[dict[str, Any]]:
        """Run multiple WS calls in one HTTP request without aborting on per-item errors.

        Each returned element is either ``{"ok": True, "data": ...}`` or
        ``{"ok": False, "error": MoodleError}``.
        """
        if not requests_list:
            return []
        responses = self._execute_batch(requests_list)
        expected = len(requests_list)
        if len(responses) > expected:
            raise MoodleError(
                f"Batch response length mismatch: expected {expected}, got {len(responses)}.",
                errorcode="notmoodle",
            )
        output: list[dict[str, Any]] = []
        for idx in range(expected):
            if idx >= len(responses):
                output.append(
                    {
                        "ok": False,
                        "error": MoodleError(
                            f"Missing batch response item at index {idx} (expected {expected}, got {len(responses)}).",
                            errorcode="notmoodle",
                        ),
                    }
                )
                continue
            try:
                decoded = _decode_batch_item(responses[idx])
            except MoodleError as exc:
                output.append({"ok": False, "error": exc})
            else:
                output.append({"ok": True, "data": decoded})
        return output

    def _prepare_file_url(self, fileurl: str) -> str:
        rewritten = rewrite_pluginfile_url(fileurl, base_url=self.base_url)
        needs_token = (
            is_same_site(rewritten, self.base_url)
            and _PLUGINFILE_MARKER in urlsplit(rewritten).path
        )
        if needs_token:
            if not self.token:
                raise AuthError("Not authenticated: missing Moodle token.", errorcode="notloggedin")
            return attach_token(rewritten, self.token, base_url=self.base_url)
        return rewritten

    def download_stream(
        self,
        fileurl: str,
        dest_path: Path | str,
        *,
        chunk_size: int = 1024 * 1024,
        progress_callback: Callable[[int, int | None], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        """Stream a file to ``<dest_path>.part`` and atomically move it to ``dest_path``.

        Detects Moodle HTTP 200 JSON error responses (e.g. ``missingparam``, ``invalidtoken``)
        and raises ``MoodleError`` / ``AuthError`` instead of saving error JSON to disk.
        """
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled.")
        target_url = self._prepare_file_url(fileurl)
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part_path = Path(f"{dest}.part")

        total_bytes = 0
        try:
            with self._get_session().get(
                target_url,
                headers=self._headers(),
                stream=True,
                timeout=self.timeout,
            ) as response:
                if not response.ok:
                    raise MoodleError(
                        f"HTTP {response.status_code} downloading "
                        f"{_redact_token(fileurl, self.token, self.private_token)}",
                        errorcode="http",
                    )

                content_type = (response.headers.get("Content-Type") or "").lower()
                raw_len = response.headers.get("Content-Length")
                total_len = int(raw_len) if raw_len and raw_len.isdigit() else None
                is_json_ct = "application/json" in content_type

                chunks = response.iter_content(chunk_size=chunk_size)
                first_chunk = b""
                for chunk in chunks:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled.")
                    if chunk:
                        first_chunk = chunk
                        break

                if is_json_ct or first_chunk.lstrip().startswith(b"{"):
                    sniff_buf = bytearray(first_chunk)
                    while len(sniff_buf) < _JSON_SNIFF_LIMIT:
                        if cancel_event is not None and cancel_event.is_set():
                            raise DownloadCancelledError("Download cancelled.")
                        try:
                            nxt = next(chunks)
                        except StopIteration:
                            break
                        if nxt:
                            sniff_buf.extend(nxt)
                    _maybe_raise_json_error(bytes(sniff_buf))
                    initial_data = bytes(sniff_buf)
                else:
                    initial_data = first_chunk

                with part_path.open("wb") as handle:
                    if initial_data:
                        handle.write(initial_data)
                        total_bytes += len(initial_data)
                        if progress_callback is not None:
                            progress_callback(len(initial_data), total_len)
                    for chunk in chunks:
                        if cancel_event is not None and cancel_event.is_set():
                            raise DownloadCancelledError("Download cancelled.")
                        if chunk:
                            handle.write(chunk)
                            total_bytes += len(chunk)
                            if progress_callback is not None:
                                progress_callback(len(chunk), total_len)

            os.replace(part_path, dest)
        except requests.RequestException as exc:
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass
            raise MoodleError(
                f"Network error downloading "
                f"{_redact_token(fileurl, self.token, self.private_token)}: "
                f"{_redact_token(str(exc), self.token, self.private_token)}",
                errorcode="network",
            ) from exc
        except BaseException:
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass
            raise

        return total_bytes

    def fetch_bytes(self, fileurl: str, *, max_bytes: int | None = None) -> bytes:
        """Fetch a Moodle file into memory, checking for HTTP 200 JSON error payloads."""
        target_url = self._prepare_file_url(fileurl)
        try:
            with self._get_session().get(
                target_url,
                headers=self._headers(),
                stream=True,
                timeout=self.timeout,
            ) as response:
                if not response.ok:
                    raise MoodleError(
                        f"HTTP {response.status_code} fetching "
                        f"{_redact_token(fileurl, self.token, self.private_token)}",
                        errorcode="http",
                    )
                buf = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    if max_bytes is not None and len(buf) + len(chunk) > max_bytes:
                        raise MoodleError(
                            f"Response exceeded max_bytes ({max_bytes})",
                            errorcode="toolarge",
                        )
                    buf.extend(chunk)
        except requests.RequestException as exc:
            raise MoodleError(
                f"Network error fetching "
                f"{_redact_token(fileurl, self.token, self.private_token)}: "
                f"{_redact_token(str(exc), self.token, self.private_token)}",
                errorcode="network",
            ) from exc

        data = bytes(buf)
        _maybe_raise_json_error(data)
        return data

    def get_site_info(self) -> dict[str, Any]:
        """Return ``core_webservice_get_site_info`` for the authenticated user."""
        result = self.call("core_webservice_get_site_info")
        return result if isinstance(result, dict) else {}

    def get_autologin_url(
        self,
        target_url: str,
        *,
        private_token: str | None = None,
        user_id: int | None = None,
        timeout: float | None = 3.0,
    ) -> str:
        """Build a one-time Moodle auto-login redirect URL for a same-site *target_url*.

        External URLs are returned unchanged without issuing a server request.
        Calls ``tool_mobile_get_autologin_key`` explicitly through ``_call_unchecked``
        so the general ``call()`` guard remains strictly read-only.
        """
        if not is_same_site(target_url, self.base_url):
            return target_url
        pt = private_token if private_token is not None else self.private_token
        if not pt:
            raise AuthError(
                "Missing privatetoken for autologin.",
                errorcode="missingprivatetoken",
            )
        if user_id is None:
            info = self.get_site_info()
            raw_uid = info.get("userid")
            if raw_uid is None:
                raise MoodleError(
                    "Could not determine Moodle userid for autologin.",
                    errorcode="missinguserid",
                )
            uid = int(raw_uid)
        else:
            uid = int(user_id)

        extra_headers: dict[str, str] | None = None
        if not (self.user_agent and "MoodleMobile" in self.user_agent):
            extra_headers = {"User-Agent": _MOODLE_APP_USER_AGENT}

        result = self._call_unchecked(
            _AUTOLOGIN_WSFUNCTION,
            {"privatetoken": pt},
            timeout=timeout,
            extra_headers=extra_headers,
        )
        if not isinstance(result, dict):
            raise MoodleError(
                "Unexpected autologin key response format.",
                errorcode="notmoodle",
            )
        key = result.get("key")
        if not isinstance(key, str) or not key:
            raise MoodleError(
                "Autologin response did not contain a key.",
                errorcode="missingautologinkey",
                raw=result,
            )
        raw_autologin_url = result.get("autologinurl")
        if (
            isinstance(raw_autologin_url, str)
            and raw_autologin_url.strip()
            and is_same_site(raw_autologin_url.strip(), self.base_url)
        ):
            autologin_base = raw_autologin_url.strip()
        else:
            autologin_base = join_site_url(self.base_url, _AUTOLOGIN_PATH)

        parsed = urlsplit(autologin_base)
        params = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if k not in ("userid", "key", "urltogo")
        ]
        params.extend([("userid", str(uid)), ("key", key), ("urltogo", target_url)])
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(params), parsed.fragment))

    def close(self) -> None:
        """Close all HTTP sessions created by this client."""
        if not self._owns_session:
            return
        with self._session_lock:
            sessions = list(self._owned_sessions)
            self._owned_sessions.clear()
            self._thread_local = threading.local()
        for sess in sessions:
            sess.close()

    def __enter__(self) -> MoodleClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
