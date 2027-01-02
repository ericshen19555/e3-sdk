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

"""Tests for cooperative download cancellation, tui.download_dir, DownloadManager, and TUI overlays."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from e3_sdk import _cli_browser
from e3_sdk._cli_browser import BrowserState, _build_frame_rows
from e3_sdk._cli_config import load_config_lenient, resolve_effective_entries, resolve_tui_download_dir
from e3_sdk._cli_download import (
    DownloadConfirmState,
    DownloadJob,
    DownloadManager,
    build_confirm_overlay_lines,
    build_downloads_overlay_lines,
    complete_local_dir,
    format_bytes,
    format_download_footer_bar,
    format_download_header_badge,
    format_eta,
    rebase_export_plan,
)
from e3_sdk._cli_vfs import ExportPlan, GeneratedFile, VfsNode, collect_export_plan, execute_export_plan
from e3_sdk.archive.downloader import ConcurrentDownloader, DownloadTask, would_skip_existing
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import DownloadCancelledError, MoodleError


class _StubStreamingClient:
    """Boundary-only stub mimicking MoodleClient download_stream behavior."""

    SUPPORTS_PROGRESS = True
    SUPPORTS_CANCEL = True

    def __init__(
        self,
        *,
        payloads: dict[str, bytes] | None = None,
        fail_urls: set[str] | None = None,
        delay: float = 0.0,
        chunk_size: int = 4,
        gate: threading.Event | None = None,
    ) -> None:
        self.payloads = payloads or {}
        self.fail_urls = set(fail_urls or ())
        self.delay = delay
        self.chunk_size = chunk_size
        self.gate = gate
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def download_stream(
        self,
        fileurl: str,
        dest_path: Path | str,
        *,
        chunk_size: int = 1024,
        progress_callback: Any = None,
        cancel_event: threading.Event | None = None,
    ) -> int:
        with self._lock:
            self.calls.append(fileurl)
        if self.gate is not None:
            while not self.gate.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("Download cancelled.")
                self.gate.wait(0.01)
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled.")
        if fileurl in self.fail_urls:
            raise MoodleError("Simulated network failure", errorcode="network")
        data = self.payloads.get(fileurl, b"hello world")
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        step = max(1, min(chunk_size, self.chunk_size))
        written = 0
        part = Path(f"{dest}.part")
        try:
            with part.open("wb") as handle:
                for i in range(0, len(data), step):
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled.")
                    chunk = data[i : i + step]
                    handle.write(chunk)
                    written += len(chunk)
                    if progress_callback is not None:
                        progress_callback(len(chunk), len(data))
                    if self.delay > 0:
                        time.sleep(self.delay)
            os.replace(part, dest)
        except BaseException:
            if part.exists():
                part.unlink()
            raise
        return written


class _FakeResponse:
    def __init__(self, chunks: list[bytes], *, content_type: str = "application/octet-stream") -> None:
        self._chunks = chunks
        self.ok = True
        self.status_code = 200
        self.headers = {"Content-Type": content_type, "Content-Length": str(sum(len(c) for c in chunks))}

    def iter_content(self, chunk_size: int = 1024):
        yield from self._chunks

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_: object) -> None:
        return None


class _FakeSession:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    def get(self, *args: Any, **kwargs: Any) -> _FakeResponse:
        return self._response


def test_moodle_client_download_stream_cancel_unlinks_part(tmp_path: Path) -> None:
    cancel = threading.Event()
    chunks = [b"chunk1", b"chunk2", b"chunk3"]

    def _gen():
        yield chunks[0]
        cancel.set()
        yield chunks[1]

    class _DynamicResp(_FakeResponse):
        def iter_content(self, chunk_size: int = 1024):
            return _gen()

    sess = _FakeSession(_DynamicResp([]))
    client = MoodleClient("https://e3.nycu.edu.tw", token="tok", session=sess)  # type: ignore[arg-type]
    dest = tmp_path / "file.bin"

    with pytest.raises(DownloadCancelledError):
        client.download_stream(
            "https://e3.nycu.edu.tw/webservice/pluginfile.php/1/a.bin",
            dest,
            cancel_event=cancel,
        )
    assert not dest.exists()
    assert not Path(f"{dest}.part").exists()


def test_downloader_cancel_and_would_skip_existing(tmp_path: Path) -> None:
    existing = tmp_path / "same.pdf"
    existing.write_bytes(b"12345")
    task_skip = DownloadTask(url="https://x/same.pdf", dest_path=existing, expected_size=5)
    task_diff = DownloadTask(url="https://x/same.pdf", dest_path=existing, expected_size=9)
    assert would_skip_existing(task_skip) is True
    assert would_skip_existing(task_diff) is False

    # Pre-cancelled event skips immediately without touching client.
    client = _StubStreamingClient()
    ev = threading.Event()
    ev.set()
    dl = ConcurrentDownloader(client, max_workers=2, cancel_event=ev)  # type: ignore[arg-type]
    results = dl.download_all([DownloadTask(url="https://x/a.bin", dest_path=tmp_path / "a.bin")])
    assert results[0].status == "cancelled"
    assert client.calls == []

    # Cancel during retry aborts without waiting full backoff.
    class _RetryClient(_StubStreamingClient):
        def download_stream(self, fileurl, dest_path, *, chunk_size=1024, progress_callback=None, cancel_event=None):
            if cancel_event is not None:
                threading.Timer(0.05, cancel_event.set).start()
            raise MoodleError("temp fail", errorcode="network")

    retry_ev = threading.Event()
    start = time.monotonic()
    dl2 = ConcurrentDownloader(
        _RetryClient(),  # type: ignore[arg-type]
        max_workers=1,
        max_retries=3,
        retry_backoff=5.0,
        cancel_event=retry_ev,
    )
    res2 = dl2.download_all([DownloadTask(url="https://x/b.bin", dest_path=tmp_path / "b.bin")])
    elapsed = time.monotonic() - start
    assert res2[0].status == "cancelled"
    assert elapsed < 1.0


def test_collect_export_plan_progress_and_cancel(tmp_path: Path) -> None:
    events: list[tuple[int, str]] = []
    n1 = VfsNode(
        id="n1",
        label="a.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "a.md", "A")]),
    )
    n2 = VfsNode(
        id="n2",
        label="b.md",
        kind="page",
        export_collector=lambda d: ExportPlan(generated=[GeneratedFile(d / "b.md", "B")]),
    )
    plan = collect_export_plan([n1, n2], tmp_path, on_progress=lambda c, lbl: events.append((c, lbl)))
    assert len(plan.generated) == 2
    assert events[-1] == (2, "b.md")

    ev = threading.Event()
    ev.set()
    with pytest.raises(DownloadCancelledError):
        collect_export_plan([n1, n2], tmp_path, cancel_event=ev)

    client = _StubStreamingClient()
    res = execute_export_plan(client, plan, tmp_path, cancel_event=ev)  # type: ignore[arg-type]
    assert res.cancelled == 2
    assert res.written_files == 0


def test_resolve_tui_download_dir_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[tui]\ndownload_dir = "~/toml-dl"\n', encoding="utf-8")
    loaded = load_config_lenient(cfg_path)
    monkeypatch.delenv("E3_DOWNLOAD_DIR", raising=False)
    assert resolve_tui_download_dir(loaded) == Path("~/toml-dl").expanduser()

    monkeypatch.setenv("E3_DOWNLOAD_DIR", "~/env-dl")
    assert resolve_tui_download_dir(loaded) == Path("~/env-dl").expanduser()
    entries = {e["key"]: e for e in resolve_effective_entries(loaded)}
    assert entries["tui.download_dir"]["source"] == "env (E3_DOWNLOAD_DIR)"
    assert entries["tui.download_dir"]["value"] == str(Path("~/env-dl").expanduser())


def test_complete_local_dir_and_rebase(tmp_path: Path) -> None:
    (tmp_path / "alpha").mkdir()
    (tmp_path / "alpine").mkdir()
    (tmp_path / "beta").mkdir()

    completed, hint = complete_local_dir(str(tmp_path / "be"))
    assert completed == str(tmp_path / "beta") + "/"
    assert hint == ""

    completed2, hint2 = complete_local_dir(str(tmp_path / "al"))
    assert completed2 == str(tmp_path / "alp")
    assert "2 matches" in hint2

    completed3, hint3 = complete_local_dir(str(tmp_path / "zzz"))
    assert completed3 == str(tmp_path / "zzz")
    assert hint3 == "No matching directory"

    plan = ExportPlan(
        downloads=[DownloadTask(url="https://x/a.pdf", dest_path=tmp_path / "old" / "sub" / "a.pdf")],
        generated=[GeneratedFile(tmp_path / "old" / "notes.md", "hi")],
    )
    rebased = rebase_export_plan(plan, tmp_path / "old", tmp_path / "new")
    assert rebased.downloads[0].dest_path == tmp_path / "new" / "sub" / "a.pdf"
    assert rebased.generated[0].dest_path == tmp_path / "new" / "notes.md"


def test_download_manager_enqueue_retry_and_clear(tmp_path: Path) -> None:
    client = _StubStreamingClient(
        payloads={"https://x/ok.bin": b"abcdefgh"},
        fail_urls={"https://x/bad.bin"},
    )
    mgr = DownloadManager(client, max_workers=2)  # type: ignore[arg-type]
    try:
        plan = ExportPlan(
            downloads=[
                DownloadTask(url="https://x/ok.bin", dest_path=tmp_path / "ok.bin", expected_size=8),
                DownloadTask(url="https://x/bad.bin", dest_path=tmp_path / "bad.bin", expected_size=8),
            ],
            generated=[GeneratedFile(tmp_path / "readme.md", "ok")],
        )
        job = mgr.enqueue_job(label="Batch", plan=plan, output_dir=tmp_path, targets=())
        deadline = time.monotonic() + 5.0
        while mgr.has_active() and time.monotonic() < deadline:
            time.sleep(0.02)
        completed = mgr.consume_completed()
        assert len(completed) == 1
        snap = completed[0]
        assert snap.status == "failed"
        assert snap.done_files == 2
        assert snap.failed_files == 1
        assert (tmp_path / "ok.bin").read_bytes() == b"abcdefgh"
        assert (tmp_path / "readme.md").read_text(encoding="utf-8") == "ok"

        # Fix remote error and retry only failed entry
        client.fail_urls.clear()
        retried = mgr.retry_failed(job.job_id)
        assert retried is not None
        deadline = time.monotonic() + 5.0
        while mgr.has_active() and time.monotonic() < deadline:
            time.sleep(0.02)
        completed2 = mgr.consume_completed()
        assert len(completed2) == 1
        assert completed2[0].status == "done"
        assert completed2[0].total_files == 1
        assert (tmp_path / "bad.bin").exists()

        removed = mgr.clear_finished()
        assert removed == 2
        assert mgr.snapshot() == []
    finally:
        mgr.close()


def test_download_manager_cancel_running_job(tmp_path: Path) -> None:
    gate = threading.Event()
    client = _StubStreamingClient(gate=gate)
    mgr = DownloadManager(client, max_workers=2)  # type: ignore[arg-type]
    try:
        plan = ExportPlan(
            downloads=[DownloadTask(url="https://x/slow.bin", dest_path=tmp_path / "slow.bin", expected_size=100)]
        )
        job = mgr.enqueue_job(label="Slow", plan=plan, output_dir=tmp_path, targets=())
        time.sleep(0.05)
        assert mgr.has_active()
        assert mgr.cancel_job(job.job_id) is True
        deadline = time.monotonic() + 3.0
        while mgr.has_active() and time.monotonic() < deadline:
            time.sleep(0.02)
        completed = mgr.consume_completed()
        assert len(completed) == 1
        assert completed[0].status == "cancelled"
        assert not (tmp_path / "slow.bin").exists()
    finally:
        gate.set()
        mgr.close()


def test_browser_state_confirm_and_downloads_overlays(tmp_path: Path) -> None:
    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [])
    state = BrowserState(root=root, output_dir=tmp_path / "dl")

    # 1. Confirmation overlay keybindings
    confirm = DownloadConfirmState(
        label="Lecture 1",
        targets=(),
        used_selection=False,
        selected_ids=frozenset(),
        output_dir=tmp_path / "dl",
        planning=False,
        plan=ExportPlan(
            downloads=[DownloadTask(url="https://x/l1.pdf", dest_path=tmp_path / "dl" / "l1.pdf", expected_size=1024)]
        ),
    )
    state.download_confirm = confirm
    assert state.handle_key("o") is None
    assert confirm.skip_existing is False
    assert state.handle_key("c") is None
    assert confirm.copy_on_download is False
    assert state.handle_key("x") is None
    assert confirm.open_on_download is True

    # Inline path edit + commit
    assert state.handle_key("p") is None
    assert confirm.editing_path is True
    confirm.path_buffer = str(tmp_path / "custom")
    assert state.handle_key("ENTER") is None
    assert confirm.editing_path is False
    assert confirm.output_dir == tmp_path / "custom"
    assert confirm.plan is not None
    assert confirm.plan.downloads[0].dest_path == tmp_path / "custom" / "l1.pdf"

    assert state.handle_key("ENTER") == "download_start"
    assert state.handle_key("ESC") == "download_cancel_confirm"

    # 2. Downloads overlay toggle and render
    state.download_confirm = None
    assert state.handle_key("t") is None
    assert state.show_downloads is True
    assert state.handle_key("t") is None
    assert state.show_downloads is False

    # 3. Render overlays without errors + badges
    assert format_bytes(1536) == "1.5 KB"
    assert format_eta(65) == "1:05"
    title, lines, hints = build_confirm_overlay_lines(confirm, 80, 15, "⠋")
    assert "Lecture 1" in title
    assert any("l1.pdf" in line for line in lines)
    assert "Start" in hints

    job = DownloadJob(
        job_id=1,
        label="Batch",
        output_dir=tmp_path,
        targets=(),
        used_selection=False,
        selected_ids=frozenset(),
        skip_existing=True,
        copy_on_download=True,
        open_on_download=False,
        status="running",
    )
    badge = format_download_header_badge([job])
    assert badge is not None and badge[0].startswith("[↓ ")
    footer = format_download_footer_bar([job], 80)
    assert footer is not None and "[t] tasks" in footer
    dt, dlines, _dh, _c, _s = build_downloads_overlay_lines([job], 0, 0, 80, 15, "⠋")
    assert "1 active" in dt
    assert any("Batch" in line for line in dlines)

    # Frame compositor renders confirm overlay cleanly and hides kitty overlay
    console = Console(width=100, height=24, force_terminal=True, color_system=None)
    state.download_confirm = confirm
    res = _build_frame_rows(state, console, size=(100, 24))
    rows, sz = res.rows, res.size
    assert sz == (100, 24)
    assert res.kitty_overlay == ""
    assert any("Download Confirmation" in r for r in rows)


def test_browser_quit_confirmation_when_downloads_active(tmp_path: Path) -> None:
    gate = threading.Event()
    client = _StubStreamingClient(gate=gate)
    mgr = DownloadManager(client, max_workers=1)  # type: ignore[arg-type]
    try:
        root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [])
        state = BrowserState(root=root, output_dir=tmp_path, download_manager=mgr)
        mgr.enqueue_job(
            label="Active",
            plan=ExportPlan(downloads=[DownloadTask(url="https://x/a.bin", dest_path=tmp_path / "a.bin")]),
            output_dir=tmp_path,
            targets=(),
        )
        time.sleep(0.05)
        assert state.handle_key("q") is None
        assert state.pending_quit_confirm is True
        assert state.handle_key("n") is None
        assert state.pending_quit_confirm is False
        assert state.handle_key("q") is None
        assert state.handle_key("y") == "quit_confirmed"
    finally:
        gate.set()
        mgr.close()


def test_plain_browser_prints_progress_lines(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    client = _StubStreamingClient(payloads={"https://x/a.bin": b"data"})
    node = VfsNode(
        id="n1",
        label="a.bin",
        kind="file",
        export_collector=lambda d: ExportPlan(
            downloads=[DownloadTask(url="https://x/a.bin", dest_path=d / "a.bin", expected_size=4)]
        ),
    )
    root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [node])
    state = BrowserState(root=root, output_dir=tmp_path / "dl")
    inputs = iter(["d1", "q"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    monkeypatch.setattr(_cli_browser, "_prompt_output_dir", lambda default_dir: default_dir)
    monkeypatch.setattr(_cli_browser, "_post_download_actions", lambda *a, **kw: [])

    assert _cli_browser._run_plain_browser(client, state) == 0  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert "[1/1] downloaded a.bin" in out


def test_downloads_overlay_left_right_and_enter_actions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _StubStreamingClient(payloads={"https://x/ok.bin": b"data"})
    mgr = DownloadManager(client, max_workers=1)  # type: ignore[arg-type]
    opened: list[Path] = []
    monkeypatch.setattr(_cli_browser, "open_path", lambda p: (opened.append(Path(p)) or True, f"Opened {Path(p).name}"))

    try:
        out_dir = tmp_path / "batch"
        plan = ExportPlan(
            downloads=[
                DownloadTask(url="https://x/ok.bin", dest_path=out_dir / "ok.bin", expected_size=4),
                DownloadTask(url="https://x/missing.bin", dest_path=out_dir / "missing.bin", expected_size=4),
            ]
        )
        job = mgr.enqueue_job(label="Batch", plan=plan, output_dir=out_dir, targets=())
        deadline = time.monotonic() + 5.0
        while mgr.has_active() and time.monotonic() < deadline:
            time.sleep(0.02)

        # Mark missing.bin absent on disk to test missing-file feedback
        (out_dir / "missing.bin").unlink()

        root = VfsNode(id="root", label="Root", kind="dir", is_dir=True, children_loader=lambda: [])
        state = BrowserState(root=root, output_dir=out_dir, download_manager=mgr)
        state.show_downloads = True

        # Key mappings
        assert state.handle_key("RIGHT") == "downloads_right"
        assert state.handle_key("l") == "downloads_right"
        assert state.handle_key("LEFT") == "downloads_left"
        assert state.handle_key("h") == "downloads_left"
        assert state.handle_key("BACKSPACE") == "downloads_left"

        # On expanded job header (cursor=0): RIGHT opens output_dir
        state.downloads_cursor = 0
        assert _cli_browser._handle_downloads_action(state, mgr, "downloads_right") is True
        assert opened == [out_dir]

        # On expanded job header: LEFT collapses it; LEFT again is no-op
        assert _cli_browser._handle_downloads_action(state, mgr, "downloads_left") is True
        assert mgr.snapshot()[0].expanded is False
        assert _cli_browser._handle_downloads_action(state, mgr, "downloads_left") is True
        assert mgr.snapshot()[0].expanded is False
        assert opened == [out_dir]

        # On collapsed job header: RIGHT expands it without opening output_dir
        assert _cli_browser._handle_downloads_action(state, mgr, "downloads_right") is True
        assert mgr.snapshot()[0].expanded is True
        assert opened == [out_dir]

        # Move to existing file row (cursor=1): RIGHT and ENTER open the file
        state.downloads_cursor = 1
        assert _cli_browser._handle_downloads_action(state, mgr, "downloads_right") is True
        assert opened[-1] == out_dir / "ok.bin"
        assert _cli_browser._handle_downloads_action(state, mgr, "downloads_toggle_expand") is True
        assert opened[-1] == out_dir / "ok.bin"

        # LEFT on file row jumps cursor back to parent job header
        assert _cli_browser._handle_downloads_action(state, mgr, "downloads_left") is True
        assert state.downloads_cursor == 0

        # Missing file row (cursor=2): RIGHT and ENTER show light status without opening
        count_before = len(opened)
        state.downloads_cursor = 2
        assert _cli_browser._handle_downloads_action(state, mgr, "downloads_right") is True
        assert len(opened) == count_before
        assert "not on disk yet" in state.status
        assert state.status_kind == "light"

        state.clear_status()
        assert _cli_browser._handle_downloads_action(state, mgr, "downloads_toggle_expand") is True
        assert len(opened) == count_before
        assert "not on disk yet" in state.status
        assert state.status_kind == "light"
        assert job.job_id == 1
    finally:
        mgr.close()


def test_confirm_overlay_options_styling_and_narrow_width(tmp_path: Path) -> None:
    confirm = DownloadConfirmState(
        label="Notes",
        targets=(),
        used_selection=False,
        selected_ids=frozenset(),
        output_dir=tmp_path,
        planning=False,
        skip_existing=False,
        copy_on_download=True,
        open_on_download=False,
        plan=ExportPlan(
            downloads=[DownloadTask(url="https://x/n.pdf", dest_path=tmp_path / "n.pdf", expected_size=10)]
        ),
    )
    styled_calls: list[tuple[str, str]] = []

    def _rec_style(text: str, st: str) -> str:
        styled_calls.append((text, st))
        return f"<{st}>{text}</{st}>"

    _, lines, _ = build_confirm_overlay_lines(confirm, 80, 15, "⠋", style=_rec_style)
    opts_line = next(ln for ln in lines if "Options:" in ln)
    assert "<bold cyan>Options:      </bold cyan>" in opts_line
    assert "<bold yellow>Overwrite</bold yellow>" in opts_line
    assert "<green>On</green>" in opts_line
    assert "<dim>Off</dim>" in opts_line

    # Narrow terminal truncates cleanly without crashing
    _, narrow_lines, _ = build_confirm_overlay_lines(confirm, 30, 15, "⠋", style=_rec_style)
    assert any("Options:" in ln for ln in narrow_lines)


def test_run_download_action_no_markup_leak(tmp_path: Path, monkeypatch) -> None:
    import io
    from rich.console import Console

    from e3_sdk import _cli_browser
    from e3_sdk._cli_vfs import ExportPlan

    buf = io.StringIO()
    console = Console(file=buf, markup=False, force_terminal=True, color_system="truecolor")
    node = VfsNode(id="f1", label="doc.pdf", kind="file", badge="PDF")
    root = VfsNode(id="r", label="root", kind="dir", is_dir=True, children_loader=lambda: [node])
    state = BrowserState(root=root, output_dir=tmp_path)

    monkeypatch.setattr(_cli_browser, "_prompt_output_dir", lambda _d: tmp_path)
    monkeypatch.setattr(_cli_browser, "collect_export_plan", lambda _t, _o: ExportPlan())
    _cli_browser._run_download_action(client=None, state=state, batch=False, console=console)  # type: ignore[arg-type]
    output = buf.getvalue()
    assert "[cyan]" not in output
    assert "Planning download for doc.pdf..." in output
