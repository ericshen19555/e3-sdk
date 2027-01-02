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

from __future__ import annotations

import base64
import io
import os
import stat
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

from e3_sdk._cli_clipboard import (
    CLIPBOARD_TEXT_MAX_BYTES,
    OSC52_MAX_BYTES,
    ClipboardStagingCache,
    build_osc52_sequence,
    copy_files,
    copy_text,
    detect_file_clipboard_command,
    detect_text_clipboard_command,
    is_ssh_session,
    is_wsl_session,
    load_browse_copy_config,
    open_path,
    open_url,
    parse_ext_rules,
)


class _FakeProc:
    def __init__(self, *, returncode: int = 0, wait_exc: BaseException | None = None) -> None:
        self.stdin = io.BytesIO()
        self.stdin_data = b""
        self.returncode = returncode
        self.wait_exc = wait_exc
        self.killed = False
        self.wait_calls = 0

        orig_close = self.stdin.close

        def _capture_close() -> None:
            if not self.stdin.closed:
                self.stdin_data = self.stdin.getvalue()
            orig_close()

        self.stdin.close = _capture_close  # type: ignore[method-assign]

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls += 1
        if self.wait_exc is not None and not self.killed:
            raise self.wait_exc
        return self.returncode

    def kill(self) -> None:
        self.killed = True


def test_is_ssh_session() -> None:
    assert not is_ssh_session({})
    assert is_ssh_session({"SSH_TTY": "/dev/pts/0"})
    assert is_ssh_session({"SSH_CLIENT": "1.2.3.4 12345 22"})
    assert is_ssh_session({"SSH_CONNECTION": "1.2.3.4 12345 5.6.7.8 22"})


def test_detect_text_clipboard_command_platforms() -> None:
    assert detect_text_clipboard_command(
        env={}, platform="darwin", which=lambda name: "/usr/bin/pbcopy" if name == "pbcopy" else None
    ) == ("pbcopy", ["pbcopy"])
    assert detect_text_clipboard_command(env={}, platform="darwin", which=lambda _name: None) is None

    # Wayland preferred over X11 when WAYLAND_DISPLAY is present
    assert detect_text_clipboard_command(
        env={"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"},
        platform="linux",
        which=lambda name: f"/usr/bin/{name}",
    ) == ("wl-copy", ["wl-copy"])

    # X11 xclip and xsel fallback
    assert detect_text_clipboard_command(
        env={"DISPLAY": ":0"},
        platform="linux",
        which=lambda name: f"/usr/bin/{name}" if name in ("xclip", "xsel") else None,
    ) == ("xclip", ["xclip", "-selection", "clipboard"])
    assert detect_text_clipboard_command(
        env={"DISPLAY": ":0"},
        platform="linux",
        which=lambda name: "/usr/bin/xsel" if name == "xsel" else None,
    ) == ("xsel", ["xsel", "--clipboard", "--input"])

    # No display or no tool
    assert detect_text_clipboard_command(env={}, platform="linux", which=lambda name: f"/usr/bin/{name}") is None
    assert detect_text_clipboard_command(env={"DISPLAY": ":0"}, platform="linux", which=lambda _name: None) is None


def test_copy_text_rejects_empty_and_oversized() -> None:
    res_empty = copy_text("   \n\t  ", env={}, platform="linux", which=lambda _n: None)
    assert not res_empty.ok
    assert res_empty.backend == "none"
    assert res_empty.message == "Nothing to copy."

    big = "a" * (CLIPBOARD_TEXT_MAX_BYTES + 1)
    res_big = copy_text(big, env={}, platform="linux", which=lambda _n: None)
    assert not res_big.ok
    assert res_big.backend == "none"
    assert "d to download" in res_big.message


