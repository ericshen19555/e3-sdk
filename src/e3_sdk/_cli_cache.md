# `e3_sdk._cli_cache`

CLI-only two-tier read-only request cache (L1 session memory + L2 SQLite disk cache with SWR).

## Design Decisions & Trade-offs

- **Layer isolation**: Implemented as a `CachingMoodleClient` proxy wrapping `MoodleClient` so `e3_sdk.core` and `e3_sdk.domains` remain 100% stateless and unaware of caching.
- **Uncached credential helpers**: Exposes `private_token` and delegates `get_autologin_url()` directly to the inner `MoodleClient` without caching one-time auto-login URLs.
- **SQLite + zlib (stdlib-only)**: Uses `sqlite3` in WAL mode with `zlib`-compressed JSON payloads (`~/.cache/e3-sdk/cache.db`, honoring `XDG_CACHE_HOME`), avoiding extra dependencies and handling concurrent reads/writes and batch lookups cleanly.
- **Deep-copy safety**: Returns `copy.deepcopy` from L1 so domain helpers that annotate returned dicts in-place (such as `announcements.py`) never mutate cached entries.
- **Partial batch splitting**: `call_many_safe()` resolves L1/L2 hits locally and forwards only unique cache misses in a single batch call, merging results back in original order.
- **In-flight deduplication**: Concurrent `call()` requests for the same key share a single HTTP call via `threading.Event`.
- **Bounded shutdown**: `close()` marks the client closed under `_reval_cond`, wakes and joins `_reval_thread` with a bounded timeout (skipping self-join), and prevents post-close revalidation scheduling or store/callback writes before closing the inner client.
- **Tiered TTL & SWR**:
  - Quasi-static metadata (`get_site_info`, `get_users_courses`, `get_forums_by_courses`, profiles, admin options): 15m fresh / 24h stale.
  - General course content (contents, folders, pages, discussions, posts, assignments, quizzes, roster): 3m fresh / 12h stale.
  - High-change / default (submission status, grades, mail, calendar, notifications): 60s fresh / 15m stale.
  - Non-TUI CLI and `--json` use only fresh hits; TUI enables `allow_stale=True` for instant stale-while-revalidate display with deduplicated background refresh.

## Safety Invariants

- **Opaque scoping**: Keys are scoped by `sha256(base_url + "\0" + token)[:16]` — raw tokens are never stored in the database.
- **Private permissions**: Cache directory is created `0700` and DB file `0600`.
- **Graceful degradation**: SQLite/OS errors fall back silently to L1-only or uncached operation; errors and `ok=False` batch entries are never cached.
- **Bounded size**: Automatically prunes least-recently-used entries when total payload size exceeds 50 MB.