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

"""In-TUI download confirmation state, background transfer manager, and overlay renderers."""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from e3_sdk._cli_theme import DEFAULT_THEME as _THEME
from e3_sdk._cli_vfs import (
    ExportPlan,
    ExportResult,
    GeneratedFile,
    VfsNode,
    collect_export_plan,
)
from e3_sdk.archive.downloader import (
    ConcurrentDownloader,
    DownloadResult,
    DownloadTask,
    would_skip_existing,
)
from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import DownloadCancelledError, E3Error

FileEntryKind = Literal["remote", "generated", "skipped"]
FileEntryStatus = Literal["queued", "downloading", "done", "skipped", "failed", "cancelled"]
JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]

_SPEED_WINDOW_SEC = 2.0
_EWMA_ALPHA = 0.35

DisplayWidthFn = Callable[[str], int]
TruncateFn = Callable[[str, int], str]
SanitizeFn = Callable[[str], str]
StyleFn = Callable[[str, str], str]


def _default_display_width(text: str) -> int:
    return len(text)


def _default_truncate(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def _default_sanitize(text: str) -> str:
    return text.replace("\r", " ").replace("\n", " ")


def _default_style(text: str, _style: str) -> str:
    return text


def format_bytes(n: int | None) -> str:
    """Format byte counts concisely (e.g. ``1.4 MB``, ``--`` when unknown)."""
    if n is None or n < 0:
        return "--"
    if n < 1024:
        return f"{n} B"
    val = float(n)
    for unit in ("KB", "MB", "GB", "TB"):
        val /= 1024.0
        if val < 1024.0 or unit == "TB":
            if val >= 100:
                return f"{val:.0f} {unit}"
            return f"{val:.1f} {unit}"
    return f"{n} B"


def format_eta(seconds: float | None) -> str:
    """Format an estimated remaining duration as ``M:SS`` or ``H:MM:SS``."""
    if seconds is None or seconds < 0 or seconds > 86400 * 7:
        return "--:--"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def render_progress_bar(fraction: float, width: int) -> str:
    """Render a compact Unicode block progress bar of exact cell *width*."""
    if width <= 0:
        return ""
    clamped = max(0.0, min(1.0, fraction))
    filled = int(round(clamped * width))
    return "█" * filled + "░" * (width - filled)


def complete_local_dir(raw: str) -> tuple[str, str]:
    """Complete a local directory path for inline editing.

    Preserves a leading ``~`` prefix when present and appends ``/`` on unique
    directory matches. Returns ``(completed_text, hint)``.
    """
    text = raw
    use_tilde = text == "~" or text.startswith("~/")
    home_str = str(Path.home())

    if text == "~":
        expanded = home_str + os.sep
    elif text.startswith("~/"):
        expanded = home_str + text[1:]
    else:
        expanded = text

    if not expanded:
        parent = Path(".")
        prefix = ""
        display_dir = ""
    elif expanded.endswith(os.sep):
        parent = Path(expanded)
        prefix = ""
        display_dir = text
    else:
        split_idx = expanded.rfind(os.sep)
        if split_idx == -1:
            parent = Path(".")
            prefix = expanded
            display_dir = ""
        else:
            raw_parent = expanded[: split_idx + 1]
            parent = Path(raw_parent)
            prefix = expanded[split_idx + 1 :]
            raw_split = text.rfind(os.sep)
            display_dir = text[: raw_split + 1] if raw_split != -1 else ""

    if not parent.exists() or not parent.is_dir():
        return text, "No matching directory"

    show_hidden = prefix.startswith(".")
    try:
        entries = sorted(
            (
                child.name
                for child in parent.iterdir()
                if child.is_dir()
                and child.name.startswith(prefix)
                and (show_hidden or not child.name.startswith("."))
            ),
            key=lambda s: s.casefold(),
        )
    except OSError:
        return text, "Cannot read directory"

    if not entries:
        return text, "No matching directory"

    if len(entries) == 1:
        completed = f"{display_dir}{entries[0]}/"
        if use_tilde and not completed.startswith("~") and completed.startswith(home_str):
            completed = "~" + completed[len(home_str) :]
        return completed, ""

    lcp = os.path.commonprefix(entries)
    completed = f"{display_dir}{lcp}" if lcp else text
    if use_tilde and not completed.startswith("~") and completed.startswith(home_str):
        completed = "~" + completed[len(home_str) :]
    sample = ", ".join(f"{name}/" for name in entries[:5])
    if len(entries) > 5:
        sample += f", +{len(entries) - 5} more"
    return completed, f"{len(entries)} matches: {sample}"


def _rebase_path(dest: Path, old_root: Path, new_root: Path) -> Path:
    try:
        rel = dest.relative_to(old_root)
        return new_root / rel
    except ValueError:
        return new_root / dest.name


def rebase_export_plan(plan: ExportPlan, old_root: Path, new_root: Path) -> ExportPlan:
    """Re-base all destination paths in *plan* from *old_root* to *new_root*."""
    old_r = Path(old_root)
    new_r = Path(new_root)
    if old_r == new_r:
        return plan
    downloads = [
        DownloadTask(
            url=dl.url,
            dest_path=_rebase_path(dl.dest_path, old_r, new_r),
            expected_size=dl.expected_size,
            label=dl.label,
            modified_time=dl.modified_time,
        )
        for dl in plan.downloads
    ]
    generated = [
        GeneratedFile(
            dest_path=_rebase_path(gen.dest_path, old_r, new_r),
            content=gen.content,
        )
        for gen in plan.generated
    ]
    return ExportPlan(downloads=downloads, generated=generated, skipped=list(plan.skipped))


def _shorten_home(path: Path) -> str:
    s = str(path)
    home = str(Path.home())
    if s == home:
        return "~"
    if s.startswith(home + os.sep):
        return "~" + s[len(home) :]
    return s


@dataclass
class DownloadConfirmState:
    """Interactive confirmation overlay state shown before starting a download."""

    label: str
    targets: tuple[VfsNode, ...]
    used_selection: bool
    selected_ids: frozenset[str]
    output_dir: Path
    skip_existing: bool = True
    copy_on_download: bool = True
    open_on_download: bool = False
    planning: bool = True
    scanned_count: int = 0
    scanning_label: str = ""
    plan: ExportPlan | None = None
    plan_error: str | None = None
    editing_path: bool = False
    path_buffer: str = ""
    path_hint: str = ""
    scroll: int = 0
    cancel_event: threading.Event = field(default_factory=threading.Event)

    @property
    def has_work(self) -> bool:
        if self.plan is None:
            return False
        return bool(self.plan.downloads or self.plan.generated)

    def commit_path(self, raw: str) -> None:
        cleaned = raw.strip()
        if cleaned:
            new_dir = Path(cleaned).expanduser()
            if self.plan is not None and new_dir != self.output_dir:
                self.plan = rebase_export_plan(self.plan, self.output_dir, new_dir)
            self.output_dir = new_dir
        self.editing_path = False
        self.path_buffer = ""
        self.path_hint = ""
        self.scroll = 0


@dataclass
class DownloadFileEntry:
    """Per-file progress entry inside a :class:`DownloadJob`."""

    name: str
    dest_path: Path
    kind: FileEntryKind
    status: FileEntryStatus = "queued"
    expected_size: int | None = None
    bytes_done: int = 0
    total_bytes: int | None = None
    speed_bps: float = 0.0
    error: str | None = None
    task: DownloadTask | None = None
    generated: GeneratedFile | None = None

    def copy(self) -> DownloadFileEntry:
        return DownloadFileEntry(
            name=self.name,
            dest_path=self.dest_path,
            kind=self.kind,
            status=self.status,
            expected_size=self.expected_size,
            bytes_done=self.bytes_done,
            total_bytes=self.total_bytes,
            speed_bps=self.speed_bps,
            error=self.error,
            task=self.task,
            generated=self.generated,
        )


@dataclass
class DownloadJob:
    """A queued, running, or finished batch download job."""

    job_id: int
    label: str
    output_dir: Path
    targets: tuple[VfsNode, ...]
    used_selection: bool
    selected_ids: frozenset[str]
    skip_existing: bool
    copy_on_download: bool
    open_on_download: bool
    status: JobStatus = "queued"
    files: list[DownloadFileEntry] = field(default_factory=list)
    started_at: float | None = None
    finished_at: float | None = None
    post_messages: list[str] = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    expanded: bool = True
    downloaded_paths: list[Path] = field(default_factory=list)
    written_paths: list[Path] = field(default_factory=list)
    skipped_items: list[str] = field(default_factory=list)
    aggregate_speed_bps: float = 0.0

    @property
    def actionable_files(self) -> list[DownloadFileEntry]:
        return [f for f in self.files if f.kind != "skipped"]

    @property
    def total_files(self) -> int:
        return len(self.actionable_files)

    @property
    def completed_files(self) -> int:
        return sum(
            1
            for f in self.files
            if f.kind != "skipped" and f.status in ("done", "skipped", "failed", "cancelled")
        )

    @property
    def done_files(self) -> int:
        return sum(1 for f in self.files if f.kind != "skipped" and f.status == "done")

    @property
    def skipped_files(self) -> int:
        return sum(1 for f in self.files if f.kind != "skipped" and f.status == "skipped")

    @property
    def failed_files(self) -> int:
        return sum(1 for f in self.files if f.kind != "skipped" and f.status == "failed")

    @property
    def cancelled_files(self) -> int:
        return sum(1 for f in self.files if f.kind != "skipped" and f.status == "cancelled")

    @property
    def bytes_done(self) -> int:
        total = 0
        for f in self.files:
            if f.kind == "skipped" or f.status == "skipped":
                continue
            total += f.bytes_done
        return total

    @property
    def total_bytes(self) -> int | None:
        known = 0
        has_any = False
        for f in self.files:
            if f.kind == "skipped" or f.status == "skipped":
                continue
            size = f.total_bytes if f.total_bytes is not None else f.expected_size
            if size is None or size <= 0:
                if f.status == "done" and f.bytes_done > 0:
                    known += f.bytes_done
                    has_any = True
                else:
                    return None
            else:
                known += size
                has_any = True
        return known if has_any else None

    @property
    def speed_bps(self) -> float:
        return self.aggregate_speed_bps

    @property
    def progress_fraction(self) -> float:
        tb = self.total_bytes
        if tb is not None and tb > 0:
            return min(1.0, self.bytes_done / tb)
        tf = self.total_files
        if tf > 0:
            return min(1.0, self.completed_files / tf)
        return 1.0 if self.status in ("done", "failed", "cancelled") else 0.0

    @property
    def eta_seconds(self) -> float | None:
        tb = self.total_bytes
        if tb is None or self.aggregate_speed_bps <= 1.0:
            return None
        remaining = max(0, tb - self.bytes_done)
        return remaining / self.aggregate_speed_bps

    def to_export_result(self) -> ExportResult:
        downloaded = sum(1 for f in self.files if f.kind == "remote" and f.status == "done")
        written = sum(1 for f in self.files if f.kind == "generated" and f.status == "done")
        errors = [
            f"{f.name}: {f.error}" for f in self.files if f.kind != "skipped" and f.status == "failed" and f.error
        ]
        return ExportResult(
            output_dir=self.output_dir.resolve(),
            written_files=written,
            downloaded=downloaded,
            skipped_existing=self.skipped_files,
            failed=self.failed_files,
            cancelled=self.cancelled_files,
            skipped_items=list(self.skipped_items),
            errors=errors,
            written_paths=list(self.written_paths),
            downloaded_paths=list(self.downloaded_paths),
        )

    def snapshot_copy(self) -> DownloadJob:
        return DownloadJob(
            job_id=self.job_id,
            label=self.label,
            output_dir=self.output_dir,
            targets=self.targets,
            used_selection=self.used_selection,
            selected_ids=self.selected_ids,
            skip_existing=self.skip_existing,
            copy_on_download=self.copy_on_download,
            open_on_download=self.open_on_download,
            status=self.status,
            files=[f.copy() for f in self.files],
            started_at=self.started_at,
            finished_at=self.finished_at,
            post_messages=list(self.post_messages),
            cancel_event=self.cancel_event,
            expanded=self.expanded,
            downloaded_paths=list(self.downloaded_paths),
            written_paths=list(self.written_paths),
            skipped_items=list(self.skipped_items),
            aggregate_speed_bps=self.aggregate_speed_bps,
        )


def _format_job_summary(job: DownloadJob) -> str:
    res = job.to_export_result()
    parts = [f"{res.downloaded} downloaded"]
    if res.written_files:
        parts.append(f"{res.written_files} text written")
    if res.skipped_existing:
        parts.append(f"{res.skipped_existing} skipped (existing)")
    if res.cancelled:
        parts.append(f"{res.cancelled} cancelled")
    if res.failed:
        parts.append(f"{res.failed} failed")
    if res.skipped_items:
        parts.append(f"{len(res.skipped_items)} unsupported skipped")
    return "Done: " + ", ".join(parts)


class DownloadManager:
    """Thread-safe background planning and sequential download job runner."""

    def __init__(
        self,
        client: MoodleClient,
        *,
        max_workers: int = 4,
        clock: Callable[[], float] = time.monotonic,
        on_dirty: Callable[[], None] | None = None,
    ) -> None:
        self.client = client
        self.max_workers = max(1, max_workers)
        self._clock = clock
        self._on_dirty = on_dirty
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._closed = False
        self._dirty = False
        self._next_job_id = 1
        self._jobs: list[DownloadJob] = []
        self._queue: deque[int] = deque()
        self._completed_unseen: list[int] = []
        self._worker: threading.Thread | None = None
        self._plan_thread: threading.Thread | None = None
        self._active_confirm: DownloadConfirmState | None = None

    def _mark_dirty(self) -> None:
        self._dirty = True
        if self._on_dirty is not None:
            try:
                self._on_dirty()
            except Exception:
                pass

    def start_planning(self, confirm: DownloadConfirmState) -> None:
        """Start background ``collect_export_plan`` for *confirm* (latest-wins)."""
        with self._lock:
            if self._active_confirm is not None and self._active_confirm is not confirm:
                self._active_confirm.cancel_event.set()
            self._active_confirm = confirm
            confirm.planning = True
            confirm.plan_error = None
            confirm.scanned_count = 0
            confirm.scanning_label = confirm.label
            self._mark_dirty()

        cancel_ev = confirm.cancel_event
        targets = confirm.targets
        out_dir = confirm.output_dir

        def _on_progress(count: int, label: str) -> None:
            with self._lock:
                if self._active_confirm is not confirm or cancel_ev.is_set():
                    return
                confirm.scanned_count = count
                confirm.scanning_label = label
                self._mark_dirty()

        def _run() -> None:
            try:
                plan = collect_export_plan(
                    targets,
                    out_dir,
                    on_progress=_on_progress,
                    cancel_event=cancel_ev,
                )
            except DownloadCancelledError:
                with self._lock:
                    if self._active_confirm is confirm:
                        confirm.planning = False
                        self._active_confirm = None
                        self._mark_dirty()
                return
            except Exception as exc:
                with self._lock:
                    if self._active_confirm is confirm:
                        confirm.planning = False
                        confirm.plan_error = str(exc) or exc.__class__.__name__
                        self._active_confirm = None
                        self._mark_dirty()
                return

            with self._lock:
                if self._active_confirm is not confirm or cancel_ev.is_set():
                    return
                # Re-base if the user edited destination while planning finished.
                if confirm.output_dir != out_dir:
                    plan = rebase_export_plan(plan, out_dir, confirm.output_dir)
                confirm.plan = plan
                confirm.planning = False
                self._active_confirm = None
                self._mark_dirty()

        thread = threading.Thread(target=_run, name="e3-dl-plan", daemon=True)
        with self._lock:
            self._plan_thread = thread
        thread.start()

    def cancel_planning(self, confirm: DownloadConfirmState | None = None) -> None:
        with self._lock:
            target = confirm if confirm is not None else self._active_confirm
            if target is not None:
                target.cancel_event.set()
                target.planning = False
            if confirm is None or self._active_confirm is confirm:
                self._active_confirm = None
            self._mark_dirty()

    def enqueue_from_confirm(self, confirm: DownloadConfirmState) -> DownloadJob:
        """Build and enqueue a :class:`DownloadJob` from a ready *confirm* state."""
        plan = confirm.plan or ExportPlan()
        return self.enqueue_job(
            label=confirm.label,
            plan=plan,
            output_dir=confirm.output_dir,
            targets=confirm.targets,
            used_selection=confirm.used_selection,
            selected_ids=confirm.selected_ids,
            skip_existing=confirm.skip_existing,
            copy_on_download=confirm.copy_on_download,
            open_on_download=confirm.open_on_download,
        )

    def enqueue_job(
        self,
        *,
        label: str,
        plan: ExportPlan,
        output_dir: Path,
        targets: Sequence[VfsNode],
        used_selection: bool = False,
        selected_ids: frozenset[str] = frozenset(),
        skip_existing: bool = True,
        copy_on_download: bool = True,
        open_on_download: bool = False,
    ) -> DownloadJob:
        files: list[DownloadFileEntry] = []
        for gen in plan.generated:
            files.append(
                DownloadFileEntry(
                    name=gen.dest_path.name,
                    dest_path=gen.dest_path,
                    kind="generated",
                    status="queued",
                    expected_size=len(gen.content.encode("utf-8")),
                    total_bytes=len(gen.content.encode("utf-8")),
                    generated=gen,
                )
            )
        for dl in plan.downloads:
            files.append(
                DownloadFileEntry(
                    name=dl.dest_path.name,
                    dest_path=dl.dest_path,
                    kind="remote",
                    status="queued",
                    expected_size=dl.expected_size,
                    total_bytes=dl.expected_size,
                    task=dl,
                )
            )
        for item in plan.skipped:
            files.append(
                DownloadFileEntry(
                    name=item,
                    dest_path=output_dir,
                    kind="skipped",
                    status="skipped",
                    error="not downloadable",
                )
            )

        with self._cond:
            job = DownloadJob(
                job_id=self._next_job_id,
                label=label,
                output_dir=output_dir,
                targets=tuple(targets),
                used_selection=used_selection,
                selected_ids=selected_ids,
                skip_existing=skip_existing,
                copy_on_download=copy_on_download,
                open_on_download=open_on_download,
                status="queued",
                files=files,
                skipped_items=list(plan.skipped),
            )
            self._next_job_id += 1
            self._jobs.append(job)
            self._queue.append(job.job_id)
            self._ensure_worker_locked()
            self._mark_dirty()
            self._cond.notify_all()
            return job

    def _ensure_worker_locked(self) -> None:
        if self._closed:
            return
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run_loop, name="e3-dl-worker", daemon=True)
            self._worker.start()

    def _find_job_locked(self, job_id: int) -> DownloadJob | None:
        for job in self._jobs:
            if job.job_id == job_id:
                return job
        return None

    def _run_loop(self) -> None:
        while True:
            with self._cond:
                while not self._closed and not self._queue:
                    self._cond.wait()
                if self._closed and not self._queue:
                    return
                job_id = self._queue.popleft()
                job = self._find_job_locked(job_id)
                if job is None:
                    continue
                if job.cancel_event.is_set():
                    job.status = "cancelled"
                    for entry in job.files:
                        if entry.kind != "skipped" and entry.status == "queued":
                            entry.status = "cancelled"
                    job.finished_at = self._clock()
                    self._completed_unseen.append(job.job_id)
                    self._mark_dirty()
                    continue
                job.status = "running"
                job.started_at = self._clock()
                self._mark_dirty()
            self._execute_job(job)

    def _execute_job(self, job: DownloadJob) -> None:
        cancel_ev = job.cancel_event
        gen_entries = [e for e in job.files if e.kind == "generated" and e.generated is not None]
        remote_entries = [e for e in job.files if e.kind == "remote" and e.task is not None]

        # 1. Materialize generated text/JSON/Markdown files
        for entry in gen_entries:
            gen = entry.generated
            assert gen is not None
            if cancel_ev.is_set():
                with self._lock:
                    entry.status = "cancelled"
                    self._mark_dirty()
                continue
            try:
                gen.dest_path.parent.mkdir(parents=True, exist_ok=True)
                data_bytes = gen.content.encode("utf-8")
                gen.dest_path.write_text(gen.content, encoding="utf-8")
                with self._lock:
                    entry.status = "done"
                    entry.bytes_done = len(data_bytes)
                    entry.total_bytes = len(data_bytes)
                    job.written_paths.append(gen.dest_path.resolve())
                    self._mark_dirty()
            except OSError as exc:
                with self._lock:
                    entry.status = "failed"
                    entry.error = str(exc)
                    self._mark_dirty()

        # 2. Download remote assets concurrently (max 4 workers)
        if remote_entries:
            tasks = [e.task for e in remote_entries if e.task is not None]
            entry_last_ts: dict[int, float] = {}
            entry_last_bytes: dict[int, int] = {}
            job_samples: deque[tuple[float, int]] = deque()

            def _update_speed_locked(idx: int, entry: DownloadFileEntry, delta: int, now: float) -> None:
                prev_ts = entry_last_ts.get(idx, now)
                prev_b = entry_last_bytes.get(idx, 0)
                dt = now - prev_ts
                acc_b = prev_b + delta
                if dt >= 0.15:
                    inst = acc_b / dt
                    if entry.speed_bps <= 0.0:
                        entry.speed_bps = inst
                    else:
                        entry.speed_bps = _EWMA_ALPHA * inst + (1.0 - _EWMA_ALPHA) * entry.speed_bps
                    entry_last_ts[idx] = now
                    entry_last_bytes[idx] = 0
                else:
                    entry_last_ts.setdefault(idx, now)
                    entry_last_bytes[idx] = acc_b

                job_samples.append((now, delta))
                cutoff = now - _SPEED_WINDOW_SEC
                while job_samples and job_samples[0][0] < cutoff:
                    job_samples.popleft()
                if job_samples:
                    span = max(0.15, now - job_samples[0][0])
                    job.aggregate_speed_bps = sum(b for _, b in job_samples) / span

            def _on_progress(ev: dict[str, Any]) -> None:
                phase = ev.get("phase")
                idx = int(ev["index"])
                if not (0 <= idx < len(remote_entries)):
                    return
                entry = remote_entries[idx]
                now = self._clock()
                with self._lock:
                    if phase == "start":
                        entry.status = "downloading"
                        entry.bytes_done = 0
                        entry.speed_bps = 0.0
                        entry_last_ts[idx] = now
                        entry_last_bytes[idx] = 0
                    elif phase == "bytes":
                        delta = int(ev.get("delta") or 0)
                        if ev.get("total_bytes") is not None:
                            entry.total_bytes = int(ev["total_bytes"])
                        entry.bytes_done += delta
                        if delta > 0:
                            _update_speed_locked(idx, entry, delta, now)
                    elif phase == "retry":
                        entry.bytes_done = 0
                        entry.speed_bps = 0.0
                        entry_last_ts[idx] = now
                        entry_last_bytes[idx] = 0
                    elif phase == "done":
                        res: DownloadResult = ev["result"]
                        entry.speed_bps = 0.0
                        if res.status == "downloaded":
                            entry.status = "done"
                            entry.bytes_done = res.bytes_written
                            if entry.total_bytes is None or entry.total_bytes < res.bytes_written:
                                entry.total_bytes = res.bytes_written
                            job.downloaded_paths.append(res.task.dest_path.resolve())
                        elif res.status == "skipped":
                            entry.status = "skipped"
                            entry.bytes_done = 0
                        elif res.status == "cancelled":
                            entry.status = "cancelled"
                        else:
                            entry.status = "failed"
                            entry.error = res.error or "download failed"
                    self._mark_dirty()

            downloader = ConcurrentDownloader(
                self.client,
                max_workers=self.max_workers,
                skip_existing=job.skip_existing,
                chunk_size=256 * 1024,
                progress_callback=_on_progress,
                cancel_event=cancel_ev,
            )
            downloader.download_all(tasks, deduplicate=False)

        with self._lock:
            job.aggregate_speed_bps = 0.0
            job.finished_at = self._clock()
            if job.failed_files > 0:
                job.status = "failed"
            elif cancel_ev.is_set() and job.cancelled_files > 0:
                job.status = "cancelled"
            elif job.cancelled_files > 0 and job.done_files == 0 and job.skipped_files == 0:
                job.status = "cancelled"
            else:
                job.status = "done"
            self._completed_unseen.append(job.job_id)
            self._mark_dirty()

    def cancel_job(self, job_id: int) -> bool:
        with self._lock:
            job = self._find_job_locked(job_id)
            if job is None or job.status not in ("queued", "running"):
                return False
            job.cancel_event.set()
            if job.status == "queued":
                job.status = "cancelled"
                for entry in job.files:
                    if entry.kind != "skipped" and entry.status == "queued":
                        entry.status = "cancelled"
                job.finished_at = self._clock()
                try:
                    self._queue.remove(job_id)
                except ValueError:
                    pass
                self._completed_unseen.append(job.job_id)
            self._mark_dirty()
            return True

    def cancel_all(self) -> int:
        count = 0
        with self._lock:
            if self._active_confirm is not None:
                self._active_confirm.cancel_event.set()
            for job in self._jobs:
                if job.status in ("queued", "running"):
                    job.cancel_event.set()
                    count += 1
                    if job.status == "queued":
                        job.status = "cancelled"
                        for entry in job.files:
                            if entry.kind != "skipped" and entry.status == "queued":
                                entry.status = "cancelled"
                        job.finished_at = self._clock()
                        self._completed_unseen.append(job.job_id)
            self._queue.clear()
            if count:
                self._mark_dirty()
        return count

    def retry_failed(self, job_id: int) -> DownloadJob | None:
        with self._lock:
            job = self._find_job_locked(job_id)
            if job is None:
                return None
            retry_dl = [
                f.task
                for f in job.files
                if f.kind == "remote" and f.status in ("failed", "cancelled") and f.task is not None
            ]
            retry_gen = [
                f.generated
                for f in job.files
                if f.kind == "generated" and f.status in ("failed", "cancelled") and f.generated is not None
            ]
            if not retry_dl and not retry_gen:
                return None
            plan = ExportPlan(downloads=retry_dl, generated=retry_gen)
            label = f"{job.label} (retry)"
            out_dir = job.output_dir
            targets = job.targets
            skip_existing = job.skip_existing
            copy_on_download = job.copy_on_download
            open_on_download = job.open_on_download
        return self.enqueue_job(
            label=label,
            plan=plan,
            output_dir=out_dir,
            targets=targets,
            used_selection=False,
            selected_ids=frozenset(),
            skip_existing=skip_existing,
            copy_on_download=copy_on_download,
            open_on_download=open_on_download,
        )

    def clear_finished(self) -> int:
        with self._lock:
            before = len(self._jobs)
            self._jobs = [j for j in self._jobs if j.status in ("queued", "running")]
            removed = before - len(self._jobs)
            if removed:
                self._mark_dirty()
            return removed

    def toggle_job_expanded(self, job_id: int) -> bool:
        with self._lock:
            job = self._find_job_locked(job_id)
            if job is None:
                return False
            job.expanded = not job.expanded
            self._mark_dirty()
            return True

    def set_job_expanded(self, job_id: int, expanded: bool) -> bool:
        with self._lock:
            job = self._find_job_locked(job_id)
            if job is None or job.expanded == expanded:
                return False
            job.expanded = expanded
            self._mark_dirty()
            return True

    def set_post_messages(self, job_id: int, messages: Sequence[str]) -> None:
        with self._lock:
            job = self._find_job_locked(job_id)
            if job is not None:
                job.post_messages = list(messages)
                self._mark_dirty()

    def has_active(self) -> bool:
        with self._lock:
            return any(j.status in ("queued", "running") for j in self._jobs)

    def has_active_planning(self) -> bool:
        with self._lock:
            return self._active_confirm is not None and self._active_confirm.planning

    def consume_dirty(self) -> bool:
        with self._lock:
            dirty = self._dirty
            self._dirty = False
            return dirty

    def consume_completed(self) -> list[DownloadJob]:
        with self._lock:
            if not self._completed_unseen:
                return []
            ids = list(self._completed_unseen)
            self._completed_unseen.clear()
            out: list[DownloadJob] = []
            for jid in ids:
                job = self._find_job_locked(jid)
                if job is not None:
                    out.append(job.snapshot_copy())
            return out

    def snapshot(self) -> list[DownloadJob]:
        with self._lock:
            return [j.snapshot_copy() for j in self._jobs]

    def close(self, *, timeout: float = 2.0) -> None:
        with self._cond:
            self._closed = True
            if self._active_confirm is not None:
                self._active_confirm.cancel_event.set()
                self._active_confirm = None
            for job in self._jobs:
                if job.status in ("queued", "running"):
                    job.cancel_event.set()
            self._queue.clear()
            worker = self._worker
            plan_thread = self._plan_thread
            self._cond.notify_all()
        cur = threading.current_thread()
        if plan_thread is not None and plan_thread is not cur:
            plan_thread.join(timeout=timeout)
        if worker is not None and worker is not cur:
            worker.join(timeout=timeout)


