# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0.

"""Unit tests for e3 update and non-blocking Git Smart HTTP update checks."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import requests

from e3_sdk import _cli_browser, _cli_update, cli
from e3_sdk._cli_vfs import VfsNode
from e3_sdk.core.errors import E3Error

LOCAL_SHA = "a" * 40
REMOTE_SHA = "b" * 40
TAG_SHA = "c" * 40
TAG_PEELED_SHA = "d" * 40
OTHER_SHA = "e" * 40


def _pkt(line: bytes) -> bytes:
    return f"{len(line) + 4:04x}".encode("ascii") + line


def _build_ref_advertisement(entries: list[tuple[str, str]], *, head_caps: str = "symref=HEAD:refs/heads/main") -> bytes:
    parts = [_pkt(b"# service=git-upload-pack\n"), b"0000"]
    for idx, (sha, ref) in enumerate(entries):
        if idx == 0:
            parts.append(_pkt(f"{sha} {ref}\x00{head_caps}\n".encode("utf-8")))
        else:
            parts.append(_pkt(f"{sha} {ref}\n".encode("utf-8")))
    parts.append(b"0000")
    return b"".join(parts)


class _FakeResponse:
    def __init__(self, content: bytes, status_code: int = 200) -> None:
        self.content = content
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class _FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, dict[str, str], float]] = []

    def get(self, url: str, *, headers: dict[str, str], timeout: float) -> _FakeResponse:
        self.calls.append((url, headers, timeout))
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeDist:
    def __init__(self, version: str, direct_url: dict[str, Any] | None) -> None:
        self.version = version
        self._direct_url = direct_url

    def read_text(self, filename: str) -> str | None:
        if filename == "direct_url.json" and self._direct_url is not None:
            return json.dumps(self._direct_url)
        return None


def _git_info(
    *,
    commit_id: str = LOCAL_SHA,
    requested_revision: str | None = None,
    repo_url: str = "https://github.com/ericshen19555/e3-sdk.git",
) -> _cli_update.InstallInfo:
    return _cli_update.InstallInfo(
        version="0.1.0",
        install_kind="git",
        repo_url=repo_url,
        commit_id=commit_id,
        requested_revision=requested_revision,
    )


def test_parse_pkt_line_refs_valid_and_malformed() -> None:
    payload = _build_ref_advertisement(
        [
            (REMOTE_SHA, "HEAD"),
            (REMOTE_SHA, "refs/heads/main"),
            (TAG_SHA, "refs/tags/v0.2.0"),
            (TAG_PEELED_SHA, "refs/tags/v0.2.0^{}"),
        ]
    )
    refs = _cli_update.parse_pkt_line_refs(payload)
    assert refs == {
        "HEAD": REMOTE_SHA,
        "refs/heads/main": REMOTE_SHA,
        "refs/tags/v0.2.0": TAG_SHA,
        "refs/tags/v0.2.0^{}": TAG_PEELED_SHA,
    }

    # Malformed length or truncated frame stops cleanly without raising.
    truncated = _pkt(f"{REMOTE_SHA} HEAD\n".encode("utf-8")) + b"zzzz"
    assert _cli_update.parse_pkt_line_refs(truncated) == {"HEAD": REMOTE_SHA}
    short_frame = _pkt(f"{REMOTE_SHA} HEAD\n".encode("utf-8")) + b"00ffabc"
    assert _cli_update.parse_pkt_line_refs(short_frame) == {"HEAD": REMOTE_SHA}


def test_resolve_target_ref_variants() -> None:
    refs = {
        "HEAD": REMOTE_SHA,
        "refs/heads/main": REMOTE_SHA,
        "refs/heads/dev": OTHER_SHA,
        "refs/tags/v0.2.0": TAG_SHA,
        "refs/tags/v0.2.0^{}": TAG_PEELED_SHA,
        "refs/tags/v0.1.0": LOCAL_SHA,
    }
    assert _cli_update.resolve_target_ref(refs, None) == ("HEAD", REMOTE_SHA)
    assert _cli_update.resolve_target_ref(refs, "dev") == ("refs/heads/dev", OTHER_SHA)
    assert _cli_update.resolve_target_ref(refs, "v0.2.0") == ("refs/tags/v0.2.0^{}", TAG_PEELED_SHA)
    assert _cli_update.resolve_target_ref(refs, "v0.1.0") == ("refs/tags/v0.1.0", LOCAL_SHA)
    assert _cli_update.resolve_target_ref(refs, "refs/heads/main") == ("refs/heads/main", REMOTE_SHA)
    # Pinned commit SHA must not trigger update checks.
    assert _cli_update.resolve_target_ref(refs, LOCAL_SHA) is None


def test_detect_install_info_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        importlib.metadata,
        "distribution",
        lambda _name: _FakeDist(
            "0.1.0",
            {
                "url": "https://github.com/ericshen19555/e3-sdk.git",
                "vcs_info": {
                    "vcs": "git",
                    "commit_id": LOCAL_SHA,
                    "requested_revision": "main",
                },
            },
        ),
    )
    info = _cli_update.detect_install_info()
    assert info.install_kind == "git"
    assert info.commit_id == LOCAL_SHA
    assert info.requested_revision == "main"

    monkeypatch.setattr(
        importlib.metadata,
        "distribution",
        lambda _name: _FakeDist(
            "0.1.0",
            {"url": "file:///tmp/e3-sdk", "dir_info": {"editable": True}},
        ),
    )
    assert _cli_update.detect_install_info().install_kind == "editable"

    monkeypatch.setattr(
        importlib.metadata,
        "distribution",
        lambda _name: _FakeDist("0.1.0", None),
    )
    assert _cli_update.detect_install_info().install_kind == "other"

    def _missing(_name: str) -> Any:
        raise importlib.metadata.PackageNotFoundError("e3-sdk")

    monkeypatch.setattr(importlib.metadata, "distribution", _missing)
    assert _cli_update.detect_install_info().install_kind == "other"


def test_check_for_update_cache_ttl_backoff_and_invalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_path = tmp_path / "update-check.json"
    info = _git_info(commit_id=LOCAL_SHA)
    payload = _build_ref_advertisement([(REMOTE_SHA, "HEAD"), (REMOTE_SHA, "refs/heads/main")])
    session = _FakeSession([_FakeResponse(payload), _FakeResponse(payload)])

    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(_cli_update.time, "time", lambda: clock["now"])

    # First check fetches from remote and populates cache.
    status = _cli_update.check_for_update(
        install_info=info,
        cache_path=cache_path,
        session=session,  # type: ignore[arg-type]
    )
    assert status is not None
    assert status.update_available is True
    assert status.from_cache is False
    assert len(session.calls) == 1
    assert session.calls[0][0] == "https://github.com/ericshen19555/e3-sdk.git/info/refs?service=git-upload-pack"

    # Second check within 24h hits cache without HTTP call.
    clock["now"] += 3600.0
    cached = _cli_update.check_for_update(
        install_info=info,
        cache_path=cache_path,
        session=session,  # type: ignore[arg-type]
    )
    assert cached is not None
    assert cached.from_cache is True
    assert cached.update_available is True
    assert len(session.calls) == 1

    # Expired cache (>24h) refreshes from remote.
    clock["now"] += _cli_update.CHECK_TTL_SECONDS
    refreshed = _cli_update.check_for_update(
        install_info=info,
        cache_path=cache_path,
        session=session,  # type: ignore[arg-type]
    )
    assert refreshed is not None
    assert refreshed.from_cache is False
    assert len(session.calls) == 2

    # Changed local_commit invalidates cache immediately.
    upgraded_info = _git_info(commit_id=REMOTE_SHA)
    cached_after_upgrade, is_fresh = _cli_update.get_cached_update_status(
        upgraded_info,
        cache_path=cache_path,
        now=clock["now"],
    )
    assert cached_after_upgrade is None
    assert is_fresh is False

    # Network failure writes backoff cache and suppresses retries within 3h.
    fail_cache = tmp_path / "fail-cache.json"
    fail_session = _FakeSession([requests.ConnectionError("offline"), _FakeResponse(payload)])
    clock["now"] = 2_000_000.0
    assert (
        _cli_update.check_for_update(
            install_info=info,
            cache_path=fail_cache,
            session=fail_session,  # type: ignore[arg-type]
        )
        is None
    )
    assert len(fail_session.calls) == 1

    clock["now"] += 600.0
    assert (
        _cli_update.check_for_update(
            install_info=info,
            cache_path=fail_cache,
            session=fail_session,  # type: ignore[arg-type]
        )
        is None
    )
    assert len(fail_session.calls) == 1

    clock["now"] += _cli_update.ERROR_BACKOFF_SECONDS
    recovered = _cli_update.check_for_update(
        install_info=info,
        cache_path=fail_cache,
        session=fail_session,  # type: ignore[arg-type]
    )
    assert recovered is not None
    assert recovered.update_available is True
    assert len(fail_session.calls) == 2


@pytest.mark.parametrize(
    ("env", "ns_kwargs", "stderr_isatty", "expected"),
    [
        ({}, {"command": "get"}, True, True),
        ({}, {"command": "open"}, True, True),
        ({}, {"command": "get"}, False, False),
        ({"E3_NO_UPDATE_CHECK": "1"}, {"command": "get"}, True, False),
        ({"E3_NO_INPUT": "1"}, {"command": "get"}, True, False),
        ({}, {"command": "get", "no_input": True}, True, False),
        ({}, {"command": "get", "json": True}, True, False),
        ({}, {"command": "archive", "quiet": True}, True, False),
        ({}, {"command": "login", "print_token": True}, True, False),
        ({}, {"command": "update"}, True, False),
        ({}, {"command": "schedule"}, True, False),
        ({}, {"command": "completion"}, True, False),
    ],
)
def test_should_check_updates(
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    ns_kwargs: dict[str, Any],
    stderr_isatty: bool,
    expected: bool,
) -> None:
    monkeypatch.delenv("E3_NO_UPDATE_CHECK", raising=False)
    monkeypatch.delenv("E3_NO_INPUT", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    args = argparse.Namespace(**ns_kwargs)
    assert _cli_update.should_check_updates(args, stderr_isatty=stderr_isatty) is expected


def test_should_check_updates_respects_config_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("E3_NO_UPDATE_CHECK", raising=False)
    monkeypatch.delenv("E3_NO_INPUT", raising=False)
    args = argparse.Namespace(command="get")
    assert _cli_update.should_check_updates(args, stderr_isatty=True, config_check=True) is True
    assert _cli_update.should_check_updates(args, stderr_isatty=True, config_check=False) is False
    monkeypatch.setenv("E3_NO_UPDATE_CHECK", "1")
    assert _cli_update.should_check_updates(args, stderr_isatty=True, config_check=True) is False


def test_cli_update_check_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(
        importlib.metadata,
        "distribution",
        lambda _name: _FakeDist(
            "0.1.0",
            {
                "url": "https://github.com/ericshen19555/e3-sdk.git",
                "vcs_info": {"vcs": "git", "commit_id": LOCAL_SHA},
            },
        ),
    )

    payload_new = _build_ref_advertisement([(REMOTE_SHA, "HEAD")])
    monkeypatch.setattr(requests, "get", lambda *a, **kw: _FakeResponse(payload_new))
    assert cli.main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert LOCAL_SHA[:7] in out and REMOTE_SHA[:7] in out

    assert cli.main(["update", "--check", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["update_available"] is True
    assert data["local_commit"] == LOCAL_SHA
    assert data["remote_commit"] == REMOTE_SHA

    payload_same = _build_ref_advertisement([(LOCAL_SHA, "HEAD")])
    monkeypatch.setattr(requests, "get", lambda *a, **kw: _FakeResponse(payload_same))
    assert cli.main(["update", "--check"]) == 0
    assert "up to date" in capsys.readouterr().out.lower()

    # Editable install reports git pull guidance.
    monkeypatch.setattr(
        importlib.metadata,
        "distribution",
        lambda _name: _FakeDist("0.1.0", {"url": "file:///repo", "dir_info": {"editable": True}}),
    )
    assert cli.main(["update", "--check"]) == 0
    assert "git pull && uv sync" in capsys.readouterr().out


def test_cli_update_upgrade_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    cache_path = _cli_update.default_update_cache_path()
    _cli_update.write_update_cache({"ok": True, "remote_commit": REMOTE_SHA}, cache_path)
    assert cache_path.exists()

    monkeypatch.setattr(
        importlib.metadata,
        "distribution",
        lambda _name: _FakeDist(
            "0.1.0",
            {
                "url": "https://github.com/ericshen19555/e3-sdk.git",
                "vcs_info": {"vcs": "git", "commit_id": LOCAL_SHA},
            },
        ),
    )
    monkeypatch.setattr(_cli_update.shutil, "which", lambda _cmd: "/usr/bin/uv")

    recorded: list[list[str]] = []

    def _fake_run(cmd: list[str], check: bool = False) -> subprocess.CompletedProcess[bytes]:
        recorded.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode=0)

    monkeypatch.setattr(subprocess, "run", _fake_run)

    # Default upgrade invokes `uv tool upgrade e3-sdk` and clears cache.
    assert cli.main(["update"]) == 0
    assert recorded[-1] == ["/usr/bin/uv", "tool", "upgrade", "e3-sdk"]
    assert not cache_path.exists()

    # --ref and --reinstall invoke `uv tool install --upgrade --reinstall`.
    assert cli.main(["update", "--ref", "v0.2.0", "--reinstall"]) == 0
    assert recorded[-1] == [
        "/usr/bin/uv",
        "tool",
        "install",
        "--upgrade",
        "--reinstall",
        "e3-sdk[cli] @ git+https://github.com/ericshen19555/e3-sdk.git@v0.2.0",
    ]

    # Editable install prints guidance without invoking uv.
    prev_len = len(recorded)
    monkeypatch.setattr(
        importlib.metadata,
        "distribution",
        lambda _name: _FakeDist("0.1.0", {"url": "file:///repo", "dir_info": {"editable": True}}),
    )
    assert cli.main(["update"]) == 0
    assert len(recorded) == prev_len
    assert "git pull && uv sync" in capsys.readouterr().err

    # Missing uv returns exit code 1.
    monkeypatch.setattr(
        importlib.metadata,
        "distribution",
        lambda _name: _FakeDist(
            "0.1.0",
            {
                "url": "https://github.com/ericshen19555/e3-sdk.git",
                "vcs_info": {"vcs": "git", "commit_id": LOCAL_SHA},
            },
        ),
    )
    monkeypatch.setattr(_cli_update.shutil, "which", lambda _cmd: None)
    assert cli.main(["update"]) == 1
    assert "'uv' was not found" in capsys.readouterr().err


def test_tui_header_renders_update_badge() -> None:
    root = VfsNode(id="root", label="E3", kind="dir", children_loader=lambda: [])
    state = _cli_browser.BrowserState(root=root, update_notice="[update: e3 update]")
    if _cli_browser.HAS_RICH:
        console = _cli_browser.Console(markup=False, highlight=False, force_terminal=False)
        res = _cli_browser._build_frame_rows(state, console, size=(90, 24))
        rows = res.rows
        assert "[update: e3 update]" in rows[1]
        narrow_rows = _cli_browser._build_frame_rows(state, console, size=(48, 24)).rows
        assert "[update: e3 update]" not in narrow_rows[1]