def test_copy_text_native_uses_devnull_and_handles_errors() -> None:
    seen: dict[str, Any] = {}
    proc = _FakeProc(returncode=0)

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return proc

    with patch("subprocess.Popen", side_effect=_fake_popen):
        res = copy_text(
            "hello 世界",
            env={"DISPLAY": ":0"},
            platform="linux",
            which=lambda name: "/usr/bin/xclip" if name == "xclip" else None,
        )

    assert res.ok
    assert res.backend == "xclip"
    assert res.bytes_copied == len("hello 世界".encode("utf-8"))
    assert seen["cmd"] == ["xclip", "-selection", "clipboard"]
    assert seen["kwargs"]["stdin"] is subprocess.PIPE
    assert seen["kwargs"]["stdout"] is subprocess.DEVNULL
    assert seen["kwargs"]["stderr"] is subprocess.DEVNULL
    assert proc.stdin_data == "hello 世界".encode("utf-8")

    # Non-zero exit without write_tty reports failure
    fail_proc = _FakeProc(returncode=1)
    with patch("subprocess.Popen", return_value=fail_proc):
        res_fail = copy_text(
            "hi",
            env={"DISPLAY": ":0"},
            platform="linux",
            which=lambda name: "/usr/bin/xclip" if name == "xclip" else None,
        )
    assert not res_fail.ok
    assert res_fail.backend == "xclip"
    assert "exit code 1" in res_fail.message

    # Timeout kills process and reports failure
    timeout_proc = _FakeProc(wait_exc=subprocess.TimeoutExpired(cmd=["xclip"], timeout=3.0))
    with patch("subprocess.Popen", return_value=timeout_proc):
        res_timeout = copy_text(
            "hi",
            env={"DISPLAY": ":0"},
            platform="linux",
            which=lambda name: "/usr/bin/xclip" if name == "xclip" else None,
        )
    assert not res_timeout.ok
    assert res_timeout.backend == "xclip"
    assert timeout_proc.killed
    assert "timed out" in res_timeout.message.lower()


def test_copy_text_ssh_prefers_osc52_and_enforces_limit() -> None:
    emitted: list[str] = []
    with patch("subprocess.Popen") as popen_mock:
        res = copy_text(
            "ssh payload",
            write_tty=emitted.append,
            env={"SSH_CONNECTION": "1 2 3 4", "DISPLAY": ":0"},
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
        )
    popen_mock.assert_not_called()
    assert res.ok
    assert res.backend == "osc52"
    expected = f"\x1b]52;c;{base64.b64encode(b'ssh payload').decode('ascii')}\x07"
    assert emitted == [expected]
    assert build_osc52_sequence(b"ssh payload") == expected

    # Exceeds OSC 52 limit
    oversized = "x" * (OSC52_MAX_BYTES + 1)
    emitted_over: list[str] = []
    res_over = copy_text(
        oversized,
        write_tty=emitted_over.append,
        env={"SSH_TTY": "/dev/pts/1"},
        platform="linux",
        which=lambda _n: None,
    )
    assert not res_over.ok
    assert res_over.backend == "osc52"
    assert not emitted_over
    assert "OSC 52" in res_over.message


def test_copy_text_falls_back_to_osc52_or_errors_without_tty() -> None:
    emitted: list[str] = []
    res = copy_text(
        "fallback",
        write_tty=emitted.append,
        env={},
        platform="linux",
        which=lambda _n: None,
    )
    assert res.ok
    assert res.backend == "osc52"
    assert emitted == [build_osc52_sequence(b"fallback")]

    # Native failure falls back to OSC 52 when write_tty is provided
    fail_proc = _FakeProc(returncode=2)
    emitted_fb: list[str] = []
    with patch("subprocess.Popen", return_value=fail_proc):
        res_fb = copy_text(
            "after-fail",
            write_tty=emitted_fb.append,
            env={"WAYLAND_DISPLAY": "wayland-0"},
            platform="linux",
            which=lambda name: "/usr/bin/wl-copy" if name == "wl-copy" else None,
        )
    assert res_fb.ok
    assert res_fb.backend == "osc52"
    assert emitted_fb == [build_osc52_sequence(b"after-fail")]

    # Neither native tool nor write_tty
    res_none = copy_text("nope", env={}, platform="linux", which=lambda _n: None)
    assert not res_none.ok
    assert res_none.backend == "none"
    assert "No clipboard utility found" in res_none.message