def format_job_summary(job: DownloadJob) -> str:
    """Format a concise completion summary string for *job*."""
    return _format_job_summary(job)


def format_download_header_badge(
    jobs: Sequence[DownloadJob],
    *,
    seen: bool = False,
) -> tuple[str, str] | None:
    """Return ``(badge_text, style_spec)`` for the TUI header suffix, or ``None``."""
    if not jobs:
        return None
    active = [j for j in jobs if j.status in ("queued", "running")]
    if active:
        done = sum(j.completed_files for j in active)
        total = sum(j.total_files for j in active)
        tb_vals = [j.total_bytes for j in active]
        if total > 0 and all(v is not None and v > 0 for v in tb_vals):
            total_b = sum(v for v in tb_vals if v is not None)
            done_b = sum(j.bytes_done for j in active)
            pct = int(round(min(1.0, done_b / total_b) * 100))
            return (f"[↓ {done}/{total} {pct}%]", _THEME.status_info_strong)
        return (f"[↓ {done}/{total}]", _THEME.status_info_strong)

    failed = [j for j in jobs if j.status == "failed"]
    if failed:
        err_count = sum(j.failed_files for j in failed) or len(failed)
        return (f"[↓ {err_count} err]", _THEME.status_error_strong)

    if not seen:
        done_jobs = [j for j in jobs if j.status == "done"]
        if done_jobs:
            count = sum(j.done_files for j in done_jobs)
            return (f"[↓ {count} done]", _THEME.status_success_strong)
    return None


