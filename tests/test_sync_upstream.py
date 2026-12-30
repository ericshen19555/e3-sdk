"""Tests for scripts/sync_upstream.py."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import urllib.error
from email.message import Message
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "sync_upstream.py"

_SPEC = importlib.util.spec_from_file_location("sync_upstream", SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
sync_upstream = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sync_upstream)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> str:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "sites.ts").write_text("export const sites = [];\n", encoding="utf-8")
    (repo / "api.ts").write_text("export const api = 1;\n", encoding="utf-8")
    (repo / "other.txt").write_text("initial\n", encoding="utf-8")
    _git(repo, "add", "sites.ts", "api.ts", "other.txt")
    _git(repo, "commit", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def test_check_upstream_missing_pinned_commit_returns_error(tmp_path: Path, capsys) -> None:
    _init_repo(tmp_path)
    missing = "0" * 40
    manifest = {
        "pinned_commit": missing,
        "data_files": [{"upstream": "sites.ts"}],
        "adapted_files": [{"upstream": "api.ts"}],
    }

    for strict in (False, True):
        rc = sync_upstream.check_upstream(manifest, tmp_path, strict=strict)
        captured = capsys.readouterr()
        assert rc == 1
        assert "git diff failed for sites.ts" in captured.err
        assert "no tracked whitelist files changed" not in captured.out


def test_check_upstream_missing_pinned_commit_empty_whitelist_returns_error(
    tmp_path: Path, capsys
) -> None:
    _init_repo(tmp_path)
    manifest = {
        "pinned_commit": "0" * 40,
        "data_files": [],
        "adapted_files": [],
    }

    rc = sync_upstream.check_upstream(manifest, tmp_path, strict=True)
    captured = capsys.readouterr()
    assert rc == 1
    assert "git log failed" in captured.err
    assert "no tracked whitelist files changed" not in captured.out


def test_check_upstream_no_whitelist_changes_returns_zero(tmp_path: Path, capsys) -> None:
    pinned = _init_repo(tmp_path)
    (tmp_path / "other.txt").write_text("updated\n", encoding="utf-8")
    _git(tmp_path, "add", "other.txt")
    _git(tmp_path, "commit", "-m", "update unrelated file")

    manifest = {
        "pinned_commit": pinned,
        "data_files": [{"upstream": "sites.ts"}],
        "adapted_files": [{"upstream": "api.ts"}],
    }

    rc = sync_upstream.check_upstream(manifest, tmp_path, strict=True)
    captured = capsys.readouterr()
    assert rc == 0
    assert "no tracked whitelist files changed" in captured.out


def test_check_upstream_changed_whitelist_file_detected(tmp_path: Path, capsys) -> None:
    pinned = _init_repo(tmp_path)
    (tmp_path / "sites.ts").write_text("export const sites = ['nycu'];\n", encoding="utf-8")
    _git(tmp_path, "add", "sites.ts")
    _git(tmp_path, "commit", "-m", "update sites")

    manifest = {
        "pinned_commit": pinned,
        "data_files": [{"upstream": "sites.ts"}],
        "adapted_files": [{"upstream": "api.ts"}],
    }

    rc_warn = sync_upstream.check_upstream(manifest, tmp_path, strict=False)
    out_warn = capsys.readouterr().out
    assert rc_warn == 0
    assert "EM3 updates detected" in out_warn
    assert "* sites.ts" in out_warn
    assert "* api.ts" not in out_warn

    rc_strict = sync_upstream.check_upstream(manifest, tmp_path, strict=True)
    out_strict = capsys.readouterr().out
    assert rc_strict == 1
    assert "EM3 updates detected" in out_strict
    assert "* sites.ts" in out_strict


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_load_dotenv_file_and_precedence(tmp_path: Path, monkeypatch) -> None:
    env_file = tmp_path / ".env.local"
    env_file.write_text(
        "\n".join(
            [
                "# comment",
                "",
                "GITHUB_TOKEN='from-file'",
                'export EM3_REPO="/tmp/em3-from-file"',
                "NO_EQUALS_LINE",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    parsed = sync_upstream.load_dotenv_file(env_file)
    assert parsed == {
        "GITHUB_TOKEN": "from-file",
        "EM3_REPO": "/tmp/em3-from-file",
    }

    monkeypatch.setenv("GITHUB_TOKEN", "from-env")
    monkeypatch.delenv("EM3_REPO", raising=False)
    runtime = sync_upstream.load_runtime_env(env_file)
    assert runtime["GITHUB_TOKEN"] == "from-env"
    assert runtime["EM3_REPO"] == "/tmp/em3-from-file"

    assert sync_upstream.resolve_upstream_repo({}, None, {}) is None
    assert sync_upstream.resolve_upstream_repo({"upstream_repo": "  "}, None, {}) is None
    assert sync_upstream.resolve_github_token({"GH_TOKEN": "gh-tok"}) == "gh-tok"
    assert sync_upstream.resolve_github_token({}) is None


def test_parse_github_repo() -> None:
    assert sync_upstream.parse_github_repo("https://github.com/elvisdragonmao/EM3") == (
        "elvisdragonmao",
        "EM3",
    )
    assert sync_upstream.parse_github_repo("https://github.com/org/repo.git") == (
        "org",
        "repo",
    )
    assert sync_upstream.parse_github_repo("https://www.github.com/org/repo/") == (
        "org",
        "repo",
    )
    assert sync_upstream.parse_github_repo("https://gitlab.com/org/repo") is None
    assert sync_upstream.parse_github_repo("not-a-url") is None


def test_check_upstream_github_identical_and_auth_header(monkeypatch, capsys) -> None:
    captured_headers: dict[str, str] = {}

    def fake_urlopen(req, timeout=15.0):  # noqa: ARG001
        captured_headers.update(dict(req.header_items()))
        payload = {"status": "identical", "commits": [], "files": []}
        return _FakeResponse(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(sync_upstream.urllib.request, "urlopen", fake_urlopen)
    manifest = {
        "upstream_url": "https://github.com/elvisdragonmao/EM3",
        "pinned_commit": "a" * 40,
        "data_files": [{"upstream": "sites.ts"}],
        "adapted_files": [],
    }

    rc = sync_upstream.check_upstream_github(manifest, token="secret-tok", strict=True)
    out = capsys.readouterr().out
    assert rc == 0
    assert "up to date" in out
    assert "(via GitHub API)" in out
    assert captured_headers.get("Authorization") == "Bearer secret-tok"


def test_check_upstream_github_changes_and_diff(monkeypatch, capsys) -> None:
    head = "b" * 40
    payload = {
        "status": "ahead",
        "commits": [{"sha": head, "commit": {"message": "feat: update sites\nbody"}}],
        "files": [
            {"filename": "other.txt", "patch": "@@ -1 +1 @@\n-old\n+new"},
            {"filename": "sites.ts", "patch": "@@ -1 +1 @@\n-[]\n+['nycu']"},
        ],
    }

    def fake_urlopen(req, timeout=15.0):  # noqa: ARG001
        return _FakeResponse(json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(sync_upstream.urllib.request, "urlopen", fake_urlopen)
    manifest = {
        "upstream_url": "https://github.com/elvisdragonmao/EM3",
        "pinned_commit": "a" * 40,
        "data_files": [{"upstream": "sites.ts"}],
        "adapted_files": [{"upstream": "api.ts"}],
    }

    rc_warn = sync_upstream.check_upstream_github(manifest, show_diff=True, strict=False)
    out_warn = capsys.readouterr().out
    assert rc_warn == 0
    assert "EM3 updates detected" in out_warn
    assert "(via GitHub API)" in out_warn
    assert "* sites.ts" in out_warn
    assert "* api.ts" not in out_warn
    assert "--- DIFF: sites.ts ---" in out_warn
    assert "+['nycu']" in out_warn

    rc_strict = sync_upstream.check_upstream_github(manifest, strict=True)
    capsys.readouterr()
    assert rc_strict == 1


def test_check_upstream_github_rate_limit(monkeypatch, capsys) -> None:
    def fake_urlopen(req, timeout=15.0):  # noqa: ARG001
        headers = Message()
        headers["X-RateLimit-Remaining"] = "0"
        raise urllib.error.HTTPError(
            req.full_url,
            403,
            "Forbidden",
            headers,
            io.BytesIO(b'{"message": "API rate limit exceeded"}'),
        )

    monkeypatch.setattr(sync_upstream.urllib.request, "urlopen", fake_urlopen)
    manifest = {
        "upstream_url": "https://github.com/elvisdragonmao/EM3",
        "pinned_commit": "a" * 40,
        "data_files": [],
        "adapted_files": [],
    }

    rc_warn = sync_upstream.check_upstream_github(manifest, strict=False)
    err_warn = capsys.readouterr().err
    assert rc_warn == 0
    assert "GITHUB_TOKEN" in err_warn

    rc_strict = sync_upstream.check_upstream_github(manifest, strict=True)
    err_strict = capsys.readouterr().err
    assert rc_strict == 1
    assert "GITHUB_TOKEN" in err_strict


def test_check_upstream_github_missing_commit_404(monkeypatch, capsys) -> None:
    def fake_urlopen(req, timeout=15.0):  # noqa: ARG001
        raise urllib.error.HTTPError(
            req.full_url,
            404,
            "Not Found",
            Message(),
            io.BytesIO(b'{"message": "Not Found"}'),
        )

    monkeypatch.setattr(sync_upstream.urllib.request, "urlopen", fake_urlopen)
    manifest = {
        "upstream_url": "https://github.com/elvisdragonmao/EM3",
        "pinned_commit": "0" * 40,
        "data_files": [],
        "adapted_files": [],
    }

    rc = sync_upstream.check_upstream_github(manifest, strict=False)
    err = capsys.readouterr().err
    assert rc == 1
    assert "HTTP 404" in err


def test_update_pin_github(tmp_path: Path, monkeypatch, capsys) -> None:
    head = "c" * 40
    sites_bytes = b"export const sites = ['nycu'];\n"

    def fake_urlopen(req, timeout=15.0):  # noqa: ARG001
        if req.full_url.endswith("/commits/HEAD"):
            return _FakeResponse(json.dumps({"sha": head}).encode("utf-8"))
        if "/contents/src/lib/moodle/sites.ts?ref=" in req.full_url:
            return _FakeResponse(sites_bytes)
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr(sync_upstream.urllib.request, "urlopen", fake_urlopen)
    manifest_path = tmp_path / "upstream_manifest.json"
    manifest = {
        "upstream_url": "https://github.com/elvisdragonmao/EM3",
        "pinned_commit": "a" * 40,
        "data_files": [
            {
                "upstream": "src/lib/moodle/sites.ts",
                "target": "src/e3_sdk/core/sites.py",
                "sha256": "old",
            }
        ],
        "adapted_files": [],
    }

    rc = sync_upstream.update_pin_github(manifest, manifest_path, token="tok")
    out = capsys.readouterr().out
    assert rc == 0
    assert "(via GitHub API)" in out
    saved = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert saved["pinned_commit"] == head
    assert saved["data_files"][0]["sha256"] == hashlib.sha256(sites_bytes).hexdigest()