def test_parse_ext_rules_and_load_browse_copy_config() -> None:
    assert parse_ext_rules(".MD=content, pdf=FILE, badentry, .txt=invalid") == {
        ".md": "content",
        ".pdf": "file",
    }

    defaults = load_browse_copy_config(toml_values={}, environ={})
    assert defaults.max_file_mb == 50
    assert defaults.cache_mb == 256
    assert defaults.text_default == "content"
    assert defaults.ext_rules == {}
    assert defaults.copy_on_download is True
    assert defaults.open_on_download is False
    assert defaults.link_auto_expand is False
    assert defaults.link_exit_on_open is False

    # Precedence: environ > config.toml [tui] > default
    toml_cfg = load_browse_copy_config(
        toml_values={
            "copy_max_mb": 42,
            "copy_cache_mb": 512,
            "copy_text_default": "file",
            "copy_ext_rules": {".md": "file", ".txt": "file"},
            "copy_on_download": False,
            "open_on_download": True,
            "link_auto_expand": True,
            "link_exit_on_open": True,
        },
        environ={
            "E3_COPY_MAX_MB": "99",
            "E3_COPY_EXT_RULES": ".pdf=content",
            "E3_LINK_EXIT_ON_OPEN": "0",
        },
    )
    assert toml_cfg.max_file_mb == 99
    assert toml_cfg.cache_mb == 512
    assert toml_cfg.text_default == "file"
    assert toml_cfg.ext_rules == {".md": "file", ".pdf": "content", ".txt": "file"}
    assert toml_cfg.copy_on_download is False
    assert toml_cfg.open_on_download is True
    assert toml_cfg.link_auto_expand is True
    assert toml_cfg.link_exit_on_open is False


def test_detect_and_copy_files_posix(tmp_path: Path) -> None:
    sample = tmp_path / "lecture '1' 講義.pdf"
    sample.write_bytes(b"%PDF-1.4")

    # Command detection
    assert detect_file_clipboard_command(
        env={}, platform="darwin", which=lambda n: "/usr/bin/osascript" if n == "osascript" else None
    ) is not None
    assert detect_file_clipboard_command(
        env={"WAYLAND_DISPLAY": "wayland-0"},
        platform="linux",
        which=lambda n: f"/usr/bin/{n}",
    ) == ("wl-copy", ["wl-copy", "--type", "text/uri-list"])
    assert detect_file_clipboard_command(
        env={"DISPLAY": ":0"},
        platform="linux",
        which=lambda n: "/usr/bin/xclip" if n == "xclip" else None,
    ) == ("xclip", ["xclip", "-selection", "clipboard", "-t", "text/uri-list"])

    # SSH rejected
    ssh_res = copy_files([sample], env={"SSH_TTY": "/dev/pts/0"}, platform="linux")
    assert not ssh_res.ok
    assert "SSH" in ssh_res.message

    # macOS JXA passes path via argv (no string interpolation)
    seen_mac: dict[str, Any] = {}
    mac_proc = _FakeProc(returncode=0)

    def _fake_mac_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        seen_mac["cmd"] = cmd
        seen_mac["kwargs"] = kwargs
        return mac_proc

    with patch("subprocess.Popen", side_effect=_fake_mac_popen):
        res_mac = copy_files(
            [sample],
            env={},
            platform="darwin",
            which=lambda n: "/usr/bin/osascript" if n == "osascript" else None,
        )
    assert res_mac.ok
    assert res_mac.backend == "osascript"
    assert seen_mac["cmd"][-2:] == ["--", str(sample.resolve())]
    assert seen_mac["kwargs"]["stdout"] is subprocess.DEVNULL
    assert seen_mac["kwargs"]["stderr"] is subprocess.DEVNULL

    # Linux Wayland URI list encoded with CRLF
    wl_proc = _FakeProc(returncode=0)
    with patch("subprocess.Popen", return_value=wl_proc):
        res_wl = copy_files(
            [sample],
            env={"WAYLAND_DISPLAY": "wayland-0"},
            platform="linux",
            which=lambda n: "/usr/bin/wl-copy" if n == "wl-copy" else None,
        )
    assert res_wl.ok
    assert res_wl.backend == "wl-copy"
    assert wl_proc.stdin_data == f"{sample.resolve().as_uri()}\r\n".encode("utf-8")

    # Missing tool
    res_missing = copy_files([sample], env={"DISPLAY": ":0"}, platform="linux", which=lambda _n: None)
    assert not res_missing.ok
    assert res_missing.backend == "none"