def format_download_footer_bar(
    jobs: Sequence[DownloadJob],
    max_w: int,
    *,
    display_width: DisplayWidthFn = _default_display_width,
    truncate_cells: TruncateFn = _default_truncate,
) -> str | None:
    """Return a compact single-line progress bar string for the TUI footer when active."""
    active = [j for j in jobs if j.status in ("queued", "running")]
    if not active:
        return None
    job = next((j for j in active if j.status == "running"), active[0])
    done = job.completed_files
    total = job.total_files
    frac = job.progress_fraction
    pct = int(round(frac * 100))
    hint = " · [t] tasks"
    bytes_part = ""
    if job.total_bytes is not None and job.total_bytes > 0:
        bytes_part = f" · {format_bytes(job.bytes_done)}/{format_bytes(job.total_bytes)}"
    elif job.bytes_done > 0:
        bytes_part = f" · {format_bytes(job.bytes_done)}"
    speed_part = f" · {format_bytes(int(job.speed_bps))}/s" if job.speed_bps > 1.0 else ""
    eta_part = f" · ETA {format_eta(job.eta_seconds)}" if job.eta_seconds is not None else ""

    bar_w = 10
    full = f"↓ [{render_progress_bar(frac, bar_w)}] {pct}% ({done}/{total}){bytes_part}{speed_part}{eta_part}{hint}"
    if display_width(full) <= max_w:
        return full
    no_eta = f"↓ [{render_progress_bar(frac, bar_w)}] {pct}% ({done}/{total}){bytes_part}{speed_part}{hint}"
    if display_width(no_eta) <= max_w:
        return no_eta
    compact = f"↓ [{render_progress_bar(frac, 8)}] {pct}% ({done}/{total}){hint}"
    if display_width(compact) <= max_w:
        return compact
    tiny = f"↓ {done}/{total} {pct}%{hint}"
    return truncate_cells(tiny, max_w)


