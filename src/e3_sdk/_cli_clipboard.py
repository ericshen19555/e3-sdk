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

"""Stdlib-only, POSIX-focused clipboard helpers, staging cache, and copy configuration."""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from e3_sdk.archive.paths import sanitize_filename

CLIPBOARD_TEXT_MAX_BYTES = 2 * 1024 * 1024  # 2 MiB
OSC52_MAX_BYTES = 74 * 1024  # 74 KiB raw UTF-8 before base64
CLIPBOARD_SUBPROCESS_TIMEOUT = 3.0
WSL_CLIPBOARD_SUBPROCESS_TIMEOUT = 5.0

_WSL_SET_CLIPBOARD_TEXT_PS = (
    "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
    "Set-Clipboard -Value ([Console]::In.ReadToEnd())"
)
_WSL_SET_CLIPBOARD_FILES_PS = (
    "Add-Type -AssemblyName System.Windows.Forms; "
    "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
    "$c = New-Object System.Collections.Specialized.StringCollection; "
    "while ($null -ne ($line = [Console]::In.ReadLine())) { "
    "if ($line -ne '') { [void]$c.Add($line) } }; "
    "if ($c.Count -gt 0) { [System.Windows.Forms.Clipboard]::SetFileDropList($c) }"
)

DEFAULT_COPY_MAX_MB = 50
DEFAULT_COPY_CACHE_MB = 256
CLIPBOARD_PROTECT_SECONDS = 300.0  # 5 minutes cross-instance protection TTL
CLIPBOARD_STALE_SECONDS = 24 * 3600.0  # 24 hours startup lazy GC TTL

_MACOS_COPY_FILES_JXA = (
    "ObjC.import('AppKit');"
    "function run(argv) {"
    " var pb = $.NSPasteboard.generalPasteboard;"
    " pb.clearContents;"
    " var urls = $.NSMutableArray.alloc.init;"
    " for (var i = 0; i < argv.length; i++) {"
    "  urls.addObject($.NSURL.fileURLWithPath(argv[i]));"
    " }"
    " if (!pb.writeObjects(urls)) { throw new Error('NSPasteboard writeObjects failed'); }"
    "}"
)


@dataclass(frozen=True)
class ClipboardResult:
    """Outcome of a clipboard copy attempt."""

    ok: bool
    backend: str  # "pbcopy" | "wl-copy" | "xclip" | "xsel" | "osascript" | "powershell.exe" | "clip.exe" | "osc52" | "none"
    message: str
    bytes_copied: int = 0


@dataclass(frozen=True)
class BrowseCopyConfig:
    """Resolved browse-mode copy, staging cache, and post-download settings."""

    max_file_mb: int = DEFAULT_COPY_MAX_MB
    cache_mb: int = DEFAULT_COPY_CACHE_MB
    text_default: str = "content"  # "content" | "file"
    ext_rules: Mapping[str, str] = field(default_factory=dict)
    copy_on_download: bool = True
    open_on_download: bool = False
    link_auto_expand: bool = False
    link_exit_on_open: bool = False
    browser_autologin: bool = True
    browser_autologin_cooldown: int = 1800
    open_file_default: str = "browser"  # "browser" | "local"

    @property
    def max_file_bytes(self) -> int:
        return max(1, int(self.max_file_mb)) * 1024 * 1024

    @property
    def cache_bytes(self) -> int:
        return max(1, int(self.cache_mb)) * 1024 * 1024


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    val = raw.strip().casefold()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