def test_open_path_detached_and_skips(tmp_path: Path) -> None:
    target = tmp_path / "slides.pdf"
    target.write_bytes(b"pdf")

    ok_ssh, msg_ssh = open_path(target, env={"SSH_CLIENT": "1 2 3 4"}, platform="linux")
    assert not ok_ssh
    assert "SSH" in msg_ssh

    ok_nodisp, msg_nodisp = open_path(target, env={}, platform="linux", which=lambda _n: "/usr/bin/xdg-open")
    assert not ok_nodisp
    assert "display" in msg_nodisp.lower()

    captured: dict[str, Any] = {}

    def _fake_popen(cmd: list[str], **kwargs: Any) -> object:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return object()

    with patch("subprocess.Popen", side_effect=_fake_popen):
        ok_linux, msg_linux = open_path(
            target,
            env={"DISPLAY": ":0"},
            platform="linux",
            which=lambda n: "/usr/bin/xdg-open" if n == "xdg-open" else None,
        )
    assert ok_linux
    assert "slides.pdf" in msg_linux
    assert captured["cmd"] == ["xdg-open", str(target.resolve())]
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL
    assert captured["kwargs"]["stdout"] is subprocess.DEVNULL
    assert captured["kwargs"]["stderr"] is subprocess.DEVNULL
    assert captured["kwargs"]["start_new_session"] is True

    with patch("subprocess.Popen", side_effect=_fake_popen):
        ok_mac, _ = open_path(
            target,
            env={},
            platform="darwin",
            which=lambda n: "/usr/bin/open" if n == "open" else None,
        )
    assert ok_mac
    assert captured["cmd"] == ["open", str(target.resolve())]


def test_open_url_allowlist_detached_and_skips() -> None:
    ok_js, msg_js = open_url("javascript:alert(1)", env={"DISPLAY": ":0"}, platform="linux")
    assert not ok_js
    assert "Blocked" in msg_js

    ok_file, msg_file = open_url("file:///etc/passwd", env={"DISPLAY": ":0"}, platform="linux")
    assert not ok_file
    assert "Blocked" in msg_file

    ok_nohost, msg_nohost = open_url("https:///only-path", env={"DISPLAY": ":0"}, platform="linux")
    assert not ok_nohost
    assert "Blocked" in msg_nohost

    ok_ssh, msg_ssh = open_url("https://e3.nycu.edu.tw/", env={"SSH_TTY": "/dev/pts/0"}, platform="linux")
    assert not ok_ssh
    assert "SSH" in msg_ssh and "copy" in msg_ssh.lower()

    ok_nodisp, msg_nodisp = open_url(
        "https://e3.nycu.edu.tw/",
        env={},
        platform="linux",
        which=lambda _n: "/usr/bin/xdg-open",
    )
    assert not ok_nodisp
    assert "display" in msg_nodisp.lower()

    captured: dict[str, Any] = {}

    def _fake_popen(cmd: list[str], **kwargs: Any) -> object:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return object()

    with patch("subprocess.Popen", side_effect=_fake_popen):
        ok_https, msg_https = open_url(
            "https://e3.nycu.edu.tw/mod/page/view.php?id=1",
            env={"WAYLAND_DISPLAY": "wayland-0"},
            platform="linux",
            which=lambda n: "/usr/bin/xdg-open" if n == "xdg-open" else None,
        )
    assert ok_https
    assert "e3.nycu.edu.tw" in msg_https
    assert captured["cmd"] == ["xdg-open", "https://e3.nycu.edu.tw/mod/page/view.php?id=1"]
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL
    assert captured["kwargs"]["stdout"] is subprocess.DEVNULL
    assert captured["kwargs"]["stderr"] is subprocess.DEVNULL
    assert captured["kwargs"]["start_new_session"] is True

    with patch("subprocess.Popen", side_effect=_fake_popen):
        ok_http, _ = open_url(
            "http://example.com/test",
            env={},
            platform="darwin",
            which=lambda n: "/usr/bin/open" if n == "open" else None,
        )
    assert ok_http
    assert captured["cmd"] == ["open", "http://example.com/test"]

    with patch("subprocess.Popen", side_effect=_fake_popen):
        ok_mail, _ = open_url(
            "mailto:ta@example.edu",
            env={"DISPLAY": ":0"},
            platform="linux",
            which=lambda n: "/usr/bin/xdg-open" if n == "xdg-open" else None,
        )
    assert ok_mail
    assert captured["cmd"] == ["xdg-open", "mailto:ta@example.edu"]


