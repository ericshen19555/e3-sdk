# `e3_sdk.domains.announcements`

Read-only forum discovery, course announcements, site news, internal link extraction, and thread reconstruction.

## Upstream EM3 Origin

- **EM3 file**: `src/features/announcements/api.ts`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Design Decisions & Trade-offs

- **Headless batching**: Replaces React Query hooks with synchronous read-only helpers and batches `mod_forum_get_discussion_posts` and cross-course/multi-page forum discussion fetches via chunked `call_many_safe` (`_BATCH_CHUNK_SIZE = 30`). Even with `all_pages=True`, page 0 is fetched in parallel batches and subsequent pages are requested only for forums returning a full `perpage` page.
- **Shared pagination & expiry controls**: `get_course_announcements`, `get_all_announcements`, and `get_site_news` share pagination logic; `all_pages=True` fetches every page and `filter_expired=False` retains expired discussions, while defaults keep fast single-page behavior.
- **Orphan & cycle promotion**: `reconstruct_threads` rebuilds chronological `replies` trees from `parentid`, synthesizes unique negative keys for missing/non-positive post IDs, deduplicates repeated explicit IDs (last entry wins), and promotes both orphaned replies and the oldest post in any `parentid` cycle to roots rather than dropping posts or recursing infinitely.
- **Author prefix safety**: Administrative units omit the abbreviation in `系所 / 英文縮寫 姓名`; `clean_author` leaves those intact rather than risking truncating a person's name.

## Moodle 4.5 / NYCU E3 Quirks

- Every NYCU course has one `type=news` forum named `公告` (`forcesubscribe=1`); `perpage=50` covers typical term volumes (max ~27 observed).
- Forum read-tracking is disabled on E3 (`istracked=false`, `unreadpostscount=null`), so this SDK never calls mark-read endpoints.
- Site news uses `forumid=1` and contains posts with `timeend` display windows; expired posts are dropped when `filter_expired=True`.
- `mod_forum_get_discussion_posts` returns posts newest-first with the root post last.
- `mod_forum_get_discussion_posts` attachment dicts expose `"url"` without `"fileurl"` (unlike `mod_forum_get_forum_discussions`, which exposes `"fileurl"`). `_normalize_posts_response` shallow-copies those attachment dicts to populate `"fileurl"` without mutating raw payloads.
- Post HTML frequently links to internal E3 URLs (`/mod/forum/view.php?f=`, `/mod/forum/discuss.php?d=`, `/mod/folder/view.php?id=`, `/blocks/dcpc_news/news/news_view.php?d=`), which `extract_internal_links` surfaces structurally.
