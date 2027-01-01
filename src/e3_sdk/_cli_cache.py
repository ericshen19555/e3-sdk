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

"""CLI-only two-tier read-only request cache (L1 memory + L2 SQLite with SWR)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import threading
import time
import zlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from e3_sdk.core.client import MoodleClient
from e3_sdk.core.guard import assert_read_only

_BATCH_WSFUNCTION = "tool_mobile_call_external_functions"
_DEFAULT_MAX_CACHE_BYTES = 50 * 1024 * 1024

_QUASI_STATIC_FUNCTIONS: frozenset[str] = frozenset(
    {
        "core_webservice_get_site_info",
        "core_enrol_get_users_courses",
        "core_course_get_courses_by_field",
        "core_user_get_course_user_profiles",
        "core_course_get_user_administration_options",
        "mod_forum_get_forums_by_courses",
    }
)

_CONTENT_FUNCTIONS: frozenset[str] = frozenset(
    {
        "core_course_get_contents",
        "mod_folder_get_folders_by_courses",
        "mod_page_get_pages_by_courses",
        "mod_forum_get_forum_discussions",
        "mod_forum_get_discussion_posts",
        "mod_assign_get_assignments",
        "mod_quiz_get_quizzes_by_courses",
        "mod_quiz_get_attempt_review",
        "mod_quiz_get_user_attempts",
        "mod_quiz_get_user_best_grade",
        "core_enrol_get_enrolled_users",
        "core_grades_get_gradable_users",
    }
)


def default_cache_path() -> Path:
    """Return the default SQLite cache path respecting ``XDG_CACHE_HOME``."""
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "e3-sdk" / "cache.db"


def make_scope(base_url: str, token: str | None) -> str:
    """Return an opaque scope hash isolating cache entries per site and token."""
    raw = f"{base_url}\0{token or ''}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _canonical_json(params: Mapping[str, Any] | None) -> str:
    return json.dumps(
        dict(params) if params else {},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )


def make_cache_key(wsfunction: str, params: Mapping[str, Any] | None = None) -> str:
    """Return a stable SHA-256 key for ``(wsfunction, params)``."""
    raw = f"{wsfunction}\0{_canonical_json(params)}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def ttl_policy(wsfunction: str) -> tuple[float, float]:
    """Return ``(fresh_ttl_sec, stale_ttl_sec)`` for a Moodle WS function."""
    name = wsfunction.strip()
    if name in _QUASI_STATIC_FUNCTIONS:
        return (900.0, 86400.0)
    if name in _CONTENT_FUNCTIONS:
        return (180.0, 43200.0)
    return (60.0, 900.0)


def _encode_payload(data: Any) -> bytes:
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return zlib.compress(encoded, level=6)


def _decode_payload(blob: bytes) -> Any:
    raw = zlib.decompress(blob)
    return json.loads(raw.decode("utf-8"))


class DiskCacheStore:
    """Thread-safe SQLite + zlib persistent cache store for read-only WS payloads."""

    def __init__(self, path: Path | str | None = None, *, max_bytes: int = _DEFAULT_MAX_CACHE_BYTES) -> None:
        self.path: Path = Path(path) if path is not None else default_cache_path()
        self.max_bytes: int = int(max_bytes)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                try:
                    os.chmod(self.path.parent, 0o700)
                except OSError:
                    pass
                conn = sqlite3.connect(
                    str(self.path),
                    timeout=3.0,
                    check_same_thread=False,
                )
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=3000")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS cache_entries (
                        scope      TEXT NOT NULL,
                        cache_key  TEXT NOT NULL,
                        wsfunction TEXT NOT NULL,
                        payload    BLOB NOT NULL,
                        fetched_at REAL NOT NULL,
                        last_used  REAL NOT NULL,
                        PRIMARY KEY (scope, cache_key)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_cache_last_used ON cache_entries (last_used)"
                )
                conn.commit()
                self._conn = conn
            except (sqlite3.Error, OSError):
                self._conn = None

    @property
    def available(self) -> bool:
        return self._conn is not None

    def get(self, scope: str, cache_key: str) -> tuple[Any, float] | None:
        if self._conn is None:
            return None
        now = time.time()
        with self._lock:
            if self._conn is None:
                return None
            try:
                row = self._conn.execute(
                    "SELECT payload, fetched_at FROM cache_entries WHERE scope = ? AND cache_key = ?",
                    (scope, cache_key),
                ).fetchone()
                if row is None:
                    return None
                blob, fetched_at = row
                data = _decode_payload(blob)
                self._conn.execute(
                    "UPDATE cache_entries SET last_used = ? WHERE scope = ? AND cache_key = ?",
                    (now, scope, cache_key),
                )
                self._conn.commit()
                return data, float(fetched_at)
            except (sqlite3.Error, zlib.error, ValueError, TypeError):
                return None

    def get_many(self, scope: str, cache_keys: Sequence[str]) -> dict[str, tuple[Any, float]]:
        if self._conn is None or not cache_keys:
            return {}
        unique_keys = list(dict.fromkeys(cache_keys))
        now = time.time()
        out: dict[str, tuple[Any, float]] = {}
        with self._lock:
            if self._conn is None:
                return {}
            try:
                for i in range(0, len(unique_keys), 200):
                    chunk = unique_keys[i : i + 200]
                    placeholders = ",".join("?" for _ in chunk)
                    rows = self._conn.execute(
                        f"SELECT cache_key, payload, fetched_at FROM cache_entries "
                        f"WHERE scope = ? AND cache_key IN ({placeholders})",
                        [scope, *chunk],
                    ).fetchall()
                    hit_keys: list[str] = []
                    for key, blob, fetched_at in rows:
                        try:
                            out[str(key)] = (_decode_payload(blob), float(fetched_at))
                            hit_keys.append(str(key))
                        except (zlib.error, ValueError, TypeError):
                            continue
                    if hit_keys:
                        upd_ph = ",".join("?" for _ in hit_keys)
                        self._conn.execute(
                            f"UPDATE cache_entries SET last_used = ? "
                            f"WHERE scope = ? AND cache_key IN ({upd_ph})",
                            [now, scope, *hit_keys],
                        )
                if out:
                    self._conn.commit()
            except sqlite3.Error:
                return {}
        return out

    def put(self, scope: str, cache_key: str, wsfunction: str, data: Any, fetched_at: float | None = None) -> None:
        self.put_many(scope, [(cache_key, wsfunction, data, time.time() if fetched_at is None else fetched_at)])

    def put_many(
        self,
        scope: str,
        items: Sequence[tuple[str, str, Any, float]],
    ) -> None:
        if self._conn is None or not items:
            return
        rows: list[tuple[str, str, str, bytes, float, float]] = []
        now = time.time()
        for cache_key, wsfunction, data, fetched_at in items:
            try:
                blob = _encode_payload(data)
            except (TypeError, ValueError, zlib.error):
                continue
            rows.append((scope, cache_key, wsfunction, blob, float(fetched_at), now))
        if not rows:
            return
        with self._lock:
            if self._conn is None:
                return
            try:
                self._conn.executemany(
                    """
                    INSERT INTO cache_entries (scope, cache_key, wsfunction, payload, fetched_at, last_used)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(scope, cache_key) DO UPDATE SET
                        wsfunction = excluded.wsfunction,
                        payload = excluded.payload,
                        fetched_at = excluded.fetched_at,
                        last_used = excluded.last_used
                    """,
                    rows,
                )
                self._conn.commit()
                self._prune_locked()
            except sqlite3.Error:
                pass

    def _prune_locked(self) -> None:
        if self._conn is None or self.max_bytes <= 0:
            return
        try:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(LENGTH(payload)), 0), COUNT(*) FROM cache_entries"
            ).fetchone()
            if not row:
                return
            total_bytes, count = int(row[0] or 0), int(row[1] or 0)
            if total_bytes <= self.max_bytes or count == 0:
                return
            target = int(self.max_bytes * 0.8)
            victim_rows = self._conn.execute(
                "SELECT scope, cache_key, LENGTH(payload) FROM cache_entries ORDER BY last_used ASC"
            ).fetchall()
            to_delete: list[tuple[str, str]] = []
            for scope, key, size in victim_rows:
                to_delete.append((str(scope), str(key)))
                total_bytes -= int(size or 0)
                if total_bytes <= target:
                    break
            if to_delete:
                self._conn.executemany(
                    "DELETE FROM cache_entries WHERE scope = ? AND cache_key = ?",
                    to_delete,
                )
                self._conn.commit()
        except sqlite3.Error:
            pass

    def prune_if_needed(self) -> None:
        with self._lock:
            self._prune_locked()

    def clear(self, *, scope: str | None = None) -> int:
        if self._conn is None:
            return 0
        with self._lock:
            if self._conn is None:
                return 0
            try:
                if scope is None:
                    cur = self._conn.execute("DELETE FROM cache_entries")
                else:
                    cur = self._conn.execute("DELETE FROM cache_entries WHERE scope = ?", (scope,))
                self._conn.commit()
                return int(cur.rowcount or 0)
            except sqlite3.Error:
                return 0

    def stats(self, *, scope: str | None = None) -> dict[str, Any]:
        if self._conn is None:
            return {"path": str(self.path), "entries": 0, "payload_bytes": 0, "file_bytes": 0}
        with self._lock:
            if self._conn is None:
                return {"path": str(self.path), "entries": 0, "payload_bytes": 0, "file_bytes": 0}
            try:
                if scope is None:
                    row = self._conn.execute(
                        "SELECT COUNT(*), COALESCE(SUM(LENGTH(payload)), 0) FROM cache_entries"
                    ).fetchone()
                else:
                    row = self._conn.execute(
                        "SELECT COUNT(*), COALESCE(SUM(LENGTH(payload)), 0) FROM cache_entries WHERE scope = ?",
                        (scope,),
                    ).fetchone()
                entries, payload_bytes = int(row[0] or 0), int(row[1] or 0)
            except sqlite3.Error:
                entries, payload_bytes = 0, 0
        try:
            file_bytes = self.path.stat().st_size if self.path.exists() else 0
        except OSError:
            file_bytes = 0
        return {
            "path": str(self.path),
            "entries": entries,
            "payload_bytes": payload_bytes,
            "file_bytes": file_bytes,
        }

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except sqlite3.Error:
                    pass
                self._conn = None


class CachingMoodleClient:
    """Proxy wrapping :class:`MoodleClient` with L1 memory, L2 SQLite, dedup, and SWR."""

    def __init__(
        self,
        inner: MoodleClient,
        *,
        disk_store: DiskCacheStore | None = None,
        allow_stale: bool = False,
        on_revalidate: Callable[[str], None] | None = None,
    ) -> None:
        self._inner = inner
        self._disk = disk_store
        self._scope = make_scope(inner.base_url, inner.token)
        self.allow_stale = allow_stale
        self.on_revalidate = on_revalidate

        self._lock = threading.Lock()
        self._tls = threading.local()
        self._mem: dict[str, tuple[Any, float]] = {}
        self._inflight: dict[str, threading.Event] = {}

        self._reval_cond = threading.Condition()
        self._reval_pending: dict[str, tuple[str, dict[str, Any]]] = {}
        self._reval_thread: threading.Thread | None = None
        self._closed = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def base_url(self) -> str:
        return self._inner.base_url

    @property
    def token(self) -> str | None:
        return self._inner.token

    @property
    def private_token(self) -> str | None:
        return self._inner.private_token

    @property
    def timeout(self) -> float:
        return self._inner.timeout

    @property
    def read_only(self) -> bool:
        return self._inner.read_only

    @property
    def user_agent(self) -> str | None:
        return self._inner.user_agent

    def with_token(
        self,
        token: str,
        *,
        private_token: str | None = None,
    ) -> CachingMoodleClient:
        return CachingMoodleClient(
            self._inner.with_token(token, private_token=private_token),
            disk_store=self._disk,
            allow_stale=self.allow_stale,
            on_revalidate=self.on_revalidate,
        )

    def get_autologin_url(
        self,
        target_url: str,
        *,
        private_token: str | None = None,
        user_id: int | None = None,
        timeout: float | None = 3.0,
    ) -> str:
        """Delegate one-time browser auto-login URL generation directly without caching."""
        return self._inner.get_autologin_url(
            target_url,
            private_token=private_token,
            user_id=user_id,
            timeout=timeout,
        )

    @contextmanager
    def bypass_cache(self) -> Iterator[None]:
        prev = getattr(self._tls, "bypass", False)
        self._tls.bypass = True
        try:
            yield
        finally:
            self._tls.bypass = prev

    def _is_bypassing(self) -> bool:
        return bool(getattr(self._tls, "bypass", False))

    def _classify_age(self, wsfunction: str, fetched_at: float, now: float) -> str:
        fresh_ttl, stale_ttl = ttl_policy(wsfunction)
        age = now - fetched_at
        if age <= fresh_ttl:
            return "fresh"
        if self.allow_stale and age <= stale_ttl:
            return "stale"
        return "expired"

    def _store(self, cache_key: str, wsfunction: str, data: Any, fetched_at: float) -> None:
        with self._lock:
            self._mem[cache_key] = (copy.deepcopy(data), fetched_at)
        if self._disk is not None:
            self._disk.put(self._scope, cache_key, wsfunction, data, fetched_at)

    def _store_many(self, items: Sequence[tuple[str, str, Any, float]]) -> None:
        if not items:
            return
        with self._lock:
            for key, _fn, data, ts in items:
                self._mem[key] = (copy.deepcopy(data), ts)
        if self._disk is not None:
            self._disk.put_many(self._scope, items)

    def _schedule_revalidate(self, entries: Sequence[tuple[str, str, Mapping[str, Any] | None]]) -> None:
        if not entries:
            return
        with self._reval_cond:
            if self._closed:
                return
            added = False
            for key, wsfunction, params in entries:
                if key not in self._reval_pending:
                    self._reval_pending[key] = (wsfunction, dict(params) if params else {})
                    added = True
            if added:
                if self._reval_thread is None or not self._reval_thread.is_alive():
                    self._reval_thread = threading.Thread(
                        target=self._reval_worker, name="e3-cache-reval", daemon=True
                    )
                    self._reval_thread.start()
                self._reval_cond.notify()

    def _reval_worker(self) -> None:
        while True:
            with self._reval_cond:
                while not self._closed and not self._reval_pending:
                    self._reval_cond.wait()
                if self._closed:
                    return
                batch = list(self._reval_pending.items())
                self._reval_pending.clear()

            if not batch:
                continue
            reqs = [(fn, params) for _, (fn, params) in batch]
            try:
                if len(batch) == 1:
                    key, (fn, params) = batch[0]
                    data = self._inner.call(fn, params)
                    results = [{"ok": True, "data": data}]
                else:
                    results = self._inner.call_many_safe(reqs)
            except Exception:
                continue

            now = time.time()
            to_store: list[tuple[str, str, Any, float]] = []
            changed_keys: list[str] = []
            for (key, (fn, _params)), entry in zip(batch, results):
                if not isinstance(entry, dict) or not entry.get("ok"):
                    continue
                new_data = entry.get("data")
                with self._lock:
                    old = self._mem.get(key)
                    changed = old is None or old[0] != new_data
                to_store.append((key, fn, new_data, now))
                if changed:
                    changed_keys.append(key)

            with self._reval_cond:
                if self._closed:
                    return
            self._store_many(to_store)
            cb = self.on_revalidate
            if cb is not None:
                for key in changed_keys:
                    try:
                        cb(key)
                    except Exception:
                        pass

    def call(self, wsfunction: str, params: Mapping[str, Any] | None = None) -> Any:
        if self._inner.read_only:
            assert_read_only(wsfunction)
        key = make_cache_key(wsfunction, params)
        bypass = self._is_bypassing()

        if bypass:
            data = self._inner.call(wsfunction, params)
            self._store(key, wsfunction, data, time.time())
            return copy.deepcopy(data)

        while True:
            now = time.time()
            stale_data: Any = None
            is_stale = False
            inflight_ev: threading.Event | None = None
            with self._lock:
                mem_entry = self._mem.get(key)
                if mem_entry is not None:
                    data, fetched_at = mem_entry
                    state = self._classify_age(wsfunction, fetched_at, now)
                    if state == "fresh":
                        return copy.deepcopy(data)
                    if state == "stale":
                        stale_data = copy.deepcopy(data)
                        is_stale = True
                if not is_stale:
                    inflight_ev = self._inflight.get(key)
                    if inflight_ev is None:
                        # Check L2 disk cache before claiming in-flight slot.
                        break
            if is_stale:
                self._schedule_revalidate([(key, wsfunction, params)])
                return stale_data
            assert inflight_ev is not None
            inflight_ev.wait()

        if self._disk is not None:
            disk_entry = self._disk.get(self._scope, key)
            if disk_entry is not None:
                data, fetched_at = disk_entry
                state = self._classify_age(wsfunction, fetched_at, time.time())
                if state in ("fresh", "stale"):
                    with self._lock:
                        self._mem[key] = (copy.deepcopy(data), fetched_at)
                    if state == "stale":
                        self._schedule_revalidate([(key, wsfunction, params)])
                    return copy.deepcopy(data)

        event = threading.Event()
        with self._lock:
            existing = self._inflight.get(key)
            if existing is not None:
                wait_ev = existing
            else:
                self._inflight[key] = event
                wait_ev = None

        if wait_ev is not None:
            wait_ev.wait()
            with self._lock:
                mem_entry = self._mem.get(key)
                if mem_entry is not None:
                    return copy.deepcopy(mem_entry[0])
            return self.call(wsfunction, params)

        try:
            data = self._inner.call(wsfunction, params)
            self._store(key, wsfunction, data, time.time())
            return copy.deepcopy(data)
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            event.set()

    def call_many_safe(
        self, requests_list: Sequence[tuple[str, Mapping[str, Any] | None]]
    ) -> list[dict[str, Any]]:
        if not requests_list:
            return []
        for wsfunction, _ in requests_list:
            if wsfunction.strip() == _BATCH_WSFUNCTION:
                assert_read_only(wsfunction)
            if self._inner.read_only:
                assert_read_only(wsfunction)

        keys = [make_cache_key(fn, params) for fn, params in requests_list]
        now = time.time()

        if self._is_bypassing():
            results = self._inner.call_many_safe(requests_list)
            to_store: list[tuple[str, str, Any, float]] = []
            for key, (fn, _params), entry in zip(keys, requests_list, results):
                if isinstance(entry, dict) and entry.get("ok"):
                    to_store.append((key, fn, entry.get("data"), now))
            self._store_many(to_store)
            return results

        resolved: dict[str, dict[str, Any]] = {}
        stale_reval: list[tuple[str, str, Mapping[str, Any] | None]] = []
        disk_lookup_keys: list[str] = []
        key_to_req: dict[str, tuple[str, Mapping[str, Any] | None]] = {}

        with self._lock:
            for key, (fn, params) in zip(keys, requests_list):
                key_to_req.setdefault(key, (fn, params))
                mem_entry = self._mem.get(key)
                if mem_entry is not None:
                    data, fetched_at = mem_entry
                    state = self._classify_age(fn, fetched_at, now)
                    if state == "fresh":
                        resolved[key] = {"ok": True, "data": copy.deepcopy(data)}
                        continue
                    if state == "stale":
                        resolved[key] = {"ok": True, "data": copy.deepcopy(data)}
                        stale_reval.append((key, fn, params))
                        continue
                if key not in resolved and key not in disk_lookup_keys:
                    disk_lookup_keys.append(key)

        if disk_lookup_keys and self._disk is not None:
            disk_hits = self._disk.get_many(self._scope, disk_lookup_keys)
            mem_promote: dict[str, tuple[Any, float]] = {}
            for key in disk_lookup_keys:
                hit = disk_hits.get(key)
                if hit is None:
                    continue
                data, fetched_at = hit
                fn, params = key_to_req[key]
                state = self._classify_age(fn, fetched_at, now)
                if state in ("fresh", "stale"):
                    mem_promote[key] = (copy.deepcopy(data), fetched_at)
                    resolved[key] = {"ok": True, "data": copy.deepcopy(data)}
                    if state == "stale":
                        stale_reval.append((key, fn, params))
            if mem_promote:
                with self._lock:
                    self._mem.update(mem_promote)

        if stale_reval:
            self._schedule_revalidate(stale_reval)

        miss_keys = [k for k in key_to_req if k not in resolved]
        if miss_keys:
            miss_reqs = [key_to_req[k] for k in miss_keys]
            miss_results = self._inner.call_many_safe(miss_reqs)
            fetch_ts = time.time()
            to_store = []
            for key, (fn, _params), entry in zip(miss_keys, miss_reqs, miss_results):
                resolved[key] = entry
                if isinstance(entry, dict) and entry.get("ok"):
                    to_store.append((key, fn, entry.get("data"), fetch_ts))
            self._store_many(to_store)

        return [copy.deepcopy(resolved[k]) for k in keys]

    def get_site_info(self) -> dict[str, Any]:
        result = self.call("core_webservice_get_site_info")
        return result if isinstance(result, dict) else {}

    def close(self) -> None:
        with self._reval_cond:
            self._closed = True
            self._reval_pending.clear()
            reval_thread = self._reval_thread
            self._reval_cond.notify_all()
        if reval_thread is not None and reval_thread is not threading.current_thread():
            reval_thread.join(timeout=2.0)
        if hasattr(self._inner, "close"):
            self._inner.close()

    def __enter__(self) -> CachingMoodleClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