def _pad_to_width(text: str, width: int, display_width: DisplayWidthFn) -> str:
    pad = width - display_width(text)
    return text + (" " * max(0, pad))


def build_confirm_overlay_lines(
    confirm: DownloadConfirmState,
    inner_w: int,
    inner_h: int,
    spinner: str,
    *,
    display_width: DisplayWidthFn = _default_display_width,
    truncate_cells: TruncateFn = _default_truncate,
    sanitize: SanitizeFn = _default_sanitize,
    style: StyleFn = _default_style,
) -> tuple[str, list[str], str]:
    """Build ``(panel_title, lines, footer_hints)`` for the download confirmation overlay."""
    clean_label = sanitize(confirm.label)
    title = f"Download Confirmation ({clean_label})"

    if confirm.planning:
        scan_target = sanitize(confirm.scanning_label or confirm.label)
        lines = [
            style(
                truncate_cells(
                    f"{spinner} Scanning {scan_target}... ({confirm.scanned_count} item(s) found)",
                    inner_w,
                ),
                _THEME.status_info_strong,
            ),
            "",
            style(truncate_cells(f"Destination: {_shorten_home(confirm.output_dir)}", inner_w), _THEME.text_muted),
        ]
        return title, lines[:inner_h], "[Esc] Cancel scan"

    if confirm.plan_error:
        lines = [
            style(truncate_cells(f"Planning failed: {sanitize(confirm.plan_error)}", inner_w), _THEME.status_error_strong),
            "",
            style("Press Esc to return to browser.", _THEME.text_muted),
        ]
        return title, lines[:inner_h], "[Esc] Close"

    plan = confirm.plan or ExportPlan()
    lines = []

    if confirm.editing_path:
        path_line = f"Destination: {sanitize(confirm.path_buffer)}_"
        lines.append(style(truncate_cells(path_line, inner_w), _THEME.status_warning_strong))
        hint = confirm.path_hint or "Tab to complete directory · Enter to apply · Esc to cancel"
        lines.append(style(truncate_cells(f"  {sanitize(hint)}", inner_w), _THEME.text_muted))
    else:
        dest_disp = sanitize(_shorten_home(confirm.output_dir))
        prefix = "Destination:  "
        suffix = "  [p] edit path"
        if display_width(prefix) + display_width(dest_disp) + display_width(suffix) <= inner_w:
            gap = inner_w - display_width(prefix) - display_width(dest_disp) - display_width(suffix)
            dest_row = style(prefix, _THEME.status_info_strong) + dest_disp + (" " * gap) + style(suffix, _THEME.text_muted)
        else:
            dest_row = style(prefix, _THEME.status_info_strong) + truncate_cells(
                dest_disp, max(4, inner_w - display_width(prefix))
            )
        lines.append(dest_row)

    exist_mode = "Skip" if confirm.skip_existing else "Overwrite"
    copy_mode = "On" if confirm.copy_on_download else "Off"
    open_mode = "On" if confirm.open_on_download else "Off"
    opts_prefix = "Options:      "
    opts_rest = f"[o] Existing: {exist_mode}   [c] Copy: {copy_mode}   [x] Open: {open_mode}"
    opts_plain = opts_prefix + opts_rest
    if display_width(opts_plain) <= inner_w:
        exist_st = _THEME.text_muted if confirm.skip_existing else _THEME.status_warning_strong
        copy_st = _THEME.status_success if confirm.copy_on_download else _THEME.text_muted
        open_st = _THEME.status_success if confirm.open_on_download else _THEME.text_muted
        opts_line = (
            style(opts_prefix, _THEME.status_info_strong)
            + style("[o]", _THEME.text_muted)
            + " Existing: "
            + style(exist_mode, exist_st)
            + "   "
            + style("[c]", _THEME.text_muted)
            + " Copy: "
            + style(copy_mode, copy_st)
            + "   "
            + style("[x]", _THEME.text_muted)
            + " Open: "
            + style(open_mode, open_st)
        )
    elif inner_w > display_width(opts_prefix):
        opts_line = style(opts_prefix, _THEME.status_info_strong) + truncate_cells(
            opts_rest, inner_w - display_width(opts_prefix)
        )
    else:
        opts_line = truncate_cells(opts_plain, inner_w)
    lines.append(opts_line)

    remote_bytes = sum(dl.expected_size for dl in plan.downloads if dl.expected_size)
    existing_count = sum(1 for dl in plan.downloads if would_skip_existing(dl))
    sum_parts: list[str] = []
    if plan.downloads:
        size_note = f" ({format_bytes(remote_bytes)})" if remote_bytes > 0 else ""
        sum_parts.append(f"{len(plan.downloads)} remote{size_note}")
    if plan.generated:
        sum_parts.append(f"{len(plan.generated)} text")
    if existing_count:
        verb = "existing (skip)" if confirm.skip_existing else "existing (overwrite)"
        sum_parts.append(f"{existing_count} {verb}")
    if plan.skipped:
        sum_parts.append(f"{len(plan.skipped)} unsupported")
    summary_text = "Summary:      " + (" · ".join(sum_parts) if sum_parts else "Nothing downloadable")
    lines.append(
        style(
            truncate_cells(summary_text, inner_w),
            _THEME.status_warning_strong if not confirm.has_work else _THEME.text_default,
        )
    )

    lines.append(style("─" * max(4, inner_w), _THEME.text_muted))

    if not confirm.has_work and not plan.skipped:
        lines.append(style("Nothing downloadable selected.", _THEME.status_warning_strong))
        return title, lines[:inner_h], "[Esc] Close"

    # Build item table rows
    rows: list[tuple[str, str, str, str, str]] = []
    for dl in plan.downloads:
        exists = would_skip_existing(dl)
        ext = dl.dest_path.suffix.lstrip(".").upper() or "FILE"
        if exists:
            status_lbl = "EXISTS" if confirm.skip_existing else "OVERWRITE"
            st_style = _THEME.text_muted if confirm.skip_existing else _THEME.status_warning_strong
        else:
            status_lbl = "NEW"
            st_style = _THEME.status_success
        rows.append((sanitize(dl.dest_path.name), ext[:8], format_bytes(dl.expected_size), status_lbl, st_style))
    for gen in plan.generated:
        g_size = len(gen.content.encode("utf-8"))
        rows.append((sanitize(gen.dest_path.name), "TEXT", format_bytes(g_size), "GEN", _THEME.status_info))
    for item in plan.skipped:
        rows.append((sanitize(item), "N/A", "--", "SKIP", _THEME.text_muted))

    # Column widths
    status_w = 10
    size_w = 9
    type_w = 8
    fixed = status_w + size_w + type_w + 5
    name_w = max(10, inner_w - fixed)

    hdr = (
        f"  {_pad_to_width('Filename', name_w, display_width)} "
        f"{_pad_to_width('Type', type_w, display_width)} "
        f"{'Size':>{size_w}}  "
        f"{_pad_to_width('Status', status_w, display_width)}"
    )
    lines.append(style(truncate_cells(hdr, inner_w), _THEME.text_muted_strong))

    list_avail = max(1, inner_h - len(lines))
    max_scroll = max(0, len(rows) - list_avail)
    scroll = max(0, min(confirm.scroll, max_scroll))
    confirm.scroll = scroll
    visible = rows[scroll : scroll + list_avail]
    reserve_more = len(rows) > list_avail and list_avail > 1
    if reserve_more:
        visible = rows[scroll : scroll + list_avail - 1]

    for fname, ftype, fsize, st_lbl, st_style in visible:
        c_name = _pad_to_width(truncate_cells(fname, name_w), name_w, display_width)
        c_type = _pad_to_width(truncate_cells(ftype, type_w), type_w, display_width)
        c_size = f"{fsize:>{size_w}}"
        c_stat = _pad_to_width(st_lbl, status_w, display_width)
        line_style = _THEME.text_muted if st_lbl in ("EXISTS", "SKIP") else _THEME.text_default
        row_prefix = f"  {c_name} {c_type} {c_size}  "
        rendered = (style(row_prefix, line_style) if line_style else row_prefix) + style(c_stat, st_style)
        lines.append(rendered)

    if reserve_more:
        remaining = len(rows) - (scroll + len(visible))
        if remaining > 0:
            lines.append(style(f"  … (↑/↓ scroll, {remaining} more)", _THEME.text_muted))
        else:
            lines.append(style(f"  … (↑/↓ scroll, {scroll} above)", _THEME.text_muted))

    if confirm.editing_path:
        hints = "[Tab] Complete dir · [Enter] Apply · [Esc] Cancel edit"
    elif confirm.has_work:
        hints = "[Enter] Start · [p] Path · [o] Overwrite · [c] Copy · [x] Open · [Esc] Cancel"
    else:
        hints = "[Esc] Close"
    return title, lines[:inner_h], hints


