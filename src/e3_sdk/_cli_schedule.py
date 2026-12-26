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

"""Cross-platform local scheduler management for periodic ``e3 archive`` runs."""

from __future__ import annotations

import plistlib
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from e3_sdk._cli_ui import render_message
from e3_sdk.core.errors import E3Error

_INTERVAL_RE = re.compile(r"^\s*(\d+)\s*([mhd]?)\s*$", re.IGNORECASE)
_MIN_INTERVAL_MINUTES = 5
_MAX_INTERVAL_MINUTES = 10080  # 7 days

_SYSTEMD_SERVICE_NAME = "e3-archive.service"
_SYSTEMD_TIMER_NAME = "e3-archive.timer"
_LAUNCHD_LABEL = "com.e3sdk.archive"
_WINDOWS_TASK_NAME = "e3-sdk-archive"


def parse_interval_minutes(spec: str) -> int:
    """Parse an interval string (``30m``, ``2h``, ``1d``, or bare minutes) into minutes."""
    match = _INTERVAL_RE.match(spec)
    if not match:
        raise E3Error(
            f"Invalid interval {spec!r}. Use formats like '30m', '2h', '1d', or minutes."
        )
    value = int(match.group(1))
    unit = (match.group(2) or "m").lower()
    multiplier = {"m": 1, "h": 60, "d": 1440}[unit]
    minutes = value * multiplier
    if minutes < _MIN_INTERVAL_MINUTES or minutes > _MAX_INTERVAL_MINUTES:
        raise E3Error(
            f"Interval must be between {_MIN_INTERVAL_MINUTES}m and 7d (got {spec!r})."
        )
    return minutes


def resolve_e3_executable() -> str:
    """Return the absolute path to the ``e3`` executable."""
    found = shutil.which("e3")
    if found:
        return str(Path(found).resolve())
    argv0 = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
    if argv0 is not None and argv0.exists() and argv0.stem == "e3":
        return str(argv0)
    raise E3Error(
        "Could not locate the 'e3' executable on PATH. "
        "Install globally with: uv tool install \"git+https://github.com/ericshen19555/e3-sdk.git[cli]\""
    )


def build_archive_command(
    e3_bin: str,
    *,
    config_path: Path | None = None,
    env_file: Path | None = None,
) -> list[str]:
    """Build the non-interactive command line invoked by the OS scheduler."""
    cmd = [e3_bin, "archive", "--yes", "--quiet"]
    if config_path is not None:
        cmd.extend(["--config", str(config_path.expanduser().resolve())])
    if env_file is not None:
        cmd.extend(["--env-file", str(env_file.expanduser().resolve())])
    return cmd


