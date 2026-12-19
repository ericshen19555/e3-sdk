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

"""Concurrent streaming file downloader with atomic writes and collision safety."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from e3_sdk.core.client import MoodleClient
from e3_sdk.core.errors import E3Error
from e3_sdk.core.files import deduplicate_filename, sanitize_filename

DownloadStatus = Literal["downloaded", "skipped", "failed"]
ProgressCallback = Callable[[dict[str, Any]], None]


@dataclass(frozen=True, slots=True)
class DownloadTask:
    """A single file download target."""

    url: str
    dest_path: Path
    expected_size: int | None = None
    label: str | None = None
    modified_time: int | None = None


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """Outcome of executing a :class:`DownloadTask`."""

    task: DownloadTask
    status: DownloadStatus
    bytes_written: int = 0
    error: str | None = None


def resolve_collision_free_paths(tasks: Sequence[DownloadTask]) -> list[DownloadTask]:
    """Sanitize basenames and deduplicate collisions within each target directory."""
    used_by_dir: dict[Path, set[str]] = {}
    resolved: list[DownloadTask] = []
    for task in tasks:
        parent = task.dest_path.parent
        used = used_by_dir.setdefault(parent, set())
        clean_name = sanitize_filename(task.dest_path.name)
        unique_name = deduplicate_filename(clean_name, used)
        resolved.append(
            DownloadTask(
                url=task.url,
                dest_path=parent / unique_name,
                expected_size=task.expected_size,
                label=task.label,
                modified_time=task.modified_time,
            )
        )
    return resolved


class ConcurrentDownloader:
    """Stream files concurrently with a capped worker pool (default 4)."""

    def __init__(
        self,
        client: MoodleClient,
        *,
        max_workers: int = 4,
        skip_existing: bool = True,
        max_retries: int = 2,
        chunk_size: int = 1024 * 1024,
        retry_backoff: float = 1.0,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be >= 1")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        self.client = client
        self.max_workers = max_workers
        self.skip_existing = skip_existing
        self.max_retries = max_retries
        self.chunk_size = chunk_size
        self.retry_backoff = retry_backoff
        self.progress_callback = progress_callback
        self._dir_lock = threading.Lock()

    def _should_skip(self, task: DownloadTask) -> bool:
        if not self.skip_existing or not task.dest_path.exists():
            return False
        if task.modified_time and int(task.dest_path.stat().st_mtime) != task.modified_time:
            return False
        if task.expected_size is None or task.expected_size <= 0:
            return task.dest_path.stat().st_size > 0
        return task.dest_path.stat().st_size == task.expected_size

    def _run_one(
        self, task: DownloadTask, *, index: int, total: int, callback: ProgressCallback | None
    ) -> DownloadResult:
        def emit(phase: str, **data: Any) -> None:
            if callback is not None:
                callback({"phase": phase, "index": index, "total": total, **data})

        if self._should_skip(task):
            result = DownloadResult(task=task, status="skipped", bytes_written=0)
            emit("done", result=result)
            return result

        with self._dir_lock:
            task.dest_path.parent.mkdir(parents=True, exist_ok=True)

        emit("start", task=task)

        def on_bytes(delta: int, total_bytes: int | None) -> None:
            emit("bytes", task=task, delta=delta,
                 total_bytes=total_bytes if total_bytes is not None else task.expected_size)

        last_error: str | None = None
        for attempt in range(self.max_retries + 1):
            try:
                kwargs = {}
                if callback is not None and getattr(self.client, "SUPPORTS_PROGRESS", False):
                    kwargs["progress_callback"] = on_bytes
                written = self.client.download_stream(
                    task.url,
                    task.dest_path,
                    chunk_size=self.chunk_size,
                    **kwargs,
                )
                if task.modified_time and task.modified_time > 0:
                    os.utime(task.dest_path, (task.modified_time, task.modified_time))
                result = DownloadResult(task=task, status="downloaded", bytes_written=written)
                emit("done", result=result)
                return result
            except (E3Error, OSError) as exc:
                last_error = str(exc)
                if attempt < self.max_retries:
                    emit("retry", task=task)
                    time.sleep(self.retry_backoff * (attempt + 1))
        result = DownloadResult(task=task, status="failed", error=last_error)
        emit("done", result=result)
        return result

    def download_all(
        self,
        tasks: Sequence[DownloadTask],
        *,
        deduplicate: bool = False,
        progress_callback: ProgressCallback | None = None,
    ) -> list[DownloadResult]:
        """Execute all download tasks concurrently while preserving input order."""
        if not tasks:
            return []
        queue = resolve_collision_free_paths(tasks) if deduplicate else list(tasks)
        callback = progress_callback if progress_callback is not None else self.progress_callback
        results: list[DownloadResult | None] = [None] * len(queue)
        if self.max_workers == 1 or len(queue) == 1:
            return [self._run_one(task, index=i, total=len(queue), callback=callback)
                    for i, task in enumerate(queue)]

        with ThreadPoolExecutor(max_workers=min(self.max_workers, len(queue))) as executor:
            future_to_idx = {
                executor.submit(self._run_one, task, index=idx, total=len(queue), callback=callback): idx
                for idx, task in enumerate(queue)
            }
            for future in as_completed(future_to_idx):
                idx = future_to_idx[future]
                results[idx] = future.result()

        return [r for r in results if r is not None]