@dataclass(frozen=True)
class DownloadRowTarget:
    """Flattened selectable row inside the Downloads overlay."""

    job_id: int
    file_index: int | None  # None means job header row


def flatten_download_rows(jobs: Sequence[DownloadJob]) -> list[DownloadRowTarget]:
    """Return ordered selectable row targets (newest jobs first)."""
    targets: list[DownloadRowTarget] = []
    for job in reversed(jobs):
        targets.append(DownloadRowTarget(job_id=job.job_id, file_index=None))
        if job.expanded:
            for idx in range(len(job.files)):
                targets.append(DownloadRowTarget(job_id=job.job_id, file_index=idx))
    return targets


def build_downloads_overlay_lines(
    jobs: Sequence[DownloadJob],
    cursor: int,
    scroll: int,
    inner_w: int,
    inner_h: int,
    spinner: str,
    *,
    display_width: DisplayWidthFn = _default_display_width,
    truncate_cells: TruncateFn = _default_truncate,
    sanitize: SanitizeFn = _default_sanitize,
    style: StyleFn = _default_style,
) -> tuple[str, list[str], str, int, int]:
    """Build ``(panel_title, lines, footer_hints, clamped_cursor, clamped_scroll)``."""
    active_count = sum(1 for j in jobs if j.status in ("queued", "running"))
    done_count = sum(1 for j in jobs if j.status == "done")
    err_count = sum(1 for j in jobs if j.status == "failed")
    parts: list[str] = []
    if active_count:
        parts.append(f"{active_count} active")
    if done_count:
        parts.append(f"{done_count} completed")
    if err_count:
        parts.append(f"{err_count} failed")
    title = f"Downloads ({' · '.join(parts)})" if parts else "Downloads"
    hints = "[j/k] Select · [h/l] Fold/Open · [x] Cancel · [r] Retry · [o] Open · [c] Clear · [Esc/t] Close"

    if not jobs:
        empty_lines = [
            style("No downloads yet.", _THEME.text_strong),
            "",
            style("Press d or D on any item or folder to start a background download.", _THEME.text_muted),
        ]
        return title, empty_lines[:inner_h], "[Esc/t] Close", 0, 0

    lines: list[str] = []

    # Section 1: Active job summary & live worker bars
    active_job = next((j for j in jobs if j.status == "running"), None)
    if active_job is None:
        active_job = next((j for j in jobs if j.status == "queued"), None)
    if active_job is not None:
        clean_lbl = sanitize(active_job.label)
        dest_str = sanitize(_shorten_home(active_job.output_dir))
        hdr_line = f"{spinner} Active: {clean_lbl} → {dest_str}"
        lines.append(style(truncate_cells(hdr_line, inner_w), _THEME.status_info_strong))
        frac = active_job.progress_fraction
        pct = int(round(frac * 100))
        bar_w = max(8, min(24, inner_w - 48))
        bytes_txt = (
            f"{format_bytes(active_job.bytes_done)}/{format_bytes(active_job.total_bytes)}"
            if active_job.total_bytes is not None
            else format_bytes(active_job.bytes_done)
        )
        spd = f" · {format_bytes(int(active_job.speed_bps))}/s" if active_job.speed_bps > 1.0 else ""
        eta = f" · ETA {format_eta(active_job.eta_seconds)}" if active_job.eta_seconds is not None else ""
        tot_line = (
            f"Total:  [{render_progress_bar(frac, bar_w)}] {pct:3d}%  "
            f"{active_job.completed_files}/{active_job.total_files} files · {bytes_txt}{spd}{eta}"
        )
        lines.append(truncate_cells(tot_line, inner_w))

        in_prog = [f for f in active_job.files if f.status == "downloading"][:4]
        if in_prog and inner_h >= 12:
            for wf in in_prog:
                w_frac = (
                    min(1.0, wf.bytes_done / wf.total_bytes)
                    if wf.total_bytes and wf.total_bytes > 0
                    else 0.0
                )
                w_pct = f"{int(round(w_frac * 100)):3d}%" if wf.total_bytes else " --%"
                w_bar_w = 12
                w_size = (
                    f"{format_bytes(wf.bytes_done)}/{format_bytes(wf.total_bytes)}"
                    if wf.total_bytes
                    else format_bytes(wf.bytes_done)
                )
                w_spd = f" {format_bytes(int(wf.speed_bps))}/s" if wf.speed_bps > 1.0 else ""
                meta = f"[{render_progress_bar(w_frac, w_bar_w)}] {w_pct}  {w_size}{w_spd}"
                name_budget = max(8, inner_w - display_width(meta) - 4)
                w_name = _pad_to_width(truncate_cells(sanitize(wf.name), name_budget), name_budget, display_width)
                lines.append(truncate_cells(f"  {w_name}  {meta}", inner_w))
        lines.append(style("─" * max(4, inner_w), _THEME.text_muted))

    # Section 2: Scrollable Queue & History
    targets = flatten_download_rows(jobs)
    job_map = {j.job_id: j for j in jobs}
    clamped_cursor = max(0, min(cursor, max(0, len(targets) - 1)))

    list_avail = max(1, inner_h - len(lines))
    clamped_scroll = max(0, min(scroll, max(0, len(targets) - list_avail)))
    if clamped_cursor < clamped_scroll:
        clamped_scroll = clamped_cursor
    elif clamped_cursor >= clamped_scroll + list_avail:
        clamped_scroll = clamped_cursor - list_avail + 1

    for row_idx in range(clamped_scroll, min(len(targets), clamped_scroll + list_avail)):
        target = targets[row_idx]
        job = job_map[target.job_id]
        is_cur = row_idx == clamped_cursor
        marker = style("▎", _THEME.cursor_browse) if is_cur else " "

        if target.file_index is None:
            arrow = "▾" if job.expanded else "▸"
            if job.status == "running":
                st_sym, st_style = spinner, _THEME.status_info_strong
            elif job.status == "queued":
                st_sym, st_style = "·", _THEME.text_muted
            elif job.status == "done":
                st_sym, st_style = "✓", _THEME.status_success_strong
            elif job.status == "cancelled":
                st_sym, st_style = "⊘", _THEME.status_warning_strong
            else:
                st_sym, st_style = "✗", _THEME.status_error_strong
            j_meta = f"{job.completed_files}/{job.total_files} · {job.status}"
            if job.failed_files:
                j_meta += f" ({job.failed_files} err)"
            dest_short = sanitize(_shorten_home(job.output_dir))
            title_part = f"{arrow} {st_sym} {sanitize(job.label)} → {dest_short}"
            max_title = max(8, inner_w - display_width(j_meta) - 4)
            t_disp = _pad_to_width(truncate_cells(title_part, max_title), max_title, display_width)
            row_str = f"{marker} {style(t_disp, _THEME.text_strong if is_cur else _THEME.text_default)}  {style(j_meta, st_style)}"
            lines.append(row_str)
        else:
            entry = job.files[target.file_index]
            if entry.status == "done":
                sym, st_style = "✓", _THEME.status_success
                tail = f"{format_bytes(entry.bytes_done)}  done"
            elif entry.status == "downloading":
                sym, st_style = "↓", _THEME.status_info
                if entry.total_bytes and entry.total_bytes > 0:
                    epct = int(round(min(1.0, entry.bytes_done / entry.total_bytes) * 100))
                    tail = f"{epct}%  {format_bytes(entry.bytes_done)}/{format_bytes(entry.total_bytes)}"
                else:
                    tail = format_bytes(entry.bytes_done)
            elif entry.status == "skipped":
                sym, st_style = "↷", _THEME.text_muted
                reason = entry.error or "existing"
                tail = f"skipped ({reason})"
            elif entry.status == "cancelled":
                sym, st_style = "⊘", _THEME.status_warning
                tail = "cancelled"
            elif entry.status == "failed":
                sym, st_style = "✗", _THEME.status_error_strong
                err = sanitize(entry.error or "error")
                tail = f"{err}  [r] retry"
            else:
                sym, st_style = "·", _THEME.text_muted
                tail = f"{format_bytes(entry.expected_size)}  queued"

            max_tail = max(12, inner_w // 2)
            tail_disp = truncate_cells(tail, max_tail)
            name_budget = max(8, inner_w - display_width(tail_disp) - 8)
            n_disp = _pad_to_width(truncate_cells(sanitize(entry.name), name_budget), name_budget, display_width)
            name_style = _THEME.text_strong if is_cur else (_THEME.text_muted if entry.status == "skipped" else _THEME.text_default)
            lines.append(
                f"{marker}   {style(sym, st_style)} {style(n_disp, name_style) if name_style else n_disp}  "
                f"{style(tail_disp, st_style)}"
            )

    return title, lines[:inner_h], hints, clamped_cursor, clamped_scroll