def _cron_expression(minutes: int) -> str:
    if minutes < 60:
        return f"*/{minutes} * * * *"
    if minutes % 1440 == 0:
        days = minutes // 1440
        return "0 3 * * *" if days == 1 else f"0 3 */{days} * *"
    hours = max(1, minutes // 60)
    return f"0 */{hours} * * *"


def _systemd_unit_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


def _launchd_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{_LAUNCHD_LABEL}.plist"


def _render_systemd_service(cmd: list[str]) -> str:
    exec_start = shlex.join(cmd)
    return (
        "[Unit]\n"
        "Description=Sync E3 course archive\n"
        "After=network-online.target\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={exec_start}\n"
    )


def _render_systemd_timer(minutes: int) -> str:
    return (
        "[Unit]\n"
        "Description=Periodic E3 course archive timer\n"
        "\n"
        "[Timer]\n"
        "OnBootSec=3min\n"
        f"OnUnitActiveSec={minutes}min\n"
        "Persistent=true\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def _windows_schedule_flags(minutes: int) -> list[str]:
    if minutes <= 1439:
        return ["/SC", "MINUTE", "/MO", str(minutes)]
    if minutes % 1440 == 0:
        return ["/SC", "DAILY", "/MO", str(minutes // 1440)]
    return ["/SC", "HOURLY", "/MO", str(max(1, minutes // 60))]


def _install_linux(cmd: list[str], minutes: int) -> int:
    unit_dir = _systemd_unit_dir()
    unit_dir.mkdir(parents=True, exist_ok=True)
    service_path = unit_dir / _SYSTEMD_SERVICE_NAME
    timer_path = unit_dir / _SYSTEMD_TIMER_NAME
    service_path.write_text(_render_systemd_service(cmd), encoding="utf-8")
    timer_path.write_text(_render_systemd_timer(minutes), encoding="utf-8")

    cron_line = f"{_cron_expression(minutes)} {shlex.join(cmd)}"
    if not shutil.which("systemctl"):
        render_message(
            f"Wrote systemd unit files to {unit_dir}, but 'systemctl' was not found. "
            f"You can add this crontab entry instead:\n  {cron_line}",
            level="warning",
        )
        return 0

    reload_proc = subprocess.run(
        ["systemctl", "--user", "daemon-reload"],
        capture_output=True,
        text=True,
        check=False,
    )
    enable_proc = subprocess.run(
        ["systemctl", "--user", "enable", "--now", _SYSTEMD_TIMER_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    if reload_proc.returncode != 0 or enable_proc.returncode != 0:
        detail = (enable_proc.stderr or reload_proc.stderr or "").strip()
        render_message(
            f"Wrote unit files to {unit_dir}, but enabling the timer failed"
            f"{f': {detail}' if detail else ''}. "
            f"Fallback crontab entry:\n  {cron_line}",
            level="warning",
        )
        return 0

    render_message(
        f"Installed and enabled {_SYSTEMD_TIMER_NAME} (every {minutes}m) in {unit_dir}.",
        level="success",
    )
    return 0


def _status_linux() -> int:
    unit_dir = _systemd_unit_dir()
    service_path = unit_dir / _SYSTEMD_SERVICE_NAME
    timer_path = unit_dir / _SYSTEMD_TIMER_NAME
    if not service_path.exists() and not timer_path.exists():
        print("Schedule: not installed (systemd user timer not found)")
        return 0
    print(f"Scheduler: systemd --user")
    print(f"Service: {service_path}")
    print(f"Timer: {timer_path}")
    if shutil.which("systemctl"):
        enabled = subprocess.run(
            ["systemctl", "--user", "is-enabled", _SYSTEMD_TIMER_NAME],
            capture_output=True,
            text=True,
            check=False,
        )
        active = subprocess.run(
            ["systemctl", "--user", "is-active", _SYSTEMD_TIMER_NAME],
            capture_output=True,
            text=True,
            check=False,
        )
        print(f"Enabled: {(enabled.stdout or enabled.stderr).strip() or 'unknown'}")
        print(f"Active: {(active.stdout or active.stderr).strip() or 'unknown'}")
    else:
        print("systemctl: unavailable")
    return 0


def _uninstall_linux() -> int:
    unit_dir = _systemd_unit_dir()
    service_path = unit_dir / _SYSTEMD_SERVICE_NAME
    timer_path = unit_dir / _SYSTEMD_TIMER_NAME
    if shutil.which("systemctl"):
        subprocess.run(
            ["systemctl", "--user", "disable", "--now", _SYSTEMD_TIMER_NAME],
            capture_output=True,
            text=True,
            check=False,
        )
    removed = False
    for path in (timer_path, service_path):
        if path.exists():
            path.unlink()
            removed = True
    if shutil.which("systemctl"):
        subprocess.run(
            ["systemctl", "--user", "daemon-reload"],
            capture_output=True,
            text=True,
            check=False,
        )
    if removed:
        render_message(f"Removed systemd schedule files from {unit_dir}.", level="success")
    else:
        render_message("No systemd schedule was installed.", level="note")
    return 0


def _install_macos(cmd: list[str], minutes: int) -> int:
    plist_path = _launchd_plist_path()
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    log_path = Path.home() / "Library" / "Logs" / "e3-archive.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": _LAUNCHD_LABEL,
        "ProgramArguments": cmd,
        "StartInterval": minutes * 60,
        "RunAtLoad": True,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }
    plist_path.write_bytes(plistlib.dumps(payload))

    subprocess.run(
        ["launchctl", "unload", str(plist_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    load_proc = subprocess.run(
        ["launchctl", "load", "-w", str(plist_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if load_proc.returncode != 0:
        detail = (load_proc.stderr or load_proc.stdout or "").strip()
        raise E3Error(f"Failed to load launchd agent {plist_path}: {detail}")

    render_message(
        f"Installed and loaded {_LAUNCHD_LABEL} (every {minutes}m) at {plist_path}.",
        level="success",
    )
    return 0


def _status_macos() -> int:
    plist_path = _launchd_plist_path()
    if not plist_path.exists():
        print("Schedule: not installed (launchd plist not found)")
        return 0
    print("Scheduler: launchd")
    print(f"Plist: {plist_path}")
    proc = subprocess.run(
        ["launchctl", "list", _LAUNCHD_LABEL],
        capture_output=True,
        text=True,
        check=False,
    )
    print(f"Loaded: {'yes' if proc.returncode == 0 else 'no'}")
    return 0


def _uninstall_macos() -> int:
    plist_path = _launchd_plist_path()
    if not plist_path.exists():
        render_message("No launchd schedule was installed.", level="note")
        return 0
    subprocess.run(
        ["launchctl", "unload", "-w", str(plist_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    plist_path.unlink(missing_ok=True)
    render_message(f"Removed launchd agent {plist_path}.", level="success")
    return 0


def _install_windows(cmd: list[str], minutes: int) -> int:
    tr_cmd = subprocess.list2cmdline(cmd)
    schtasks_cmd = [
        "schtasks",
        "/Create",
        "/F",
        *_windows_schedule_flags(minutes),
        "/TN",
        _WINDOWS_TASK_NAME,
        "/TR",
        tr_cmd,
    ]
    proc = subprocess.run(schtasks_cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise E3Error(f"Failed to register Windows scheduled task: {detail}")
    render_message(
        f"Installed Windows scheduled task '{_WINDOWS_TASK_NAME}' (every {minutes}m).",
        level="success",
    )
    return 0


def _status_windows() -> int:
    proc = subprocess.run(
        ["schtasks", "/Query", "/TN", _WINDOWS_TASK_NAME, "/FO", "LIST"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        print("Schedule: not installed (Windows scheduled task not found)")
        return 0
    print("Scheduler: Task Scheduler (schtasks)")
    print(proc.stdout.strip())
    return 0


def _uninstall_windows() -> int:
    proc = subprocess.run(
        ["schtasks", "/Delete", "/F", "/TN", _WINDOWS_TASK_NAME],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        render_message("No Windows scheduled task was installed.", level="note")
        return 0
    render_message(f"Removed Windows scheduled task '{_WINDOWS_TASK_NAME}'.", level="success")
    return 0


def install_schedule(
    *,
    every: str = "30m",
    config_path: Path | None = None,
    env_file: Path | None = None,
    e3_bin: str | None = None,
    platform: str | None = None,
) -> int:
    """Install a periodic background archive sync job for the current OS."""
    minutes = parse_interval_minutes(every)
    executable = e3_bin or resolve_e3_executable()
    cmd = build_archive_command(executable, config_path=config_path, env_file=env_file)
    target = platform or sys.platform

    if target.startswith("linux"):
        return _install_linux(cmd, minutes)
    if target == "darwin":
        return _install_macos(cmd, minutes)
    if target == "win32":
        return _install_windows(cmd, minutes)
    raise E3Error(f"Unsupported platform for automatic scheduling: {target!r}")


def schedule_status(*, platform: str | None = None) -> int:
    """Print the current OS scheduler state for ``e3-sdk``."""
    target = platform or sys.platform
    if target.startswith("linux"):
        return _status_linux()
    if target == "darwin":
        return _status_macos()
    if target == "win32":
        return _status_windows()
    raise E3Error(f"Unsupported platform for automatic scheduling: {target!r}")


def uninstall_schedule(*, platform: str | None = None) -> int:
    """Remove the installed OS schedule for ``e3-sdk``."""
    target = platform or sys.platform
    if target.startswith("linux"):
        return _uninstall_linux()
    if target == "darwin":
        return _uninstall_macos()
    if target == "win32":
        return _uninstall_windows()
    raise E3Error(f"Unsupported platform for automatic scheduling: {target!r}")