def test_clipboard_staging_cache_lifecycle_and_protection(tmp_path: Path) -> None:
    clock = [10_000.0]
    cache_dir = tmp_path / "staging"
    cache = ClipboardStagingCache(
        cache_dir=cache_dir,
        max_bytes=100,
        protect_seconds=300.0,
        stale_seconds=3600.0,
        now_fn=lambda: clock[0],
    )

    # Create a stale entry (>1h old) and a recent cross-instance entry (<5m old)
    stale_dir = cache_dir / "old00000000000000001"
    stale_dir.mkdir(parents=True)
    stale_file = stale_dir / "old.pdf"
    stale_file.write_bytes(b"a" * 40)
    os.utime(stale_file, (clock[0] - 4000, clock[0] - 4000))

    recent_dir = cache_dir / "rec00000000000000002"
    recent_dir.mkdir(parents=True)
    recent_file = recent_dir / "recent.pdf"
    recent_file.write_bytes(b"b" * 40)
    os.utime(recent_file, (clock[0] - 60, clock[0] - 60))

    cache.prune_stale()
    assert not stale_file.exists()
    assert recent_file.exists()

    # Stage a 50-byte file in current session (fits: 40 + 50 <= 100)
    staged1, prot1 = cache.stage_bytes(b"c" * 50, cache_key="url-1", filename="hw 1/notes.pdf")
    assert staged1 is not None
    assert prot1 == []
    assert staged1.exists()
    assert staged1.parent.parent == cache_dir
    if os.name == "posix":
        assert stat.S_IMODE(cache_dir.stat().st_mode) == 0o700

    # Staging 30 more bytes requires evicting a protected file -> returns protected list without deleting
    staged2, prot2 = cache.stage_bytes(
        b"d" * 30, cache_key="url-2", filename="next.pdf", allow_evict_protected=False
    )
    assert staged2 is None
    assert [e.file_path.name for e in prot2] == ["recent.pdf"]
    assert recent_file.exists()

    # Confirming eviction removes the oldest protected entry and stages the new file
    staged2_ok, prot2_ok = cache.stage_bytes(
        b"d" * 30, cache_key="url-2", filename="next.pdf", allow_evict_protected=True
    )
    assert staged2_ok is not None
    assert prot2_ok == []
    assert not recent_file.exists()
    assert staged2_ok.exists()
    assert staged1.exists()

    # Unprotected entries are evicted first when enough time passes
    clock[0] += 400.0
    staged3, prot3 = cache.stage_bytes(
        b"e" * 50, cache_key="url-3", filename="later.pdf", allow_evict_protected=False
    )
    assert staged3 is None  # staged1 and staged2_ok are still in _session_keys
    assert len(prot3) >= 1

    # Fresh cache instance treats >5m files as unprotected and evicts silently
    cache2 = ClipboardStagingCache(
        cache_dir=cache_dir,
        max_bytes=100,
        protect_seconds=300.0,
        stale_seconds=3600.0,
        now_fn=lambda: clock[0],
    )
    staged_other, prot_other = cache2.stage_bytes(
        b"f" * 50, cache_key="url-3", filename="later.pdf", allow_evict_protected=False
    )
    assert staged_other is not None
    assert prot_other == []


