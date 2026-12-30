"""Tests for CLI-only two-tier request cache (L1 memory + L2 SQLite + SWR)."""

from __future__ import annotations

import stat
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from e3_sdk._cli_cache import (
    CachingMoodleClient,
    DiskCacheStore,
    make_cache_key,
    make_scope,
)
from e3_sdk.core.errors import MoodleError


class _StubMoodleClient:
    def __init__(self, *, base_url: str = "https://e3.example", token: str = "tok-1") -> None:
        self.base_url = base_url
        self.token = token
        self.timeout = 30.0
        self.read_only = True
        self.user_agent = None
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.batches: list[list[tuple[str, dict[str, Any]]]] = []
        self.counter = 0
        self.fail_next = False
        self.call_delay = 0.0
        self._lock = threading.Lock()

    def call(self, wsfunction: str, params: dict[str, Any] | None = None) -> Any:
        if self.call_delay:
            time.sleep(self.call_delay)
        with self._lock:
            self.calls.append((wsfunction, dict(params or {})))
            if self.fail_next:
                self.fail_next = False
                raise MoodleError("boom", errorcode="network")
            self.counter += 1
            return {"seq": self.counter, "fn": wsfunction, "params": dict(params or {})}

    def call_many_safe(self, requests_list: list[tuple[str, dict[str, Any] | None]]) -> list[dict[str, Any]]:
        norm = [(fn, dict(p or {})) for fn, p in requests_list]
        with self._lock:
            self.batches.append(norm)
            out = []
            for fn, p in norm:
                if p.get("fail"):
                    out.append({"ok": False, "error": MoodleError("item error", errorcode="error")})
                else:
                    self.counter += 1
                    out.append({"ok": True, "data": {"seq": self.counter, "fn": fn, "params": p}})
            return out

    def close(self) -> None:
        pass


