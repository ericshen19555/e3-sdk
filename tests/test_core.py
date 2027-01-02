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

"""Unit tests for e3_sdk.core using stubbed transports."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest
import requests

from e3_sdk.core import (
    BUILTIN_SITES,
    AuthError,
    InvalidSiteError,
    MoodleClient,
    MoodleError,
    ReadOnlyViolationError,
    SsoCallbackServer,
    assert_read_only,
    attach_token,
    build_sso_launch_url,
    deduplicate_filename,
    encode_moodle_params,
    find_site_by_url,
    generate_passport,
    get_site_preset,
    guess_extension,
    is_read_only,
    is_same_site,
    is_video_filename,
    linkify_bare_urls,
    normalize_base_url,
    parse_sso_callback,
    rewrite_pluginfile_url,
    sanitize_filename,
    urlencode_moodle_params,
)


class _StubResponse:
    def __init__(self, payload: Any, *, status_code: int = 200, headers: dict[str, str] | None = None, body: bytes | None = None) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers = headers or {"Content-Type": "application/json"}
        self._body = body if body is not None else json.dumps(payload).encode("utf-8")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        return self._payload

    @property
    def content(self) -> bytes:
        return self._body

    def iter_content(self, chunk_size: int = 1024):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]

    def __enter__(self) -> _StubResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

class _StubSession:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[tuple[str, str, Any]] = []

    def post(self, url: str, data: Any = None, timeout: float | None = None, headers: Any = None) -> _StubResponse:
        self.calls.append(("POST", url, data))
        return self.handler("POST", url, data)

    def get(self, url: str, stream: bool = False, timeout: float | None = None, headers: Any = None) -> _StubResponse:
        self.calls.append(("GET", url, None))
        return self.handler("GET", url, None)


def test_sites_and_normalization() -> None:
    assert len(BUILTIN_SITES) == 9
    nycu = get_site_preset("nycu")
    assert nycu is not None and nycu.mail_plugin == "dcpcmail"
    ccu = get_site_preset("ccu")
    assert ccu is not None and ccu.sso_only is True and ccu.mail_plugin == "local_mail"

    nutn = find_site_by_url("https://moodle.nutn.edu.tw/moodle/course/view.php?id=1")
    assert nutn is not None and nutn.id == "nutn"

    assert normalize_base_url("https://moodle.example.edu.tw/moodle/") == "https://moodle.example.edu.tw/moodle"
    with pytest.raises(InvalidSiteError):
        normalize_base_url("http://e3p.nycu.edu.tw")
    with pytest.raises(InvalidSiteError):
        normalize_base_url("https://e3p.nycu.edu.tw/?foo=bar")


def test_is_same_site() -> None:
    root_base = "https://e3p.nycu.edu.tw"
    sub_base = "https://moodle.nutn.edu.tw/moodle"

    # Malformed ports return False instead of raising ValueError.
    assert is_same_site("https://e3p.nycu.edu.tw:99999/x", root_base) is False
    assert is_same_site("https://e3p.nycu.edu.tw:abc/x", root_base) is False

    # Default port normalization and port mismatches.
    assert is_same_site("https://e3p.nycu.edu.tw:443/x", root_base) is True
    assert is_same_site("https://e3p.nycu.edu.tw:8443/x", root_base) is False

    # Root-relative paths on subdirectory sites must stay under base_path.
    assert is_same_site("/otherapp/file", sub_base) is False
    assert is_same_site("/moodle/pluginfile.php/1", sub_base) is True
    assert is_same_site("/moodle", sub_base) is True
    assert is_same_site("/moodle/", sub_base) is True
    assert is_same_site("/moodle2/x", sub_base) is False
    assert is_same_site("/moodle/../otherapp/file", sub_base) is False
    assert is_same_site("/moodle/a/../pluginfile.php/1", sub_base) is True
    assert is_same_site("https://moodle.nutn.edu.tw/moodle/../otherapp/file", sub_base) is False

    # Non-root relative URLs resolve against base_url and stay allowed.
    assert is_same_site("pluginfile.php/1", sub_base) is True
    assert is_same_site("?id=1", sub_base) is True

    # Root deployment allows root-relative paths; protocol-relative cross-origin is rejected.
    assert is_same_site("/otherapp/file", root_base) is True
    assert is_same_site("//evil.example/moodle/x", sub_base) is False


def test_encode_moodle_params() -> None:
    encoded = encode_moodle_params(
        {
            "courseids": [1, 2],
            "flag_on": True,
            "flag_off": False,
            "nested": {"a": [{"b": "c"}]},
            "skip": None,
        }
    )
    assert encoded == {
        "courseids[0]": "1",
        "courseids[1]": "2",
        "flag_on": "1",
        "flag_off": "0",
        "nested[a][0][b]": "c",
    }
    qs = urlencode_moodle_params({"a": [True, False]})
    assert parse_qs(qs) == {"a[0]": ["1"], "a[1]": ["0"]}


def test_read_only_guard() -> None:
    assert is_read_only("core_course_get_contents") is True
    assert is_read_only("mod_assign_list_participants") is True
    assert is_read_only("mod_quiz_get_attempt_data") is False
    assert is_read_only("core_files_get_unused_draft_itemid") is False
    assert is_read_only("tool_mobile_get_autologin_key") is False
    assert is_read_only("tool_mobile_get_tokens_for_qr_login") is False
    assert is_read_only("mod_supervideo_progress_save_mobile") is False
    assert is_read_only("mod_assign_save_submission") is False
    assert is_read_only("tool_mobile_call_external_functions") is False
    for blocked in (
        "mod_quiz_get_attempt_data",
        "core_files_get_unused_draft_itemid",
        "tool_mobile_get_autologin_key",
        "tool_mobile_get_tokens_for_qr_login",
    ):
        with pytest.raises(ReadOnlyViolationError):
            assert_read_only(blocked)


def test_files_helpers() -> None:
    base = "https://e3p.nycu.edu.tw"
    assert (
        rewrite_pluginfile_url(f"{base}/pluginfile.php/12/mod_folder/content/0/a.pdf?forcedownload=1", base_url=base)
        == f"{base}/webservice/pluginfile.php/12/mod_folder/content/0/a.pdf?forcedownload=1"
    )
    assert (
        attach_token(f"{base}/pluginfile.php/1/a.pdf?forcedownload=1", "TOK", base_url=base)
        == f"{base}/webservice/pluginfile.php/1/a.pdf?forcedownload=1&token=TOK"
    )
    # Must not leak token to cross-origin URL.
    assert attach_token("https://evil.example/pluginfile.php/1/a.pdf", "TOK", base_url=base) == "https://evil.example/pluginfile.php/1/a.pdf"

    assert sanitize_filename('a<b>c:d/e\\f|g?h*i. ') == "a_b_c_d_e_f_g_h_i"
    used: set[str] = set()
    assert deduplicate_filename("report.pdf", used) == "report.pdf"
    assert deduplicate_filename("Report.pdf", used) == "Report (1).pdf"

    assert guess_extension("/some.dir/file.F3D").lstrip(".") == "f3d"
    assert is_video_filename("lecture.mp4") is True
    linked = linkify_bare_urls('<p>See https://nycu.edu.tw and <a href="https://a.tw">https://a.tw</a></p>')
    assert linked.count("<a ") == 2


def test_sso_passport_verification() -> None:
    base = "https://ecourse2.ccu.edu.tw"
    passport = generate_passport()
    launch = build_sso_launch_url(base, passport)
    assert "admin/tool/mobile/launch.php" in launch
    assert passport in launch

    sig = hashlib.md5((base + passport).encode("utf-8")).hexdigest()
    payload = base64.b64encode(f"{sig}:::TOK123:::PRIV456".encode("utf-8")).decode("ascii")
    creds = parse_sso_callback(f"moodlemobile://token={payload}", base, passport)
    assert creds["token"] == "TOK123"
    assert creds["privatetoken"] == "PRIV456"

    # Raw base64, HTTP callback, and decoy other_token= parameter.
    assert parse_sso_callback(payload, base, passport)["token"] == "TOK123"
    assert parse_sso_callback(f"http://127.0.0.1:8080/?token={payload}", base, passport)["token"] == "TOK123"
    assert (
        parse_sso_callback(f"http://127.0.0.1:8080/?other_token=bad&token={payload}", base, passport)["token"]
        == "TOK123"
    )
    with pytest.raises(AuthError):
        parse_sso_callback(f"http://127.0.0.1:8080/?other_token={payload}", base, passport)

    bad_payload = base64.b64encode(b"deadbeef:::TOK123").decode("ascii")
    with pytest.raises(AuthError):
        parse_sso_callback(f"moodlemobile://token={bad_payload}", base, passport)


def test_sso_callback_server_close_before_start() -> None:
    server = SsoCallbackServer()
    closer = threading.Thread(target=server.close, daemon=True)
    closer.start()
    closer.join(timeout=2.0)
    assert not closer.is_alive(), "SsoCallbackServer.close() blocked before start()"
    # Repeated close() and start() after close() must remain safe no-ops.
    server.close()
    server.start()


def test_sso_callback_server_ignores_probes_and_overwrite() -> None:
    def _get(host: str, port: int, path: str) -> int:
        conn = http.client.HTTPConnection(host, port, timeout=2.0)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            resp.read()
            return resp.status
        finally:
            conn.close()

    with SsoCallbackServer() as server:
        # Non-token browser probes before the real callback must not consume the event.
        assert _get(server.host, server.port, "/apple-touch-icon.png") == 204
        assert _get(server.host, server.port, "/favicon.ico") == 204
        assert _get(server.host, server.port, "/?other_token=bad") == 204

        # First real callback captures the token and returns 200 HTML.
        assert _get(server.host, server.port, "/?token=GOOD_TOKEN") == 200

        # Subsequent callbacks and probes must not overwrite the captured token.
        assert _get(server.host, server.port, "/?token=OVERWRITE_TOKEN") == 204
        assert _get(server.host, server.port, "/apple-touch-icon.png") == 204

        assert server.wait(timeout=2.0) == f"{server.url}/?token=GOOD_TOKEN"


def test_client_errors_batch_and_download(tmp_path: Path) -> None:
    def handler(method: str, url: str, data: Any) -> _StubResponse:
        if url.endswith("/login/token.php"):
            return _StubResponse({"token": "SECRET"})
        if "/webservice/rest/server.php" in url:
            if isinstance(data, dict):
                fn = data.get("wsfunction", "")
            else:
                parsed = parse_qs(data or "")
                fn = parsed.get("wsfunction", [""])[0]
            if fn == "core_course_get_contents":
                return _StubResponse({"exception": "moodle_exception", "errorcode": "invalidtoken", "message": "bad"})
            if fn == "tool_mobile_call_external_functions":
                return _StubResponse(
                    {
                        "responses": [
                            {"error": False, "data": json.dumps([{"id": 1}])},
                            {"error": True, "exception": {"errorcode": "nopermissions", "message": "denied"}},
                        ]
                    }
                )
        if "/webservice/pluginfile.php/" in url and "error.pdf" in url:
            return _StubResponse({"error": "missingparam", "errorcode": "missingparam"})
        if "/webservice/pluginfile.php/" in url:
            return _StubResponse(None, headers={"Content-Type": "application/pdf"}, body=b"%PDF-1.4")
        return _StubResponse({"ok": True})

    session = _StubSession(handler)
    client = MoodleClient.login("https://e3p.nycu.edu.tw", "u", "p", session=session)
    assert client.token == "SECRET"

    with pytest.raises(AuthError):
        client.call("core_course_get_contents", {"courseid": 1})

    with pytest.raises(ReadOnlyViolationError):
        client.call("mod_quiz_get_attempt_data", {"attemptid": 1})

    results = client.call_many_safe(
        [
            ("core_course_get_contents", {"courseid": 1}),
            ("core_course_get_contents", {"courseid": 2}),
        ]
    )
    assert results[0]["ok"] is True and results[0]["data"] == [{"id": 1}]
    assert results[1]["ok"] is False and isinstance(results[1]["error"], MoodleError)

    dest = tmp_path / "slide.pdf"
    written = client.download_stream("https://e3p.nycu.edu.tw/pluginfile.php/1/slide.pdf", dest)
    assert written == 8 and dest.read_bytes() == b"%PDF-1.4"

    with pytest.raises(MoodleError):
        client.download_stream("https://e3p.nycu.edu.tw/pluginfile.php/1/error.pdf", tmp_path / "bad.pdf")
    assert not (tmp_path / "bad.pdf").exists()


def test_client_redacts_token_on_network_errors(tmp_path: Path) -> None:
    secret = "SECRET_TOK_123"

    def handler(method: str, url: str, data: Any) -> _StubResponse:
        raise requests.ConnectionError(f"Connection failed for {url}")

    client = MoodleClient("https://e3p.nycu.edu.tw", token=secret, session=_StubSession(handler))
    dest = tmp_path / "slide.pdf"

    with pytest.raises(MoodleError) as dl_exc:
        client.download_stream("https://e3p.nycu.edu.tw/pluginfile.php/1/slide.pdf", dest)
    assert dl_exc.value.errorcode == "network"
    assert secret not in str(dl_exc.value)
    assert "token=***" in str(dl_exc.value)
    assert not dest.exists()
    assert not Path(f"{dest}.part").exists()

    with pytest.raises(MoodleError) as fetch_exc:
        client.fetch_bytes("https://e3p.nycu.edu.tw/pluginfile.php/1/slide.pdf")
    assert fetch_exc.value.errorcode == "network"
    assert secret not in str(fetch_exc.value)
    assert "token=***" in str(fetch_exc.value)


def test_client_batch_validation_and_json_errors() -> None:
    def _client_returning(responses: list[Any]) -> MoodleClient:
        def handler(method: str, url: str, data: Any) -> _StubResponse:
            return _StubResponse({"responses": responses})

        return MoodleClient("https://e3p.nycu.edu.tw", token="TOK", session=_StubSession(handler))

    two_reqs = [
        ("core_course_get_contents", {"courseid": 1}),
        ("core_course_get_contents", {"courseid": 2}),
    ]
    one_req = [("core_course_get_contents", {"courseid": 1})]

    # Truncated batch response
    trunc_client = _client_returning([{"error": False, "data": json.dumps([{"id": 1}])}])
    with pytest.raises(MoodleError) as exc_info:
        trunc_client.call_many(two_reqs)
    assert exc_info.value.errorcode == "notmoodle"

    safe_trunc = trunc_client.call_many_safe(two_reqs)
    assert len(safe_trunc) == 2
    assert safe_trunc[0] == {"ok": True, "data": [{"id": 1}]}
    assert safe_trunc[1]["ok"] is False
    assert isinstance(safe_trunc[1]["error"], MoodleError)
    assert safe_trunc[1]["error"].errorcode == "notmoodle"

    # Oversized batch response
    over_client = _client_returning(
        [
            {"error": False, "data": "[]"},
            {"error": False, "data": "[]"},
        ]
    )
    with pytest.raises(MoodleError) as over_exc:
        over_client.call_many(one_req)
    assert over_exc.value.errorcode == "notmoodle"
    with pytest.raises(MoodleError) as over_safe_exc:
        over_client.call_many_safe(one_req)
    assert over_safe_exc.value.errorcode == "notmoodle"

    # Non-dict response item
    nondict_client = _client_returning(["not-a-dict", {"error": False, "data": "[2]"}])
    with pytest.raises(MoodleError) as nd_exc:
        nondict_client.call_many(two_reqs)
    assert nd_exc.value.errorcode == "notmoodle"

    safe_nd = nondict_client.call_many_safe(two_reqs)
    assert safe_nd[0]["ok"] is False
    assert isinstance(safe_nd[0]["error"], MoodleError)
    assert safe_nd[0]["error"].errorcode == "notmoodle"
    assert safe_nd[1] == {"ok": True, "data": [2]}

    # Malformed JSON in data field
    bad_json_client = _client_returning([{"error": False, "data": "{not-json"}])
    with pytest.raises(MoodleError) as json_exc:
        bad_json_client.call_many(one_req)
    assert json_exc.value.errorcode == "notmoodle"

    safe_bad_json = bad_json_client.call_many_safe(one_req)
    assert safe_bad_json[0]["ok"] is False
    assert isinstance(safe_bad_json[0]["error"], MoodleError)
    assert safe_bad_json[0]["error"].errorcode == "notmoodle"

    # Empty raw_data normalizes to None in both methods
    empty_client = _client_returning([{"error": False, "data": ""}])
    assert empty_client.call_many(one_req) == [None]
    assert empty_client.call_many_safe(one_req) == [{"ok": True, "data": None}]


def test_sanitize_filename_truncates_long_cjk(tmp_path: Path) -> None:
    long_pdf = sanitize_filename("測" * 100 + ".pdf")
    assert len(long_pdf.encode("utf-8")) <= 200
    assert long_pdf.endswith(".pdf")
    (tmp_path / long_pdf).write_text("ok", encoding="utf-8")
    assert (tmp_path / long_pdf).read_text(encoding="utf-8") == "ok"

    a = sanitize_filename("測" * 95 + "甲")
    b = sanitize_filename("測" * 95 + "乙")
    assert a != b
    assert len(a.encode("utf-8")) <= 200
    assert len(b.encode("utf-8")) <= 200

    dotted = sanitize_filename("測" * 90 + " 1.2 公告")
    assert len(dotted.encode("utf-8")) <= 200
    assert not dotted.endswith(".2 公告")


def test_client_thread_local_sessions_and_injected_reuse(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = threading.Lock()
    barrier = threading.Barrier(2)
    seen_sessions: dict[int, requests.Session] = {}
    closed_sessions: list[requests.Session] = []
    orig_close = requests.Session.close

    def fake_post(self: requests.Session, url: str, data: Any = None, timeout: float | None = None, headers: Any = None) -> _StubResponse:
        if url.endswith("/login/token.php"):
            self.cookies.set("MoodleSession", "sess-from-login", domain="e3p.nycu.edu.tw", path="/")
            return _StubResponse({"token": "TOK"})
        return _StubResponse({"ok": True})

    def fake_get(self: requests.Session, url: str, stream: bool = False, timeout: float | None = None, headers: Any = None) -> _StubResponse:
        tid = threading.get_ident()
        with lock:
            if tid in seen_sessions:
                assert seen_sessions[tid] is self
            seen_sessions[tid] = self
        if url.endswith("worker"):
            barrier.wait(timeout=5.0)
        return _StubResponse(None, headers={"Content-Type": "application/octet-stream"}, body=b"ok")

    def fake_close(self: requests.Session) -> None:
        with lock:
            closed_sessions.append(self)
        orig_close(self)

    monkeypatch.setattr(requests.Session, "post", fake_post)
    monkeypatch.setattr(requests.Session, "get", fake_get)
    monkeypatch.setattr(requests.Session, "close", fake_close)

    client = MoodleClient.login("https://e3p.nycu.edu.tw", "u", "p")
    client._session.headers["X-Custom-Header"] = "expected"
    assert client.fetch_bytes("https://e3p.nycu.edu.tw/file") == b"ok"

    errors: list[BaseException] = []

    def worker() -> None:
        try:
            assert client.fetch_bytes("https://e3p.nycu.edu.tw/worker") == b"ok"
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert not errors

    init_tid = threading.get_ident()
    assert len(seen_sessions) == 3
    assert seen_sessions[init_tid] is client._session
    unique_sessions = set(seen_sessions.values())
    assert len(unique_sessions) == 3
    for sess in unique_sessions:
        assert sess.headers["X-Custom-Header"] == "expected"
        assert sess.cookies.get("MoodleSession", domain="e3p.nycu.edu.tw") == "sess-from-login"

    client.close()
    assert set(closed_sessions) == unique_sessions
    assert len(closed_sessions) == 3
    # Repeated close() must be a safe no-op.
    client.close()
    assert len(closed_sessions) == 3

    # Caller-supplied session must be reused directly across threads and never closed.
    injected_closed = False

    class _TrackedStubSession(_StubSession):
        def close(self) -> None:
            nonlocal injected_closed
            injected_closed = True

    injected_threads: set[int] = set()
    injected_barrier = threading.Barrier(2)

    def injected_handler(method: str, url: str, data: Any) -> _StubResponse:
        with lock:
            injected_threads.add(threading.get_ident())
        injected_barrier.wait(timeout=5.0)
        return _StubResponse(None, headers={"Content-Type": "application/octet-stream"}, body=b"shared")

    def fail_session_init(*args: Any, **kwargs: Any) -> requests.Session:
        raise AssertionError("MoodleClient must not create new requests.Session when session= is injected")

    monkeypatch.setattr(requests, "Session", fail_session_init)
    injected = _TrackedStubSession(injected_handler)
    shared_client = MoodleClient("https://e3p.nycu.edu.tw", token="TOK", session=injected)  # type: ignore[arg-type]

    def shared_worker() -> None:
        try:
            assert shared_client.fetch_bytes("https://e3p.nycu.edu.tw/shared") == b"shared"
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    shared_threads = [threading.Thread(target=shared_worker), threading.Thread(target=shared_worker)]
    for t in shared_threads:
        t.start()
    for t in shared_threads:
        t.join(timeout=5.0)
    assert not errors
    assert len(injected_threads) == 2
    assert len(injected.calls) == 2
    shared_client.close()
    assert injected_closed is False


def test_login_captures_private_token_and_get_autologin_url():
    from urllib.parse import parse_qs, urlsplit

    from e3_sdk.core.errors import AuthError, MoodleError, ReadOnlyViolationError

    calls: list[tuple[str, dict[str, Any], float | None]] = []

    class FakeResp:
        def __init__(self, payload: dict[str, Any], ok: bool = True, status_code: int = 200):
            self._payload = payload
            self.ok = ok
            self.status_code = status_code

        def json(self) -> dict[str, Any]:
            return self._payload

    class FakeSession:
        def post(self, url: str, data: Any = None, headers: Any = None, timeout: float | None = None):
            calls.append((url, {"data": data, "headers": headers}, timeout))
            if url.endswith("login/token.php"):
                return FakeResp({"token": "TOK_MAIN", "privatetoken": "PRIV_SECRET_999"})
            if "wsfunction=core_webservice_get_site_info" in url:
                return FakeResp({"userid": 12345})
            if "wsfunction=tool_mobile_get_autologin_key" in url:
                return FakeResp(
                    {
                        "key": "ONCE_KEY_42",
                        "autologinurl": "https://e3p.nycu.edu.tw/admin/tool/mobile/autologin.php",
                    }
                )
            raise AssertionError(f"Unexpected POST {url}")

        def close(self) -> None:
            pass

    client = MoodleClient.login(
        "https://e3p.nycu.edu.tw",
        "alice",
        "pw",
        session=FakeSession(),  # type: ignore[arg-type]
    )
    assert client.token == "TOK_MAIN"
    assert client.private_token == "PRIV_SECRET_999"

    # Read-only guard MUST still block direct generic call().
    with pytest.raises(ReadOnlyViolationError):
        client.call("tool_mobile_get_autologin_key", {"privatetoken": "PRIV_SECRET_999"})

    # External URL passes through without network calls.
    before_calls = len(calls)
    assert client.get_autologin_url("https://example.org/doc") == "https://example.org/doc"
    assert len(calls) == before_calls

    # Same-site URL builds autologin URL with per-call timeout=3.0 (without mutating client.timeout).
    target = "https://e3p.nycu.edu.tw/mod/assign/view.php?id=901"
    built = client.get_autologin_url(target, timeout=3.0)
    parts = urlsplit(built)
    assert parts.scheme == "https"
    assert parts.netloc == "e3p.nycu.edu.tw"
    assert parts.path == "/admin/tool/mobile/autologin.php"
    qs = parse_qs(parts.query)
    assert qs["userid"] == ["12345"]
    assert qs["key"] == ["ONCE_KEY_42"]
    assert qs["urltogo"] == [target]
    assert client.timeout == 60.0
    assert calls[-1][2] == 3.0
    assert "MoodleMobile" in (calls[-1][1]["headers"] or {}).get("User-Agent", "")

    # Caller-supplied User-Agent already containing MoodleMobile is preserved.
    custom_ua = "CustomApp/1.0 MoodleMobile/4.5"
    custom_calls: list[dict[str, str]] = []

    class CustomUaSession(FakeSession):
        def post(self, url: str, data: Any = None, headers: Any = None, timeout: float | None = None):
            if "wsfunction=tool_mobile_get_autologin_key" in url:
                custom_calls.append(dict(headers or {}))
            return super().post(url, data=data, headers=headers, timeout=timeout)

    ua_client = MoodleClient(
        "https://e3p.nycu.edu.tw",
        token="T",
        private_token="P",
        user_agent=custom_ua,
        session=CustomUaSession(),  # type: ignore[arg-type]
    )
    ua_client.get_autologin_url(target, user_id=7)
    assert custom_calls[-1].get("User-Agent") == custom_ua

    # Cross-origin autologinurl returned by server falls back to default same-site path.
    class EvilResp(FakeResp):
        pass

    class EvilSession(FakeSession):
        def post(self, url: str, data: Any = None, headers: Any = None, timeout: float | None = None):
            if "wsfunction=tool_mobile_get_autologin_key" in url:
                return EvilResp({"key": "K", "autologinurl": "https://evil.example/steal"})
            return super().post(url, data=data, headers=headers, timeout=timeout)

    evil_client = MoodleClient(
        "https://e3p.nycu.edu.tw",
        token="T",
        private_token="P",
        session=EvilSession(),  # type: ignore[arg-type]
    )
    safe_built = evil_client.get_autologin_url(target, user_id=7)
    assert urlsplit(safe_built).netloc == "e3p.nycu.edu.tw"
    assert urlsplit(safe_built).path == "/admin/tool/mobile/autologin.php"

    # Missing private_token raises AuthError(missingprivatetoken).
    no_pt = MoodleClient("https://e3p.nycu.edu.tw", token="T")
    with pytest.raises(AuthError) as exc_info:
        no_pt.get_autologin_url(target, user_id=1)
    assert exc_info.value.errorcode == "missingprivatetoken"

    # Network errors redact privatetoken query param and raw value.
    import requests

    class FailingSession:
        def post(self, url: str, data: Any = None, headers: Any = None, timeout: float | None = None):
            raise requests.ConnectionError("failed with ?privatetoken=PRIV_SECRET_999 and PRIV_SECRET_999")

        def close(self) -> None:
            pass

    fail_client = MoodleClient(
        "https://e3p.nycu.edu.tw",
        token="TOK_MAIN",
        private_token="PRIV_SECRET_999",
        session=FailingSession(),  # type: ignore[arg-type]
    )
    with pytest.raises(MoodleError) as net_exc:
        fail_client.get_autologin_url(target, user_id=1)
    assert "PRIV_SECRET_999" not in str(net_exc.value)
    assert "***" in str(net_exc.value)


def test_to_browser_pluginfile_url():
    from e3_sdk.core.files import to_browser_pluginfile_url

    base = "https://e3p.nycu.edu.tw"
    # Strips /webservice and token/wstoken while preserving other query params and fragment.
    assert (
        to_browser_pluginfile_url(
            f"{base}/webservice/pluginfile.php/123/mod_forum/post/45/img.png?token=ABC&forcedownload=1&wstoken=XYZ#top",
            base,
        )
        == f"{base}/pluginfile.php/123/mod_forum/post/45/img.png?forcedownload=1#top"
    )
    # Preserves subdirectory prefix.
    assert (
        to_browser_pluginfile_url(
            "https://moodle.example.edu/lms/webservice/pluginfile.php/9/a.pdf?token=T",
            "https://moodle.example.edu/lms",
        )
        == "https://moodle.example.edu/lms/pluginfile.php/9/a.pdf"
    )
    # Leaves cross-origin URLs untouched.
    other = "https://other.example/webservice/pluginfile.php/1/a.pdf?token=T"
    assert to_browser_pluginfile_url(other, base) == other
    # Leaves regular URLs untouched.
    normal = f"{base}/pluginfile.php/1/a.pdf"
    assert to_browser_pluginfile_url(normal, base) == normal