def test_is_wsl_session() -> None:
    assert not is_wsl_session({}, platform="linux")
    assert is_wsl_session({"WSL_DISTRO_NAME": "Ubuntu"}, platform="linux")
    assert is_wsl_session({"WSL_INTEROP": "/run/WSL/1_interop"}, platform="linux")
    assert not is_wsl_session({"WSL_DISTRO_NAME": "Ubuntu"}, platform="darwin")


def test_wsl_text_clipboard_detection_and_copy() -> None:
    wsl_env = {"WSL_DISTRO_NAME": "Ubuntu", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}

    # Prefers powershell.exe over WSLg Linux tools
    detected_ps = detect_text_clipboard_command(
        env=wsl_env,
        platform="linux",
        which=lambda n: f"/bin/{n}" if n in ("powershell.exe", "clip.exe", "wl-copy") else None,
    )
    assert detected_ps is not None
    assert detected_ps[0] == "powershell.exe"
    assert detected_ps[1][:4] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]

    # Falls back to clip.exe when powershell.exe is absent
    assert detect_text_clipboard_command(
        env=wsl_env,
        platform="linux",
        which=lambda n: f"/bin/{n}" if n in ("clip.exe", "wl-copy") else None,
    ) == ("clip.exe", ["clip.exe"])

    # Falls back to Linux wl-copy when WSL interop binaries are unavailable
    assert detect_text_clipboard_command(
        env=wsl_env,
        platform="linux",
        which=lambda n: "/usr/bin/wl-copy" if n == "wl-copy" else None,
    ) == ("wl-copy", ["wl-copy"])

    # Sends UTF-8 CJK text with DEVNULL stdio and falls back to OSC 52 on failure
    seen: dict[str, Any] = {}
    proc = _FakeProc(returncode=0)

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return proc

    with patch("subprocess.Popen", side_effect=_fake_popen):
        res = copy_text(
            "講義 中文 123",
            env={"WSL_DISTRO_NAME": "Ubuntu"},
            platform="linux",
            which=lambda n: "/mnt/c/Windows/System32/powershell.exe" if n == "powershell.exe" else None,
        )
    assert res.ok
    assert res.backend == "powershell.exe"
    assert proc.stdin_data == "講義 中文 123".encode("utf-8")
    assert seen["kwargs"]["stdout"] is subprocess.DEVNULL
    assert seen["kwargs"]["stderr"] is subprocess.DEVNULL

    emitted: list[str] = []
    fail_proc = _FakeProc(returncode=1)
    with patch("subprocess.Popen", return_value=fail_proc):
        res_fb = copy_text(
            "fallback",
            write_tty=emitted.append,
            env={"WSL_INTEROP": "/run/WSL/1_interop"},
            platform="linux",
            which=lambda n: "/mnt/c/Windows/System32/powershell.exe" if n == "powershell.exe" else None,
        )
    assert res_fb.ok
    assert res_fb.backend == "osc52"
    assert emitted == [build_osc52_sequence(b"fallback")]