def test_disk_cache_roundtrip_permissions_and_scope_isolation(tmp_path: Path):
    db_path = tmp_path / "cache" / "cache.db"
    store = DiskCacheStore(db_path)
    try:
        assert store.available is True
        assert stat.S_IMODE(db_path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

        s1 = make_scope("https://e3.example", "token-a")
        s2 = make_scope("https://e3.example", "token-b")
        k1 = make_cache_key("core_webservice_get_site_info", None)
        k2 = make_cache_key("mod_forum_get_discussion_posts", {"discussionid": 7})

        store.put(s1, k1, "core_webservice_get_site_info", {"userid": 1}, fetched_at=100.0)
        store.put(s1, k2, "mod_forum_get_discussion_posts", {"posts": ["hi"]}, fetched_at=200.0)

        assert store.get(s1, k1) == ({"userid": 1}, 100.0)
        assert store.get(s2, k1) is None

        many = store.get_many(s1, [k1, k2, "missing"])
        assert set(many.keys()) == {k1, k2}
        assert store.stats(scope=s1)["entries"] == 2
        assert store.stats(scope=s2)["entries"] == 0

        assert store.clear(scope=s1) == 2
        assert store.stats()["entries"] == 0
    finally:
        store.close()


def test_disk_cache_lru_pruning(tmp_path: Path):
    db_path = tmp_path / "cache.db"
    store = DiskCacheStore(db_path, max_bytes=300)
    try:
        scope = make_scope("https://e3.example", "tok")
        for i in range(6):
            # Incompressible pseudo-random-ish text so zlib payload exceeds max_bytes.
            payload = {"i": i, "blob": f"{i:02d}-" + "".join(chr(65 + ((i * 13 + j * 7) % 26)) for j in range(120))}
            store.put(scope, f"k{i}", "core_course_get_contents", payload, fetched_at=10.0 + i)
        stats = store.stats()
        assert stats["entries"] < 6
        assert stats["payload_bytes"] <= 300
    finally:
        store.close()


def test_caching_client_l1_l2_deepcopy_and_errors(tmp_path: Path):
    db_path = tmp_path / "cache.db"
    store = DiskCacheStore(db_path)
    try:
        inner1 = _StubMoodleClient()
        c1 = CachingMoodleClient(inner1, disk_store=store)
        res1 = c1.call("core_webservice_get_site_info")
        res1["mutated"] = True
        res2 = c1.call("core_webservice_get_site_info")
        assert "mutated" not in res2
        assert res2["seq"] == 1
        assert len(inner1.calls) == 1

        # Errors are never cached.
        inner1.fail_next = True
        with pytest.raises(MoodleError):
            c1.call("mod_forum_get_discussion_posts", {"discussionid": 99})
        ok = c1.call("mod_forum_get_discussion_posts", {"discussionid": 99})
        assert ok["seq"] == 2

        # Fresh client instance hits L2 SQLite without calling inner.
        inner2 = _StubMoodleClient()
        c2 = CachingMoodleClient(inner2, disk_store=store)
        res3 = c2.call("core_webservice_get_site_info")
        assert res3["seq"] == 1
        assert len(inner2.calls) == 0

        # bypass_cache forces a fresh call and overwrites cache.
        with c2.bypass_cache():
            fresh = c2.call("core_webservice_get_site_info")
        assert fresh["seq"] == 1
        assert len(inner2.calls) == 1
        assert c2.call("core_webservice_get_site_info")["seq"] == 1
        assert len(inner2.calls) == 1
    finally:
        store.close()


def test_caching_client_call_many_safe_splits_partial_hits(tmp_path: Path):
    db_path = tmp_path / "cache.db"
    store = DiskCacheStore(db_path)
    try:
        inner = _StubMoodleClient()
        client = CachingMoodleClient(inner, disk_store=store)

        # Warm one item.
        first = client.call_many_safe([("mod_forum_get_discussion_posts", {"discussionid": 1})])
        assert first[0]["ok"] is True
        assert first[0]["data"]["seq"] == 1

        # Second batch has 1 hit, 1 miss, and 1 failing item.
        second = client.call_many_safe(
            [
                ("mod_forum_get_discussion_posts", {"discussionid": 1}),
                ("mod_forum_get_discussion_posts", {"discussionid": 2}),
                ("mod_forum_get_discussion_posts", {"discussionid": 3, "fail": True}),
            ]
        )
        assert second[0]["data"]["seq"] == 1
        assert second[1]["data"]["seq"] == 2
        assert second[2]["ok"] is False
        assert len(inner.batches) == 2
        assert [p["discussionid"] for _, p in inner.batches[1]] == [2, 3]
    finally:
        store.close()


def test_caching_client_inflight_dedup_and_swr(tmp_path: Path):
    db_path = tmp_path / "cache.db"
    store = DiskCacheStore(db_path)
    try:
        inner = _StubMoodleClient()
        inner.call_delay = 0.08
        client = CachingMoodleClient(inner, disk_store=store)

        results: list[dict[str, Any]] = []
        threads = [
            threading.Thread(
                target=lambda: results.append(client.call("core_webservice_get_site_info"))
            )
            for _ in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2.0)

        assert len(results) == 4
        assert len(inner.calls) == 1
        assert len({r["seq"] for r in results}) == 1

        # Seed a stale entry (older than 900s fresh TTL, within 86400s stale TTL).
        revalidated = threading.Event()
        inner.call_delay = 0.0
        scope = make_scope(inner.base_url, inner.token)
        key = make_cache_key("core_course_get_courses_by_field", {"field": "ids", "value": "1"})
        store.put(
            scope,
            key,
            "core_course_get_courses_by_field",
            {"seq": 999},
            fetched_at=time.time() - 1200.0,
        )
        swr_client = CachingMoodleClient(
            inner,
            disk_store=store,
            allow_stale=True,
            on_revalidate=lambda _k: revalidated.set(),
        )
        stale = swr_client.call("core_course_get_courses_by_field", {"field": "ids", "value": "1"})
        assert stale == {"seq": 999}
        assert revalidated.wait(timeout=2.0)
        # Subsequent call sees updated value.
        updated = swr_client.call("core_course_get_courses_by_field", {"field": "ids", "value": "1"})
        assert updated["seq"] == 2
        swr_client.close()
    finally:
        store.close()


def test_caching_client_close_joins_inflight_reval_thread(tmp_path: Path):
    db_path = tmp_path / "cache.db"
    store = DiskCacheStore(db_path)
    try:
        entered = threading.Event()
        release = threading.Event()
        reval_cb = threading.Event()
        events: list[str] = []
        ev_lock = threading.Lock()

        class _CoordinatedClient(_StubMoodleClient):
            def call(self, wsfunction: str, params: dict[str, Any] | None = None) -> Any:
                entered.set()
                release.wait(timeout=2.0)
                with ev_lock:
                    events.append("call_end")
                return {"seq": 42, "fn": wsfunction, "params": dict(params or {})}

            def close(self) -> None:
                with ev_lock:
                    events.append("inner_close")

        inner = _CoordinatedClient()
        scope = make_scope(inner.base_url, inner.token)
        key = make_cache_key("core_course_get_courses_by_field", {"field": "ids", "value": "7"})
        store.put(
            scope,
            key,
            "core_course_get_courses_by_field",
            {"seq": 1},
            fetched_at=time.time() - 1200.0,
        )
        swr_client = CachingMoodleClient(
            inner,
            disk_store=store,
            allow_stale=True,
            on_revalidate=lambda _k: reval_cb.set(),
        )

        assert swr_client.call("core_course_get_courses_by_field", {"field": "ids", "value": "7"}) == {"seq": 1}
        assert entered.wait(timeout=2.0)
        reval_thread = swr_client._reval_thread
        assert reval_thread is not None

        closer = threading.Thread(target=swr_client.close)
        closer.start()
        assert closer.is_alive()
        with ev_lock:
            assert "inner_close" not in events

        release.set()
        closer.join(timeout=2.0)
        assert not closer.is_alive()
        assert not reval_thread.is_alive()
        assert events == ["call_end", "inner_close"]
        assert not reval_cb.is_set()
    finally:
        store.close()


def test_caching_client_l1_stale_hit_does_not_deadlock():
    inner = _StubMoodleClient()
    revalidated = threading.Event()
    client = CachingMoodleClient(
        inner,
        disk_store=None,
        allow_stale=True,
        on_revalidate=lambda _k: revalidated.set(),
    )
    try:
        params = {"courseid": 1}
        first = client.call("core_course_get_contents", params)
        assert first["seq"] == 1

        # Age the L1 entry past fresh_ttl (180s) while remaining inside stale_ttl.
        key = make_cache_key("core_course_get_contents", params)
        data, _ = client._mem[key]
        client._mem[key] = (data, time.time() - 200.0)

        result_box: list[dict[str, Any]] = []
        error_box: list[BaseException] = []

        def _worker() -> None:
            try:
                result_box.append(client.call("core_course_get_contents", params))
            except BaseException as exc:  # pragma: no cover - diagnostic capture
                error_box.append(exc)

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        thread.join(timeout=2.0)

        assert not thread.is_alive(), "CachingMoodleClient.call deadlocked on stale L1 hit"
        assert not error_box
        assert result_box == [first]
        assert revalidated.wait(timeout=2.0)

        refreshed = client.call("core_course_get_contents", params)
        assert refreshed["seq"] == 2
    finally:
        client.close()
