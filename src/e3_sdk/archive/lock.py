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

"""Cross-platform non-blocking per-directory lock for course archive runs."""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_FILENAME = ".e3-archive.lock"


@contextmanager
def archive_lock(output_dir: Path | str) -> Iterator[bool]:
    """Acquire a non-blocking exclusive lock scoped to *output_dir*.

    Yields ``True`` when the lock is acquired and ``False`` when another
    process currently holds it. The lock file is intentionally left in place
    after release on POSIX to avoid the ``flock`` unlink race.
    """
    target = Path(output_dir).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    lock_path = target / LOCK_FILENAME

    fh = lock_path.open("a+", encoding="utf-8")
    acquired = False
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                yield False
                return
        else:
            import fcntl

            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            except OSError as exc:
                if exc.errno in (errno.EACCES, errno.EAGAIN):
                    yield False
                    return
                raise

        acquired = True
        fh.seek(0)
        fh.truncate(0)
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        yield True
    finally:
        if acquired:
            if sys.platform == "win32":
                import msvcrt

                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        fh.close()