def test_wsl_file_clipboard_detection_and_copy(tmp_path: Path) -> None:
    sample = tmp_path / "講義 [1] 'draft'.pdf"
    sample.write_bytes(b"%PDF-1.4")
    wsl_env = {"WSL_DISTRO_NAME": "Ubuntu", "WAYLAND_DISPLAY": "wayland-0"}

    detected = detect_file_clipboard_command(
        env=wsl_env,
        platform="linux",
        which=lambda n: f"/bin/{n}" if n in ("powershell.exe", "wslpath", "wl-copy") else None,
    )
    assert detected is not None
    assert detected[0] == "powershell.exe"
    assert "-STA" in detected[1]

    # SSH rejected even on WSL
    ssh_res = copy_files([sample], env={**wsl_env, "SSH_TTY": "/dev/pts/0"}, platform="linux")
    assert not ssh_res.ok
    assert "SSH" in ssh_res.message

    win_path = r"\\wsl.localhost\Ubuntu\tmp\講義 [1] 'draft'.pdf"
    seen_run: dict[str, Any] = {}
    ps_proc = _FakeProc(returncode=0)

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen_run["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{win_path}\n", stderr="")

    with (
        patch("subprocess.run", side_effect=_fake_run),
        patch("subprocess.Popen", return_value=ps_proc),
    ):
        res = copy_files(
            [sample],
            env=wsl_env,
            platform="linux",
            which=lambda n: f"/bin/{n}" if n in ("powershell.exe", "wslpath") else None,
        )
    assert res.ok
    assert res.backend == "powershell.exe"
    assert seen_run["cmd"] == ["wslpath", "-w", str(sample.resolve())]
    assert ps_proc.stdin_data == f"{win_path}\n".encode("utf-8")

    # wslpath conversion failure reports an error without invoking powershell.exe
    with (
        patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["wslpath"], 1, stdout="", stderr="err"),
        ),
        patch("subprocess.Popen") as popen_mock,
    ):
        res_fail = copy_files(
            [sample],
            env=wsl_env,
            platform="linux",
            which=lambda n: f"/bin/{n}" if n in ("powershell.exe", "wslpath") else None,
        )
    assert not res_fail.ok
    assert res_fail.backend == "powershell.exe"
    assert "wslpath" in res_fail.message
    popen_mock.assert_not_called()


def test_wsl_open_path_and_url(tmp_path: Path) -> None:
    target = tmp_path / "note's [1].pdf"
    target.write_bytes(b"pdf")
    wsl_env = {"WSL_DISTRO_NAME": "Ubuntu"}

    captured: dict[str, Any] = {}

    def _fake_popen(cmd: list[str], **kwargs: Any) -> object:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return object()

    # open_path prefers wslview even without DISPLAY/WAYLAND_DISPLAY
    with patch("subprocess.Popen", side_effect=_fake_popen):
        ok_wv, _ = open_path(
            target,
            env=wsl_env,
            platform="linux",
            which=lambda n: f"/usr/bin/{n}" if n in ("wslview", "powershell.exe") else None,
        )
    assert ok_wv
    assert captured["cmd"] == ["wslview", str(target.resolve())]
    assert captured["kwargs"]["start_new_session"] is True

    # open_path uses wslpath -w + powershell.exe Start-Process with single-quote escaping
    win_target = r"\\wsl.localhost\Ubuntu\tmp\note's [1].pdf"
    with (
        patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["wslpath"], 0, stdout=f"{win_target}\n", stderr=""),
        ),
        patch("subprocess.Popen", side_effect=_fake_popen),
    ):
        ok_ps, _ = open_path(
            target,
            env=wsl_env,
            platform="linux",
            which=lambda n: f"/bin/{n}" if n in ("wslpath", "powershell.exe") else None,
        )
    assert ok_ps
    assert captured["cmd"][0] == "powershell.exe"
    assert "Start-Process -FilePath" in captured["cmd"][-1]
    assert "note''s [1].pdf" in captured["cmd"][-1]

    # open_path falls back to explorer.exe
    with (
        patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(["wslpath"], 0, stdout=f"{win_target}\n", stderr=""),
        ),
        patch("subprocess.Popen", side_effect=_fake_popen),
    ):
        ok_exp, _ = open_path(
            target,
            env=wsl_env,
            platform="linux",
            which=lambda n: f"/bin/{n}" if n in ("wslpath", "explorer.exe") else None,
        )
    assert ok_exp
    assert captured["cmd"] == ["explorer.exe", win_target]

    # open_path without WSL tools or display reports clear WSL message
    ok_none, msg_none = open_path(target, env=wsl_env, platform="linux", which=lambda _n: None)
    assert not ok_none
    assert "wslview" in msg_none

    # open_url blocks control characters
    ok_ctrl, msg_ctrl = open_url("https://e3.nycu.edu.tw/\nfoo", env=wsl_env, platform="linux")
    assert not ok_ctrl
    assert "control" in msg_ctrl.lower()

    # open_url prefers wslview without DISPLAY
    url = "https://e3.nycu.edu.tw/mod/page/view.php?id=1&lang='zh'"
    with patch("subprocess.Popen", side_effect=_fake_popen):
        ok_url_wv, _ = open_url(
            url,
            env=wsl_env,
            platform="linux",
            which=lambda n: f"/usr/bin/{n}" if n in ("wslview", "powershell.exe") else None,
        )
    assert ok_url_wv
    assert captured["cmd"] == ["wslview", url]

    # open_url uses powershell.exe Start-Process preserving & and escaping '
    with patch("subprocess.Popen", side_effect=_fake_popen):
        ok_url_ps, msg_url_ps = open_url(
            url,
            env=wsl_env,
            platform="linux",
            which=lambda n: "/bin/powershell.exe" if n == "powershell.exe" else None,
        )
    assert ok_url_ps
    assert "e3.nycu.edu.tw" in msg_url_ps
    assert captured["cmd"][0] == "powershell.exe"
    assert (
        captured["cmd"][-1]
        == "Start-Process -FilePath 'https://e3.nycu.edu.tw/mod/page/view.php?id=1&lang=''zh'''"
    )

    # open_url falls back to explorer.exe
    with patch("subprocess.Popen", side_effect=_fake_popen):
        ok_url_exp, _ = open_url(
            url,
            env=wsl_env,
            platform="linux",
            which=lambda n: "/bin/explorer.exe" if n == "explorer.exe" else None,
        )
    assert ok_url_exp
    assert captured["cmd"] == ["explorer.exe", url]