def _parse_positive_int(raw: str | None, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def parse_ext_rules(raw: str | None) -> dict[str, str]:
    """Parse comma-separated ``ext=mode`` rules (e.g. ``.md=content,pdf=file``)."""
    rules: dict[str, str] = {}
    if not raw:
        return rules
    for part in raw.split(","):
        item = part.strip()
        if not item or "=" not in item:
            continue
        ext_raw, mode_raw = item.split("=", 1)
        ext = ext_raw.strip().lower()
        mode = mode_raw.strip().lower()
        if not ext or mode not in ("content", "file"):
            continue
        if not ext.startswith("."):
            ext = f".{ext}"
        rules[ext] = mode
    return rules


def _coerce_toml_ext_rules(raw: Any) -> dict[str, str]:
    if isinstance(raw, dict):
        rules: dict[str, str] = {}
        for k, v in raw.items():
            ext = str(k).strip().lower()
            mode = str(v).strip().lower()
            if ext and mode in ("content", "file"):
                rules[ext if ext.startswith(".") else f".{ext}"] = mode
        return rules
    if isinstance(raw, str):
        return parse_ext_rules(raw)
    return {}


def load_browse_copy_config(
    *,
    toml_values: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> BrowseCopyConfig:
    """Resolve browse copy settings honoring ``environ > toml_values > default``."""
    proc = os.environ if environ is None else environ
    toml_map = {} if toml_values is None else toml_values

    def _get(toml_key: str, env_key: str) -> str | None:
        if env_key in proc and proc[env_key].strip() != "":
            return proc[env_key]
        if toml_key in toml_map and toml_map[toml_key] is not None:
            raw_toml = toml_map[toml_key]
            if isinstance(raw_toml, bool):
                return "1" if raw_toml else "0"
            text = str(raw_toml).strip()
            if text != "":
                return text
        return None

    text_default_raw = (_get("copy_text_default", "E3_COPY_TEXT_DEFAULT") or "content").strip().lower()
    text_default = text_default_raw if text_default_raw in ("content", "file") else "content"

    open_file_raw = (_get("open_file_default", "E3_OPEN_FILE_DEFAULT") or "browser").strip().lower()
    open_file_default = open_file_raw if open_file_raw in ("browser", "local") else "browser"

    # Merge config.toml rules first, then process-env rules so per-ext overrides compose cleanly.
    merged_rules: dict[str, str] = {}
    if "copy_ext_rules" in toml_map:
        merged_rules.update(_coerce_toml_ext_rules(toml_map["copy_ext_rules"]))
    if "E3_COPY_EXT_RULES" in proc:
        proc_raw = proc["E3_COPY_EXT_RULES"].strip()
        if not proc_raw:
            merged_rules = {}
        else:
            merged_rules.update(parse_ext_rules(proc_raw))

    return BrowseCopyConfig(
        max_file_mb=_parse_positive_int(_get("copy_max_mb", "E3_COPY_MAX_MB"), DEFAULT_COPY_MAX_MB),
        cache_mb=_parse_positive_int(_get("copy_cache_mb", "E3_COPY_CACHE_MB"), DEFAULT_COPY_CACHE_MB),
        text_default=text_default,
        ext_rules=merged_rules,
        copy_on_download=_parse_bool(_get("copy_on_download", "E3_COPY_ON_DOWNLOAD"), True),
        open_on_download=_parse_bool(_get("open_on_download", "E3_OPEN_ON_DOWNLOAD"), False),
        link_auto_expand=_parse_bool(_get("link_auto_expand", "E3_LINK_AUTO_EXPAND"), False),
        link_exit_on_open=_parse_bool(_get("link_exit_on_open", "E3_LINK_EXIT_ON_OPEN"), False),
        browser_autologin=_parse_bool(_get("browser_autologin", "E3_BROWSER_AUTOLOGIN"), True),
        browser_autologin_cooldown=max(
            360,
            _parse_positive_int(_get("browser_autologin_cooldown", "E3_BROWSER_AUTOLOGIN_COOLDOWN"), 1800),
        ),
        open_file_default=open_file_default,
    )


def default_clipboard_cache_dir() -> Path:
    """Return the persistent private staging directory for copied file refs."""
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
    return base / "e3-sdk" / "clipboard"


def default_open_cache_dir() -> Path:
    """Return the persistent private read-only staging directory for locally opened files."""
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
    return base / "e3-sdk" / "open"


def is_ssh_session(env: Mapping[str, str] | None = None) -> bool:
    """Return True when the environment indicates an SSH session."""
    env_map = os.environ if env is None else env
    return any(bool(env_map.get(name)) for name in ("SSH_TTY", "SSH_CLIENT", "SSH_CONNECTION"))


def is_wsl_session(
    env: Mapping[str, str] | None = None,
    *,
    platform: str | None = None,
) -> bool:
    """Return True when running on Linux inside WSL (based on environment variables)."""
    env_map = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    if plat != "linux":
        return False
    return bool(env_map.get("WSL_DISTRO_NAME") or env_map.get("WSL_INTEROP"))


def _ps_single_quote(value: str) -> str:
    """Escape *value* as a single-quoted PowerShell literal."""
    return "'" + value.replace("'", "''") + "'"


def _wsl_to_windows_path(
    path: Path,
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    """Convert a WSL Linux path to a Windows path via ``wslpath -w``."""
    if not which("wslpath"):
        return None
    try:
        proc = subprocess.run(
            ["wslpath", "-w", str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=CLIPBOARD_SUBPROCESS_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    converted = proc.stdout.strip()
    return converted or None


def detect_text_clipboard_command(
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[str, list[str]] | None:
    """Return ``(backend_name, argv)`` for a local POSIX/WSL text clipboard tool, or ``None``."""
    env_map = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    if plat == "darwin":
        return ("pbcopy", ["pbcopy"]) if which("pbcopy") else None
    if is_wsl_session(env_map, platform=plat):
        if which("powershell.exe"):
            return (
                "powershell.exe",
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    _WSL_SET_CLIPBOARD_TEXT_PS,
                ],
            )
        if which("clip.exe"):
            return ("clip.exe", ["clip.exe"])
    if env_map.get("WAYLAND_DISPLAY") and which("wl-copy"):
        return ("wl-copy", ["wl-copy"])
    if env_map.get("DISPLAY"):
        if which("xclip"):
            return ("xclip", ["xclip", "-selection", "clipboard"])
        if which("xsel"):
            return ("xsel", ["xsel", "--clipboard", "--input"])
    return None


def detect_file_clipboard_command(
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[str, list[str]] | None:
    """Return ``(backend_name, argv)`` for copying file refs on POSIX/WSL, or ``None``."""
    env_map = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    if plat == "darwin":
        if which("osascript"):
            return (
                "osascript",
                ["osascript", "-l", "JavaScript", "-e", _MACOS_COPY_FILES_JXA, "--"],
            )
        return None
    if is_wsl_session(env_map, platform=plat):
        if which("powershell.exe") and which("wslpath"):
            return (
                "powershell.exe",
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-STA",
                    "-Command",
                    _WSL_SET_CLIPBOARD_FILES_PS,
                ],
            )
    if env_map.get("WAYLAND_DISPLAY") and which("wl-copy"):
        return ("wl-copy", ["wl-copy", "--type", "text/uri-list"])
    if env_map.get("DISPLAY") and which("xclip"):
        return ("xclip", ["xclip", "-selection", "clipboard", "-t", "text/uri-list"])
    return None


def build_osc52_sequence(raw: bytes) -> str:
    """Build a standard OSC 52 clipboard write escape sequence for *raw* bytes."""
    encoded = base64.b64encode(raw).decode("ascii")
    return f"\x1b]52;c;{encoded}\x07"


def _run_clipboard_command(
    cmd: list[str],
    raw: bytes,
    *,
    timeout: float = CLIPBOARD_SUBPROCESS_TIMEOUT,
) -> tuple[bool, str | None]:
    """Feed *raw* bytes to a clipboard tool without hanging on forked holder processes.

    ``stdout`` and ``stderr`` are bound to ``DEVNULL`` rather than piped because
    selection holders like ``xclip`` and ``wl-copy`` fork a background daemon
    that inherits those file descriptors and would otherwise block EOF forever.
    """
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        return False, str(exc)

    try:
        assert proc.stdin is not None
        if raw:
            try:
                proc.stdin.write(raw)
            except BrokenPipeError as exc:
                proc.stdin.close()
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                return False, str(exc)
        proc.stdin.close()
        returncode = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        return False, "Clipboard command timed out."
    except OSError as exc:
        try:
            proc.kill()
            proc.wait()
        except OSError:
            pass
        return False, str(exc)

    if returncode != 0:
        return False, f"exit code {returncode}"
    return True, None


def copy_text(
    text: str,
    *,
    write_tty: Callable[[str], None] | None = None,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    max_bytes: int = CLIPBOARD_TEXT_MAX_BYTES,
    osc52_max_bytes: int = OSC52_MAX_BYTES,
) -> ClipboardResult:
    """Copy UTF-8 *text* to the system clipboard (native POSIX tool or OSC 52 fallback)."""
    raw = text.encode("utf-8")
    if not raw or not text.strip():
        return ClipboardResult(False, "none", "Nothing to copy.")
    if len(raw) > max_bytes:
        return ClipboardResult(
            False,
            "none",
            (
                f"Content too large for clipboard ({len(raw) // 1024} KB > {max_bytes // 1024} KB);"
                " press d to download."
            ),
        )

    env_map = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    ssh = is_ssh_session(env_map)

    if not ssh:
        detected = detect_text_clipboard_command(env=env_map, platform=plat, which=which)
        if detected is not None:
            name, cmd = detected
            timeout = (
                WSL_CLIPBOARD_SUBPROCESS_TIMEOUT
                if name == "powershell.exe"
                else CLIPBOARD_SUBPROCESS_TIMEOUT
            )
            ok, err = _run_clipboard_command(cmd, raw, timeout=timeout)
            if ok:
                return ClipboardResult(
                    True,
                    name,
                    f"Copied {len(raw):,} bytes ({name}).",
                    len(raw),
                )
            if write_tty is None:
                return ClipboardResult(
                    False,
                    name,
                    f"Clipboard copy failed ({name}): {err}",
                )

    if write_tty is not None:
        if len(raw) > osc52_max_bytes:
            return ClipboardResult(
                False,
                "osc52",
                (
                    f"Content exceeds {osc52_max_bytes // 1024} KB OSC 52 limit;"
                    " press d to download."
                ),
            )
        try:
            write_tty(build_osc52_sequence(raw))
        except OSError as exc:
            return ClipboardResult(False, "osc52", f"OSC 52 copy failed: {exc}")
        return ClipboardResult(
            True,
            "osc52",
            f"Copied {len(raw):,} bytes (OSC 52).",
            len(raw),
        )

    return ClipboardResult(
        False,
        "none",
        "No clipboard utility found (install wl-copy, xclip, or xsel).",
    )


def copy_files(
    paths: Sequence[Path],
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> ClipboardResult:
    """Copy local file/folder references to the POSIX system clipboard."""
    if not paths:
        return ClipboardResult(False, "none", "Nothing to copy.")
    env_map = os.environ if env is None else env
    if is_ssh_session(env_map):
        return ClipboardResult(
            False,
            "none",
            "File copy to clipboard is not supported over SSH; press d to download.",
        )

    plat = sys.platform if platform is None else platform
    detected = detect_file_clipboard_command(env=env_map, platform=plat, which=which)
    if detected is None:
        return ClipboardResult(
            False,
            "none",
            "File clipboard copy requires wl-copy or xclip (or osascript on macOS).",
        )

    resolved = [Path(p).resolve() for p in paths]
    name, cmd = detected
    if name == "osascript":
        ok, err = _run_clipboard_command(cmd + [str(p) for p in resolved], b"")
    elif name == "powershell.exe":
        win_paths: list[str] = []
        for p in resolved:
            converted = _wsl_to_windows_path(p, which=which)
            if converted is None:
                return ClipboardResult(
                    False,
                    name,
                    f"File copy failed ({name}): wslpath conversion failed.",
                )
            win_paths.append(converted)
        payload = ("\n".join(win_paths) + "\n").encode("utf-8")
        ok, err = _run_clipboard_command(cmd, payload, timeout=WSL_CLIPBOARD_SUBPROCESS_TIMEOUT)
    else:
        uri_payload = ("\r\n".join(p.as_uri() for p in resolved) + "\r\n").encode("utf-8")
        ok, err = _run_clipboard_command(cmd, uri_payload)

    if not ok:
        return ClipboardResult(False, name, f"File copy failed ({name}): {err}")

    label = resolved[0].name if len(resolved) == 1 else f"{len(resolved)} items"
    return ClipboardResult(True, name, f"Copied {label} ({name}).", len(resolved))


def open_path(
    path: Path,
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[bool, str]:
    """Open a local file or directory detached via macOS/WSL/Linux system opener."""
    target = Path(path).resolve()
    env_map = os.environ if env is None else env
    if is_ssh_session(env_map):
        return (False, "Skipped open (SSH session).")

    plat = sys.platform if platform is None else platform
    cmd: list[str] | None = None
    wsl = is_wsl_session(env_map, platform=plat)
    if plat == "darwin":
        cmd = ["open", str(target)] if which("open") else None
    else:
        if wsl:
            if which("wslview"):
                cmd = ["wslview", str(target)]
            elif which("wslpath") and (which("powershell.exe") or which("explorer.exe")):
                win_target = _wsl_to_windows_path(target, which=which)
                if win_target:
                    if which("powershell.exe"):
                        cmd = [
                            "powershell.exe",
                            "-NoProfile",
                            "-NonInteractive",
                            "-Command",
                            f"Start-Process -FilePath {_ps_single_quote(win_target)}",
                        ]
                    else:
                        cmd = ["explorer.exe", win_target]
        if cmd is None:
            if not (env_map.get("WAYLAND_DISPLAY") or env_map.get("DISPLAY")):
                if wsl:
                    return (
                        False,
                        "Skipped open (no wslview/powershell.exe/xdg-open command found).",
                    )
                return (False, "Skipped open (no display).")
            cmd = ["xdg-open", str(target)] if which("xdg-open") else None

    if cmd is None:
        return (False, "Skipped open (no open/xdg-open command found).")

    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        return (False, f"Open failed: {exc}")
    return (True, f"Opened {target.name}.")


_ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({"http", "https", "mailto"})


def open_url(
    url: str,
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> tuple[bool, str]:
    """Open an ``http(s)`` or ``mailto`` URL detached via macOS/WSL/Linux system opener."""
    clean_url = (url or "").strip()
    parsed = urlsplit(clean_url)
    scheme = parsed.scheme.casefold()
    if scheme not in _ALLOWED_URL_SCHEMES:
        return (False, f"Blocked unsupported URL scheme: {scheme or '(none)'}.")
    if scheme in ("http", "https") and not parsed.hostname:
        return (False, f"Blocked invalid {scheme} URL (missing host).")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean_url):
        return (False, "Blocked invalid URL (control characters).")

    env_map = os.environ if env is None else env
    if is_ssh_session(env_map):
        return (False, "Skipped open (SSH session). Press y to copy URL.")

    plat = sys.platform if platform is None else platform
    cmd: list[str] | None = None
    wsl = is_wsl_session(env_map, platform=plat)
    if plat == "darwin":
        cmd = ["open", clean_url] if which("open") else None
    else:
        if wsl:
            if which("wslview"):
                cmd = ["wslview", clean_url]
            elif which("powershell.exe"):
                cmd = [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    f"Start-Process -FilePath {_ps_single_quote(clean_url)}",
                ]
            elif which("explorer.exe"):
                cmd = ["explorer.exe", clean_url]
        if cmd is None:
            if not (env_map.get("WAYLAND_DISPLAY") or env_map.get("DISPLAY")):
                return (False, "Skipped open (no display). Press y to copy URL.")
            cmd = ["xdg-open", clean_url] if which("xdg-open") else None

    if cmd is None:
        return (False, "Skipped open (no open/xdg-open command found).")

    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        return (False, f"Open failed: {exc}")
    display_target = parsed.hostname or clean_url
    return (True, f"Opened {display_target}.")


@dataclass(frozen=True)
class StagingEntry:
    """Metadata describing one staged file inside :class:`ClipboardStagingCache`."""

    key: str
    entry_dir: Path
    file_path: Path
    size: int
    mtime: float
    protected: bool


class ClipboardStagingCache:
    """Persistent, private, LRU-bounded staging cache for copied file references.

    Each entry lives in ``<cache_dir>/<short-key>/<sanitized-filename>`` so
    pasting preserves the original filename while preventing cross-course
    collisions. Entries written in the current session or modified within
    ``protect_seconds`` (default 5 minutes, covering concurrent browser
    instances) are protected from silent eviction.
    """

    def __init__(
        self,
        *,
        cache_dir: Path | None = None,
        max_bytes: int = DEFAULT_COPY_CACHE_MB * 1024 * 1024,
        protect_seconds: float = CLIPBOARD_PROTECT_SECONDS,
        stale_seconds: float = CLIPBOARD_STALE_SECONDS,
        read_only: bool = False,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self._cache_dir = Path(cache_dir) if cache_dir is not None else default_clipboard_cache_dir()
        self._max_bytes = max(1, int(max_bytes))
        self._protect_seconds = max(0.0, float(protect_seconds))
        self._stale_seconds = max(0.0, float(stale_seconds))
        self._read_only = bool(read_only)
        self._now_fn = now_fn
        self._lock = threading.Lock()
        self._session_keys: set[str] = set()

    @property
    def cache_dir(self) -> Path:
        return self._cache_dir

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def entry_key(self, cache_key: str) -> str:
        return hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:20]

    def _ensure_dir_locked(self) -> Path:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(self._cache_dir, 0o700)
            except OSError:
                pass
        return self._cache_dir

    def _scan_entries_locked(self) -> list[StagingEntry]:
        if not self._cache_dir.exists():
            return []
        now = self._now_fn()
        entries: list[StagingEntry] = []
        try:
            subdirs = list(self._cache_dir.iterdir())
        except OSError:
            return []
        for entry_dir in subdirs:
            try:
                if not entry_dir.is_dir():
                    continue
                files = [
                    child
                    for child in entry_dir.iterdir()
                    if child.is_file() and not child.name.startswith(".")
                ]
            except OSError:
                continue
            if not files:
                continue
            file_path = max(files, key=lambda p: p.stat().st_mtime if p.exists() else 0.0)
            try:
                st = file_path.stat()
            except OSError:
                continue
            key = entry_dir.name
            protected = (key in self._session_keys) or ((now - st.st_mtime) < self._protect_seconds)
            entries.append(
                StagingEntry(
                    key=key,
                    entry_dir=entry_dir,
                    file_path=file_path,
                    size=st.st_size,
                    mtime=st.st_mtime,
                    protected=protected,
                )
            )
        entries.sort(key=lambda e: e.mtime)
        return entries

    def _make_writable(self, path: Path) -> None:
        if os.name == "posix":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass

    def _remove_entry_locked(self, entry: StagingEntry) -> None:
        if os.name == "posix":
            try:
                for child in entry.entry_dir.iterdir():
                    if child.is_file():
                        self._make_writable(child)
            except OSError:
                pass
        try:
            shutil.rmtree(entry.entry_dir, ignore_errors=True)
        except OSError:
            pass
        self._session_keys.discard(entry.key)

    def prune_stale(self) -> None:
        """Silently remove unprotected stale entries and trim above ``max_bytes``."""
        with self._lock:
            entries = self._scan_entries_locked()
            if not entries:
                return
            now = self._now_fn()
            total = sum(e.size for e in entries)
            kept: list[StagingEntry] = []
            for entry in entries:
                if not entry.protected and (now - entry.mtime) >= self._stale_seconds:
                    self._remove_entry_locked(entry)
                    total = max(0, total - entry.size)
                else:
                    kept.append(entry)
            for entry in kept:
                if total <= self._max_bytes:
                    break
                if entry.protected:
                    continue
                self._remove_entry_locked(entry)
                total = max(0, total - entry.size)

    def get_existing(self, cache_key: str, filename: str) -> Path | None:
        """Return an already-staged path if present, touching its mtime and protecting it."""
        key = self.entry_key(cache_key)
        safe_name = sanitize_filename(filename or "file")
        with self._lock:
            path = self._cache_dir / key / safe_name
            if not path.is_file():
                return None
            now = self._now_fn()
            try:
                os.utime(path, (now, now))
            except OSError:
                pass
            self._session_keys.add(key)
            return path

    def _plan_evictions_locked(
        self,
        incoming_bytes: int,
        *,
        keep_key: str | None = None,
    ) -> tuple[list[StagingEntry], list[StagingEntry]]:
        entries = [e for e in self._scan_entries_locked() if e.key != keep_key]
        total = sum(e.size for e in entries)
        if total + incoming_bytes <= self._max_bytes:
            return ([], [])

        unprotected_evict: list[StagingEntry] = []
        protected_evict: list[StagingEntry] = []

        for entry in entries:
            if total + incoming_bytes <= self._max_bytes:
                break
            if not entry.protected:
                unprotected_evict.append(entry)
                total = max(0, total - entry.size)

        for entry in entries:
            if total + incoming_bytes <= self._max_bytes:
                break
            if entry.protected:
                protected_evict.append(entry)
                total = max(0, total - entry.size)

        return (unprotected_evict, protected_evict)

    def plan_evictions(
        self,
        incoming_bytes: int,
        *,
        cache_key: str | None = None,
    ) -> tuple[list[StagingEntry], list[StagingEntry]]:
        """Return ``(unprotected_to_evict, protected_to_evict)`` for *incoming_bytes*."""
        keep_key = self.entry_key(cache_key) if cache_key is not None else None
        with self._lock:
            return self._plan_evictions_locked(incoming_bytes, keep_key=keep_key)

    def _write_staged_locked(
        self,
        *,
        key: str,
        filename: str,
        incoming_bytes: int,
        writer: Callable[[Path], Any],
        allow_evict_protected: bool,
    ) -> tuple[Path | None, list[StagingEntry]]:
        unprotected, protected = self._plan_evictions_locked(incoming_bytes, keep_key=key)
        if protected and not allow_evict_protected:
            return (None, protected)

        for entry in unprotected:
            self._remove_entry_locked(entry)
        if allow_evict_protected:
            for entry in protected:
                self._remove_entry_locked(entry)

        base_dir = self._ensure_dir_locked()
        entry_dir = base_dir / key
        entry_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            try:
                os.chmod(entry_dir, 0o700)
            except OSError:
                pass

        safe_name = sanitize_filename(filename or "file")
        dest = entry_dir / safe_name
        tmp_path = entry_dir / f".tmp.{threading.get_ident()}"
        try:
            writer(tmp_path)
            if dest.exists():
                self._make_writable(dest)
            os.replace(tmp_path, dest)
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

        now = self._now_fn()
        try:
            os.utime(dest, (now, now))
        except OSError:
            pass

        if self._read_only and os.name == "posix":
            try:
                os.chmod(dest, 0o444)
            except OSError:
                pass

        # Remove any stale sibling file left under the same entry key after a rename.
        try:
            for child in entry_dir.iterdir():
                if child != dest and child.is_file() and not child.name.startswith("."):
                    self._make_writable(child)
                    child.unlink(missing_ok=True)
        except OSError:
            pass

        self._session_keys.add(key)
        return (dest, [])

    def stage_bytes(
        self,
        data: bytes,
        *,
        cache_key: str,
        filename: str,
        allow_evict_protected: bool = False,
    ) -> tuple[Path | None, list[StagingEntry]]:
        """Atomically stage *data* into ``<cache_dir>/<key>/<sanitized-filename>``."""
        key = self.entry_key(cache_key)
        with self._lock:
            return self._write_staged_locked(
                key=key,
                filename=filename,
                incoming_bytes=len(data),
                writer=lambda tmp: tmp.write_bytes(data),
                allow_evict_protected=allow_evict_protected,
            )

    def stage_from_file(
        self,
        src_path: Path,
        *,
        cache_key: str,
        filename: str,
        allow_evict_protected: bool = False,
    ) -> tuple[Path | None, list[StagingEntry]]:
        """Copy *src_path* atomically into the staging cache (avoiding cross-FS hardlinks)."""
        size = src_path.stat().st_size
        key = self.entry_key(cache_key)
        with self._lock:
            return self._write_staged_locked(
                key=key,
                filename=filename,
                incoming_bytes=size,
                writer=lambda tmp: shutil.copyfile(src_path, tmp),
                allow_evict_protected=allow_evict_protected,
            )