def test_staging_cache_read_only_and_open_file_default_config(tmp_path: Path) -> None:
    import os
    import stat

    from e3_sdk._cli_clipboard import (
        ClipboardStagingCache,
        default_open_cache_dir,
        load_browse_copy_config,
    )

    assert default_open_cache_dir().name == "open"
    assert load_browse_copy_config(toml_values={}, environ={}).open_file_default == "browser"
    assert (
        load_browse_copy_config(
            toml_values={"open_file_default": "local"}, environ={}
        ).open_file_default
        == "local"
    )
    assert (
        load_browse_copy_config(
            toml_values={"open_file_default": "local"},
            environ={"E3_OPEN_FILE_DEFAULT": "browser"},
        ).open_file_default
        == "browser"
    )
    assert (
        load_browse_copy_config(
            toml_values={"open_file_default": "invalid"}, environ={}
        ).open_file_default
        == "browser"
    )

    now = [1000.0]
    cache = ClipboardStagingCache(
        cache_dir=tmp_path / "open",
        max_bytes=100,
        protect_seconds=10.0,
        stale_seconds=20.0,
        read_only=True,
        now_fn=lambda: now[0],
    )
    p1, prot = cache.stage_bytes(b"hello", cache_key="k1", filename="slide.pdf")
    assert p1 is not None and not prot
    if os.name == "posix":
        assert stat.S_IMODE(p1.stat().st_mode) == 0o444

    # Overwriting the same read-only entry works cleanly.
    p1_new, prot2 = cache.stage_bytes(b"hello world", cache_key="k1", filename="slide.pdf")
    assert p1_new == p1 and not prot2
    assert p1_new.read_bytes() == b"hello world"
    if os.name == "posix":
        assert stat.S_IMODE(p1_new.stat().st_mode) == 0o444

    # Eviction / prune_stale removes read-only files cleanly.
    now[0] = 2000.0
    cache2 = ClipboardStagingCache(
        cache_dir=tmp_path / "open",
        max_bytes=100,
        protect_seconds=10.0,
        stale_seconds=20.0,
        read_only=True,
        now_fn=lambda: now[0],
    )
    cache2.prune_stale()
    assert not p1_new.exists()
